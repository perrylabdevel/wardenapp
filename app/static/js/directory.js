// Users → Directory: browse and filter AD accounts, then click through to the
// detail card. Browsing is read-only; the bulk actions on a selection (proxy
// heal, disable, delete) run behind the same dry-run, permission, and typed
// confirmation gates the detail card uses.
//
// See docs/FUTURE-USERS-DIRECTORY.md.

import {
  bulkHealAdUserProxies,
  deleteAdAccounts,
  directoryExportUrl,
  enableAdAccounts,
  fetchAdDirectory,
  fetchBannerEmailStatus,
  fillUcidFromBanner,
  migrateStudentPilotBatch,
  postBannerStudentEmailBatch,
  runRemediation,
  sendPilotMigrationNotice,
} from "./api.js";
import { CONFIRMED, accountRows, confirmAction, showCopyFallback } from "./confirm-dialog.js";
import {
  $,
  applyAccountDeleteGate,
  applyPermissionGate,
  applyPilotNoticeSendGate,
  applySsoSendGate,
  paintGate,
  runJobActivity,
  showToast,
  withLoading,
} from "./ui.js";
import {
  readSsoOptions,
  resetSsoControls,
  runSsoDispatch,
  wireSsoAddressMode,
} from "./sso-dispatch.js";
import { onSnapshotRefreshed } from "./system-rail.js";
import { escapeHtml, formatRelativeAge } from "./format.js";
import { registerRestoreOuSelect, setDiscoveredOus } from "./restore-ou.js";
import {
  applySavedColumnOrder,
  cellText,
  clearColPrefs,
  headerCellHtml,
  widthStyleFor,
  wireColumnDrag,
  wireColumnResize,
} from "./grid.js";
import {
  filterIsActive,
  tagHtml,
  toggleSelectFilter,
  toggleTextFilter,
  wireTagFilters,
} from "./tags.js";

const GRID_KEY = "directory.cols.v1";
const FROZEN_COLS = new Set(["display_name"]);
const FILTER_DEBOUNCE_MS = 200;

const COLUMNS = [
  ["display_name", "Display name"],
  ["sam_account_name", "SAM"],
  ["mail", "Mail"],
  ["user_principal_name", "UPN"],
  ["extension_attribute3", "ID (ext3)"],
  ["extension_attribute9", "UCID (ext9)"],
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
let filterTimer = null;
let loaded = false;
let onSelectUser = null;
// Keyed by DN so a selection survives paging — bulk actions send explicit DNs,
// never "everything that matches", so carrying it across pages stays safe.
let selected = new Map();

// Mirrors _ID_ANYWHERE_RE in app/transform/paste_list.py. Kept in step by
// tests/test_frontend_wiring.py, because a browser that extracted a different
// set from the same paste than the server would filter on would be a silent
// disagreement about which accounts the operator is looking at.
const CAMPUS_ID_RE = /\b(?:V\d{6,}|\d{9})\b/gi;

/** Every campus ID in pasted text, deduped in order, plus the lines with none. */
function extractCampusIds(text) {
  const seen = new Set();
  const ids = [];
  const unmatched = [];
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const found = line.match(CAMPUS_ID_RE);
    if (!found) {
      unmatched.push(line);
      continue;
    }
    for (const value of found) {
      const id = value.toUpperCase();
      if (seen.has(id)) continue;
      seen.add(id);
      ids.push(id);
    }
  }
  return { ids, unmatched };
}

// The pasted list currently narrowing the grid, or empty.
let pastedIds = [];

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
    ids: pastedIds.join(","),
  };
}

/**
 * Say what the pasted list is doing to the grid, and what it could not find.
 *
 * The unmatched line is the point of this: an ID that found nobody and an ID
 * nobody pasted look identical in a grid, and the first is the one that means
 * a student has no account — which is usually why the list was sent.
 */
function renderPasteState(unmatchedIds) {
  const state = $("ue-dir-paste-state");
  if (!state) return;
  if (!pastedIds.length) {
    state.classList.add("hidden");
    state.textContent = "";
    return;
  }
  const missing = Array.isArray(unmatchedIds) ? unmatchedIds : [];
  const found = pastedIds.length - missing.length;
  const parts = [`Showing ${found} of ${pastedIds.length} pasted ID(s).`];
  if (missing.length) {
    parts.push(`No account for: ${missing.join(", ")}`);
  }
  state.textContent = parts.join(" ");
  state.classList.remove("hidden");
}

