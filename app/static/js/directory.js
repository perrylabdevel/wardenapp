// Users → Directory: browse and filter AD accounts, then click through to the
// detail card. Browsing is read-only; the bulk actions on a selection (proxy
// heal, disable, delete) run behind the same dry-run, permission, and typed
// confirmation gates the detail card uses.
//
// See docs/FUTURE-USERS-DIRECTORY.md.

import {
  bulkHealAdUserProxies,
  deleteAdAccounts,
  enableAdAccounts,
  fetchAdDirectory,
  runRemediation,
} from "./api.js?v=36";
import {
  $,
  applyAccountDeleteGate,
  applyPermissionGate,
  confirmHighImpact,
  escapeHtml,
  showToast,
  withLoading,
} from "./ui.js?v=50";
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
  // Combined AD + M365. last_logon is still on the row for anyone who
  // specifically means "authenticated on-prem", but it is the wrong default:
  // it never moves for someone who only uses Outlook Web and Teams.
  ["last_sign_in", "Last sign-in"],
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
// From the server config summary: the OUs an account is normally imported into,
// and the one it was retired to. Both shape the restore list — the process OUs
// are the usual destination, and offering to "restore" into DISABLED is absurd.
let processOus = {};
let disabledOu = "";
let filterTimer = null;
let loaded = false;
let onSelectUser = null;
// Keyed by DN so a selection survives paging — bulk actions send explicit DNs,
// never "everything that matches", so carrying it across pages stays safe.
let selected = new Map();

/**
 * Server config the restore-OU list needs. Called once, from app.js.
 *
 * It re-renders rather than only storing: a deep link into Users starts the
 * directory load before /api/config answers, so the first list was built
 * without the configured OUs and without knowing which OU to leave out.
 */
export function configureDirectory(config) {
  processOus = config?.ous || {};
  disabledOu = (config?.ad_audit?.disabled_ou || "").trim();
  renderRestoreOuOptions();
}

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

/**
 * Last sign-in from either directory, with the source appended.
 *
 * "Not in M365" is kept distinct from "Never": an account with no cloud object
 * was never synced, which is a different fact from a synced account nobody uses
 * — and the two want different remedies.
 */
function formatSignIn(row) {
  if (row.last_sign_in_state === "no_cloud_account") return "Not in M365";
  if (row.last_sign_in_days == null) return "Never";
  const source = row.last_sign_in_source === "m365" ? " · M365" : " · AD";
  return `${formatAge(row.last_sign_in_days)}${source}`;
}

function displayValue(row, col) {
  if (col === "enabled") return row.enabled ? "Yes" : "No";
  if (col === "user_type") return row.user_type ? row.user_type[0].toUpperCase() + row.user_type.slice(1) : "";
  if (col === "last_sign_in") return formatSignIn(row);
  if (col === "last_logon") return formatAge(row.last_logon_days);
  if (col === "when_created") return row.when_created ? row.when_created.slice(0, 10) : "";
  return cellText(row[col]);
}

