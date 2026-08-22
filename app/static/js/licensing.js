/**
 * The Licensing workspace: a roster in, licences out.
 *
 * It used to be a seventh mode of AD Audit, and it did not belong there. Every
 * audit mode reads the directory, finds problems, and offers a repair on what
 * it found. This reads a spreadsheet somebody sent and *writes licences* — the
 * rows are not problems discovered, they are a request being fulfilled. The
 * give-away was in the markup: it was the one mode that did not use the scan
 * toolbar, because it was not scanning.
 *
 * It owns its selection over the shared `grid.js`, which is what `jobs.js` and
 * `directory.js` do. There is no shared "findings panel" abstraction in this
 * codebase and this deliberately does not invent one: grid.js is the shared
 * layer, and each screen owns the selection and filters that mean something
 * different on it.
 *
 * No inspector, like Jobs. Every verdict already resolves to one prose
 * `details` line built to be read in the grid — AMBIGUOUS names the competing
 * accounts, NO_CLOUD_USER says to sync and preview again — and the thing a
 * resolved row points at is a person, which is the Users workspace.
 */

import { $, paintGate, showToast, updateFileList } from "./ui.js";
import { initShell } from "./shell.js";
import { tagHtml, toggleSelectFilter, toggleTextFilter } from "./tags.js";
import { escapeHtml } from "./format.js";
import {
  applySavedColumnOrder,
  cellText,
  headerCellHtml,
  isColumnHidden,
  orderedColumns,
  renderColumnMenu,
  renderGridCells,
  wireColumnDrag,
  wireColumnResize,
} from "./grid.js";

/** localStorage key for column order/width/visibility. Its own, not the audit's. */
const LICENSING_GRID_KEY = "licensing";

/** Preview verdicts a licence run may act on. Mirrors ASSIGNABLE_STATUSES. */
const ASSIGNABLE = new Set(["READY", "ALREADY_ASSIGNED"]);

/** Rows whose licence comes from a dynamic group: a different write entirely. */
const GROUP_MOVE = new Set(["NEEDS_GROUP_MOVE"]);

/** Why a roster row cannot be staged. Text only — `isSelectable` decides. */
const NOT_SELECTABLE_REASON = {
  NOT_FOUND: "No AD account carries this campus ID.",
  AMBIGUOUS: "More than one account carries this ID — resolve the duplicate first.",
  NO_CLOUD_USER: "The account has not reached Entra yet. Run a sync and preview again.",
  NO_UPN: "The AD account has no UPN or mail to match in Entra.",
  LOOKUP_FAILED: "The Entra lookup failed for this row.",
  GROUP_MOVE_PENDING: "The attribute is already written — this is waiting on a sync or a rule.",
};

/**
 * The roster grid.
 *
 * Both names are columns on purpose: the roster says who the department meant
 * and the AD name says who the campus ID actually belongs to, and a
 * disagreement is worth seeing before a seat is spent on it.
 */
const COLUMN_SCHEMA = [
  { key: "line_number", label: "Line", cls: "text-xs text-slate-500", render: (row) => cellText(row.line_number) },
  { key: "campus_id", label: "Campus ID", cls: "font-mono text-xs", render: (row) => cellText(row.campus_id) },
  { key: "status", label: "Verdict", cls: "text-xs font-medium", render: (row) => tagHtml(rowStatus(row), { kind: "status" }) },
  { key: "display_name", label: "Roster name", render: (row) => cellText(row.display_name) },
  { key: "ad_display_name", label: "AD name", render: (row) => cellText(row.ad_display_name) },
  { key: "sam_account_name", label: "Username", cls: "font-mono text-xs", render: (row) => cellText(row.sam_account_name) },
  { key: "user_principal_name", label: "UPN", cls: "font-mono text-xs", render: (row) => cellText(row.user_principal_name) },
  { key: "license_name", label: "License", render: (row) => cellText(row.license_name || row.license) },
  { key: "details", label: "Detail", cls: "text-xs text-slate-400", render: (row) => cellText(row.details) },
];

let rows = [];
let selectedKeys = new Set();
let skus = [];
let lastJobId = "";
let tray = null;
let handlers = {};

function rowKey(row) {
  return String(row.roster_key || row.line_number || row.campus_id || "");
}

function rowStatus(row) {
  return String(row.status || row.category || "");
}

