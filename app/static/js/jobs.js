import {
  assignJobLicensesUntilComplete,
  fixPilotAliases,
  verifyPilotMigration,
  deleteAdAccounts,
  deleteJob,
  enableAdAccounts,
  enableCloudAccounts,
  fetchConfig,
  fetchJob,
  fetchJobHistory,
  fetchJobRows,
  fetchJobStats,
  fetchBannerEmailStatus,
  fetchJobBannerCandidates,
  jobExportUrl,
  jobsIndexExportUrl,
  remediateCloud,
  postBannerStudentEmailBatch,
  remediateCloudAlias,
  runRemediation,
} from "./api.js";
import { restoreAdRecycle, waitForRecycleRestore } from "./api-recycle.js";
import { CONFIRMED, DRY_RUN, accountRows, confirmAction } from "./confirm-dialog.js";
import { initShell } from "./shell.js";
import {
  $,
  appendActivityLog,
  applyAccountDeleteGate,
  applyPermissionGate,
  applySsoSendGate,
  resetActivityPane,
  setActivityPhase,
  setWorkspace,
  showToast,
  startActivityPhaseTimer,
  withLoading,
} from "./ui.js";
import { registerRestoreOuSelect } from "./restore-ou.js";
import {
  readSsoOptions,
  resetSsoControls,
  runSsoDispatch,
  wireSsoAddressMode,
} from "./sso-dispatch.js";
import {
  applySavedColumnOrder as applyGridColumnOrder,
  cellText,
  clearColPrefs,
  savedColumnWidth,
  wireColumnDrag as wireGridColumnDrag,
  wireColumnResize as wireGridColumnResize,
} from "./grid.js";
import { escapeHtml } from "./format.js";
import {
  filterIsActive,
  tagHtml,
  tagListHtml,
  toggleTextFilter,
  wireTagFilters,
} from "./tags.js";

const COLUMN_PRESETS = {
  import: ["status", "action", "suggested_action", "display_name", "sam_account_name", "mail", "user_principal_name", "extension_attribute3", "phone_area_code1", "phone_number1", "finaid", "work1", "notification_status", "notification_address", "notification_alternates", "license_status", "flags", "messages"],
  preview: ["status", "action", "suggested_action", "display_name", "sam_account_name", "mail", "user_principal_name", "extension_attribute3", "phone_area_code1", "phone_number1", "finaid", "work1", "notification_status", "notification_address", "notification_alternates", "flags", "messages"],
  cloud_audit: ["category", "display_name", "mail", "user_principal_name", "cloud_id", "deleted_date_time", "details"],
  ad_recycle_audit: ["category", "display_name", "sam_account_name", "mail", "user_principal_name", "object_guid", "last_known_parent", "days_since_deleted", "details"],
  ad_recycle_restore: ["status", "display_name", "mail", "user_principal_name", "object_guid", "last_known_parent", "details"],
  cloud_remediate: ["status", "display_name", "mail", "user_principal_name", "cloud_id", "details"],
  ad_audit: ["category", "display_name", "sam_account_name", "mail", "distinguished_name", "details"],
  ad_compare: ["category", "display_name", "sam_account_name", "mail", "distinguished_name", "details"],
  ad_remediate: ["status", "action", "display_name", "sam_account_name", "mail", "distinguished_name", "details"],
  ad_delete: ["status", "action", "display_name", "sam_account_name", "extension_attribute3", "mail", "distinguished_name", "details"],
  ad_enable: ["status", "action", "display_name", "sam_account_name", "extension_attribute3", "mail", "target_ou", "distinguished_name", "details"],
  cloud_alias_audit: ["category", "display_name", "mail", "user_principal_name", "cloud_id", "details", "actionable"],
  cloud_alias_batch_fix: ["status", "display_name", "mail", "user_principal_name", "cloud_id", "details"],
  // A migration report answers: who moved to what, did their licence come
  // with them, and has Entra caught up — the last two filled by Verify.
  user_pilot_migration: ["status", "display_name", "previous_mail", "mail", "extension_attribute3", "license_summary", "verify_status", "alias_status", "banner_status", "verify_details", "alias_add", "details"],
  user_create: ["status", "display_name", "sam_account_name", "mail", "user_principal_name", "notification_status", "notification_address", "notification_alternates", "details", "messages"],
  // A dispatch report answers one question — who was mailed, at what address —
  // so the address and its source lead, ahead of the identity columns that say
  // which handout went out.
  sso_dispatch: ["status", "notification_address", "notification_source", "display_name", "sam_account_name", "mail", "extension_attribute3", "distinguished_name", "details"],
  // A sync finding is read as a sentence: what broke, why, and what clears it.
  // The reason column is wide and that is the point — the whole feature is the
  // explanation, and truncating it here would send the reader back to the app.
  sync_health: ["category", "severity", "scope", "object_type", "details", "reason", "recommended_action", "connector", "display_name", "mail", "distinguished_name", "manual_steps"],
  sync_heal: ["status", "action", "display_name", "connector", "schema_attribute", "details", "messages"],
  license_roster: ["status", "extension_attribute3", "display_name", "ad_display_name", "sam_account_name", "user_principal_name", "roster_type", "license_name", "current_licenses", "details", "line_number"],
  license_assign: ["status", "license_status", "extension_attribute3", "display_name", "user_principal_name", "license_name", "details"],
  adsync: ["status", "policy_type", "target_host", "execution", "message", "wait_status", "waited_seconds", "progress"],
};

const FROZEN_COLS = new Set(["display_name", "mail", "user_principal_name"]);

/* ---------- Tag columns ----------
   The report sheet renders whatever keys a run type happens to emit, so it has
   no per-column schema to hang a renderer off. These sets are the whole
   configuration: which keys hold a single vocabulary value, which hold a list
   of them, and which of the two filters each one drives.

   Three cases, because the rows endpoint offers three things:

   * `status`/`category` — what a bare `?status=` matches, against either key;
   * a named field — `?status=license_status:ASSIGNED`, exact against that one
     key. `license_status` needs it: a bare ASSIGNED matches the wrong key, and
     a `q=ASSIGNED` search matches ALREADY_ASSIGNED as a substring;
   * everything else — reachable only through the row search, so it drives `q`. */
const TAG_COLS = new Set([
  "status",
  "category",
  "action",
  "suggested_action",
  "notification_status",
  "license_status",
  "user_type",
  "wait_status",
  "policy_type",
]);
const TAG_LIST_COLS = new Set(["flags"]);
/** Keys a bare `?status=` already matches. */
const STATUS_FILTER_COLS = new Set(["status", "category"]);
/** Keys that filter exactly, by name, through the `field:VALUE` form. */
const FIELD_FILTER_COLS = new Set(["license_status"]);

/** One report-sheet cell, tagged when its column holds a vocabulary. */
function sheetCellHtml(row, col) {
  if (TAG_LIST_COLS.has(col)) {
    const values = Array.isArray(row[col]) ? row[col] : String(row[col] || "").split(/[;,]\s*/);
    return tagListHtml(values, { tone: "neutral", kind: "q" });
  }
  if (!TAG_COLS.has(col)) return escapeHtml(cellText(row[col]));

  const value = row[col];
  if (value == null || value === "") return "";
  const byStatus = STATUS_FILTER_COLS.has(col);
  const byField = FIELD_FILTER_COLS.has(col);
  const filter = byField ? `${col}:${value}` : String(value);
  const box = byStatus || byField ? $("jobs-row-status") : $("jobs-row-q");
  return tagHtml(value, {
    tone: byStatus ? undefined : "neutral",
    filter,
    active: filterIsActive(box, filter),
    kind: byStatus || byField ? "status" : "q",
  });
}

const RUNNING_POLL_MS = 5000;
// The job list is paged from the server. It used to fetch up to 5000 jobs on
// every visit (and every 5s while a job ran) and filter them in the browser, so
// narrowing the list never made it cheaper.
const JOB_LIST_PAGE = 100;

// The loaded pages of the filtered list, newest first.
let allJobs = [];
// How many jobs pass the current filters on the server, and how many exist.
let matchedJobs = 0;
let retainedJobs = 0;
// Every job seen on any page, by id — compare and the running poll need a job
// that a later filter change may have scrolled out of `allJobs`.
const knownJobs = new Map();
let listRequestSeq = 0;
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
// What /api/banner/student-email/status answered, or null; and the dry-run the
// live button is armed by, with the selection it was run for.
let bannerStatus = null;
let bannerPostPreview = null;
// Mirrors STUDENT_EMAIL_RUN_TYPES in app/audit/student_emails.py — the jobs that
// give a student their campus identity. Only decides whether the buttons show;
// which rows qualify is the server's answer, not this list's.
const BANNER_JOB_RUN_TYPES = new Set([
  "import",
  "user_create",
  "user_edit",
  "user_rename",
  "user_pilot_migration",
]);
let rowFilterTimer = null;
let runningPollTimer = null;
let compareMode = false;
let compareIds = [];
let jobsAppConfig = null;
/** The shell, so the report drawer can be opened and closed by name. */
let jobsShell = null;

async function ensureJobsConfig() {
  if (!jobsAppConfig) {
    jobsAppConfig = await fetchConfig();
  }
  return jobsAppConfig;
}

function runTypeLabel(job) {
  const type = job?.run_type || "";
  if (type === "ad_audit") return "AD audit";
  if (type === "ad_compare") return "CSV compare";
  if (type === "ad_remediate") return "AD remediation";
  if (type === "ad_delete") return job.dry_run ? "AD delete (dry run)" : "AD delete";
  if (type === "ad_enable") return job.dry_run ? "AD enable (dry run)" : "AD enable";
  if (type === "cloud_alias_audit") return "Cloud alias audit";
  if (type === "cloud_alias_batch_fix") return "Cloud alias fix";
  if (type === "cloud_audit") return "Full cloud audit";
  if (type === "ad_recycle_audit") return "AD Recycle Bin audit";
  if (type === "ad_recycle_restore") return job.dry_run ? "AD restore (dry run)" : "AD restore";
  if (type === "cloud_remediate") return "Cloud remediation";
  if (type === "user_create") return job.dry_run ? "Create user (dry run)" : "Create user";
  if (type === "preview") return "Preview";
  if (type === "adsync") return "AD sync";
  if (type === "sync_health") return "Sync health";
  if (type === "license_roster") return "License roster";
  if (type === "license_assign") return job.dry_run ? "License assign (dry run)" : "License assign";
  if (type === "sync_heal") return job.dry_run ? "Sync heal (dry run)" : "Sync heal";
  if (type === "import") return job.dry_run ? "Dry-run import" : "Live import";
  return type || "Job";
}

