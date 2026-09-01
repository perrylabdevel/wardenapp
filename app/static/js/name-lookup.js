/**
 * Name lookup workspace — paste a name list, classify against AD (issue #2).
 * Read-only: renders FOUND / NOT_FOUND / AMBIGUOUS / PARSE_ERROR rows.
 */

import { runNameLookup } from "./api.js";
import {
  $,
  setDebugOutput,
  setWorkspace,
  showToast,
  withLoading,
} from "./ui.js";
import { openUsersMode } from "./user-editor.js";
import { showPastedIds } from "./directory.js";
import { debounce, escapeHtml } from "./format.js";
import {
  renderColumnMenu,
  renderGridCells,
  renderGridHead,
} from "./grid.js";
import {
  filterIsActive,
  tagHtml,
  toggleSelectFilter,
  toggleTextFilter,
  wireTagFilters,
} from "./tags.js";

const GRID_KEY = "nameLookup.cols.v1";

/**
 * The lookup grid, as data.
 *
 * These cells used to be a fixed-order template string with the header
 * hard-coded in index.html, which is why this table never got the column
 * resize, reorder or hiding that the Jobs sheet has had for months. Declaring
 * them here is what buys all three.
 */
const COLUMNS = [
  {
    key: "line_number",
    label: "Line",
    cls: "text-xs text-slate-500",
    render: (row) => escapeHtml(String(row.line_number ?? "")),
  },
  {
    key: "status",
    label: "Status",
    cls: "text-xs font-medium",
    render: (row) => tagHtml(row.status, {
      active: filterIsActive($("name-lookup-status-filter"), row.status),
      kind: "status",
    }),
  },
  {
    key: "parsed_name",
    label: "Parsed name",
    // The raw line is what an operator pasted; keep it reachable on hover.
    title: (row) => escapeHtml(row.raw_line || ""),
    render: (row) => escapeHtml(row.display_name || row.query_email || ""),
  },
  {
    key: "ad_display_name",
    label: "AD display name",
    render: (row) => {
      const disabled = row.enabled === false
        ? ' <span class="text-[10px] font-medium text-rose-400/90">disabled</span>'
        : "";
      return `${escapeHtml(row.ad_display_name || "")}${disabled}`;
    },
  },
  {
    key: "extension_attribute3",
    label: "ID (ext3)",
    cls: "font-mono text-xs",
    render: (row) => escapeHtml(row.extension_attribute3 || ""),
  },
  {
    key: "sam_account_name",
    label: "SAM",
    cls: "font-mono text-xs",
    render: (row) => escapeHtml(row.sam_account_name || ""),
  },
  {
    key: "mail",
    label: "Mail / UPN",
    cls: "font-mono text-xs",
    render: (row) => escapeHtml(row.mail || row.user_principal_name || ""),
  },
  {
    key: "target_ou",
    label: "OU",
    cls: "text-xs text-slate-400",
    render: (row) => escapeHtml(row.target_ou || ""),
  },
  {
    key: "notes",
    label: "Match notes",
    cls: "text-xs text-slate-400",
    // Candidate buttons live in here, so it is never a sort key.
    sortable: false,
    render: (row) => buildNotesCell(row),
  },
];

let lookupRows = [];
let onJobRecorded = null;

const STATUS_ORDER = ["FOUND", "NOT_FOUND", "AMBIGUOUS", "PARSE_ERROR"];

function renderLookupSummary(summary) {
  const el = $("name-lookup-summary");
  if (!el) return;
  el.innerHTML = "";
  const queries = summary?.QUERIES;
  if (queries !== undefined) {
    const badge = document.createElement("span");
    badge.className = "summary-badge";
    badge.textContent = `${queries} name${queries === 1 ? "" : "s"} parsed`;
    el.appendChild(badge);
  }
  const scanned = summary?.USERS_SCANNED;
  if (scanned !== undefined) {
    const badge = document.createElement("span");
    badge.className = "summary-badge theme-text-dim";
    badge.textContent = `${scanned} cached AD accounts`;
    el.appendChild(badge);
  }
  // The two badges above count the run; these count sets of rows, so they are
  // a way into them — "3 ambiguous" is exactly the set an operator opens next.
  for (const key of STATUS_ORDER) {
    const value = Number(summary?.[key] || 0);
    if (!value) continue;
    const badge = document.createElement("button");
    badge.type = "button";
    badge.className = `summary-badge summary-badge-filter status-${key}`;
    badge.textContent = `${value} ${key.replace(/_/g, " ").toLowerCase()}`;
    badge.title = `Show only these ${value} row${value === 1 ? "" : "s"}`;
    badge.addEventListener("click", () => {
      if (!toggleSelectFilter($("name-lookup-status-filter"), key)) {
        toggleTextFilter($("name-lookup-search-filter"), key);
      }
      applyNameLookupFilters();
    });
    el.appendChild(badge);
  }
}