function formatAge(days) {
  if (days == null) return "Never";
  if (days === 0) return "Today";
  if (days === 1) return "1 day";
  if (days < 60) return `${days} days`;
  if (days < 730) return `${Math.round(days / 30)} mo`;
  return `${Math.round(days / 365)} yr`;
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

/**
 * The three columns holding a controlled vocabulary rather than free text.
 *
 * Each maps to a filter that is already on the toolbar above the grid, so a
 * click narrows the directory the same way the select does — see js/tags.js.
 * `filter` is the *select's* value, not the cell's text: the Enabled column
 * prints "Yes", and the control it drives says "enabled".
 */
function tagCellHtml(row, col) {
  if (col === "enabled") {
    const value = row.enabled ? "enabled" : "disabled";
    return tagHtml(value, {
      label: row.enabled ? "Yes" : "No",
      tone: row.enabled ? "ok" : "neutral",
      filter: value,
      active: filterIsActive($("ue-dir-status"), value),
      kind: "status",
    });
  }
  if (col === "user_type") {
    if (!row.user_type) return "";
    return tagHtml(row.user_type, {
      label: displayValue(row, col),
      tone: "neutral",
      filter: row.user_type,
      active: filterIsActive($("ue-dir-type"), row.user_type),
      kind: "type",
    });
  }
  if (col === "last_sign_in" && row.last_sign_in_state === "no_cloud_account") {
    // Not a filter target — there is no control for it — but it is a finding
    // rather than a date, and it should not read like one.
    return tagHtml("Not in M365", { tone: "warn", filter: null });
  }
  return "";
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
        const hint = titleValue(row, col);
        const body = tagCellHtml(row, col) || escapeHtml(displayValue(row, col));
        return `<td class="${frozen.trim()}" data-col="${escapeHtml(col)}"${widthStyle(col)}`
          + ` title="${escapeHtml(hint)}">${body}</td>`;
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

    tr.addEventListener("click", (event) => {
      // A tag is a filter, not a row. wireTagFilters stops the click, but that
      // listener is on the table and this one is on the row it bubbles through
      // first, so the row has to check for itself.
      if (event.target.closest("button.grid-tag")) return;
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
    commits: true,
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
    { commits: true },
  );
  // Dry run stays available while the send switch is off: seeing which of a
  // selection would even receive one is how an operator decides to ask for it.
  applyPermissionGate($("ue-dir-sso-dry-btn"), "notification.send", {
    enabledTitle: "Show which of the selected accounts would be emailed, and where — sends nothing",
    roleHint: "Operator and above",
  });
  applySsoSendGate(
    $("ue-dir-sso-send-btn"),
    "Email the SSO handout to the selected accounts",
  );
  applyPermissionGate($("ue-dir-pilot-notice-dry-btn"), "notification.send", {
    enabledTitle: "Show the new address each selected student would be told — sends nothing",
    roleHint: "Operator and above",
  });
  applyPilotNoticeSendGate(
    $("ue-dir-pilot-notice-send-btn"),
    "Email each selected student their new @students address and username",
  );
  // Last, because they read the current selection to decide whether a live
  // button is still armed by the dry-run that was run for it.
  syncPilotMigrateControls();
  syncBannerBatchControls();
}

function selectedRows() {
  return [...selected.values()];
}

function clearSelection() {
  selected.clear();
  // The Banner plan describes the accounts that were selected, so it goes with
  // them — the same reason the SSO destination below does.
  bannerBatchPreview = null;
  pilotMigratePreview = null;
  // The bulk bar's options describe the batch that was selected, so they go
  // with it. Keeping a typed address across a cleared selection is how the
  // *next* batch inherits the last one's destination.
  resetSsoControls({
    selectId: "ue-dir-sso-mode",
    addressId: "ue-dir-sso-address",
    addressWrapId: "ue-dir-sso-address-wrap",
  });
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
    ? `${scanned} accounts scanned ${formatRelativeAge(result.cache_age_seconds)} (cached)`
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

  renderPasteState(result.unmatched_ids);
  renderOuFilter(result.facets);
  setDiscoveredOus(ouDns);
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
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Heal proxy addresses on ${chosen.length} account${chosen.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "Proxy addresses are replaced with the expected set derived from each account's name.",
      rows: accountRows(chosen, { tone: "warn" }),
      notes: ["Stale aliases are not kept in a bulk run — use the single-user editor to preserve them."],
      phrase: "HEAL",
      confirmLabel: `Heal ${chosen.length}`,
    });
    if (choice !== CONFIRMED) return;
  }

  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: `Heal ${chosen.length} account${chosen.length === 1 ? "" : "s"}`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Healing…",
      work: () => bulkHealAdUserProxies({
        distinguishedNames: chosen.map((row) => row.distinguished_name),
        dryRun,
      }),
      after: async (result) => {
        openJobReport(result.job_id);
        if (!dryRun) {
          clearSelection();
          await load();
        }
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Healing…" });
}

async function runBulkDisable(dryRun, button) {
  const chosen = requireSelection();
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Disable ${chosen.length} AD account${chosen.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "Each account is disabled and moved to the DISABLED OU. Reversible.",
      rows: accountRows(chosen, { tone: "warn" }),
      phrase: "DISABLE",
      confirmLabel: `Disable ${chosen.length}`,
    });
    if (choice !== CONFIRMED) return;
  }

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
    const data = await runJobActivity({
      title: `Disable ${chosen.length} account${chosen.length === 1 ? "" : "s"}`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Disabling…",
      work: () => runRemediation({ actions, dryRun, targetOu: "" }),
      after: async (result) => {
        openJobReport(result.job_id);
        if (!dryRun) {
          clearSelection();
          await load();
        }
      },
    });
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
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Enable ${chosen.length} AD account${chosen.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: `Accounts are enabled and ${where}.`,
      rows: accountRows(chosen, { tone: "warn" }),
      phrase: "ENABLE",
      confirmLabel: `Enable ${chosen.length}`,
    });
    if (choice !== CONFIRMED) return;
  }

  const accounts = chosen.map((row) => ({
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: "DIRECTORY_SELECTION",
  }));

  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: `Enable ${chosen.length} account${chosen.length === 1 ? "" : "s"}`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Enabling…",
      work: () => enableAdAccounts({ accounts, targetOu, dryRun }),
      after: async (result) => {
        openJobReport(result.job_id);
        if (!dryRun) {
          clearSelection();
          await load();
        }
      },
    });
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
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Delete ${chosen.length} AD account${chosen.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "The accounts and their addresses are removed from Active Directory.",
      rows: accountRows(chosen, { tone: "crit" }),
      notes: [
        "This cannot be undone from Warden. Recovery depends on the AD Recycle Bin.",
        "The matching Entra accounts go on the next sync.",
        "Disable instead if you may want them back.",
      ],
      phrase: "DELETE",
      // Never skipped by the admin opt-out. That toggle is for confirmations of
      // things that can be done again; this one cannot be undone from Warden.
      suppressible: false,
      confirmLabel: `Delete ${chosen.length}`,
    });
    if (choice !== CONFIRMED) return;
  }

  const accounts = chosen.map((row) => ({
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: "DIRECTORY_SELECTION",
  }));

  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: `Delete ${chosen.length} account${chosen.length === 1 ? "" : "s"}`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Deleting…",
      work: () => deleteAdAccounts({ accounts, dryRun, confirm: "DELETE" }),
      after: async (result) => {
        openJobReport(result.job_id);
        if (!dryRun) {
          clearSelection();
          await load();
        }
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Deleting…" });
}