/**
 * The run type with the mode left out of it.
 *
 * `runTypeLabel` folds the mode into the name — "Live import", "AD delete (dry
 * run)" — which is right where it is the only label there is. The job table has
 * a Mode column beside it, so using it there printed the mode twice in adjacent
 * cells. Everywhere else keeps the fuller label.
 */
function runTypeName(job) {
  if (job?.run_type === "import") return "Import";
  return runTypeLabel(job).replace(/\s*\((dry run)\)$/i, "");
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

// ---------- column prefs (order + widths, persisted per run_type) ----------
//
// Behavior lives in grid.js, shared with the Users directory. The key shape is
// unchanged so saved layouts survive the extraction.

function colPrefsKey(runType) {
  return `jobs.cols.v1.${runType || "default"}`;
}

function applySavedColumnOrder(runType, cols) {
  return applyGridColumnOrder(colPrefsKey(runType), cols);
}

function columnsFor(runType, rows) {
  const preset = COLUMN_PRESETS[runType] || [];
  if (preset.length) {
    const available = new Set();
    for (const row of rows) {
      Object.keys(row).forEach((key) => available.add(key));
    }
    const cols = preset.filter((key) => available.has(key) || !rows.length);
    if (cols.length) return applySavedColumnOrder(runType, cols);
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
  return applySavedColumnOrder(runType, keys.slice(0, 12));
}

/** The list filters, in the shape `fetchJobHistory` sends to the server. */
function jobListFilters() {
  const excludeRunTypes = [];
  if (!$("jobs-show-previews")?.checked) excludeRunTypes.push("preview");
  if (!$("jobs-show-syncs")?.checked) excludeRunTypes.push("adsync");
  return {
    runType: $("jobs-filter-type")?.value || "",
    mode: $("jobs-filter-mode")?.value || "",
    q: ($("jobs-filter-q")?.value || "").trim(),
    excludeRunTypes,
  };
}

function rememberJobs(jobs) {
  for (const job of jobs) knownJobs.set(job.job_id, job);
}

function findJob(jobId) {
  return knownJobs.get(jobId) || null;
}

function isJobRunning(job) {
  return String(job?.summary?.PROGRESS_STATUS || "") === "running";
}

function runningJobIds() {
  if (serverStats) return serverStats.running || [];
  return allJobs.filter(isJobRunning).map((job) => job.job_id);
}

function renderSnapshot() {
  const el = $("jobs-snapshot");
  if (!el) return;
  const stats = serverStats;
  const topTypes = Object.entries(stats?.by_type || {})
    .sort((a, b) => b[1] - a[1])
    .slice(0, 4)
    .map(([key, count]) => `${count} ${key}`)
    .join(" · ");
  const runningCount = runningJobIds().length;
  const shown = allJobs.length < matchedJobs
    ? `showing ${allJobs.length} of ${matchedJobs}`
    : `showing ${matchedJobs}`;
  const parts = [
    `${stats?.total ?? retainedJobs} retained`,
    shown,
  ];
  if (runningCount) parts.push(`${runningCount} running`);
  const failedCount = stats?.with_failed ?? 0;
  if (failedCount) parts.push(`${failedCount} with FAILED`);
  if (stats && Number(stats.last_7d)) parts.push(`${stats.last_7d} in last 7d`);
  if (topTypes) parts.push(topTypes);
  el.textContent = parts.join(" · ");
}

function fillTypeFilter() {
  const select = $("jobs-filter-type");
  if (!select) return;
  const current = select.value;
  // From the stats, not the loaded page: a type with no job in the first
  // hundred is still a type you can filter to.
  const types = Object.keys(serverStats?.by_type || {}).filter(Boolean);
  if (current && !types.includes(current)) types.push(current);
  types.sort();
  select.innerHTML = '<option value="">All types</option>'
    + types.map((type) => `<option value="${escapeHtml(type)}">${escapeHtml(runTypeLabel({ run_type: type }))}</option>`).join("");
  if (types.includes(current)) select.value = current;
}

function renderJobList() {
  const el = $("jobs-list");
  if (!el) return;
  const jobs = allJobs;
  renderSnapshot();
  if (!jobs.length) {
    // Whether there are no jobs or no matches is a real difference: one is a
    // filter to loosen, the other is a history that has not happened yet.
    const message = retainedJobs
      ? "No jobs match these filters."
      : "No jobs recorded yet — every run in every workspace lands here.";
    el.innerHTML = `<tr><td colspan="6" class="px-3 py-10 text-center text-[11px] theme-text-faint">${message}</td></tr>`;
    return;
  }
  el.innerHTML = "";
  for (const job of jobs) {
    const row = document.createElement("tr");
    const active = !compareMode && job.job_id === selectedJobId;
    row.className = `jobs-row${active ? " jobs-row-active" : ""}`;
    row.tabIndex = 0;
    row.dataset.jobId = job.job_id;
    const files = (job.source_files || []).join(", ") || job.target_ou || "—";
    const compareIndex = compareIds.indexOf(job.job_id);
    const compareBadge = compareMode && compareIndex >= 0
      ? `<span class="jobs-compare-badge">${compareIndex === 0 ? "A" : "B"}</span>`
      : "";
    const runningBadge = isJobRunning(job)
      ? '<span class="jobs-running-badge">running</span>'
      : "";
    // A live run reads louder than a dry run, because only one of them changed
    // the directory — the column used to be a word in the same grey as the rest.
    const mode = job.dry_run
      ? '<span class="jobs-mode jobs-mode-dry">Dry-run</span>'
      : '<span class="jobs-mode jobs-mode-live">Live</span>';
    row.innerHTML = `
      <td class="px-3 py-2 whitespace-nowrap theme-text-dim text-[11px]">${escapeHtml(formatWhen(job.created_at))}</td>
      <td class="px-3 py-2 whitespace-nowrap theme-text text-xs font-medium">${compareBadge}${escapeHtml(runTypeName(job))}${runningBadge}</td>
      <td class="px-3 py-2 whitespace-nowrap">${mode}</td>
      <td class="px-3 py-2 jobs-source-cell truncate theme-text-faint text-[11px]" title="${escapeHtml(files)}">${escapeHtml(files)}</td>
      <td class="px-3 py-2 theme-text-dim text-[11px]">${escapeHtml(compactSummary(job.summary))}</td>
      <td class="px-3 py-2 text-right tabular-nums theme-text-faint text-[11px]">${Number(job.row_count || 0)}</td>
    `;
    const choose = () => {
      if (compareMode) {
        toggleCompareSelection(job.job_id);
        return;
      }
      openJob(job.job_id).catch((err) => showToast(String(err), "error"));
    };
    row.addEventListener("click", choose);
    row.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      choose();
    });
    el.appendChild(row);
  }
  if (allJobs.length < matchedJobs) {
    const remaining = matchedJobs - allJobs.length;
    const next = Math.min(JOB_LIST_PAGE, remaining);
    const row = document.createElement("tr");
    row.innerHTML = `
      <td colspan="6" class="px-3 py-3 text-center">
        <button type="button" class="btn btn-secondary text-xs" data-jobs-load-more>
          Load ${next} more <span class="theme-text-faint">(${remaining} not shown)</span>
        </button>
      </td>
    `;
    row.querySelector("[data-jobs-load-more]")?.addEventListener("click", (event) => {
      withLoading(event.currentTarget, () => loadMoreJobs())
        .catch((err) => showToast(String(err), "error"));
    });
    el.appendChild(row);
  }
}

/**
 * Summary keys that describe the run rather than count a set of rows.
 *
 * "1200 USERS SCANNED" is a fact about the scan; there is no set of twelve
 * hundred rows behind it to filter to. These stay static chips, and everything
 * else becomes a way into the rows it counts.
 */
const SUMMARY_META_KEYS = new Set([
  "USERS_SCANNED",
  "USERS_EXCLUDED",
  "USERS_SKIPPED",
  "USERS_SYNCED_EXCLUDED",
  "USERS_ONPREM_METADATA_EXCLUDED",
  "DELETED_USERS_SCANNED",
  "NON_PERSON_EXCLUDED",
  "M365_IDENTITIES_LOADED",
  "STALE_THRESHOLD_DAYS",
  "CSV_ROWS",
  "QUERIES",
  "PROGRESS_STATUS",
]);

/**
 * The row filter a summary key stands for, or "" when it stands for none.
 *
 * Most keys are a status or a category, which the rows endpoint matches
 * directly. The licence counts are the exception: they live on `license_status`
 * as ASSIGNED / ALREADY_ASSIGNED / FAILED, so they need the prefixed form —
 * and they need it to be exact, because a bare `ASSIGNED` would also match
 * ALREADY_ASSIGNED.
 */
function summaryRowFilter(key) {
  if (SUMMARY_META_KEYS.has(key)) return "";
  if (key.startsWith("LICENSE_")) return `license_status:${key.slice("LICENSE_".length)}`;
  return key;
}

function renderSummaryBadges(summary) {
  const el = $("jobs-detail-summary");
  if (!el) return;
  el.innerHTML = "";
  for (const [key, value] of Object.entries(summary || {})) {
    if (key.startsWith("PROGRESS_") && key !== "PROGRESS_STATUS") continue;
    if (typeof value === "number" && value <= 0) continue;

    // A count of rows is a way into those rows. This strip is the first thing
    // an operator reads on a finished job and was the last thing they could act
    // on — "10 CREATED" meant retyping CREATED into the box below it.
    const filter = summaryRowFilter(key);
    const label = `${value} ${key.replace(/_/g, " ")}`;
    if (!filter) {
      const badge = document.createElement("span");
      badge.className = "summary-badge";
      badge.textContent = label;
      el.appendChild(badge);
      continue;
    }

    const badge = document.createElement("button");
    badge.type = "button";
    badge.className = `summary-badge summary-badge-filter status-${key.replace("DRY_", "")}`;
    badge.textContent = label;
    badge.title = `Show only these ${value} row${value === 1 ? "" : "s"}`;
    badge.addEventListener("click", () => {
      toggleTextFilter($("jobs-row-status"), filter);
      pageOffset = 0;
      selectedKeys = new Set();
      loadRows().catch((err) => showToast(String(err), "error"));
    });
    el.appendChild(badge);
  }
}

