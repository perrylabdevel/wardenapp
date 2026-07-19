import {
  assignJobLicenses,
  fetchJob,
  fetchJobHistory,
  fetchJobRows,
  fetchJobStats,
  jobExportUrl,
  remediateCloud,
  remediateCloudAlias,
  runRemediation,
} from "./api.js?v=23";
import {
  $,
  appendActivityLog,
  escapeHtml,
  resetActivityPane,
  setActivityPhase,
  setWorkspace,
  showToast,
  startActivityPhaseTimer,
  withLoading,
} from "./ui.js?v=39";

const COLUMN_PRESETS = {
  import: ["status", "action", "suggested_action", "display_name", "sam_account_name", "mail", "user_principal_name", "extension_attribute3", "flags", "messages"],
  preview: ["status", "action", "suggested_action", "display_name", "sam_account_name", "mail", "user_principal_name", "extension_attribute3", "flags", "messages"],
  cloud_audit: ["category", "display_name", "mail", "user_principal_name", "cloud_id", "details", "on_premises_sync_enabled"],
  cloud_remediate: ["status", "display_name", "mail", "user_principal_name", "cloud_id", "details"],
  ad_audit: ["category", "display_name", "sam_account_name", "mail", "distinguished_name", "details"],
  ad_compare: ["category", "display_name", "sam_account_name", "mail", "distinguished_name", "details"],
  ad_remediate: ["status", "action", "display_name", "sam_account_name", "mail", "distinguished_name", "details"],
  cloud_alias_audit: ["category", "display_name", "mail", "user_principal_name", "cloud_id", "details", "actionable"],
  cloud_alias_batch_fix: ["status", "display_name", "mail", "user_principal_name", "cloud_id", "details"],
  user_create: ["status", "display_name", "sam_account_name", "mail", "user_principal_name", "details", "messages"],
};

const FROZEN_COLS = new Set(["display_name", "mail", "user_principal_name"]);

const RUNNING_POLL_MS = 5000;

let allJobs = [];
let serverStats = null;
let selectedJobId = "";
let selectedMeta = null;
let pageRows = [];
let pageOffset = 0;
let pageTotal = 0;
let pageLimit = 100;
let sortKey = "";
let sortOrder = "asc";
let selectedKeys = new Set();
let rowFilterTimer = null;
let runningPollTimer = null;

function runTypeLabel(job) {
  const type = job?.run_type || "";
  if (type === "ad_audit") return "AD audit";
  if (type === "ad_compare") return "CSV compare";
  if (type === "ad_remediate") return "AD remediation";
  if (type === "cloud_alias_audit") return "Cloud alias audit";
  if (type === "cloud_alias_batch_fix") return "Cloud alias fix";
  if (type === "cloud_audit") return "Full cloud audit";
  if (type === "cloud_remediate") return "Cloud remediation";
  if (type === "user_create") return job.dry_run ? "Create user (dry run)" : "Create user";
  if (type === "preview") return "Preview";
  if (type === "import") return job.dry_run ? "Dry-run import" : "Live import";
  return type || "Job";
}