/** Full value for the cell tooltip — the grid truncates, the title should not. */
function titleValue(row, col) {
  if (col === "last_sign_in") {
    if (row.last_sign_in_state === "no_cloud_account") {
      return "No matching Entra object — this account was never synced to M365";
    }
    if (!row.last_sign_in) return "No sign-in on record in AD or M365";
    const which = row.last_sign_in_source === "m365" ? "M365 sign-in" : "AD logon";
    return `${row.last_sign_in} (${which})`;
  }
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
  const allOnPageSelected = rows.length > 0 && rows.every((row) => selected.has(row.distinguished_name));
  head.innerHTML = `<tr><th class="grid-col-check">`
    + `<input type="checkbox" id="ue-dir-select-page" class="theme-control rounded"`
    + `${allOnPageSelected ? " checked" : ""} title="Select every row on this page" /></th>`
    + `${cols.map((col) => headerCellHtml({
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

  $("ue-dir-select-page")?.addEventListener("change", (event) => {
    for (const row of rows) {
      if (event.target.checked) selected.set(row.distinguished_name, row);
      else selected.delete(row.distinguished_name);
    }
    render();
  });
}

function renderBody(cols) {
  const body = $("ue-dir-sheet-body");
  if (!body) return;
  body.innerHTML = "";

  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="${cols.length + 1}" class="px-3 py-14 text-center text-slate-500">`
      + "No accounts match these filters.</td></tr>";
    return;
  }

  rows.forEach((row) => {
    const dn = row.distinguished_name;
    const isSelected = selected.has(dn);
    const tr = document.createElement("tr");
    tr.className = "cursor-pointer";
    if (isSelected) tr.classList.add("grid-row-selected");
    tr.title = "Open this account in the user detail card";
    tr.innerHTML = `<td class="grid-col-check">`
      + `<input type="checkbox" class="ue-dir-row-check theme-control rounded"${isSelected ? " checked" : ""} />`
      + `</td>`
      + cols.map((col) => {
        const frozen = FROZEN_COLS.has(col) ? " grid-col-frozen" : "";
        const text = displayValue(row, col);
        const hint = titleValue(row, col);
        return `<td class="${frozen.trim()}" data-col="${escapeHtml(col)}"${widthStyle(col)}`
          + ` title="${escapeHtml(hint)}">${escapeHtml(text)}</td>`;
      }).join("");

    const check = tr.querySelector(".ue-dir-row-check");
    check?.addEventListener("click", (event) => event.stopPropagation());
    check?.addEventListener("change", (event) => {
      if (event.target.checked) selected.set(dn, row);
      else selected.delete(dn);
      tr.classList.toggle("grid-row-selected", event.target.checked);
      renderSelectionBar();
      syncSelectAllCheckbox();
    });

    tr.addEventListener("click", () => {
      if (!dn) {
        showToast("That row has no distinguished name to open.", "error");
        return;
      }
      onSelectUser?.({ dn });
    });
    body.appendChild(tr);
  });
}

function syncSelectAllCheckbox() {
  const box = $("ue-dir-select-page");
  if (box) box.checked = rows.length > 0 && rows.every((row) => selected.has(row.distinguished_name));
}

function renderSelectionBar() {
  const bar = $("ue-dir-selection-bar");
  const count = $("ue-dir-selection-count");
  if (!bar) return;
  const total = selected.size;
  bar.classList.toggle("hidden", total === 0);
  bar.classList.toggle("flex", total > 0);
  if (count) {
    const onPage = rows.filter((row) => selected.has(row.distinguished_name)).length;
    count.textContent = total === onPage
      ? `${total} selected`
      : `${total} selected (${onPage} on this page)`;
  }
  applyPermissionGate($("ue-dir-enable-dry-btn"), "user.enable", {
    enabledTitle: "Rehearse enabling the selected accounts — writes nothing",
    roleHint: "Operator and above",
  });
  applyPermissionGate($("ue-dir-enable-btn"), "user.enable", {
    enabledTitle: "Enable the selected accounts and move them to the chosen OU",
    roleHint: "Operator and above",
  });
  // Delete stays on screen whether or not it is available — the config switch
  // and the ad.delete permission both explain themselves on hover.
  applyAccountDeleteGate(
    $("ue-dir-delete-dry-btn"),
    "Rehearse deleting the selected accounts — writes nothing",
  );
  applyAccountDeleteGate(
    $("ue-dir-delete-btn"),
    "Delete the selected accounts from Active Directory — cannot be undone",
  );
}

function selectedRows() {
  return [...selected.values()];
}