/** Rows a licence write may act on, and nothing else. */
function isSelectable(row) {
  if (!rowKey(row)) return false;
  const status = rowStatus(row);
  return ASSIGNABLE.has(status) || GROUP_MOVE.has(status);
}

function unselectableReason(row) {
  if (isSelectable(row)) return "";
  return (
    NOT_SELECTABLE_REASON[rowStatus(row)]
    || "This row did not resolve to an account a licence can be assigned to."
  );
}

// ---------- the licence picker ----------

export async function loadLicensingSkus(fetchSkus) {
  const select = $("license-sku");
  if (!select) return;
  const error = $("license-sku-error");
  const showError = (message) => {
    if (!error) return;
    error.textContent = message;
    error.classList.toggle("hidden", !message);
  };

  showError("");
  select.disabled = false;
  try {
    const data = await fetchSkus();
    skus = data.skus || [];
    select.innerHTML = skus.length
      ? '<option value="">Choose a license…</option>'
      : '<option value="">No subscriptions found</option>';
    for (const sku of skus) {
      const option = document.createElement("option");
      option.value = sku.sku_id;
      option.textContent = `${sku.name} — ${sku.available_units} of ${sku.enabled_units} free`;
      select.appendChild(option);
    }
  } catch (err) {
    // Reader-tier accounts land here; the workspace still renders and says why.
    // The reason goes above the field as a banner: it used to be written in as
    // the select's only option, which put an error sentence where a licence
    // name goes and made it look like something you could choose. The field
    // says it has nothing to offer; the banner says why.
    skus = [];
    select.innerHTML = '<option value="">No licenses available</option>';
    select.disabled = true;
    showError(String(err.message || err));
  }
  updateSeatHint();
}

export function updateSeatHint() {
  const hint = $("license-sku-seats");
  if (!hint) return;
  const chosen = skus.find((sku) => sku.sku_id === $("license-sku")?.value);
  hint.textContent = chosen
    ? `${chosen.part_number} · ${chosen.available_units} seat(s) available of ${chosen.enabled_units}`
    : "";
}

export function selectedSku() {
  return $("license-sku")?.value || "";
}

export function skuById(id) {
  return skus.find((item) => item.sku_id === id) || null;
}

// ---------- selection ----------

export function getSelectedRows() {
  const seen = new Set();
  const out = [];
  for (const row of rows) {
    const key = rowKey(row);
    if (!key || !selectedKeys.has(key) || seen.has(key)) continue;
    seen.add(key);
    out.push(row);
  }
  return out;
}

/** Rows the preview resolved to a licensable account. */
export function getSelectedForAssign() {
  return getSelectedRows().filter((row) => ASSIGNABLE.has(rowStatus(row)));
}

/** Rows whose licence is carried by a group, so the write is an attribute. */
export function getSelectedForGroupMove() {
  return getSelectedRows().filter((row) => GROUP_MOVE.has(rowStatus(row)));
}

function updateSelectionCount() {
  const el = $("licensing-selection-count");
  const count = getSelectedRows().length;
  if (el) el.textContent = `${count} selected`;
  tray?.setSelection(count);
  const link = $("licensing-open-in-jobs");
  if (link) {
    link.classList.toggle("hidden", !lastJobId);
    link.dataset.jobId = lastJobId;
  }
}

function syncSelectAll() {
  const header = $("licensing-select-all");
  if (!header) return;
  const selectable = visibleRows().filter(isSelectable);
  if (!selectable.length) {
    header.checked = false;
    header.indeterminate = false;
    return;
  }
  const chosen = selectable.filter((row) => selectedKeys.has(rowKey(row))).length;
  header.checked = chosen === selectable.length;
  header.indeterminate = chosen > 0 && chosen < selectable.length;
}

// ---------- filters ----------

function filterState() {
  return {
    status: $("licensing-status-filter")?.value || "",
    search: ($("licensing-search-filter")?.value || "").trim().toLowerCase(),
  };
}

function visibleRows() {
  const { status, search } = filterState();
  return rows.filter((row) => {
    if (status && rowStatus(row) !== status) return false;
    if (!search) return true;
    return Object.values(row).some(
      (value) => value != null && String(value).toLowerCase().includes(search),
    );
  });
}

function updateStatusFilter() {
  const select = $("licensing-status-filter");
  if (!select) return;
  const current = select.value;
  const seen = [...new Set(rows.map(rowStatus).filter(Boolean))].sort();
  select.innerHTML = '<option value="">All verdicts</option>'
    + seen.map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join("");
  if (seen.includes(current)) select.value = current;
}

