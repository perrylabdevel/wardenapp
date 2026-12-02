/**
 * UI helpers — toasts, loading states, rendering.
 * Option B: these become React components (Toast, StatusPill, ResultsTable, etc.).
 */

import { deleteAdAccounts, runRemediation } from "./api.js";
import { CONFIRMED, confirmAction } from "./confirm-dialog.js";
import { escapeHtml } from "./format.js";
import {
  renderColumnMenu,
  renderGridCells,
  renderGridHead,
} from "./grid.js";
import { initShell } from "./shell.js";
import { mountSyncRemediation } from "./sync-remediation.js";
import {
  filterIsActive,
  tagHtml,
  toggleSelectFilter,
  toggleTextFilter,
  wireTagFilters,
} from "./tags.js";

// Set from the server config summary. Every Delete affordance reads it to decide
// whether deletion is offered at all; the API enforces the same gate regardless
// of what the UI renders.
let remediationConfig = { allow_account_delete: false };

// Set from /api/auth/me. null means "we never got an answer" — the identity call
// is informational chrome and is allowed to fail, and a failed lookup must not
// masquerade as "you lack the permission".
let operatorPermissions = null;

// Set from the same config summary. Mailing the SSO handout has the same shape
// of gate as deleting an account — a config switch plus a permission — because
// it has the same shape of hazard: it cannot be taken back once it has run.
let notificationConfig = { sso_document: { enabled: false, from_address: "" } };

// Set from the same config summary. Whether this install lets its admins run
// destructive actions without the consent dialog stopping to show them what the
// action names. Off unless config.yaml says otherwise.
let confirmationConfig = { suppress_for_admins: false };

const AD_DELETE = "ad.delete";
const NOTIFICATION_SEND = "notification.send";
// The permission that decides who "the admin" is for the suppression toggle.
// Chosen because it is the permission that could turn the toggle *on* in the
// first place: whoever may rewrite config.yaml for everyone is exactly the
// person who may decide the dialog is not for them. Any other choice would let
// an account opt out of a guard rail it could not have set.
const SETTINGS_MANAGE = "settings.manage";
// The permission that turns a plan into a change. It gates no endpoint of its
// own — the API checks it where a request asks for dry_run: false — so nothing
// here is the enforcement. It is the courtesy: a person who clicks a live
// button and gets a 403 learns less than one who sees it greyed with why.
const WRITE_EXECUTE = "write.execute";

export function configureRemediation(config) {
  remediationConfig = config?.remediation || { allow_account_delete: false };
}

export function configureNotifications(config) {
  notificationConfig = config?.notifications || { sso_document: { enabled: false } };
}

export function configureConfirmations(config) {
  confirmationConfig = config?.confirmations || { suppress_for_admins: false };
}

/**
 * Whether this operator's consent dialogs are turned off.
 *
 * Two gates, both required, and they are different kinds of thing on purpose.
 * The config switch is the *install's* decision and lives in config.yaml behind
 * `settings.manage`; the permission is *this account's* standing. So an admin at
 * an install that has not turned it on still gets the dialog, and an operator at
 * an install that has still gets it too. Only the person who could have written
 * the switch is the person it applies to.
 *
 * Note what it does not touch. The dialog is the UI half of every one of these
 * controls and never the whole of it: the API still refuses a destructive route
 * without the typed-confirmation header, still checks the route's permission,
 * and still refuses `dry_run: false` without `write.execute`. Suppression skips
 * a reading step for someone who has decided they no longer need it — it cannot
 * reach anything the server enforces.
 *
 * `operatorPermissions === null` means `/api/auth/me` never answered — with
 * sign-in disabled for local development that is every request. `hasPermission`
 * reads it as "allowed", which is right for the gates it was written for, and
 * wrong here: a failed identity lookup must not be the thing that takes the
 * dialogs away. So this asks for the permission explicitly.
 */
export function confirmationsSuppressed() {
  if (!confirmationConfig?.suppress_for_admins) return false;
  return operatorPermissions !== null && operatorPermissions.has(SETTINGS_MANAGE);
}

/** The Help Desk mailbox a dispatch would send from, for the UI to name. */
export function ssoSendFromAddress() {
  return notificationConfig?.sso_document?.from_address || "";
}

/**
 * Why sending the SSO handout is unavailable, or "" when it is on offer.
 *
 * Only the live send is gated on the config switch. A dry run writes nothing
 * and mails nobody, so it stays available while the switch is off — that is
 * how an operator finds out what a batch *would* do before asking for the
 * grant that lets it happen.
 */
export function ssoSendBlockedReason() {
  if (!notificationConfig?.sso_document?.enabled) {
    return "Sending SSO documents is off — turn on Settings → SSO document email "
      + "(notifications.sso_document.enabled). It needs the Graph Mail.Send grant first.";
  }
  if (!hasPermission(NOTIFICATION_SEND)) {
    return "Emailing SSO documents needs the notification.send permission (Warden.Operator).";
  }
  return "";
}

/**
 * Paint a gated control: disabled, dimmed, and carrying its reason on hover.
 *
 * The one painter. Five gates used to end in the identical four lines and only
 * the computation of `reason` differed, which is the half worth reading — so
 * the copies said nothing and drifted anyway: `applySsoSendGate` arrived with
 * the SSO feature, written by copying a neighbour, a month after the last
 * cleanup collapsed the other three (W4-9 in docs/CLEANUP-PLAN.md).
 *
 * An empty `reason` means the control is on offer, and it is repainted rather
 * than left alone, so a gate that clears puts the button back.
 *
 * Never hides. A missing control is a mystery; a disabled one with a tooltip
 * is an answer.
 */
export function paintGate(button, reason, enabledTitle = "") {
  if (!button) return;
  const blocked = Boolean(reason);
  button.disabled = blocked;
  button.classList.toggle("opacity-50", blocked);
  button.classList.toggle("cursor-not-allowed", blocked);
  button.title = reason || enabledTitle || "";
}

/** Why sending the address change notice is unavailable, or "" when on offer. */
export function pilotNoticeSendBlockedReason() {
  if (!notificationConfig?.pilot_migration_notice?.enabled) {
    return "Sending address change notices is off — turn on Settings → Student address change "
      + "notice (notifications.pilot_migration_notice.enabled).";
  }
  if (!hasPermission(NOTIFICATION_SEND)) {
    return "Emailing address change notices needs the notification.send permission (Warden.Operator).";
  }
  return "";
}

/** The live "Send address notice" control, painted by its own two gates. */
export function applyPilotNoticeSendGate(button, enabledTitle) {
  if (!button) return;
  paintGate(button, pilotNoticeSendBlockedReason() || commitBlockedReason(), enabledTitle);
}

/** Show a live Send control in whatever state the gates leave it.
 *
 * Always a commit: unlike Delete and Enable there is no dry-run sibling calling
 * this, because a dispatch preview goes through `applyPermissionGate` instead.
 */
export function applySsoSendGate(button, enabledTitle) {
  if (!button) return;
  button.classList.remove("hidden");
  paintGate(button, ssoSendBlockedReason() || commitBlockedReason(), enabledTitle);
}

/**
 * Remember what the signed-in operator may do. With sign-in disabled the server
 * hands back every permission, so this needs no special case for local dev.
 */
export function configureIdentity(identity) {
  const permissions = identity?.permissions;
  operatorPermissions = Array.isArray(permissions) ? new Set(permissions) : null;
  applyCommitGates();
  window.dispatchEvent(new CustomEvent("warden:identity-configured", { detail: identity }));
}

/**
 * Every control whose click writes to Active Directory, Entra or an inbox.
 *
 * All of them are static markup in index.html, and most have a `-dry-btn`
 * sibling that stays available — which is the shape of the Observer role: the
 * rehearsal is never the thing being withheld.
 *
 * Listing them here rather than gating each at its own wire-up is deliberate.
 * A little over half already had a permission gate on their render path and
 * pass `commits: true` there; the rest had none, and adding twelve scattered
 * calls would have made "is every live button gated?" a question nobody could
 * answer without reading twelve files. Missing from this list is the failure
 * mode, so the list is one thing to read.
 *
 * Excluded on purpose: restart, settings save, job delete, licence assignment
 * and the exports. Those write too, but they have no dry run to fall back to,
 * so an Observer is kept out of them by not holding their permission at all —
 * `COMMITTING_ROUTES` in app/security/permissions.py is that half of the rule.
 */
const COMMIT_BUTTON_IDS = [
  "import-btn",
  "jobs-action-ad-delete-btn",
  "jobs-action-ad-disable-btn",
  "jobs-action-ad-enable-btn",
  "jobs-action-ad-restore-btn",
  "jobs-action-banner-btn",
  "jobs-action-alias-fix-btn",
  "jobs-action-cloud-delete-btn",
  "jobs-action-cloud-enable-btn",
  "jobs-action-cloud-restore-btn",
  "jobs-action-sso-send-btn",
  "ue-auth-phone-btn",
  "ue-banner-btn",
  "ue-cloud-fix-btn",
  "ue-cloud-link-btn",
  "ue-create-live-btn",
  "ue-delete-btn",
  "ue-dir-banner-btn",
  "ue-dir-delete-btn",
  "ue-dir-disable-btn",
  "ue-dir-enable-btn",
  "ue-dir-heal-btn",
  "ue-dir-pilot-migrate-btn",
  "ue-dir-pilot-notice-send-btn",
  "ue-dir-ucid-btn",
  "ue-dir-sso-send-btn",
  "ue-disable-btn",
  "ue-dup-delete-btn",
  "ue-dup-retire-btn",
  "ue-edit-btn",
  "ue-enable-btn",
  "ue-heal-btn",
  "ue-password-btn",
  "ue-pilot-migrate-btn",
  "ue-rename-btn",
  "ue-sso-send-btn",
];

export { COMMIT_BUTTON_IDS };

/**
 * Lock every live control for an account that may only preview.
 *
 * Only ever *adds* a reason: a button already disabled by its own gate keeps
 * that gate's explanation, because "you need ad.delete" is more actionable than
 * "this account previews" when both are true.
 */
export function applyCommitGates() {
  const reason = commitBlockedReason();
  if (!reason) return;
  for (const id of COMMIT_BUTTON_IDS) {
    const button = document.getElementById(id);
    if (!button) continue;
    if (button.disabled && button.title) continue;
    paintGate(button, reason);
  }
}

function hasPermission(permission) {
  return operatorPermissions === null || operatorPermissions.has(permission);
}

/**
 * Whether this operator may run anything for real, or only preview it.
 *
 * Every workspace asks this, because on almost every screen the live action and
 * the dry run are the same control in two modes. An account without it — a
 * Warden.Observer, which is what a pilot user gets — keeps every preview and
 * loses every commit.
 */
export function canCommit() {
  return hasPermission(WRITE_EXECUTE);
}

/**
 * Why live mode is unavailable, or "" when it is on offer.
 *
 * Worded for someone learning the app, because that is who reads it. The role
 * exists so a person can run the real thing against the real directory and find
 * out what it does — the restriction is on the last step only, and saying
 * "training mode" rather than naming a permission they lack keeps that the
 * point. Whoever needs the permission name can hover the control and read it in
 * `applyPermissionGate`, or ask; whoever is learning does not need to be told
 * they are less trusted.
 */
export function commitBlockedReason() {
  return canCommit()
    ? ""
    : "Training mode — this account runs everything as a rehearsal and never "
      + "writes to Active Directory or Entra. The preview is real: real accounts, "
      + "real reasons. Ask for the Operator role when you want to apply changes.";
}

/**
 * The same visible-but-disabled treatment for a control that commits.
 *
 * Separate from `applyPermissionGate` because the reason is not "you need
 * write.execute" — that reads as a missing grant to chase. It is "this account
 * previews", which is the whole shape of the role and worth saying in those
 * words.
 */
export function applyCommitGate(button, enabledTitle = "") {
  paintGate(button, commitBlockedReason(), enabledTitle);
}

/**
 * Why deleting an AD account is unavailable, or "" when it is on offer.
 *
 * Two independent gates keep it off: the config switch and the admin-tier
 * permission. Both are legitimate, and the difference matters to whoever is
 * looking for the button — so say which one is in the way rather than leaving
 * an empty space where a button should be.
 */
export function accountDeleteBlockedReason() {
  if (!remediationConfig?.allow_account_delete) {
    return "Deleting AD accounts is off — set remediation.allow_account_delete: true in config.yaml. "
      + "Retire (disable + move to the DISABLED OU) is the reversible alternative.";
  }
  if (!hasPermission(AD_DELETE)) {
    return "Deleting AD accounts needs the ad.delete permission (Warden.Admin).";
  }
  return "";
}

/**
 * The same treatment for a control gated on one permission alone.
 *
 * `roleHint` names the role that carries it, because "you need user.enable" is
 * only actionable if you know who to ask for it.
 */
export function applyPermissionGate(
  button,
  permission,
  { enabledTitle = "", roleHint = "", commits = false } = {},
) {
  if (!button) return;
  // The specific permission first. Both reasons can apply at once — a Reader
  // looking at a live Enable button neither holds user.enable nor may commit —
  // and "you need user.enable" is the one that names something to go and ask
  // for. "This account previews" is the answer only when the grant is already
  // there and live mode still isn't.
  const reason = hasPermission(permission)
    ? (commits ? commitBlockedReason() : "")
    : `Needs the ${permission} permission${roleHint ? ` (${roleHint})` : ""}.`;
  paintGate(button, reason, enabledTitle);
}

/**
 * Show a Delete control in whatever state the gates leave it: enabled, or
 * visible-but-disabled with the reason on hover. A missing button is a mystery;
 * a disabled one with a tooltip is an answer.
 */
export function applyAccountDeleteGate(button, enabledTitle, { commits = false } = {}) {
  if (!button) return;
  button.classList.remove("hidden");
  paintGate(
    button,
    accountDeleteBlockedReason() || (commits ? commitBlockedReason() : ""),
    enabledTitle,
  );
}

/* Status colours moved to js/tags.js, which derives a tone from the value and
   is shared by every grid, inspector and summary strip in the app. */

const ROW_ACTIONS = ["CREATE", "MIGRATE", "SKIP", "FILL", "UPDATE", "LINK"];

function personIdLabel(userType = "student") {
  return userType === "staff" ? "Staff ID" : "Student ID";
}

// Which ID the grids are labelling. The audit header is rendered from a schema
// now, so the label has to survive a re-render rather than being written once
// onto a <th> that the next filter pass replaces.
let personIdType = "student";

function initialRowAction(row) {
  if (row.action) return row.action;
  const suggested = row.suggested_action || "CREATE";
  // Every write to an existing account is opted into, never defaulted.
  if (["UPDATE", "LINK", "FILL", "MIGRATE"].includes(suggested)) return "SKIP";
  return suggested;
}

