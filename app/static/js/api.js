/**
 * API layer — keep fetch calls here for easy swap to React Query / tRPC in Option B.
 */

async function parseJson(response) {
  const raw = await response.text();
  let data;
  try {
    data = raw ? JSON.parse(raw) : {};
  } catch {
    const message = raw.trim() || `Request failed (${response.status})`;
    throw new Error(response.ok ? `Invalid JSON response: ${message}` : message);
  }
  if (!response.ok) {
    const detail =
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail || data, null, 2);
    throw new Error(detail);
  }
  return data;
}

export async function fetchConfig() {
  const response = await fetch("/api/config");
  return parseJson(response);
}

export async function fetchServerStatus() {
  const response = await fetch("/api/server/status");
  return parseJson(response);
}

export async function restartServer() {
  const response = await fetch("/api/server/restart", { method: "POST" });
  return parseJson(response);
}

export async function waitForServerRestart(previousStartedAt, { timeoutMs = 120_000, intervalMs = 500 } = {}) {
  const target = Number(previousStartedAt) || 0;
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      if (response.ok) {
        const data = await parseJson(response);
        if (Number(data.started_at) > target) {
          return data;
        }
      }
    } catch {
      // Server is down while the restart supervisor stops the old process.
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  throw new Error("Server did not come back with a new process within the timeout.");
}

export async function fetchConfigSettings() {
  const response = await fetch("/api/config/settings");
  return parseJson(response);
}

export async function saveConfigSettings(updates) {
  const response = await fetch("/api/config/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ updates }),
  });
  return parseJson(response);
}

export async function testConnection() {
  const response = await fetch("/api/ad/test-connection");
  return parseJson(response);
}

export async function discoverOus() {
  const response = await fetch("/api/ad/discover");
  return parseJson(response);
}

export async function fetchAdSyncStatus() {
  const response = await fetch("/api/ad/sync/status");
  return parseJson(response);
}

export async function triggerAdSync(policyType, { waitForCompletion = false } = {}) {
  const params = new URLSearchParams({ policy_type: policyType });
  if (waitForCompletion) params.set("wait_for_completion", "true");
  const response = await fetch(`/api/ad/sync?${params.toString()}`, { method: "POST" });
  return parseJson(response);
}

export async function previewImport({ files, userType, suffixStrategy, targetOu, batchMode, studentIdentityPilot }) {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  const params = new URLSearchParams({
    user_type: userType,
    suffix_strategy: suffixStrategy,
  });
  if (targetOu) {
    params.set("target_ou", targetOu);
  }
  if (batchMode) {
    params.set("batch_mode", batchMode);
  }
  if (studentIdentityPilot !== undefined && studentIdentityPilot !== null) {
    params.set("student_identity_pilot", studentIdentityPilot ? "true" : "false");
  }
  const response = await fetch(`/api/preview?${params.toString()}`, {
    method: "POST",
    body: formData,
  });
  return parseJson(response);
}

export async function previewPasteList({
  namesText,
  userType,
  suffixStrategy,
  targetOu,
  studentIdentityPilot = true,
}) {
  const response = await fetch("/api/preview/paste-list", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      names_text: namesText,
      user_type: userType,
      suffix_strategy: suffixStrategy,
      target_ou: targetOu || "",
      student_identity_pilot: studentIdentityPilot,
    }),
  });
  return parseJson(response);
}

export async function migrateStudentPilot({ distinguishedName, dryRun = true }) {
  const response = await fetch("/api/ad/users/migrate-student-pilot", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      dry_run: dryRun,
    }),
  });
  return parseJson(response);
}

export async function runImport({ plannedRows, sourceFiles, dryRun, runAdsync, assignLicense = true }) {
  const response = await fetch("/api/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      planned_rows: plannedRows,
      source_files: sourceFiles,
      dry_run: dryRun,
      run_adsync: runAdsync,
      assign_license: assignLicense,
    }),
  });
  return parseJson(response);
}

export async function compareCsvToAd({ files, searchBase, userType, refresh = false }) {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  const params = new URLSearchParams({ user_type: userType || "student" });
  if (searchBase) params.set("search_base", searchBase);
  if (refresh) params.set("refresh", "true");
  const response = await fetch(`/api/ad/compare?${params.toString()}`, {
    method: "POST",
    body: formData,
  });
  return parseJson(response);
}

export async function runNameLookup({ namesText, searchBase, useScanCache = true }) {
  const response = await fetch("/api/ad/name-lookup", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      names_text: namesText,
      search_base: searchBase || "",
      use_scan_cache: useScanCache,
    }),
  });
  return parseJson(response);
}

export async function runRemediation({ actions, dryRun, targetOu }) {
  const response = await fetch("/api/ad/remediate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      actions,
      dry_run: dryRun,
      target_ou: targetOu || "",
    }),
  });
  return parseJson(response);
}