function formatWhen(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

function compactSummary(summary) {
  if (!summary || !Object.keys(summary).length) return "No summary";
  return Object.entries(summary)
    .filter(([key]) => !key.startsWith("PROGRESS_"))
    .filter(([, value]) => typeof value === "number" ? value > 0 : Boolean(value))
    .slice(0, 4)
    .map(([key, value]) => `${value} ${key}`)
    .join(" · ") || "No summary";
}

function rowKey(row, indexInPage) {
  return (
    row.audit_row_key
    || row.cloud_id
    || row.distinguished_name
    || row.user_principal_name
    || row.mail
    || `${selectedJobId}:${pageOffset + indexInPage}`
  );
}

function columnsFor(runType, rows) {
  const preset = COLUMN_PRESETS[runType] || [];
  if (preset.length) {
    const available = new Set();
    for (const row of rows) {
      Object.keys(row).forEach((key) => available.add(key));
    }
    const cols = preset.filter((key) => available.has(key) || !rows.length);
    if (cols.length) return cols;
  }
  const keys = [];
  const seen = new Set();
  for (const row of rows) {
    for (const key of Object.keys(row)) {
      if (seen.has(key) || key.startsWith("_") || key === "timestamp") continue;
      seen.add(key);
      keys.push(key);
    }
  }
  return keys.slice(0, 12);
}

function cellText(value) {
  if (value == null) return "";
  if (Array.isArray(value)) return value.join("; ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function filteredJobs() {
  const type = $("jobs-filter-type")?.value || "";
  const mode = $("jobs-filter-mode")?.value || "";
  const q = ($("jobs-filter-q")?.value || "").trim().toLowerCase();
  const showPreviews = Boolean($("jobs-show-previews")?.checked);
  return allJobs.filter((job) => {
    if (!showPreviews && job.run_type === "preview") return false;
    if (type && job.run_type !== type) return false;
    if (mode === "live" && job.dry_run) return false;
    if (mode === "dry" && !job.dry_run) return false;
    if (!q) return true;
    const blob = [
      job.job_id,
      job.run_type,
      job.target_ou,
      ...(job.source_files || []),
      compactSummary(job.summary),
    ].join(" ").toLowerCase();
    return blob.includes(q);
  });
}

function isJobRunning(job) {
  return String(job?.summary?.PROGRESS_STATUS || "") === "running";
}

function renderSnapshot() {
  const el = $("jobs-snapshot");
  if (!el) return;
  const visible = filteredJobs();
  const byType = {};
  let failed = 0;
  for (const job of allJobs) {
    byType[job.run_type] = (byType[job.run_type] || 0) + 1;
    if ((job.summary?.FAILED || 0) > 0) failed += 1;
  }
  const topTypes = Object.entries(byType)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 4)
    .map(([key, count]) => `${count} ${key}`)
    .join(" · ");
  const stats = serverStats;
  const runningCount = stats ? (stats.running || []).length : allJobs.filter(isJobRunning).length;
  const parts = [
    `${stats?.total ?? allJobs.length} retained`,
    `showing ${visible.length}`,
  ];
  if (runningCount) parts.push(`${runningCount} running`);
  const failedCount = stats?.with_failed ?? failed;
  if (failedCount) parts.push(`${failedCount} with FAILED`);
  if (stats && Number(stats.last_7d)) parts.push(`${stats.last_7d} in last 7d`);
  if (topTypes) parts.push(topTypes);
  el.textContent = parts.join(" · ");
}

function fillTypeFilter() {
  const select = $("jobs-filter-type");
  if (!select) return;
  const current = select.value;
  const types = [...new Set(allJobs.map((job) => job.run_type).filter(Boolean))].sort();
  select.innerHTML = '<option value="">All types</option>'
    + types.map((type) => `<option value="${escapeHtml(type)}">${escapeHtml(type)}</option>`).join("");
  if (types.includes(current)) select.value = current;
}

function renderJobList() {
  const el = $("jobs-list");
  if (!el) return;
  const jobs = filteredJobs();
  renderSnapshot();
  if (!jobs.length) {
    el.innerHTML = '<p class="px-2 py-3 text-center text-[11px] text-slate-600">No jobs match filters.</p>';
    return;
  }
  el.innerHTML = "";
  for (const job of jobs) {
    const btn = document.createElement("button");
    btn.type = "button";
    const active = job.job_id === selectedJobId;
    btn.className = `jobs-list-item${active ? " jobs-list-item-active" : ""}`;
    const files = (job.source_files || []).join(", ") || job.target_ou || "—";
    const runningBadge = isJobRunning(job)
      ? '<span class="jobs-running-badge">running</span>'
      : "";
    btn.innerHTML = `
      <div class="flex items-center justify-between gap-2">
        <span class="text-[11px] font-semibold text-slate-200">${escapeHtml(runTypeLabel(job))}${runningBadge}</span>
        <span class="text-[10px] text-slate-500">${escapeHtml(formatWhen(job.created_at))}</span>
      </div>
      <p class="mt-0.5 text-[10px] text-slate-400">${escapeHtml(compactSummary(job.summary))}</p>
      <p class="mt-0.5 truncate text-[10px] text-slate-600" title="${escapeHtml(files)}">${escapeHtml(files)}</p>
      <p class="mt-0.5 text-[10px] text-slate-600">${Number(job.row_count || 0)} rows</p>
    `;
    btn.addEventListener("click", () => {
      openJob(job.job_id).catch((err) => showToast(String(err), "error"));
    });
    el.appendChild(btn);
  }
}

function renderSummaryBadges(summary) {
  const el = $("jobs-detail-summary");
  if (!el) return;
  el.innerHTML = "";
  for (const [key, value] of Object.entries(summary || {})) {
    if (key.startsWith("PROGRESS_") && key !== "PROGRESS_STATUS") continue;
    if (typeof value === "number" && value <= 0) continue;
    const badge = document.createElement("span");
    badge.className = "summary-badge";
    badge.textContent = `${value} ${key.replace(/_/g, " ")}`;
    el.appendChild(badge);
  }
}

function renderReports(meta) {
  const el = $("jobs-detail-reports");
  if (!el) return;
  el.innerHTML = "";
  for (const [key, url] of Object.entries(meta.report_urls || {})) {
    const link = document.createElement("a");
    link.href = url;
    link.className = "report-link";
    link.textContent = key.replace("_csv", "");
    link.setAttribute("download", "");
    el.appendChild(link);
  }
}

function renderIssues(issues) {
  const wrap = $("jobs-detail-issues-wrap");
  const list = $("jobs-detail-issues");
  if (!wrap || !list) return;
  if (!issues?.length) {
    wrap.classList.add("hidden");
    list.innerHTML = "";
    return;
  }
  wrap.classList.remove("hidden");
  list.innerHTML = issues.map((issue) => (
    `<li>${escapeHtml(issue.code || "ISSUE")}: ${escapeHtml(issue.message || JSON.stringify(issue))}</li>`
  )).join("");
}

function updateActionVisibility() {
  const type = selectedMeta?.run_type || "";
  const show = (id, visible) => $(id)?.classList.toggle("hidden", !visible);
  show("jobs-action-cloud-delete-dry-btn", type === "cloud_audit" || type === "cloud_remediate");
  show("jobs-action-cloud-delete-btn", type === "cloud_audit" || type === "cloud_remediate");
  show("jobs-action-alias-fix-dry-btn", type === "cloud_alias_audit");
  show("jobs-action-alias-fix-btn", type === "cloud_alias_audit");
  show("jobs-action-ad-disable-dry-btn", type === "ad_audit" || type === "ad_compare" || type === "ad_remediate");
  show("jobs-action-ad-disable-btn", type === "ad_audit" || type === "ad_compare" || type === "ad_remediate");
  show(
    "jobs-action-assign-licenses-btn",
    type === "import" && !selectedMeta?.dry_run && (selectedMeta?.summary?.CREATED || 0) > 0,
  );
  const countEl = $("jobs-selection-count");
  if (countEl) countEl.textContent = `${selectedKeys.size} selected`;
}

function renderSheet() {
  const head = $("jobs-sheet-head");
  const body = $("jobs-sheet-body");
  const label = $("jobs-page-label");
  const prev = $("jobs-prev-page-btn");
  const next = $("jobs-next-page-btn");
  if (!head || !body) return;

  const cols = columnsFor(selectedMeta?.run_type || "", pageRows);
  const sortMark = (key) => (sortKey === key ? (sortOrder === "asc" ? " ▲" : " ▼") : "");

  head.innerHTML = `<tr>
    <th class="jobs-col-check"></th>
    ${cols.map((col) => (
      `<th class="${FROZEN_COLS.has(col) ? "jobs-col-frozen" : ""}" data-sort="${escapeHtml(col)}">${escapeHtml(col)}${sortMark(col)}</th>`
    )).join("")}
  </tr>`;

  head.querySelectorAll("th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (sortKey === key) sortOrder = sortOrder === "asc" ? "desc" : "asc";
      else {
        sortKey = key;
        sortOrder = "asc";
      }
      pageOffset = 0;
      loadRows().catch((err) => showToast(String(err), "error"));
    });
  });

  body.innerHTML = "";
  if (!pageRows.length) {
    body.innerHTML = `<tr><td colspan="${cols.length + 1}" class="px-3 py-6 text-center text-slate-500">No rows match filters.</td></tr>`;
  } else {
    pageRows.forEach((row, index) => {
      const key = rowKey(row, index);
      const tr = document.createElement("tr");
      if (selectedKeys.has(key)) tr.classList.add("jobs-row-selected");
      const checked = selectedKeys.has(key) ? " checked" : "";
      tr.innerHTML = `
        <td class="jobs-col-check">
          <input type="checkbox" class="jobs-row-check rounded border-slate-600 bg-slate-800" data-row-key="${escapeHtml(key)}"${checked} />
        </td>
        ${cols.map((col) => {
          const frozen = FROZEN_COLS.has(col) ? " jobs-col-frozen" : "";
          const text = cellText(row[col]);
          return `<td class="${frozen.trim()}" title="${escapeHtml(text)}">${escapeHtml(text)}</td>`;
        }).join("")}
      `;
      tr.querySelector(".jobs-row-check")?.addEventListener("change", (event) => {
        if (event.target.checked) selectedKeys.add(key);
        else selectedKeys.delete(key);
        tr.classList.toggle("jobs-row-selected", event.target.checked);
        updateActionVisibility();
      });
      // stash row for actions
      tr.dataset.rowIndex = String(index);
      body.appendChild(tr);
    });
  }

  const page = Math.floor(pageOffset / pageLimit) + 1;
  const pages = Math.max(1, Math.ceil(pageTotal / pageLimit));
  if (label) {
    label.textContent = pageTotal
      ? `Showing ${pageOffset + 1}–${Math.min(pageOffset + pageRows.length, pageTotal)} of ${pageTotal} (page ${page}/${pages})`
      : "No rows";
  }
  if (prev) prev.disabled = pageOffset <= 0;
  if (next) next.disabled = pageOffset + pageLimit >= pageTotal;
  updateActionVisibility();
}

