/**
 * AD Recycle Bin workspace mode for the Users source pane.
 * The mode button lives in index.html; this module injects the results panel
 * and wires search / restore actions.
 */

import {
  getAdRecycleBinStatus,
  restoreAdRecycle,
  searchAdRecycleBin,
  waitForRecycleRestore,
} from "./api-recycle.js";
import { escapeHtml } from "./format.js";
import { CONFIRMED, DRY_RUN, accountRows, confirmAction } from "./confirm-dialog.js";
import {
  $,
  applyPermissionGate,
  canCommit,
  runWithActivity,
  setWorkspace,
  showToast,
  withLoading,
} from "./ui.js";
import { tagHtml } from "./tags.js";

const AD_RECYCLE_VIEW = "ad.recycle.view";
const AD_RESTORE = "ad.restore";

let statusLoaded = false;
let searchMax = 25;
let rows = [];
const selected = new Map();

function applyRecycleGates({ hasSelection = selected.size > 0 } = {}) {
  applyPermissionGate(document.getElementById("user-editor-mode-recycle"), AD_RECYCLE_VIEW, {
    enabledTitle: "Search deleted AD accounts (on-prem Recycle Bin)",
    roleHint: "Warden.Reader+",
  });
  applyPermissionGate(document.getElementById("ad-recycle-search-btn"), AD_RECYCLE_VIEW, {
    enabledTitle: "Search deleted accounts",
    roleHint: "Warden.Reader+",
  });

  const restoreBtn = document.getElementById("ad-recycle-restore-btn");
  const dryBtn = document.getElementById("ad-recycle-dry-btn");
  applyPermissionGate(restoreBtn, AD_RESTORE, {
    enabledTitle: "Restore selected accounts from the AD Recycle Bin",
    roleHint: "Warden.Admin",
    commits: true,
  });
  applyPermissionGate(dryBtn, AD_RESTORE, {
    enabledTitle: "Preview restore without writing",
    roleHint: "Warden.Admin",
  });

  if (!hasSelection) {
    for (const btn of [restoreBtn, dryBtn]) {
      if (!btn || btn.disabled) continue;
      btn.disabled = true;
      btn.title = "Select one or more accounts.";
    }
  }
}

let uiWired = false;

function wireUi() {
  if (uiWired) return;
  uiWired = true;

  document.getElementById("user-editor-mode-recycle")?.addEventListener("click", () => setRecycleMode(true));
  document.getElementById("ad-recycle-search-btn")?.addEventListener("click", () => runSearch());
  document.getElementById("ad-recycle-restore-btn")?.addEventListener("click", () => runRestore(false));
  document.getElementById("ad-recycle-dry-btn")?.addEventListener("click", () => runRestore(true));
  document.getElementById("ad-recycle-body")?.addEventListener("change", onRowToggle);
  document.getElementById("ad-recycle-body")?.addEventListener("click", onRowClick);

  for (const id of [
    "user-editor-mode-directory",
    "user-editor-mode-find",
    "user-editor-mode-lookup",
    "user-editor-mode-create",
    "user-editor-mode-duplicates",
  ]) {
    document.getElementById(id)?.addEventListener("click", () => setRecycleMode(false));
  }

  window.addEventListener("warden:identity-configured", () => {
    applyRecycleGates({ hasSelection: selected.size > 0 });
  });

  applyRecycleGates({ hasSelection: false });

  window.addEventListener("warden:open-ad-recycle", (event) => {
    openAdRecycleSearch(event.detail || {});
  });
}

