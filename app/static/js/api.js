/**
 * API layer — keep fetch calls here for easy swap to React Query / tRPC in Option B.
 */

import { confirmHeaders } from "./security.js";

function gatewayErrorMessage(status) {
  if (status === 502 || status === 503 || status === 504) {
    return `Warden unreachable or timed out (${status}). The server may still be working — check Jobs or try again shortly.`;
  }
  return "";
}

async function parseJson(response) {
  const raw = await response.text();
  let data;
  try {
    data = raw ? JSON.parse(raw) : {};
  } catch {
    const trimmed = raw.trim();
    const isHtml = trimmed.startsWith("<") && /<!DOCTYPE|<html/i.test(trimmed);
    const gateway = !response.ok ? gatewayErrorMessage(response.status) : "";
    const message = gateway
      || (isHtml ? `Warden unreachable (${response.status}).` : trimmed)
      || `Request failed (${response.status})`;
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

export async function restartServer({ confirm = "", force = false } = {}) {
  const response = await fetch(`/api/server/restart${force ? "?force=true" : ""}`, {
    method: "POST",
    headers: confirmHeaders(confirm),
  });
  return parseJson(response);
}

export async function fetchUpdateStatus() {
  const response = await fetch("/api/server/update", { cache: "no-store" });
  return parseJson(response);
}

export async function applyServerUpdate({ confirm = "", force = false } = {}) {
  const response = await fetch(`/api/server/update${force ? "?force=true" : ""}`, {
    method: "POST",
    headers: confirmHeaders(confirm),
  });
  return parseJson(response);
}

export async function readBootId() {
  const response = await fetch("/api/livez", { cache: "no-store" });
  const data = await parseJson(response);
  return String(data.boot_id || "");
}

/**
 * Wait until a different process is answering.
 *
 * Polls /api/livez, not /api/health: sessions live in process memory, so a
 * restart signs the operator out and every authenticated endpoint answers 401
 * from then on. Polling one of those meant a successful restart looked
 * identical to a server that never came back — the request the caller made was
 * carried out, and the UI reported failure for two minutes.
 */
export async function waitForServerRestart(previousBootId, { timeoutMs = 120_000, intervalMs = 500 } = {}) {
  const target = String(previousBootId || "");
  const started = Date.now();
  let sawDown = false;
  while (Date.now() - started < timeoutMs) {
    try {
      const bootId = await readBootId();
      // An empty previous id means we never got a baseline; then the only
      // honest signal is that the server went away and came back.
      if (bootId && (target ? bootId !== target : sawDown)) {
        return { boot_id: bootId };
      }
    } catch {
      // Expected: the old process is going away and the new one is not yet
      // listening. Also covers the socket being refused outright.
      sawDown = true;
    }
    await new Promise((resolve) => { setTimeout(resolve, intervalMs); });
  }
  throw new Error("Server did not come back within the timeout.");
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

export async function triggerAdSync(policyType, { waitForCompletion = false, recordJob = true } = {}) {
  const params = new URLSearchParams({ policy_type: policyType });
  if (waitForCompletion) params.set("wait_for_completion", "true");
  if (!recordJob) params.set("record_job", "false");
  const response = await fetch(`/api/ad/sync?${params.toString()}`, { method: "POST" });
  return parseJson(response);
}

const SYNC_BUSY_RE = /already in progress|sync cycle.*already|synchronization.*already|cannot start a new synchronization/i;

export function isAdSyncBusyMessage(message) {
  return SYNC_BUSY_RE.test(String(message || ""));
}

//: A refusal that waiting cannot clear — the hop to the sync host never opened.
//:
//: Clock skew, an authentication refusal, an unreachable name: none of these
//: resolve themselves in ten seconds, and `adsync.wait_max_attempts` is 0, so
//: retrying one meant retrying it forever while the explanation the server took
//: trouble to compose scrolled past once per attempt.
const SYNC_UNREACHABLE_RE =
  /0x8009032[4-9]|0x8009030e|0x80090311|time and\/or date difference|winrm cannot (process|complete)|access is denied|cannot find the computer|psremotingtransportexception/i;

export function isAdSyncUnreachableMessage(message) {
  return SYNC_UNREACHABLE_RE.test(String(message || ""));
}

/** Like triggerAdSync but returns a result object instead of throwing on busy sync. */
export async function startAdSync(policyType, { waitForCompletion = false, recordJob = true } = {}) {
  try {
    return await triggerAdSync(policyType, { waitForCompletion, recordJob });
  } catch (err) {
    const message = String(err?.message || err);
    if (isAdSyncBusyMessage(message)) {
      return {
        status: "already_running",
        message: "A synchronization cycle is already in progress. Waiting for it to finish.",
        detail: message,
      };
    }
    return { status: "failed", message };
  }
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

export async function runImport({
  plannedRows,
  sourceFiles,
  dryRun,
  runAdsync,
  assignLicense = true,
  // Tri-state on purpose, matching the server: null leaves the decision to the
  // operator's configured default, true and false are both explicit answers.
  postBanner = null,
  // The pilot setting the rows were previewed under; the server re-checks
  // MIGRATE and pilot creates against it. Undefined leaves the config default.
  studentIdentityPilot = undefined,
  // Return the job id at once and run on the server; pair with followImportJob.
  background = false,
}) {
  const response = await fetch("/api/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      planned_rows: plannedRows,
      source_files: sourceFiles,
      dry_run: dryRun,
      run_adsync: runAdsync,
      assign_license: assignLicense,
      post_banner: postBanner,
      student_identity_pilot: studentIdentityPilot ?? null,
      background,
    }),
  });
  return parseJson(response);
}

/**
 * Follow a background import until the server says it is over.
 *
 * Polls the job's metadata (no rows) and reports PROGRESS_DONE / TOTAL, then
 * reads the finished job once, in the shape `runImport` used to return. A run
 * the server marks failed or interrupted is an error naming how far it got —
 * the rows it did finish are in the job either way.
 *
 * A dropped poll is retried rather than fatal: the run does not depend on this
 * tab, and a restart of the proxy or a blip on the VPN should not read as the
 * import failing. After `maxMissedPolls` in a row it gives up *watching* and
 * says so, pointing at Jobs, where the run can still be followed.
 */
export async function followImportJob(jobId, { onProgress, pollMs = 2000, maxMissedPolls = 30 } = {}) {
  let missed = 0;
  for (;;) {
    let meta;
    try {
      meta = await fetchJob(jobId, { includeRows: false });
      missed = 0;
    } catch (err) {
      missed += 1;
      if (missed >= maxMissedPolls) {
        throw new Error(
          `Lost contact with the server while job ${jobId} was running (${err.message || err}). `
          + "The import may still be running — follow it in Jobs.",
        );
      }
      await sleep(pollMs);
      continue;
    }
    const summary = meta.summary || {};
    const status = String(summary.PROGRESS_STATUS || "");
    if (status === "running") {
      onProgress?.({
        done: Number(summary.PROGRESS_DONE || 0),
        total: Number(summary.PROGRESS_TOTAL || 0),
        summary,
      });
      await sleep(pollMs);
      continue;
    }
    const job = await fetchJob(jobId);
    if (status === "failed" || status === "interrupted") {
      const issue = (job.issues || []).slice(-1)[0];
      const error = new Error(issue?.message || `Import ${status}.`);
      error.job = job;
      throw error;
    }
    return job;
  }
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

export async function remediateCloud({ actions, dryRun, confirm = "" }) {
  const response = await fetch("/api/ad/remediate/cloud", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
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

export async function fetchJobHistory(
  limit = 50,
  offset = 0,
  { runType = "", mode = "", q = "", excludeRunTypes = [] } = {},
) {
  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  if (runType) params.set("run_type", runType);
  if (mode) params.set("mode", mode);
  if (q) params.set("q", q);
  if (excludeRunTypes.length) params.set("exclude_run_types", excludeRunTypes.join(","));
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

export async function deleteJob(jobId, { confirm = "" } = {}) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
    headers: confirmHeaders(confirm),
  });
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

/**
 * One licence pass over an import job's created accounts.
 *
 * Runs on the server and is followed here: the pass waits for Entra to see
 * the accounts and makes several Graph calls per account, so a large import's
 * pass outlasted the reverse proxy when it was one request. Resolves to the
 * job with its finished `licensing`, the shape the request used to return. A
 * second call while a pass is running attaches to it rather than starting
 * another, so retrying after a dropped connection is safe.
 */
export async function assignJobLicenses(jobId, {
  syncCompleted = false,
  syncWait = null,
  onProgress,
  pollMs = 3000,
  maxMissedPolls = 30,
} = {}) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/assign-licenses`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      sync_completed: syncCompleted,
      sync_wait: syncWait,
      background: true,
    }),
  });
  let current = await parseJson(response);
  let missed = 0;
  const startedAt = Date.now();
  while (String(current.licensing?.status || "") === "running") {
    onProgress?.({
      elapsed: Math.round((Date.now() - startedAt) / 1000),
      message: current.licensing?.message || "",
    });
    await sleep(pollMs);
    try {
      current = await fetchJob(jobId, { includeRows: false });
      missed = 0;
    } catch (err) {
      missed += 1;
      if (missed >= maxMissedPolls) {
        throw new Error(
          `Lost contact with the server during license assignment for job ${jobId} `
          + `(${err.message || err}). It may still be running — check the job in Jobs.`,
        );
      }
    }
  }
  if (String(current.licensing?.status || "") === "interrupted") {
    throw new Error(current.licensing.message || "License assignment was interrupted.");
  }
  // The finished job, rows included, as the synchronous request returned it.
  const finished = await fetchJob(jobId);
  return { ...finished, licensing: finished.licensing || current.licensing };
}

/** Record a staged import's sync outcome on its job.
 *
 * The staged flow drives the sync from here so it can show progress, so the
 * server never saw the result and `job.adsync` stayed null on every staged
 * import. Best-effort: a report field is not worth failing an import over, and
 * the accounts are already created by the time this runs.
 */
export async function recordJobAdsync(jobId, { syncStart, syncWait, attempts, totalWaitedSeconds } = {}) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/adsync`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      status: syncStart?.status || "",
      policy_type: syncStart?.policy_type || "",
      target_host: syncStart?.target_host || "",
      message: syncStart?.message || "",
      attempts: attempts || 0,
      total_waited_seconds: totalWaitedSeconds || 0,
      wait_status: syncWait?.status || "",
      wait_message: syncWait?.message || "",
      last_successful_sync: syncWait?.last_successful_sync || "",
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
  return new Promise((resolve) => { setTimeout(resolve, ms); });
}

/** Client-side AD Connect wait with periodic status ticks for the import progress UI. */
export async function waitForAdSyncCycle(baselineSnapshot, {
  onTick,
  timeoutSeconds,
  pollSeconds,
  assumeInProgress = false,
} = {}) {
  const timeout = timeoutSeconds ?? 600;
  const poll = pollSeconds ?? 10;
  const started = Date.now();
  const deadline = timeout > 0 ? started + timeout * 1000 : Number.POSITIVE_INFINITY;
  const base = baselineSnapshot || {};
  let baselineNext = String(base.next_sync_utc || "").trim();
  let baselineLast = String(base.last_success || "").trim();
  if (baselineLast.includes("0001")) baselineLast = "";
  let sawInProgress = Boolean(base.in_progress) || assumeInProgress;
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
    message: timeout > 0
      ? `Timed out after ${timeout}s waiting for AD Connect sync (${lastLabel})`
      : `AD Connect sync wait ended (${lastLabel})`,
    last_successful_sync: baselineLast || baselineNext,
    waited_seconds: elapsed,
    progress: lastLabel,
  };
}

/** Keep triggering/waiting on AD Connect until a cycle completes (retries on busy/timeout). */
export async function runSyncUntilComplete({
  baselineSnapshot,
  timeoutSeconds,
  pollSeconds,
  maxAttempts = 0,
  onProgress,
} = {}) {
  let snapshot = baselineSnapshot || {};
  let attempt = 0;
  let totalWaited = 0;
  let syncStart = null;
  const poll = pollSeconds ?? 10;

  while (!maxAttempts || attempt < maxAttempts) {
    attempt += 1;
    onProgress?.({
      attempt,
      phase: "trigger",
      message: attempt === 1 ? "Starting AD Connect sync…" : `Retrying sync (attempt ${attempt})…`,
    });

    syncStart = await startAdSync("delta", { waitForCompletion: false, recordJob: false });
    if (syncStart.status === "failed" && isAdSyncUnreachableMessage(syncStart.message)) {
      // Fail on the first attempt with the server's explanation intact. A
      // clock-skew or authentication refusal is a thing to go and fix, and
      // burying it under "Retrying sync (attempt 41)" is how it stayed unfixed.
      throw new Error(syncStart.message || "Could not reach the AD Connect sync host.");
    }
    if (syncStart.status === "failed") {
      onProgress?.({
        attempt,
        phase: "retry",
        message: syncStart.message || "Could not start sync — retrying…",
      });
      await sleep(poll * 1000);
      try {
        snapshot = adSyncSchedulerSnapshot(await fetchAdSyncStatus());
      } catch {
        /* keep prior snapshot */
      }
      continue;
    }

    const syncBusy = syncStart.status === "already_running" || snapshot.in_progress;
    onProgress?.({
      attempt,
      phase: "wait",
      message: syncBusy
        ? "Sync already running — waiting for current cycle…"
        : "Sync started — waiting for cycle to finish…",
    });

    const wait = await waitForAdSyncCycle(snapshot, {
      timeoutSeconds,
      pollSeconds: poll,
      assumeInProgress: syncBusy,
      onTick: ({ elapsed, progress }) => {
        onProgress?.({ attempt, phase: "wait", elapsed, progress });
      },
    });
    totalWaited += wait.waited_seconds || 0;

    if (wait.status === "completed") {
      return {
        syncStart,
        syncWait: wait,
        attempts: attempt,
        total_waited_seconds: totalWaited,
      };
    }

    onProgress?.({
      attempt,
      phase: "retry",
      message: `${wait.message} — retrying`,
    });
    try {
      snapshot = adSyncSchedulerSnapshot(await fetchAdSyncStatus());
    } catch {
      /* keep prior snapshot */
    }
    await sleep(poll * 1000);
  }

  throw new Error(`AD Connect sync did not complete after ${attempt} attempt(s).`);
}

/** Retry license assignment until Entra is ready and licenses are applied. */
export async function assignJobLicensesUntilComplete(jobId, {
  syncWait,
  pollSeconds = 15,
  maxAttempts = 0,
  // Passes in a row that end "failed, retriable" with no fewer accounts
  // pending. The failed branch had no progress check at all, so with
  // maxAttempts 0 (the default) an account AD Connect never carries — one in
  // a filtered OU — was retried every 15 seconds for as long as the tab stayed
  // open. About five minutes of nothing changing is an answer.
  maxStalledAttempts = 20,
  onProgress,
} = {}) {
  let attempt = 0;
  const poll = pollSeconds ?? 15;
  let lastPending = Infinity;
  let stalled = 0;

  while (!maxAttempts || attempt < maxAttempts) {
    attempt += 1;
    onProgress?.({
      attempt,
      message: attempt === 1
        ? "Waiting for users in Entra, then assigning licenses…"
        : `Retrying license assignment (attempt ${attempt})…`,
    });

    const result = await assignJobLicenses(jobId, {
      syncCompleted: syncWait?.status === "completed",
      syncWait,
      onProgress: ({ elapsed }) => onProgress?.({
        attempt,
        message: `License pass ${attempt} running on the server — ${elapsed}s`,
      }),
    });
    const lic = result.licensing || {};
    const pending = Number(lic.entra_wait?.pending?.length ?? 0);
    const retriable = lic.entra_wait?.status === "timeout"
      || /entra|sync|not found|replicat/i.test(String(lic.message || ""));
    // A pass that licensed some accounts and left others waiting on AD Connect
    // is progress, not an outcome — and the server licenses whoever is visible
    // now, so coming back for the stragglers re-reads the rest as
    // ALREADY_ASSIGNED. Retry only while the queue is still shrinking: an
    // account that never arrives would otherwise be waited on forever, since
    // licensing.assign_max_attempts is 0 (unbounded) by default.
    const progressing = pending > 0 && pending < lastPending;
    stalled = pending < lastPending ? 0 : stalled + 1;
    lastPending = pending;

    if (lic.status === "failed" && retriable && stalled < maxStalledAttempts) {
      onProgress?.({
        attempt,
        message: lic.message || "Accounts not visible in Entra yet — retrying…",
      });
      await sleep(poll * 1000);
      continue;
    }
    if (lic.status === "partial" && progressing) {
      onProgress?.({
        attempt,
        message: lic.message || `${pending} account(s) still arriving in Entra — retrying…`,
      });
      await sleep(poll * 1000);
      continue;
    }
    if (lic.status === "completed" || lic.status === "partial" || lic.status === "skipped") {
      return { ...result, licensingAttempts: attempt };
    }

    throw new Error(lic.message || "License assignment failed");
  }

  throw new Error(`License assignment did not complete after ${attempt} attempt(s).`);
}

/**
 * The URL that downloads the filtered directory as CSV.
 *
 * A URL rather than a fetch: the browser has to navigate to it for the
 * `Content-Disposition` attachment to become a saved file, which is the same
 * idiom `jobsIndexExportUrl` uses. Takes the browse filters and none of the
 * paging — the file is every match, not the page on screen.
 */
export function directoryExportUrl({
  q = "",
  status = "all",
  userType = "all",
  ou = "",
  staleDays = null,
  missing = "",
  ids = "",
  // "" is the grid's own columns; "student"/"staff" is the importer's layout.
  layout = "",
  sort = "display_name",
  order = "asc",
  includeNonPerson = false,
  includeExcludedOus = false,
} = {}) {
  const params = new URLSearchParams({ status, user_type: userType, sort, order });
  if (q) params.set("q", q);
  if (ids) params.set("ids", ids);
  if (ou) params.set("ou", ou);
  if (staleDays) params.set("stale_days", String(staleDays));
  if (missing) params.set("missing", missing);
  if (layout) params.set("layout", layout);
  if (includeNonPerson) params.set("include_non_person", "true");
  if (includeExcludedOus) params.set("include_excluded_ous", "true");
  return `/api/ad/users/directory/export?${params.toString()}`;
}

export async function fetchAdDirectory({
  q = "",
  status = "all",
  userType = "all",
  ou = "",
  staleDays = null,
  missing = "",
  ids = "",
  sort = "display_name",
  order = "asc",
  offset = 0,
  limit = 100,
  includeNonPerson = false,
  includeExcludedOus = false,
  refresh = false,
} = {}) {
  const params = new URLSearchParams({
    status,
    user_type: userType,
    sort,
    order,
    offset: String(offset),
    limit: String(limit),
  });
  if (q) params.set("q", q);
  if (ids) params.set("ids", ids);
  if (ou) params.set("ou", ou);
  if (staleDays !== null && staleDays !== "") params.set("stale_days", String(staleDays));
  if (missing) params.set("missing", missing);
  if (includeNonPerson) params.set("include_non_person", "true");
  if (includeExcludedOus) params.set("include_excluded_ous", "true");
  if (refresh) params.set("refresh", "true");
  const response = await fetch(`/api/ad/users/directory?${params.toString()}`);
  return parseJson(response);
}

export async function enableCloudAccounts({ actions = [], dryRun = true } = {}) {
  const response = await fetch("/api/ad/users/enable-cloud", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ actions, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function enableAdAccounts({ accounts = [], targetOu = "", dryRun = true } = {}) {
  const response = await fetch("/api/ad/users/enable", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ accounts, target_ou: targetOu, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function deleteAdAccounts({ accounts = [], dryRun = true, confirm = "" } = {}) {
  const response = await fetch("/api/ad/users/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({ accounts, dry_run: dryRun }),
  });
  return parseJson(response);
}

/**
 * Email the student SSO handout to a selection of accounts.
 *
 * `accounts` carries whatever the calling screen already holds — a DN from the
 * directory, a job row's `finaid` — and the server re-reads AD for the rest, so
 * a caller never has to assemble a complete record. The typed phrase goes with
 * the dry run too: the route is confirmation-gated for both, because "rehearse"
 * and "mail 400 students" differ by one checkbox here.
 */
export async function sendSsoDocument({
  accounts = [],
  addressMode = "campus",
  toAddress = "",
  newAccount = false,
  note = "",
  attachPdf = true,
  dryRun = true,
  confirm = "SEND",
} = {}) {
  const response = await fetch("/api/notifications/sso-document", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({
      accounts,
      address_mode: addressMode,
      to_address: toAddress,
      new_account: newAccount,
      note,
      attach_pdf: attachPdf,
      dry_run: dryRun,
    }),
  });
  return parseJson(response);
}

export async function fetchSnapshotStatus() {
  const response = await fetch("/api/snapshot");
  return parseJson(response);
}

export async function refreshSnapshot({ searchBase = "" } = {}) {
  const response = await fetch("/api/snapshot/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ search_base: searchBase }),
  });
  return parseJson(response);
}

export async function fetchDuplicateCampusIds({ refresh = false } = {}) {
  const params = new URLSearchParams();
  if (refresh) params.set("refresh", "true");
  const response = await fetch(`/api/ad/users/duplicate-ids?${params.toString()}`);
  return parseJson(response);
}

export async function bulkHealAdUserProxies({ distinguishedNames = [], dryRun = true, runAdsync = false } = {}) {
  const response = await fetch("/api/ad/users/bulk-heal-proxies", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders() },
    body: JSON.stringify({
      distinguished_names: distinguishedNames,
      dry_run: dryRun,
      run_adsync: runAdsync,
    }),
  });
  return parseJson(response);
}