// ---------- rendering ----------

function activeColumns() {
  const ordered = applySavedColumnOrder(LICENSING_GRID_KEY, orderedColumns(LICENSING_GRID_KEY, COLUMN_SCHEMA));
  return ordered.filter((col) => !isColumnHidden(LICENSING_GRID_KEY, col.key));
}

function renderHead(cols) {
  const thead = document.querySelector("#licensing-table thead");
  if (!thead) return;
  const lead = '<th class="grid-cell grid-col-check">'
    + '<input id="licensing-select-all" type="checkbox" class="rounded border-slate-600 bg-slate-800" title="Select all resolved rows" />'
    + "</th>";
  thead.innerHTML = `<tr>${lead}${cols
    .map((col) => headerCellHtml({ col, label: col.label, gridId: LICENSING_GRID_KEY, escape: escapeHtml }))
    .join("")}</tr>`;
  for (const th of thead.querySelectorAll("th[data-col]")) {
    wireColumnDrag(th, LICENSING_GRID_KEY, cols, render);
    wireColumnResize(th, LICENSING_GRID_KEY, document.querySelector("#licensing-table"));
  }
}

function buildRow(row, cols) {
  const tr = document.createElement("tr");
  tr.className = "hover:bg-slate-800/40";
  const key = rowKey(row);
  if (key) tr.dataset.rosterKey = key;
  const checked = key && selectedKeys.has(key) ? " checked" : "";
  const checkbox = key
    ? `<input type="checkbox" class="licensing-row-select rounded border-slate-600 bg-slate-800" data-roster-key="${escapeHtml(key)}"${checked} />`
    : "";
  tr.innerHTML = `<td class="grid-cell grid-col-check">${checkbox}</td>`
    + renderGridCells(cols, row, LICENSING_GRID_KEY);

  // A row no licence write can act on gets a checkbox that says why, rather
  // than one that stages a request nothing will fulfil.
  const box = tr.querySelector(".licensing-row-select");
  if (box) {
    // Through ui.js's one painter — a staging checkbox is a gated control, and
    // the four lines that dim and explain one live in exactly one place.
    paintGate(box, unselectableReason(row));
    box.addEventListener("change", (event) => {
      const value = event.target.dataset.rosterKey;
      if (!value) return;
      if (event.target.checked) selectedKeys.add(value);
      else selectedKeys.delete(value);
      syncSelectAll();
      updateSelectionCount();
    });
  }
  return tr;
}