function injectUi() {
  if (!document.getElementById("user-editor-mode-recycle")) return;

  const master = document.getElementById("user-editor-master");
  if (!master) return;
  if (document.getElementById("user-editor-recycle-panel")) {
    wireUi();
    return;
  }

  const panel = document.createElement("section");
  panel.id = "user-editor-recycle-panel";
  panel.className = "panel hidden min-h-0 flex-1 flex-col gap-2 p-3 lg:p-4";
  panel.style.minHeight = "320px";
  panel.innerHTML = `
    <div class="flex flex-wrap items-end gap-3">
      <div class="flex min-w-[12rem] flex-1 flex-col gap-1">
        <label class="field-label" for="ad-recycle-query">Search deleted accounts</label>
        <input id="ad-recycle-query" type="search" class="field-input" placeholder="Leave blank to list recent deletions" />
      </div>
      <div class="flex flex-col gap-1">
        <label class="field-label" for="ad-recycle-mode">Match</label>
        <select id="ad-recycle-mode" class="field-input field-input-compact">
          <option value="query">Any field</option>
          <option value="ext3">Campus ID</option>
          <option value="sam">SAM</option>
          <option value="mail">Mail</option>
          <option value="upn">UPN</option>
        </select>
      </div>
      <button type="button" id="ad-recycle-search-btn" class="btn btn-primary">Search</button>
    </div>
    <p id="ad-recycle-status" class="text-[11px] text-slate-500"></p>
    <div class="flex flex-wrap items-center gap-2">
      <button type="button" id="ad-recycle-restore-btn" class="btn btn-secondary text-xs" disabled>Restore selected</button>
      <button type="button" id="ad-recycle-dry-btn" class="btn btn-secondary text-xs" disabled>Dry run restore</button>
      <span id="ad-recycle-selection" class="text-xs text-slate-500"></span>
    </div>
    <div class="min-h-0 flex-1 overflow-auto rounded-md border border-slate-800">
      <table id="ad-recycle-table" class="w-full text-sm">
        <thead class="sticky top-0 bg-slate-900/95 text-left text-xs text-slate-400">
          <tr>
            <th class="px-2 py-2 w-8"></th>
            <th class="px-2 py-2">Status</th>
            <th class="px-2 py-2">Name</th>
            <th class="px-2 py-2">Campus ID</th>
            <th class="px-2 py-2">SAM</th>
            <th class="px-2 py-2">Mail</th>
            <th class="px-2 py-2">Deleted</th>
            <th class="px-2 py-2">Last parent</th>
          </tr>
        </thead>
        <tbody id="ad-recycle-body">
          <tr><td colspan="8" class="px-3 py-10 text-center text-slate-500">Search for a deleted account, or leave blank to list recent deletions.</td></tr>
        </tbody>
      </table>
    </div>
    <aside id="ad-recycle-inspector" class="hidden rounded-md border border-slate-800 bg-slate-950/40 p-3 text-xs text-slate-300"></aside>
  `;
  master.appendChild(panel);
  wireUi();
}

const USER_EDITOR_PANELS = [
  "user-editor-directory-panel",
  "user-editor-find-panel",
  "user-editor-lookup-panel",
  "user-editor-create-panel",
  "user-editor-duplicates-panel",
];

function setRecycleMode(active) {
  const panel = document.getElementById("user-editor-recycle-panel");
  const btn = document.getElementById("user-editor-mode-recycle");
  if (!panel || !btn) return;
  panel.classList.toggle("hidden", !active);
  panel.classList.toggle("flex", active);
  btn.classList.toggle("btn-primary", active);
  btn.classList.toggle("btn-secondary", !active);
  if (active) {
    for (const panelId of USER_EDITOR_PANELS) {
      const other = document.getElementById(panelId);
      other?.classList.add("hidden");
      other?.classList.remove("flex");
    }
    for (const id of [
      "user-editor-mode-directory",
      "user-editor-mode-find",
      "user-editor-mode-lookup",
      "user-editor-mode-create",
      "user-editor-mode-duplicates",
    ]) {
      const otherBtn = document.getElementById(id);
      otherBtn?.classList.remove("btn-primary");
      otherBtn?.classList.add("btn-secondary");
    }
    $("user-editor-detail-column")?.classList.add("hidden");
    $("user-editor-detail-column")?.classList.remove("flex");
    $("user-editor-divider")?.classList.add("hidden");
    $("user-editor-divider")?.classList.remove("flex");
    applyRecycleGates({ hasSelection: selected.size > 0 });
    if (!statusLoaded) loadStatus().catch((err) => showToast(String(err), "error"));
  }
}