export async function searchAdUsers(query) {
  const params = new URLSearchParams({ q: query });
  const response = await fetch(`/api/ad/users/search?${params.toString()}`);
  return parseJson(response);
}

/**
 * Look a person up in the snapshot — no LDAP bind, no Graph call.
 *
 * Returns `snapshot: null` when there is nothing stored, which is a real answer
 * rather than an error: the caller decides whether to fall back to the live
 * search above. It never refreshes, because a keystroke must not be able to
 * trigger a fetch of both directories.
 */
export async function findDirectoryUsers(query, { limit = 8, includeExcludedOus = false } = {}) {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  if (includeExcludedOus) params.set("include_excluded_ous", "true");
  const response = await fetch(`/api/directory/find?${params.toString()}`);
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

/**
 * Reset one account's password.
 *
 * `newPassword` is only read in `custom` mode, travels on this one request, and
 * comes back in nothing: the response is an ordinary job record, and the job's
 * row says which mode ran rather than what was set.
 */
export async function resetAdUserPassword({
  distinguishedName,
  mode = "formula",
  newPassword = "",
  forceChange = false,
  dryRun = true,
  confirm = "RESET",
} = {}) {
  const response = await fetch("/api/ad/users/reset-password", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      mode,
      new_password: newPassword,
      force_change: forceChange,
      dry_run: dryRun,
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

/**
 * Move a Directory selection to @students.mvsu.edu as one job.
 *
 * The typed phrase goes with the dry run too — the route is confirmation-gated
 * for both, like the SSO dispatch — so the rehearsal and the write name the
 * same action.
 */
export async function migrateStudentPilotBatch({
  distinguishedNames = [],
  dryRun = true,
  runAdsync = false,
  requireNotice = true,
  confirm = "MIGRATE",
} = {}) {
  const response = await fetch("/api/ad/users/migrate-student-pilot/batch", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({
      distinguished_names: distinguishedNames,
      dry_run: dryRun,
      run_adsync: runAdsync,
      require_notice: requireNotice,
    }),
  });
  return parseJson(response);
}

/** Email each selected student the address they will move to. */
export async function sendPilotMigrationNotice({
  distinguishedNames = [],
  effectiveDate = "",
  note = "",
  dryRun = true,
  confirm = "SEND",
} = {}) {
  const response = await fetch("/api/notifications/pilot-migration-notice", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({
      distinguished_names: distinguishedNames,
      effective_date: effectiveDate,
      note,
      dry_run: dryRun,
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

export async function getAuthPhone({ distinguishedName = "", cloudId = "" } = {}) {
  const params = new URLSearchParams();
  if (cloudId) params.set("cloud_id", cloudId);
  else if (distinguishedName) params.set("distinguished_name", distinguishedName);
  const response = await fetch(`/api/ad/users/auth-phone?${params.toString()}`);
  return parseJson(response);
}

export async function setAuthPhone({
  distinguishedName = "",
  cloudId = "",
  phoneNumber,
  phoneType = "mobile",
  dryRun,
  acknowledgeRisk = false,
}) {
  const response = await fetch("/api/ad/users/auth-phone", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      cloud_id: cloudId,
      phone_number: phoneNumber,
      phone_type: phoneType,
      dry_run: dryRun,
      acknowledge_risk: acknowledgeRisk,
    }),
  });
  return parseJson(response);
}

export async function fetchLicensingSkus() {
  const response = await fetch("/api/licensing/skus");
  return parseJson(response);
}

export async function previewLicenseRoster({ sku, file = null, rosterText = "" }) {
  const form = new FormData();
  if (file) form.append("file", file);
  form.append("roster_text", rosterText);
  const response = await fetch(`/api/licensing/roster/preview?sku=${encodeURIComponent(sku)}`, {
    method: "POST",
    body: form,
  });
  return parseJson(response);
}

export async function assignRosterLicenses({
  rows,
  sku,
  dryRun,
  replaceConflicting = false,
  confirmation = "",
}) {
  const response = await fetch("/api/licensing/assign", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirmation) },
    body: JSON.stringify({
      rows,
      sku,
      dry_run: dryRun,
      replace_conflicting: replaceConflicting,
    }),
  });
  return parseJson(response);
}

