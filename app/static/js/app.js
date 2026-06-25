/**
 * Application wiring — event handlers and state.
 * Option B: migrate state to React (useState/useReducer) and keep api.js.
 */

import {
  discoverOus,
  fetchAdSyncStatus,
  fetchConfig,
  fetchJob,
  fetchJobHistory,
  previewImport,
  runImport,
  testConnection,
  triggerAdSync,
} from "./api.js?v=5";
import {
  $,
  applyFilters,
  countStatuses,
  displayJobResult,
  getRowsForImport,
  renderJobHistory,
  renderReportLinks,
  renderRows,
  renderSummary,
  setAdStatus,
  setAdSyncStatus,
  setDebugOutput,
  showToast,
  updateFileList,
  withLoading,
} from "./ui.js?v=5";

let lastPreview = null;
let configuredOus = { student: "", staff: "" };
let activeJobId = "";

function getFiles() {
  const input = $("csv-files");
  if (!input.files.length) {
    throw new Error("Select at least one CSV file.");
  }
  return input.files;
}

async function loadConfig() {
  const data = await fetchConfig();
  configuredOus = data.ous || configuredOus;
  updateTargetOuDisplay();
  const adsyncCheckbox = $("run-adsync");
  if (adsyncCheckbox && data.adsync?.auto_sync_after_import !== undefined) {
    adsyncCheckbox.checked = Boolean(data.adsync.auto_sync_after_import);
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

async function refreshJobHistory() {
  const data = await fetchJobHistory();
  renderJobHistory(data.jobs || [], {
    activeJobId,
    onSelect: (jobId) => {
      loadJobById(jobId).catch((err) => showToast(String(err), "error"));
    },
  });
}

async function loadJobById(jobId) {
  const data = await fetchJob(jobId);
  activeJobId = jobId;
  displayJobResult(data);
  if (data.planned_rows) {
    lastPreview = data;
  }
  await refreshJobHistory();
  showToast(`Loaded report ${jobId.slice(0, 8)}…`, "info");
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
    }
    updateTargetOuDisplay();
    const count = (data.organizational_units || []).length;
    showToast(`Found ${count} organizational unit${count === 1 ? "" : "s"}`, "success");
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
    await refreshJobHistory();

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
    await refreshJobHistory();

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

function setupDropZone() {
  const zone = $("drop-zone");
  const input = $("csv-files");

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
      updateFileList(input.files);
    }
  });
  input.addEventListener("change", () => updateFileList(input.files));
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

  $("status-filter").addEventListener("change", applyFilters);
  $("search-filter").addEventListener("input", applyFilters);
  $("filter-review")?.addEventListener("change", applyFilters);

  $("refresh-history").addEventListener("click", () => {
    refreshJobHistory().catch((err) => showToast(String(err), "error"));
  });
}

async function init() {
  setupDropZone();
  wireEvents();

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