/**
 * Email the SSO handout to everyone in the selection.
 *
 * The rows go over as they are — the server re-reads each DN from AD, so a
 * grid row that is a scan-cache minute or two old cannot send someone a handout
 * naming a username they no longer have.
 */
async function runBulkSsoDispatch(dryRun, button) {
  const chosen = requireSelection();
  await runSsoDispatch({
    accounts: chosen.map((row) => ({
      distinguished_name: row.distinguished_name,
      display_name: row.display_name || "",
      extension_attribute3: row.extension_attribute3 || "",
      extension_attribute1: row.extension_attribute1 || "",
      sam_account_name: row.sam_account_name || "",
      mail: row.mail || "",
      user_principal_name: row.user_principal_name || "",
      category: "DIRECTORY_SELECTION",
    })),
    options: readSsoOptions({
      selectId: "ue-dir-sso-mode",
      addressId: "ue-dir-sso-address",
    }),
    dryRun,
    button,
  });
}

/**
 * Fill extensionAttribute9 from Banner for the selection.
 *
 * Banner holds a UCID for everyone it knows, so the value AD is missing already
 * exists in the system of record. Reading it from there beats matching a
 * spreadsheet against an export by hand, and cannot transcribe a digit wrong.
 *
 * Deliberately not armed by a dry-run the way the Banner post is. This writes
 * one attribute, only where AD has none, and reverses by clearing it — where a
 * Banner post ends addresses and moves preferred flags in the system of record.
 * The dry run is offered and worth taking; requiring it here would be ceremony.
 */
async function runBulkUcidFill(dryRun, button) {
  const chosen = requireSelection();
  const withoutUcid = chosen.filter((row) => !String(row.extension_attribute9 || "").trim());
  const already = chosen.length - withoutUcid.length;

  if (!dryRun) {
    const choice = await confirmAction({
      title: `Fill UCID on ${chosen.length} account${chosen.length === 1 ? "" : "s"}`,
      tier: "medium",
      intent: "extensionAttribute9 is read from Banner and written to AD.",
      rows: accountRows(chosen, { tone: "warn" }),
      notes: [
        "Only accounts with no UCID are written. One that already holds a different "
        + "value is reported as a conflict and left alone.",
        ...(already
          ? [`${already} of these already carry a UCID and will not be overwritten.`]
          : []),
      ],
      phrase: "FILL",
      confirmLabel: `Fill ${withoutUcid.length || chosen.length}`,
    });
    if (choice !== CONFIRMED) return null;
  }

  return withLoading(button, async () => {
    const data = await runJobActivity({
      title: dryRun ? "UCID fill (dry run)" : "Fill UCID from Banner",
      dryRun,
      activeLabel: dryRun ? "Asking Banner…" : "Filling UCIDs…",
      work: () => fillUcidFromBanner({
        distinguishedNames: chosen.map((row) => row.distinguished_name),
        dryRun,
      }),
      after: async (result) => {
        openJobReport(result.job_id);
        if (!dryRun) await load();
      },
    });
    const counts = data.summary || {};
    const conflicts = Number(counts.CONFLICT || 0);
    if (conflicts) {
      showToast(
        `${conflicts} account(s) hold a different UCID than Banner — see the report`,
        "warning",
      );
    }
    return data;
  }, { loadingLabel: dryRun ? "Asking Banner…" : "Filling…" });
}

// ---------- Banner (SIS) batch post ----------

// ---------- @students.mvsu.edu migration ----------

// The dry-run the live Migrate button is armed by: which accounts, with which
// "Only notified" choice, and the counts read off its rows.
let pilotMigratePreview = null;

function pilotSelection() {
  return requireSelection();
}

function pilotMigrateSignature(chosen, requireNotice) {
  return `${requireNotice ? "notified" : "all"}|`
    + chosen.map((row) => String(row.distinguished_name).toLowerCase()).sort().join("|");
}

function pilotRequireNotice() {
  return Boolean($("ue-dir-pilot-require-notice")?.checked);
}

