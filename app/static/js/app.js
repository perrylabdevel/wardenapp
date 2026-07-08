/**
 * Application wiring — event handlers and state.
 * Option B: migrate state to React (useState/useReducer) and keep api.js.
 */

import {
  assignJobLicenses,
  compareCsvToAd,
  discoverOus,
  fetchAdSyncStatus,
  fetchConfig,
  fetchConfigSettings,
  fetchJob,
  fetchJobHistory,
  previewImport,
  runAdAudit,
  runImport,
  runRemediation,
  saveConfigSettings,
  testConnection,
  triggerAdSync,
} from "./api.js?v=14";
import {
  $,
  applyAuditFilters,
  applyFilters,
  applySuggestedOusToSettingsForm,
  bindAuditSelectionHandlers,
  collectSettingsUpdates,
  configureAuditPanel,
  displayAuditJobResult,
  displayJobResult,
  getRowsForImport,
  getSelectedAuditRows,
  populateSettingsForm,
  renderJobHistory,
  setAdStatus,
  setAdSyncStatus,
  setDebugOutput,
  setWorkspace,
  showToast,
  updateFileList,
  updateAuditSelectionCount,
  updateAssignLicensesButton,
  updatePersonIdLabels,
  withLoading,
} from "./ui.js?v=17";
import { initResizers } from "./resize.js?v=2";
import { wireUserEditor } from "./user-editor.js?v=4";

let lastPreview = null;
let configuredOus = { student: "", staff: "" };
let appConfig = null;
let activeJobId = "";
let jobHistory = [];

function debounce(fn, ms = 180) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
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
  updateTargetOuDisplay();
  updatePersonIdLabels($("user-type")?.value || "student");
  const adsyncCheckbox = $("run-adsync");
  if (adsyncCheckbox && data.adsync?.auto_sync_after_import !== undefined) {
    adsyncCheckbox.checked = Boolean(data.adsync.auto_sync_after_import);
  }
  const suffixSelect = $("suffix-strategy");
  const defaultSuffix = data.sam_account?.default_suffix_strategy;
  if (suffixSelect && defaultSuffix) {
    suffixSelect.value = defaultSuffix;
  }
}

async function loadSettingsForm() {
  const data = await fetchConfigSettings();
  populateSettingsForm(data.settings || {});
}

function applyConfigSummary(summary) {
  if (!summary) return;
  appConfig = summary;
  configuredOus = summary.ous || configuredOus;
  configureAuditPanel(summary);
  updateTargetOuDisplay();
  const adsyncCheckbox = $("run-adsync");
  if (adsyncCheckbox && summary.adsync?.auto_sync_after_import !== undefined) {
    adsyncCheckbox.checked = Boolean(summary.adsync.auto_sync_after_import);
  }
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
    onSelect: (jobId) => {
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
}

async function loadJobById(jobId) {
  const data = await fetchJob(jobId);
  activeJobId = jobId;
  if (data.run_type === "ad_audit" || data.run_type === "ad_compare" || data.run_type === "ad_remediate") {
    displayAuditJobResult(data);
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
    if (!input?.files?.length) throw new Error("Select an Argos CSV file to compare.");
    const searchBase = $("audit-search-base")?.value.trim() || undefined;
    const userType = $("user-type")?.value || "student";
    const refresh = Boolean($("audit-refresh-cache")?.checked);
    const data = await compareCsvToAd({
      files: input.files,
      searchBase,
      userType,
      refresh,
    });
    updatePersonIdLabels(userType);
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
    showToast(`CSV compare complete — ${data.summary?.CSV_ROWS ?? 0} rows`, "success");
  });
}

function buildRemediationActions(action) {
  return getSelectedAuditRows().map((row) => ({
    action,
    distinguished_name: row.distinguished_name,
    display_name: row.display_name,
    extension_attribute3: row.extension_attribute3,
    sam_account_name: row.sam_account_name,
    mail: row.mail,
    category: row.category,
  }));
}

async function handleRemediation(action, dryRun, button) {
  const selected = getSelectedAuditRows();
  if (!selected.length) throw new Error("Select at least one audit row with a distinguished name.");
  if (!dryRun && !window.confirm(`Apply ${action} to ${selected.length} selected account(s)?`)) return;

  await withLoading(button, async () => {
    const targetOu = $("remediate-target-ou")?.value.trim() || "";
    const actions = buildRemediationActions(action);
    if (actions.length !== selected.length) {
      throw new Error("Selection deduplication mismatch — refresh and try again.");
    }
    const data = await runRemediation({
      actions,
      dryRun,
      targetOu,
    });
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
    showToast(
      dryRun ? `Dry-run ${action} complete for ${selected.length} row(s)` : `${action} applied to ${selected.length} row(s)`,
      dryRun ? "info" : "success",
    );
  });
}