async function loadRows() {
  if (!selectedJobId) return;
  pageLimit = Number($("jobs-page-size")?.value || 100);
  const status = ($("jobs-row-status")?.value || "").trim();
  const q = ($("jobs-row-q")?.value || "").trim();
  const data = await fetchJobRows(selectedJobId, {
    offset: pageOffset,
    limit: pageLimit,
    status,
    q,
    sort: sortKey,
    order: sortOrder,
  });
  pageRows = data.rows || [];
  pageTotal = Number(data.total || 0);
  pageOffset = Number(data.offset || 0);
  renderSheet();
}

async function openJob(jobId) {
  selectedJobId = jobId;
  selectedKeys = new Set();
  pageOffset = 0;
  sortKey = "";
  sortOrder = "asc";
  sessionStorage.setItem("jobs.selectedJobId", jobId);
  renderJobList();

  const empty = $("jobs-detail-empty");
  const detail = $("jobs-detail");
  empty?.classList.add("hidden");
  detail?.classList.remove("hidden");
  detail?.classList.add("flex");

  selectedMeta = await fetchJob(jobId, { includeRows: false });
  $("jobs-detail-title").textContent = runTypeLabel(selectedMeta);
  $("jobs-detail-id").textContent = selectedMeta.job_id;
  const metaParts = [
    selectedMeta.dry_run ? "Dry-run" : "Live",
    formatWhen(selectedMeta.created_at),
    `${selectedMeta.row_count ?? "?"} rows`,
  ];
  if (isJobRunning(selectedMeta)) {
    const done = Number(selectedMeta.summary?.PROGRESS_DONE || 0);
    const total = Number(selectedMeta.summary?.PROGRESS_TOTAL || 0);
    metaParts.push(total ? `running ${done}/${total}` : "running");
  }
  $("jobs-detail-meta").textContent = metaParts.join(" · ");
  renderSummaryBadges(selectedMeta.summary || {});
  renderReports(selectedMeta);
  renderIssues(selectedMeta.issues || []);
  await loadRows();
}