function pilotMigrateArmed() {
  if (!pilotMigratePreview) return false;
  const chosen = selectedRows().filter((row) => row.distinguished_name);
  return chosen.length > 0
    && pilotMigrateSignature(chosen, pilotRequireNotice()) === pilotMigratePreview.signature;
}

/**
 * Arm "Migrate to @students" only behind a dry run of this exact selection.
 *
 * The dry run is where the new addresses are read — the grid shows today's —
 * and a migration changes every selected student's sign-in. Changing the
 * selection or the "Only notified" box disarms it.
 */
function syncPilotMigrateControls() {
  applyPermissionGate($("ue-dir-pilot-migrate-dry-btn"), "user.update", {
    enabledTitle: "Show each selected student's new address, username and kept alias — writes nothing",
    roleHint: "Observer and above",
  });
  const live = $("ue-dir-pilot-migrate-btn");
  if (!live) return;
  if (!pilotMigrateArmed()) {
    paintGate(live, "Run the migration dry-run for this selection first");
    return;
  }
  applyPermissionGate(live, "user.update", {
    enabledTitle: "Change the selected students' sign-in, mail and username to @students.mvsu.edu",
    roleHint: "Observer and above",
    commits: true,
  });
}

function countByStatus(jobRows) {
  const counts = {};
  for (const row of jobRows || []) {
    const status = String(row.status || "UNKNOWN");
    counts[status] = (counts[status] || 0) + 1;
  }
  return counts;
}

function describeCounts(counts) {
  return Object.entries(counts)
    .sort((a, b) => b[1] - a[1])
    .map(([status, n]) => `${n} ${status}`)
    .join(", ") || "no rows";
}

/**
 * Tell each selected student, at the address they read today, what their new
 * address and username will be. A sent notice reserves that address so the
 * migration assigns exactly it.
 */