function clearSelection() {
  selected.clear();
  render();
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
  renderSelectionBar();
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

/**
 * The OUs an account can be restored into.
 *
 * The configured process OUs come first because that is where a returning
 * account almost always belongs; everything else the scan actually saw follows,
 * so an install with its own layout is not stuck. The DISABLED OU is left out —
 * "restore" into the OU it is being rescued from is not a destination.
 */
function renderRestoreOuOptions() {
  const select = $("ue-dir-enable-ou");
  if (!select) return;
  const previous = select.value;
  const seen = new Set();
  const option = (dn, label) => {
    const key = dn.trim().toLowerCase();
    if (!dn.trim() || seen.has(key)) return "";
    if (disabledOu && key === disabledOu.toLowerCase()) return "";
    seen.add(key);
    return `<option value="${escapeHtml(dn)}">${escapeHtml(label)}</option>`;
  };

  const configured = [
    option(processOus.student || "", `Student process OU — ${processOus.student || ""}`),
    option(processOus.staff || "", `Staff process OU — ${processOus.staff || ""}`),
  ].filter(Boolean).join("");
  const discovered = Object.entries(ouDns)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, dn]) => option(dn, name))
    .filter(Boolean)
    .join("");

  select.innerHTML = `<option value="">Leave in current OU</option>`
    + (configured ? `<optgroup label="Configured">${configured}</optgroup>` : "")
    + (discovered ? `<optgroup label="Seen in the directory">${discovered}</optgroup>` : "");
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
  renderRestoreOuOptions();
  renderCacheState(result);
  renderNotice(result);
  render();
  loaded = true;
}

// ---------- bulk actions ----------

function openJobReport(jobId) {
  if (jobId) window.dispatchEvent(new CustomEvent("warden:open-job", { detail: { jobId } }));
}

function requireSelection() {
  const chosen = selectedRows().filter((row) => row.distinguished_name);
  if (!chosen.length) throw new Error("Select at least one account.");
  return chosen;
}

