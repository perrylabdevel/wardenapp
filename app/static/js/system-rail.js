/**
 * The System rail — global state that is always on screen.
 *
 * Two things an operator needs constantly used to live in two different
 * workspaces: **Restart server** was buried in Settings, and **Refresh
 * snapshot** was inside the Users workspace's Duplicate-campus-IDs panel, which
 * is hidden by default. The snapshot is not a Users concept — `snapshot_service`
 * calls it "one dated view of both directories" and the audit, the directory
 * grid and the duplicates table all read the same one. A control for a global
 * resource does not belong in one leaf view.
 *
 * So both live here instead, pinned to the bottom of the sidebar outside its
 * scroll region. The rail is present in every workspace and cannot be scrolled
 * away; the sidebar resizer clamps at 160px, so it stays visible at any width.
 *
 * The rail also owns the *only* global snapshot refresh. Screens that used to
 * trigger one themselves now subscribe to `onSnapshotRefreshed` and re-render
 * when the rail says the snapshot changed underneath them.
 */

import {
  applyServerUpdate,
  fetchJobStats,
  fetchServerStatus,
  fetchSnapshotStatus,
  fetchUpdateStatus,
  readBootId,
  refreshSnapshot,
  restartServer,
  waitForServerRestart,
} from "./api.js";
import {
  appendActivityLog,
  resetActivityPane,
  setActivityPhase,
  showToast,
  withLoading,
} from "./ui.js";
import { formatRelativeAge } from "./format.js";
import { CONFIRMED, confirmAction } from "./confirm-dialog.js";

const $ = (id) => document.getElementById(id);

/** Older than this and the chip warns rather than just reporting. */
const STALE_AFTER_SECONDS = 60 * 60;

/** Screens that render snapshot-derived data and must re-read after a refresh. */
const subscribers = new Set();

let lastSnapshot = null;

/**
 * Register a screen to re-render when the shared snapshot is replaced.
 * Returns an unsubscribe function.
 */
export function onSnapshotRefreshed(handler) {
  subscribers.add(handler);
  return () => subscribers.delete(handler);
}

/** The snapshot every screen is currently reading, or null before the first load. */
export function currentSnapshot() {
  return lastSnapshot;
}

// ---------------------------------------------------------------- snapshot

function renderSnapshotChip(snapshot) {
  const meta = $("rail-snapshot-meta");
  const led = $("rail-snapshot-led");
  const detail = $("rail-snapshot-detail");
  if (!meta) return;

  if (!snapshot) {
    meta.textContent = "none yet";
    if (detail) detail.textContent = "Refresh to read AD and M365.";
    led?.classList.remove("led-ok", "led-warn");
    led?.classList.add("led-idle");
    return;
  }

  const age = formatRelativeAge(snapshot.age_seconds);
  const stale = Number(snapshot.age_seconds || 0) >= STALE_AFTER_SECONDS;
  meta.textContent = age;

  if (detail) {
    detail.textContent = snapshot.has_cloud
      ? `AD + M365 · ${Number(snapshot.ad_count || 0).toLocaleString()} accounts`
      : `AD only — ${snapshot.sources?.m365?.error || "no M365 data"}`;
  }

  led?.classList.remove("led-ok", "led-warn", "led-idle");
  // Missing M365 is the louder problem; a merely old snapshot is still honest.
  led?.classList.add(!snapshot.has_cloud || stale ? "led-warn" : "led-ok");
}

/** Read the stored snapshot's age without re-fetching either directory. */
export async function refreshSnapshotChip() {
  try {
    const data = await fetchSnapshotStatus();
    lastSnapshot = data.snapshot || null;
  } catch {
    // A chip that cannot read its own status says nothing rather than lying.
    lastSnapshot = null;
  }
  renderSnapshotChip(lastSnapshot);
  return lastSnapshot;
}

/** Let a screen that just re-fetched publish the snapshot it received. */
export function publishSnapshot(snapshot) {
  if (!snapshot) return;
  lastSnapshot = snapshot;
  renderSnapshotChip(snapshot);
}

/**
 * Re-fetch both directories and replace the snapshot every screen reads.
 *
 * This is the expensive one, and it is now the only place that triggers it —
 * which is why it reports through the Activity pane instead of spinning a
 * button somewhere off screen.
 */