export async function remediateCloud({ actions, dryRun }) {
  const response = await fetch("/api/ad/remediate/cloud", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ actions, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function runCloudAliasAudit({ refresh = false } = {}) {
  const params = new URLSearchParams();
  if (refresh) params.set("refresh", "true");
  const query = params.toString();
  const response = await fetch(`/api/ad/audit/cloud-alias${query ? `?${query}` : ""}`, { method: "POST" });
  return parseJson(response);
}

export async function runCloudAudit({ staleDays, refresh = false } = {}) {
  const params = new URLSearchParams();
  if (staleDays) params.set("stale_days", String(staleDays));
  if (refresh) params.set("refresh", "true");
  const query = params.toString();
  const response = await fetch(`/api/ad/audit/cloud${query ? `?${query}` : ""}`, { method: "POST" });
  return parseJson(response);
}

export async function remediateCloudAlias({ rows, dryRun }) {
  const response = await fetch("/api/ad/remediate/cloud-alias", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rows, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function runAdAudit({ searchBase, staleDays, refresh = false }) {
  const params = new URLSearchParams();
  if (searchBase) params.set("search_base", searchBase);
  if (staleDays) params.set("stale_days", String(staleDays));
  if (refresh) params.set("refresh", "true");
  const query = params.toString();
  const response = await fetch(`/api/ad/audit${query ? `?${query}` : ""}`, { method: "POST" });
  return parseJson(response);
}

export async function fetchJobHistory(limit = 50, offset = 0) {
  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  const response = await fetch(`/api/jobs?${params}`);
  return parseJson(response);
}

export async function fetchJobStats() {
  const response = await fetch("/api/jobs/stats");
  return parseJson(response);
}

export function jobsIndexExportUrl({ runType = "", mode = "", q = "" } = {}) {
  const params = new URLSearchParams();
  if (runType) params.set("run_type", runType);
  if (mode) params.set("mode", mode);
  if (q) params.set("q", q);
  const query = params.toString();
  return `/api/jobs/export${query ? `?${query}` : ""}`;
}

export async function deleteJob(jobId) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
  return parseJson(response);
}

export async function fetchJob(jobId, { includeRows = true } = {}) {
  const params = new URLSearchParams();
  if (!includeRows) params.set("include_rows", "false");
  const query = params.toString();
  const response = await fetch(
    `/api/jobs/${encodeURIComponent(jobId)}${query ? `?${query}` : ""}`,
  );
  return parseJson(response);
}

export async function fetchJobRows(jobId, {
  offset = 0,
  limit = 100,
  status = "",
  q = "",
  sort = "",
  order = "asc",
} = {}) {
  const params = new URLSearchParams({
    offset: String(offset),
    limit: String(limit),
    order,
  });
  if (status) params.set("status", status);
  if (q) params.set("q", q);
  if (sort) params.set("sort", sort);
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/rows?${params}`);
  return parseJson(response);
}

export function jobExportUrl(jobId, { status = "", q = "", sort = "", order = "asc" } = {}) {
  const params = new URLSearchParams({ order });
  if (status) params.set("status", status);
  if (q) params.set("q", q);
  if (sort) params.set("sort", sort);
  return `/api/jobs/${encodeURIComponent(jobId)}/export?${params}`;
}

export async function assignJobLicenses(jobId, { syncCompleted = false, syncWait = null } = {}) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/assign-licenses`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      sync_completed: syncCompleted,
      sync_wait: syncWait,
    }),
  });
  return parseJson(response);
}

export function parseAdSyncScheduler(status) {
  const raw = status?.scheduler;
  if (!raw) return {};
  if (typeof raw === "object") return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return {};
  }
}

export function adSyncSchedulerSnapshot(status) {
  const sched = parseAdSyncScheduler(status);
  let lastSuccess = String(sched.LastSuccessfulSyncCycleStartTime || "").trim();
  if (lastSuccess.includes("0001")) lastSuccess = "";
  return {
    in_progress: String(sched.SyncCycleInProgress || "").toLowerCase() === "true",
    next_sync_utc: String(sched.NextSyncCycleStartTimeInUTC || "").trim(),
    last_success: lastSuccess,
  };
}