async function runBulkPilotNotice(dryRun, button) {
  const chosen = pilotSelection();
  const effectiveDate = String($("ue-dir-pilot-date")?.value || "").trim();
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Email ${chosen.length} student${chosen.length === 1 ? "" : "s"} their new address`,
      tier: "high",
      intent: effectiveDate
        ? `Each student is told their new @students.mvsu.edu address and username, switching ${effectiveDate}.`
        : "Each student is told their new @students.mvsu.edu address and username. No date is given — the message says \"soon\".",
      rows: accountRows(chosen, { tone: "warn" }),
      notes: [
        "Sent to each account's current campus mailbox. Mail cannot be recalled.",
        "The address in each notice is reserved; the migration will assign exactly it.",
        "Run the dry run first to read the addresses in the report.",
      ],
      phrase: "SEND",
      confirmLabel: `Send ${chosen.length}`,
    });
    if (choice !== CONFIRMED) return null;
  }

  return withLoading(button, async () => {
    const data = await runJobActivity({
      title: dryRun ? "Address notice (dry run)" : "Send address notice",
      dryRun,
      activeLabel: dryRun ? "Planning addresses…" : "Sending notices…",
      work: () => sendPilotMigrationNotice({
        distinguishedNames: chosen.map((row) => row.distinguished_name),
        effectiveDate,
        dryRun,
      }),
      after: async (result) => openJobReport(result.job_id),
    });
    const counts = countByStatus(data.rows);
    showToast(
      `${dryRun ? "Notice dry-run" : "Notices"}: ${describeCounts(counts)}. See the report.`,
      counts.FAILED ? "error" : "info",
    );
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Sending…" });
}

/**
 * Move the selected students to @students.mvsu.edu: new UPN, mail and
 * username, the old address kept as an alias. Live runs only behind a matching
 * dry run.
 */
async function runBulkPilotMigrate(dryRun, button) {
  const chosen = pilotSelection();
  const requireNotice = pilotRequireNotice();
  if (!dryRun) {
    if (!pilotMigrateArmed()) throw new Error("Run the migration dry-run for this selection first.");
    const plan = pilotMigratePreview.counts;
    const ready = plan.DRY_MIGRATE || 0;
    const notes = [
      "Sign-in name, email and username change. The old @mvsu.edu address keeps receiving mail.",
      "Students sign in with the new address from the next sync onward.",
    ];
    const skipped = chosen.length - ready;
    if (skipped > 0) {
      notes.push(`${skipped} account(s) the dry run could not move are skipped again — see its report.`);
    }
    const choice = await confirmAction({
      title: `Migrate ${ready} student${ready === 1 ? "" : "s"} to @students.mvsu.edu`,
      tier: "high",
      intent: `From the dry run: ${describeCounts(plan)}.`,
      rows: accountRows(chosen, { tone: "warn" }),
      notes,
      phrase: "MIGRATE",
      confirmLabel: `Migrate ${ready}`,
    });
    if (choice !== CONFIRMED) return null;
  }

  return withLoading(button, async () => {
    const data = await runJobActivity({
      title: dryRun ? "Migrate to @students (dry run)" : "Migrate to @students",
      dryRun,
      activeLabel: dryRun ? "Planning…" : "Migrating…",
      work: () => migrateStudentPilotBatch({
        distinguishedNames: chosen.map((row) => row.distinguished_name),
        dryRun,
        requireNotice,
      }),
      after: async (result) => {
        openJobReport(result.job_id);
        if (!dryRun) {
          clearSelection();
          await load();
        }
      },
    });
    const counts = countByStatus(data.rows);
    if (dryRun) {
      pilotMigratePreview = { signature: pilotMigrateSignature(chosen, requireNotice), counts };
      syncPilotMigrateControls();
      showToast(`Migration dry-run: ${describeCounts(counts)}. Read the report before migrating.`, "info");
    } else {
      pilotMigratePreview = null;
      showToast(
        `Migration: ${describeCounts(counts)}`,
        counts.FAILED ? "error" : "success",
      );
    }
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Migrating…" });
}

// What /api/banner/student-email/status answered, or null. The controls stay
// hidden until it says this install can post at all.
let bannerStatus = null;
// The dry-run the live button is armed by: the selection it was run for, and
// the counts read off its rows.
let bannerBatchPreview = null;

/**
 * What a Banner post would send for this selection, and what it cannot.
 *
 * Two kinds of account are dropped rather than sent. An account with no campus
 * ID has nothing to match a Banner person on; one with no mail has nothing to
 * post. Both are ordinary in a directory selection — an unfiltered page carries
 * plenty of each — and sending either would fail the whole request at the API's
 * own field validation, taking the accounts that *were* postable down with it.
 */
function bannerBatchRows(chosen) {
  const rows = [];
  const noId = [];
  const noMail = [];
  for (const row of chosen) {
    const studentId = String(row.extension_attribute3 || "").trim();
    const emailAddress = String(row.mail || "").trim().toLowerCase();
    if (!studentId) {
      noId.push(row);
      continue;
    }
    if (!emailAddress) {
      noMail.push(row);
      continue;
    }
    rows.push({ student_id: studentId.toUpperCase(), email_address: emailAddress });
  }
  return { rows, noId, noMail };
}

/** The selection a preview belongs to, as the pairs it would actually post. */
function bannerBatchSignature(rows) {
  return rows
    .map((row) => `${row.student_id}=${row.email_address}`)
    .sort()
    .join("|");
}

function bannerBatchArmed() {
  if (!bannerBatchPreview) return false;
  const { rows } = bannerBatchRows(selectedRows().filter((row) => row.distinguished_name));
  return rows.length > 0 && bannerBatchSignature(rows) === bannerBatchPreview.signature;
}

/**
 * Show the Banner controls, and arm the live one only behind a matching dry-run.
 *
 * The single-account panel enforces the same rule, and a batch needs it more,
 * not less: the grid shows AD, and what a post disturbs in Banner — an address
 * it ends, a preferred flag it moves — is not on screen anywhere until the
 * dry-run reports it. Changing the selection therefore disarms the button,
 * because the plan was computed for different people.
 */
function syncBannerBatchControls() {
  const ucidGroup = $("ue-dir-ucid-group");
  // The UCID fill reads Banner directly, so it needs the Oracle backend rather
  // than merely "some Banner integration" — the ORDS path exposes one email
  // endpoint and cannot answer this at all.
  const canReadBanner = bannerStatus?.backend === "oracle";
  ucidGroup?.classList.toggle("hidden", !canReadBanner);
  ucidGroup?.classList.toggle("flex", canReadBanner);
  if (canReadBanner) {
    applyPermissionGate($("ue-dir-ucid-dry-btn"), "user.update", {
      enabledTitle: "Show which selected accounts Banner has a UCID for — writes nothing",
      roleHint: "Observer and above",
    });
    applyPermissionGate($("ue-dir-ucid-btn"), "user.update", {
      enabledTitle: "Write each missing extensionAttribute9 from Banner",
      roleHint: "Observer and above",
      commits: true,
    });
  }

  const group = $("ue-dir-banner-group");
  const configured = Boolean(bannerStatus?.configured);
  group?.classList.toggle("hidden", !configured);
  group?.classList.toggle("flex", configured);
  if (!configured) return;

  const label = $("ue-dir-banner-label");
  if (label) {
    label.textContent = `Banner ${bannerStatus.email_type_code || "?"}`;
    label.title =
      `Posts each selected account's mail address to Banner as its `
      + `${bannerStatus.email_type_code || "student"} email, matched on the campus ID `
      + `(${bannerStatus.dsn || bannerStatus.endpoint_url || "Banner"}).`;
  }

  applyPermissionGate($("ue-dir-banner-dry-btn"), "user.update", {
    enabledTitle: "Show what posting the selected accounts would do in Banner — writes nothing",
    roleHint: "Observer and above",
  });

  const live = $("ue-dir-banner-btn");
  if (!live) return;
  if (!bannerBatchArmed()) {
    live.disabled = true;
    live.title = "Run the Banner dry-run for this selection first";
    return;
  }
  applyPermissionGate(live, "user.update", {
    enabledTitle: "Write the selected accounts' addresses onto their Banner records",
    roleHint: "Observer and above",
    commits: true,
  });
}

async function loadBannerStatus() {
  try {
    bannerStatus = await fetchBannerEmailStatus();
  } catch {
    bannerStatus = null;
  }
  syncBannerBatchControls();
}