export async function refreshGlobalSnapshot({ searchBase = "" } = {}) {
  resetActivityPane("Refresh snapshot", [
    { id: "fetch", label: "Reading Active Directory and M365" },
  ]);
  setActivityPhase("fetch", "active", "Both directories, one timestamp");
  try {
    const data = await refreshSnapshot({ searchBase });
    const snapshot = data.snapshot || null;
    lastSnapshot = snapshot;
    renderSnapshotChip(snapshot);

    const summary = snapshot?.has_cloud
      ? `${Number(snapshot.ad_count || 0).toLocaleString()} AD · ${Number(snapshot.cloud_count || 0).toLocaleString()} M365`
      : "AD only — M365 unavailable";
    setActivityPhase("fetch", "done", summary);
    appendActivityLog(`Snapshot replaced — ${summary}`, { level: "success" });

    for (const handler of subscribers) {
      try {
        await handler(snapshot);
      } catch (err) {
        // One screen failing to re-render must not make the refresh look failed.
        appendActivityLog(`A screen could not re-read the snapshot: ${err.message || err}`, {
          level: "warn",
        });
      }
    }
    return snapshot;
  } catch (err) {
    const message = String(err.message || err);
    setActivityPhase("fetch", "error", message);
    appendActivityLog(`Snapshot refresh failed — ${message}`, { level: "error" });
    throw err;
  }
}

// ------------------------------------------------------------------ server

export function formatServerStatusText(status) {
  if (!status) return "Server status unavailable.";
  const host = status.host || "127.0.0.1";
  const port = status.port || 8080;
  const listenerPid = status.listener_pid;
  const processPid = status.process_pid;
  if (status.running) {
    const pidBits = [];
    if (listenerPid) pidBits.push(`listener PID ${listenerPid}`);
    if (processPid && processPid !== listenerPid) pidBits.push(`this request PID ${processPid}`);
    const pidText = pidBits.length ? ` (${pidBits.join(", ")})` : "";
    return `Running on ${host}:${port}${pidText}`;
  }
  return `Not detected on ${host}:${port}`;
}

function renderServerChip(status, error = "") {
  const meta = $("rail-server-meta");
  const led = $("rail-server-led");
  if (!meta) return;

  led?.classList.remove("led-ok", "led-warn", "led-idle");
  if (error) {
    meta.textContent = "unreachable";
    led?.classList.add("led-warn");
    return;
  }
  const pid = status?.listener_pid || status?.process_pid;
  meta.textContent = status?.running ? (pid ? `#${pid}` : "running") : "not detected";
  led?.classList.add(status?.running ? "led-ok" : "led-warn");
}

/**
 * Read server status into both the rail chip and the Settings paragraph.
 *
 * Settings keeps its copy on purpose — it explains *why* a restart exists. The
 * rail is the shortcut, not a replacement for the explanation.
 */
export async function refreshServerStatus() {
  const settingsText = $("server-status-text");
  try {
    const status = await fetchServerStatus();
    if (settingsText) settingsText.textContent = formatServerStatusText(status);
    renderServerChip(status);
    return status;
  } catch (err) {
    const message = `Could not read server status: ${err.message || err}`;
    if (settingsText) settingsText.textContent = message;
    renderServerChip(null, message);
    return null;
  }
}

/**
 * Jobs running on the server right now, as a sentence for a consent dialog.
 *
 * Background work is threads in the server process, so a restart stops it
 * part-way. The server refuses a restart or update while jobs run unless the
 * request says `force`; this is how the operator gets to decide with the facts
 * in front of them. A failed read returns nothing and sends no `force`, so the
 * server's own check still stands.
 */
async function runningJobsWarning() {
  try {
    const stats = await fetchJobStats();
    const running = stats?.running || [];
    if (!running.length) return { running: [], note: "" };
    return {
      running,
      note:
        `${running.length} job(s) are running right now (${running.map((id) => id.slice(0, 8)).join(", ")}). `
        + "They will stop part-way and be marked interrupted; rows they finished are kept. "
        + "Waiting for them is safer.",
    };
  } catch {
    return { running: [], note: "" };
  }
}