async function runBulkHeal(dryRun, button) {
  const chosen = requireSelection();
  if (!dryRun && !confirmHighImpact(
    `Replace proxy addresses on ${chosen.length} account(s) with the expected set? `
    + "Stale aliases are not kept in a bulk run.",
    { phrase: "HEAL" },
  )) return;

  await withLoading(button, async () => {
    const data = await bulkHealAdUserProxies({
      distinguishedNames: chosen.map((row) => row.distinguished_name),
      dryRun,
    });
    showToast(
      dryRun ? `Dry-run heal planned for ${chosen.length} account(s)` : `Healed ${chosen.length} account(s)`,
      dryRun ? "info" : "success",
    );
    openJobReport(data.job_id);
    if (!dryRun) {
      clearSelection();
      await load();
    }
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Healing…" });
}

async function runBulkDisable(dryRun, button) {
  const chosen = requireSelection();
  if (!dryRun && !confirmHighImpact(
    `Disable ${chosen.length} AD account(s) and move them to the DISABLED OU?`,
    { phrase: "DISABLE" },
  )) return;

  const actions = chosen.map((row) => ({
    action: "DISABLE",
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: "DIRECTORY_SELECTION",
  }));

  await withLoading(button, async () => {
    const data = await runRemediation({ actions, dryRun, targetOu: "" });
    showToast(
      dryRun ? `Dry-run disable planned for ${chosen.length} account(s)` : `Disabled ${chosen.length} account(s)`,
      dryRun ? "info" : "success",
    );
    openJobReport(data.job_id);
    if (!dryRun) {
      clearSelection();
      await load();
    }
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Disabling…" });
}

/**
 * Re-enable the selected accounts, and move them where the operator chose.
 *
 * The undo for Disable. The OU is a deliberate question rather than a default:
 * AD does not record where an account was retired from, so Warden cannot know,
 * and an enabled account left sitting in the DISABLED OU is its own kind of
 * wrong — hidden from the grid by `ad_audit.exclude_ous` while perfectly able
 * to sign in.
 */
async function runBulkEnable(dryRun, button) {
  const chosen = requireSelection();
  const targetOu = $("ue-dir-enable-ou")?.value || "";
  const where = targetOu ? `and move them to ${targetOu}` : "and leave them in their current OU";
  if (!dryRun && !confirmHighImpact(
    `Enable ${chosen.length} AD account(s) ${where}?`,
    { phrase: "ENABLE" },
  )) return;

  const accounts = chosen.map((row) => ({
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: "DIRECTORY_SELECTION",
  }));

  await withLoading(button, async () => {
    const data = await enableAdAccounts({ accounts, targetOu, dryRun });
    showToast(
      dryRun ? `Dry-run enable planned for ${chosen.length} account(s)` : `Enabled ${chosen.length} account(s)`,
      dryRun ? "info" : "success",
    );
    openJobReport(data.job_id);
    if (!dryRun) {
      clearSelection();
      await load();
    }
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Enabling…" });
}

/**
 * Delete the selected accounts outright.
 *
 * The same gates as everywhere else: admin-tier `ad.delete`, the
 * `remediation.allow_account_delete` config switch, and a typed confirmation.
 * The dry run is worth taking — it validates every DN against AD and reports
 * what it would remove without writing.
 */
async function runBulkDelete(dryRun, button) {
  const chosen = requireSelection();
  if (!dryRun && !confirmHighImpact(
    `Delete ${chosen.length} AD account(s)?\n\nThis cannot be undone from Warden. Recovery depends on the `
    + "AD Recycle Bin, and the matching Entra accounts go on the next sync. Disable instead if you may want "
    + "them back.",
    { phrase: "DELETE" },
  )) return;

  const accounts = chosen.map((row) => ({
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: "DIRECTORY_SELECTION",
  }));

  await withLoading(button, async () => {
    const data = await deleteAdAccounts({ accounts, dryRun, confirm: "DELETE" });
    showToast(
      dryRun ? `Dry-run delete planned for ${chosen.length} account(s)` : `Deleted ${chosen.length} account(s)`,
      dryRun ? "info" : "success",
    );
    openJobReport(data.job_id);
    if (!dryRun) {
      clearSelection();
      await load();
    }
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Deleting…" });
}

async function copySelectionTsv() {
  const chosen = requireSelection();
  const cols = columns();
  const header = cols.map((col) => COLUMN_LABELS.get(col) || col).join("\t");
  const lines = chosen.map((row) => cols.map((col) => displayValue(row, col)).join("\t"));
  const text = [header, ...lines].join("\n");
  try {
    await navigator.clipboard.writeText(text);
    showToast(`${chosen.length} row(s) copied`, "success");
  } catch {
    window.prompt("Copy the selected rows:", text);
  }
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

  const bulk = (handler) => (event) => handler(event.currentTarget).catch((err) => (
    showToast(String(err), "error")
  ));
  $("ue-dir-heal-dry-btn")?.addEventListener("click", bulk((btn) => runBulkHeal(true, btn)));
  $("ue-dir-heal-btn")?.addEventListener("click", bulk((btn) => runBulkHeal(false, btn)));
  $("ue-dir-disable-dry-btn")?.addEventListener("click", bulk((btn) => runBulkDisable(true, btn)));
  $("ue-dir-disable-btn")?.addEventListener("click", bulk((btn) => runBulkDisable(false, btn)));
  $("ue-dir-enable-dry-btn")?.addEventListener("click", bulk((btn) => runBulkEnable(true, btn)));
  $("ue-dir-enable-btn")?.addEventListener("click", bulk((btn) => runBulkEnable(false, btn)));
  $("ue-dir-delete-dry-btn")?.addEventListener("click", bulk((btn) => runBulkDelete(true, btn)));
  $("ue-dir-delete-btn")?.addEventListener("click", bulk((btn) => runBulkDelete(false, btn)));
  $("ue-dir-copy-btn")?.addEventListener("click", bulk(() => copySelectionTsv()));
  $("ue-dir-clear-selection-btn")?.addEventListener("click", clearSelection);

  $("ue-dir-reset-cols-btn")?.addEventListener("click", () => {
    clearColPrefs(GRID_KEY);
    render();
    showToast("Column layout reset", "info");
  });
}