export function updatePersonIdLabels(userType = "student") {
  const label = personIdLabel(userType);
  personIdType = userType === "staff" ? "staff" : "student";
  const searchFilter = $("search-filter");
  const resultsHeader = document.querySelector('#results-table thead th[data-col="student_id"]');
  if (resultsHeader) resultsHeader.childNodes[0]?.replaceWith(label);
  // Rendered from AUDIT_COLUMNS, so update the live cell and let the schema's
  // label function keep it right on every later render.
  const auditHeader = document.querySelector('#audit-table thead th[data-col="extension_attribute3"]');
  if (auditHeader) auditHeader.childNodes[0]?.replaceWith(label);
  if (searchFilter) {
    searchFilter.placeholder = `Search ${userType === "staff" ? "staff" : "student"} ID or name…`;
    searchFilter.setAttribute("aria-label", `Search ${label.toLowerCase()} or name`);
  }
}

export function $(id) {
  return document.getElementById(id);
}

/**
 * High-impact confirmation now lives in js/confirm-dialog.js.
 *
 * The old helper here stacked `window.confirm` on `window.prompt` — two OS
 * boxes, the second with no reference to what it was confirming. Call
 * `confirmAction` directly instead; it takes the row manifest and the diff that
 * a native dialog could never show.
 */

export function showToast(message, type = "info", durationMs = 4500) {
  const container = $("toast-container");
  const toast = document.createElement("div");
  const styles = {
    success: "feedback-success",
    error: "feedback-danger",
    info: "feedback-info",
    warning: "feedback-warning",
  };
  toast.className = `toast pointer-events-auto rounded-lg border px-4 py-2.5 text-sm shadow-lg backdrop-blur ${styles[type] || styles.info}`;
  toast.textContent = message;
  container.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("toast-visible"));
  setTimeout(() => {
    toast.classList.remove("toast-visible");
    setTimeout(() => toast.remove(), 200);
  }, durationMs);
}

export function setLoadingLabel(button, loadingLabel) {
  if (button && loadingLabel) button.textContent = loadingLabel;
}

const ACTIVITY_PHASE_META = {
  pending: { icon: "○", className: "theme-text-faint" },
  active: { icon: "◉", className: "feedback-info" },
  done: { icon: "✓", className: "feedback-success" },
  warn: { icon: "!", className: "feedback-warning" },
  error: { icon: "✗", className: "feedback-danger" },
  skipped: { icon: "—", className: "theme-text-faint" },
};

const ACTIVITY_COLLAPSE_KEY = "warden.activityCollapsed";
const ACTIVITY_IDLE_KEY = "warden.activityIdleSummary";

let activityPhaseTimer = null;
let activityAutoMinimizeTimer = null;
let activityDockObserver = null;
let activityIdleSummary = "No active task";

function readStorage(key, fallback = null) {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}

function writeStorage(key, value) {
  try {
    localStorage.setItem(key, String(value));
  } catch {
    /* ignore */
  }
}

function readActivityCollapsedPref() {
  const stored = readStorage(ACTIVITY_COLLAPSE_KEY);
  if (stored === null) return true;
  return stored === "1";
}

function writeActivityCollapsedPref(collapsed) {
  writeStorage(ACTIVITY_COLLAPSE_KEY, collapsed ? "1" : "0");
}

export function setActivityIdleSummary(message) {
  activityIdleSummary = (message || "").trim() || "No active task";
  writeStorage(ACTIVITY_IDLE_KEY, activityIdleSummary);
  syncActivityChrome();
}

function readActivityIdleSummary() {
  return readStorage(ACTIVITY_IDLE_KEY, "No active task") || "No active task";
}

export function updateActivityDockHeight() {
  const panel = $("activity-pane");
  if (!panel) return;
  const height = Math.ceil(panel.getBoundingClientRect().height);
  document.documentElement.style.setProperty("--activity-dock-height", `${height}px`);
}

function ensureActivityDockObserver() {
  const panel = $("activity-pane");
  if (!panel || activityDockObserver) return;
  activityDockObserver = new ResizeObserver(() => updateActivityDockHeight());
  activityDockObserver.observe(panel);
}

function formatActivityTime(date = new Date()) {
  return date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
}

function activityRunState() {
  const phases = [...document.querySelectorAll("#activity-pane-phases li")];
  if (!phases.length) return "idle";
  if (phases.some((row) => row.dataset.state === "active")) return "running";
  if (phases.some((row) => row.dataset.state === "pending")) return "running";
  if (phases.some((row) => row.dataset.state === "error")) return "error";
  return "complete";
}

function applyActivityCollapsed(collapsed) {
  const panel = $("activity-pane");
  const body = $("activity-pane-body");
  if (!panel) return;
  panel.classList.toggle("activity-pane-collapsed", collapsed);
  // Belt-and-suspenders: Tailwind `hidden` so collapse works even if styles.css is stale-cached.
  body?.classList.toggle("hidden", collapsed);
  writeActivityCollapsedPref(collapsed);
}

function scheduleActivityAutoMinimize(delayMs = 1200) {
  if (activityAutoMinimizeTimer) clearTimeout(activityAutoMinimizeTimer);
  activityAutoMinimizeTimer = setTimeout(() => {
    activityAutoMinimizeTimer = null;
    if (activityRunState() === "complete") minimizeActivityPane();
  }, delayMs);
}

function syncActivityChrome() {
  const panel = $("activity-pane");
  if (!panel) return;

  const state = activityRunState();
  const collapsed = panel.classList.contains("activity-pane-collapsed");
  $("activity-pane-expand")?.classList.toggle("hidden", !collapsed || state === "idle");
  $("activity-pane-minimize")?.classList.toggle("hidden", collapsed || state === "idle");
  $("activity-pane-body")?.classList.toggle("hidden", collapsed);

  const clearBtn = $("activity-pane-clear");
  const canClear = state === "complete" || state === "error";
  clearBtn?.classList.toggle("hidden", !canClear);

  const active = document.querySelector('#activity-pane-phases li[data-state="active"]');
  const errored = document.querySelector('#activity-pane-phases li[data-state="error"]');
  const focus = active || errored || [...document.querySelectorAll("#activity-pane-phases li")].at(-1);
  const label = focus?.querySelector(".activity-phase-label")?.textContent?.trim() || "";
  const detail = focus?.querySelector(".activity-phase-detail")?.textContent?.trim() || "";
  const iconMeta = state === "idle"
    ? { icon: "○", className: "text-slate-500" }
    : (ACTIVITY_PHASE_META[focus?.dataset?.state || "pending"] || ACTIVITY_PHASE_META.pending);

  const miniIcon = $("activity-mini-icon");
  if (miniIcon) {
    miniIcon.textContent = iconMeta.icon;
    miniIcon.className = `activity-mini-icon ${iconMeta.className}`;
  }
  const miniStatus = $("activity-mini-status");
  if (miniStatus) {
    if (state === "idle") miniStatus.textContent = activityIdleSummary;
    else if (state === "complete") miniStatus.textContent = detail || label || "Complete";
    else if (state === "error") miniStatus.textContent = detail || label || "Error";
    else miniStatus.textContent = [label, detail].filter(Boolean).join(" — ") || "Running…";
  }

  const logCount = $("activity-pane-log")?.children.length || 0;
  const countEl = $("activity-log-count");
  if (countEl) countEl.textContent = String(logCount);
  updateActivityDockHeight();
}

