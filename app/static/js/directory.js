// Users → Directory: browse and filter AD accounts, then click through to the
// detail card. Read-only; every mutation stays in the detail card behind its
// existing dry-run and confirmation gates.
//
// See docs/FUTURE-USERS-DIRECTORY.md.

import { fetchAdDirectory } from "./api.js?v=30";
import { $, escapeHtml, showToast, withLoading } from "./ui.js?v=42";
import {
  applySavedColumnOrder,
  cellText,
  clearColPrefs,
  headerCellHtml,
  widthStyleFor,
  wireColumnDrag,
  wireColumnResize,
} from "./grid.js?v=1";

const GRID_KEY = "directory.cols.v1";
const FROZEN_COLS = new Set(["display_name"]);
const FILTER_DEBOUNCE_MS = 200;

const COLUMNS = [
  ["display_name", "Display name"],
  ["sam_account_name", "SAM"],
  ["mail", "Mail"],
  ["user_principal_name", "UPN"],
  ["extension_attribute3", "ID (ext3)"],
  ["user_type", "Type"],
  ["ou", "OU"],
  ["enabled", "Enabled"],
  ["last_logon", "Last sign-in"],
  ["when_created", "Created"],
];

const COLUMN_LABELS = new Map(COLUMNS);

let rows = [];
let total = 0;
let offset = 0;
let limit = 100;
let sortKey = "display_name";
let sortOrder = "asc";
let ouDns = {};
let filterTimer = null;
let loaded = false;
let onSelectUser = null;

function currentFilters() {
  return {
    q: ($("ue-dir-q")?.value || "").trim(),
    status: $("ue-dir-status")?.value || "all",
    userType: $("ue-dir-type")?.value || "all",
    ou: $("ue-dir-ou")?.value || "",
    staleDays: $("ue-dir-stale")?.value || "",
    missing: $("ue-dir-missing")?.value || "",
    includeNonPerson: Boolean($("ue-dir-non-person")?.checked),
    includeExcludedOus: Boolean($("ue-dir-excluded-ous")?.checked),
  };
}

function formatAge(days) {
  if (days == null) return "Never";
  if (days === 0) return "Today";
  if (days === 1) return "1 day";
  if (days < 60) return `${days} days`;
  if (days < 730) return `${Math.round(days / 30)} mo`;
  return `${Math.round(days / 365)} yr`;
}

function formatCacheAge(seconds) {
  if (seconds == null) return "";
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  return `${Math.round(minutes / 60)} h ago`;
}

function displayValue(row, col) {
  if (col === "enabled") return row.enabled ? "Yes" : "No";
  if (col === "user_type") return row.user_type ? row.user_type[0].toUpperCase() + row.user_type.slice(1) : "";
  if (col === "last_logon") return formatAge(row.last_logon_days);
  if (col === "when_created") return row.when_created ? row.when_created.slice(0, 10) : "";
  return cellText(row[col]);
}

/** Full value for the cell tooltip — the grid truncates, the title should not. */
function titleValue(row, col) {
  if (col === "last_logon") return row.last_logon || "No sign-in on record";
  if (col === "when_created") return row.when_created || "";
  if (col === "ou") return row.distinguished_name || row.ou;
  return displayValue(row, col);
}

function columns() {
  return applySavedColumnOrder(GRID_KEY, COLUMNS.map(([key]) => key));
}

function widthStyle(col) {
  return widthStyleFor(GRID_KEY, col);
}

function renderHead(cols) {
  const head = $("ue-dir-sheet-head");
  if (!head) return;
  const sortMark = (key) => (sortKey === key ? (sortOrder === "asc" ? " ▲" : " ▼") : "");
  head.innerHTML = `<tr>${cols.map((col) => headerCellHtml({
    col,
    label: COLUMN_LABELS.get(col) || col,
    gridId: GRID_KEY,
    sortMark: sortMark(col),
    frozen: FROZEN_COLS.has(col),
    escape: escapeHtml,
  })).join("")}</tr>`;

  head.querySelectorAll("th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (sortKey === key) sortOrder = sortOrder === "asc" ? "desc" : "asc";
      else {
        sortKey = key;
        sortOrder = "asc";
      }
      offset = 0;
      load().catch((err) => showToast(String(err), "error"));
    });
    wireColumnDrag(th, GRID_KEY, cols, render);
    wireColumnResize(th, GRID_KEY, $("ue-dir-sheet"));
  });
}