/** The counts that make an aggregate plan readable, off the dry-run's rows. */
function summarizeBannerRows(jobRows) {
  const summary = { insert: 0, update: 0, noChange: 0, failed: 0, ends: [] };
  for (const row of jobRows) {
    if (row.status === "FAILED") summary.failed += 1;
    else if (row.banner_action === "INSERT") summary.insert += 1;
    else if (row.banner_action === "UPDATE") summary.update += 1;
    // A backend that reports no action still reports whether it changed
    // anything; counting that as "already correct" would understate the write.
    else if (row.changed) summary.update += 1;
    else summary.noChange += 1;
    for (const ended of row.superseded_emails || []) {
      summary.ends.push(`${row.student_id}: ${ended}`);
    }
  }
  return summary;
}

function bannerSkipNotes({ noId, noMail }) {
  const notes = [];
  if (noId.length) {
    notes.push(
      `${noId.length} selected account${noId.length === 1 ? " has" : "s have"} no campus ID and `
      + "cannot be matched in Banner — skipped.",
    );
  }
  if (noMail.length) {
    notes.push(
      `${noMail.length} selected account${noMail.length === 1 ? " has" : "s have"} no mail address `
      + "to post — skipped.",
    );
  }
  return notes;
}

/**
 * Post every selected account's mail address to Banner, matched on campus ID.
 *
 * The addresses come off the grid rather than being typed, because a batch has
 * no single address to type — the whole point is that each account carries its
 * own. That makes the grid's freshness part of the write: the rows are as new
 * as the scan cache, so a stale one posts an address the account no longer has.
 * The dry-run is what closes that gap, since it reads Banner and reports the
 * plan per student before anything is written.
 */
async function runBulkBannerPost(dryRun, button) {
  const chosen = requireSelection();
  const { rows, noId, noMail } = bannerBatchRows(chosen);
  const skipped = bannerSkipNotes({ noId, noMail });

  if (!rows.length) {
    throw new Error(
      "None of the selected accounts can be posted to Banner: "
      + (skipped.join(" ") || "no campus ID and mail address between them."),
    );
  }
  const cap = Number(bannerStatus?.max_batch_rows || 500);
  if (rows.length > cap) {
    throw new Error(`A Banner batch is limited to ${cap} rows; ${rows.length} are selected.`);
  }

  if (!dryRun) {
    if (!bannerBatchArmed()) {
      throw new Error("Run the Banner dry-run for this selection first.");
    }
    const plan = bannerBatchPreview.summary;
    const notes = [
      "Banner is the system of record; AD reads downstream of it.",
      ...skipped,
    ];
    if (plan.ends.length) {
      notes.push(`Ends an address already on file for ${plan.ends.length} student(s).`);
    }
    if (plan.failed) {
      notes.push(`${plan.failed} row(s) failed the dry-run and will fail again.`);
    }
    const choice = await confirmAction({
      title: `Post ${rows.length} address${rows.length === 1 ? "" : "es"} to Banner`,
      tier: "high",
      intent:
        `${plan.insert} new ${bannerStatus?.email_type_code || "student"} row(s), `
        + `${plan.update} updated, ${plan.noChange} already correct.`,
      rows: accountRows(
        chosen.filter((row) => row.extension_attribute3 && row.mail),
        { tone: "warn" },
      ),
      notes,
      phrase: "CONFIRM",
      confirmLabel: `Post ${rows.length}`,
    });
    if (choice !== CONFIRMED) return null;
  }

  return withLoading(button, async () => {
    const data = await runJobActivity({
      title: dryRun ? "Banner post (dry run)" : "Post to Banner",
      dryRun,
      activeLabel: dryRun ? "Checking Banner…" : "Posting to Banner…",
      work: () => postBannerStudentEmailBatch({ rows, dryRun, confirm: "CONFIRM" }),
      after: async (result) => {
        openJobReport(result.job_id);
      },
    });
    const summary = summarizeBannerRows(data.rows || []);
    if (dryRun) {
      bannerBatchPreview = { signature: bannerBatchSignature(rows), summary };
      const detail = [
        `${summary.insert} new`,
        `${summary.update} updated`,
        `${summary.noChange} unchanged`,
        ...(summary.failed ? [`${summary.failed} failed`] : []),
      ].join(", ");
      showToast(`Banner dry-run: ${detail}. Read the report before posting.`, "info");
    } else {
      // The write makes its own plan stale — those rows are no longer the rows
      // in Banner — so the next live run needs a fresh dry-run.
      bannerBatchPreview = null;
      const posted = summary.insert + summary.update;
      showToast(
        `Posted ${posted} to Banner`
        + (summary.failed ? `, ${summary.failed} failed — see the report` : ""),
        summary.failed ? "error" : "success",
      );
    }
    syncBannerBatchControls();
    return data;
  }, { loadingLabel: dryRun ? "Checking Banner…" : "Posting…" });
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
    showCopyFallback(text, { title: `Copy ${chosen.length} row${chosen.length === 1 ? "" : "s"}` });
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
    // Inline only, deliberately. This failure has a home — the grid that would
    // have held the rows — and a toast on top of it says the same sentence
    // twice, once in the place it belongs and once in a corner that times out.
    // The toasts elsewhere in this file stay: they report actions the operator
    // just took, which have no inline surface of their own.
    const body = $("ue-dir-sheet-body");
    if (body) {
      body.innerHTML = `<tr><td colspan="${COLUMNS.length}" class="px-3 py-10 text-center text-slate-500">`
        + `${escapeHtml(String(err))}</td></tr>`;
    }
  }
}

const ACTION_TAB_KEY = "warden.directory.actionTab";

