/**
 * Application wiring — event handlers and state.
 * Option B: migrate state to React (useState/useReducer) and keep api.js.
 */

import {
  assignJobLicenses,
  compareCsvToAd,
  discoverOus,
  fetchAdSyncStatus,
  fetchBannerEmailStatus,
  fetchConfig,
  fetchConfigSettings,
  fetchJob,
  fetchJobHistory,
  previewImport,
  previewPasteList,
  enableCloudAccounts,
  remediateCloud,
  remediateCloudAlias,
  runCloudAliasAudit,
  runCloudAudit,
  fetchSyncHealActions,
  fetchLicensingSkus,
  previewLicenseRoster,
  assignRosterLicenses,
  moveLicenseGroups,
  scanSyncHealth,
  healSyncErrors,
  runAdAudit,
  recordJobAdsync,
  runImport,
  followImportJob,
  runRemediation,
  saveConfigSettings,
  testConnection,
  startAdSync,
  runSyncUntilComplete,
  assignJobLicensesUntilComplete,
  adSyncSchedulerSnapshot,
} from "./api.js";
import { fetchIdentity, installFetchInterceptor } from "./security.js";
import {
  CONFIRMED,
  DRY_RUN,
  accountRows,
  confirmAction,
  wireConfirmDialog,
} from "./confirm-dialog.js";
import {
  handleServerRestart,
  initSystemRail,
  refreshServerStatus,
  refreshSnapshotChip,
} from "./system-rail.js";
import {
  $,
  applyAuditFilters,
  applyPermissionGate,
  applyBulkAction,
  applyFilters,
  applySuggestedOusToSettingsForm,
  bindAuditSelectionHandlers,
  collectSettingsUpdates,
  initAuditShell,
  initImportShell,
  setAuditTray,
  configureAuditPanel,
  configureConfirmations,
  configureIdentity,
  configureNotifications,
  configureRemediation,
  displayAuditJobResult,
  displayJobResult,
  formatImportResultSummary,
  getActionableRowsForImport,
  summarizeImportRows,
  getSelectedAuditRowsForAdRemediation,
  getSelectedAuditRowsForCloudRemediation,
  getSelectedAuditRowsForCloudRestore,
  getSelectedAuditRowsForAdRestore,
  getSelectedAuditRowsForCloudEnable,
  getSelectedAuditRowsForCloudAliasRemediation,
  getSelectedAuditRowsForSyncHeal,
  setSyncHealCatalog,
  syncHealAction,
  appendActivityLog,
  populateSettingsForm,
  renderJobHistory,
  resetActivityPane,
  runWithActivity,
  setAdStatus,
  setAdSyncStatus,
  setDebugOutput,
  setActivityPhase,
  startActivityPhaseTimer,
  minimizeActivityPane,
  setAuditUiMode,
  setWorkspace,
  showToast,
  updateFileList,
  updatePersonIdLabels,
  wireActivityPane,
  withLoading,
  setLoadingLabel,
} from "./ui.js";
import { accountRailCommands } from "./account-actions.js";
import { createActionTray } from "./action-tray.js";
import {
  getSelectedForAssign,
  getSelectedForGroupMove,
  initLicensingWorkspace,
  loadLicensingSkus,
  renderLicensingResults,
  selectedSku,
  skuById,
} from "./licensing.js";
import { clearLocalPreferences, initPreferences } from "./preferences.js";
import { initPalette, registerCommands } from "./palette.js";
import { initResizers, resetShellLayout } from "./resize.js";
import { initSidebar, toggleSidebar } from "./sidebar.js";
import {
  closeReportMenu,
  initReportMenu,
  markReportUnseen,
  toggleReportMenu,
} from "./report-menu.js";
import { initStatusMenus } from "./status-menu.js";
import { initThemeManager } from "./theme-manager.js";
import { initThemeEditor } from "./theme-editor.js";
import { initDensity } from "./density.js";
import { initSettingsConsole } from "./settings-console.js";
import { configureRestoreOus } from "./restore-ou.js";
import {
  onUserEditorWorkspaceShown,
  openUserFromUrl,
  openUsersMode,
  wireUserEditor,
} from "./user-editor.js";
import { onJobsWorkspaceShown, openJobInJobsWorkspace, wireJobsDashboard } from "./jobs.js";
import {
  configureNameLookupPanel,
  displayNameLookupJobResult,
  wireNameLookup,
} from "./name-lookup.js";
import { debounce } from "./format.js";
import { restoreAdRecycle, runAdRecycleAudit, waitForRecycleRestore } from "./api-recycle.js";

let lastPreview = null;
let importInputMode = "csv";
let configuredOus = { student: "", staff: "" };
let appConfig = null;
let activeJobId = "";
let jobHistory = [];
let importActivePhase = null;
// Set by updateMixedBatchWarning from client-side per-file format detection.
let mixedBatchState = { mixed: false, allowed: false };

function getImportMode() {
  return importInputMode;
}

// Workspace names accepted in ?workspace=. "users" is the friendly spelling of
// the internal "user-editor" id, since that is what a shared link should read.
const DEEP_LINK_WORKSPACES = {
  users: "user-editor",
  "user-editor": "user-editor",
  import: "import",
  audit: "audit",
  licensing: "licensing",
  licenses: "licensing",
  jobs: "jobs",
  settings: "settings",
};

// The paste list used to be its own workspace. Old links and bookmarks still
// work — they land in Users with the paste list open.
const RETIRED_WORKSPACE_MODES = {
  "name-lookup": "lookup",
  lookup: "lookup",
};

/** Keep the URL in step with the visible workspace so a copied link reopens it. */
function goToWorkspace(workspace) {
  setWorkspace(workspace);
  // Cheap: reads the stored snapshot's age, never re-fetches a directory.
  refreshSnapshotChip().catch(() => {});
  const params = new URLSearchParams();
  // "users" reads better in a shared link than the internal id.
  params.set("workspace", workspace === "user-editor" ? "users" : workspace);
  // The account is only meaningful while the Users workspace is showing it; the
  // detail card re-adds it when a user loads.
  window.history.replaceState({}, "", `${window.location.pathname}?${params}`);
}

/** Honor ?workspace=…&dn=…|cloud_id=… on load; fall back to the import workspace. */
function applyStartupDeepLink() {
  const params = new URLSearchParams(window.location.search);
  const requested = (params.get("workspace") || "").trim().toLowerCase();
  const workspace = DEEP_LINK_WORKSPACES[requested];
  const retiredMode = RETIRED_WORKSPACE_MODES[requested];
  const mode = (params.get("mode") || "").trim().toLowerCase() || retiredMode;
  const dn = params.get("dn") || "";
  const cloudId = params.get("cloud_id") || "";

  if (!workspace && !retiredMode && !dn && !cloudId) {
    setWorkspace("import");
    return;
  }
  setWorkspace(workspace || "user-editor");
  const recycleQuery = (params.get("recycle_q") || "").trim();
  const recycleMode = (params.get("recycle_mode") || "query").trim().toLowerCase() || "query";
  if (mode === "recycle" || recycleQuery) {
    window.dispatchEvent(
      new CustomEvent("warden:open-ad-recycle", {
        detail: { query: recycleQuery, mode: recycleMode, search: Boolean(recycleQuery) },
      }),
    );
  } else if (mode) {
    openUsersMode(mode);
  }
  if (dn || cloudId) {
    openUserFromUrl({ dn, cloudId }).catch((err) => {
      showToast(`Could not open the linked account: ${err}`, "error");
    });
  }
}

function setImportMode(mode) {
  importInputMode = mode === "paste" ? "paste" : "csv";
  const csvPanel = $("import-csv-panel");
  const pastePanel = $("import-paste-panel");
  const csvBtn = $("import-mode-csv");
  const pasteBtn = $("import-mode-paste");
  const pilotWrap = $("student-pilot-toggle-wrap");
  const pilotToggle = $("student-identity-pilot");
  if (csvPanel) csvPanel.classList.toggle("hidden", importInputMode !== "csv");
  if (pastePanel) pastePanel.classList.toggle("hidden", importInputMode !== "paste");
  if (csvBtn) csvBtn.classList.toggle("btn-primary", importInputMode === "csv");
  if (pasteBtn) pasteBtn.classList.toggle("btn-primary", importInputMode === "paste");
  if (pilotWrap) pilotWrap.classList.toggle("hidden", importInputMode !== "paste" && $("user-type")?.value !== "student");
  if (importInputMode === "paste" && pilotToggle) {
    pilotToggle.checked = true;
  }
  lastPreview = null;
}

function isStudentPilotEnabled() {
  const userType = $("user-type")?.value || "student";
  if (userType !== "student") return false;
  return Boolean($("student-identity-pilot")?.checked);
}

function getFiles() {
  const input = $("csv-files");
  if (!input.files.length) {
    throw new Error("Select at least one CSV file.");
  }
  return input.files;
}

async function loadConfig() {
  const data = await fetchConfig();
  appConfig = data;
  configuredOus = data.ous || configuredOus;
  configureAuditPanel(data);
  configureRemediation(data);
  configureNotifications(data);
  configureConfirmations(data);
  configureRestoreOus(data);
  configureNameLookupPanel(data);
  updateTargetOuDisplay();
  updatePersonIdLabels($("user-type")?.value || "student");
  applyAdSyncAvailability(data);
  // Startup as well as after a settings save: applyConfigSummary below only
  // runs on save, so hooking it there alone left the control hidden on load.
  configureBannerImportOption();
  const suffixSelect = $("suffix-strategy");
  const defaultSuffix = data.sam_account?.default_suffix_strategy;
  if (suffixSelect && defaultSuffix) {
    suffixSelect.value = defaultSuffix;
  }
  updateMixedBatchWarning($("csv-files")?.files);
  const pilotToggle = $("student-identity-pilot");
  if (pilotToggle && data.student_identity_pilot?.enabled !== undefined) {
    pilotToggle.checked = Boolean(data.student_identity_pilot.enabled);
  }
}

async function loadSettingsForm() {
  const data = await fetchConfigSettings();
  populateSettingsForm(data.settings || {});
  await refreshServerStatus();
}

// The "run AD sync" toggle is only meaningful where AD Connect sync is
// configured. When it is not, the control is cleared and disabled rather than
// left tickable — otherwise the import promises a step it cannot take.
function applyAdSyncAvailability(config) {
  if (!config?.adsync) return;
  const available = Boolean(config.adsync.enabled);
  const checkbox = $("run-adsync");
  if (checkbox) {
    checkbox.disabled = !available;
    checkbox.checked = available && Boolean(config.adsync.auto_sync_after_import);
  }
  const hint = $("run-adsync-hint");
  if (!hint) return;
  if (!available) {
    hint.textContent =
      "AD Connect sync is not enabled for this install — accounts sync on AD Connect's own schedule.";
    return;
  }
  hint.textContent = config.licensing?.enabled
    ? "Required for M365 licensing — live import waits for sync to finish before assigning licenses."
    : "Runs a delta sync on MVSU-AZURE after accounts are created in AD.";
}

/**
 * Offer the Banner post only on an install that can reach Banner.
 *
 * Hidden rather than disabled: an install with no SIS integration has no use
 * for the idea, and a permanently dead checkbox on the import screen is a
 * question nobody can answer.
 */
/**
 * Say what the Banner post did, in the pane the import is already reporting in.
 *
 * A skip is worth a line as much as a success: the operator ticked a box, and
 * silence would read as "it happened" when the commonest skip — the import made
 * no student identities — means nothing was posted at all.
 */
function logBannerImportResult(banner, log) {
  if (!banner || typeof log !== "function") return;
  if (banner.status === "skipped") {
    log(`Banner: not posted — ${banner.reason || "skipped"}`);
    return;
  }
  if (banner.status === "failed") {
    log(`Banner: failed — ${banner.message || "see the job report"}`);
    return;
  }
  const parts = [`${banner.posted || 0} posted`];
  if (banner.unchanged) parts.push(`${banner.unchanged} already correct`);
  if (banner.failed) parts.push(`${banner.failed} failed`);
  log(`Banner: ${parts.join(", ")}${banner.job_id ? ` (job ${banner.job_id})` : ""}`);
  if (banner.message) log(banner.message);
}