export async function moveLicenseGroups({ rows, dryRun, confirmation = "" }) {
  const response = await fetch("/api/licensing/group-move", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirmation) },
    body: JSON.stringify({ rows, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function fetchSyncHealActions() {
  const response = await fetch("/api/ad/sync/heal-actions");
  return parseJson(response);
}

export async function scanSyncHealth({ refresh = false } = {}) {
  const response = await fetch(`/api/ad/sync/health?refresh=${refresh ? "true" : "false"}`, {
    method: "POST",
  });
  return parseJson(response);
}

export async function healSyncErrors({ action, rows = [], dryRun, confirmation = "" }) {
  const response = await fetch("/api/ad/sync/heal", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirmation) },
    body: JSON.stringify({ action, rows, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function diagnoseSync({ distinguishedName = "" }) {
  const response = await fetch("/api/ad/users/diagnose-sync", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ distinguished_name: distinguishedName }),
  });
  return parseJson(response);
}

export async function linkSyncAnchor({ distinguishedName = "", cloudId = "", dryRun }) {
  const response = await fetch("/api/ad/users/link-sync-anchor", {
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

/**
 * Whether this install can post student IDs to Banner, and how it is aimed.
 * The account card hides the whole panel when this says `unconfigured`, so an
 * install without Banner access is not offered a button that cannot work.
 */
/**
 * Fill extensionAttribute9 from Banner for the given accounts.
 *
 * Only ever writes an attribute AD has empty — a differing value comes back as
 * a CONFLICT row and is left alone.
 */
export async function fillUcidFromBanner({ distinguishedNames = [], dryRun = true }) {
  const response = await fetch("/api/ad/users/fill-ucid", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ distinguished_names: distinguishedNames, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function fetchBannerEmailStatus() {
  const response = await fetch("/api/banner/student-email/status");
  return parseJson(response);
}

export async function postBannerStudentEmail({ studentId, emailAddress, dryRun }) {
  const response = await fetch("/api/banner/student-email", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      student_id: studentId,
      email_address: emailAddress,
      dry_run: dryRun,
    }),
  });
  return parseJson(response);
}

/**
 * Which of a job's rows describe a student identity that reached AD.
 *
 * Asked of the server rather than worked out from `status` in the browser: the
 * rule spans status, run type and whether the row is a student at all, and a
 * second copy of it here would drift from the one behind the roster CSV.
 */
export async function fetchJobBannerCandidates(jobId) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/banner-candidates`);
  return parseJson(response);
}

/**
 * Post a batch of student email rows to Banner.
 *
 * The typed phrase goes with the dry run too, exactly as it does for the SSO
 * handout: the route is confirmation-gated for both, and here "rehearse" and
 * "write 50 rows into the system of record" differ by one boolean.
 */
export async function postBannerStudentEmailBatch({
  rows = [],
  dryRun = true,
  confirm = "CONFIRM",
  // The job report the rows came from; a live post records Banner's answers
  // on it (a pilot migration report then shows what is still pending).
  sourceJobId = "",
}) {
  const response = await fetch("/api/banner/student-email/batch", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({ rows, dry_run: dryRun, source_job_id: sourceJobId || null }),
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

export async function removeDeletedObject({ objectId, dryRun, confirm = "" }) {
  const response = await fetch("/api/ad/users/remove-deleted-object", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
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

/**
 * Create one account.
 *
 * `password` overrides the generated `{ID}@{Initials}` when the operator typed
 * one. It travels on this request and comes back in nothing — the response is
 * an ordinary job record, and `PlannedUser.to_dict()` omits the value.
 */
export async function createAdUser({ plannedRow, dryRun, runAdsync, assignLicense, password = "" }) {
  const response = await fetch("/api/ad/users/create", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      planned_row: plannedRow,
      dry_run: dryRun,
      run_adsync: runAdsync,
      assign_license: assignLicense,
      password,
    }),
  });
  return parseJson(response);
}

/** Check a live pilot migration job's accounts in Entra; returns the updated job. */
/** Add the new onmicrosoft alias to migrated mailboxes Verify flagged — add-only, rows chosen server-side. */
export async function fixPilotAliases(jobId, { dryRun = true } = {}) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/fix-pilot-aliases`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function verifyPilotMigration(jobId) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/verify-pilot-migration`, {
    method: "POST",
  });
  return parseJson(response);
}