/**
 * The selection bar shows one action group at a time, chosen by a tab strip.
 *
 * Tabs are built from the panels' `data-label`, so adding an action group is
 * adding a panel in index.html. A panel with `data-requires` names an inner
 * element that other code shows or hides (UCID, Banner — only when their
 * integration is configured); its tab follows that element, watched so a
 * status that arrives later still adds the tab. The chosen tab is remembered
 * per browser — it is a convenience, so a storage failure only forgets it.
 */
function initActionTabs() {
  const strip = $("ue-dir-action-tabs");
  const panels = [...document.querySelectorAll("#ue-dir-selection-bar .dir-action-panel")];
  if (!strip || !panels.length) return;
  let active = "";
  try {
    active = localStorage.getItem(ACTION_TAB_KEY) || "";
  } catch {
    active = "";
  }
  const available = (panel) => {
    const gate = panel.dataset.requires;
    return !gate || !$(gate)?.classList.contains("hidden");
  };
  const render = () => {
    const usable = panels.filter(available);
    if (!usable.some((panel) => panel.dataset.panel === active)) {
      active = usable[0]?.dataset.panel || "";
    }
    strip.innerHTML = "";
    for (const panel of usable) {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.role = "tab";
      tab.className = "workspace-tab-item";
      const selectedTab = panel.dataset.panel === active;
      tab.classList.toggle("workspace-tab-item-active", selectedTab);
      tab.setAttribute("aria-selected", selectedTab ? "true" : "false");
      tab.textContent = panel.dataset.label || panel.dataset.panel;
      tab.addEventListener("click", () => {
        active = panel.dataset.panel;
        try {
          localStorage.setItem(ACTION_TAB_KEY, active);
        } catch {
          /* remembered for this page only */
        }
        render();
      });
      strip.appendChild(tab);
    }
    for (const panel of panels) {
      panel.classList.toggle("is-active", panel.dataset.panel === active && available(panel));
    }
  };
  const watcher = new MutationObserver(render);
  for (const panel of panels) {
    const gate = panel.dataset.requires && $(panel.dataset.requires);
    if (gate) watcher.observe(gate, { attributes: true, attributeFilter: ["class"] });
  }
  render();
}