// ---------- running-job polling ----------

function jobsWorkspaceVisible() {
  const el = document.getElementById("workspace-jobs");
  return Boolean(el) && !el.classList.contains("hidden");
}

function scheduleRunningPoll() {
  clearTimeout(runningPollTimer);
  runningPollTimer = null;
  if (!allJobs.some(isJobRunning) || !jobsWorkspaceVisible()) return;
  runningPollTimer = setTimeout(async () => {
    try {
      const wasRunning = isJobRunning(allJobs.find((job) => job.job_id === selectedJobId));
      await refreshJobsList();
      const current = allJobs.find((job) => job.job_id === selectedJobId);
      if (selectedJobId && current && wasRunning && !isJobRunning(current)) {
        // Selected job just finished — reload its final meta + rows.
        await openJob(selectedJobId);
      }
    } catch {
      /* transient poll failure — next refresh will retry */
    }
  }, RUNNING_POLL_MS);
}

function selectedRowsOnPage() {
  return pageRows.filter((row, index) => selectedKeys.has(rowKey(row, index)));
}

function copySelectionTsv() {
  const rows = selectedRowsOnPage();
  if (!rows.length) {
    showToast("Select one or more rows on this page first", "warning");
    return;
  }
  const cols = columnsFor(selectedMeta?.run_type || "", rows);
  const lines = [
    cols.join("\t"),
    ...rows.map((row) => cols.map((col) => cellText(row[col]).replace(/\t/g, " ").replace(/\n/g, " ")).join("\t")),
  ];
  navigator.clipboard.writeText(lines.join("\n")).then(
    () => showToast(`Copied ${rows.length} row(s) as TSV`, "success"),
    () => showToast("Clipboard copy failed", "error"),
  );
}