const NOTIFICATION_CHIPS = [
  { key: "sent", label: "emailed", filter: "SENT" },
  { key: "no_address", label: "no personal email", filter: "NO_PERSONAL_EMAIL" },
  { key: "failed", label: "email failed", filter: "FAILED" },
  { key: "skipped", label: "email skipped", filter: "" },
];

// A dispatch job counts the same four outcomes but records them under its own
// row statuses, and "no personal email" is the wrong words for a run the
// operator addressed to campus mailboxes.
const SSO_DISPATCH_CHIPS = [
  { key: "sent", label: "emailed", filter: "SENT" },
  { key: "no_address", label: "no address", filter: "NO_ADDRESS" },
  { key: "failed", label: "email failed", filter: "FAILED" },
  { key: "skipped", label: "not eligible or capped", filter: "" },
];

// Clicking a chip drops its status into the row search box, so "who still needs
// contacting" is one click rather than a CSV export and a spreadsheet filter.
function renderNotificationBadges(summary, { runType = "" } = {}) {
  const el = $("jobs-detail-notifications");
  if (!el) return;
  el.innerHTML = "";
  const counts = summary || {};
  const total = Object.values(counts).reduce((sum, value) => sum + (Number(value) || 0), 0);
  if (!total) {
    el.classList.add("hidden");
    el.classList.remove("flex");
    return;
  }
  el.classList.remove("hidden");
  el.classList.add("flex");
  const chips = runType === "sso_dispatch" ? SSO_DISPATCH_CHIPS : NOTIFICATION_CHIPS;
  for (const chip of chips) {
    const value = Number(counts[chip.key] || 0);
    if (value <= 0) continue;
    const badge = document.createElement(chip.filter ? "button" : "span");
    badge.className = "summary-badge";
    badge.textContent = `${value} ${chip.label}`;
    if (chip.filter) {
      badge.type = "button";
      badge.title = `Show only rows with notification status ${chip.filter}`;
      badge.addEventListener("click", () => {
        const box = $("jobs-row-q");
        if (!box) return;
        box.value = box.value.trim() === chip.filter ? "" : chip.filter;
        pageOffset = 0;
        loadRows().catch((err) => showToast(String(err), "error"));
      });
    }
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
    link.textContent = meta.report_details?.[key]?.label || key.replace(/_/g, " ");
    link.setAttribute("download", "");
    el.appendChild(link);
  }
  for (const artifact of meta.artifacts || []) {
    if (artifact.kind !== "student_sso_pdf" || !artifact.artifact_id) continue;
    const link = document.createElement("a");
    link.href = `/api/jobs/${encodeURIComponent(meta.job_id)}/artifacts/${encodeURIComponent(artifact.artifact_id)}`;
    link.className = "report-link";
    link.textContent = `SSO PDF · ${artifact.display_name || artifact.student_id || "student"}`;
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
  show("jobs-action-cloud-restore-dry-btn", type === "cloud_audit" || type === "cloud_remediate");
  show("jobs-action-cloud-restore-btn", type === "cloud_audit" || type === "cloud_remediate");
  const recycleAuditRows = type === "ad_recycle_audit";
  show("jobs-action-ad-restore-dry-btn", recycleAuditRows);
  show("jobs-action-ad-restore-btn", recycleAuditRows);
  if (recycleAuditRows) {
    applyPermissionGate($("jobs-action-ad-restore-dry-btn"), "ad.restore", {
      enabledTitle: "Rehearse restoring the selected deleted objects — writes nothing",
      roleHint: "Operator and above",
    });
    applyPermissionGate($("jobs-action-ad-restore-btn"), "ad.restore", {
      enabledTitle: "Restore the selected objects from the AD Recycle Bin",
      roleHint: "Operator and above",
      commits: true,
    });
  }
  const cloudRows = type === "cloud_audit" || type === "cloud_remediate";
  show("jobs-action-cloud-enable-dry-btn", cloudRows);
  show("jobs-action-cloud-enable-btn", cloudRows);
  if (cloudRows) {
    applyPermissionGate($("jobs-action-cloud-enable-dry-btn"), "entra.enable", {
      enabledTitle: "Rehearse enabling the selected Entra accounts — writes nothing",
      roleHint: "Operator and above",
    });
    applyPermissionGate($("jobs-action-cloud-enable-btn"), "entra.enable", {
      enabledTitle: "Set accountEnabled = true on the selected Entra accounts",
      roleHint: "Operator and above",
      commits: true,
    });
  }
  show("jobs-action-cloud-delete-dry-btn", type === "cloud_audit" || type === "cloud_remediate");
  show("jobs-action-cloud-delete-btn", type === "cloud_audit" || type === "cloud_remediate");
  show("jobs-action-alias-fix-dry-btn", type === "cloud_alias_audit");
  show("jobs-action-alias-fix-btn", type === "cloud_alias_audit");
  // `ad_delete` and `ad_enable` are included so a report with FAILED rows can be
  // retried from itself, the way cloud_remediate already allows.
  const adRows = type === "ad_audit"
    || type === "ad_compare"
    || type === "ad_remediate"
    || type === "ad_delete"
    || type === "ad_enable";
  show("jobs-action-ad-disable-dry-btn", adRows);
  show("jobs-action-ad-disable-btn", adRows);
  // Run type decides whether Delete belongs on this report at all; the gates
  // decide whether it is usable, and say so on hover rather than disappearing.
  show("jobs-action-ad-delete-dry-btn", adRows);
  show("jobs-action-ad-delete-btn", adRows);
  show("jobs-action-ad-enable-dry-btn", adRows);
  show("jobs-action-ad-enable-btn", adRows);
  // The OU select only means anything next to the enable buttons, so it comes
  // and goes with them. It is a label, hence flex rather than the buttons'
  // inline-flex.
  $("jobs-action-enable-ou-wrap")?.classList.toggle("hidden", !adRows);
  $("jobs-action-enable-ou-wrap")?.classList.toggle("flex", adRows);
  if (adRows) {
    applyPermissionGate($("jobs-action-ad-enable-dry-btn"), "user.enable", {
      enabledTitle: "Rehearse enabling the selected accounts — writes nothing",
      roleHint: "Operator and above",
    });
    applyPermissionGate($("jobs-action-ad-enable-btn"), "user.enable", {
      enabledTitle: "Enable the selected accounts and move them to the chosen OU",
      roleHint: "Operator and above",
      commits: true,
    });
    applyAccountDeleteGate(
      $("jobs-action-ad-delete-dry-btn"),
      "Rehearse deleting the selected accounts — writes nothing",
    );
    applyAccountDeleteGate(
      $("jobs-action-ad-delete-btn"),
      "Delete the selected accounts from Active Directory — cannot be undone",
      { commits: true },
    );
  }
  // Re-sending the handout belongs to the run types whose rows are people the
  // handout is *about* — an import, a manual create, an edit or rename that
  // changed a name on it, a pilot migration that changed the address. An audit
  // report is a finding about an account, not the account's issuance, so it
  // does not offer this; the Directory selection is the path for those.
  const ssoRows = type === "import"
    || type === "user_create"
    || type === "user_edit"
    || type === "user_rename"
    || type === "user_pilot_migration"
    || type === "sso_dispatch";
  show("jobs-action-sso-dry-btn", ssoRows);
  show("jobs-action-sso-send-btn", ssoRows);
  $("jobs-action-sso-mode-wrap")?.classList.toggle("hidden", !ssoRows);
  $("jobs-action-sso-mode-wrap")?.classList.toggle("flex", ssoRows);
  if (!ssoRows) {
    // The address box hangs off the select; with the select gone it has nothing
    // to belong to, whatever mode was left chosen.
    $("jobs-action-sso-address-wrap")?.classList.add("hidden");
    $("jobs-action-sso-address-wrap")?.classList.remove("flex");
  } else {
    // Let the mode wiring decide whether the address box comes back with it.
    $("jobs-action-sso-mode")?.dispatchEvent(new Event("change"));
    applyPermissionGate($("jobs-action-sso-dry-btn"), "notification.send", {
      enabledTitle: "Show which selected rows would be emailed, and where — sends nothing",
      roleHint: "Operator and above",
    });
    applySsoSendGate(
      $("jobs-action-sso-send-btn"),
      "Email the SSO handout for the selected rows",
    );
  }
  show(
    "jobs-action-assign-licenses-btn",
    type === "import" && !selectedMeta?.dry_run && (selectedMeta?.summary?.CREATED || 0) > 0,
  );
  // A migration is finished for the student only once AD Connect has carried
  // the new sign-in and their licence is still there; this reads both.
  const verifiable = type === "user_pilot_migration"
    && !selectedMeta?.dry_run
    && (selectedMeta?.summary?.MIGRATED || 0) > 0;
  show("jobs-action-verify-migration-btn", verifiable);
  if (verifiable) {
    applyPermissionGate($("jobs-action-verify-migration-btn"), "user.update", {
      enabledTitle: "Read each migrated account in Entra: new sign-in synced, licenses still held",
      roleHint: "Operator and above",
    });
  }
  // Exchange keeps the onmicrosoft alias it made from the old name; Verify
  // finds the mailboxes without one for the new name, and this adds it.
  const aliasFixable = verifiable && (selectedMeta?.summary?.ALIAS_MISSING || 0) > 0;
  show("jobs-action-fix-pilot-aliases-btn", aliasFixable);
  if (aliasFixable) {
    applyPermissionGate($("jobs-action-fix-pilot-aliases-btn"), "cloud.remediate", {
      enabledTitle: "Add the onmicrosoft alias for the new name to each mailbox Verify found without one — the old alias is kept",
      roleHint: "Admin",
    });
  }
  // Any live job that gave a student their campus identity, not just an import
  // that created accounts: a rename or a pilot migration changes the address
  // Banner needs just as much, and an import reports UPDATED and LINKED rows
  // beside its CREATED ones. The server decides which rows actually qualify —
  // see fetchJobBannerCandidates — this only decides whether to offer the
  // buttons at all. A dry run is excluded here and refused there.
  const bannerRows = Boolean(bannerStatus?.configured)
    && BANNER_JOB_RUN_TYPES.has(type)
    && !selectedMeta?.dry_run;
  show("jobs-action-banner-dry-btn", bannerRows);
  show("jobs-action-banner-btn", bannerRows);
  if (bannerRows) {
    applyPermissionGate($("jobs-action-banner-dry-btn"), "user.update", {
      enabledTitle: "Show what posting the selected rows would do in Banner — writes nothing",
      roleHint: "Observer and above",
    });
    syncBannerPostButton();
  }
  const countEl = $("jobs-selection-count");
  if (countEl) countEl.textContent = `${selectedKeys.size} selected`;
}

/**
 * Keep the header check-all in step with the row boxes.
 *
 * Ticking one row does not re-render the sheet, so the header has to be told;
 * a partial selection shows as indeterminate rather than lying either way.
 */
function syncSelectAllBox() {
  const box = $("jobs-select-page-check");
  if (!box) return;
  const selectedOnPage = pageRows.filter((row, index) => selectedKeys.has(rowKey(row, index))).length;
  box.checked = pageRows.length > 0 && selectedOnPage === pageRows.length;
  box.indeterminate = selectedOnPage > 0 && selectedOnPage < pageRows.length;
}

function renderSheet() {
  const head = $("jobs-sheet-head");
  const body = $("jobs-sheet-body");
  const label = $("jobs-page-label");
  const prev = $("jobs-prev-page-btn");
  const next = $("jobs-next-page-btn");
  if (!head || !body) return;

  const runType = selectedMeta?.run_type || "";
  const cols = columnsFor(runType, pageRows);
  const sortMark = (key) => (sortKey === key ? (sortOrder === "asc" ? " ▲" : " ▼") : "");
  const widthStyle = (col) => {
    const width = savedColumnWidth(colPrefsKey(runType), col);
    return width ? ` style="width:${width}px;min-width:${width}px;max-width:${width}px"` : "";
  };

  // A check-all box in the header is what people reach for; "Select page" only
  // ever adds, so on its own there was no one control that selects and clears.
  const allOnPageSelected = pageRows.length > 0
    && pageRows.every((row, index) => selectedKeys.has(rowKey(row, index)));
  head.innerHTML = `<tr>
    <th class="grid-col-check"><input type="checkbox" id="jobs-select-page-check" class="theme-control rounded"${
      allOnPageSelected ? " checked" : ""
    } title="Select every row on this page" aria-label="Select every row on this page" /></th>
    ${cols.map((col) => (
      `<th class="${FROZEN_COLS.has(col) ? "grid-col-frozen" : ""}" data-sort="${escapeHtml(col)}" data-col="${escapeHtml(col)}"${widthStyle(col)} draggable="true" title="Click to sort · drag to reorder">${escapeHtml(col)}${sortMark(col)}<span class="grid-col-resize" title="Drag to resize"></span></th>`
    )).join("")}
  </tr>`;

  const selectAllBox = $("jobs-select-page-check");
  if (selectAllBox) {
    syncSelectAllBox();
    selectAllBox.addEventListener("change", (event) => {
      pageRows.forEach((row, index) => {
        const key = rowKey(row, index);
        if (event.target.checked) selectedKeys.add(key);
        else selectedKeys.delete(key);
      });
      renderSheet();
    });
  }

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
    wireGridColumnDrag(th, colPrefsKey(runType), cols, renderSheet);
    wireGridColumnResize(th, colPrefsKey(runType), $("jobs-sheet"));
  });

  body.innerHTML = "";
  if (!pageRows.length) {
    body.innerHTML = `<tr><td colspan="${cols.length + 1}" class="theme-text-faint px-3 py-6 text-center">No rows match filters.</td></tr>`;
  } else {
    pageRows.forEach((row, index) => {
      const key = rowKey(row, index);
      const tr = document.createElement("tr");
      if (selectedKeys.has(key)) tr.classList.add("grid-row-selected");
      const checked = selectedKeys.has(key) ? " checked" : "";
      tr.innerHTML = `
        <td class="grid-col-check">
          <input type="checkbox" class="jobs-row-check theme-control rounded" data-row-key="${escapeHtml(key)}"${checked} />
        </td>
        ${cols.map((col) => {
          const frozen = FROZEN_COLS.has(col) ? " grid-col-frozen" : "";
          const text = cellText(row[col]);
          return `<td class="${frozen.trim()}" data-col="${escapeHtml(col)}"${widthStyle(col)} title="${escapeHtml(text)}">${sheetCellHtml(row, col)}</td>`;
        }).join("")}
      `;
      tr.querySelector(".jobs-row-check")?.addEventListener("change", (event) => {
        if (event.target.checked) selectedKeys.add(key);
        else selectedKeys.delete(key);
        tr.classList.toggle("grid-row-selected", event.target.checked);
        syncSelectAllBox();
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

function resetColumnPrefs() {
  clearColPrefs(colPrefsKey(selectedMeta?.run_type || ""));
  renderSheet();
  showToast("Column layout reset for this job type", "info");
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

/**
 * The action bar's SSO options belong to the open report, not to the screen.
 *
 * Opening a different job replaces every row the bar acts on, so an address
 * typed against the previous run has nothing left to mean — and left in the
 * box it would silently address this run's handouts to the last run's
 * recipient.
 */
function resetJobSsoControls() {
  resetSsoControls({
    selectId: "jobs-action-sso-mode",
    addressId: "jobs-action-sso-address",
    addressWrapId: "jobs-action-sso-address-wrap",
  });
}

async function openJob(jobId) {
  if (compareMode) setCompareMode(false);
  selectedJobId = jobId;
  selectedKeys = new Set();
  resetJobSsoControls();
  pageOffset = 0;
  sortKey = "";
  sortOrder = "asc";
  sessionStorage.setItem("jobs.selectedJobId", jobId);
  renderJobList();

  const detail = $("jobs-detail");
  detail?.classList.remove("hidden");
  detail?.classList.add("flex");
  jobsShell?.openInspector();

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
  const deleteBtn = $("jobs-delete-job-btn");
  if (deleteBtn) deleteBtn.disabled = isJobRunning(selectedMeta);
  renderSummaryBadges(selectedMeta.summary || {});
  renderNotificationBadges(selectedMeta.notification_summary || {}, {
    runType: selectedMeta.run_type || "",
  });
  renderReports(selectedMeta);
  renderIssues(selectedMeta.issues || []);
  await loadRows();
}

function closeJobDetail() {
  selectedJobId = "";
  selectedMeta = null;
  pageRows = [];
  pageTotal = 0;
  selectedKeys = new Set();
  resetJobSsoControls();
  sessionStorage.removeItem("jobs.selectedJobId");
  const detail = $("jobs-detail");
  detail?.classList.add("hidden");
  detail?.classList.remove("flex");
  jobsShell?.closeInspector({ notify: false });
  renderJobList();
}

async function deleteSelectedJob() {
  if (!selectedJobId || !selectedMeta) return;
  if (isJobRunning(selectedMeta)) {
    throw new Error("Job is still running — wait for it to finish before deleting.");
  }
  const label = `${runTypeLabel(selectedMeta)} · ${selectedMeta.job_id.slice(0, 8)}… · ${selectedMeta.row_count ?? 0} rows`;
  const choice = await confirmAction({
    title: "Delete this job report",
    tier: "high",
    intent: "The report and its CSV files are removed from data/audit. Directory objects are untouched.",
    rows: [{ label, detail: selectedMeta.job_id, tone: "crit" }],
    phrase: "DELETE",
    // Never skipped by the admin opt-out. That toggle is for confirmations of
    // things that can be done again; this one cannot be undone from Warden.
    suppressible: false,
    confirmLabel: "Delete report",
  });
  if (choice !== CONFIRMED) return;
  const jobId = selectedJobId;
  await deleteJob(jobId, { confirm: "DELETE" });
  closeJobDetail();
  await refreshJobsList();
  showToast(`Deleted job ${jobId.slice(0, 8)}…`, "success");
}

// ---------- running-job polling ----------

function jobsWorkspaceVisible() {
  const el = document.getElementById("workspace-jobs");
  return Boolean(el) && !el.classList.contains("hidden");
}

function scheduleRunningPoll() {
  clearTimeout(runningPollTimer);
  runningPollTimer = null;
  if (!runningJobIds().length || !jobsWorkspaceVisible()) return;
  runningPollTimer = setTimeout(async () => {
    try {
      const wasRunning = Boolean(selectedJobId) && runningJobIds().includes(selectedJobId);
      // Re-read what is on screen, not more: a poll every five seconds that
      // grew with the history is how this screen got slow in the first place.
      await refreshJobsList({ keepLoaded: true });
      const stillRunning = runningJobIds().includes(selectedJobId);
      if (selectedJobId && wasRunning && !stillRunning && !compareMode) {
        // Selected job just finished — reload its final meta + rows.
        await openJob(selectedJobId);
      }
    } catch {
      /* transient poll failure — next refresh will retry */
    }
  }, RUNNING_POLL_MS);
}

// ---------- compare two jobs ----------

function setCompareMode(on) {
  compareMode = Boolean(on);
  compareIds = [];
  $("jobs-compare-btn")?.classList.toggle("workspace-tab-active", compareMode);
  const comparePanel = $("jobs-compare");
  const detail = $("jobs-detail");
  if (compareMode) {
    detail?.classList.add("hidden");
    detail?.classList.remove("flex");
    comparePanel?.classList.remove("hidden");
    comparePanel?.classList.add("flex");
    // The diff shares the drawer with the report sheet, and the list keeps the
    // width — which is what picking A and B needs on screen anyway.
    jobsShell?.openInspector();
    renderComparePanel();
  } else {
    comparePanel?.classList.add("hidden");
    comparePanel?.classList.remove("flex");
    if (selectedJobId && selectedMeta) {
      detail?.classList.remove("hidden");
      detail?.classList.add("flex");
    } else {
      jobsShell?.closeInspector({ notify: false });
    }
  }
  renderJobList();
}

function toggleCompareSelection(jobId) {
  const index = compareIds.indexOf(jobId);
  if (index >= 0) compareIds.splice(index, 1);
  else {
    compareIds.push(jobId);
    if (compareIds.length > 2) compareIds.shift();
  }
  renderJobList();
  renderComparePanel();
}

function compareMetaRowsHtml(a, b) {
  const files = (job) => (job.source_files || []).join(", ") || job.target_ou || "—";
  const rows = [
    ["Type", runTypeLabel(a), runTypeLabel(b)],
    ["Created", formatWhen(a.created_at), formatWhen(b.created_at)],
    ["Mode", a.dry_run ? "Dry-run" : "Live", b.dry_run ? "Dry-run" : "Live"],
    ["Rows", String(a.row_count ?? 0), String(b.row_count ?? 0)],
    ["Issues", String(a.issue_count ?? 0), String(b.issue_count ?? 0)],
    ["Source / OU", files(a), files(b)],
    ["Job id", a.job_id, b.job_id],
  ];
  return rows.map(([label, va, vb]) => (
    `<tr><th>${escapeHtml(label)}</th><td>${escapeHtml(va)}</td><td>${escapeHtml(vb)}</td><td></td></tr>`
  )).join("");
}

function compareSummaryRowsHtml(a, b) {
  const keys = [...new Set([
    ...Object.keys(a.summary || {}),
    ...Object.keys(b.summary || {}),
  ])].filter((key) => !key.startsWith("PROGRESS_")).sort();
  if (!keys.length) {
    return '<tr><td colspan="4" class="text-slate-500">No summary counts on either job.</td></tr>';
  }
  return keys.map((key) => {
    const va = a.summary?.[key];
    const vb = b.summary?.[key];
    let delta = "";
    let deltaClass = "";
    if (typeof va === "number" || typeof vb === "number") {
      const diff = Number(vb ?? 0) - Number(va ?? 0);
      if (diff !== 0) {
        delta = diff > 0 ? `+${diff}` : String(diff);
        deltaClass = diff > 0 ? "jobs-compare-delta-up" : "jobs-compare-delta-down";
      }
    }
    return `<tr>
      <th>${escapeHtml(key)}</th>
      <td>${escapeHtml(cellText(va))}</td>
      <td>${escapeHtml(cellText(vb))}</td>
      <td class="${deltaClass}">${escapeHtml(delta)}</td>
    </tr>`;
  }).join("");
}

function renderComparePanel() {
  if (!compareMode) return;
  const hint = $("jobs-compare-hint");
  const body = $("jobs-compare-body");
  if (!body) return;
  if (compareIds.length < 2) {
    if (hint) {
      hint.textContent = compareIds.length === 1
        ? "Job A picked — pick job B from the list."
        : "Pick two jobs from the list — A then B — to diff their summaries side-by-side.";
    }
    body.innerHTML = "";
    return;
  }
  const a = findJob(compareIds[0]);
  const b = findJob(compareIds[1]);
  if (!a || !b) {
    body.innerHTML = "";
    return;
  }
  if (hint) hint.textContent = "Click a picked job again to swap it out.";
  body.innerHTML = `
    <table class="jobs-compare-table w-full text-left text-[11px]">
      <thead>
        <tr>
          <th></th>
          <th><span class="jobs-compare-badge">A</span>${escapeHtml(runTypeLabel(a))}</th>
          <th><span class="jobs-compare-badge">B</span>${escapeHtml(runTypeLabel(b))}</th>
          <th>Δ (B − A)</th>
        </tr>
      </thead>
      <tbody>
        ${compareMetaRowsHtml(a, b)}
        <tr class="jobs-compare-section"><th colspan="4">Summary counts</th></tr>
        ${compareSummaryRowsHtml(a, b)}
      </tbody>
    </table>
  `;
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

/**
 * Why a cloud action rejected the current selection.
 *
 * "Select rows with a cloud_id" was the old wording for every case, which is
 * actively misleading when the rows do have one and the categories are simply
 * wrong for the action — the operator stares at a populated cloud_id column
 * wondering what the app cannot see. Name the categories actually selected.
 */
function explainCloudSelection(action, wanted) {
  const selected = selectedRowsOnPage();
  if (!selected.length) return `Select at least one row to ${action}.`;
  const missingId = selected.filter((row) => !row.cloud_id).length;
  if (missingId === selected.length) {
    return `Selected ${selected.length} row(s) have no Entra object ID, so there is nothing to ${action}.`;
  }
  const categories = [...new Set(selected.map((row) => row.category || row.status || "?"))];
  const detail = `selected ${categories.join(", ")}`;
  if (wanted === "SOFT_DELETED") {
    return `Restore only applies to SOFT_DELETED rows — the recycle bin — but you ${detail}. `
      + "A DISABLED account was never deleted: use Enable in Entra to switch it back on.";
  }
  return `That action does not apply to SOFT_DELETED rows, and you ${detail}.`;
}

function explainAdRecycleSelection(action) {
  const selected = selectedRowsOnPage();
  if (!selected.length) return `Select at least one row to ${action}.`;
  const categories = [...new Set(selected.map((row) => row.category || row.status || "?"))];
  const detail = `selected ${categories.join(", ")}`;
  return `Restore only applies to AD_DELETED rows — the AD Recycle Bin — but you ${detail}.`;
}

/**
 * Switch disabled Entra accounts back on.
 *
 * The counterpart to Restore, which only covers the recycle bin. Cloud-only
 * accounts are the whole audience here: a synced account takes accountEnabled
 * from on-premises AD, and the API refuses those rather than make a change the
 * next sync would quietly undo.
 */
async function runCloudEnableFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter(
    (row) => row.cloud_id && (row.category || row.status) !== "SOFT_DELETED",
  );
  if (!rows.length) throw new Error(explainCloudSelection("enable", "not SOFT_DELETED"));
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Enable ${rows.length} Entra account${rows.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "These accounts will be able to sign in again.",
      rows: accountRows(rows, { tone: "warn" }),
      phrase: "ENABLE",
      confirmLabel: `Enable ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }
  const actions = rows.map((row) => ({
    cloud_id: row.cloud_id,
    display_name: row.display_name || "",
    mail: row.mail || "",
    user_principal_name: row.user_principal_name || "",
    category: row.category || "",
    on_premises_sync_enabled: row.on_premises_sync_enabled,
    distinguished_name: row.distinguished_name || "",
  }));
  resetActivityPane(dryRun ? "Jobs · dry-run Entra enable" : "Jobs · Entra enable", [
    { id: "run", label: dryRun ? "Dry-run enable" : "Enable in Entra" },
  ]);
  setActivityPhase("run", "active", `${actions.length} account(s)…`);
  const data = await enableCloudAccounts({ actions, dryRun });
  const failed = Number(data.summary?.FAILED || 0);
  setActivityPhase("run", failed ? "warn" : "done", failed ? `${failed} failed` : "Complete");
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

async function runCloudDeleteFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.cloud_id && (row.category || row.status) !== "SOFT_DELETED");
  if (!rows.length) throw new Error(explainCloudSelection("delete", "not SOFT_DELETED"));
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Soft-delete ${rows.length} Entra account${rows.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "Accounts move to Entra's Deleted users and are recoverable for about 30 days.",
      rows: accountRows(rows, { tone: "crit" }),
      phrase: "DELETE",
      // Never skipped by the admin opt-out. That toggle is for confirmations of
      // things that can be done again; this one cannot be undone from Warden.
      suppressible: false,
      confirmLabel: `Soft-delete ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }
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
  const data = await remediateCloud({ actions, dryRun, confirm: "CONFIRM" });
  if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
    appendActivityLog(`Queued job ${data.job_id.slice(0, 8)}… — watch Activity / reopen when complete`);
  } else {
    setActivityPhase("run", "done", dryRun ? "Dry-run complete" : "Delete complete");
  }
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

async function runCloudRestoreFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter(
    (row) => row.cloud_id && (row.category || row.status) === "SOFT_DELETED",
  );
  if (!rows.length) throw new Error(explainCloudSelection("restore", "SOFT_DELETED"));
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Restore ${rows.length} account${rows.length === 1 ? "" : "s"} from the Entra recycle bin`,
      tier: "medium",
      intent: "Soft-deleted accounts are returned to active users with their addresses.",
      rows: accountRows(rows, { tone: "ok" }),
      confirmLabel: `Restore ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }
  const actions = rows.map((row) => ({
    action: "RESTORE",
    cloud_id: row.cloud_id,
    display_name: row.display_name || "",
    mail: row.mail || "",
    user_principal_name: row.user_principal_name || "",
    category: row.category || "",
    soft_deleted: row.soft_deleted,
    distinguished_name: row.distinguished_name || "",
  }));
  resetActivityPane(dryRun ? "Jobs · dry-run restore" : "Jobs · live restore", [
    { id: "run", label: dryRun ? "Dry-run restore" : "Restore in Entra" },
  ]);
  setActivityPhase("run", "active", `${actions.length} account(s)…`);
  const data = await remediateCloud({ actions, dryRun, confirm: "CONFIRM" });
  if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
    appendActivityLog(`Queued job ${data.job_id.slice(0, 8)}… — watch Activity / reopen when complete`);
  } else {
    const restored = data.summary?.RESTORED || data.summary?.DRY_RESTORE || 0;
    const failed = data.summary?.FAILED || 0;
    setActivityPhase("run", failed ? "warn" : "done", dryRun ? "Dry-run complete" : `Restored ${restored}, ${failed} failed`);
  }
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

async function runAdRecycleRestoreFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter(
    (row) => row.object_guid && (row.category || row.status) === "AD_DELETED",
  );
  if (!rows.length) throw new Error(explainAdRecycleSelection("restore"));
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Restore ${rows.length} account${rows.length === 1 ? "" : "s"} from the AD Recycle Bin`,
      tier: "high",
      intent: "Objects return to their last known parent OU in Active Directory.",
      rows: accountRows(rows, { tone: "ok" }),
      confirmLabel: `Restore ${rows.length}`,
      phrase: "RESTORE",
    });
    if (choice !== CONFIRMED) return;
  }
  const accounts = rows.map((row) => ({
    object_guid: row.object_guid,
    distinguished_name: row.distinguished_name || "",
    display_name: row.display_name || "",
    mail: row.mail || "",
    user_principal_name: row.user_principal_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    last_known_parent: row.last_known_parent || "",
  }));
  resetActivityPane(dryRun ? "Jobs · dry-run AD restore" : "Jobs · AD restore", [
    { id: "run", label: dryRun ? "Dry-run restore" : "Restore in AD" },
  ]);
  setActivityPhase("run", "active", `${accounts.length} account(s)…`);
  let data = await restoreAdRecycle({ accounts, dryRun });
  if (!dryRun && data.summary?.PROGRESS_STATUS === "running") {
    data = await waitForRecycleRestore(data.job_id, accounts.length);
  }
  const restored = data.summary?.RESTORED || data.summary?.DRY_RESTORE || 0;
  const failed = data.summary?.FAILED || 0;
  setActivityPhase(
    "run",
    failed ? "warn" : "done",
    dryRun ? `Dry-run complete — ${restored} would restore, ${failed} failed` : `${restored} restored, ${failed} failed`,
  );
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

async function runAliasFixFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.cloud_id);
  if (!rows.length) throw new Error("Select cloud alias rows with a cloud_id on this page.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Fix onmicrosoft aliases for ${rows.length} mailbox${rows.length === 1 ? "" : "es"}`,
      tier: "medium",
      intent: "Exchange Online rewrites the stale @onmicrosoft.com alias.",
      rows: accountRows(rows, { tone: "warn" }),
      confirmLabel: `Fix ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }
  resetActivityPane(dryRun ? "Jobs · alias dry-run" : "Jobs · alias fix", [
    { id: "run", label: dryRun ? "Dry-run alias fix" : "Live alias fix" },
  ]);
  setActivityPhase("run", "active", `${rows.length} mailbox(es)…`);
  const data = await remediateCloudAlias({ rows, dryRun });
  const fixed = data.summary?.FIXED || 0;
  const failed = data.summary?.FAILED || 0;
  setActivityPhase("run", failed && !dryRun ? "warn" : "done", dryRun
    ? `${rows.length} mailbox(es) simulated`
    : `Fixed ${fixed}, failed ${failed}`);
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

/**
 * Re-send the SSO handout for the selected report rows.
 *
 * This is the only screen that can offer "the personal address on file":
 * `finaid` came off the source CSV, was carried onto the row, and exists
 * nowhere else in Warden — Active Directory has no personal-address attribute.
 * That is why the mode select here has three options and the Directory's has
 * two.
 */
async function runSsoDispatchFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.distinguished_name || row.finaid);
  if (!rows.length) {
    throw new Error("Select rows with an account or a personal address on this page.");
  }
  await runSsoDispatch({
    accounts: rows.map((row) => ({
      distinguished_name: row.distinguished_name || "",
      display_name: row.display_name || "",
      extension_attribute3: row.extension_attribute3 || row.student_id || "",
      extension_attribute1: row.extension_attribute1 || "",
      user_type: row.user_type || "",
      sam_account_name: row.sam_account_name || "",
      mail: row.mail || "",
      user_principal_name: row.user_principal_name || "",
      finaid: row.finaid || "",
      work1: row.work1 || "",
      category: row.category || "",
    })),
    options: readSsoOptions({
      selectId: "jobs-action-sso-mode",
      addressId: "jobs-action-sso-address",
    }),
    dryRun,
    // No button: bindAction already holds this one in its loading state, and a
    // second withLoading over the same element fights the first for its label.
  });
  await refreshJobsList();
}

async function runAdDisableFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.distinguished_name);
  if (!rows.length) throw new Error("Select rows with a distinguished_name on this page.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Disable ${rows.length} AD account${rows.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "Each account is disabled and moved to the DISABLED OU. Reversible.",
      rows: accountRows(rows, { tone: "warn" }),
      phrase: "DISABLE",
      confirmLabel: `Disable ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }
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
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

/**
 * Re-enable the selected accounts, straight off the report that found them.
 *
 * The report that disabled a batch is the best possible place to undo it: the
 * rows are already the ones that moved. The destination OU is asked here for the
 * same reason it is asked in the Directory — a retired account has no recorded
 * home to return to.
 */
async function runAdEnableFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.distinguished_name);
  if (!rows.length) throw new Error("Select rows with a distinguished_name on this page.");
  const targetOu = $("jobs-action-enable-ou")?.value || "";
  const where = targetOu ? `and move them to ${targetOu}` : "and leave them in their current OU";
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Enable ${rows.length} AD account${rows.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: `Accounts are enabled and ${where}.`,
      rows: accountRows(rows, { tone: "warn" }),
      phrase: "ENABLE",
      confirmLabel: `Enable ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }

  const accounts = rows.map((row) => ({
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: row.category || "",
  }));
  resetActivityPane(dryRun ? "Jobs · AD enable dry-run" : "Jobs · AD enable", [
    { id: "run", label: dryRun ? "Dry-run enable" : "Enable in AD" },
  ]);
  setActivityPhase("run", "active", `${accounts.length} account(s)…`);
  const data = await enableAdAccounts({ accounts, targetOu, dryRun });
  const failed = Number(data.summary?.FAILED || 0);
  setActivityPhase("run", failed ? "warn" : "done", failed ? `${failed} failed` : "Complete");
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

/**
 * Delete the selected accounts from AD, straight off the report that found them.
 *
 * An audit row already names the account to remove, so re-finding it in the
 * Users grid was busywork. Same gates as every other delete: `ad.delete`,
 * `remediation.allow_account_delete`, and the typed phrase.
 */
async function runAdDeleteFromJobs(dryRun) {
  const rows = selectedRowsOnPage().filter((row) => row.distinguished_name);
  if (!rows.length) throw new Error("Select rows with a distinguished_name on this page.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Delete ${rows.length} AD account${rows.length === 1 ? "" : "s"}`,
      tier: "high",
      intent: "The accounts and their addresses are removed from Active Directory.",
      rows: accountRows(rows, { tone: "crit" }),
      notes: [
        "This cannot be undone from Warden. Recovery depends on the AD Recycle Bin.",
        "The matching Entra accounts go on the next sync.",
        "Disable instead if you may want them back.",
      ],
      phrase: "DELETE",
      // Never skipped by the admin opt-out. That toggle is for confirmations of
      // things that can be done again; this one cannot be undone from Warden.
      suppressible: false,
      confirmLabel: `Delete ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }
  const accounts = rows.map((row) => ({
    distinguished_name: row.distinguished_name,
    display_name: row.display_name || "",
    extension_attribute3: row.extension_attribute3 || "",
    sam_account_name: row.sam_account_name || "",
    mail: row.mail || "",
    category: row.category || "",
  }));
  resetActivityPane(dryRun ? "Jobs · AD delete dry-run" : "Jobs · AD delete", [
    { id: "run", label: dryRun ? "Dry-run delete" : "Delete in AD" },
  ]);
  setActivityPhase("run", "active", `${accounts.length} account(s)…`);
  const data = await deleteAdAccounts({ accounts, dryRun, confirm: "DELETE" });
  const failed = Number(data.summary?.FAILED || 0);
  setActivityPhase("run", failed ? "warn" : "done", failed ? `${failed} failed` : "Complete");
  await refreshJobsList();
  if (data.job_id) await openJob(data.job_id);
}

// ---------- Banner (SIS) post, from a live import report ----------

async function loadBannerStatus() {
  try {
    bannerStatus = await fetchBannerEmailStatus();
  } catch {
    bannerStatus = null;
  }
  updateActionVisibility();
}

/**
 * The campus ID on a report row, wherever this report keeps it.
 *
 * The same precedence as `student_number` in app/audit/student_identity.py: an
 * edit or rename row carries the account under `after` or `plan.new`, so
 * reading the top level alone would miss every row on those reports.
 */
function rowCampusId(row) {
  const sources = [row, row?.after, row?.plan?.new, row?.plan, row?.before];
  for (const source of sources) {
    for (const key of ["extension_attribute3", "student_id"]) {
      const value = String(source?.[key] || "").trim();
      if (value) return value.toUpperCase();
    }
  }
  return "";
}

/**
 * The selected rows that can be posted, matched against the server's answer.
 *
 * `candidates` is the job's postable set, decided by the same classification
 * that builds its student-emails roster — status, run type and whether the row
 * is a student at all. Matching the selection against it, rather than filtering
 * on `status` here, is what stopped this offering only CREATED rows and
 * refusing accounts an import had legitimately updated or linked.
 *
 * The address comes from the candidate rather than the row, because the server
 * resolved it through the same precedence as the ID.
 */
function bannerPostRows(selection, candidates) {
  const byId = new Map((candidates || []).map((item) => [
    String(item.student_id || "").toUpperCase(),
    item,
  ]));
  const rows = [];
  const excluded = [];
  const seen = new Set();
  for (const row of selection) {
    const id = rowCampusId(row);
    const candidate = id ? byId.get(id) : null;
    if (!candidate) {
      excluded.push(row);
      continue;
    }
    if (seen.has(id)) continue;
    seen.add(id);
    rows.push({
      student_id: candidate.student_id,
      email_address: String(candidate.email_address || "").toLowerCase(),
    });
  }
  return { rows, excluded };
}

function bannerPostSignature(rows) {
  return rows.map((row) => `${row.student_id}=${row.email_address}`).sort().join("|");
}

function bannerPostArmed() {
  if (!bannerPostPreview) return false;
  // Against the candidate set the preview was built with: re-fetching here
  // would make a synchronous render wait on the network.
  const { rows } = bannerPostRows(selectedRowsOnPage(), bannerPostPreview.candidates);
  return rows.length > 0 && bannerPostSignature(rows) === bannerPostPreview.signature;
}

function syncBannerPostButton() {
  const live = $("jobs-action-banner-btn");
  if (!live) return;
  if (!bannerPostArmed()) {
    live.disabled = true;
    live.title = "Run the Banner dry-run for this selection first";
    return;
  }
  applyPermissionGate(live, "user.update", {
    enabledTitle: "Write the selected rows' addresses onto their Banner records",
    roleHint: "Observer and above",
    commits: true,
  });
}

/** Whole days since the job ran, or null when the timestamp will not parse. */
function jobAgeDays(meta) {
  const created = Date.parse(meta?.created_at || "");
  if (Number.isNaN(created)) return null;
  return Math.floor((Date.now() - created) / 86400000);
}

/**
 * Post the addresses this import wrote, straight off the report that wrote them.
 *
 * This is the workflow the Banner integration exists for: an import creates
 * accounts, and Banner is what does not yet know their addresses. Reaching them
 * meant re-finding the same students in the Directory.
 *
 * The addresses come from the report rather than from a fresh read, and that is
 * sound only because of what a `CREATED` row is: the address Warden itself just
 * wrote to AD. It stops being sound as the report ages and accounts get renamed
 * underneath it, so the confirmation says how old the job is and points at the
 * Directory, which reads a scan cache measured in minutes, for anything older.
 */
async function runBannerPostFromJobs(dryRun) {
  const selection = selectedRowsOnPage();
  if (!selection.length) throw new Error("Select rows on this page first.");

  const answer = await fetchJobBannerCandidates(selectedJobId);
  if (!answer.eligible) {
    throw new Error(
      answer.dry_run
        ? "This is a dry run — its rows describe accounts that were never created."
        : `A ${answer.run_type || "job"} report carries no student identities to post.`,
    );
  }
  const { rows, excluded } = bannerPostRows(selection, answer.candidates);
  // A migration report offers only students Verify has read as VERIFIED.
  const heldNote = answer.held_back?.message || "";
  if (!rows.length && answer.run_type === "user_pilot_migration") {
    throw new Error(
      heldNote
        || "Nothing here is waiting for Banner: every migrated student is either posted already "
        + "or not verified yet.",
    );
  }
  if (!rows.length) {
    throw new Error(
      `None of the ${selection.length} selected row(s) can be posted. This job has `
      + `${answer.candidates.length} postable student identit${answer.candidates.length === 1 ? "y" : "ies"} — `
      + "a row is excluded when it did not complete, is not a student, or has no campus ID "
      + "and address. Try selecting the whole page.",
    );
  }

  const skipped = [];
  if (heldNote) skipped.push(heldNote);
  if (excluded.length) {
    skipped.push(
      `${excluded.length} selected row(s) were skipped: not a completed student identity in `
      + "this job, or no campus ID and address on the row.",
    );
  }

  if (!dryRun) {
    if (!bannerPostArmed()) throw new Error("Run the Banner dry-run for this selection first.");
    const plan = bannerPostPreview.summary;
    const ageDays = jobAgeDays(selectedMeta);
    const notes = [
      "Banner is the system of record; AD reads downstream of it.",
      ...skipped,
    ];
    if (plan.ends.length) {
      notes.push(`Ends an address already on file for ${plan.ends.length} student(s).`);
    }
    if (ageDays !== null && ageDays >= 1) {
      notes.push(
        `This report is ${ageDays} day(s) old. The addresses are as the import left them — `
        + "if any account has been renamed since, post from the Directory instead, which "
        + "reads a current scan.",
      );
    }
    const choice = await confirmAction({
      title: `Post ${rows.length} address${rows.length === 1 ? "" : "es"} to Banner`,
      tier: "high",
      intent:
        `${plan.insert} new ${bannerStatus?.email_type_code || "student"} row(s), `
        + `${plan.update} updated, ${plan.noChange} already correct.`,
      rows: accountRows(
        selection.filter((row) => !excluded.includes(row)),
        { tone: "warn" },
      ),
      notes,
      phrase: "CONFIRM",
      confirmLabel: `Post ${rows.length}`,
    });
    if (choice !== CONFIRMED) return;
  }

  resetActivityPane(dryRun ? "Jobs · Banner dry-run" : "Jobs · post to Banner", [
    { id: "run", label: dryRun ? "Check Banner" : "Post to Banner" },
  ]);
  setActivityPhase("run", "active", `${rows.length} student(s)…`);
  const sourceJobId = selectedJobId;
  const sourceRunType = selectedMeta?.run_type || "";
  const data = await postBannerStudentEmailBatch({
    rows,
    dryRun,
    confirm: "CONFIRM",
    sourceJobId,
  });

  const summary = { insert: 0, update: 0, noChange: 0, failed: 0, ends: [] };
  for (const row of data.rows || []) {
    if (row.status === "FAILED") summary.failed += 1;
    else if (row.banner_action === "INSERT") summary.insert += 1;
    else if (row.banner_action === "UPDATE") summary.update += 1;
    else if (row.changed) summary.update += 1;
    else summary.noChange += 1;
    for (const ended of row.superseded_emails || []) summary.ends.push(ended);
  }

  if (dryRun) {
    bannerPostPreview = {
      signature: bannerPostSignature(rows),
      summary,
      candidates: answer.candidates,
    };
  } else {
    // The write makes its own plan stale, so the next live run needs a new one.
    bannerPostPreview = null;
  }
  syncBannerPostButton();

  const parts = [`${summary.insert} new`, `${summary.update} updated`, `${summary.noChange} unchanged`];
  if (summary.failed) parts.push(`${summary.failed} failed`);
  setActivityPhase("run", summary.failed ? "warn" : "done", parts.join(" · "));

  // The plan, where the operator is rather than in a report they have to
  // navigate to: the rows that carry a side effect, and the ones that failed.
  // Everything else is in the job.
  for (const row of data.rows || []) {
    for (const ended of row.superseded_emails || []) {
      appendActivityLog(`${row.student_id}: ends ${ended}`);
    }
    if (row.status === "FAILED") {
      appendActivityLog(`${row.student_id}: ${row.message || "failed"}`, { level: "error" });
    }
  }

  await refreshJobsList();
  if (dryRun) {
    // Deliberately does not open the new report, unlike every other action
    // here. Opening a job clears the row selection and replaces the report on
    // screen — which is the selection this dry run just armed the Post button
    // for, so navigating would throw the plan away at the moment it became
    // useful. The job is in the list to read whenever; re-selecting the same
    // rows afterwards re-arms the button without re-running it, because the
    // plan is keyed to the rows rather than to the screen.
    appendActivityLog(`Full plan: job ${data.job_id} — Post to Banner is now armed.`);
  } else if (sourceRunType === "user_pilot_migration") {
    // Back to the migration report: its Banner column and pending count are
    // what changed, and the Banner job is one click away in the list.
    appendActivityLog(`Banner job ${data.job_id}`);
    await openJob(sourceJobId);
  } else if (data.job_id) {
    await openJob(data.job_id);
  }
}

async function verifyMigrationFromJobs() {
  if (!selectedJobId) return;
  const job = await verifyPilotMigration(selectedJobId);
  const summary = job.summary || {};
  const parts = [
    ["VERIFY_VERIFIED", "verified"],
    ["VERIFY_NOT_SYNCED_YET", "not synced yet"],
    ["VERIFY_LICENSE_MISSING", "license missing"],
    ["VERIFY_NO_CLOUD_ACCOUNT", "no Entra account"],
    ["VERIFY_VERIFY_FAILED", "could not check"],
  ]
    .filter(([key]) => summary[key])
    .map(([key, label]) => `${summary[key]} ${label}`);
  const bad = summary.VERIFY_LICENSE_MISSING || summary.VERIFY_VERIFY_FAILED;
  const banner = job.banner;
  if (banner?.status === "completed") {
    parts.push(`${banner.posted} posted to Banner${banner.failed ? `, ${banner.failed} failed` : ""}`);
  } else if (banner?.status === "failed") {
    parts.push(`Banner post failed: ${banner.message}`);
  } else if (summary.BANNER_PENDING) {
    parts.push(`${summary.BANNER_PENDING} not yet in Banner`);
  }
  showToast(
    `Verified in Entra: ${parts.join(" · ") || "nothing migrated to check"}`,
    bad || banner?.status === "failed" ? "error" : "success",
  );
  await openJob(selectedJobId);
}

async function fixPilotAliasesFromJobs() {
  if (!selectedJobId) return;
  const missing = Number(selectedMeta?.summary?.ALIAS_MISSING || 0);
  const choice = await confirmAction({
    title: `Add the new onmicrosoft alias to ${missing} mailbox${missing === 1 ? "" : "es"}`,
    tier: "medium",
    intent: "Each mailbox Verify in Entra found without an alias for its new name gets one, through Exchange Online.",
    notes: [
      "Add-only: the pre-migration onmicrosoft alias stays on the mailbox and nothing is removed.",
      "The addresses come from the last Verify — run it again first if it is old.",
    ],
    confirmLabel: `Add ${missing} alias${missing === 1 ? "" : "es"}`,
    dryRunLabel: "Dry-run instead",
  });
  if (choice !== CONFIRMED && choice !== DRY_RUN) return;
  const dryRun = choice === DRY_RUN;
  resetActivityPane(dryRun ? "Jobs · dry-run alias fix" : "Jobs · add onmicrosoft aliases", [
    { id: "run", label: dryRun ? "Plan the alias additions" : "Add aliases in Exchange Online" },
  ]);
  setActivityPhase("run", "active", `${missing} mailbox(es)…`);
  const data = await fixPilotAliases(selectedJobId, { dryRun });
  const fix = data.alias_fix || {};
  const outcome = Object.entries(fix.outcome || {})
    .map(([status, count]) => `${count} ${status}`)
    .join(" · ");
  const failed = Number(fix.outcome?.FAILED || 0);
  setActivityPhase("run", failed ? "warn" : "done", outcome || "Complete");
  for (const id of fix.job_ids || []) appendActivityLog(`Cloud alias job ${id}`);
  showToast(
    `${dryRun ? "Dry run" : "Alias fix"}: ${outcome || "nothing to do"}`,
    failed ? "error" : "success",
  );
  await refreshJobsList();
  // A dry run's answer is the alias job (the script it would run); a live
  // run's is the migration report with ALIAS_ADDED stamped on it.
  if (dryRun && fix.job_ids?.length) await openJob(fix.job_ids[0]);
  else await openJob(selectedJobId);
}

async function assignLicensesFromJobs(button) {
  if (!selectedJobId) return;
  const licenceChoice = await confirmAction({
    title: "Assign Office A1 licences",
    tier: "medium",
    intent: "Every CREATED account in this job gets an Office A1 licence in Entra ID.",
    notes: ["Requires the accounts to have synced to Entra already."],
    confirmLabel: "Assign licences",
  });
  if (licenceChoice !== CONFIRMED) return;

  await withLoading(button, async () => {
    const cfg = await ensureJobsConfig().catch(() => ({}));
    const licensePoll = Number(cfg?.licensing?.cloud_user_poll_seconds ?? 15);
    const licenseMaxAttempts = Number(cfg?.licensing?.assign_max_attempts ?? 0);

    resetActivityPane("Jobs · assign licenses", [{ id: "license", label: "Assign M365 licenses" }]);
    try {
      setActivityPhase("license", "active", "Waiting for Entra, then assigning M365 licenses…");
      startActivityPhaseTimer("license", "Assigning M365 licenses…");
      const data = await assignJobLicensesUntilComplete(selectedJobId, {
        pollSeconds: licensePoll,
        maxAttempts: licenseMaxAttempts,
        onProgress: ({ attempt, message }) => {
          setActivityPhase("license", "active", message || `License attempt ${attempt}…`);
        },
      });

      const assigned = Number(data.licensing?.summary?.ASSIGNED || 0)
        + Number(data.licensing?.summary?.ALREADY_ASSIGNED || 0);
      const failed = Number(data.licensing?.summary?.FAILED || 0);
      const attempts = data.licensingAttempts || 1;
      const parts = [];
      if (data.licensing?.entra_wait?.message) parts.push(data.licensing.entra_wait.message);
      if (assigned) parts.push(`${assigned} licensed`);
      if (failed) parts.push(`${failed} failed`);
      if (attempts > 1) parts.push(`${attempts} attempts`);
      setActivityPhase("license", failed ? "warn" : "done", parts.join(" · ") || "Complete");
      await refreshJobsList();
      await openJob(data.job_id || selectedJobId);
    } catch (err) {
      setActivityPhase("license", "error", String(err));
      appendActivityLog(String(err), { level: "error" });
      throw err;
    }
  }, { loadingLabel: "Assigning licenses…" });
}

/**
 * Reload the job list from the first page with the current filters.
 *
 * `keepLoaded` re-reads as many jobs as are already on screen (for Refresh and
 * the running poll, so "Load more" is not undone under the operator); without
 * it the list starts again at one page, which is what a filter change wants.
 */
export async function refreshJobsList({ keepLoaded = false } = {}) {
  const limit = keepLoaded
    ? Math.min(5000, Math.max(JOB_LIST_PAGE, allJobs.length))
    : JOB_LIST_PAGE;
  const seq = ++listRequestSeq;
  const [data, stats] = await Promise.all([
    fetchJobHistory(limit, 0, jobListFilters()),
    fetchJobStats().catch(() => null),
  ]);
  // A slower, older request (typing in the search box) must not overwrite a
  // newer answer.
  if (seq !== listRequestSeq) return;
  serverStats = stats;
  allJobs = data.jobs || [];
  matchedJobs = Number(data.matched ?? allJobs.length);
  retainedJobs = Number(data.total ?? allJobs.length);
  rememberJobs(allJobs);
  fillTypeFilter();
  renderJobList();
  scheduleRunningPoll();
}

async function loadMoreJobs() {
  const seq = listRequestSeq;
  const data = await fetchJobHistory(JOB_LIST_PAGE, allJobs.length, jobListFilters());
  if (seq !== listRequestSeq) return;
  const seen = new Set(allJobs.map((job) => job.job_id));
  const fresh = (data.jobs || []).filter((job) => !seen.has(job.job_id));
  allJobs = allJobs.concat(fresh);
  matchedJobs = Number(data.matched ?? matchedJobs);
  retainedJobs = Number(data.total ?? retainedJobs);
  rememberJobs(fresh);
  renderJobList();
}

function reloadJobList() {
  refreshJobsList().catch((err) => showToast(String(err), "error"));
}

export async function openJobInJobsWorkspace(jobId) {
  setWorkspace("jobs");
  await refreshJobsList();
  await openJob(jobId);
}

export function wireJobsDashboard() {
  // The job list is the workspace, and the report is the drawer over it. No
  // source pane: the filters are a toolbar above the shell, because a job list
  // narrowed by four controls does not need a column of its own to hold them.
  //
  // The drawer is wider than the other inspectors. A report sheet is a table of
  // rows plus a summary strip, and compare puts two runs side by side in it —
  // neither reads at the 320px an account record is happy with.
  jobsShell = initShell({
    name: "jobs",
    containerId: "jobs-shell",
    inspectorId: "jobs-report-panel",
    inspectorDividerId: "jobs-report-divider",
    inspectorCloseId: "jobs-report-close",
    minInspectorPx: 420,
    maxInspectorPx: 1100,
  });

  // Closing the drawer is "I am done with this job", so it clears the selection
  // — otherwise the list would keep a row highlighted with nothing open.
  jobsShell?.onInspectorClose(() => {
    if (compareMode) setCompareMode(false);
    else closeJobDetail();
  });

  $("jobs-refresh-btn")?.addEventListener("click", () => {
    refreshJobsList({ keepLoaded: true }).catch((err) => showToast(String(err), "error"));
  });
  // The filters are applied by the server now, so changing one is a fetch of
  // the first page rather than a re-render of everything already downloaded.
  ["jobs-filter-type", "jobs-filter-mode", "jobs-show-previews", "jobs-show-syncs"].forEach((id) => {
    $(id)?.addEventListener("change", reloadJobList);
  });
  $("jobs-filter-q")?.addEventListener("input", () => {
    clearTimeout(rowFilterTimer);
    rowFilterTimer = setTimeout(reloadJobList, 300);
  });
  // A tag in the report sheet fills in the row filter it corresponds to and
  // re-queries. Both filters are server-side here, so this is a reload rather
  // than a re-render — see sheetCellHtml for which key drives which box.
  wireTagFilters($("jobs-sheet"), (value, kind) => {
    toggleTextFilter(kind === "status" ? $("jobs-row-status") : $("jobs-row-q"), value);
    pageOffset = 0;
    selectedKeys = new Set();
    loadRows().catch((err) => showToast(String(err), "error"));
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
  $("jobs-export-index-btn")?.addEventListener("click", () => {
    window.location.href = jobsIndexExportUrl({
      runType: $("jobs-filter-type")?.value || "",
      mode: $("jobs-filter-mode")?.value || "",
      q: ($("jobs-filter-q")?.value || "").trim(),
    });
  });
  $("jobs-compare-btn")?.addEventListener("click", () => setCompareMode(!compareMode));
  $("jobs-compare-exit-btn")?.addEventListener("click", () => setCompareMode(false));
  $("jobs-reset-cols-btn")?.addEventListener("click", () => resetColumnPrefs());
  $("jobs-delete-job-btn")?.addEventListener("click", (event) => {
    withLoading(event.currentTarget, () => deleteSelectedJob())
      .catch((err) => showToast(String(err), "error"));
  });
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
  bindAction("jobs-action-cloud-restore-dry-btn", () => runCloudRestoreFromJobs(true));
  bindAction("jobs-action-cloud-restore-btn", () => runCloudRestoreFromJobs(false));
  bindAction("jobs-action-ad-restore-dry-btn", () => runAdRecycleRestoreFromJobs(true));
  bindAction("jobs-action-ad-restore-btn", () => runAdRecycleRestoreFromJobs(false));
  bindAction("jobs-action-cloud-delete-dry-btn", () => runCloudDeleteFromJobs(true));
  bindAction("jobs-action-cloud-delete-btn", () => runCloudDeleteFromJobs(false));
  bindAction("jobs-action-cloud-enable-dry-btn", () => runCloudEnableFromJobs(true));
  bindAction("jobs-action-cloud-enable-btn", () => runCloudEnableFromJobs(false));
  bindAction("jobs-action-alias-fix-dry-btn", () => runAliasFixFromJobs(true));
  bindAction("jobs-action-alias-fix-btn", () => runAliasFixFromJobs(false));
  bindAction("jobs-action-ad-disable-dry-btn", () => runAdDisableFromJobs(true));
  bindAction("jobs-action-ad-disable-btn", () => runAdDisableFromJobs(false));
  registerRestoreOuSelect($("jobs-action-enable-ou"));
  bindAction("jobs-action-verify-migration-btn", () => verifyMigrationFromJobs());
  bindAction("jobs-action-fix-pilot-aliases-btn", () => fixPilotAliasesFromJobs());
  bindAction("jobs-action-ad-enable-dry-btn", () => runAdEnableFromJobs(true));
  bindAction("jobs-action-ad-enable-btn", () => runAdEnableFromJobs(false));
  bindAction("jobs-action-ad-delete-dry-btn", () => runAdDeleteFromJobs(true));
  bindAction("jobs-action-ad-delete-btn", () => runAdDeleteFromJobs(false));
  wireSsoAddressMode({
    selectId: "jobs-action-sso-mode",
    addressWrapId: "jobs-action-sso-address-wrap",
  });
  bindAction("jobs-action-sso-dry-btn", () => runSsoDispatchFromJobs(true));
  bindAction("jobs-action-sso-send-btn", () => runSsoDispatchFromJobs(false));
  bindAction("jobs-action-banner-dry-btn", () => runBannerPostFromJobs(true));
  bindAction("jobs-action-banner-btn", () => runBannerPostFromJobs(false));
  bindAction("jobs-action-assign-licenses-btn", (btn) => assignLicensesFromJobs(btn));
  // Asked once: whether Banner is reachable is a property of the install.
  loadBannerStatus();
}

export function onJobsWorkspaceShown() {
  refreshJobsList()
    .then(async () => {
      const saved = sessionStorage.getItem("jobs.selectedJobId") || selectedJobId;
      // The saved job may be older than the first page, so ask for it directly
      // rather than requiring it to be in the loaded list; a deleted one just
      // stays closed.
      if (saved) {
        await openJob(saved).catch(() => sessionStorage.removeItem("jobs.selectedJobId"));
      }
    })
    .catch((err) => showToast(String(err), "error"));
}