export async function handleServerRestart(button) {
  const busy = await runningJobsWarning();
  const choice = await confirmAction({
    title: "Restart the Warden server",
    tier: "high",
    intent: "The running process is replaced so the latest code and config.yaml are loaded.",
    notes: [
      ...(busy.note ? [busy.note] : ["No jobs are running."]),
      "Every signed-in operator, including you, is signed out — sessions live in the process being replaced.",
    ],
    phrase: "RESTART",
    confirmLabel: "Restart server",
  });
  if (choice !== CONFIRMED) {
    return;
  }
  await withLoading(
    button,
    async () => {
      // Read the current process id first: after the restart there is no session
      // left to ask with, so this is the only baseline available.
      let previousBootId = "";
      try {
        previousBootId = await readBootId();
      } catch {
        // Non-fatal — waitForServerRestart falls back to "went away and came back".
      }
      await restartServer({ confirm: "RESTART", force: busy.running.length > 0 });
      showToast("Server is restarting…", "info");
      await waitForServerRestart(previousBootId);
      // Reloading lands on the login page when the session went with the old
      // process, which is the honest outcome rather than an error.
      window.location.reload();
    },
    { loadingLabel: "Restarting…" },
  );
}

/**
 * Pull the latest code and restart into it.
 *
 * Deploying from the browser is a convenience, never the supported path. The
 * PowerShell script on the host does the same work with better failure output,
 * can install prerequisites, and — the part that matters — still works when
 * this button is exactly what is broken. So this refuses in every situation it
 * is not confident about and names the script instead of guessing.
 */
export async function handleServerUpdate(button) {
  let status;
  try {
    status = await fetchUpdateStatus();
  } catch (err) {
    showToast(`Could not check for updates: ${err.message || err}`, "error");
    return;
  }

  if (status.blocked_reason) {
    showToast(status.blocked_reason, "error");
    return;
  }
  if (!status.behind) {
    showToast(`Already up to date (${status.current_sha}).`, "info");
    return;
  }

  // Show what is actually coming. "Update the server" with no list is a request
  // to trust a remote branch sight unseen, which is the one thing this dialog
  // exists to prevent.
  const notes = [
    `${status.behind} commit(s) from ${status.upstream}:`,
    ...status.incoming.slice(0, 8).map((line) => `  ${line}`),
  ];
  if (status.incoming.length > 8) {
    notes.push(`  …and ${status.incoming.length - 8} more`);
  }
  if (status.dirty_files.length) {
    notes.push(
      `Locally modified and will be stashed then reapplied: ${status.dirty_files.join(", ")}.`,
    );
  }
  if (status.config_changed && status.dirty_files.some((f) => f.includes("config.yaml"))) {
    notes.push(
      "This update also changes config.yaml, which you have edited — the reapply "
      + "may conflict. Your version stays recoverable from the git stash on the host.",
    );
  }
  notes.push("Every signed-in operator, including you, is signed out by the restart.");
  const busy = await runningJobsWarning();
  if (busy.note) notes.unshift(busy.note);

  const choice = await confirmAction({
    title: "Update Warden and restart",
    tier: "high",
    intent: `Replaces the running code with ${status.upstream} at ${status.target_sha}.`,
    notes,
    phrase: "UPDATE",
    confirmLabel: "Update and restart",
  });
  if (choice !== CONFIRMED) return;

  await withLoading(
    button,
    async () => {
      let previousBootId = "";
      try {
        previousBootId = await readBootId();
      } catch {
        // Non-fatal — waitForServerRestart falls back to "went away and came back".
      }
      const result = await applyServerUpdate({ confirm: "UPDATE", force: busy.running.length > 0 });
      if (!result.updated) {
        showToast(result.detail || "Already up to date.", "info");
        return;
      }
      if (result.stash_conflict) {
        // Not a failure, but the operator has to know before the page reloads
        // and the message is gone.
        showToast(result.detail, "warning");
      }
      showToast(`Updated to ${result.current_sha} — restarting…`, "info");
      await waitForServerRestart(previousBootId);
      window.location.reload();
    },
    { loadingLabel: "Updating…" },
  );
}

// -------------------------------------------------------------------- wiring

export function initSystemRail() {
  $("rail-snapshot-refresh")?.addEventListener("click", (event) => {
    withLoading(event.currentTarget, () => refreshGlobalSnapshot(), {
      loadingLabel: "Refreshing…",
    }).catch((err) => showToast(String(err.message || err), "error"));
  });

  $("rail-server-update")?.addEventListener("click", (event) => {
    handleServerUpdate(event.currentTarget).catch((err) => (
      showToast(String(err.message || err), "error")
    ));
  });

  $("rail-server-restart")?.addEventListener("click", (event) => {
    handleServerRestart(event.currentTarget).catch((err) => (
      showToast(String(err.message || err), "error")
    ));
  });

  // Both reads are cheap and neither blocks the rest of startup.
  refreshSnapshotChip().catch(() => {});
  refreshServerStatus().catch(() => {});
}