async function loadStatus() {
  const data = await getAdRecycleBinStatus();
  statusLoaded = true;
  searchMax = Number(data.search_max) || 25;
  const queryInput = document.getElementById("ad-recycle-query");
  if (queryInput) {
    queryInput.placeholder = `Leave blank to list up to ${searchMax} recent deletions`;
  }
  const el = document.getElementById("ad-recycle-status");
  if (!el) return;
  const enabled = data.enabled ? "enabled" : "not enabled";
  const restore = data.restore_enabled ? "restore on" : "restore off";
  el.textContent = `Forest recycle bin ${enabled}; ${restore}. ${data.message || ""}`.trim();
  updateActionButtons();
}

function updateActionButtons() {
  const count = selected.size;
  const sel = document.getElementById("ad-recycle-selection");
  if (sel) sel.textContent = count ? `${count} selected` : "";
  applyRecycleGates({ hasSelection: count > 0 });
}

function recycleTagHtml(value) {
  const key = String(value ?? "").trim().toUpperCase();
  if (key === "AD_DELETED") {
    return tagHtml("SOFT_DELETED").replaceAll("SOFT_DELETED", "AD_DELETED");
  }
  return tagHtml(value);
}

function renderRows() {
  const body = document.getElementById("ad-recycle-body");
  if (!body) return;
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="8" class="px-3 py-10 text-center text-slate-500">No deleted accounts matched.</td></tr>`;
    return;
  }
  body.innerHTML = rows.map((row) => {
    const guid = row.object_guid || "";
    const checked = selected.has(guid) ? "checked" : "";
    const days = row.days_since_deleted ?? "";
    return `
      <tr class="hover:bg-slate-800/40" data-guid="${escapeHtml(guid)}">
        <td class="px-2 py-2"><input type="checkbox" data-guid="${escapeHtml(guid)}" ${checked} /></td>
        <td class="px-2 py-2">${recycleTagHtml(row.category || row.status || "AD_DELETED")}</td>
        <td class="px-2 py-2 text-slate-200">${escapeHtml(row.display_name || "")}</td>
        <td class="px-2 py-2 font-mono text-xs">${escapeHtml(row.extension_attribute3 || "")}</td>
        <td class="px-2 py-2 font-mono text-xs">${escapeHtml(row.sam_account_name || "")}</td>
        <td class="px-2 py-2 font-mono text-xs">${escapeHtml(row.mail || row.user_principal_name || "")}</td>
        <td class="px-2 py-2 text-xs text-slate-400">${escapeHtml(days !== "" ? `${days}d` : "")}</td>
        <td class="px-2 py-2 text-xs text-slate-500">${escapeHtml(row.last_known_parent || row.target_ou || "")}</td>
      </tr>`;
  }).join("");
}

function onRowToggle(event) {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || input.type !== "checkbox") return;
  const guid = input.dataset.guid || "";
  if (!guid) return;
  if (input.checked) {
    const row = rows.find((r) => r.object_guid === guid);
    if (row) selected.set(guid, row);
  } else {
    selected.delete(guid);
  }
  updateActionButtons();
}

function onRowClick(event) {
  const tr = event.target.closest("tr[data-guid]");
  if (!tr) return;
  const guid = tr.getAttribute("data-guid") || "";
  const row = rows.find((r) => r.object_guid === guid);
  const inspector = document.getElementById("ad-recycle-inspector");
  if (!inspector || !row) return;
  inspector.classList.remove("hidden");
  inspector.innerHTML = `
    <p class="font-semibold text-slate-200">${escapeHtml(row.display_name || "Deleted account")}</p>
    <p class="mt-1 font-mono text-[11px] text-slate-500">${escapeHtml(row.distinguished_name || "")}</p>
    <p class="mt-2">${escapeHtml(row.details || "")}</p>
    <p class="mt-1 text-slate-500">GUID: <span class="font-mono">${escapeHtml(row.object_guid || "")}</span></p>
  `;
}

function formatSearchResultNote(summary, resultCount) {
  const total = Number(summary?.TOTAL_DELETED);
  if (summary?.LIST_ALL && total > resultCount) {
    return `Showing first ${resultCount} of ${total}`;
  }
  if (summary?.LIST_ALL && total > 0) {
    return `Listed ${resultCount} deleted account(s)`;
  }
  return `${resultCount} result(s)`;
}

async function runSearch() {
  const query = document.getElementById("ad-recycle-query")?.value || "";
  const mode = document.getElementById("ad-recycle-mode")?.value || "query";
  const listAll = !query.trim();
  const btn = document.getElementById("ad-recycle-search-btn");
  await withLoading(btn, async () => {
    await runWithActivity(
      listAll ? "AD Recycle Bin list" : "AD Recycle Bin search",
      [{ id: "search", label: listAll ? "List deleted objects" : "Query deleted objects" }],
      async ({ setPhase }) => {
        setPhase("search", "active", listAll ? "Listing…" : "Searching…");
        const data = await searchAdRecycleBin({ query, mode });
        rows = data.rows || [];
        selected.clear();
        renderRows();
        updateActionButtons();
        const summary = data.summary || {};
        const note = formatSearchResultNote(summary, rows.length);
        const statusEl = document.getElementById("ad-recycle-status");
        if (statusEl && summary.LIST_ALL) {
          const base = statusEl.textContent.split("·")[0].trim();
          statusEl.textContent = `${base} · ${note}`;
        }
        if (listAll) {
          showToast(note, rows.length ? "success" : "info");
        }
        setPhase("search", "done", note);
      },
    );
  });
}

async function runRestore(dryRun) {
  const accounts = [...selected.values()];
  if (!accounts.length) return;
  const actionBtn = dryRun
    ? document.getElementById("ad-recycle-dry-btn")
    : document.getElementById("ad-recycle-restore-btn");
  if (actionBtn?.disabled) return;
  if (!dryRun && !canCommit()) {
    showToast("Training mode — use dry run or get write.execute.", "error");
    return;
  }
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Restore ${accounts.length} account${accounts.length === 1 ? "" : "s"} from the AD Recycle Bin`,
      tier: "high",
      intent: "Objects return to their last known parent OU in Active Directory.",
      rows: accountRows(accounts.map((a) => ({
        display_name: a.display_name,
        mail: a.mail || a.user_principal_name,
        distinguished_name: a.distinguished_name,
      })), { tone: "ok" }),
      confirmLabel: `Restore ${accounts.length}`,
      dryRunLabel: "Dry-run instead",
      phrase: "RESTORE",
    });
    if (choice === DRY_RUN) return runRestore(true);
    if (choice !== CONFIRMED) return;
  }

  const btn = dryRun ? document.getElementById("ad-recycle-dry-btn") : document.getElementById("ad-recycle-restore-btn");
  await withLoading(btn, async () => {
    await runWithActivity(
      dryRun ? "AD restore dry run" : "Restore from AD Recycle Bin",
      [{ id: "restore", label: dryRun ? "Dry-run restore" : "Restore accounts" }],
      async ({ setPhase, log }) => {
        setPhase("restore", "active", "Submitting…");
        let data = await restoreAdRecycle({ accounts, dryRun });
        if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
          setPhase("restore", "active", "Restoring…");
          data = await waitForRecycleRestore(data.job_id, accounts.length);
        }
        const summary = data.summary || {};
        const restored = summary.RESTORED || summary.DRY_RESTORE || 0;
        const failed = summary.FAILED || 0;
        const line = dryRun
          ? `Dry-run: ${restored} would restore, ${failed} failed`
          : `${restored} restored, ${failed} failed`;
        log(line, { level: failed ? "warning" : "success" });
        if (failed) {
          showToast(line, "error");
        }
        setPhase("restore", failed ? "warn" : "done", failed ? line : "Complete");
        if (!dryRun && restored && !failed) {
          selected.clear();
          updateActionButtons();
        }
      },
    );
  });
}

function boot() {
  if (!document.getElementById("workspace-user-editor")) return;
  injectUi();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}

export function openAdRecycleMode() {
  openAdRecycleSearch();
}

/** Open Users → Recycle bin with an optional pre-filled query. */
export function openAdRecycleSearch({ query = "", mode = "query", search = false } = {}) {
  injectUi();
  setWorkspace("user-editor");
  setRecycleMode(true);
  const queryInput = document.getElementById("ad-recycle-query");
  const modeSelect = document.getElementById("ad-recycle-mode");
  if (queryInput) queryInput.value = query;
  if (modeSelect && mode) modeSelect.value = mode;
  if (search && String(query || "").trim()) {
    runSearch().catch((err) => showToast(String(err), "error"));
  }
}