function updateLookupStatusFilter(rows) {
  const select = $("name-lookup-status-filter");
  if (!select) return;
  const current = select.value;
  const statuses = [...new Set(rows.map((row) => row.status).filter(Boolean))]
    .sort((a, b) => STATUS_ORDER.indexOf(a) - STATUS_ORDER.indexOf(b));
  select.innerHTML = '<option value="">All statuses</option>';
  for (const status of statuses) {
    const option = document.createElement("option");
    option.value = status;
    option.textContent = status.replace(/_/g, " ");
    select.appendChild(option);
  }
  select.value = statuses.includes(current) ? current : "";
}

function rowMatchesFilter(row, { status, search }) {
  if (status && row.status !== status) return false;
  if (!search) return true;
  const haystack = [
    row.status,
    row.raw_line,
    row.display_name,
    row.ad_display_name,
    row.extension_attribute3,
    row.sam_account_name,
    row.mail,
    row.user_principal_name,
    row.target_ou,
    row.match_tier,
    row.details,
    (row.parse_flags || []).join(" "),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(search);
}

function buildNotesCell(row) {
  // Match tier and parse flags are a vocabulary, not prose: "why did this row
  // land here" is the question a lookup of four hundred names is answered by,
  // and the answer is worth being able to filter on.
  const parts = [];
  const marks = [
    row.match_tier ? tagHtml(row.match_tier, { tone: "info", kind: "search" }) : "",
    ...(row.parse_flags || []).map((flag) => tagHtml(flag, { tone: "neutral", kind: "search" })),
  ].filter(Boolean).join("");
  if (marks) parts.push(`<span class="grid-tag-row">${marks}</span>`);
  if (row.details) parts.push(escapeHtml(row.details));
  let html = parts.join(" · ");
  if (row.candidates?.length) {
    // Candidates are pickable, not just printed: an ambiguous row is exactly
    // where an operator needs to open one of them and decide.
    const items = row.candidates
      .map((candidate) => {
        const label = [
          candidate.display_name || "",
          candidate.sam_account_name || "",
          candidate.mail || candidate.user_principal_name || "",
          candidate.target_ou || "",
        ].filter(Boolean).map(escapeHtml).join(" — ");
        const disabled = candidate.enabled === false
          ? ' <span class="text-rose-400/90">disabled</span>'
          : "";
        if (!candidate.distinguished_name) {
          return `<li class="py-0.5">${label}${disabled}</li>`;
        }
        return `<li class="py-0.5"><button type="button" class="lookup-candidate-btn text-left underline`
          + ` decoration-dotted hover:text-sky-300" data-candidate-dn="${escapeHtml(candidate.distinguished_name)}"`
          + ` title="Open this account in the user detail card">${label}</button>${disabled}</li>`;
      })
      .join("");
    html += `<ul class="mt-1 list-disc space-y-0.5 pl-4 font-mono text-[11px] text-slate-400">${items}</ul>`;
  }
  return html;
}

/** Status tags drive the status select; everything else lands in the search box. */
function wireLookupTagFilters(table) {
  wireTagFilters(table, (value, kind) => {
    const placed = kind === "status" && toggleSelectFilter($("name-lookup-status-filter"), value);
    if (!placed) toggleTextFilter($("name-lookup-search-filter"), value);
    applyNameLookupFilters();
  });
}

export function applyNameLookupFilters() {
  const table = document.querySelector("#name-lookup-table");
  const tbody = table?.querySelector("tbody");
  if (!tbody) return;
  wireLookupTagFilters(table);

  // The header is rendered from the schema on every pass, so a reorder, a
  // resize or a hidden column shows up without a reload.
  const cols = renderGridHead({
    headEl: table.querySelector("thead"),
    gridId: GRID_KEY,
    schema: COLUMNS,
    escape: escapeHtml,
    tableEl: table,
    onReorder: applyNameLookupFilters,
  });
  renderColumnMenu({
    container: $("name-lookup-column-menu"),
    gridId: GRID_KEY,
    schema: COLUMNS,
    onChange: applyNameLookupFilters,
  });

  const status = $("name-lookup-status-filter")?.value ?? "";
  const search = $("name-lookup-search-filter")?.value.trim().toLowerCase() ?? "";
  tbody.innerHTML = "";

  const filtered = lookupRows.filter((row) => rowMatchesFilter(row, { status, search }));
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="px-3 py-12 text-center text-slate-500">${
      lookupRows.length ? "No rows match the current filters." : "No lookup results yet."
    }</td></tr>`;
    return;
  }

  for (const row of filtered) {
    const tr = document.createElement("tr");
    tr.className = "theme-surface-hover align-top";
    tr.innerHTML = renderGridCells(cols, row, GRID_KEY);
    tbody.appendChild(tr);
  }
}

function renderLookupReportLinks(data) {
  const el = $("name-lookup-report-links");
  if (!el) return;
  el.innerHTML = "";
  for (const [key, url] of Object.entries(data.report_urls || {})) {
    const link = document.createElement("a");
    link.href = url;
    link.className = "report-link";
    link.textContent = key.replace("_csv", "");
    link.setAttribute("download", "");
    el.appendChild(link);
  }
}

function lookupRowLabel(row) {
  return row.display_name || row.query_email || row.raw_line || "?";
}

function buildEmailSummary(rows) {
  const found = rows.filter((row) => row.status === "FOUND");
  const notFound = rows.filter((row) => row.status === "NOT_FOUND");
  const review = rows.filter((row) => row.status === "AMBIGUOUS" || row.status === "PARSE_ERROR");
  const lines = [`AD account lookup — ${new Date().toLocaleDateString()}`];
  lines.push(`Found (${found.length}): ${found.map(lookupRowLabel).join(", ") || "—"}`);
  lines.push(`Not found (${notFound.length}): ${notFound.map(lookupRowLabel).join(", ") || "—"}`);
  const reviewText = review
    .map((row) => {
      if (row.status === "AMBIGUOUS") {
        return `${lookupRowLabel(row)} (${row.candidate_count || "several"} possible matches)`;
      }
      return `${lookupRowLabel(row)} (could not parse)`;
    })
    .join(", ");
  lines.push(`Needs review (${review.length}): ${reviewText || "—"}`);
  return lines.join("\n");
}

async function copyEmailSummary() {
  if (!lookupRows.length) throw new Error("Run a lookup first.");
  const text = buildEmailSummary(lookupRows);
  try {
    await navigator.clipboard.writeText(text);
    showToast("Lookup summary copied for email", "success");
  } catch {
    setDebugOutput(text);
    showToast("Clipboard unavailable — summary shown in Debug panel", "warning");
  }
}

export function displayNameLookupJobResult(data) {
  // The paste list is a mode of the Users workspace now, not a workspace of its
  // own — opening a name_lookup job from history has to land there.
  setWorkspace("user-editor");
  openUsersMode("lookup");
  lookupRows = data.rows || [];
  renderLookupSummary(data.summary || {});
  updateLookupStatusFilter(lookupRows);
  applyNameLookupFilters();
  renderLookupReportLinks(data);
  $("name-lookup-copy-email-btn")?.classList.toggle("hidden", !lookupRows.length);
  renderActOnFound();
  setDebugOutput(data);
}

export function configureNameLookupPanel(config) {
  const lookupCfg = config?.name_lookup || {};
  const searchBase = $("name-lookup-search-base");
  if (searchBase) {
    searchBase.value = lookupCfg.search_base || config?.ad_audit?.search_base || config?.ad?.base_dn || "";
  }
  const useCache = $("name-lookup-use-cache");
  if (useCache && lookupCfg.use_scan_cache !== undefined) {
    useCache.checked = Boolean(lookupCfg.use_scan_cache);
  }
  const hint = $("name-lookup-cache-hint");
  if (hint) {
    const scanSec = Number(config?.ad_audit?.scan_cache_seconds ?? 600);
    hint.textContent =
      scanSec > 0
        ? `Reuses an AD audit scan up to ${Math.round(scanSec / 60)} min old; otherwise runs targeted LDAP lookups.`
        : "AD scan cache disabled — every lookup runs targeted LDAP queries.";
  }
  $("user-editor-mode-lookup")?.classList.toggle("hidden", lookupCfg.enabled === false);
}

async function handleRunLookup(button) {
  const input = $("name-lookup-input");
  const namesText = input?.value ?? "";
  if (!namesText.trim()) throw new Error("Paste at least one name to look up.");
  await withLoading(button, async () => {
    const data = await runNameLookup({
      namesText,
      searchBase: $("name-lookup-search-base")?.value.trim() || "",
      useScanCache: Boolean($("name-lookup-use-cache")?.checked),
    });
    displayNameLookupJobResult(data);
    onJobRecorded?.(data);
    const found = data.summary?.FOUND || 0;
    const notFound = data.summary?.NOT_FOUND || 0;
    const ambiguous = data.summary?.AMBIGUOUS || 0;
    showToast(
      `Name lookup — ${found} found, ${notFound} not found${ambiguous ? `, ${ambiguous} ambiguous` : ""}`,
      "success",
    );
  }, { loadingLabel: "Looking up…" });
}

/**
 * The campus IDs of the accounts this lookup actually resolved.
 *
 * FOUND only. An ambiguous row has candidates rather than an answer, and a
 * not-found or parse-error row has no account at all — carrying any of those
 * into a grid of things to act on would be inviting an action against a person
 * nobody identified.
 */
function foundCampusIds() {
  const seen = new Set();
  const ids = [];
  for (const row of lookupRows) {
    if (String(row.status || "").toUpperCase() !== "FOUND") continue;
    const campusId = String(row.extension_attribute3 || "").trim().toUpperCase();
    if (!campusId || seen.has(campusId)) continue;
    seen.add(campusId);
    ids.push(campusId);
  }
  return ids;
}

/**
 * Show the found accounts in the Directory grid.
 *
 * This screen resolves names, which the Directory's paste box cannot; the
 * Directory has selection and the whole action bar, which this screen does not.
 * Handing the resolved IDs over is what makes a pasted list of names something
 * you can act on, without either screen growing the other's machinery.
 */
function renderActOnFound() {
  const button = $("name-lookup-act-btn");
  if (!button) return;
  const ids = foundCampusIds();
  button.classList.toggle("hidden", ids.length === 0);
  button.textContent = `Act on ${ids.length} found`;
}

export function wireNameLookup({ onJob, onPickCandidate } = {}) {
  onJobRecorded = onJob || null;
  // Delegated: the results table is re-rendered on every filter change.
  document.querySelector("#name-lookup-table")?.addEventListener("click", (event) => {
    const button = event.target.closest(".lookup-candidate-btn");
    if (!button) return;
    const dn = button.dataset.candidateDn;
    if (dn) onPickCandidate?.({ dn });
  });
  $("name-lookup-act-btn")?.addEventListener("click", () => {
    const ids = foundCampusIds();
    if (!ids.length) {
      showToast("No found accounts to act on", "warning");
      return;
    }
    openUsersMode("directory");
    showPastedIds(ids);
  });
  $("name-lookup-run-btn")?.addEventListener("click", (e) => {
    handleRunLookup(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });
  $("name-lookup-clear-btn")?.addEventListener("click", () => {
    const input = $("name-lookup-input");
    if (input) input.value = "";
    lookupRows = [];
    renderLookupSummary({});
    updateLookupStatusFilter([]);
    applyNameLookupFilters();
    $("name-lookup-report-links") && ($("name-lookup-report-links").innerHTML = "");
    $("name-lookup-copy-email-btn")?.classList.add("hidden");
    renderActOnFound();
  });
  $("name-lookup-copy-email-btn")?.addEventListener("click", () => {
    copyEmailSummary().catch((err) => showToast(String(err), "error"));
  });
  $("name-lookup-status-filter")?.addEventListener("change", applyNameLookupFilters);
  $("name-lookup-search-filter")?.addEventListener("input", debounce(applyNameLookupFilters));

  // The header is schema-driven now, so render once at wire time — otherwise the
  // table sits headerless until the first lookup returns.
  applyNameLookupFilters();
}