async function configureBannerImportOption() {
  let status = null;
  try {
    status = await fetchBannerEmailStatus();
  } catch {
    status = null;
  }
  const wrap = $("post-banner-wrap");
  const hint = $("post-banner-hint");
  const checkbox = $("post-banner");
  const configured = Boolean(status?.configured);
  wrap?.classList.toggle("hidden", !configured);
  wrap?.classList.toggle("flex", configured);
  hint?.classList.toggle("hidden", !configured);
  if (!configured) return;
  if (checkbox) checkbox.checked = Boolean(appConfig?.banner?.auto_post_after_import);
  if (hint) {
    hint.textContent =
      `Writes each created student's address to Banner as the ${status.email_type_code || "student"} `
      + "email, matched on the campus ID. Runs before the sync, and never on a dry run.";
  }
}

function applyConfigSummary(summary) {
  if (!summary) return;
  appConfig = summary;
  configuredOus = summary.ous || configuredOus;
  configureAuditPanel(summary);
  // The three switches whose value the rest of the UI caches. Saving Settings
  // returns a freshly reloaded summary, and until these were called from here
  // the browser went on believing whatever /api/config said at startup — so a
  // setting an admin had just saved did not take effect for the person who
  // saved it. Same class of staleness as the account-scoped inputs, one screen
  // up: state kept after the thing it described was replaced.
  configureRemediation(summary);
  configureNotifications(summary);
  configureConfirmations(summary);
  configureNameLookupPanel(summary);
  updateTargetOuDisplay();
  applyAdSyncAvailability(summary);
  // Not awaited: it asks the server whether Banner is reachable, and the rest
  // of the import screen has no reason to wait on that answer.
  configureBannerImportOption();
  updateMixedBatchWarning($("csv-files")?.files);
}

function getTargetOu(userType) {
  const targetOu = (configuredOus[userType] || "").trim();
  if (!targetOu) {
    const label = userType === "staff" ? "staff" : "student";
    throw new Error(
      `Target OU for ${label} is not configured in config.yaml. Set ous.${label} or run Discover OUs.`,
    );
  }
  return targetOu;
}

function updateTargetOuDisplay() {
  const el = $("target-ou-display");
  const userTypeEl = $("user-type");
  if (!el || !userTypeEl) return;
  const userType = userTypeEl.value;
  const targetOu = (configuredOus[userType] || "").trim();
  if (!targetOu) {
    el.textContent = "Target OU not configured for this user type";
    el.title = "";
    el.classList.add("text-amber-500/80");
    return;
  }
  el.classList.remove("text-amber-500/80");
  el.textContent = `Target: ${targetOu}`;
  el.title = targetOu;
}

function historyOptions() {
  return {
    activeJobId,
    // Choosing a report is what the menu is for, so it closes on the way out —
    // otherwise it sits over the workspace it just navigated you to.
    onSelect: (jobId) => {
      closeReportMenu();
      loadJobById(jobId).catch((err) => showToast(String(err), "error"));
    },
  };
}

function renderHistory() {
  renderJobHistory(jobHistory, historyOptions());
}

async function refreshJobHistory() {
  const data = await fetchJobHistory();
  jobHistory = data.jobs || [];
  renderHistory();
}

// Prepend a just-created job to the sidebar without refetching the whole list.
function recordJob(data) {
  if (!data || !data.job_id) return;
  const item = {
    job_id: data.job_id,
    created_at: data.created_at,
    run_type: data.run_type,
    dry_run: data.dry_run,
    source_files: data.source_files || [],
    target_ou: data.target_ou || "",
    summary: data.summary || {},
    report_urls: data.report_urls || {},
  };
  jobHistory = [item, ...jobHistory.filter((job) => job.job_id !== item.job_id)];
  activeJobId = data.job_id;
  renderHistory();
  // The list is behind a button now, so a report landing while it is shut has
  // to say so on the button itself.
  markReportUnseen();
}

async function loadJobById(jobId) {
  const meta = await fetchJob(jobId, { includeRows: false });
  activeJobId = jobId;
  const rowCount = Number(meta.row_count || 0);
  const largeOrJobsType = rowCount > 200
    || meta.run_type === "cloud_remediate"
    || meta.run_type === "cloud_audit"
    || meta.run_type === "ad_recycle_audit"
    || meta.run_type === "cloud_alias_audit"
    || meta.run_type === "cloud_alias_batch_fix";
  if (largeOrJobsType) {
    await openJobInJobsWorkspace(jobId);
    renderHistory();
    showToast(`Opened job ${jobId.slice(0, 8)}… in Jobs`, "info");
    return;
  }
  const data = await fetchJob(jobId);
  if (data.run_type === "name_lookup") {
    displayNameLookupJobResult(data);
  } else if (
    data.run_type === "ad_audit"
    || data.run_type === "ad_compare"
    || data.run_type === "ad_remediate"
    // A sync report is worked where it was produced: the findings carry the
    // repairs, and the tray that runs them is the audit workspace's.
    || data.run_type === "sync_health"
    || data.run_type === "sync_heal"
    || data.run_type === "ad_recycle_audit"
  ) {
    displayAuditJobResult(data);
  } else if (
    // A licensing report is worked where it was produced, which is no longer
    // AD Audit. (It is also not the import renderer: roster verdicts in a grid
    // whose action column says CREATE offers to create accounts that exist.)
    data.run_type === "license_roster"
    || data.run_type === "license_assign"
    || data.run_type === "license_group_move"
  ) {
    setWorkspace("licensing");
    renderLicensingResults(data);
  } else {
    setWorkspace("import");
    displayJobResult(data);
    if (data.planned_rows) {
      lastPreview = data;
    }
  }
  renderHistory();
  showToast(`Loaded report ${jobId.slice(0, 8)}…`, "info");
}