function formatAuditDateTime(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return raw;
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function parseAuditDayCount(daysValue) {
  const raw = daysValue === null || daysValue === undefined ? "" : String(daysValue).trim();
  if (raw === "") return null;
  const days = Number(raw);
  return Number.isFinite(days) && days >= 0 ? days : null;
}

function formatAuditDaysAgo(daysValue, dateValue) {
  const days = parseAuditDayCount(daysValue);
  if (days !== null) return `${days}d ago`;
  return formatAuditDateTime(dateValue);
}

function auditRowDaysSinceCreated(row) {
  const days = parseAuditDayCount(row.days_since_created);
  if (days !== null) return days;
  const raw = String(row.when_created || "").trim();
  if (!raw) return null;
  const created = new Date(raw);
  if (Number.isNaN(created.getTime())) return null;
  return Math.max(0, Math.floor((Date.now() - created.getTime()) / 86400000));
}

/** Fewest days since last AD or M365 activity; falls back to account age when no sign-in. */
function auditRowEffectiveActivityDays(row) {
  const candidates = [];
  const adDays = parseAuditDayCount(row.days_since_logon);
  const cloudDays = parseAuditDayCount(row.days_since_cloud_sign_in);
  if (adDays !== null) candidates.push(adDays);
  if (cloudDays !== null) candidates.push(cloudDays);
  if (candidates.length) return Math.min(...candidates);
  return auditRowDaysSinceCreated(row);
}

/** null = within threshold; mild | moderate | severe = past threshold. */
function auditRowStalenessLevel(row, staleDays = auditStaleThresholdDays) {
  const category = row.category || row.status || "";
  if (!category || category === "OU_SUMMARY") return null;
  const threshold = Number(staleDays);
  if (!Number.isFinite(threshold) || threshold <= 0) return null;

  const activityDays = auditRowEffectiveActivityDays(row);
  if (activityDays === null) return null;
  if (activityDays < threshold) return null;

  const ratio = activityDays / threshold;
  if (ratio >= 2) return "severe";
  if (ratio >= 1.5) return "moderate";
  return "mild";
}

const AUDIT_STALE_ROW_CLASS = {
  mild: "audit-row-stale-mild",
  moderate: "audit-row-stale-moderate",
  severe: "audit-row-stale-severe",
};

/** Shared activity pane — top of main workspace, all tabs. */
export function resetActivityPane(title, phases) {
  const panel = $("activity-pane");
  const list = $("activity-pane-phases");
  const log = $("activity-pane-log");
  const titleEl = $("activity-pane-title");
  const logDetails = $("activity-log-details");
  if (!panel || !list) return;
  stopActivityPhaseTimer();
  if (activityAutoMinimizeTimer) {
    clearTimeout(activityAutoMinimizeTimer);
    activityAutoMinimizeTimer = null;
  }
  if (titleEl) titleEl.textContent = title || "Activity";
  if (log) log.innerHTML = "";
  if (logDetails) logDetails.open = false;
  panel.classList.remove("hidden");
  applyActivityCollapsed(false);
  list.innerHTML = "";
  for (const phase of phases) {
    const li = document.createElement("li");
    li.id = `activity-phase-${phase.id}`;
    li.className = "theme-surface-code theme-border flex flex-col gap-0.5 rounded border px-2 py-1.5 text-xs";
    li.dataset.state = "pending";
    li.innerHTML = `
      <div class="flex items-center gap-2">
        <span class="activity-phase-icon theme-text-faint">○</span>
        <span class="activity-phase-label theme-text font-medium">${phase.label}</span>
        <span class="activity-phase-time theme-text-faint ml-auto font-mono text-[10px]"></span>
      </div>
      <p class="activity-phase-detail theme-text-faint pl-5"></p>
    `;
    list.appendChild(li);
  }
  syncActivityChrome();
}

export function setActivityPhase(id, state, detail = "") {
  const row = $(`activity-phase-${id}`);
  if (!row) return;
  const meta = ACTIVITY_PHASE_META[state] || ACTIVITY_PHASE_META.pending;
  row.dataset.state = state;
  const icon = row.querySelector(".activity-phase-icon");
  const timeEl = row.querySelector(".activity-phase-time");
  const detailEl = row.querySelector(".activity-phase-detail");
  if (icon) {
    icon.textContent = meta.icon;
    icon.className = `activity-phase-icon ${meta.className}`;
  }
  if (timeEl && (state === "active" || state === "done" || state === "warn" || state === "error")) {
    if (!timeEl.textContent) timeEl.textContent = formatActivityTime();
  }
  if (detailEl) detailEl.textContent = detail || "";
  if (state !== "active") {
    stopActivityPhaseTimer();
  }
  if (state === "error") {
    expandActivityPane();
  }
  syncActivityChrome();

  if (activityRunState() === "complete") {
    const detail = document.querySelector("#activity-mini-status")?.textContent?.trim();
    if (detail) setActivityIdleSummary(detail);
    scheduleActivityAutoMinimize(2000);
  }
}

export function appendActivityLog(message, { level = "info" } = {}) {
  const log = $("activity-pane-log");
  if (!log || !message) return;
  const li = document.createElement("li");
  const colors = { info: "text-slate-400", success: "text-emerald-400", warning: "text-amber-400", error: "text-rose-400" };
  li.className = colors[level] || colors.info;
  li.textContent = `${formatActivityTime()} — ${message}`;
  log.appendChild(li);
  log.scrollTop = log.scrollHeight;
  if (level === "error") {
    const details = $("activity-log-details");
    if (details) details.open = true;
    expandActivityPane();
  } else if (level === "warning") {
    const details = $("activity-log-details");
    if (details) details.open = true;
    // Don't cancel a pending auto-minimize for soft warnings.
  }
  syncActivityChrome();
}

export function startActivityPhaseTimer(phaseId, detailPrefix) {
  stopActivityPhaseTimer();
  const started = Date.now();
  activityPhaseTimer = setInterval(() => {
    const elapsed = Math.floor((Date.now() - started) / 1000);
    setActivityPhase(phaseId, "active", `${detailPrefix} — elapsed ${elapsed}s`);
  }, 1000);
  return stopActivityPhaseTimer;
}

export function stopActivityPhaseTimer() {
  if (activityPhaseTimer) {
    clearInterval(activityPhaseTimer);
    activityPhaseTimer = null;
  }
}

export function minimizeActivityPane() {
  const panel = $("activity-pane");
  if (!panel) return;
  applyActivityCollapsed(true);
  syncActivityChrome();
}

export function expandActivityPane() {
  const panel = $("activity-pane");
  if (!panel) return;
  if (activityAutoMinimizeTimer) {
    clearTimeout(activityAutoMinimizeTimer);
    activityAutoMinimizeTimer = null;
  }
  applyActivityCollapsed(false);
  syncActivityChrome();
}

/** Clear finished activity from the UI (does not cancel server work). */
export function clearActivityPane() {
  stopActivityPhaseTimer();
  if (activityAutoMinimizeTimer) {
    clearTimeout(activityAutoMinimizeTimer);
    activityAutoMinimizeTimer = null;
  }
  const list = $("activity-pane-phases");
  const log = $("activity-pane-log");
  if (list) list.innerHTML = "";
  if (log) log.innerHTML = "";
  const logDetails = $("activity-log-details");
  if (logDetails) logDetails.open = false;
  applyActivityCollapsed(true);
  syncActivityChrome();
}

/** Reset phases without changing the idle summary (dry runs that never opened the pane). */
export function hideActivityPane() {
  stopActivityPhaseTimer();
  if (activityAutoMinimizeTimer) {
    clearTimeout(activityAutoMinimizeTimer);
    activityAutoMinimizeTimer = null;
  }
  const list = $("activity-pane-phases");
  const log = $("activity-pane-log");
  if (list) list.innerHTML = "";
  if (log) log.innerHTML = "";
  applyActivityCollapsed(true);
  syncActivityChrome();
}

export async function runWithActivity(title, phases, runner) {
  resetActivityPane(title, phases);
  try {
    return await runner({
      setPhase: setActivityPhase,
      log: appendActivityLog,
      startTimer: startActivityPhaseTimer,
      stopTimer: stopActivityPhaseTimer,
    });
  } catch (err) {
    const active = document.querySelector('#activity-pane-phases li[data-state="active"]')
      || document.querySelector('#activity-pane-phases li[data-state="pending"]');
    const phaseId = active?.id?.replace("activity-phase-", "") || phases[0]?.id;
    if (phaseId) setActivityPhase(phaseId, "error", String(err));
    throw err;
  }
}

/** Log summary counts from a job payload when present. */
export function logJobSummary(data, log) {
  if (data?.job_id) log(`Job ${data.job_id}`);
  if (data?.summary) {
    const parts = Object.entries(data.summary)
      .filter(([, n]) => Number(n) > 0)
      .map(([k, n]) => `${k}: ${n}`);
    if (parts.length) log(parts.join(", "));
  }
}

/**
 * Phased activity wrapper for a single API call that returns a job payload.
 */
export async function runJobActivity({
  title,
  dryRun = false,
  activeLabel = "Working…",
  work,
  after,
}) {
  const phases = dryRun
    ? [
        { id: "simulate", label: "Simulate" },
        { id: "report", label: "Report" },
      ]
    : [
        { id: "apply", label: "Apply" },
        { id: "report", label: "Report" },
      ];
  return runWithActivity(dryRun ? `${title} (dry run)` : title, phases, async ({ setPhase, log }) => {
    setPhase(phases[0].id, "active", activeLabel);
    const data = await work();
    const failed = Number(data.summary?.FAILED || 0);
    const rowStatus = data.rows?.[0]?.status;
    const ok = failed === 0 && rowStatus !== "FAILED" && rowStatus !== "ERROR";
    setPhase(
      phases[0].id,
      !ok && !dryRun ? "warn" : "done",
      rowStatus || (dryRun ? "Simulated" : ok ? "Complete" : "See report"),
    );
    logJobSummary(data, log);
    setPhase("report", "done", "Report ready");
    if (after) await after(data);
    return data;
  });
}

export function wireActivityPane() {
  $("activity-pane-minimize")?.addEventListener("click", () => minimizeActivityPane());
  $("activity-pane-expand")?.addEventListener("click", () => expandActivityPane());
  $("activity-pane-clear")?.addEventListener("click", () => {
    const summary = $("activity-mini-status")?.textContent?.trim();
    if (summary) setActivityIdleSummary(summary);
    clearActivityPane();
  });
  activityIdleSummary = readActivityIdleSummary();
  const panel = $("activity-pane");
  if (panel) {
    panel.classList.remove("hidden");
    if (activityRunState() === "idle") {
      applyActivityCollapsed(readActivityCollapsedPref());
    }
  }
  ensureActivityDockObserver();
  syncActivityChrome();
}

export async function withLoading(button, asyncFn, { loadingLabel } = {}) {
  if (!button || button.disabled) return;
  // Snapshot markup (not textContent) so SVG icons survive the label swap.
  const originalHtml = button.innerHTML;
  button.disabled = true;
  button.classList.add("btn-loading");
  button.setAttribute("aria-busy", "true");
  if (loadingLabel) button.textContent = loadingLabel;
  try {
    return await asyncFn();
  } finally {
    button.disabled = false;
    button.classList.remove("btn-loading");
    button.removeAttribute("aria-busy");
    if (loadingLabel) button.innerHTML = originalHtml;
  }
}

export function setDebugOutput(data) {
  const panel = $("debug-panel");
  const output = $("connection-output");
  if (!output) return;
  let payload = data;
  const rowCount = Array.isArray(data?.rows) ? data.rows.length : 0;
  if (rowCount > 50) {
    payload = {
      ...data,
      rows: `[${rowCount} rows omitted from debug panel — see audit table or CSV report]`,
    };
  }
  output.textContent = JSON.stringify(payload, null, 2);
  if (data && panel && !panel.open) {
    panel.dataset.hasContent = "true";
  }
}

/**
 * Write one status chip's state and label.
 *
 * These two setters used to assign `className` and `textContent` outright. Both
 * are now menu toggles carrying a caret and a label span, and either assignment
 * would have thrown that markup away on the first status poll — the chip would
 * lose its caret seconds after load and never get it back. So: swap only the
 * state class, and write only into the label.
 */
function setStatusPill(id, labels, state, detail) {
  const pill = $(id);
  if (!pill) return;
  for (const cls of [...pill.classList]) {
    if (cls.startsWith("status-pill-") && cls !== "status-pill-menu") pill.classList.remove(cls);
  }
  pill.classList.add("status-pill", `status-pill-${state}`);
  (pill.querySelector("[data-status-label]") || pill).textContent = labels[state] || labels.unknown;
  if (detail) pill.title = detail;
}

export function setAdStatus(state, detail = "") {
  setStatusPill("ad-status-pill", {
    ok: "AD: connected",
    error: "AD: error",
    unknown: "AD: unknown",
    checking: "AD: checking…",
  }, state, detail);
}

export function setAdSyncStatus(state, detail = "") {
  setStatusPill("adsync-status-pill", {
    ok: "Sync: ready",
    error: "Sync: error",
    unknown: "Sync: —",
    checking: "Sync: checking…",
    running: "Sync: running…",
  }, state, detail);
}

/** Statuses the rows on screen actually carry. */
function presentRowStatuses() {
  return new Set(allRows.map((row) => row.status).filter(Boolean));
}

export function renderSummary(summary) {
  const el = $("summary");
  if (!el) return;
  el.innerHTML = "";
  if (!summary || !Object.keys(summary).length) return;
  updateStatusFilterOptions();

  // A count of rows is a way into those rows — "6 NEEDS_REVIEW" was the one
  // thing in this workspace that named a set and could not show it to you.
  //
  // Only where there is a set to show, though. A live import's summary also
  // carries LICENSE_ASSIGNED and friends, which count an outcome recorded on a
  // different key; a badge for one of those would filter to nothing. Those stay
  // static here. The Jobs report sheet can filter them, and does.
  const filterable = presentRowStatuses();
  for (const [key, value] of Object.entries(summary)) {
    const clickable = filterable.has(key);
    const badge = document.createElement(clickable ? "button" : "span");
    badge.className = `summary-badge status-${key.replace("DRY_", "")}`
      + (clickable ? " summary-badge-filter" : "");
    badge.textContent = `${key}: ${value}`;
    if (!clickable) {
      el.appendChild(badge);
      continue;
    }
    badge.type = "button";
    badge.title = `Show only ${key} rows`;
    badge.addEventListener("click", () => {
      if (!toggleSelectFilter($("status-filter"), key)) toggleTextFilter($("search-filter"), key);
      applyFilters();
    });
    el.appendChild(badge);
  }
}

/**
 * Options for the status filter, from the rows rather than from the summary.
 *
 * The summary was the wrong source: it carries scan metadata and the M365
 * licence counts alongside the statuses, so the select offered USERS_SCANNED
 * and LICENSE_ASSIGNED as things to filter by, and picking either emptied the
 * grid. Every option here is a status some row on screen actually has.
 */
function updateStatusFilterOptions() {
  const select = $("status-filter");
  if (!select) return;
  const current = select.value;
  const statuses = [...presentRowStatuses()].sort();
  select.innerHTML = '<option value="">All statuses</option>';
  for (const status of statuses) {
    const opt = document.createElement("option");
    opt.value = status;
    opt.textContent = status;
    select.appendChild(opt);
  }
  select.value = statuses.includes(current) ? current : "";
}

export function renderReportLinks(data) {
  const el = $("report-links");
  if (!el) return;
  el.innerHTML = "";
  if (!data?.report_urls) return;

  for (const [key, url] of Object.entries(data.report_urls)) {
    const link = document.createElement("a");
    link.href = url;
    link.className = "report-link";
    link.textContent = data.report_details?.[key]?.label || key.replace(/_/g, " ");
    link.setAttribute("download", "");
    el.appendChild(link);
  }
}

export function updateAssignLicensesButton(data) {
  const button = $("assign-licenses-btn");
  if (!button) return;
  const createdCount =
    data?.summary?.CREATED ??
    (data?.rows || []).filter((row) => row.status === "CREATED").length;
  const show =
    data?.run_type === "import" &&
    !data?.dry_run &&
    Number(createdCount) > 0;
  button.classList.toggle("hidden", !show);
  button.dataset.jobId = show ? data.job_id : "";
  const licensing = data?.licensing?.summary;
  if (licensing && show) {
    const assigned = Number(licensing.ASSIGNED || 0) + Number(licensing.ALREADY_ASSIGNED || 0);
    const failed = Number(licensing.FAILED || 0);
    if (failed === 0 && assigned > 0) {
      button.textContent = `M365 licensed (${assigned})`;
    } else if (failed > 0) {
      button.textContent = `Assign M365 licenses (${failed} failed)`;
    } else {
      button.textContent = "Assign M365 licenses";
    }
  } else {
    button.textContent = "Assign M365 licenses";
  }
}

let allRows = [];

function rowKey(row) {
  return `${row.source_file}:${row.line_number}`;
}

function findRowIndex(row) {
  const key = rowKey(row);
  return allRows.findIndex((item) => rowKey(item) === key);
}

function rowImportAction(row) {
  return row.action || initialRowAction(row);
}

/** Rows the operator chose to import — excludes SKIP (e.g. DUPLICATE_ID). */
export function getActionableRowsForImport() {
  return allRows
    .filter((row) => rowImportAction(row) !== "SKIP")
    .map((row) => ({ ...row }));
}

export function summarizeImportRows() {
  const actionable = getActionableRowsForImport();
  const create = actionable.filter((row) => rowImportAction(row) === "CREATE").length;
  const migrate = actionable.filter((row) => rowImportAction(row) === "MIGRATE").length;
  const update = actionable.filter((row) => rowImportAction(row) === "UPDATE").length;
  const link = actionable.filter((row) => rowImportAction(row) === "LINK").length;
  return {
    total: allRows.length,
    actionable: actionable.length,
    create,
    migrate,
    update,
    link,
    skipped: allRows.length - actionable.length,
  };
}

const IMPORT_SUMMARY_LABELS = {
  CREATED: "created",
  UPDATED: "updated",
  MIGRATED: "migrated",
  FAILED: "failed",
  SKIPPED: "skipped",
  DUPLICATE_ID: "duplicate",
};

export function formatImportResultSummary(summary) {
  if (!summary || typeof summary !== "object") return "no changes";
  const parts = Object.entries(summary)
    .filter(([, count]) => Number(count) > 0)
    .map(([key, count]) => `${count} ${IMPORT_SUMMARY_LABELS[key] || key.toLowerCase()}`);
  return parts.length ? parts.join(", ") : "no changes";
}

// Mixed batches show a per-row Student/Staff badge; single-type results stay clean.
let showUserTypeBadges = false;

export function renderRows(rows) {
  allRows = (rows || []).map((row) => ({
    ...row,
    action: initialRowAction(row),
    suggested_action: row.suggested_action || row.action || "CREATE",
    given_name: row.given_name || "",
    surname: row.surname || "",
  }));
  showUserTypeBadges =
    new Set(allRows.map((row) => row.user_type).filter(Boolean)).size > 1;
  closeImportInspector();
  applyFilters();
}

function bindRowEditor(tr, row) {
  const index = findRowIndex(row);
  if (index < 0) return;

  const sync = (field, value) => {
    allRows[index][field] = value;
    if (field === "given_name" || field === "surname") {
      allRows[index].display_name = `${allRows[index].given_name || ""} ${allRows[index].surname || ""}`.trim();
    }
    if (field === "mail") {
      allRows[index].user_principal_name = value;
    }
    if (field === "student_id") {
      allRows[index].extension_attribute3 = value;
    }
  };

  tr.querySelector('[data-field="action"]')?.addEventListener("change", (e) => {
    sync("action", e.target.value);
  });
  for (const field of ["student_id", "given_name", "surname", "sam_account_name", "mail"]) {
    tr.querySelector(`[data-field="${field}"]`)?.addEventListener("input", (e) => {
      sync(field, e.target.value);
    });
  }
}

/** Rows the results table is currently showing, in table order. */
function filteredResultRows() {
  const statusFilter = $("status-filter")?.value ?? "";
  const search = $("search-filter")?.value.trim().toLowerCase() ?? "";
  const reviewOnly = $("filter-review")?.checked ?? false;
  return allRows.filter((row) => {
    if (reviewOnly && row.status !== "NEEDS_REVIEW") return false;
    if (statusFilter && row.status !== statusFilter) return false;
    if (!search) return true;
    const haystack = [
      row.student_id,
      row.given_name,
      row.surname,
      row.display_name,
      row.sam_account_name,
      row.mail,
      row.action,
      row.user_type,
      (row.ad_existing || {}).extension_attribute3,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(search);
  });
}

/**
 * Set one reconcile action across every visible row that needs review.
 *
 * Deliberately limited to NEEDS_REVIEW: a control that could flip a READY create
 * into an UPDATE is a foot-gun, and these are the rows already asking for a
 * decision. Respects the active filter, so a filtered view sets only what is on
 * screen.
 */
export function applyBulkAction(action) {
  if (!action) return { applied: 0, reason: "" };
  const visible = filteredResultRows();
  // MIGRATE rewrites a live account's sign-in, so it only lands on rows the
  // planner built as migrations; on any other row it would be refused anyway.
  const targets = visible.filter((row) => row.status === "NEEDS_REVIEW"
    && (action !== "MIGRATE" || row.suggested_action === "MIGRATE"));
  for (const row of targets) row.action = action;
  applyFilters();
  if (targets.length) return { applied: targets.length, reason: "" };
  // "Nothing happened" needs to say why. The usual cause is looking at a
  // finished import (whose rows are terminal) instead of a fresh preview.
  let reason = "No rows are showing.";
  if (visible.length) {
    reason = allRows.some((row) => row.status === "NEEDS_REVIEW")
      ? "Rows needing review exist but are filtered out — clear the status filter."
      : "No visible row needs review. Actions can only be set on a Preview, not on a finished import.";
  }
  return { applied: 0, reason };
}

/**
 * Tag clicks in the results grid drive the toolbar the operator can already see.
 *
 * Status has a select of its own, so it goes there. Everything else — a
 * suggested action, a user type — has no dedicated control, so it lands in the
 * search box, which is what an operator would have typed it into anyway.
 */
function wireResultsTagFilters(table) {
  wireTagFilters(table, (value, kind) => {
    const placed = kind === "status" && toggleSelectFilter($("status-filter"), value);
    if (!placed) toggleTextFilter($("search-filter"), value);
    applyFilters();
  });
}

export function applyFilters() {
  const table = document.querySelector("#results-table");
  const tbody = table?.querySelector("tbody");
  if (!tbody) return;
  wireResultsTagFilters(table);

  resultsGridCols = renderGridHead({
    headEl: table.querySelector("thead"),
    gridId: RESULTS_GRID_KEY,
    schema: RESULTS_COLUMNS,
    escape: escapeHtml,
    tableEl: table,
    leadHtml: resultsLeadHeaderHtml(),
    onReorder: applyFilters,
  });
  renderColumnMenu({
    container: $("results-column-menu"),
    gridId: RESULTS_GRID_KEY,
    schema: RESULTS_COLUMNS,
    onChange: applyFilters,
  });
  tbody.innerHTML = "";

  const filtered = filteredResultRows();

  if (!filtered.length) {
    const tr = document.createElement("tr");
    const icon = `<svg class="empty-illustration" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="8" y1="11" x2="14" y2="11"/></svg>`;
    tr.innerHTML = `<td colspan="${resultsGridCols.length + 1}" class="px-3 py-12 text-center text-slate-500">${icon}${
      allRows.length ? "No rows match the current filters." : "No results yet."
    }</td>`;
    tbody.appendChild(tr);
    refreshImportInspector();
    return;
  }

  renderRowsChunked(tbody, filtered, buildResultRow, resultsGridCols.length + 1);
  refreshImportInspector();
}

const RENDER_CHUNK = 200;

// Append rows in chunks so very large result sets don't freeze the UI building
// thousands of DOM nodes at once. A "show more" control reveals the next chunk.
function renderRowsChunked(tbody, items, buildRow, colspan, start = 0) {
  const end = Math.min(start + RENDER_CHUNK, items.length);
  const frag = document.createDocumentFragment();
  for (let i = start; i < end; i += 1) {
    frag.appendChild(buildRow(items[i]));
  }
  tbody.appendChild(frag);
  if (end < items.length) {
    const remaining = items.length - end;
    const next = Math.min(RENDER_CHUNK, remaining);
    const tr = document.createElement("tr");
    tr.className = "load-more-row";
    tr.innerHTML = `<td colspan="${colspan}" class="px-3 py-3 text-center">
      <button type="button" class="btn btn-secondary load-more-btn">Show ${next} more</button>
      <span class="ml-2 text-xs text-slate-500">${end} of ${items.length} shown</span>
    </td>`;
    tr.querySelector(".load-more-btn").addEventListener("click", () => {
      tr.remove();
      renderRowsChunked(tbody, items, buildRow, colspan, end);
    });
    tbody.appendChild(tr);
  }
}

const RESULTS_GRID_KEY = "results.cols.v1";

/**
 * The import results grid, as data.
 *
 * This one is the awkward table: most cells are editable, so `render` returns a
 * form control rather than text. That is fine — bindRowEditor finds the controls
 * by data-field, not by position, so an operator can reorder or hide columns
 * and editing still works.
 */
const RESULTS_COLUMNS = [
  {
    key: "action",
    label: "Action",
    sortable: false,
    render: (row) => {
      const action = row.action || initialRowAction(row);
      return '<select data-field="action" class="field-input field-input-compact reconcile-input">'
        + actionOptions(action) + "</select>";
    },
  },
  {
    key: "suggested",
    label: "Suggested",
    cls: "text-xs",
    // A suggestion the operator has already overridden is dimmed rather than
    // coloured — the tone belongs to the action they chose, not the one the
    // planner would have taken.
    render: (row) => {
      const action = row.action || initialRowAction(row);
      const suggested = row.suggested_action || action;
      return tagHtml(suggested, {
        tone: suggested === action ? "neutral" : undefined,
        filter: suggested,
        active: filterIsActive($("search-filter"), suggested),
        kind: "search",
      });
    },
  },
  {
    key: "status",
    label: "Status",
    cls: "font-medium text-xs",
    render: (row) => {
      const status = tagHtml(row.status, {
        active: filterIsActive($("status-filter"), row.status),
        kind: "status",
      });
      const type = showUserTypeBadges && row.user_type
        ? tagHtml(row.user_type, {
          label: String(row.user_type).toUpperCase(),
          tone: "neutral",
          mini: true,
          filter: row.user_type,
          active: filterIsActive($("search-filter"), row.user_type),
          kind: "search",
        })
        : "";
      return type ? `<span class="grid-tag-row">${status}${type}</span>` : status;
    },
  },
  {
    key: "student_id",
    label: () => personIdLabel(personIdType),
    render: (row) =>
      '<input data-field="student_id" class="reconcile-input" value="' + escapeAttr(row.student_id || "") + '" />',
  },
  {
    key: "given_name",
    label: "First",
    render: (row) =>
      '<input data-field="given_name" class="reconcile-input" value="' + escapeAttr(row.given_name || "") + '" />',
  },
  {
    key: "surname",
    label: "Last",
    render: (row) =>
      '<input data-field="surname" class="reconcile-input" value="' + escapeAttr(row.surname || "") + '" />',
  },
  {
    key: "sam_account_name",
    label: "sAMAccountName",
    render: (row) =>
      '<input data-field="sam_account_name" class="reconcile-input font-mono" value="'
      + escapeAttr(row.sam_account_name || "") + '" />',
  },
  {
    key: "mail",
    label: "Email / UPN",
    render: (row) =>
      '<input data-field="mail" class="reconcile-input" value="'
      + escapeAttr(row.mail || row.user_principal_name || "") + '" />',
  },
  {
    key: "ad_existing",
    label: "AD existing",
    cls: "text-xs text-slate-500",
    title: (row) => escapeAttr(JSON.stringify(row.ad_existing || {})),
    render: (row) => {
      const ad = row.ad_existing || {};
      const label = ad.extension_attribute3 || ad.mail || ad.sam_account_name || "\u2014";
      // More than one AD account carries this campus ID. The row reconciles
      // against ad_existing; the badge says the choice was not unique.
      const candidates = row.ad_candidates || [];
      const badge = candidates.length > 1
        ? '<span class="ml-1 rounded bg-amber-900/50 px-1 py-0.5 text-[10px] text-amber-300" title="'
          + escapeAttr(candidates.map((c) => c.distinguished_name || "").join("\n"))
          + '">' + candidates.length + "&times;</span>"
        : "";
      return escapeHtml(label) + badge;
    },
  },
];

/**
 * The inspect affordance \u2014 a lead cell, outside the schema.
 *
 * It was a schema column, and at any realistic window width it sat off the
 * right-hand edge of a grid that scrolls sideways: the one control that opens
 * the inspector was the one you had to scroll to find. Like the audit grid's
 * checkbox it is chrome rather than data, so it never moves, hides or reorders.
 *
 * Every row can be inspected, not only the ones carrying a message. The arrow
 * is dimmed when there is nothing extra to read, so the column still says at a
 * glance which rows want attention.
 */
function resultsLeadHeaderHtml() {
  return '<th class="grid-col-check px-2 py-2 w-7"><span class="sr-only">Inspect</span></th>';
}

function resultsLeadCellHtml(row) {
  const notable = Boolean((row.messages || []).length) || (row.ad_candidates || []).length > 1;
  return '<td class="grid-cell grid-col-check text-center"><button type="button" class="row-inspect '
    + (notable ? "text-amber-400/90 hover:text-sky-400" : "text-slate-600 hover:text-sky-400")
    + '" aria-label="Inspect this row" title="Inspect this row">\u25b8</button></td>';
}

let resultsGridCols = [];

function buildResultRow(row) {
  const tr = document.createElement("tr");
  tr.className = row.status === "NEEDS_REVIEW" ? "hover:bg-slate-800/40 bg-amber-950/10" : "hover:bg-slate-800/40";
  const key = rowKey(row);
  tr.dataset.rowKey = key;
  if (key === inspectedImportKey) tr.classList.add("shell-row-selected");

  tr.innerHTML = resultsLeadCellHtml(row) + renderGridCells(resultsGridCols, row, RESULTS_GRID_KEY);

  bindRowEditor(tr, row);

  // Messages and the duplicate-account picker used to open as a full-width
  // detail row wedged under this one, which pushed every following row down and
  // was thrown away on the next filter pass. They live in the inspector now.
  tr.querySelector(".row-inspect")?.addEventListener("click", (event) => {
    event.stopPropagation();
    if (key === inspectedImportKey) {
      importShell?.closeInspector();
      return;
    }
    inspectImportRow(key);
  });

  return tr;
}

/**
 * The Import workspace on the shell.
 *
 * The grid here is editable in place — nearly every cell is an input — so
 * clicking a row cannot be what opens the inspector the way it is in Audit;
 * a click almost always lands in a field the operator is trying to type in.
 * The arrow column is the affordance instead, which is the one it already had.
 */
let importShell = null;
let inspectedImportKey = "";

export function initImportShell() {
  importShell = initShell({
    name: "import",
    containerId: "import-shell",
    sourceId: "import-config",
    sourceDividerId: "import-source-divider",
    sourceToggleId: "import-source-toggle",
    inspectorId: "import-inspector",
    inspectorDividerId: "import-inspector-divider",
    inspectorCloseId: "import-inspector-close",
    minSourcePx: 260,
    // Import has the most crowded source pane in the app: a drop zone, two
    // selects, two wrapping checkbox labels and a three-button ladder. At the
    // 260px floor every one of those buttons lands on its own row and the pilot
    // naming label breaks across three lines. 320 fits Preview and Dry run side
    // by side and leaves Live import on a line of its own, which is the reading
    // the ladder wants anyway.
    defaultSourcePx: 320,
    maxSourcePx: 520,
  });
  importShell?.onInspectorClose(() => clearInspectedImportRow());
}

function clearInspectedImportRow() {
  inspectedImportKey = "";
  document
    .querySelectorAll("#results-table tr.shell-row-selected")
    .forEach((tr) => tr.classList.remove("shell-row-selected"));
}

function inspectImportRow(key) {
  const row = allRows.find((candidate) => rowKey(candidate) === key);
  if (!row || !importShell) return;
  clearInspectedImportRow();
  inspectedImportKey = key;
  document
    .querySelector(`#results-table tr[data-row-key="${CSS.escape(key)}"]`)
    ?.classList.add("shell-row-selected");
  importShell.openInspector(renderImportInspector(row));
}

/** Close the inspector — a new preview's rows are not the row being read. */
export function closeImportInspector() {
  importShell?.closeInspector({ notify: false });
  clearInspectedImportRow();
}

/**
 * Re-render the inspector against the row as it now stands.
 *
 * Picking a candidate rewrites the row and re-runs the filters, which rebuilds
 * every `<tr>` — including the selected marker, which `buildResultRow` restores
 * from `inspectedImportKey`. The pane has to follow, or it would keep showing
 * the account the operator just replaced.
 */
function refreshImportInspector() {
  if (!inspectedImportKey || !importShell?.isInspectorOpen()) return;
  const row = allRows.find((candidate) => rowKey(candidate) === inspectedImportKey);
  if (row) importShell.openInspector(renderImportInspector(row));
  else closeImportInspector();
}

function renderImportInspector(row) {
  const wrap = document.createElement("div");
  const action = rowImportAction(row);
  const status = row.status || "";
  const existing = row.ad_existing || {};
  const candidates = row.ad_candidates || [];
  const messages = row.messages || [];

  // The planned change, stated as a change: what is in AD now against what the
  // import will write. A grid cell can only show one of the two.
  const diff = (label, before, after) => {
    if (!after || before === after) return inspectorField(label, after || before);
    return `<div class="shell-field"><dt>${escapeHtml(label)}</dt><dd class="font-mono">`
      + (before
        ? `<span class="text-slate-500 line-through">${escapeHtml(before)}</span> `
        : "")
      + `<span class="text-sky-300">${escapeHtml(after)}</span></dd></div>`;
  };

  wrap.innerHTML = `
    <div class="shell-field">
      <p class="text-sm font-semibold text-slate-100">${escapeHtml(
        [row.given_name, row.surname].filter(Boolean).join(" ") || "(no name)",
      )}</p>
      <p class="mt-1 text-xs">${tagHtml(status, { filter: null })}
        <span class="text-slate-500"> · will ${escapeHtml(action)}</span></p>
    </div>
    <dl class="flex flex-col gap-2.5">
      ${inspectorField(personIdLabel(personIdType), row.student_id, { mono: true })}
      ${diff("sAMAccountName", existing.sam_account_name, row.sam_account_name)}
      ${diff("Mail / UPN", existing.mail || existing.user_principal_name, row.mail || row.user_principal_name)}
      ${inspectorField("Source", `${row.source_file || ""}:${row.line_number ?? ""}`, { mono: true })}
      ${inspectorField("AD account", existing.distinguished_name, { mono: true })}
    </dl>`;

  if (messages.length) {
    const note = document.createElement("div");
    note.className = "shell-field";
    note.innerHTML = `<dt>Messages</dt><ul class="shell-notes">${messages
      .map((message) => `<li>${escapeHtml(message)}</li>`)
      .join("")}</ul>`;
    wrap.appendChild(note);
  }

  if (candidates.length > 1) {
    const picker = document.createElement("div");
    picker.className = "shell-field";
    picker.innerHTML = `<dt>${candidates.length} accounts share this ID</dt>`
      + candidatePicker(row, candidates);
    bindCandidatePicker(picker, row, candidates);
    wrap.appendChild(picker);
  }

  const recycleFlags = row.flags || [];
  const recycleHint = recycleFlags.includes("SAM_EXISTS_IN_AD")
    ? { query: (row.sam_account_name || "").trim(), mode: "sam" }
    : recycleFlags.includes("MAIL_EXISTS_IN_AD")
      ? { query: (row.mail || row.user_principal_name || "").trim(), mode: "mail" }
      : null;
  if (recycleHint?.query) {
    const hint = document.createElement("div");
    hint.className =
      "shell-field rounded-md border border-amber-900/50 bg-amber-950/30 p-2 text-xs text-amber-200/90";
    hint.innerHTML = "<p>Account may exist in AD Recycle Bin</p>";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-secondary mt-2 text-[11px]";
    btn.textContent = "Search Recycle Bin";
    btn.addEventListener("click", () => {
      setWorkspace("user-editor");
      window.dispatchEvent(
        new CustomEvent("warden:open-ad-recycle", { detail: { ...recycleHint, search: true } }),
      );
    });
    hint.appendChild(btn);
    wrap.appendChild(hint);
  }
  return wrap;
}

/**
 * List the accounts sharing this row's campus ID, with the one the write will
 * target marked. Warden ranks by which account is alive, which is not always
 * which account is the person — so the operator gets the final say.
 */
function candidatePicker(row, candidates) {
  if (candidates.length < 2) return "";
  const selectedDn = (row.ad_existing || {}).distinguished_name || "";
  const deleteBlocked = accountDeleteBlockedReason();
  const items = candidates
    .map((candidate) => {
      const dn = candidate.distinguished_name || "";
      const selected = dn === selectedDn;
      const dnAttr = escapeAttr(dn);
      // Retiring or deleting the account this row is about to write to is
      // incoherent, so those only appear on the ones it is not using.
      const actions = selected
        ? `<span class="text-sky-300">using</span>`
        : [
            `<button type="button" class="candidate-pick text-slate-400 underline decoration-dotted hover:text-sky-400" data-dn="${dnAttr}">use this</button>`,
            `<button type="button" class="candidate-retire text-slate-400 underline decoration-dotted hover:text-amber-400" data-dn="${dnAttr}" title="Disable the account and move it to the DISABLED OU — reversible">retire</button>`,
            deleteBlocked
              ? `<span class="text-slate-600 line-through" title="${escapeAttr(deleteBlocked)}">delete</span>`
              : `<button type="button" class="candidate-delete text-slate-400 underline decoration-dotted hover:text-rose-400" data-dn="${dnAttr}" title="Delete the account from Active Directory — cannot be undone from Warden">delete</button>`,
          ]
            .filter(Boolean)
            .join(" · ");
      return `<div class="candidate-row flex items-start gap-2"><span class="w-40 shrink-0">${actions}</span><span class="${
        selected ? "text-sky-300" : "text-slate-500"
      }">${escapeHtml(dn)}</span></div>`;
    })
    .join("");
  return `<div class="mt-2 space-y-0.5 font-mono text-[11px]">${items}</div>`;
}

function bindCandidatePicker(detailTr, row, candidates) {
  const index = findRowIndex(row);
  if (index < 0) return;
  for (const button of detailTr.querySelectorAll(".candidate-pick")) {
    button.addEventListener("click", () => {
      const dn = button.dataset.dn;
      const picked = candidates.find((candidate) => candidate.distinguished_name === dn);
      if (!picked) return;
      allRows[index].ad_existing = picked;
      // The message text was written about the account Warden chose, so it no
      // longer describes what will happen. Say so rather than leave it stale.
      allRows[index].messages = [
        ...(allRows[index].messages || []),
        `Operator selected ${dn} as the account to write to.`,
      ];
      applyFilters();
    });
  }

  for (const button of detailTr.querySelectorAll(".candidate-retire")) {
    button.addEventListener("click", () =>
      removeCandidateAccount(index, candidates, button.dataset.dn, "retire"),
    );
  }
  for (const button of detailTr.querySelectorAll(".candidate-delete")) {
    button.addEventListener("click", () =>
      removeCandidateAccount(index, candidates, button.dataset.dn, "delete"),
    );
  }
}

/**
 * Retire or delete a duplicate account, then drop it from the row.
 *
 * Both are real AD writes made from a preview grid, so both take the typed
 * confirmation. Delete additionally needs the ad.delete permission and the
 * remediation.allow_account_delete config gate — the API refuses without them
 * whatever the UI shows.
 */
async function removeCandidateAccount(index, candidates, dn, mode) {
  const candidate = candidates.find((item) => item.distinguished_name === dn);
  if (!candidate) return;
  const row = allRows[index];
  if ((row?.ad_existing || {}).distinguished_name === dn) {
    showToast("That is the account this row will write to — pick another first", "info");
    return;
  }

  const deleting = mode === "delete";
  const choice = await confirmAction({
    title: deleting ? "Delete this duplicate from AD" : "Retire this duplicate to the DISABLED OU",
    tier: "high",
    intent: deleting
      ? "The account and its addresses are removed from Active Directory."
      : "The account is disabled and moved to the DISABLED OU. Reversible.",
    rows: [
      {
        label: candidate.display_name || candidate.sam_account_name || dn,
        detail: dn,
        tone: deleting ? "crit" : "warn",
      },
    ],
    notes: deleting
      ? [
        "This cannot be undone from Warden. Recovery depends on the AD Recycle Bin.",
        "The matching Entra account goes on the next sync.",
      ]
      : [],
    phrase: deleting ? "DELETE" : "DISABLE",
    confirmLabel: deleting ? "Delete account" : "Retire account",
  });
  if (choice !== CONFIRMED) return;

  const account = {
    distinguished_name: dn,
    display_name: candidate.display_name || "",
    extension_attribute3: candidate.extension_attribute3 || "",
    sam_account_name: candidate.sam_account_name || "",
    mail: candidate.mail || "",
    category: "DUPLICATE_ID_CLEANUP",
  };

  try {
    if (deleting) {
      await deleteAdAccounts({ accounts: [account], dryRun: false, confirm: "DELETE" });
    } else {
      await runRemediation({ actions: [{ action: "DISABLE", ...account }], dryRun: false, targetOu: "" });
    }
  } catch (err) {
    showToast(String(err), "error");
    return;
  }

  // The account is gone from AD, so it must stop being a candidate here too —
  // otherwise the row still offers to write to something that no longer exists.
  row.ad_candidates = (row.ad_candidates || []).filter(
    (item) => item.distinguished_name !== dn,
  );
  row.messages = [
    ...(row.messages || []),
    deleting ? `Operator deleted ${dn}.` : `Operator retired ${dn} to the DISABLED OU.`,
  ];
  showToast(deleting ? `Deleted ${dn}` : `Retired ${dn}`, "success");
  applyFilters();
}

function actionOptions(selected) {
  return ROW_ACTIONS.map(
    (action) => `<option value="${action}"${action === selected ? " selected" : ""}>${action}</option>`,
  ).join("");
}

function escapeAttr(value) {
  return escapeHtml(value).replace(/'/g, "&#39;");
}

export function updateFileList(files, targetId = "file-list", emptyText = "No files selected") {
  const el = $(targetId);
  if (!el) return;
  if (!files?.length) {
    el.textContent = emptyText;
    return;
  }
  el.textContent = Array.from(files)
    .map((f) => f.name)
    .join(", ");
}

/* Audit category colours used to live here as a second, drifting copy of the
   status map above. Both are gone: js/tags.js derives a tone from the value
   itself, so a category reads the same in the findings grid, the inspector and
   the Jobs report sheet. */

let auditRows = [];
let auditStaleThresholdDays = 365;
let auditRemediationMode = "ad";
/** Toolbar mode — one of AUDIT_MODES. */
let auditUiMode = "ad";
let lastAuditJobId = "";
let selectedAuditKeys = new Set();

/**
 * The AD Audit workspace's modes, as data.
 *
 * Seven modes accreted one per feature over four weeks, and the toolbar became
 * ten `classList.toggle(id, mode !== x)` lines that had to be read together to
 * work out what any one mode showed. An eighth cost eight edits in five places
 * and the compiler could not tell you if you missed one.
 *
 * Each entry says what the source pane looks like for that mode and nothing
 * about what its actions *do* — the `getSelectedAuditRowsFor*` guards keep
 * their own bespoke filtering, deliberately. That filtering is the
 * safety-relevant part (which rows a remediation may touch, and why), and
 * folding it into this table would move it into a config object where it reads
 * worse and its reasons have nowhere to live. Same judgement as W4-10 in
 * docs/CLEANUP-PLAN.md: collapse the boilerplate, not the variation.
 *
 * `controls` names the source-pane group to show; `runButton` the primary
 * button, or "" when the mode's control group carries its own. `staleDays` is
 * the scan's age threshold, which only the two hygiene scans read.
 * `categories` is the filter vocabulary — null means open-ended, because a
 * scan whose findings are named by the server must not be filtered to a list
 * this file would keep stale.
 */
const AUDIT_MODES = {
  ad: {
    hint: "On-prem hygiene — duplicates, stale accounts, OU inventory",
    controls: "scan",
    runButton: "audit-run-btn",
    staleDays: true,
    categories: () => AUDIT_CATEGORIES_AD,
  },
  cloud: {
    hint: "Cloud-only Entra accounts — stale sign-in, duplicates, soft-delete, restore",
    controls: "scan",
    runButton: "cloud-audit-btn",
    staleDays: true,
    categories: () => AUDIT_CATEGORIES_CLOUD,
  },
  recycle: {
    hint: "Deleted AD accounts in the Recycle Bin — full scan and restore",
    controls: "scan",
    runButton: "recycle-audit-btn",
    staleDays: false,
    categories: () => AUDIT_CATEGORIES_RECYCLE,
  },
  cloud_alias: {
    hint: "Stale @onmicrosoft.com aliases — batch EXO fix",
    controls: "scan",
    runButton: "cloud-alias-audit-btn",
    staleDays: false,
    categories: () => AUDIT_CATEGORIES_CLOUD_ALIAS,
  },
  sync: {
    hint: "AD Connect health — why sync is failing, and the repair that clears it",
    controls: "scan",
    runButton: "sync-health-btn",
    staleDays: false,
    // Open vocabulary: `sync_errors.py` names a category per failure and Entra
    // can report one Warden has no specific reading for. A fixed list here
    // would hide exactly the finding nobody expected.
    categories: () => null,
  },
  compare: {
    hint: "source CSV vs AD — missing accounts and ID/mail mismatches",
    controls: "compare",
    runButton: "",
    staleDays: false,
    // Compare reads as an AD audit once it has run, which is why its
    // remediation mode is "ad" rather than itself.
    remediationMode: "ad",
    categories: () => AUDIT_CATEGORIES_AD,
  },
};

const AUDIT_CONTROL_GROUPS = ["scan", "compare"];

function auditRowKey(row) {
  return row.audit_row_key || row.distinguished_name || row.cloud_id || row.user_principal_name || "";
}

const AUDIT_CATEGORIES_AD = new Set([
  "DUPLICATE_EXT3",
  "DUPLICATE_MAIL",
  "DUPLICATE_UPN",
  "DUPLICATE_SAM",
  "STALE",
  "MISSING_EXT3",
  "DISABLED",
  "NON_PERSON",
  "OU_SUMMARY",
  "CSV_MATCH",
  "CSV_MISSING_AD",
  "CSV_MAIL_OTHER_ID",
  "CSV_ID_MAIL_MISMATCH",
  "CSV_DUPLICATE_ID_IN_AD",
]);

const AUDIT_CATEGORIES_CLOUD = new Set([
  "STALE",
  "DISABLED",
  "SOFT_DELETED",
  "DUPLICATE_MAIL",
  "DUPLICATE_UPN",
  "NON_PERSON",
]);

const AUDIT_CATEGORIES_RECYCLE = new Set(["AD_DELETED"]);

const AUDIT_CATEGORIES_CLOUD_ALIAS = new Set([
  "MISSPELLING",
  "NAME_ORDER",
  "DOMAIN_GLUED",
  "MIXED",
  "MISSING_ONMICROSOFT",
  "STALE_ONMICROSOFT",
  "GRAPH_LAG",
]);

const AUDIT_CATEGORIES_CLOUD_ALIAS_ONLY = new Set([
  "MISSPELLING",
  "NAME_ORDER",
  "DOMAIN_GLUED",
  "MIXED",
  "MISSING_ONMICROSOFT",
  "STALE_ONMICROSOFT",
]);

/** Summary keys that are scan metadata — never show as finding-count badges. */
const AUDIT_SUMMARY_META = new Set([
  "USERS_SCANNED",
  "STALE_THRESHOLD_DAYS",
  "USERS_EXCLUDED",
  "NON_PERSON_EXCLUDED",
  "USERS_SKIPPED",
  "USERS_SYNCED_EXCLUDED",
  "USERS_ONPREM_METADATA_EXCLUDED",
  "DELETED_USERS_SCANNED",
  "AUDIT_MAX_ROWS",
  "M365_IDENTITIES_LOADED",
  "CSV_ROWS",
  "ENABLED",
  "PROGRESS_STATUS",
  "PROGRESS_DONE",
  "PROGRESS_TOTAL",
  // Sync health coverage counts. Rendered as their own badges below rather than
  // as clickable category counts, because none of them opens a set of rows.
  "GROUPS_SCANNED",
  "CONTACTS_SCANNED",
  "ACCOUNT_ERRORS",
  "CONNECTOR_FINDINGS",
  "BLOCKERS",
  "HEALABLE",
  "CONNECTOR_NOT_READ",
  "CHECKS_SKIPPED",
]);

const AUDIT_CATEGORIES_COMPARE = new Set([
  "CSV_MATCH",
  "CSV_MISSING_AD",
  "CSV_MAIL_OTHER_ID",
  "CSV_ID_MAIL_MISMATCH",
  "CSV_DUPLICATE_ID_IN_AD",
  "AD_ONLY",
]);

function auditCategoriesForMode(mode = auditRemediationMode) {
  return (AUDIT_MODES[mode] || AUDIT_MODES.ad).categories();
}

function auditSummaryBadgesForRunType(runType = "") {
  if (runType === "cloud_audit") return AUDIT_CATEGORIES_CLOUD;
  if (runType === "ad_recycle_audit") return AUDIT_CATEGORIES_RECYCLE;
  if (runType === "cloud_alias_audit") {
    return new Set([...AUDIT_CATEGORIES_CLOUD_ALIAS_ONLY, "STALE_ONMICROSOFT", "ACTIONABLE", "GRAPH_LAG"]);
  }
  if (runType === "ad_compare") return AUDIT_CATEGORIES_COMPARE;
  if (runType === "sync_health" || runType === "sync_heal") return null;
  if (
    runType === "ad_remediate"
    || runType === "ad_delete"
    || runType === "ad_enable"
    || runType === "cloud_remediate"
    || runType === "cloud_alias_batch_fix"
  ) {
    // Outcome counts (DELETED, DRY_DELETE, FAILED), not audit categories — badge
    // whatever the run reports rather than filtering it to an audit vocabulary.
    return null;
  }
  return AUDIT_CATEGORIES_AD;
}

function formatAuditSummaryLabel(key) {
  return key.replace(/_/g, " ");
}

function isAuditRowSelectable(row) {
  if (!auditRowKey(row)) return false;
  if (row.actionable === false) return false;
  const category = row.category || row.status || "";
  if (category === "GRAPH_LAG" || category === "OU_SUMMARY") return false;

  // Sync findings carry the answer themselves: the scan decided which repairs
  // apply to each row, so a row with none is a finding to read rather than one
  // to tick. Nothing here re-derives that from the category — the reasons live
  // in `sync_errors.py` and this list would be the copy that goes stale.
  if (auditRemediationMode === "sync") {
    return Boolean((row.heal_actions || []).length);
  }

  if (auditRemediationMode === "cloud") {
    if (!row.cloud_id?.trim()) return false;
    if (AUDIT_CATEGORIES_CLOUD_ALIAS_ONLY.has(category)) return false;
    return AUDIT_CATEGORIES_CLOUD.has(category);
  }

  if (auditRemediationMode === "cloud_alias") {
    if (!row.cloud_id?.trim()) return false;
    return AUDIT_CATEGORIES_CLOUD_ALIAS_ONLY.has(category) || category === "STALE_ONMICROSOFT";
  }

  if (auditRemediationMode === "recycle") {
    if (!row.object_guid?.trim()) return false;
    return (row.category || row.status) === "AD_DELETED";
  }

  if (!row.distinguished_name?.trim()) return false;
  if (AUDIT_CATEGORIES_CLOUD_ALIAS_ONLY.has(category) || category === "STALE_ONMICROSOFT") return false;
  return AUDIT_CATEGORIES_AD.has(category);
}

export function getSelectedAuditRowsForAdRemediation() {
  if (auditRemediationMode !== "ad") return [];
  return getSelectedAuditRows().filter((row) => isAuditRowSelectable(row));
}

export function getSelectedAuditRowsForCloudRemediation() {
  if (auditRemediationMode !== "cloud") return [];
  return getSelectedAuditRows().filter((row) => {
    if (!isAuditRowSelectable(row)) return false;
    return (row.category || row.status) !== "SOFT_DELETED";
  });
}

export function getSelectedAuditRowsForCloudRestore() {
  if (auditRemediationMode !== "cloud") return [];
  return getSelectedAuditRows().filter((row) => {
    if (!isAuditRowSelectable(row)) return false;
    return (row.category || row.status) === "SOFT_DELETED";
  });
}

export function getSelectedAuditRowsForAdRestore() {
  if (auditRemediationMode !== "recycle") return [];
  return getSelectedAuditRows().filter((row) => {
    if (!isAuditRowSelectable(row)) return false;
    return (row.category || row.status) === "AD_DELETED";
  });
}

/**
 * Cloud rows that can be switched back on.
 *
 * Anything still present in the tenant — DISABLED being the category that
 * matters. A SOFT_DELETED row is in the recycle bin and needs Restore first;
 * enabling a deleted object is not a thing.
 */
export function getSelectedAuditRowsForCloudEnable() {
  if (auditRemediationMode !== "cloud") return [];
  return getSelectedAuditRows().filter((row) => {
    if (!isAuditRowSelectable(row)) return false;
    return (row.category || row.status) !== "SOFT_DELETED";
  });
}

export function getSelectedAuditRowsForCloudAliasRemediation() {
  if (auditRemediationMode !== "cloud_alias") return [];
  return getSelectedAuditRows().filter((row) => isAuditRowSelectable(row));
}

/** Sync findings that offer at least one repair. */
export function getSelectedAuditRowsForSyncHeal() {
  if (auditRemediationMode !== "sync") return [];
  return getSelectedAuditRows().filter((row) => isAuditRowSelectable(row));
}

export function setAuditUiMode(mode) {
  const config = AUDIT_MODES[mode];
  if (!config) return;
  auditUiMode = mode;
  auditRemediationMode = config.remediationMode || mode;
  updateAuditToolbar();
  updateAuditActionBar();
  updateAuditSelectionCount();
}

function updateAuditToolbar() {
  for (const btn of document.querySelectorAll(".audit-mode-btn")) {
    const active = btn.dataset.auditMode === auditUiMode;
    btn.classList.toggle("workspace-tab-item-active", active);
    btn.setAttribute("aria-selected", String(active));
  }
  const config = AUDIT_MODES[auditUiMode] || AUDIT_MODES.ad;

  // The mode hint is the one-line description of what this scan reads, and the
  // header is the only place it is printed — see the note in the source pane.
  setWorkspaceSubtitle("audit", config.hint);

  for (const group of AUDIT_CONTROL_GROUPS) {
    const element = $(`audit-controls-${group}`);
    if (!element) continue;
    const shown = config.controls === group;
    element.classList.toggle("hidden", !shown);
    // The scan group is laid out by its own classes; the other two are flex
    // columns that only exist while shown.
    if (group !== "scan") element.classList.toggle("flex", shown);
  }

  $("audit-stale-wrap")?.classList.toggle("hidden", !config.staleDays);

  for (const [id, mode] of Object.entries(AUDIT_MODES)) {
    if (!mode.runButton) continue;
    $(mode.runButton)?.classList.toggle("hidden", id !== auditUiMode);
  }

  updateAuditEmptyState(config);
}

/**
 * Point the empty state at the scan that would fill it.
 *
 * The label is read off the mode's own run button rather than kept in a second
 * list here: those two strings drifting apart is exactly the kind of thing
 * nobody notices until the empty state offers a scan by the wrong name.
 * Compare has no single run button — its controls are a file picker and a
 * compare button in their own group — so it gets the sentence and no button.
 */
function updateAuditEmptyState(config) {
  const text = $("audit-empty-text");
  const button = $("audit-empty-run");
  if (!text || !button) return;

  const tab = document.querySelector(`.audit-mode-btn[data-audit-mode="${auditUiMode}"]`);
  const name = tab?.textContent.trim() || "scan";
  const runButton = config.runButton ? $(config.runButton) : null;

  text.textContent = runButton
    ? `${name} has not run yet.`
    : `${name} has not run yet — choose a source CSV in the panel on the left.`;
  button.classList.toggle("hidden", !runButton);
  // Which button to forward the click to, so the handler needs no notion of the
  // current mode and no second copy of the mode table.
  button.dataset.runButton = config.runButton || "";
  if (runButton) button.textContent = runButton.textContent.trim();
}

/** The registered modes, for the wiring test and for anything that enumerates them. */
export function auditModeIds() {
  return Object.keys(AUDIT_MODES);
}

export function auditModeConfig(mode) {
  return AUDIT_MODES[mode] || null;
}

/**
 * The tray, set by app.js once the action registry exists.
 *
 * ui.js decides *when* actions apply — which mode the audit is in, how many rows
 * are ticked — and knows nothing about what any of them do. app.js owns the
 * handlers. Keeping that seam is why this is a setter rather than an import.
 */
let auditTray = null;

export function setAuditTray(tray) {
  auditTray = tray;
  updateAuditActionBar();
}

function updateAuditActionBar() {
  const openJobs = $("audit-open-in-jobs");

  // The tray is shown by selection, not by "there are rows on screen". Eight
  // controls above an empty selection were eight controls offering to do
  // nothing, and half of them wrote to production.
  auditTray?.setMode(auditRemediationMode);
  auditTray?.setSelection(selectedAuditKeys.size);

  if (openJobs) {
    const show = Boolean(lastAuditJobId);
    openJobs.classList.toggle("hidden", !show);
    openJobs.href = "#";
    openJobs.onclick = (event) => {
      event.preventDefault();
      if (lastAuditJobId) {
        window.dispatchEvent(new CustomEvent("warden:open-job", { detail: { jobId: lastAuditJobId } }));
      }
    };
  }
}

function updateAuditRemediationPanels() {
  updateAuditToolbar();
  updateAuditActionBar();
}

function getAuditFilterState() {
  return {
    category: $("audit-category-filter")?.value ?? "",
    search: $("audit-search-filter")?.value.trim().toLowerCase() ?? "",
  };
}

function rowMatchesAuditFilter(row, { category, search }) {
  const rowCategory = row.category || row.status || "";
  if (category && rowCategory !== category) return false;
  if (!search) return true;
  const haystack = [
    rowCategory,
    row.extension_attribute3,
    row.display_name,
    row.sam_account_name,
    row.mail,
    row.user_principal_name,
    row.target_ou,
    row.when_created,
    row.last_logon,
    row.cloud_last_sign_in,
    row.cloud_id,
    row.cloud_only ? "cloud-only" : "",
    row.details,
    row.duplicate_key,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(search);
}

export function getFilteredAuditRows() {
  const filters = getAuditFilterState();
  return auditRows.filter((row) => rowMatchesAuditFilter(row, filters));
}

/**
 * Why a finding cannot be staged, or "" when it can.
 *
 * Text only — `isAuditRowSelectable` remains the single decision, and this
 * deliberately does not re-derive it. The three cases named here are the ones
 * an operator asks about; everything else falls to the general answer rather
 * than growing a second copy of the per-mode rules.
 */
function auditRowUnselectableReason(row) {
  if (isAuditRowSelectable(row)) return "";
  const category = row.category || row.status || "";
  if (category === "OU_SUMMARY") return "A roll-up line, not an account — there is nothing here to act on.";
  if (row.actionable === false) return "The scan marked this finding as not actionable.";
  if (category === "GRAPH_LAG") return "Entra has not caught up with this account yet.";
  return "No remediation in this mode can act on this row.";
}

export function getSelectedAuditRows() {
  const seen = new Set();
  const selected = [];
  for (const row of auditRows) {
    const key = auditRowKey(row);
    if (!key || !selectedAuditKeys.has(key) || seen.has(key)) continue;
    seen.add(key);
    selected.push(row);
  }
  return selected;
}

function syncAuditSelectAllCheckbox() {
  const header = $("audit-select-all");
  if (!header) return;
  const selectable = getFilteredAuditRows().filter(isAuditRowSelectable);
  if (!selectable.length) {
    header.checked = false;
    header.indeterminate = false;
    return;
  }
  const selectedCount = selectable.filter((row) => selectedAuditKeys.has(auditRowKey(row))).length;
  header.checked = selectedCount === selectable.length;
  header.indeterminate = selectedCount > 0 && selectedCount < selectable.length;
}

export function updateAuditSelectionCount() {
  const el = $("audit-selection-count");
  const selected = getSelectedAuditRows().length;
  // Selection is what mounts the tray, so every path that changes it comes
  // through here.
  auditTray?.setMode(auditRemediationMode);
  auditTray?.setSelection(selectedAuditKeys.size);
  // Which actions exist is normally a property of the mode, and the tray reads
  // that from its registry. Sync is the one screen where it is a property of
  // the *selection*: a stalled scheduler and a duplicate proxy address are both
  // sync errors and share no repair. app.js rebuilds the sync entries from this
  // event — ui.js still says only when, not what.
  window.dispatchEvent(
    new CustomEvent("warden:audit-selection", {
      detail: { mode: auditRemediationMode, count: selectedAuditKeys.size },
    }),
  );
  const selectable = getFilteredAuditRows().filter(isAuditRowSelectable).length;
  if (!el) return;
  if (auditRemediationMode === "ad") {
    el.textContent = `${selected} selected (${selectable} actionable with DN)`;
  } else if (auditRemediationMode === "cloud") {
    el.textContent = `${selected} selected (${selectable} with Entra id)`;
  } else if (auditRemediationMode === "cloud_alias") {
    el.textContent = `${selected} selected (${selectable} alias fixes)`;
  } else {
    el.textContent = `${selected} selected`;
  }
}

/**
 * The top-level workspaces, as data.
 *
 * Same shape as AUDIT_MODES and the same reason: this was five pairs of
 * `classList.toggle`, a subtitle map that repeated the ids, and three
 * `if (workspace === x) dispatchEvent` tails. A sixth workspace meant editing
 * five places that named each other nowhere, and a missed one shows as a tab
 * that highlights and reveals nothing.
 *
 * `notify: true` fires `warden:workspace-<id>` on entry, which is how a
 * workspace lazily loads what it needs the first time it is opened.
 */
const WORKSPACES = {
  import: {
    subtitle: "Upload source CSV → preview → import to Active Directory",
  },
  audit: {
    subtitle: "Read-only AD scan — duplicates, stale accounts, OU inventory",
  },
  "user-editor": {
    subtitle: "Browse, look up, and edit accounts — heal, rename, cloud alias fix, bulk actions",
    notify: true,
  },
  licensing: {
    subtitle: "Roster of campus IDs → resolve → assign a Microsoft 365 license",
    notify: true,
  },
  jobs: {
    subtitle: "Job history — spreadsheet reports, filters, export, and actions",
    notify: true,
  },
  settings: {
    subtitle: "Edit config.yaml — OUs, domains, import defaults, sync, and audit options",
    notify: true,
  },
};

/** The registered workspace ids, for the wiring test. */
export function workspaceIds() {
  return Object.keys(WORKSPACES);
}

/**
 * The workspace whose subtitle is currently showing, and the per-workspace
 * detail line that outranks it.
 *
 * A workspace subtitle that never moves is wrong as soon as the workspace has
 * modes: switching AD Audit to Sync health left the header still promising
 * "duplicates, stale accounts, OU inventory", which describes a different scan
 * than the one the pane is set up to run. A mode that has something more
 * specific to say registers it here; anything that does not falls back to the
 * workspace line.
 */
let activeWorkspace = "import";
const workspaceDetail = new Map();

function renderSubtitle() {
  const subtitle = $("app-subtitle");
  if (!subtitle) return;
  subtitle.textContent = workspaceDetail.get(activeWorkspace) || WORKSPACES[activeWorkspace].subtitle;
}

/** Set (or clear, with a falsy text) the mode detail line for one workspace. */
export function setWorkspaceSubtitle(workspace, text) {
  if (!WORKSPACES[workspace]) return;
  if (text) workspaceDetail.set(workspace, text);
  else workspaceDetail.delete(workspace);
  if (workspace === activeWorkspace) renderSubtitle();
}

export function setWorkspace(workspace) {
  const active = WORKSPACES[workspace] ? workspace : "import";

  for (const btn of document.querySelectorAll(".workspace-tab")) {
    btn.classList.toggle("workspace-tab-active", btn.dataset.workspace === active);
  }

  for (const id of Object.keys(WORKSPACES)) {
    const element = $(`workspace-${id}`);
    element?.classList.toggle("hidden", id !== active);
    element?.classList.toggle("flex", id === active);
  }

  activeWorkspace = active;
  renderSubtitle();

  if (WORKSPACES[active].notify) {
    window.dispatchEvent(new CustomEvent(`warden:workspace-${active}`));
  }
}

export function configureAuditPanel(config) {
  const auditCfg = config?.ad_audit || {};
  const searchBase = $("audit-search-base");
  const staleDays = $("audit-stale-days");
  const remediateOu = $("remediate-target-ou");
  const cacheHint = $("audit-cache-hint");
  const cloudAliasHint = $("cloud-alias-audit-hint");
  if (searchBase) searchBase.value = auditCfg.search_base || config?.ad?.base_dn || "";
  if (staleDays && auditCfg.stale_days) staleDays.value = String(auditCfg.stale_days);
  if (remediateOu) remediateOu.value = config?.ous?.student || "";
  if (cacheHint) {
    const scanSec = Number(auditCfg.scan_cache_seconds ?? 600);
    const graphSec = Number(auditCfg.graph_cache_seconds ?? 1800);
    cacheHint.textContent =
      scanSec > 0 || graphSec > 0
        ? `(default: AD ${scanSec}s, Graph ${graphSec}s)`
        : "(caching disabled)";
  }
  if (cloudAliasHint) {
    const graphSec = Number(auditCfg.graph_cache_seconds ?? 1800);
    const graphMin = graphSec >= 60 ? Math.round(graphSec / 60) : null;
    const cacheNote =
      graphSec > 0 && graphMin
        ? `instant repeat runs for ${graphMin} min`
        : graphSec > 0
          ? `instant repeat runs for ${graphSec}s`
          : "no Graph cache";
    cloudAliasHint.textContent =
      `First Entra scan takes about a minute. Leave Fresh pull unchecked for ${cacheNote}.`;
  }
}

function _readSettingControl(control) {
  const path = control.dataset.setting;
  const type = control.dataset.settingType;
  if (!path) return null;
  if (type === "bool") return control.checked;
  if (type === "int") {
    const raw = control.value.trim();
    if (!raw) return null;
    return Number.parseInt(raw, 10);
  }
  if (type === "list") {
    return control.value
      .split(/[\n,]/)
      .map((part) => part.trim())
      .filter(Boolean);
  }
  return control.value;
}

function _writeSettingControl(control, value) {
  const type = control.dataset.settingType;
  if (type === "bool") {
    control.checked = Boolean(value);
    return;
  }
  if (value === null || value === undefined) {
    control.value = "";
    return;
  }
  if (type === "list" && Array.isArray(value)) {
    control.value = value.join(", ");
    return;
  }
  control.value = String(value);
}

export function populateSettingsForm(settings) {
  const form = $("settings-form");
  if (!form || !settings) return;
  for (const control of form.querySelectorAll("[data-setting]")) {
    const path = control.dataset.setting;
    if (path in settings) _writeSettingControl(control, settings[path]);
  }
}

export function collectSettingsUpdates() {
  const form = $("settings-form");
  if (!form) return {};
  const updates = {};
  for (const control of form.querySelectorAll("[data-setting]")) {
    const path = control.dataset.setting;
    updates[path] = _readSettingControl(control);
  }
  return updates;
}

export function applySuggestedOusToSettingsForm(suggestedOus = {}) {
  if (suggestedOus.student) {
    const student = document.querySelector('[data-setting="ous.student"]');
    if (student) student.value = suggestedOus.student;
  }
  if (suggestedOus.staff) {
    const staff = document.querySelector('[data-setting="ous.staff"]');
    if (staff) staff.value = suggestedOus.staff;
  }
}

export function renderAuditSummary(summary, { runType = "" } = {}) {
  const el = $("audit-summary");
  if (!el) return;
  el.innerHTML = "";

  const scanned = summary?.USERS_SCANNED;
  const threshold = summary?.STALE_THRESHOLD_DAYS;
  if (scanned !== undefined) {
    const badge = document.createElement("span");
    badge.className = "summary-badge";
    const thresholdNote = Number.isFinite(Number(threshold)) && Number(threshold) > 0
      ? ` · ${threshold}d stale threshold`
      : "";
    badge.textContent = `${scanned} scanned${thresholdNote}`;
    el.appendChild(badge);
  }

  const excluded = summary?.USERS_EXCLUDED;
  if (excluded > 0) {
    const badge = document.createElement("span");
    badge.className = "summary-badge text-slate-400";
    badge.textContent = `${excluded} excluded from scan`;
    el.appendChild(badge);
  }

  const nonPersonExcluded = summary?.NON_PERSON_EXCLUDED;
  if (nonPersonExcluded > 0) {
    const badge = document.createElement("span");
    badge.className = "summary-badge text-slate-400";
    badge.textContent = `${nonPersonExcluded} non-person excluded`;
    el.appendChild(badge);
  }

  const syncedExcluded = summary?.USERS_SYNCED_EXCLUDED;
  if (syncedExcluded > 0) {
    const badge = document.createElement("span");
    badge.className = "summary-badge text-slate-400";
    badge.textContent = `${syncedExcluded} hybrid-synced skipped`;
    el.appendChild(badge);
  }

  const m365Loaded = summary?.M365_IDENTITIES_LOADED;
  if (m365Loaded > 0 && runType === "ad_audit") {
    const badge = document.createElement("span");
    badge.className = "summary-badge text-slate-400";
    badge.textContent = `${m365Loaded} M365 sign-ins loaded`;
    el.appendChild(badge);
  }

  // What a sync scan actually covered, beside its finding counts. "0 findings"
  // is only meaningful next to how much was looked at — this scan once reported
  // a clean engine because the run-history read had failed, and nothing on
  // screen said so.
  const groups = summary?.GROUPS_SCANNED;
  const contacts = summary?.CONTACTS_SCANNED;
  if (groups > 0 || contacts > 0) {
    const badge = document.createElement("span");
    badge.className = "summary-badge text-slate-400";
    badge.textContent = `${groups || 0} groups · ${contacts || 0} contacts scanned`;
    el.appendChild(badge);
  }

  // Loud, and never quieter than a finding: a check that could not run leaves
  // this report incomplete rather than clean.
  const skipped = summary?.CHECKS_SKIPPED || summary?.CONNECTOR_NOT_READ;
  if (skipped > 0) {
    const badge = document.createElement("span");
    badge.className = "summary-badge feedback-warning";
    badge.textContent = summary?.CHECKS_SKIPPED
      ? `${summary.CHECKS_SKIPPED} check(s) did not run — results incomplete`
      : "Sync host not read — results incomplete";
    badge.title = "Some checks could not run. Findings below are not a clean bill of health.";
    el.appendChild(badge);
  }

  const badgeAllow = auditSummaryBadgesForRunType(runType);
  const entries = Object.entries(summary || {}).filter(([key, value]) => {
    if (AUDIT_SUMMARY_META.has(key)) return false;
    if (typeof value !== "number" || value <= 0) return false;
    if (badgeAllow === null) return true;
    return badgeAllow.has(key);
  });

  // Same contract as the results strip: a count of a category is a way into it.
  for (const [key, value] of entries.sort((a, b) => b[1] - a[1])) {
    const badge = document.createElement("button");
    badge.type = "button";
    badge.className = `summary-badge summary-badge-filter status-${key}`;
    badge.textContent = `${value} ${formatAuditSummaryLabel(key)}`;
    badge.title = `Show only ${formatAuditSummaryLabel(key)} findings`;
    badge.addEventListener("click", () => {
      if (!toggleSelectFilter($("audit-category-filter"), key)) {
        toggleTextFilter($("audit-search-filter"), key);
      }
      applyAuditFilters();
    });
    el.appendChild(badge);
  }
}

function updateAuditCategoryFilter(rows) {
  const select = $("audit-category-filter");
  if (!select) return;
  const current = select.value;
  const allowed = auditCategoriesForMode();
  const categories = [...new Set(
    rows
      .map((row) => row.category || row.status)
      .filter((category) => category && (allowed === null || allowed.has(category))),
  )].sort();
  select.innerHTML = '<option value="">All categories</option>';
  for (const category of categories) {
    const option = document.createElement("option");
    option.value = category;
    option.textContent = category.replace(/_/g, " ");
    select.appendChild(option);
  }
  if (categories.includes(current)) select.value = current;
  else select.value = "";
}

const AUDIT_GRID_KEY = "audit.cols.v1";

/**
 * The audit findings grid, as data.
 *
 * This is the table an operator spends the most time in — thousands of rows,
 * triaged by eye — and it was the one with the least control over its own
 * layout: a fixed header in index.html and no way to widen, reorder or drop a
 * column. The selection checkbox is deliberately not in here; it is chrome
 * rather than a finding, and it must never be draggable or hidden.
 */
const AUDIT_COLUMNS = [
  {
    key: "category",
    label: "Category",
    cls: "text-xs font-medium",
    render: (row) => tagHtml(row.category || row.status || "", {
      active: filterIsActive($("audit-category-filter"), row.category || row.status || ""),
      kind: "category",
    }),
  },
  {
    key: "extension_attribute3",
    label: () => personIdLabel(personIdType),
    cls: "font-mono text-xs",
    render: (row) => escapeHtml(row.extension_attribute3 || ""),
  },
  { key: "display_name", label: "Name", render: (row) => escapeHtml(row.display_name || "") },
  {
    key: "sam_account_name",
    label: "SAM",
    cls: "font-mono text-xs",
    render: (row) => escapeHtml(row.sam_account_name || ""),
  },
  {
    key: "mail",
    label: "Mail / UPN",
    cls: "font-mono text-xs",
    render: (row) => escapeHtml(row.mail || row.user_principal_name || ""),
  },
  {
    key: "target_ou",
    label: "OU",
    cls: "text-xs text-slate-400",
    render: (row) => escapeHtml(row.target_ou || ""),
  },
  {
    key: "when_created",
    label: "Created",
    cls: "text-xs text-slate-400 whitespace-nowrap",
    title: (row) => escapeAttr(row.when_created || ""),
    render: (row) => escapeHtml(formatAuditDateTime(row.when_created)),
  },
  {
    key: "last_logon",
    label: "AD last logon",
    cls: "text-xs text-slate-400 whitespace-nowrap",
    title: (row) => escapeAttr(row.last_logon || ""),
    render: (row) => escapeHtml(formatAuditDaysAgo(row.days_since_logon, row.last_logon)),
  },
  {
    key: "cloud_last_sign_in",
    label: "M365 last sign-in",
    cls: "text-xs text-slate-400 whitespace-nowrap",
    title: (row) => escapeAttr(row.cloud_last_sign_in || ""),
    render: (row) => escapeHtml(formatAuditDaysAgo(row.days_since_cloud_sign_in, row.cloud_last_sign_in)),
  },
  {
    key: "details",
    label: "Details",
    cls: "text-xs text-slate-400",
    sortable: false,
    render: (row) => escapeHtml(row.details || row.stale_alias || ""),
  },
];

/** The header's select-all cell — outside the schema, so it never moves. */
function auditLeadHeaderHtml() {
  return '<th class="grid-col-check px-2 py-2 w-8">'
    + '<input id="audit-select-all" type="checkbox" class="rounded border-slate-600 bg-slate-800" title="Select all" />'
    + "</th>";
}

let auditGridCols = [];

/**
 * Category tags drive the category select.
 *
 * The select is rebuilt from whatever categories the current findings carry, so
 * the value on a tag is always one of its options — but the fallback to the
 * search box is kept anyway, because a category select that has not been
 * repopulated yet would otherwise swallow the click silently.
 */
function wireAuditTagFilters(table) {
  wireTagFilters(table, (value) => {
    if (!toggleSelectFilter($("audit-category-filter"), value)) {
      toggleTextFilter($("audit-search-filter"), value);
    }
    applyAuditFilters();
  });
}

export function applyAuditFilters() {
  const category = $("audit-category-filter")?.value ?? "";
  const search = $("audit-search-filter")?.value.trim().toLowerCase() ?? "";
  const table = document.querySelector("#audit-table");
  const tbody = table?.querySelector("tbody");
  if (!tbody) return;
  wireAuditTagFilters(table);

  auditGridCols = renderGridHead({
    headEl: table.querySelector("thead"),
    gridId: AUDIT_GRID_KEY,
    schema: AUDIT_COLUMNS,
    escape: escapeHtml,
    tableEl: table,
    leadHtml: auditLeadHeaderHtml(),
    onReorder: applyAuditFilters,
  });
  renderColumnMenu({
    container: $("audit-column-menu"),
    gridId: AUDIT_GRID_KEY,
    schema: AUDIT_COLUMNS,
    onChange: applyAuditFilters,
  });
  tbody.innerHTML = "";

  const filtered = auditRows.filter((row) => rowMatchesAuditFilter(row, { category, search }));

  if (!filtered.length) {
    const icon = `<svg class="empty-illustration" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="8" y1="11" x2="14" y2="11"/></svg>`;
    tbody.innerHTML = `<tr><td colspan="${auditGridCols.length + 1}" class="px-3 py-12 text-center text-slate-500">${icon}${
      auditRows.length ? "No findings match the current filters." : "No audit results yet."
    }</td></tr>`;
    syncAuditSelectAllCheckbox();
    return;
  }

  renderRowsChunked(tbody, filtered, buildAuditRow, 8);
  syncAuditSelectAllCheckbox();
  updateAuditSelectionCount();
}

function buildAuditRow(row) {
  const tr = document.createElement("tr");
  const staleLevel = auditRowStalenessLevel(row);
  tr.className = staleLevel
    ? AUDIT_STALE_ROW_CLASS[staleLevel]
    : "hover:bg-slate-800/40";
  const key = auditRowKey(row);
  if (key) {
    tr.dataset.auditKey = key;
    if (key === inspectedAuditKey) tr.classList.add("shell-row-selected");
  }
  const checked = key && selectedAuditKeys.has(key) ? " checked" : "";
  // A row no remediation in this mode can act on gets a checkbox that says so
  // rather than one that lies. It used to be tickable: the header checkbox
  // computed its state from the selectable rows, but select-all staged every
  // row and the count reported every row — so "5 selected" ran against 2, and
  // a selection carrying unactionable rows could leave the tray offering
  // nothing with no explanation on screen. Disabled-with-a-reason is the same
  // rule the gated buttons follow; an absent control is a mystery.
  const blockedReason = key ? auditRowUnselectableReason(row) : "";
  const checkbox = key
    ? `<input type="checkbox" class="audit-row-select rounded border-slate-600 bg-slate-800" data-audit-key="${escapeAttr(key)}"${checked} />`
    : "";
  tr.innerHTML = `<td class="grid-cell grid-col-check">${checkbox}</td>`
    + renderGridCells(auditGridCols, row, AUDIT_GRID_KEY);
  // Through the one painter, not a second copy of it in a template string —
  // a staging checkbox is a gated control like any other, and writing the
  // disabled/dimmed/tooltip body again here is exactly what W4-9 was about.
  const box = tr.querySelector(".audit-row-select");
  if (box) paintGate(box, blockedReason);
  box?.addEventListener("change", (event) => {
    const value = event.target.dataset.auditKey;
    if (!value) return;
    if (event.target.checked) selectedAuditKeys.add(value);
    else selectedAuditKeys.delete(value);
    syncAuditSelectAllCheckbox();
    updateAuditSelectionCount();
  });
  return tr;
}

export function bindAuditSelectionHandlers() {
  // Delegated, because the header is re-rendered from the schema on every
  // filter pass — a listener bound straight to #audit-select-all would be
  // thrown away with the old <thead> the first time anything changed.
  document.querySelector("#audit-table")?.addEventListener("change", (event) => {
    if (!event.target.matches("#audit-select-all")) return;
    const checked = event.target.checked;
    for (const row of getFilteredAuditRows()) {
      const key = auditRowKey(row);
      if (!key) continue;
      // Ticking stages only rows an action can use — the header's own
      // checked/indeterminate state was already computed that way, so this is
      // the half that disagreed. Unticking clears whatever is staged,
      // including anything a mode change left behind.
      if (!checked) selectedAuditKeys.delete(key);
      else if (isAuditRowSelectable(row)) selectedAuditKeys.add(key);
    }
    applyAuditFilters();
  });
}

/**
 * The audit workspace on the shell.
 *
 * Selection and inspection are deliberately two different things. The checkbox
 * column stages rows for a bulk remediation — the thing that moves or disables
 * accounts — and clicking anywhere else in a row only asks "what is this?".
 * Merging them would mean that reading a finding arms it for a live move, which
 * is not a mistake an operator should be able to make with one click.
 */
let auditShell = null;
let inspectedAuditKey = "";

export function initAuditShell() {
  auditShell = initShell({
    name: "audit",
    containerId: "audit-shell",
    sourceId: "audit-toolbar",
    sourceDividerId: "audit-source-divider",
    sourceToggleId: "audit-source-toggle",
    inspectorId: "audit-inspector",
    inspectorDividerId: "audit-inspector-divider",
    inspectorCloseId: "audit-inspector-close",
  });
  auditShell?.onInspectorClose(() => clearInspectedAuditRow());

  // Delegated: the tbody is rebuilt on every filter pass and in chunks, so a
  // listener bound to the rows themselves would only ever see the first batch.
  document.querySelector("#audit-table")?.addEventListener("click", (event) => {
    if (event.target.closest("input, a, button, label, .grid-col-resize")) return;
    const tr = event.target.closest("tr[data-audit-key]");
    if (!tr) return;
    const key = tr.dataset.auditKey;
    if (key === inspectedAuditKey) {
      auditShell?.closeInspector();
      return;
    }
    inspectAuditRow(key);
  });
}

function clearInspectedAuditRow() {
  inspectedAuditKey = "";
  document
    .querySelectorAll("#audit-table tr.shell-row-selected")
    .forEach((tr) => tr.classList.remove("shell-row-selected"));
}

function inspectAuditRow(key) {
  const row = auditRows.find((candidate) => auditRowKey(candidate) === key);
  if (!row || !auditShell) return;
  clearInspectedAuditRow();
  inspectedAuditKey = key;
  document
    .querySelector(`#audit-table tr[data-audit-key="${CSS.escape(key)}"]`)
    ?.classList.add("shell-row-selected");
  auditShell.openInspector(renderAuditInspector(row));
}

/** Close the inspector — a fresh scan's rows are not the row being read. */
export function closeAuditInspector() {
  auditShell?.closeInspector({ notify: false });
  clearInspectedAuditRow();
}

function inspectorField(label, value, { mono = false } = {}) {
  if (value == null || value === "") return "";
  return `<div class="shell-field"><dt>${escapeHtml(label)}</dt>`
    + `<dd${mono ? ' class="font-mono"' : ""}>${escapeHtml(String(value))}</dd></div>`;
}

/**
 * What each heal action is, keyed by id — served by `GET /api/ad/sync/heal-actions`.
 *
 * Deliberately not a literal in this file. The label and the explanation an
 * operator agrees to are written next to the code that runs the repair, so a
 * changed repair cannot leave a stale description on screen.
 */
let syncHealCatalog = {};

export function setSyncHealCatalog(actions) {
  syncHealCatalog = Object.fromEntries((actions || []).map((action) => [action.id, action]));
}

export function syncHealAction(id) {
  return syncHealCatalog[id] || null;
}

function renderSyncFindingDetail(row) {
  const section = document.createElement("div");
  section.className = "mt-3 flex flex-col gap-2 text-xs";

  if (row.reason) {
    const reason = document.createElement("p");
    reason.className = "theme-text-dim";
    reason.textContent = row.reason;
    section.appendChild(reason);
  }

  const actions = row.heal_actions || [];
  if (actions.length) {
    const heading = document.createElement("p");
    heading.className = "section-label";
    heading.textContent = "Repairs offered";
    const list = document.createElement("ul");
    list.className = "flex flex-col gap-1.5";
    for (const id of actions) {
      const action = syncHealAction(id);
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.className = "font-semibold";
      name.textContent = action?.label || id;
      const detail = document.createElement("p");
      detail.className = "theme-text-dim";
      detail.textContent = action?.detail || action?.summary || "";
      li.append(name, detail);
      list.appendChild(li);
    }
    // Read here, run from the tray: reading a finding must not stage it, which
    // is the same rule the grid's checkboxes follow.
    const note = document.createElement("p");
    note.className = "theme-text-dim";
    note.textContent = "Tick the row and use the action bar to run one.";
    section.append(heading, list, note);
  }

  const steps = row.manual_steps || [];
  if (steps.length) {
    const heading = document.createElement("p");
    heading.className = "section-label";
    heading.textContent = actions.length ? "If that does not clear it" : "What clears this";
    const list = document.createElement("ol");
    list.className = "ml-4 flex list-decimal flex-col gap-1 theme-text-dim";
    for (const step of steps) {
      const li = document.createElement("li");
      li.textContent = step;
      list.appendChild(li);
    }
    section.append(heading, list);
  }
  return section;
}

function renderAuditInspector(row) {
  const wrap = document.createElement("div");
  const category = row.category || row.status || "";
  const dn = row.distinguished_name || "";
  const cloudId = row.cloud_id || "";

  wrap.innerHTML = `
    <div class="shell-field">
      <p class="text-sm font-semibold text-slate-100">${escapeHtml(row.display_name || "(no name)")}</p>
      <p class="mt-1">${tagHtml(category, { filter: null })}</p>
    </div>
    <dl class="flex flex-col gap-2.5">
      ${inspectorField(personIdLabel(personIdType), row.extension_attribute3, { mono: true })}
      ${inspectorField("SAM", row.sam_account_name, { mono: true })}
      ${inspectorField("Mail / UPN", row.mail || row.user_principal_name, { mono: true })}
      ${inspectorField("OU", row.target_ou)}
      ${inspectorField("Created", formatAuditDateTime(row.when_created))}
      ${inspectorField("AD last logon", formatAuditDaysAgo(row.days_since_logon, row.last_logon))}
      ${inspectorField("M365 last sign-in", formatAuditDaysAgo(row.days_since_cloud_sign_in, row.cloud_last_sign_in))}
      ${inspectorField("Details", row.details || row.stale_alias)}
      ${inspectorField("DN", dn, { mono: true })}
    </dl>`;

  // A sync error's whole value is the explanation: the grid says "Duplicate
  // proxy address", and what an operator needs before touching anything is why
  // that stops the export and which repair clears it. The row already carries
  // both, written where the classification is.
  if (row.reason || (row.manual_steps || []).length || (row.heal_actions || []).length) {
    wrap.appendChild(renderSyncFindingDetail(row));
  }

  if (auditRemediationMode === "sync") {
    const guide = document.createElement("div");
    mountSyncRemediation(guide, row);
    wrap.appendChild(guide);
  }

  // The handoff the audit grid never had: a finding names an account, and the
  // place to actually fix one account is the Users workspace.
  if (dn || cloudId) {
    const open = document.createElement("button");
    open.type = "button";
    open.className = "btn btn-secondary mt-1 w-full";
    open.textContent = "Open in Users";
    open.addEventListener("click", () => {
      window.dispatchEvent(
        new CustomEvent("warden:open-user", { detail: { dn, cloudId } }),
      );
    });
    wrap.appendChild(open);
  }
  return wrap;
}

export function renderAuditResults(data) {
  auditRows = data.rows || [];
  lastAuditJobId = data.job_id || "";
  if (data.run_type === "cloud_audit" || data.run_type === "cloud_remediate") {
    auditRemediationMode = "cloud";
    auditUiMode = "cloud";
  } else if (data.run_type === "cloud_alias_audit" || data.run_type === "cloud_alias_batch_fix") {
    auditRemediationMode = "cloud_alias";
    auditUiMode = "cloud_alias";
  } else if (data.run_type === "ad_recycle_audit") {
    auditRemediationMode = "recycle";
    auditUiMode = "recycle";
  } else if (data.run_type === "sync_health" || data.run_type === "sync_heal") {
    auditRemediationMode = "sync";
    auditUiMode = "sync";
  } else if (data.run_type === "ad_compare") {
    auditRemediationMode = "ad";
    auditUiMode = "compare";
  } else {
    auditRemediationMode = "ad";
    auditUiMode = "ad";
  }
  updateAuditRemediationPanels();
  const fromSummary = Number(data.summary?.STALE_THRESHOLD_DAYS);
  const fromInput = Number($("audit-stale-days")?.value);
  auditStaleThresholdDays = (
    Number.isFinite(fromSummary) && fromSummary > 0
      ? fromSummary
      : Number.isFinite(fromInput) && fromInput > 0
        ? fromInput
        : 365
  );
  const legend = $("audit-recent-legend");
  if (legend) {
    legend.classList.toggle("hidden", !auditRows.length);
    legend.title = `Yellow = past ${auditStaleThresholdDays}d; orange = 1.5×; red = 2×+ (STALE uses same scale)`;
  }
  selectedAuditKeys = new Set();
  closeAuditInspector();
  renderAuditSummary(data.summary || countStatuses(auditRows), { runType: data.run_type || "" });
  updateAuditCategoryFilter(auditRows);
  applyAuditFilters();
  renderAuditReportLinks(data);
  setDebugOutput(data);
}

function renderAuditReportLinks(data) {
  const el = $("audit-report-links");
  if (!el) return;
  el.innerHTML = "";
  const urls = data.report_urls || {};
  for (const [key, url] of Object.entries(urls)) {
    const link = document.createElement("a");
    link.href = url;
    link.className = "report-link";
    link.textContent = data.report_details?.[key]?.label || key.replace(/_/g, " ");
    link.setAttribute("download", "");
    el.appendChild(link);
  }
}

export function displayAuditJobResult(data) {
  setWorkspace("audit");
  renderAuditResults(data);
}

export function countStatuses(rows) {
  return rows.reduce((acc, row) => {
    const key = row.category || row.status || "UNKNOWN";
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});
}

export function displayJobResult(data) {
  const rows = data.rows || data.planned_rows || [];
  const userType =
    data.user_type ||
    rows.find((row) => row.user_type)?.user_type ||
    $("user-type")?.value ||
    "student";
  updatePersonIdLabels(userType);
  renderRows(rows);
  renderSummary(data.summary || countStatuses(rows));
  renderReportLinks(data);
  updateAssignLicensesButton(data);
  setDebugOutput(data);
}

function formatJobWhen(createdAt) {
  if (!createdAt) return "Unknown time";
  return new Date(createdAt).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function formatJobSummary(summary) {
  if (!summary || !Object.keys(summary).length) return "No rows";
  return Object.entries(summary)
    .map(([key, value]) => `${value} ${key}`)
    .join(", ");
}

function runTypeLabel(job) {
  if (job.run_type === "ad_audit") return "AD audit";
  if (job.run_type === "ad_compare") return "CSV compare";
  if (job.run_type === "name_lookup") return "Name lookup";
  if (job.run_type === "ad_remediate") return "Remediation";
  if (job.run_type === "ad_delete") return job.dry_run ? "AD delete (dry run)" : "AD delete";
  if (job.run_type === "ad_enable") return job.dry_run ? "AD enable (dry run)" : "AD enable";
  if (job.run_type === "cloud_alias_audit") return "Cloud alias audit";
  if (job.run_type === "cloud_alias_batch_fix") return "Cloud alias fix";
  if (job.run_type === "cloud_audit") return "Full cloud audit";
  if (job.run_type === "ad_recycle_audit") return "AD Recycle Bin audit";
  if (job.run_type === "ad_recycle_restore") return job.dry_run ? "AD restore (dry run)" : "AD restore";
  if (job.run_type === "cloud_remediate") return "Cloud remediation";
  if (job.run_type === "user_create") return job.dry_run ? "Create user (dry run)" : "Create user";
  if (job.run_type === "preview") return "Preview";
  if (job.run_type === "adsync") return "AD sync";
  if (job.dry_run) return "Dry run";
  return "Live import";
}

export function renderJobHistory(jobs, { activeJobId = "", onSelect } = {}) {
  const el = $("job-history");
  if (!el) return;
  el.innerHTML = "";

  if (!jobs?.length) {
    el.innerHTML = '<p class="px-2 py-3 text-center text-[11px] text-slate-600">No reports yet.</p>';
    return;
  }

  for (const job of jobs) {
    const item = document.createElement("article");
    item.className = `history-item${job.job_id === activeJobId ? " history-item-active" : ""}`;

    const files =
      job.run_type === "ad_audit"
        ? job.target_ou || "AD scan"
        : job.run_type === "name_lookup"
          ? job.target_ou || "Name lookup"
        : job.run_type === "ad_compare"
          ? (job.source_files || []).join(", ") || "CSV compare"
          : job.run_type === "ad_remediate"
            ? job.target_ou || "Remediation"
            : (job.source_files || []).join(", ") || "—";
    const headline = document.createElement("button");
    headline.type = "button";
    headline.className = "history-item-main w-full text-left";
    headline.innerHTML = `
      <div class="flex items-center justify-between gap-2">
        <span class="history-item-type">${escapeHtml(runTypeLabel(job))}</span>
        <span class="history-item-time">${escapeHtml(formatJobWhen(job.created_at))}</span>
      </div>
      <p class="history-item-summary">${escapeHtml(formatJobSummary(job.summary))}</p>
      <p class="history-item-files" title="${escapeHtml(files)}">${escapeHtml(files)}</p>
    `;
    headline.addEventListener("click", () => onSelect?.(job.job_id));

    const links = document.createElement("div");
    links.className = "history-item-links";
    for (const [key, url] of Object.entries(job.report_urls || {})) {
      const link = document.createElement("a");
      link.href = url;
      link.className = "history-item-link";
      link.textContent = job.report_details?.[key]?.label || key.replace(/_/g, " ");
      link.setAttribute("download", "");
      link.addEventListener("click", (event) => event.stopPropagation());
      links.appendChild(link);
    }

    item.appendChild(headline);
    item.appendChild(links);
    el.appendChild(item);
  }
}