function schedulerProgressLabel(snap) {
  if (snap.in_progress) return "sync cycle in progress";
  if (snap.next_sync_utc) return `next cycle ${snap.next_sync_utc}`;
  if (snap.last_success) return `last success ${snap.last_success}`;
  return "unknown";
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Client-side AD Connect wait with periodic status ticks for the import progress UI. */
export async function waitForAdSyncCycle(baselineSnapshot, { onTick, timeoutSeconds, pollSeconds } = {}) {
  const timeout = timeoutSeconds ?? 600;
  const poll = pollSeconds ?? 10;
  const started = Date.now();
  const deadline = started + timeout * 1000;
  const base = baselineSnapshot || {};
  let baselineNext = String(base.next_sync_utc || "").trim();
  let baselineLast = String(base.last_success || "").trim();
  if (baselineLast.includes("0001")) baselineLast = "";
  let sawInProgress = Boolean(base.in_progress);
  let lastLabel = "unknown";

  while (Date.now() < deadline) {
    const status = await fetchAdSyncStatus();
    const snap = adSyncSchedulerSnapshot(status);
    lastLabel = schedulerProgressLabel(snap);

    if (!baselineNext && snap.next_sync_utc) baselineNext = snap.next_sync_utc;
    if (!baselineLast && snap.last_success) baselineLast = snap.last_success;
    if (snap.in_progress) sawInProgress = true;

    const elapsed = Math.round((Date.now() - started) / 100) / 10;
    onTick?.({ elapsed, progress: lastLabel, snap });

    if (sawInProgress && !snap.in_progress) {
      return {
        status: "completed",
        message: "AD Connect sync cycle finished",
        last_successful_sync: snap.last_success || snap.next_sync_utc,
        waited_seconds: elapsed,
        progress: lastLabel,
      };
    }

    if (
      baselineNext
      && snap.next_sync_utc
      && snap.next_sync_utc !== baselineNext
      && !snap.in_progress
    ) {
      return {
        status: "completed",
        message: `AD Connect sync cycle finished (next cycle ${snap.next_sync_utc})`,
        last_successful_sync: snap.next_sync_utc,
        waited_seconds: elapsed,
        progress: lastLabel,
      };
    }

    if (baselineLast && snap.last_success && snap.last_success !== baselineLast) {
      return {
        status: "completed",
        message: `AD sync cycle completed at ${snap.last_success}`,
        last_successful_sync: snap.last_success,
        waited_seconds: elapsed,
        progress: lastLabel,
      };
    }

    await sleep(poll * 1000);
  }

  const elapsed = Math.round((Date.now() - started) / 10) / 100;
  return {
    status: "timeout",
    message: `Timed out after ${timeout}s waiting for AD Connect sync (${lastLabel})`,
    last_successful_sync: baselineLast || baselineNext,
    waited_seconds: elapsed,
    progress: lastLabel,
  };
}

export async function searchAdUsers(query) {
  const params = new URLSearchParams({ q: query });
  const response = await fetch(`/api/ad/users/search?${params.toString()}`);
  return parseJson(response);
}

export async function fetchAdUserDetail({ dn = "", cloudId = "" } = {}) {
  const params = new URLSearchParams();
  if (cloudId) params.set("cloud_id", cloudId);
  else if (dn) params.set("dn", dn);
  const response = await fetch(`/api/ad/users/detail?${params.toString()}`);
  return parseJson(response);
}

export async function editAdUser({ distinguishedName, updates, dryRun }) {
  const response = await fetch("/api/ad/users/edit", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      updates,
      dry_run: dryRun,
    }),
  });
  return parseJson(response);
}

export async function healAdUserProxies({ distinguishedName, dryRun, keepAliases, runAdsync }) {
  const response = await fetch("/api/ad/users/heal-proxies", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      dry_run: dryRun,
      keep_aliases: keepAliases,
      run_adsync: runAdsync,
    }),
  });
  return parseJson(response);
}

export async function renameAdUser({
  distinguishedName,
  givenName,
  surname,
  dryRun,
  healProxies,
  keepAliases,
  runAdsync,
}) {
  const response = await fetch("/api/ad/users/rename", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      given_name: givenName,
      surname: surname,
      dry_run: dryRun,
      heal_proxies: healProxies,
      keep_aliases: keepAliases,
      run_adsync: runAdsync,
    }),
  });
  return parseJson(response);
}

export async function migrateStudentPilot({ distinguishedName, dryRun, runAdsync = false }) {
  const response = await fetch("/api/ad/users/migrate-student-pilot", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      dry_run: dryRun,
      run_adsync: runAdsync,
    }),
  });
  return parseJson(response);
}

export async function cloudCheckAdUser({ distinguishedName = "", cloudId = "" } = {}) {
  const response = await fetch("/api/ad/users/cloud-check", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ distinguished_name: distinguishedName, cloud_id: cloudId }),
  });
  return parseJson(response);
}

export async function fixCloudAlias({ distinguishedName = "", cloudId = "", dryRun }) {
  const response = await fetch("/api/ad/users/fix-cloud-alias", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      cloud_id: cloudId,
      dry_run: dryRun,
    }),
  });
  return parseJson(response);
}

export async function removeDeletedObject({ objectId, dryRun }) {
  const response = await fetch("/api/ad/users/remove-deleted-object", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ object_id: objectId, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function fetchCreateTemplate({ dn = "", cloudId = "" } = {}) {
  const params = new URLSearchParams();
  if (dn) params.set("dn", dn);
  if (cloudId) params.set("cloud_id", cloudId);
  const query = params.toString();
  const response = await fetch(`/api/ad/users/create-template${query ? `?${query}` : ""}`);
  return parseJson(response);
}

export async function planAdUserCreate(payload) {
  const response = await fetch("/api/ad/users/plan-create", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_type: payload.userType,
      given_name: payload.givenName,
      surname: payload.surname,
      student_id: payload.studentId,
      ucid: payload.ucid || "",
      mail_override: payload.mailOverride || "",
    }),
  });
  return parseJson(response);
}

export async function createAdUser({ plannedRow, dryRun, runAdsync, assignLicense }) {
  const response = await fetch("/api/ad/users/create", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      planned_row: plannedRow,
      dry_run: dryRun,
      run_adsync: runAdsync,
      assign_license: assignLicense,
    }),
  });
  return parseJson(response);
}