function exportFiltered() {
  if (!selectedJobId) return;
  const status = ($("jobs-row-status")?.value || "").trim();
  const q = ($("jobs-row-q")?.value || "").trim();
  const url = jobExportUrl(selectedJobId, { status, q, sort: sortKey, order: sortOrder });
  window.location.href = url;
}

async function runCloudDeleteFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.cloud_id);
  if (!rows.length) throw new Error("Select rows with a cloud_id on this page.");
  if (!dryRun && !window.confirm(`Soft-delete ${rows.length} Entra account(s)?`)) return;
  const actions = rows.map((row) => ({
    action: "DELETE",
    cloud_id: row.cloud_id,
    display_name: row.display_name || "",
    mail: row.mail || "",
    user_principal_name: row.user_principal_name || "",
    category: row.category || "",
    on_premises_sync_enabled: row.on_premises_sync_enabled,
    distinguished_name: row.distinguished_name || "",
  }));
  resetActivityPane(dryRun ? "Jobs · dry-run delete" : "Jobs · live delete", [
    { id: "run", label: dryRun ? "Dry-run delete" : "Soft-delete in Entra" },
  ]);
  setActivityPhase("run", "active", `${actions.length} account(s)…`);
  const data = await remediateCloud({ actions, dryRun });
  if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
    appendActivityLog(`Queued job ${data.job_id.slice(0, 8)}… — watch Activity / reopen when complete`);
    showToast(`Delete started — job ${data.job_id.slice(0, 8)}…`, "info");
  } else {
    setActivityPhase("run", "done", dryRun ? "Dry-run complete" : "Delete complete");
    showToast(dryRun ? "Dry-run delete complete" : "Soft-delete complete", "success");
  }
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

async function runAliasFixFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.cloud_id);
  if (!rows.length) throw new Error("Select cloud alias rows with a cloud_id on this page.");
  if (!dryRun && !window.confirm(`Fix aliases for ${rows.length} mailbox(es)?`)) return;
  resetActivityPane(dryRun ? "Jobs · alias dry-run" : "Jobs · alias fix", [
    { id: "run", label: dryRun ? "Dry-run alias fix" : "Live alias fix" },
  ]);
  setActivityPhase("run", "active", `${rows.length} mailbox(es)…`);
  const data = await remediateCloudAlias({ rows, dryRun });
  setActivityPhase("run", "done", "Complete");
  showToast(dryRun ? "Alias dry-run complete" : "Alias fix complete", "success");
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

async function runAdDisableFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.distinguished_name);
  if (!rows.length) throw new Error("Select rows with a distinguished_name on this page.");
  if (!dryRun && !window.confirm(`Disable ${rows.length} AD account(s) → DISABLED OU?`)) return;
  const actions = rows.map((row) => ({
    action: "DISABLE",
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: row.category || "",
  }));
  resetActivityPane(dryRun ? "Jobs · AD disable dry-run" : "Jobs · AD disable", [
    { id: "run", label: dryRun ? "Dry-run disable" : "Live disable" },
  ]);
  setActivityPhase("run", "active", `${actions.length} account(s)…`);
  const data = await runRemediation({ actions, dryRun, targetOu: "" });
  setActivityPhase("run", "done", "Complete");
  showToast(dryRun ? "AD disable dry-run complete" : "AD disable complete", "success");
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

async function assignLicensesFromJobs(button) {
  if (!selectedJobId) return;
  await withLoading(button, async () => {
    resetActivityPane("Jobs · assign licenses", [{ id: "run", label: "Assign M365 licenses" }]);
    const stop = startActivityPhaseTimer("run", "Assigning");
    try {
      const data = await assignJobLicenses(selectedJobId);
      stop();
      setActivityPhase("run", "done", "Licenses assigned");
      showToast("License assignment finished", "success");
      await refreshJobsList();
      await openJob(data.job_id || selectedJobId);
    } catch (err) {
      stop();
      setActivityPhase("run", "error", String(err));
      throw err;
    }
  });
}