async function handleAdCompare(button) {
  await withLoading(button, async () => {
    const input = $("compare-csv-files");
    if (!input?.files?.length) throw new Error("Select an source CSV file to compare.");
    const searchBase = $("audit-search-base")?.value.trim() || undefined;
    const userType = $("user-type")?.value || "student";
    const refresh = Boolean($("audit-refresh-cache")?.checked);
    const data = await runWithActivity(
      "CSV compare",
      [
        { id: "parse", label: "Parse source CSV" },
        { id: "compare", label: "Compare to Active Directory" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, log }) => {
        setPhase("parse", "active", "Reading uploaded file…");
        setPhase("parse", "done");
        setPhase("compare", "active", refresh ? "Fresh LDAP compare…" : "Comparing IDs and mail…");
        const result = await compareCsvToAd({
          files: input.files,
          searchBase,
          userType,
          refresh,
        });
        const rows = result.summary?.CSV_ROWS ?? 0;
        setPhase("compare", "done", `${rows} CSV row${rows === 1 ? "" : "s"}`);
        if (result.job_id) log(`Job ${result.job_id}`);
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    updatePersonIdLabels(userType);
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  });
}

function buildRemediationActions(action) {
  return getSelectedAuditRowsForAdRemediation().map((row) => ({
    action,
    distinguished_name: row.distinguished_name,
    display_name: row.display_name,
    extension_attribute3: row.extension_attribute3,
    sam_account_name: row.sam_account_name,
    mail: row.mail,
    category: row.category,
  }));
}

function buildCloudRemediationActions(action) {
  return getSelectedAuditRowsForCloudRemediation().map((row) => ({
    action,
    cloud_id: row.cloud_id,
    display_name: row.display_name,
    mail: row.mail,
    user_principal_name: row.user_principal_name,
    category: row.category,
    on_premises_sync_enabled: row.on_premises_sync_enabled,
    distinguished_name: row.distinguished_name,
  }));
}

function buildCloudRestoreActions() {
  return getSelectedAuditRowsForCloudRestore().map((row) => ({
    action: "RESTORE",
    cloud_id: row.cloud_id,
    display_name: row.display_name,
    mail: row.mail,
    user_principal_name: row.user_principal_name,
    category: row.category,
    soft_deleted: row.soft_deleted,
    distinguished_name: row.distinguished_name,
  }));
}

async function handleRemediation(action, dryRun, button) {
  const selected = getSelectedAuditRowsForAdRemediation();
  if (!selected.length) throw new Error("Select at least one audit row with a distinguished name.");
  if (!dryRun) {
    const targetOu = $("remediate-target-ou")?.value.trim() || "";
    const choice = await confirmAction({
      title: `${action === "DISABLE" ? "Disable" : "Move"} ${selected.length} account${selected.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: action === "DISABLE"
        ? "Each account is disabled and moved to the DISABLED OU."
        : `Each account is moved to ${targetOu || "the target OU"}.`,
      rows: accountRows(selected, { tone: "warn" }),
      phrase: action,
      confirmLabel: `${action === "DISABLE" ? "Disable" : "Move"} ${selected.length}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleRemediation(action, true, button);
    if (choice !== CONFIRMED) return;
  }

  await withLoading(button, async () => {
    const targetOu = $("remediate-target-ou")?.value.trim() || "";
    const actions = buildRemediationActions(action);
    if (actions.length !== selected.length) {
      throw new Error("Selection deduplication mismatch — refresh and try again.");
    }
    const title = dryRun ? `Dry-run ${action}` : action;
    const data = await runWithActivity(
      title,
      [
        { id: "validate", label: "Validate selection" },
        { id: "run", label: dryRun ? "Simulate batch" : "Apply changes" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, log }) => {
        setPhase("validate", "done", `${selected.length} account${selected.length === 1 ? "" : "s"}`);
        setPhase("run", "active", dryRun ? "Dry-run…" : `Applying ${action}…`);
        const result = await runRemediation({ actions, dryRun, targetOu });
        const failed = result.summary?.FAILED || 0;
        const ok = (result.summary?.SUCCESS || result.summary?.MOVED || result.summary?.DISABLED || 0);
        setPhase("run", failed && !dryRun ? "warn" : "done", dryRun
          ? `${selected.length} row(s) simulated`
          : `${ok} ok, ${failed} failed`);
        if (result.job_id) log(`Job ${result.job_id}`);
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  });
}

function buildAdRestoreAccounts() {
  return getSelectedAuditRowsForAdRestore().map((row) => ({
    object_guid: row.object_guid,
    distinguished_name: row.distinguished_name,
    display_name: row.display_name,
    mail: row.mail,
    user_principal_name: row.user_principal_name,
    extension_attribute3: row.extension_attribute3,
    last_known_parent: row.last_known_parent,
  }));
}

async function handleAdRecycleAudit(button) {
  const refresh = Boolean($("audit-refresh-cache")?.checked);
  await withLoading(button, async () => {
    const data = await runWithActivity(
      "AD Recycle Bin audit",
      [
        { id: "ldap", label: "Scan deleted objects" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, startTimer, stopTimer, log }) => {
        setPhase("ldap", "active", refresh ? "Fresh LDAP scan…" : "Loading cached deleted-object list…");
        startTimer("ldap", refresh ? "LDAP scan" : "LDAP load");
        const result = await runAdRecycleAudit({ refresh });
        stopTimer();
        const scanned = result.summary?.USERS_SCANNED ?? result.summary?.AD_DELETED ?? 0;
        setPhase("ldap", "done", `${scanned} deleted object(s)`);
        if (result.summary?.AUDIT_MAX_ROWS && scanned >= result.summary.AUDIT_MAX_ROWS) {
          log(`Capped at audit_max_rows (${result.summary.AUDIT_MAX_ROWS})`);
        }
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  }, {
    loadingLabel: refresh ? "Scanning AD Recycle Bin…" : "Loading recycle bin audit…",
  });
}

async function handleAdRecycleRestore(dryRun, button) {
  const selected = getSelectedAuditRowsForAdRestore();
  if (!selected.length) {
    throw new Error(
      "Restore only applies to AD_DELETED rows — deleted objects in the AD Recycle Bin.",
    );
  }
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Restore ${selected.length} account${selected.length === 1 ? "" : "s"} from the AD Recycle Bin`,
      tier: "high",
      intent: "Objects return to their last known parent OU in Active Directory.",
      rows: accountRows(selected, { tone: "ok" }),
      confirmLabel: `Restore ${selected.length}`,
      dryRunLabel: "Dry-run instead",
      phrase: "RESTORE",
    });
    if (choice === DRY_RUN) return handleAdRecycleRestore(true, button);
    if (choice !== CONFIRMED) return;
  }

  const title = dryRun ? "AD restore dry-run" : "Restore in AD";
  resetActivityPane(title, [
    { id: "run", label: dryRun ? "Dry-run restore selected accounts" : "Restore selected accounts in AD" },
  ]);

  await withLoading(button, async () => {
    const accounts = buildAdRestoreAccounts();
    setActivityPhase("run", "active", `Submitting ${accounts.length} account(s)…`);
    appendActivityLog(`Starting ${dryRun ? "dry-run" : "live"} restore for ${accounts.length} account(s)…`);

    let data = await restoreAdRecycle({ accounts, dryRun });
    if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
      data = await waitForRecycleRestore(data.job_id, accounts.length);
    }

    activeJobId = data.job_id;
    const restored = data.summary?.RESTORED || data.summary?.DRY_RESTORE || 0;
    const failed = data.summary?.FAILED || 0;
    const includeRows = dryRun && accounts.length <= 50;
    const full = includeRows ? await fetchJob(data.job_id) : data;
    if (includeRows || dryRun) {
      displayAuditJobResult(full);
    } else if (!dryRun) {
      appendActivityLog(
        `Restore job ${data.job_id.slice(0, 8)}… — ${restored} restored, ${failed} failed. `
        + "Re-run recycle bin audit with refresh cache to update this table.",
        { level: failed ? "warning" : "success" },
      );
    }
    recordJob(full);
    if (!dryRun) {
      setActivityPhase(
        "run",
        failed ? "warn" : "done",
        dryRun ? `Dry-run complete — ${restored} would restore, ${failed} failed` : `${restored} restored, ${failed} failed`,
      );
    } else {
      setActivityPhase(
        "run",
        "done",
        `Dry-run complete — ${restored} would restore, ${failed} failed`,
      );
    }
  }, { loadingLabel: dryRun ? "Dry running…" : "Restoring in AD…" });
}

async function handleCloudAudit(button) {
  const staleDays = Number($("audit-stale-days")?.value || 365);
  const refresh = Boolean($("audit-refresh-cache")?.checked);
  await withLoading(button, async () => {
    const data = await runWithActivity(
      "Full cloud audit",
      [
        { id: "graph", label: "Scan Entra ID" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, startTimer, stopTimer, log }) => {
        setPhase("graph", "active", refresh ? "Fresh Graph scan (~1 min)…" : "Loading cached Entra list…");
        startTimer("graph", refresh ? "Entra scan" : "Entra load");
        const result = await runCloudAudit({ staleDays, refresh });
        stopTimer();
        const scanned = result.summary?.USERS_SCANNED ?? 0;
        const stale = result.summary?.STALE ?? 0;
        setPhase("graph", "done", `${scanned} cloud-only, ${stale} stale`);
        if (result.summary?.USERS_SYNCED_EXCLUDED) {
          log(`${result.summary.USERS_SYNCED_EXCLUDED} hybrid-synced skipped`);
        }
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  }, {
    loadingLabel: refresh ? "Scanning Entra (~1 min)…" : "Loading cloud audit…",
  });
}

/**
 * The tenant's subscriptions, in the roster picker.
 *
 * Seats are shown beside the name because a licence with none left is a batch
 * of failures waiting to happen, and that is worth knowing before the upload
 * rather than after it.
 */
async function handleLicensePreview(button) {
  const sku = selectedSku();
  if (!sku) throw new Error("Choose the license to assign first.");
  const file = $("license-roster-file")?.files?.[0] || null;
  const rosterText = $("license-roster-text")?.value || "";
  if (!file && !rosterText.trim()) throw new Error("Upload a roster file or paste campus IDs.");

  await withLoading(button, async () => {
    const data = await runWithActivity(
      "License roster preview",
      [
        { id: "resolve", label: "Resolve campus IDs" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, startTimer, stopTimer, log }) => {
        setPhase("resolve", "active", "Matching IDs to accounts…");
        startTimer("resolve", "Roster");
        const result = await previewLicenseRoster({ sku, file, rosterText });
        stopTimer();
        const ready = result.summary?.READY || 0;
        const missing = (result.summary?.NOT_FOUND || 0) + (result.summary?.AMBIGUOUS || 0);
        setPhase("resolve", missing ? "warn" : "done", `${ready} ready, ${missing} unresolved`);
        for (const issue of result.issues || []) {
          if (issue.code !== "LICENSE_ROSTER_PREVIEW") log(issue.message);
        }
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    renderLicensingResults(data);
    recordJob(data);
  }, { loadingLabel: "Resolving roster…" });
}

async function handleLicenseAssign(dryRun, button, { replaceConflicting = false } = {}) {
  const selected = getSelectedForAssign();
  if (!selected.length) throw new Error("Select at least one resolved roster row.");
  const sku = selectedSku() || selected[0]?.sku_id || "";
  if (!sku) throw new Error("Choose the license to assign first.");
  const chosen = skuById(sku);
  const label = chosen?.name || "the chosen license";
  const phrase = "ASSIGN";

  if (!dryRun) {
    const notes = [];
    // Seats are the one thing that cannot be undone by re-running: the batch
    // assigns until the subscription is exhausted, then fails the rest.
    if (chosen && selected.length > chosen.available_units) {
      notes.push(
        `${selected.length} selected but only ${chosen.available_units} seat(s) are available.`,
      );
    }
    const choice = await confirmAction({
      title: `${replaceConflicting ? "Replace and assign" : "Assign"} ${label} for `
        + `${selected.length} account${selected.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: replaceConflicting
        ? "Each account receives the license. Where Graph refuses it because a licence the "
          + "account holds DIRECTLY is mutually exclusive, that licence is removed and the new "
          + "one assigned in the same call. A licence held through a group is never removed - "
          + "no user-level call can."
        : "Each account receives the license and, where it is missing, a usage location.",
      rows: accountRows(selected, { tone: "warn" }),
      notes,
      phrase,
      confirmLabel: `Assign ${selected.length}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleLicenseAssign(true, button, { replaceConflicting });
    if (choice !== CONFIRMED) return;
  }

  await withLoading(button, async () => {
    const data = await runWithActivity(
      dryRun ? "License assign dry-run" : "Assign licenses",
      [
        { id: "assign", label: dryRun ? "Plan assignments" : "Assign licenses" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, log }) => {
        setPhase("assign", "active", dryRun ? "Planning…" : "Assigning…");
        const result = await assignRosterLicenses({
          rows: selected,
          sku,
          dryRun,
          replaceConflicting,
          confirmation: phrase,
        });
        const assigned = (result.summary?.ASSIGNED || 0) + (result.summary?.DRY_ASSIGN || 0);
        const failed = result.summary?.FAILED || 0;
        setPhase("assign", failed ? "warn" : "done", `${assigned} done, ${failed} failed`);
        if (result.job_id) log(`Job ${result.job_id}`);
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    renderLicensingResults(data);
    recordJob(data);
    // Seats moved; the picker would otherwise keep showing the old count.
    loadLicensingSkus(fetchLicensingSkus).catch(() => {});
  }, { loadingLabel: dryRun ? "Planning…" : "Assigning…" });
}

/**
 * Move accounts between licence groups by writing the attribute their rules read.
 *
 * Deliberately a separate action from Assign: it writes an attribute rather
 * than a licence, and it finishes somewhere else — a sync cycle and a rule
 * evaluation after Warden is done. Sharing a button would put two different
 * outcomes behind one confirmation.
 */
async function handleLicenseGroupMove(dryRun, button) {
  const selected = getSelectedForGroupMove();
  if (!selected.length) throw new Error("Select roster rows the preview marked NEEDS GROUP MOVE.");
  const plan = selected[0]?.group_move || {};
  const phrase = "ASSIGN";

  if (!dryRun) {
    const choice = await confirmAction({
      title: `Set ${plan.attribute || "the group attribute"} on ${selected.length} account${selected.length === 1 ? "" : "s"}`,
      tier: "high",
      intent:
        `Writes ${plan.attribute} = "${plan.value}" on each on-prem account, which is what puts `
        + `them in ${plan.target_group || "the licence group"}. The licence itself follows only `
        + "after AD Connect syncs and the group re-evaluates its rule.",
      rows: accountRows(selected, { tone: "warn" }),
      notes: [
        "Nothing is licensed by this run. Preview again later to confirm it landed.",
        ...(plan.blocking_groups?.length
          ? [`${plan.blocking_groups.map((group) => group.name).join(", ")} will still match afterwards.`]
          : []),
      ],
      phrase,
      confirmLabel: `Move ${selected.length}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleLicenseGroupMove(true, button);
    if (choice !== CONFIRMED) return;
  }

  await withLoading(button, async () => {
    const data = await runWithActivity(
      dryRun ? "Group move dry-run" : "Move licence groups",
      [
        { id: "write", label: dryRun ? "Plan attribute writes" : "Write the group attribute" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, log }) => {
        setPhase("write", "active", dryRun ? "Planning…" : "Writing…");
        const result = await moveLicenseGroups({ rows: selected, dryRun, confirmation: phrase });
        const failed = result.summary?.FAILED || 0;
        setPhase("write", failed ? "warn" : "done", failed ? `${failed} failed` : "Written");
        if (!dryRun) log("Licensing follows a sync cycle and a rule evaluation — preview again to confirm.");
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    renderLicensingResults(data);
    recordJob(data);
  }, { loadingLabel: dryRun ? "Planning…" : "Writing…" });
}

async function handleSyncHealthScan(button) {
  const refresh = Boolean($("audit-refresh-cache")?.checked);
  await withLoading(button, async () => {
    const data = await runWithActivity(
      "Sync health scan",
      [
        { id: "engine", label: "Read AD Connect on the sync host" },
        { id: "entra", label: "Read Entra provisioning errors" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, startTimer, stopTimer, log }) => {
        // Both reads happen server-side in one call, so the phases report what
        // came back rather than tracking two requests. The issues list is where
        // a half-answered scan says so, and it is worth surfacing here: an
        // unreachable sync host leaves the account errors looking like the
        // whole story.
        setPhase("engine", "active", "Asking the sync host…");
        startTimer("engine", "Sync host");
        const result = await scanSyncHealth({ refresh });
        stopTimer();
        const issues = result.issues || [];
        const unreadable = issues.find((issue) => issue.code === "SYNC_HOST_UNREADABLE");
        const entraFailed = issues.find((issue) => issue.code === "ENTRA_UNREADABLE");
        const connectorFindings = result.summary?.CONNECTOR_FINDINGS ?? 0;
        const accountErrors = result.summary?.ACCOUNT_ERRORS ?? 0;
        setPhase(
          "engine",
          unreadable ? "warn" : "done",
          unreadable ? "Not readable" : `${connectorFindings} engine finding(s)`,
        );
        if (unreadable) log(unreadable.message);
        setPhase(
          "entra",
          entraFailed ? "warn" : "done",
          entraFailed ? "Not readable" : `${accountErrors} account error(s)`,
        );
        if (entraFailed) log(entraFailed.message);
        const blockers = result.summary?.BLOCKERS ?? 0;
        setPhase("report", blockers ? "warn" : "done", blockers ? `${blockers} blocker(s)` : "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  }, { loadingLabel: "Reading sync health…" });
}

/**
 * Run one repair against the selected sync findings.
 *
 * The confirmation names the action and repeats what it will do, because the
 * thing being agreed to here is not an account — it is the sync engine every
 * account depends on, and "Heal" on its own says nothing about whether that
 * means a schema refresh or a service restart.
 */
async function handleSyncHeal(actionId, dryRun, button) {
  const selected = getSelectedAuditRowsForSyncHeal();
  if (!selected.length) throw new Error("Select at least one sync finding.");
  const action = syncHealAction(actionId);
  const label = action?.label || actionId;
  const phrase = "HEAL";

  if (!dryRun) {
    const choice = await confirmAction({
      title: label,
      tier: "high",
      intent: action?.detail || action?.summary || "",
      rows: selected.map((row) => ({
        label: row.display_name || row.user_principal_name || row.category,
        detail: row.details || "",
        tone: "warn",
      })),
      phrase,
      confirmLabel: label,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleSyncHeal(actionId, true, button);
    if (choice !== CONFIRMED) return;
  }

  await withLoading(button, async () => {
    const data = await runWithActivity(
      dryRun ? `${label} (dry run)` : label,
      [
        { id: "heal", label: dryRun ? "Plan the repair" : "Apply the repair" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, log }) => {
        setPhase("heal", "active", dryRun ? "Planning…" : "Running…");
        // The phrase is typed for the dry run too — the route is gated for both,
        // because a rehearsal that skipped the gate would not be a rehearsal of
        // the same request.
        const result = await healSyncErrors({
          action: actionId,
          rows: selected,
          dryRun,
          confirmation: phrase,
        });
        const failed = result.summary?.FAILED || 0;
        setPhase("heal", failed ? "warn" : "done", failed ? `${failed} failed` : "Done");
        if (result.job_id) log(`Job ${result.job_id}`);
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  }, { loadingLabel: dryRun ? "Planning…" : "Repairing…" });
}

/**
 * The tray entries for sync mode, rebuilt from what the selection supports.
 *
 * Only the repairs *every* selected row offers are shown. Anything else would
 * be a button that runs against some of the ticked rows and refuses the rest,
 * which is how a partly-applied batch happens.
 */
function syncTrayActions(rows) {
  if (!rows.length) return [];
  let shared = null;
  for (const row of rows) {
    const available = new Set(row.heal_actions || []);
    shared = shared === null ? available : new Set([...shared].filter((id) => available.has(id)));
  }
  return [...(shared || [])].sort().map((id) => {
    const action = syncHealAction(id);
    return {
      id: `sync-heal-${id}`,
      label: action?.label || id,
      tone: "danger",
      modes: ["sync"],
      title: action?.summary || "",
      run: (dry, btn) => handleSyncHeal(id, dry, btn).catch(toastError),
    };
  });
}

function remediationPollMs(total) {
  if (total <= 50) return 500;
  if (total <= 500) return 1000;
  return 2000;
}

function remediationLogStep(total) {
  if (total <= 50) return 1;
  if (total <= 500) return 10;
  return 50;
}

async function waitForCloudRemediation(jobId, total, dryRun) {
  const phaseId = "run";
  const label = dryRun ? "Dry-run delete" : "Delete in Entra ID";
  setActivityPhase(phaseId, "active", `0 / ${total} account(s)…`);
  const stopTimer = startActivityPhaseTimer(phaseId, label);
  let lastLogged = -1;
  const logStep = remediationLogStep(total);

  while (true) {
    const meta = await fetchJob(jobId, { includeRows: false });
    const summary = meta.summary || {};
    const done = Number(summary.PROGRESS_DONE || 0);
    const max = Number(summary.PROGRESS_TOTAL || total);
    const status = String(summary.PROGRESS_STATUS || "");
    const deleted = Number(summary.DELETED || 0);
    const failed = Number(summary.FAILED || 0);
    const dryCount = Number(summary.DRY_DELETE || 0);
    const detail = dryRun
      ? `${done} / ${max} — ${dryCount} would delete, ${failed} failed`
      : `${done} / ${max} — ${deleted} deleted, ${failed} failed`;

    setActivityPhase(phaseId, "active", detail);
    const shouldLog =
      done !== lastLogged
      && (done === max || done === 0 || done % logStep === 0);
    if (shouldLog) {
      appendActivityLog(detail);
      lastLogged = done;
    }

    if (status === "completed") {
      stopTimer();
      setActivityPhase(phaseId, "done", detail);
      if (lastLogged !== done) {
        appendActivityLog(detail, { level: "success" });
      }
      return meta;
    }
    if (status === "failed") {
      stopTimer();
      const message = meta.issues?.[0]?.message || "Cloud remediation failed";
      setActivityPhase(phaseId, "error", message);
      appendActivityLog(message, { level: "error" });
      throw new Error(message);
    }
    await new Promise((resolve) => { setTimeout(resolve, remediationPollMs(total)); });
  }
}

async function handleCloudDelete(dryRun, button) {
  const selected = getSelectedAuditRowsForCloudRemediation();
  if (!selected.length) throw new Error("Select at least one cloud audit row with an Entra object ID.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Soft-delete ${selected.length} Entra account${selected.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "Accounts move to Entra's Deleted users and are recoverable for about 30 days.",
      rows: accountRows(selected, { tone: "crit" }),
      phrase: "DELETE",
      // Never skipped by the admin opt-out. That toggle is for confirmations of
      // things that can be done again; this one cannot be undone from Warden.
      suppressible: false,
      confirmLabel: `Soft-delete ${selected.length}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleCloudDelete(true, button);
    if (choice !== CONFIRMED) return;
  }

  const title = dryRun ? "Cloud delete dry-run" : "Live delete in Entra";
  resetActivityPane(title, [
    { id: "run", label: dryRun ? "Dry-run delete selected accounts" : "Delete selected accounts in Entra ID" },
  ]);

  await withLoading(button, async () => {
    const actions = buildCloudRemediationActions("DELETE");
    setActivityPhase("run", "active", `Submitting ${actions.length} account(s)…`);
    appendActivityLog(`Starting ${dryRun ? "dry-run" : "live"} delete for ${actions.length} account(s)…`);

    const data = await remediateCloud({ actions, dryRun, confirm: "CONFIRM" });
    let result = data;
    if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
      result = await waitForCloudRemediation(data.job_id, actions.length, dryRun);
    } else if (dryRun) {
      const summary = data.summary || {};
      const dryCount = summary.DRY_DELETE ?? actions.length;
      const failed = summary.FAILED ?? 0;
      setActivityPhase(
        "run",
        "done",
        `Dry-run complete — ${dryCount} would delete, ${failed} failed`,
      );
    }

    activeJobId = result.job_id;
    const deleted = result.summary?.DELETED || 0;
    const failed = result.summary?.FAILED || 0;
    const dryCount = result.summary?.DRY_DELETE || 0;
    const includeRows = actions.length <= 50;
    const full = includeRows ? await fetchJob(result.job_id) : result;
    if (includeRows) {
      displayAuditJobResult(full);
    } else if (!dryRun) {
      appendActivityLog(
        `Soft-delete job ${result.job_id.slice(0, 8)}… — ${deleted} deleted, ${failed} failed. `
        + "Accounts move to Entra Deleted users (~30 days). Re-run full cloud audit with refresh cache to update this table.",
        { level: failed ? "warning" : "success" },
      );
    } else {
      // Over the row cap the grid has no rows to show, so the count is the
      // whole report. It was being computed and dropped.
      appendActivityLog(
        `Soft-delete dry run ${result.job_id.slice(0, 8)}… — ${dryCount} account(s) would be soft-deleted. `
        + "Open the job in Jobs for the per-account list.",
      );
      displayAuditJobResult(full);
    }
    recordJob(full);
  }, { loadingLabel: dryRun ? "Dry running…" : "Deleting in Entra…" });
}

/**
 * Set accountEnabled = true on the selected cloud accounts.
 *
 * Restore's neighbour, and the one an operator actually wants when a cloud-only
 * account shows up DISABLED. Synced accounts are refused server-side — Entra
 * takes accountEnabled from AD Connect, so the fix for those is on-premises.
 */
async function handleCloudEnable(dryRun, button) {
  const selected = getSelectedAuditRowsForCloudEnable();
  if (!selected.length) {
    throw new Error("Select at least one cloud audit row that is not SOFT_DELETED.");
  }
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Enable ${selected.length} Entra account${selected.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "These accounts will be able to sign in again.",
      rows: accountRows(selected, { tone: "warn" }),
      phrase: "ENABLE",
      confirmLabel: `Enable ${selected.length}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleCloudEnable(true, button);
    if (choice !== CONFIRMED) return;
  }

  resetActivityPane(dryRun ? "Cloud enable dry-run" : "Enable in Entra", [
    { id: "run", label: dryRun ? "Dry-run enable selected accounts" : "Enable selected accounts in Entra ID" },
  ]);

  await withLoading(button, async () => {
    const actions = selected.map((row) => ({
      cloud_id: row.cloud_id,
      display_name: row.display_name,
      mail: row.mail,
      user_principal_name: row.user_principal_name,
      category: row.category,
      on_premises_sync_enabled: row.on_premises_sync_enabled,
      distinguished_name: row.distinguished_name,
    }));
    setActivityPhase("run", "active", `Submitting ${actions.length} account(s)…`);
    appendActivityLog(`Starting ${dryRun ? "dry-run" : "live"} enable for ${actions.length} account(s)…`);

    const data = await enableCloudAccounts({ actions, dryRun });
    const failed = Number(data.summary?.FAILED || 0);
    const done = actions.length - failed;
    setActivityPhase("run", failed ? "warn" : "done", failed ? `${done} enabled, ${failed} failed` : "Complete");
    recordJob(data);
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Enabling…" });
}

async function handleCloudRestore(dryRun, button) {
  const selected = getSelectedAuditRowsForCloudRestore();
  if (!selected.length) {
    throw new Error(
      "Restore only applies to SOFT_DELETED rows — the Entra recycle bin. A DISABLED account was "
      + "never deleted: use Enable in Entra to switch it back on.",
    );
  }
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Restore ${selected.length} account${selected.length === 1 ? "" : "s"} from the Entra recycle bin`,
      tier: "medium",
      intent: "Soft-deleted accounts are returned to active users with their addresses.",
      rows: accountRows(selected, { tone: "ok" }),
      confirmLabel: `Restore ${selected.length}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleCloudRestore(true, button);
    if (choice !== CONFIRMED) return;
  }

  const title = dryRun ? "Cloud restore dry-run" : "Restore in Entra";
  resetActivityPane(title, [
    { id: "run", label: dryRun ? "Dry-run restore selected accounts" : "Restore selected accounts in Entra ID" },
  ]);

  await withLoading(button, async () => {
    const actions = buildCloudRestoreActions();
    setActivityPhase("run", "active", `Submitting ${actions.length} account(s)…`);
    appendActivityLog(`Starting ${dryRun ? "dry-run" : "live"} restore for ${actions.length} account(s)…`);

    const data = await remediateCloud({ actions, dryRun, confirm: "CONFIRM" });
    let result = data;
    if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
      result = await waitForCloudRemediation(data.job_id, actions.length, dryRun);
    } else if (dryRun) {
      const summary = data.summary || {};
      const dryCount = summary.DRY_RESTORE ?? actions.length;
      const failed = summary.FAILED ?? 0;
      setActivityPhase(
        "run",
        "done",
        `Dry-run complete — ${dryCount} would restore, ${failed} failed`,
      );
    }

    activeJobId = result.job_id;
    const restored = result.summary?.RESTORED || 0;
    const failed = result.summary?.FAILED || 0;
    const dryCount = result.summary?.DRY_RESTORE || 0;
    const includeRows = actions.length <= 50;
    const full = includeRows ? await fetchJob(result.job_id) : result;
    if (includeRows) {
      displayAuditJobResult(full);
    } else if (!dryRun) {
      appendActivityLog(
        `Restore job ${result.job_id.slice(0, 8)}… — ${restored} restored, ${failed} failed. `
        + "Re-run full cloud audit with refresh cache to update this table.",
        { level: failed ? "warning" : "success" },
      );
    } else {
      appendActivityLog(
        `Restore dry run ${result.job_id.slice(0, 8)}… — ${dryCount} account(s) would be restored. `
        + "Open the job in Jobs for the per-account list.",
      );
      displayAuditJobResult(full);
    }
    recordJob(full);
  }, { loadingLabel: dryRun ? "Dry running…" : "Restoring in Entra…" });
}

async function handleCloudAliasAudit(button) {
  const refresh = Boolean($("audit-refresh-cache")?.checked);
  await withLoading(button, async () => {
    const data = await runWithActivity(
      "Cloud alias audit",
      [
        { id: "graph", label: "Scan Entra aliases" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, startTimer, stopTimer, log }) => {
        setPhase("graph", "active", refresh ? "Fresh Graph scan…" : "Loading alias list…");
        startTimer("graph", refresh ? "Entra scan" : "Entra load");
        const result = await runCloudAliasAudit({ refresh });
        stopTimer();
        const actionable = result.summary?.ACTIONABLE ?? result.summary?.STALE_ONMICROSOFT ?? 0;
        setPhase("graph", "done", `${actionable} actionable`);
        if (result.summary?.GRAPH_LAG) log(`${result.summary.GRAPH_LAG} Graph lag`);
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  }, {
    loadingLabel: refresh ? "Scanning Entra (~1 min)…" : "Loading cloud aliases…",
  });
}

async function handleCloudAliasFix(dryRun, button) {
  const selected = getSelectedAuditRowsForCloudAliasRemediation();
  if (!selected.length) throw new Error("Select at least one cloud alias finding.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Fix onmicrosoft aliases for ${selected.length} mailbox${selected.length === 1 ? "" : "es"}`,
      tier: "medium",
      intent: "Exchange Online rewrites the stale @onmicrosoft.com alias. Canvas and other services key on it.",
      rows: accountRows(selected, { tone: "warn" }),
      confirmLabel: `Fix ${selected.length}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleCloudAliasFix(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const data = await runWithActivity(
      dryRun ? "Cloud alias fix dry-run" : "Fix cloud aliases",
      [
        { id: "exo", label: dryRun ? "Plan EXO changes" : "Run EXO batch fix" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, log }) => {
        setPhase("exo", "active", dryRun ? "Planning…" : "Fixing…");
        const result = await remediateCloudAlias({ rows: selected, dryRun });
        const fixed = result.summary?.FIXED || 0;
        const failed = result.summary?.FAILED || 0;
        setPhase("exo", failed && !dryRun ? "warn" : "done", dryRun
          ? `${selected.length} mailbox(es) simulated`
          : `Fixed ${fixed}, failed ${failed}`);
        if (result.job_id) log(`Job ${result.job_id}`);
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  }, { loadingLabel: dryRun ? "Planning…" : "Fixing…" });
}

async function handleAdAudit(button) {
  await withLoading(button, async () => {
    const searchBase = $("audit-search-base")?.value.trim() || undefined;
    const staleDays = Number($("audit-stale-days")?.value || 365);
    const refresh = Boolean($("audit-refresh-cache")?.checked);
    const data = await runWithActivity(
      "AD hygiene scan",
      [
        { id: "scan", label: "Scan Active Directory" },
        { id: "report", label: "Build report" },
      ],
      async ({ setPhase, startTimer, stopTimer, log }) => {
        setPhase("scan", "active", refresh ? "Fresh LDAP scan…" : "Reading directory…");
        startTimer("scan", refresh ? "Fresh LDAP scan" : "LDAP scan");
        const result = await runAdAudit({ searchBase, staleDays, refresh });
        stopTimer();
        const scanned = result.summary?.USERS_SCANNED ?? 0;
        setPhase("scan", "done", `${scanned} user${scanned === 1 ? "" : "s"} scanned`);
        if (result.summary?.M365_IDENTITIES_LOADED > 0) {
          log(`${result.summary.M365_IDENTITIES_LOADED} M365 sign-in records loaded`);
        }
        setPhase("report", "done", "Report ready");
        return result;
      },
    );
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
  });
}

async function checkAdConnection({ quiet = false } = {}) {
  setAdStatus("checking");
  try {
    const data = await testConnection();
    setAdStatus("ok", `${data.connected_host} · ${data.domain}`);
    if (!quiet) {
      showToast(`Connected to ${data.connected_host}`, "success");
      setDebugOutput(data);
    }
    return data;
  } catch (error) {
    setAdStatus("error", String(error));
    if (!quiet) {
      showToast(String(error), "error");
      setDebugOutput({ error: String(error) });
    }
    throw error;
  }
}

async function handleDiscoverOus(button) {
  await withLoading(button, async () => {
    const data = await discoverOus();
    if (data.suggested_ous) {
      configuredOus = { ...configuredOus, ...data.suggested_ous };
      applySuggestedOusToSettingsForm(data.suggested_ous);
    }
    updateTargetOuDisplay();
    const count = (data.organizational_units || []).length;
    showToast(`Found ${count} OU${count === 1 ? "" : "s"} — review in Settings to save`, "success");
    setDebugOutput(data);
  }, { loadingLabel: "Discovering…" });
}

async function handleAdSyncStatus(button) {
  await withLoading(button, async () => {
    setAdSyncStatus("checking");
    const data = await fetchAdSyncStatus();
    setAdSyncStatus("ok", JSON.stringify(data));
    showToast("AD sync status loaded", "info");
    setDebugOutput(data);
  }, { loadingLabel: "Checking…" });
}

async function handleAdSync(policyType, button) {
  const label = policyType === "initial" ? "full" : "delta";
  const waitForCompletion = policyType === "initial";
  const syncChoice = await confirmAction({
    title: `Start a ${label} sync on MVSU-AZURE`,
    tier: policyType === "initial" ? "high" : "low",
    intent: policyType === "initial"
      ? "A full sync re-evaluates every object and can take a long time on a large directory."
      : "A delta sync pushes recent on-premises changes to Entra ID.",
    phrase: policyType === "initial" ? "FULL" : "",
    confirmLabel: `Start ${label} sync`,
  });
  if (syncChoice !== CONFIRMED) return;
  await withLoading(button, async () => {
    setAdSyncStatus("running");
    setLoadingLabel(
      button,
      waitForCompletion ? "Running full sync (waiting for cycle)…" : "Starting delta sync…",
    );
    const data = await startAdSync(policyType, { waitForCompletion });
    setAdSyncStatus("ok");
    if (data.status === "already_running") {
      showToast(
        waitForCompletion
          ? "Sync was already running — waited for the active cycle"
          : "Sync already in progress on MVSU-AZURE",
        "info",
      );
    } else if (data.wait?.status === "completed") {
      showToast(`Sync completed in ${data.wait.waited_seconds}s`, "success");
    } else if (data.wait?.status === "timeout") {
      showToast("Sync started but the cycle did not finish in time", "warning");
    } else {
      showToast(`${label.charAt(0).toUpperCase() + label.slice(1)} sync started`, "success");
    }
    if (data.job_id) recordJob(data);
    setDebugOutput(data);
  }, { loadingLabel: waitForCompletion ? "Running full sync…" : "Starting delta sync…" });
}

async function handlePreview(button) {
  await withLoading(button, async () => {
    const userType = $("user-type").value;
    const suffixStrategy = $("suffix-strategy").value;
    const studentIdentityPilot = isStudentPilotEnabled();
    let data;

    if (getImportMode() === "paste") {
      const namesText = $("paste-list")?.value || "";
      if (!namesText.trim()) {
        throw new Error("Paste at least one line, e.g. 'Tyler Crowell V00191090'.");
      }
      getTargetOu(userType);
      data = await previewPasteList({
        namesText,
        userType,
        suffixStrategy,
        studentIdentityPilot,
      });
    } else {
      const files = getFiles();
      if (mixedBatchState.mixed && !mixedBatchState.allowed) {
        throw new Error(
          "This upload mixes student and staff CSV formats. Remove one set or enable mixed batch in Settings.",
        );
      }
      const batchMode = mixedBatchState.mixed && mixedBatchState.allowed ? "mixed" : undefined;
      if (batchMode) {
        getTargetOu("student");
        getTargetOu("staff");
      } else {
        getTargetOu(userType);
      }
      data = await previewImport({
        files,
        userType,
        suffixStrategy,
        batchMode,
        studentIdentityPilot,
      });
    }

    lastPreview = data;
    // The run must be checked under the pilot setting the rows were planned
    // with, not whatever the toggle says by the time the operator clicks Run.
    lastPreview.student_identity_pilot_used = studentIdentityPilot;
    const rows = data.planned_rows || data.rows || [];
    activeJobId = data.job_id || "";
    displayJobResult(data);
    recordJob(data);

    const total = rows.length;
    const batch = data.batch_summary;
    const typeCounts = batch?.mixed_batch
      ? ` (${batch.student_rows} student · ${batch.staff_rows} staff)`
      : "";
    const pilotCount = rows.filter((row) => (row.flags || []).includes("STUDENT_IDENTITY_PILOT")).length;
    const pilotNote = pilotCount ? ` · ${pilotCount} pilot` : "";
    showToast(`Preview ready — ${total} row${total === 1 ? "" : "s"}${typeCounts}${pilotNote}`, "success");
    renderDuplicateIdBanner(data.duplicate_ids);
  }, { loadingLabel: "Previewing…" });
}

async function handleImport(dryRun, button) {
  if (!lastPreview) {
    await handlePreview($("preview-btn"));
  }
  if (!dryRun) {
    const counts = summarizeImportRows();
    const choice = await confirmAction({
      title: "Run a live import against Active Directory",
      tier: "high",
      intent: formatImportResultSummary(counts) || "Applies the previewed plan to Active Directory.",
      notes: [
        "Accounts are created and linked as shown in the preview.",
        "Passwords are generated server-side and never shown in the UI.",
      ],
      phrase: "IMPORT",
      confirmLabel: "Run live import",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleImport(true, button);
    if (choice !== CONFIRMED) return;
  }

  // AD Connect sync is only a step at all when this install has it configured.
  // Without that check the pane lists a sync phase and then tries to drive it
  // against a feature that is switched off.
  const syncAvailable = Boolean(appConfig?.adsync?.enabled);
  let wantsSync = !dryRun && syncAvailable && Boolean($("run-adsync")?.checked);
  const wantsLicense = !dryRun && Boolean(appConfig?.licensing?.enabled);
  // Explicitly false rather than null on a live run: the checkbox is the
  // operator's answer for this import, and it has to be able to say no to a
  // configured default as clearly as it says yes. A dry run sends null and the
  // server refuses to post regardless.
  const wantsBanner = dryRun ? null : Boolean($("post-banner")?.checked);
  if (wantsLicense && !wantsSync && syncAvailable) {
    // Licensing needs the account present in Entra, so it pulls a sync along
    // with it — but only where sync is available to pull. Otherwise the licence
    // step waits for AD Connect's own schedule instead of forcing a cycle.
    wantsSync = true;
    const syncBox = $("run-adsync");
    if (syncBox) syncBox.checked = true;
  }
  const useStaged = wantsSync || wantsLicense;
  const syncTimeout = Number(appConfig?.adsync?.wait_for_completion_seconds ?? 600);
  const syncPoll = Number(appConfig?.adsync?.wait_poll_seconds ?? 10);
  const syncMaxAttempts = Number(appConfig?.adsync?.wait_max_attempts ?? 0);
  const licensePoll = Number(appConfig?.licensing?.cloud_user_poll_seconds ?? 15);
  const licenseMaxAttempts = Number(appConfig?.licensing?.assign_max_attempts ?? 0);
  const rowCounts = summarizeImportRows();
  const importRows = getActionableRowsForImport();

  if (!dryRun && rowCounts.actionable === 0) {
    throw new Error("No rows set to import — all rows are SKIP (e.g. DUPLICATE_ID).");
  }

  await withLoading(button, async () => {
    importActivePhase = null;
    let data;

    if (dryRun || !useStaged) {
      const title = dryRun ? "Import dry run" : "Import";
      data = await runWithActivity(
        title,
        [
          { id: "import", label: dryRun ? "Simulate import" : "Import to AD" },
          { id: "report", label: "Report" },
        ],
        async ({ setPhase, log }) => {
          setPhase("import", "active", dryRun ? "Simulating…" : "Importing…");
          setLoadingLabel(button, dryRun ? "Dry running…" : "Importing…");
          const started = await runImport({
            plannedRows: importRows,
            sourceFiles: lastPreview.source_files,
            dryRun,
            runAdsync: wantsSync,
            assignLicense: wantsLicense,
            postBanner: wantsBanner,
            studentIdentityPilot: lastPreview.student_identity_pilot_used,
            background: true,
          });
          if (started.job_id) log(`Job ${started.job_id} started`);
          const result = await followImportJob(started.job_id, {
            onProgress: ({ done, total }) => {
              const verb = dryRun ? "Simulating" : "Importing";
              setPhase("import", "active", total ? `${verb}… ${done} of ${total} row(s)` : `${verb}…`);
            },
          });
          setPhase("import", "done", formatImportResultSummary(result.summary));
          if (result.job_id) log(`Job ${result.job_id}`);
          logBannerImportResult(result.banner, log);
          setPhase("report", "done", "Report ready");
          return result;
        },
      );
    } else {
      // Only list steps this run will actually take. A phase that is listed but
      // never runs reads as work that stalled, which is exactly what an install
      // without AD Connect sync used to see.
      const stepLabels = [
        "Create accounts in AD",
        ...(wantsSync ? ["Azure AD Connect sync"] : []),
        ...(wantsLicense ? ["Verify Entra + assign M365 licenses"] : []),
      ];
      const stepIds = [
        "create",
        ...(wantsSync ? ["sync"] : []),
        ...(wantsLicense ? ["license"] : []),
      ];
      resetActivityPane(
        "Live import",
        stepIds.map((id, index) => ({ id, label: `${index + 1}. ${stepLabels[index]}` })),
      );

      importActivePhase = "create";
      const actionParts = [];
      if (rowCounts.create) actionParts.push(`${rowCounts.create} create`);
      if (rowCounts.update) actionParts.push(`${rowCounts.update} update`);
      if (rowCounts.link) actionParts.push(`${rowCounts.link} link`);
      const createDetail =
        rowCounts.skipped > 0
          ? `Importing ${actionParts.join(", ")} — ${rowCounts.skipped} duplicate(s) not sent to server`
          : `Importing ${actionParts.join(", ")} in on-prem AD…`;
      setActivityPhase("create", "active", createDetail);
      startActivityPhaseTimer("create", createDetail);
      setLoadingLabel(button, `Importing ${rowCounts.actionable} row(s)…`);
      try {
        const started = await runImport({
          plannedRows: importRows,
          sourceFiles: lastPreview.source_files,
          dryRun: false,
          runAdsync: false,
          assignLicense: false,
          // Sent with step 1, where the accounts are actually made. Banner
          // needs nothing from the sync or licensing steps that follow.
          postBanner: wantsBanner,
          studentIdentityPilot: lastPreview.student_identity_pilot_used,
          // Runs on the server; this tab follows the job. A long run used to
          // outlast the reverse proxy's timeout and read as a failure while
          // the server carried on creating accounts.
          background: true,
        });
        data = await followImportJob(started.job_id, {
          onProgress: ({ done, total }) => {
            const detail = total ? `${createDetail} — ${done} of ${total} row(s)` : createDetail;
            setActivityPhase("create", "active", detail);
            setLoadingLabel(button, total ? `Importing ${done}/${total}…` : `Importing…`);
          },
        });
        setActivityPhase(
          "create",
          "done",
          `${formatImportResultSummary(data.summary)} — job ${data.job_id || ""}`.trim(),
        );
        // Reported under the create step, which is where the post happened: it
        // rides with step 1 rather than waiting on the sync below it.
        logBannerImportResult(data.banner, appendActivityLog);
      } catch (createErr) {
        setActivityPhase("create", "error", createErr.message || "Import failed");
        throw createErr;
      }

      let syncWait = null;
      let syncStart = null;
      if (wantsSync) {
        importActivePhase = "sync";
        setActivityPhase("sync", "active", "Checking AD Connect on MVSU-AZURE…");
        setLoadingLabel(button, "Waiting for AD sync…");
        let preStatus;
        try {
          preStatus = await fetchAdSyncStatus();
        } catch (statusErr) {
          appendActivityLog(`Sync status read failed — ${statusErr.message}`, { level: "warning" });
          preStatus = {};
        }
        const baselineSnapshot = adSyncSchedulerSnapshot(preStatus);
        startActivityPhaseTimer("sync", "Waiting for AD Connect sync…");
        const syncResult = await runSyncUntilComplete({
          baselineSnapshot,
          timeoutSeconds: syncTimeout,
          pollSeconds: syncPoll,
          maxAttempts: syncMaxAttempts,
          onProgress: ({ attempt, phase, message, elapsed, progress }) => {
            if (phase === "wait" && elapsed != null) {
              setActivityPhase(
                "sync",
                "active",
                `Attempt ${attempt} — ${Math.floor(elapsed)}s — ${progress || message}`,
              );
              setLoadingLabel(button, `Waiting for AD sync (${Math.floor(elapsed)}s)…`);
            } else {
              setActivityPhase("sync", "active", message || `Sync attempt ${attempt}…`);
              setLoadingLabel(button, message || "Waiting for AD sync…");
            }
          },
        });
        syncStart = syncResult.syncStart;
        syncWait = syncResult.syncWait;
        data = {
          ...data,
          adsync: {
            ...syncStart,
            wait: syncWait,
            attempts: syncResult.attempts,
            total_waited_seconds: syncResult.total_waited_seconds,
          },
        };
        setActivityPhase(
          "sync",
          "done",
          `Completed in ${syncResult.total_waited_seconds}s`
            + (syncResult.attempts > 1 ? ` (${syncResult.attempts} attempts)` : "")
            + ` — ${syncWait.progress || syncWait.last_successful_sync || "cycle finished"}`,
        );
        // Write it onto the job. The sync runs from here so the pane can show
        // progress, which is why the server never saw the outcome and every
        // staged import's report read `adsync: null` — leaving "did AD Connect
        // run for this batch?" unanswerable a week later, which is precisely
        // when it gets asked. Best-effort: the accounts exist by now, and a
        // report field is not worth failing the import over.
        try {
          await recordJobAdsync(data.job_id, {
            syncStart,
            syncWait,
            attempts: syncResult.attempts,
            totalWaitedSeconds: syncResult.total_waited_seconds,
          });
        } catch (recordErr) {
          appendActivityLog(`Sync outcome not recorded on the job — ${recordErr.message}`, { level: "warning" });
        }
      } else if (!syncAvailable) {
        // Not listed as a phase, so say it once in the log instead of leaving
        // the operator to wonder whether a sync was meant to happen.
        appendActivityLog("AD Connect sync is not enabled — skipping sync step.");
      }

      if (wantsLicense) {
        importActivePhase = "license";
        setActivityPhase("license", "active", "Waiting for Entra, then assigning M365 licenses…");
        setLoadingLabel(button, "Assigning M365 licenses…");
        startActivityPhaseTimer("license", "Assigning M365 licenses…");
        const licensed = await assignJobLicensesUntilComplete(data.job_id, {
          syncWait,
          pollSeconds: licensePoll,
          maxAttempts: licenseMaxAttempts,
          onProgress: ({ attempt, message }) => {
            setActivityPhase("license", "active", message || `License attempt ${attempt}…`);
            setLoadingLabel(button, message || "Assigning M365 licenses…");
          },
        });
        data = {
          ...data,
          ...licensed,
          licensing: licensed.licensing,
          rows: licensed.rows ?? data.rows,
          summary: licensed.summary ?? data.summary,
        };
        const entraNote = licensed.licensing?.entra_wait?.message;
        const assigned = Number(licensed.licensing?.summary?.ASSIGNED || 0);
        const failed = Number(licensed.licensing?.summary?.FAILED || 0);
        const attempts = licensed.licensingAttempts || 1;
        if (licensed.licensing?.status === "failed" && !assigned) {
          setActivityPhase("license", "error", licensed.licensing?.message || "License assignment failed");
        } else {
          const parts = [];
          if (entraNote) parts.push(entraNote);
          if (assigned) parts.push(`${assigned} licensed`);
          if (failed) parts.push(`${failed} failed`);
          if (attempts > 1) parts.push(`${attempts} attempts`);
          setActivityPhase("license", failed ? "warn" : "done", parts.join(" · ") || "Complete");
        }
      } else {
        setActivityPhase("license", "skipped", "Licensing disabled in config");
      }
    }

    activeJobId = data.job_id || "";
    displayJobResult(data);
    recordJob(data);

    const failed = data.summary?.FAILED || 0;
    const licenseFailed = Number(data.licensing?.summary?.FAILED || 0);
    const licenseOk = Number(data.licensing?.summary?.ASSIGNED || 0)
      + Number(data.licensing?.summary?.ALREADY_ASSIGNED || 0);
    if (failed || licenseFailed) {
      const parts = [formatImportResultSummary(data.summary)];
      if (licenseOk) parts.push(`${licenseOk} licensed`);
      if (licenseFailed) parts.push(`${licenseFailed} license failed`);
      showToast(`Import finished — ${parts.filter(Boolean).join(", ")}`, "warning");
    } else {
      minimizeActivityPane();
    }
    importActivePhase = null;
  }, { loadingLabel: dryRun ? "Dry running…" : "Creating in AD…" });
}

async function handleAssignLicenses(button) {
  const jobId = button?.dataset?.jobId || activeJobId;
  if (!jobId) throw new Error("No import job loaded");
  const licenseChoice = await confirmAction({
    title: "Assign Office A1 licences",
    tier: "medium",
    intent: "Every CREATED account in this job gets an Office A1 licence in Entra ID.",
    notes: ["Requires the accounts to have synced to Entra already."],
    confirmLabel: "Assign licences",
  });
  if (licenseChoice !== CONFIRMED) return;

  let licensePhase = "entra";
  await withLoading(
    button,
    async () => {
      resetActivityPane("M365 license assignment", [
        { id: "entra", label: "1. Verify accounts in Entra" },
        { id: "license", label: "2. Assign Office A1 licenses" },
      ]);
      appendActivityLog(`Job ${jobId} — waiting for CREATED accounts in Graph`, { level: "info" });

      licensePhase = "entra";
      setActivityPhase("entra", "active", "Polling Entra until CREATED mailboxes appear…");
      const stopTick = startActivityPhaseTimer("entra", "Checking Entra");

      let data;
      try {
        data = await assignJobLicenses(jobId);
      } finally {
        stopTick();
      }

      const entra = data.licensing?.entra_wait;
      if (entra?.status === "completed") {
        setActivityPhase("entra", "done", `${entra.message} (${entra.waited_seconds ?? "?"}s)`);
        appendActivityLog(entra.message, { level: "success" });
      } else if (entra?.status === "timeout" || entra?.status === "failed") {
        setActivityPhase("entra", "error", entra.message || "Entra verification failed");
        appendActivityLog(entra.message || "Entra verification failed", { level: "error" });
      } else if (data.licensing?.status === "failed" && data.licensing?.message?.includes("sync")) {
        setActivityPhase("entra", "error", data.licensing.message);
      } else {
        setActivityPhase("entra", "done", "Entra check complete");
      }

      licensePhase = "license";
      setActivityPhase("license", "active", "Assigning Office A1 licenses in Graph…");
      const summary = data.licensing?.summary || {};
      const assigned = Number(summary.ASSIGNED || 0) + Number(summary.ALREADY_ASSIGNED || 0);
      const failed = Number(summary.FAILED || 0);
      const licenseStatus = data.licensing?.status;

      if (licenseStatus === "failed" && !assigned) {
        setActivityPhase("license", "error", data.licensing?.message || "License assignment failed");
        appendActivityLog(data.licensing?.message || "License assignment failed", { level: "error" });
      } else {
        const parts = [];
        if (summary.ASSIGNED) parts.push(`${summary.ASSIGNED} assigned`);
        if (summary.ALREADY_ASSIGNED) parts.push(`${summary.ALREADY_ASSIGNED} already licensed`);
        if (failed) parts.push(`${failed} failed`);
        setActivityPhase("license", failed ? "error" : "done", parts.join(" · ") || "Complete");
        appendActivityLog(parts.join(", ") || "Licenses applied", { level: failed ? "warning" : "success" });
      }

      activeJobId = data.job_id || jobId;
      displayJobResult(data);
      recordJob(data);

      if (failed) {
        showToast(`Licenses: ${assigned} ok, ${failed} failed`, "warning");
      } else {
        showToast(`M365 licenses applied — ${assigned} account(s)`, "success");
        minimizeActivityPane();
      }
    },
    { loadingLabel: "Assigning licenses…" },
  ).catch((err) => {
    setActivityPhase(licensePhase, "error", String(err));
    appendActivityLog(String(err), { level: "error" });
    throw err;
  });
}

// Mirrors detect_csv_format() in app/transform/source_parser.py.
const STUDENT_COLUMNS = ["ID", "FNAME", "LNAME", "UCID"];
const STAFF_COLUMNS = ["ID", "FIRST_NAME", "LAST_NAME", "UCID"];

async function detectCsvUserType(file) {
  const chunk = await file.slice(0, 4096).text();
  const firstLine = chunk.replace(/^\uFEFF/, "").split(/\r?\n/, 1)[0] || "";
  const columns = firstLine
    .split(",")
    .map((col) => col.trim().replace(/^"|"$/g, "").toUpperCase());
  const hasAll = (required) => required.every((name) => columns.includes(name));
  if (hasAll(STUDENT_COLUMNS)) return "student";
  if (hasAll(STAFF_COLUMNS)) return "staff";
  return null;
}

async function autoDetectUserType(files) {
  if (!files?.length) {
    updateMixedBatchWarning(files);
    return;
  }
  let detected = null;
  try {
    detected = await detectCsvUserType(files[0]);
  } catch {
    updateMixedBatchWarning(files);
    return;
  }
  if (detected) {
    const select = $("user-type");
    if (select && select.value !== detected) {
      select.value = detected;
      updateTargetOuDisplay();
      updatePersonIdLabels(detected);
      lastPreview = null;
      showToast(
        `Detected ${detected} CSV format — user type set to ${detected === "staff" ? "Staff" : "Student"}`,
        "info",
      );
    }
  }
  updateMixedBatchWarning(files);
}

const USER_TYPE_LABELS = { student: "Student", staff: "Staff" };
const MIXED_WARN_CLASSES = ["feedback-warning", "feedback-warning-surface"];
const MIXED_INFO_CLASSES = ["feedback-info", "theme-accent-surface", "theme-accent-border"];

function renderImportFileBadges(files, formats) {
  const el = $("file-list");
  if (!el) return;
  if (!files?.length) {
    el.textContent = "No files selected";
    return;
  }
  el.textContent = Array.from(files)
    .map((file, i) => `${file.name} · ${USER_TYPE_LABELS[formats[i]] || "Unknown format"}`)
    .join(", ");
}

function setImportActionsBlocked(blocked) {
  for (const id of ["preview-btn", "dry-run-btn", "import-btn"]) {
    const btn = $(id);
    if (btn) btn.disabled = blocked;
  }
}

/**
 * Say up front how many campus IDs in this batch are on more than one account.
 * Row-by-row disclosure means an operator only learns the scale of it by
 * approving their way through the grid.
 */
function renderDuplicateIdBanner(summary) {
  const banner = $("duplicate-id-banner");
  if (!banner) return;
  const rowCount = summary?.row_count ?? 0;
  if (!rowCount) {
    banner.classList.add("hidden");
    banner.textContent = "";
    return;
  }
  const ids = summary.id_count === 1 ? "1 campus ID" : `${summary.id_count} campus IDs`;
  const rows = rowCount === 1 ? "1 row" : `${rowCount} rows`;
  const undecided = summary.needs_decision_count
    ? ` ${summary.needs_decision_count} need a decision before anything is written — filter to NEEDS_REVIEW to work through them.`
    : " Warden picked the live account on each; expand a row to see the others.";
  banner.textContent = `${ids} in this batch are on more than one AD account (${rows}).${undecided}`;
  banner.classList.remove("hidden");
}

async function updateMixedBatchWarning(files) {
  const warning = $("mixed-batch-warning");
  if (!warning) return;
  const importInput = $("csv-files");
  const isImportFiles = Boolean(importInput && files === importInput.files);

  let formats = [];
  if (files?.length) {
    formats = await Promise.all(
      [...files].map((file) => detectCsvUserType(file).catch(() => null)),
    );
  }
  if (isImportFiles) renderImportFileBadges(files, formats);

  const unique = [...new Set(formats.filter(Boolean))];
  const mixed = unique.length > 1;
  const allowMixed = Boolean(appConfig?.import?.allow_mixed_batch);

  if (isImportFiles) {
    mixedBatchState = { mixed, allowed: allowMixed };
    setImportActionsBlocked(mixed && !allowMixed);
    const select = $("user-type");
    if (select) {
      select.disabled = mixed && allowMixed;
      select.title =
        mixed && allowMixed ? "Mixed batch — user type comes from each file's format" : "";
    }
  }

  if (!mixed) {
    warning.classList.add("hidden");
    warning.textContent = "";
    return;
  }
  warning.classList.remove("hidden", ...MIXED_WARN_CLASSES, ...MIXED_INFO_CLASSES);
  warning.classList.add(...(allowMixed ? MIXED_INFO_CLASSES : MIXED_WARN_CLASSES));
  warning.textContent = allowMixed
    ? "Mixed batch — student and staff rows will be routed to their own OU, email domain, and extensionAttribute1 by file format."
    : "This upload mixes student and staff CSV formats. Remove one set or upload separately — or enable mixed batch in Settings.";
}

function setupDropZone(zoneId, inputId, listId, emptyText, onFiles) {
  const zone = $(zoneId);
  const input = $(inputId);
  if (!zone || !input) return;

  const handleFiles = () => {
    updateFileList(input.files, listId, emptyText);
    if (onFiles) onFiles(input.files);
  };

  zone.addEventListener("click", () => input.click());
  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    zone.classList.add("drop-zone-active");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("drop-zone-active"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("drop-zone-active");
    if (e.dataTransfer.files.length) {
      input.files = e.dataTransfer.files;
      handleFiles();
    }
  });
  input.addEventListener("change", handleFiles);
}

function wireEvents() {
  $("test-connection").addEventListener("click", () => {
    checkAdConnection().catch(() => {});
  });

  $("discover-ous").addEventListener("click", (e) => {
    handleDiscoverOus(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("adsync-status").addEventListener("click", (e) => {
    handleAdSyncStatus(e.currentTarget).catch((err) => {
      setAdSyncStatus("error", String(err));
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("adsync-delta").addEventListener("click", (e) => {
    handleAdSync("delta", e.currentTarget).catch((err) => {
      setAdSyncStatus("error", String(err));
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("adsync-initial").addEventListener("click", (e) => {
    handleAdSync("initial", e.currentTarget).catch((err) => {
      setAdSyncStatus("error", String(err));
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("user-type").addEventListener("change", () => {
    updateTargetOuDisplay();
    updatePersonIdLabels($("user-type").value);
    const pilotWrap = $("student-pilot-toggle-wrap");
    if (pilotWrap) {
      pilotWrap.classList.toggle("hidden", $("user-type").value !== "student");
    }
    lastPreview = null;
  });

  $("import-mode-csv")?.addEventListener("click", () => setImportMode("csv"));
  $("import-mode-paste")?.addEventListener("click", () => setImportMode("paste"));
  setImportMode("csv");

  $("preview-btn").addEventListener("click", (e) => {
    handlePreview(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("dry-run-btn").addEventListener("click", (e) => {
    handleImport(true, e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("import-btn").addEventListener("click", (e) => {
    handleImport(false, e.currentTarget).catch((err) => {
      if (importActivePhase) {
        setActivityPhase(importActivePhase, "error", String(err));
      }
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("assign-licenses-btn")?.addEventListener("click", (e) => {
    handleAssignLicenses(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("status-filter").addEventListener("change", applyFilters);
  $("search-filter").addEventListener("input", debounce(applyFilters));
  $("filter-review")?.addEventListener("change", applyFilters);
  $("bulk-action-select")?.addEventListener("change", (event) => {
    const action = event.target.value;
    if (!action) return;
    const { applied, reason } = applyBulkAction(action);
    event.target.value = "";
    showToast(applied ? `${applied} row(s) set to ${action}` : reason, applied ? "success" : "warning");
  });

  // From the markup, not one hand-written line per tab. The licensing tab was
  // added with a panel, a WORKSPACES entry and no click handler, and the
  // symptom was a tab that highlighted nothing — which is the exact failure the
  // workspace table was made declarative to stop.
  for (const tab of document.querySelectorAll(".workspace-tab")) {
    tab.addEventListener("click", () => goToWorkspace(tab.dataset.workspace || "import"));
  }
  document.querySelectorAll(".audit-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => setAuditUiMode(btn.dataset.auditMode || "ad"));
  });
  // The empty state's run button is the mode's own run button, clicked from
  // where the operator is looking. Delegating rather than duplicating means the
  // dry-run guards, permission gates and loading labels all still apply.
  $("audit-empty-run")?.addEventListener("click", (event) => {
    const target = event.currentTarget.dataset.runButton;
    if (target) $(target)?.click();
  });
  wireJobsDashboard();
  // Licensing wires itself the first time it is opened: the subscription list
  // is a Graph call, and an install that never licenses anything should not pay
  // for it on every page load.
  let licensingReady = false;
  window.addEventListener("warden:workspace-licensing", () => {
    if (licensingReady) return;
    licensingReady = true;
    initLicensingWorkspace({
      tray: createActionTray({
        trayId: "licensing-action-bar",
        actionsId: "licensing-tray-actions",
        modeId: "licensing-dry-run",
      }),
      actions: {
        preview: (button) => handleLicensePreview(button),
        assign: (dry, button, options) => handleLicenseAssign(dry, button, options).catch(toastError),
        groupMove: (dry, button) => handleLicenseGroupMove(dry, button).catch(toastError),
      },
    });
    loadLicensingSkus(fetchLicensingSkus).catch(() => {});
  });
  window.addEventListener("warden:workspace-jobs", () => onJobsWorkspaceShown());
  window.addEventListener("warden:workspace-user-editor", () => onUserEditorWorkspaceShown());
  window.addEventListener("warden:workspace-settings", () => {
    loadSettingsForm().catch((err) => showToast(String(err), "error"));
  });
  window.addEventListener("warden:open-job", (event) => {
    const jobId = event.detail?.jobId;
    if (jobId) {
      openJobInJobsWorkspace(jobId).catch((err) => showToast(String(err), "error"));
    }
  });
  setAuditUiMode("ad");
  $("settings-reload-btn")?.addEventListener("click", () => {
    loadSettingsForm()
      .then(() => showToast("Settings reloaded from disk", "info"))
      .catch((err) => showToast(String(err), "error"));
  });
  $("server-restart-btn")?.addEventListener("click", (e) => {
    // Settings keeps its own button because the surrounding copy explains what a
    // restart costs; the System rail is the shortcut for people who know.
    handleServerRestart(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });
  $("settings-save-btn")?.addEventListener("click", (e) => {
    withLoading(e.currentTarget, async () => {
      const updates = collectSettingsUpdates();
      const data = await saveConfigSettings(updates);
      populateSettingsForm(data.settings || {});
      applyConfigSummary(data.summary);
      const count = (data.changed || []).length;
      showToast(
        count ? `Saved ${count} setting${count === 1 ? "" : "s"} to config.yaml` : "No changes to save",
        count ? "success" : "info",
      );
      setDebugOutput(data);
    }, { loadingLabel: "Saving…" }).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });
  $("audit-run-btn")?.addEventListener("click", (e) => {
    handleAdAudit(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("cloud-alias-audit-btn")?.addEventListener("click", (e) => {
    handleCloudAliasAudit(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("cloud-audit-btn")?.addEventListener("click", (e) => {
    handleCloudAudit(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("recycle-audit-btn")?.addEventListener("click", (e) => {
    handleAdRecycleAudit(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  // The audit action tray. One entry per action; dry run is the tray's mode.
  // Sixteen button ids used to live in index.html for the same six actions, and
  // nothing could read them — plan 07's palette can read this.
  auditTray = createActionTray({
    trayId: "audit-action-bar",
    actionsId: "audit-tray-actions",
    modeId: "audit-dry-run",
  });
  // The fixed half of the registry. Sync repairs are appended to it from the
  // current selection — see the listener below — because which of them apply is
  // a property of the rows rather than of the mode.
  const baseTrayActions = [
    {
      id: "move",
      label: "Move OU",
      tone: "danger",
      modes: ["ad"],
      title: "Move the selected accounts to the OU named beside this button",
      run: (dry, btn) => handleRemediation("MOVE_OU", dry, btn).catch(toastError),
    },
    {
      id: "disable",
      label: "Disable",
      tone: "danger",
      modes: ["ad"],
      run: (dry, btn) => handleRemediation("DISABLE", dry, btn).catch(toastError),
    },
    {
      id: "cloud-restore",
      label: "Restore in Entra",
      tone: "primary",
      modes: ["cloud"],
      title: "Recycle bin only — a DISABLED account needs enable, not restore",
      run: (dry, btn) => handleCloudRestore(dry, btn).catch(toastError),
    },
    {
      id: "ad-restore",
      label: "Restore in AD",
      tone: "primary",
      modes: ["recycle"],
      title: "Restore deleted objects to their last known parent OU",
      run: (dry, btn) => handleAdRecycleRestore(dry, btn).catch(toastError),
    },
    {
      id: "cloud-enable",
      label: "Enable in Entra",
      tone: "primary",
      modes: ["cloud"],
      run: (dry, btn) => handleCloudEnable(dry, btn).catch(toastError),
    },
    {
      id: "cloud-delete",
      label: "Delete in Entra",
      tone: "danger",
      modes: ["cloud"],
      title: "Soft-delete — recoverable from the recycle bin for about 30 days",
      run: (dry, btn) => handleCloudDelete(dry, btn).catch(toastError),
    },
    {
      id: "alias-fix",
      label: "Fix aliases",
      tone: "danger",
      modes: ["cloud_alias"],
      run: (dry, btn) => handleCloudAliasFix(dry, btn).catch(toastError),
    },
  ];
  auditTray?.setActions(baseTrayActions);
  setAuditTray(auditTray);

  // Rebuilt on every selection change, and only in sync mode — everywhere else
  // the registry is exactly what it was.
  let lastSyncTraySignature = "";
  window.addEventListener("warden:audit-selection", (event) => {
    if (event.detail?.mode !== "sync") {
      if (lastSyncTraySignature) {
        lastSyncTraySignature = "";
        auditTray?.setActions(baseTrayActions);
      }
      return;
    }
    const actions = syncTrayActions(getSelectedAuditRowsForSyncHeal());
    const signature = actions.map((action) => action.id).join(",");
    // setActions re-renders, which would throw away the tray's dry-run styling
    // pass on every checkbox click. Only rebuild when the offered set changed.
    if (signature === lastSyncTraySignature) return;
    lastSyncTraySignature = signature;
    auditTray?.setActions([...baseTrayActions, ...actions]);
  });

  // Labels and explanations for the repairs come from the server, so a heal
  // cannot be offered on screen without the description of what it runs.
  fetchSyncHealActions()
    .then((payload) => setSyncHealCatalog(payload.actions || []))
    .catch(() => {
      /* Reader-tier accounts and an offline server both land here; the tray
         falls back to the action id, which is still true. */
    });


  $("sync-health-btn")?.addEventListener("click", (e) => {
    handleSyncHealthScan(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });

  $("audit-category-filter")?.addEventListener("change", applyAuditFilters);
  $("audit-search-filter")?.addEventListener("input", debounce(applyAuditFilters));
  $("compare-run-btn")?.addEventListener("click", (e) => {
    handleAdCompare(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });
  bindAuditSelectionHandlers();

  wireConfirmDialog();
  wireActivityPane();

  $("refresh-history")?.addEventListener("click", () => {
    refreshJobHistory().catch((err) => showToast(String(err), "error"));
  });
}

installFetchInterceptor();

/**
 * Drop this browser's cached preferences on the way out.
 *
 * Preferences syncing to the server is only half the fix for a shared profile
 * on the admin workstation — without this, the next person to sign in sees the
 * previous one's theme and density applied before their own arrive.
 */
function wireSignOut() {
  $("sign-out-link")?.addEventListener("click", () => {
    clearLocalPreferences();
  });
}

/**
 * Controls in the system rail that carry a permission.
 *
 * Gated here rather than in the rail's own wiring because the rail is built
 * before `/api/auth/me` answers, and a control that renders enabled and then
 * collects a 403 is the pattern the commit gate exists to avoid everywhere else.
 */
function applyRailGates() {
  applyPermissionGate($("rail-server-update"), "server.update", {
    enabledTitle: "Pull the latest code from git and restart into it",
    roleHint: "Warden.Admin",
  });
  applyPermissionGate($("rail-server-restart"), "server.restart", {
    enabledTitle: "Stop this instance and start a fresh process — signs out every operator",
    roleHint: "Warden.Admin",
  });
}

async function showSignedInOperator() {
  const target = $("operator-identity");
  try {
    const identity = await fetchIdentity();
    if (!identity) return;
    // Permission-gated buttons read this, so record it before touching chrome.
    configureIdentity(identity);
    applyRailGates();
    if (!target) return;
    const roles = (identity.roles || []).map((role) => role.replace("Warden.", "")).join(", ");
    if (identity.auth_enabled) {
      target.textContent = `${identity.user_principal_name}${roles ? ` · ${roles}` : ""}`;
      target.title = `Signed in — permissions: ${(identity.permissions || []).join(", ")}`;
    } else {
      target.textContent = "Sign-in disabled — local development";
      target.title = "security.auth.enabled is false in config.yaml";
    }
  } catch {
    // Identity is informational chrome; never block the app on it.
  }
}

let auditTray = null;

/** Every tray action reports failures the same way. */
const toastError = (err) => showToast(String(err), "error");

async function init() {
  initThemeEditor();
  initThemeManager();
  initDensity();
  initSettingsConsole();
  await showSignedInOperator();
  // After first paint, deliberately. boot.js has already applied the palette
  // from localStorage; this reconciles that cache against the server, which is
  // the record. A round-trip in front of the first paint would trade a papercut
  // for a flash of unstyled console.
  await initPreferences();
  wireSignOut();
  setupDropZone("drop-zone", "csv-files", "file-list", "No files selected", autoDetectUserType);
  setupDropZone("compare-drop-zone", "compare-csv-files", "compare-file-list", "No file selected", autoDetectUserType);
  // No type auto-detect here: a licence roster is a list of IDs, and which
  // licence it gets is the operator's choice above rather than something to
  // infer from the file.
  wireEvents();
  wireUserEditor();
  wireNameLookup({
    onJob: (data) => {
      activeJobId = data.job_id || activeJobId;
      recordJob(data);
    },
    // Picking a candidate on an ambiguous row is the disambiguation step the
    // lookup never had — it hands off to the detail card.
    onPickCandidate: ({ dn }) => {
      openUserFromUrl({ dn }).catch((err) => showToast(String(err), "error"));
    },
  });
  // The command palette. Every command clicks the control that already owns the
  // action, rather than calling the handler behind it — so a destructive command
  // still meets the consent dialog that control raises. The palette is a way to
  // reach a thing, never a second path around the guard rail in front of it.
  initPalette();
  const clicks = (id) => () => document.getElementById(id)?.click();
  const exists = (id) => () => Boolean(document.getElementById(id));
  registerCommands([
    // The account rail's own entries, from the registry that renders it — one
    // definition, two surfaces. `available` keeps them out of the list when no
    // account is open, or when the action does not apply to the one that is.
    ...accountRailCommands(),
    { label: "Refresh the shared snapshot", hint: "", run: clicks("rail-snapshot-refresh") },
    { label: "Test the AD connection", run: clicks("test-connection") },
    { label: "Discover OUs", run: clicks("discover-ous") },
    { label: "Azure AD Connect — sync status", run: clicks("adsync-status") },
    { label: "Azure AD Connect — force delta sync", run: clicks("adsync-delta") },
    { label: "Restart the Warden server", run: clicks("rail-server-restart") },
    { label: "Collapse or expand the sidebar", hint: "Ctrl+B", run: () => toggleSidebar() },
    {
      label: "Reset pane layout",
      hint: "Reload to apply",
      run: () => {
        const n = resetShellLayout();
        showToast(
          n ? `Cleared ${n} saved layout value(s) — reload the page` : "No saved layout to reset",
          "info",
        );
      },
    },
    // Deferred a tick: the palette runs a command from inside the click that
    // chose it, and that click is still on its way to the document listener
    // that dismisses this menu. Opening it synchronously opens and shuts it.
    { label: "Recent reports", run: () => setTimeout(toggleReportMenu, 0) },
    {
      label: "Export the job list as CSV",
      run: clicks("jobs-export-index-btn"),
      available: exists("jobs-export-index-btn"),
    },
    {
      // Clicks the control, like every other command here — so the send meets
      // the same typed confirmation an operator would get from the panel.
      label: "Send the SSO document for this account",
      run: clicks("ue-sso-send-btn"),
      // Only while a record is actually open — the button is in the markup
      // whether or not there is an account behind it.
      available: () => Boolean(
        document.getElementById("ue-sso-send-btn")
        && !document.getElementById("user-editor-detail")?.classList.contains("hidden"),
      ),
    },
    { label: "Run the AD audit", run: clicks("audit-run-btn"), available: exists("audit-run-btn") },
    { label: "Preview the loaded import", run: clicks("preview-btn"), available: exists("preview-btn") },
  ]);

  initResizers();
  initImportShell();
  initAuditShell();
  // The inspector's handoff to the Users workspace. It goes through an event
  // rather than a direct call so ui.js does not have to import user-editor.js,
  // which already imports ui.js — that cycle is a dead page, not a warning.
  window.addEventListener("warden:open-user", (event) => {
    const { dn = "", cloudId = "" } = event.detail || {};
    setWorkspace("user-editor");
    openUserFromUrl({ dn, cloudId }).catch((err) => {
      showToast(`Could not open the account: ${err}`, "error");
    });
  });
  // After the resizers: makeSplitResizer's restore() clears inline sizing on
  // the pane it owns, which would wipe a collapsed rail's width.
  // No onWorkspace override — the shortcut clicks the real tab, so it picks up
  // the URL update and snapshot refresh that goToWorkspace does.
  initSidebar();
  initReportMenu({ onOpenJobsWorkspace: () => setWorkspace("jobs") });
  initStatusMenus();
  initSystemRail();
  applyStartupDeepLink();

  try {
    await loadConfig();
  } catch (error) {
    showToast(`Config load failed: ${error}`, "warning");
  }

  refreshJobHistory().catch(() => {
    renderJobHistory([]);
  });

  checkAdConnection({ quiet: true }).catch(() => {});
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => {
    init();
  });
} else {
  init();
}