async function handleAdAudit(button) {
  await withLoading(button, async () => {
    const searchBase = $("audit-search-base")?.value.trim() || undefined;
    const staleDays = Number($("audit-stale-days")?.value || 365);
    const refresh = Boolean($("audit-refresh-cache")?.checked);
    const data = await runAdAudit({ searchBase, staleDays, refresh });
    activeJobId = data.job_id;
    displayAuditJobResult(data);
    recordJob(data);
    showToast(`AD audit complete — ${data.summary?.USERS_SCANNED ?? 0} users scanned`, "success");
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
  if (!window.confirm(`Start Azure AD Connect ${label} sync on MVSU-AZURE?`)) {
    return;
  }
  await withLoading(button, async () => {
    setAdSyncStatus("running");
    const data = await triggerAdSync(policyType);
    setAdSyncStatus("ok");
    showToast(`${label.charAt(0).toUpperCase() + label.slice(1)} sync started`, "success");
    setDebugOutput(data);
  }, { loadingLabel: "Starting…" });
}

async function handlePreview(button) {
  await withLoading(button, async () => {
    const files = getFiles();
    const userType = $("user-type").value;
    getTargetOu(userType);

    const data = await previewImport({
      files,
      userType,
      suffixStrategy: $("suffix-strategy").value,
    });

    lastPreview = data;
    const rows = data.planned_rows || data.rows || [];
    activeJobId = data.job_id || "";
    displayJobResult(data);
    recordJob(data);

    const total = rows.length;
    showToast(`Preview ready — ${total} row${total === 1 ? "" : "s"}`, "success");
  }, { loadingLabel: "Previewing…" });
}

async function handleImport(dryRun, button) {
  if (!lastPreview) {
    await handlePreview($("preview-btn"));
  }
  if (!dryRun && !window.confirm("Run LIVE import against Active Directory?")) {
    return;
  }

  await withLoading(button, async () => {
    const data = await runImport({
      plannedRows: getRowsForImport(),
      sourceFiles: lastPreview.source_files,
      dryRun,
      runAdsync: !dryRun && $("run-adsync").checked,
    });

    activeJobId = data.job_id || "";
    displayJobResult(data);
    recordJob(data);

    const created = data.summary?.CREATED || 0;
    const failed = data.summary?.FAILED || 0;
    if (dryRun) {
      showToast(`Dry run complete — ${created} would be created`, "info");
    } else if (failed) {
      showToast(`Import finished — ${created} created, ${failed} failed`, "warning");
    } else {
      showToast(`Import complete — ${created} account${created === 1 ? "" : "s"} created`, "success");
    }
  }, { loadingLabel: dryRun ? "Dry running…" : "Importing…" });
}

async function handleAssignLicenses(button) {
  const jobId = button?.dataset?.jobId || activeJobId;
  if (!jobId) throw new Error("No import job loaded");
  if (!window.confirm("Assign Office A1 M365 licenses for CREATED accounts in this job?")) {
    return;
  }

  await withLoading(
    button,
    async () => {
      const data = await assignJobLicenses(jobId);
      activeJobId = data.job_id || jobId;
      displayJobResult(data);
      recordJob(data);
      const summary = data.licensing?.summary || {};
      const assigned = Number(summary.ASSIGNED || 0) + Number(summary.ALREADY_ASSIGNED || 0);
      const failed = Number(summary.FAILED || 0);
      if (failed) {
        showToast(`Licenses: ${assigned} ok, ${failed} failed`, "warning");
      } else {
        showToast(`M365 licenses applied — ${assigned} account(s)`, "success");
      }
    },
    { loadingLabel: "Assigning licenses…" },
  );
}

// Mirrors detect_csv_format() in app/transform/argos_parser.py.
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

async function updateMixedBatchWarning(files) {
  const warning = $("mixed-batch-warning");
  if (!warning) return;
  if (!files?.length) {
    warning.classList.add("hidden");
    warning.textContent = "";
    return;
  }
  const formats = await Promise.all([...files].map((file) => detectCsvUserType(file)));
  const unique = [...new Set(formats.filter(Boolean))];
  if (unique.length <= 1) {
    warning.classList.add("hidden");
    warning.textContent = "";
    return;
  }
  const allowMixed = Boolean(appConfig?.import?.allow_mixed_batch);
  warning.classList.remove("hidden");
  warning.textContent = allowMixed
    ? "Mixed student and staff CSV formats detected. Full mixed-batch import is not implemented yet — upload one format per batch for now."
    : "This upload mixes student and staff CSV formats. Remove files or upload separately. Enable mixed batch in Settings when available.";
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
  $("test-connection").addEventListener("click", (e) => {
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
    lastPreview = null;
  });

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

  $("tab-import")?.addEventListener("click", () => setWorkspace("import"));
  $("tab-audit")?.addEventListener("click", () => setWorkspace("audit"));
  $("tab-user-editor")?.addEventListener("click", () => setWorkspace("user-editor"));
  $("tab-settings")?.addEventListener("click", () => {
    setWorkspace("settings");
    loadSettingsForm().catch((err) => showToast(String(err), "error"));
  });
  $("settings-reload-btn")?.addEventListener("click", () => {
    loadSettingsForm()
      .then(() => showToast("Settings reloaded from disk", "info"))
      .catch((err) => showToast(String(err), "error"));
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
  $("audit-category-filter")?.addEventListener("change", applyAuditFilters);
  $("audit-search-filter")?.addEventListener("input", debounce(applyAuditFilters));
  $("compare-run-btn")?.addEventListener("click", (e) => {
    handleAdCompare(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });
  $("remediate-move-dry-btn")?.addEventListener("click", (e) => {
    handleRemediation("MOVE_OU", true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("remediate-move-btn")?.addEventListener("click", (e) => {
    handleRemediation("MOVE_OU", false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("remediate-disable-dry-btn")?.addEventListener("click", (e) => {
    handleRemediation("DISABLE", true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("remediate-disable-btn")?.addEventListener("click", (e) => {
    handleRemediation("DISABLE", false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  bindAuditSelectionHandlers();

  $("refresh-history").addEventListener("click", () => {
    refreshJobHistory().catch((err) => showToast(String(err), "error"));
  });
}

async function init() {
  setupDropZone("drop-zone", "csv-files", "file-list", "No files selected", autoDetectUserType);
  setupDropZone("compare-drop-zone", "compare-csv-files", "compare-file-list", "No file selected", autoDetectUserType);
  wireEvents();
  wireUserEditor();
  initResizers();
  setWorkspace("import");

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