function renderBody(cols) {
  const body = $("ue-dir-sheet-body");
  if (!body) return;
  body.innerHTML = "";

  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="${cols.length}" class="px-3 py-14 text-center text-slate-500">`
      + "No accounts match these filters.</td></tr>";
    return;
  }

  rows.forEach((row) => {
    const tr = document.createElement("tr");
    tr.className = "cursor-pointer";
    tr.title = "Open this account in the user detail card";
    tr.innerHTML = cols.map((col) => {
      const frozen = FROZEN_COLS.has(col) ? " grid-col-frozen" : "";
      const text = displayValue(row, col);
      const hint = titleValue(row, col);
      return `<td class="${frozen.trim()}" data-col="${escapeHtml(col)}"${widthStyle(col)}`
        + ` title="${escapeHtml(hint)}">${escapeHtml(text)}</td>`;
    }).join("");
    tr.addEventListener("click", () => {
      if (!row.distinguished_name) {
        showToast("That row has no distinguished name to open.", "error");
        return;
      }
      onSelectUser?.({ dn: row.distinguished_name });
    });
    body.appendChild(tr);
  });
}

function renderPager() {
  const label = $("ue-dir-page-label");
  const prev = $("ue-dir-prev-btn");
  const next = $("ue-dir-next-btn");
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  if (label) {
    label.textContent = total
      ? `Showing ${offset + 1}–${Math.min(offset + rows.length, total)} of ${total} (page ${page}/${pages})`
      : "No rows";
  }
  if (prev) prev.disabled = offset <= 0;
  if (next) next.disabled = offset + limit >= total;
}

function render() {
  const cols = columns();
  renderHead(cols);
  renderBody(cols);
  renderPager();
}

function renderOuFilter(facets) {
  const select = $("ue-dir-ou");
  if (!select) return;
  const previous = select.value;
  const options = (facets?.ou || [])
    .map((entry) => {
      const dn = ouDns[entry.value] || "";
      if (!dn) return "";
      return `<option value="${escapeHtml(dn)}">${escapeHtml(entry.value)} (${entry.count})</option>`;
    })
    .join("");
  select.innerHTML = `<option value="">All OUs</option>${options}`;
  // Keep the operator's choice across reloads even when the facet list shifts.
  if (previous && select.querySelector(`option[value="${CSS.escape(previous)}"]`)) {
    select.value = previous;
  }
}

function renderNotice(result) {
  const el = $("ue-dir-notice");
  if (!el) return;
  const parts = [];
  if (result.non_person_excluded) {
    parts.push(`${result.non_person_excluded} service account(s) hidden`);
  }
  if (result.excluded_ou_count) {
    parts.push(`${result.excluded_ou_count} account(s) in excluded OUs hidden`);
  }
  if (!parts.length) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.classList.remove("hidden");
  el.textContent = `${parts.join(" · ")} — use the checkboxes above to include them.`;
}

function renderCacheState(result) {
  const el = $("ue-dir-cache");
  if (!el) return;
  const scanned = Number(result.scanned_total || 0).toLocaleString();
  el.textContent = result.cached
    ? `${scanned} accounts scanned ${formatCacheAge(result.cache_age_seconds)} (cached)`
    : `${scanned} accounts scanned just now`;
  el.title = `Search base ${result.search_base}`;
}

async function load({ refresh = false } = {}) {
  const filters = currentFilters();
  const result = await fetchAdDirectory({
    ...filters,
    sort: sortKey,
    order: sortOrder,
    offset,
    limit,
    refresh,
  });

  rows = result.rows || [];
  total = Number(result.total || 0);
  offset = Number(result.offset || 0);
  limit = Number(result.limit || limit);
  ouDns = result.ou_dns || {};

  const count = $("ue-dir-count");
  if (count) count.textContent = `${total.toLocaleString()} matching`;

  renderOuFilter(result.facets);
  renderCacheState(result);
  renderNotice(result);
  render();
  loaded = true;
}

function reload(button) {
  offset = 0;
  const run = () => load().catch((err) => showToast(String(err), "error"));
  return button ? withLoading(button, run) : run();
}

function scheduleReload() {
  if (filterTimer) clearTimeout(filterTimer);
  filterTimer = setTimeout(() => reload(), FILTER_DEBOUNCE_MS);
}

/** Load on first view only — the scan is expensive and the cache is shared. */
export async function onDirectoryShown() {
  if (loaded) return;
  try {
    await load();
  } catch (err) {
    const body = $("ue-dir-sheet-body");
    if (body) {
      body.innerHTML = `<tr><td colspan="${COLUMNS.length}" class="px-3 py-10 text-center text-slate-500">`
        + `${escapeHtml(String(err))}</td></tr>`;
    }
    showToast(String(err), "error");
  }
}

export function wireDirectory({ onSelect } = {}) {
  onSelectUser = onSelect;

  $("ue-dir-q")?.addEventListener("input", scheduleReload);
  for (const id of ["ue-dir-status", "ue-dir-type", "ue-dir-ou", "ue-dir-stale", "ue-dir-missing"]) {
    $(id)?.addEventListener("change", () => reload());
  }
  for (const id of ["ue-dir-non-person", "ue-dir-excluded-ous"]) {
    $(id)?.addEventListener("change", () => reload());
  }

  $("ue-dir-page-size")?.addEventListener("change", (event) => {
    limit = Number(event.target.value) || 100;
    reload();
  });

  $("ue-dir-prev-btn")?.addEventListener("click", () => {
    offset = Math.max(0, offset - limit);
    load().catch((err) => showToast(String(err), "error"));
  });
  $("ue-dir-next-btn")?.addEventListener("click", () => {
    if (offset + limit >= total) return;
    offset += limit;
    load().catch((err) => showToast(String(err), "error"));
  });

  $("ue-dir-refresh-btn")?.addEventListener("click", (event) => {
    offset = 0;
    withLoading(event.currentTarget, () => load({ refresh: true })).catch((err) => (
      showToast(String(err), "error")
    ));
  });

  $("ue-dir-reset-cols-btn")?.addEventListener("click", () => {
    clearColPrefs(GRID_KEY);
    render();
    showToast("Column layout reset", "info");
  });
}