export async function refreshJobsList() {
  const [data, stats] = await Promise.all([
    fetchJobHistory(5000, 0),
    fetchJobStats().catch(() => null),
  ]);
  serverStats = stats;
  allJobs = data.jobs || [];
  fillTypeFilter();
  renderJobList();
  scheduleRunningPoll();
}

export async function openJobInJobsWorkspace(jobId) {
  setWorkspace("jobs");
  await refreshJobsList();
  await openJob(jobId);
}

export function wireJobsDashboard() {
  $("jobs-refresh-btn")?.addEventListener("click", () => {
    refreshJobsList().catch((err) => showToast(String(err), "error"));
  });
  ["jobs-filter-type", "jobs-filter-mode", "jobs-show-previews"].forEach((id) => {
    $(id)?.addEventListener("change", () => renderJobList());
  });
  $("jobs-filter-q")?.addEventListener("input", () => {
    clearTimeout(rowFilterTimer);
    rowFilterTimer = setTimeout(() => renderJobList(), 200);
  });
  $("jobs-apply-row-filters-btn")?.addEventListener("click", () => {
    pageOffset = 0;
    selectedKeys = new Set();
    loadRows().catch((err) => showToast(String(err), "error"));
  });
  $("jobs-row-q")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      pageOffset = 0;
      selectedKeys = new Set();
      loadRows().catch((err) => showToast(String(err), "error"));
    }
  });
  $("jobs-page-size")?.addEventListener("change", () => {
    pageOffset = 0;
    loadRows().catch((err) => showToast(String(err), "error"));
  });
  $("jobs-prev-page-btn")?.addEventListener("click", () => {
    pageOffset = Math.max(0, pageOffset - pageLimit);
    loadRows().catch((err) => showToast(String(err), "error"));
  });
  $("jobs-next-page-btn")?.addEventListener("click", () => {
    pageOffset += pageLimit;
    loadRows().catch((err) => showToast(String(err), "error"));
  });
  $("jobs-select-page-btn")?.addEventListener("click", () => {
    pageRows.forEach((row, index) => selectedKeys.add(rowKey(row, index)));
    renderSheet();
  });
  $("jobs-clear-selection-btn")?.addEventListener("click", () => {
    selectedKeys = new Set();
    renderSheet();
  });
  $("jobs-copy-tsv-btn")?.addEventListener("click", () => copySelectionTsv());
  $("jobs-export-filtered-btn")?.addEventListener("click", () => exportFiltered());
  $("jobs-copy-id-btn")?.addEventListener("click", () => {
    if (!selectedJobId) return;
    navigator.clipboard.writeText(selectedJobId).then(
      () => showToast("Job id copied", "success"),
      () => showToast("Copy failed", "error"),
    );
  });

  const bindAction = (id, handler) => {
    $(id)?.addEventListener("click", (event) => {
      withLoading(event.currentTarget, () => handler(event.currentTarget))
        .catch((err) => showToast(String(err), "error"));
    });
  };
  bindAction("jobs-action-cloud-delete-dry-btn", () => runCloudDeleteFromJobs(true));
  bindAction("jobs-action-cloud-delete-btn", () => runCloudDeleteFromJobs(false));
  bindAction("jobs-action-alias-fix-dry-btn", () => runAliasFixFromJobs(true));
  bindAction("jobs-action-alias-fix-btn", () => runAliasFixFromJobs(false));
  bindAction("jobs-action-ad-disable-dry-btn", () => runAdDisableFromJobs(true));
  bindAction("jobs-action-ad-disable-btn", () => runAdDisableFromJobs(false));
  bindAction("jobs-action-assign-licenses-btn", (btn) => assignLicensesFromJobs(btn));
}

export function onJobsWorkspaceShown() {
  refreshJobsList()
    .then(async () => {
      const saved = sessionStorage.getItem("jobs.selectedJobId") || selectedJobId;
      if (saved && allJobs.some((job) => job.job_id === saved)) {
        await openJob(saved);
      }
    })
    .catch((err) => showToast(String(err), "error"));
}