function render() {
  const cols = activeColumns();
  renderHead(cols);
  const tbody = document.querySelector("#licensing-table tbody");
  if (!tbody) return;
  const filtered = visibleRows();
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="${cols.length + 1}" class="px-3 py-12 text-center text-slate-500">${
      rows.length ? "No rows match the current filters." : "No roster preview yet."
    }</td></tr>`;
    syncSelectAll();
    updateSelectionCount();
    return;
  }
  tbody.innerHTML = "";
  for (const row of filtered) tbody.appendChild(buildRow(row, cols));
  syncSelectAll();
  updateSelectionCount();
}

/**
 * Verdict counts, as a way into the rows they count.
 *
 * Import and Audit both settled on the same contract — a count of a category is
 * a filter for that category, and the badge is coloured by what the category
 * means. This strip was the odd one out: inert spans, no colour, and the count
 * printed after the label where the other two print it first. Three workspaces
 * disagreeing about how to read a number.
 *
 * Only the verdicts some row on screen actually carries become buttons. A
 * preview summary also reports parse failures for lines that never resolved to
 * a row, and a filter for one of those would empty the grid.
 */
function renderSummary(summary) {
  const host = $("licensing-summary");
  if (!host) return;
  host.innerHTML = "";
  const filterable = new Set(rows.map(rowStatus).filter(Boolean));

  for (const [key, count] of Object.entries(summary || {})) {
    if (!count) continue;
    const clickable = filterable.has(key);
    const badge = document.createElement(clickable ? "button" : "span");
    badge.className = `summary-badge status-${key}${clickable ? " summary-badge-filter" : ""}`;
    badge.textContent = `${count} ${key.replace(/_/g, " ").toLowerCase()}`;
    if (clickable) {
      badge.type = "button";
      badge.title = `Show only ${key.replace(/_/g, " ").toLowerCase()} rows`;
      badge.addEventListener("click", () => {
        if (!toggleSelectFilter($("licensing-status-filter"), key)) {
          toggleTextFilter($("licensing-search-filter"), key);
        }
        render();
      });
    }
    host.appendChild(badge);
  }
}

function renderReportLinks(data) {
  const host = $("licensing-report-links");
  if (!host) return;
  const links = Object.entries(data?.report_urls || {});
  host.innerHTML = links
    .map(([name, url]) => `<a class="btn btn-secondary text-xs" href="${escapeHtml(url)}">${escapeHtml(name.replace(/_/g, " "))}</a>`)
    .join("");
}

/** Render a licensing job — a roster preview, an assign run, or a group move. */
export function renderLicensingResults(data) {
  rows = data?.rows || [];
  lastJobId = data?.job_id || "";
  selectedKeys = new Set();
  updateStatusFilter();
  renderSummary(data?.summary);
  renderReportLinks(data);
  render();
  tray?.setMode("license");
}

export function licensingJobId() {
  return lastJobId;
}

// ---------- wiring ----------

/**
 * @param {object} options
 * @param {object} options.tray      the shared action tray for this workspace
 * @param {object} options.actions   {preview, assign, groupMove} handlers from app.js
 */
export function initLicensingWorkspace({ tray: workspaceTray, actions } = {}) {
  tray = workspaceTray || null;
  handlers = actions || {};

  // Source + results, no inspector — the same two-pane shape as Jobs.
  initShell({
    name: "licensing",
    containerId: "licensing-shell",
    sourceId: "licensing-toolbar",
    sourceDividerId: "licensing-source-divider",
    sourceToggleId: "licensing-source-toggle",
    minSourcePx: 260,
    maxSourcePx: 520,
  });

  $("license-sku")?.addEventListener("change", updateSeatHint);

  const file = $("license-roster-file");
  const zone = $("license-drop-zone");
  file?.addEventListener("change", () => {
    updateFileList(file.files, "license-file-name", "No file selected");
  });
  zone?.addEventListener("click", () => file?.click());
  zone?.addEventListener("dragover", (event) => {
    event.preventDefault();
    zone.classList.add("drop-zone-active");
  });
  zone?.addEventListener("dragleave", () => zone.classList.remove("drop-zone-active"));
  zone?.addEventListener("drop", (event) => {
    event.preventDefault();
    zone.classList.remove("drop-zone-active");
    const dropped = event.dataTransfer?.files?.[0];
    if (!dropped || !file) return;
    const transfer = new DataTransfer();
    transfer.items.add(dropped);
    file.files = transfer.files;
    file.dispatchEvent(new Event("change"));
  });

  $("license-preview-btn")?.addEventListener("click", (event) => {
    handlers.preview?.(event.currentTarget).catch((err) => showToast(err.message, "error"));
  });

  // Delegated: the header is re-rendered from the schema on every filter pass.
  document.querySelector("#licensing-table")?.addEventListener("change", (event) => {
    if (!event.target.matches("#licensing-select-all")) return;
    const checked = event.target.checked;
    for (const row of visibleRows()) {
      const key = rowKey(row);
      if (!key) continue;
      // Stages only what a licence write can use — the header's own state is
      // computed that way, and a count that over-states is a promise the run
      // will not keep.
      if (!checked) selectedKeys.delete(key);
      else if (isSelectable(row)) selectedKeys.add(key);
    }
    render();
  });

  for (const id of ["licensing-status-filter", "licensing-search-filter"]) {
    $(id)?.addEventListener("input", render);
    $(id)?.addEventListener("change", render);
  }

  renderColumnMenu({
    container: $("licensing-column-menu"),
    gridId: LICENSING_GRID_KEY,
    schema: COLUMN_SCHEMA,
    onChange: render,
  });

  tray?.setActions([
    {
      id: "license-assign",
      label: "Assign license",
      tone: "danger",
      title: "Give the selected accounts the chosen license",
      run: (dryRun, button) => handlers.assign?.(dryRun, button),
    },
    {
      id: "license-replace",
      label: "Replace conflicting",
      tone: "danger",
      title: "Assign, removing a directly-held license Graph refuses alongside it",
      run: (dryRun, button) => handlers.assign?.(dryRun, button, { replaceConflicting: true }),
    },
    {
      id: "license-group-move",
      label: "Move licence group",
      tone: "danger",
      title: "Write the attribute the licence group's rule reads",
      run: (dryRun, button) => handlers.groupMove?.(dryRun, button),
    },
  ]);
  tray?.setMode("license");
}