export function wireDirectory({ onSelect } = {}) {
  onSelectUser = onSelect;
  initActionTabs();

  // Tags drive the selects on the toolbar. "all" rather than "" is the cleared
  // value here — these two selects have no empty option, so toggling a tag off
  // has to land on the one that means "do not narrow".
  wireTagFilters($("ue-dir-sheet"), (value, kind) => {
    const select = kind === "type" ? $("ue-dir-type") : $("ue-dir-status");
    if (!toggleSelectFilter(select, value, { emptyValue: "all" })) {
      toggleTextFilter($("ue-dir-q"), value);
    }
    offset = 0;
    reload();
  });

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

  // This screen's "Refresh" was a global AD + M365 re-fetch wearing a local
  // label. The System rail owns that now; here we just re-read the grid when
  // the rail tells us the snapshot changed.
  onSnapshotRefreshed(() => {
    offset = 0;
    return load();
  });

  const bulk = (handler) => (event) => handler(event.currentTarget).catch((err) => (
    showToast(String(err), "error")
  ));
  $("ue-dir-heal-dry-btn")?.addEventListener("click", bulk((btn) => runBulkHeal(true, btn)));
  $("ue-dir-heal-btn")?.addEventListener("click", bulk((btn) => runBulkHeal(false, btn)));
  $("ue-dir-disable-dry-btn")?.addEventListener("click", bulk((btn) => runBulkDisable(true, btn)));
  $("ue-dir-disable-btn")?.addEventListener("click", bulk((btn) => runBulkDisable(false, btn)));
  registerRestoreOuSelect($("ue-dir-enable-ou"));
  $("ue-dir-enable-dry-btn")?.addEventListener("click", bulk((btn) => runBulkEnable(true, btn)));
  $("ue-dir-enable-btn")?.addEventListener("click", bulk((btn) => runBulkEnable(false, btn)));
  $("ue-dir-delete-dry-btn")?.addEventListener("click", bulk((btn) => runBulkDelete(true, btn)));
  $("ue-dir-delete-btn")?.addEventListener("click", bulk((btn) => runBulkDelete(false, btn)));
  wireSsoAddressMode({ selectId: "ue-dir-sso-mode", addressWrapId: "ue-dir-sso-address-wrap" });
  $("ue-dir-sso-dry-btn")?.addEventListener("click", bulk((btn) => runBulkSsoDispatch(true, btn)));
  $("ue-dir-sso-send-btn")?.addEventListener("click", bulk((btn) => runBulkSsoDispatch(false, btn)));
  $("ue-dir-pilot-notice-dry-btn")?.addEventListener("click", bulk((btn) => runBulkPilotNotice(true, btn)));
  $("ue-dir-pilot-notice-send-btn")?.addEventListener("click", bulk((btn) => runBulkPilotNotice(false, btn)));
  $("ue-dir-pilot-migrate-dry-btn")?.addEventListener("click", bulk((btn) => runBulkPilotMigrate(true, btn)));
  $("ue-dir-pilot-migrate-btn")?.addEventListener("click", bulk((btn) => runBulkPilotMigrate(false, btn)));
  $("ue-dir-pilot-require-notice")?.addEventListener("change", () => syncPilotMigrateControls());
  $("ue-dir-ucid-dry-btn")?.addEventListener("click", bulk((btn) => runBulkUcidFill(true, btn)));
  $("ue-dir-ucid-btn")?.addEventListener("click", bulk((btn) => runBulkUcidFill(false, btn)));
  $("ue-dir-banner-dry-btn")?.addEventListener("click", bulk((btn) => runBulkBannerPost(true, btn)));
  $("ue-dir-banner-btn")?.addEventListener("click", bulk((btn) => runBulkBannerPost(false, btn)));
  // Asked once: whether Banner is reachable is a property of the install, not
  // of the selection. The controls stay hidden until it answers.
  loadBannerStatus();
  // Gated twice on purpose. Permissions arrive from `/api/auth/me` after the
  // page wires itself, so a gate applied only here would paint before the
  // answer and leave the button enabled for someone who may not use it.
  const gateExport = () => applyPermissionGate($("ue-dir-export-btn"), "user.export", {
    enabledTitle: "Download every account matching these filters as CSV",
    roleHint: "Operator and above",
  });
  gateExport();
  window.addEventListener("warden:identity-configured", gateExport);
  $("ue-dir-export-btn")?.addEventListener("click", () => {
    // Navigate rather than fetch: the attachment header only becomes a saved
    // file if the browser goes to the URL. Same idiom as the Jobs index export.
    window.location.href = directoryExportUrl({
      ...currentFilters(),
      sort: sortKey,
      order: sortOrder,
    });
  });
  const gateImportExport = () => applyPermissionGate($("ue-dir-export-import-btn"), "user.export", {
    enabledTitle: "Download the matched accounts in the importer's own columns, ready to fill in",
    roleHint: "Operator and above",
  });
  gateImportExport();
  window.addEventListener("warden:identity-configured", gateImportExport);
  $("ue-dir-export-import-btn")?.addEventListener("click", () => {
    const filters = currentFilters();
    // The importer reads one layout per file, so the layout is the Type filter
    // rather than a separate choice to keep in step with it. Refusing here
    // names the fix; the server refuses too, but only after a download starts.
    if (filters.userType !== "student" && filters.userType !== "staff") {
      showToast(
        "Set the Type filter to student or staff first — an import file carries one layout.",
        "warning",
      );
      return;
    }
    window.location.href = directoryExportUrl({
      ...filters,
      sort: sortKey,
      order: sortOrder,
      layout: filters.userType,
    });
  });
  $("ue-dir-paste-btn")?.addEventListener("click", () => {
    const panel = $("ue-dir-paste-panel");
    const opening = panel?.classList.contains("hidden");
    panel?.classList.toggle("hidden");
    if (opening) $("ue-dir-paste-input")?.focus();
  });
  $("ue-dir-paste-input")?.addEventListener("input", (event) => {
    const { ids, unmatched } = extractCampusIds(event.target.value);
    const hint = $("ue-dir-paste-hint");
    if (!hint) return;
    if (!ids.length) {
      hint.textContent = event.target.value.trim()
        ? "No campus IDs found — expected V followed by digits, or nine digits."
        : "";
      return;
    }
    hint.textContent = `${ids.length} ID(s) found`
      + (unmatched.length ? `, ${unmatched.length} line(s) with none` : "");
  });
  $("ue-dir-paste-apply-btn")?.addEventListener("click", () => {
    const { ids } = extractCampusIds($("ue-dir-paste-input")?.value || "");
    if (!ids.length) {
      showToast("No campus IDs found in the pasted text", "warning");
      return;
    }
    pastedIds = ids;
    // The pasted list is the whole point of this view, so it must not fight the
    // filters left over from whatever was on screen before — an ID excluded by
    // a stale "Missing mail" would read as "this student has no account".
    const status = $("ue-dir-status");
    const type = $("ue-dir-type");
    const stale = $("ue-dir-stale");
    const missing = $("ue-dir-missing");
    const search = $("ue-dir-q");
    if (status) status.value = "all";
    if (type) type.value = "all";
    if (stale) stale.value = "";
    if (missing) missing.value = "";
    if (search) search.value = "";
    // Disabled and service accounts are exactly who turns up in a "cannot log
    // in" list, so a paste looks everywhere rather than in the default view.
    const nonPerson = $("ue-dir-non-person");
    const excluded = $("ue-dir-excluded-ous");
    if (nonPerson) nonPerson.checked = true;
    if (excluded) excluded.checked = true;
    $("ue-dir-paste-panel")?.classList.add("hidden");
    offset = 0;
    clearSelection();
    load().catch((err) => showToast(String(err), "error"));
  });
  $("ue-dir-paste-clear-btn")?.addEventListener("click", () => {
    pastedIds = [];
    const input = $("ue-dir-paste-input");
    if (input) input.value = "";
    const hint = $("ue-dir-paste-hint");
    if (hint) hint.textContent = "";
    offset = 0;
    clearSelection();
    load().catch((err) => showToast(String(err), "error"));
  });
  $("ue-dir-copy-btn")?.addEventListener("click", bulk(() => copySelectionTsv()));
  $("ue-dir-clear-selection-btn")?.addEventListener("click", clearSelection);

  $("ue-dir-reset-cols-btn")?.addEventListener("click", () => {
    clearColPrefs(GRID_KEY);
    render();
    showToast("Column layout reset", "info");
  });
}
