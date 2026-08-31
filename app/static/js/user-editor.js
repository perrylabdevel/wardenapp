/**
 * User editor workspace — lookup, edit, proxy heal, rename.
 */

import { initShell } from "./shell.js";
import {
  initUserInspector,
  renderUserTabs,
  resetUserDirtyBaseline,
} from "./user-inspector.js";
import {
  cloudCheckAdUser,
  createAdUser,
  deleteAdAccounts,
  editAdUser,
  enableAdAccounts,
  fetchAdUserDetail,
  fetchCreateTemplate,
  fetchBannerEmailStatus,
  fetchDuplicateCampusIds,
  fixCloudAlias,
  linkSyncAnchor,
  diagnoseSync,
  getAuthPhone,
  healAdUserProxies,
  migrateStudentPilot,
  planAdUserCreate,
  postBannerStudentEmail,
  removeDeletedObject,
  renameAdUser,
  resetAdUserPassword,
  runRemediation,
  searchAdUsers,
  setAuthPhone,
} from "./api.js";
import {
  CONFIRMED,
  DRY_RUN,
  accountRows,
  confirmAction,
  showCopyFallback,
} from "./confirm-dialog.js";
import {
  $,
  applyAccountDeleteGate,
  applyPermissionGate,
  applySsoSendGate,
  runJobActivity,
  runWithActivity,
  showToast,
  ssoSendFromAddress,
  withLoading,
} from "./ui.js";
import { renderAccountRail } from "./account-actions.js";
import { onDirectoryShown, wireDirectory } from "./directory.js";
import { registerRestoreOuSelect } from "./restore-ou.js";
import {
  readSsoOptions,
  resetSsoControls,
  runSsoDispatch,
  wireSsoAddressMode,
} from "./sso-dispatch.js";
import { onSnapshotRefreshed, publishSnapshot } from "./system-rail.js";
import { escapeHtml, formatRelativeAge } from "./format.js";
import { searchAdRecycleBin } from "./api-recycle.js";
import { openAdRecycleSearch } from "./recycle-bin-loader.js";

let currentUser = null;
let createPlan = null;
let pilotPreviewRow = null;
// What /api/banner/student-email/status answered at load. Null until asked.
let bannerStatus = null;
// The dry-run the Post button is armed by, and the exact ID and address it was
// run for. Held together so a preview can never authorise a different write
// than the one it previewed — see `bannerPreviewMatches`.
let bannerPreview = null;

/**
 * Whether the account pane is showing, as a fact this module owns.
 *
 * Read by `setUserEditorMode`, which has to hide the pane for Create and put it
 * back afterwards. It cannot ask the DOM: Create has already hidden the column
 * by the time the next mode switch runs, so the DOM only remembers the last
 * thing Create did, not what the operator had open before it.
 */
let detailOpen = false;

// Signature of the edit form as it was last loaded. Anything different means the
// operator has typed changes that navigating away would silently discard.
let editBaseline = null;

const RECENT_KEY = "warden.users.recent.v1";
const RECENT_LIMIT = 8;

function collectUpdates() {
  const updates = {};
  for (const control of document.querySelectorAll("[data-user-field]")) {
    const key = control.dataset.userField;
    if (!key) continue;
    if (control.dataset.userType === "bool") {
      updates[key] = control.checked;
    } else {
      updates[key] = control.value.trim();
    }
  }
  return updates;
}

// ---------- unsaved-change guard ----------

function editSignature() {
  return JSON.stringify(collectUpdates());
}

function isEditDirty() {
  return editBaseline !== null && editSignature() !== editBaseline;
}

/**
 * The attributes this save would actually change, as before/after pairs.
 *
 * The edit form posts every field it holds, changed or not, so the request body
 * is no guide to what an operator is about to alter. Diffing the controls
 * against the loaded account is — and it is what the confirmation dialog shows
 * in place of the old "Apply attribute changes to Active Directory?".
 */
function pendingEditDiff() {
  if (!currentUser) return [];
  const diff = [];
  for (const control of document.querySelectorAll("[data-user-field]")) {
    const key = control.dataset.userField;
    if (!key) continue;
    const isBool = control.dataset.userType === "bool";
    const before = isBool ? Boolean(currentUser[key]) : (currentUser[key] ?? "");
    const after = isBool ? control.checked : control.value.trim();
    if (String(before) === String(after)) continue;

    // Prefer the field's own label over the raw attribute name — an operator
    // reads "Given name", not "given_name".
    const label = control.id
      ? document.querySelector(`label[for="${control.id}"]`)?.textContent?.trim()
      : "";
    diff.push({
      label: label || key,
      from: String(before) || "—",
      to: String(after) || "—",
    });
  }
  return diff;
}

//: Every text field in the create form. Named once because two things read it —
//: "is this dirty?" and "clear it" — and a field in one list but not the other
//: is either unsaved work nobody is warned about or a value that outlives the
//: form. The password belongs in both: it is typed work, and it must not carry
//: over to whoever is created next.
const CREATE_FIELD_IDS = [
  "ue-create-given",
  "ue-create-surname",
  "ue-create-id",
  "ue-create-ucid",
  "ue-create-mail-override",
  "ue-create-password",
];

function isCreateDirty() {
  if ($("user-editor-create-panel")?.classList.contains("hidden")) return false;
  return CREATE_FIELD_IDS.some((id) => ($(id)?.value || "").trim());
}

/** Put the edit fields back to the loaded account's values, without re-fetching. */
function revertEditForm() {
  if (!currentUser) return;
  for (const control of document.querySelectorAll("[data-user-field]")) {
    const value = currentUser[control.dataset.userField];
    if (control.dataset.userType === "bool") control.checked = Boolean(value);
    else control.value = value ?? "";
  }
  editBaseline = editSignature();
}

function clearCreateForm() {
  for (const id of CREATE_FIELD_IDS) {
    const control = $(id);
    if (control) control.value = "";
  }
  // Back to dots as well as empty: generating reveals the field, and that must
  // not outlive the account it was generated for.
  const password = $("ue-create-password");
  if (password) password.type = "password";
}

/** True when it is safe to navigate away — prompts only if edits would be lost.
 *
 * Confirming actually discards. Leaving the typed values in place would keep the
 * form dirty and re-prompt on every later navigation.
 */
async function confirmLeaveEdits() {
  if (isEditDirty()) {
    const who = currentUser?.display_name || currentUser?.sam_account_name || "this account";
    const choice = await confirmAction({
      title: "Discard unsaved changes",
      tier: "low",
      intent: `Edits typed against ${who} have not been applied to Active Directory.`,
      confirmLabel: "Discard changes",
      // Not an action confirmation, so the admin suppression toggle leaves it
      // alone: confirming here destroys typed work with no job and no undo.
      suppressible: false,
    });
    if (choice !== CONFIRMED) return false;
    revertEditForm();
    return true;
  }
  if (isCreateDirty()) {
    const choice = await confirmAction({
      title: "Discard the create form",
      tier: "low",
      intent: "The details typed into the create form have not been submitted.",
      confirmLabel: "Discard details",
      suppressible: false,
    });
    if (choice !== CONFIRMED) return false;
    clearCreateForm();
    return true;
  }
  return true;
}

// ---------- recently viewed ----------

function loadRecentUsers() {
  try {
    const parsed = JSON.parse(localStorage.getItem(RECENT_KEY));
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function rememberRecentUser(user) {
  const entry = {
    label: user.display_name || user.sam_account_name || user.user_principal_name || "Account",
    dn: user.distinguished_name || "",
    cloudId: user.cloud_id || "",
    sam: user.sam_account_name || "",
  };
  if (!entry.dn && !entry.cloudId) return;
  const key = entry.dn || entry.cloudId;
  const rest = loadRecentUsers().filter((item) => (item.dn || item.cloudId) !== key);
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify([entry, ...rest].slice(0, RECENT_LIMIT)));
  } catch {
    /* storage unavailable — history just won't persist */
  }
  renderRecentUsers();
}

function renderRecentUsers() {
  const wrap = $("user-editor-recent");
  const list = $("user-editor-recent-list");
  if (!wrap || !list) return;
  const recent = loadRecentUsers();
  // Toggle both, the way setWorkspace does — `hidden` and `flex` are competing
  // display utilities, so relying on stylesheet order would be fragile.
  wrap.classList.toggle("hidden", !recent.length);
  wrap.classList.toggle("flex", recent.length > 0);
  list.innerHTML = "";
  for (const entry of recent) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-secondary text-[11px]";
    btn.textContent = entry.label;
    btn.title = entry.dn || `Cloud-only · ${entry.cloudId}`;
    btn.addEventListener("click", async () => {
      if (!(await confirmLeaveEdits())) return;
      setUserEditorMode("find");
      loadUser({ dn: entry.dn, cloudId: entry.cloudId }).catch((err) => showToast(String(err), "error"));
    });
    list.appendChild(btn);
  }
}

// ---------- deep links ----------

/** Reflect the loaded account in the URL so it can be linked and survives reload. */
function writeUserUrl(user) {
  const params = new URLSearchParams();
  params.set("workspace", "users");
  if (user?.cloud_id) params.set("cloud_id", user.cloud_id);
  else if (user?.distinguished_name) params.set("dn", user.distinguished_name);
  else return;
  window.history.replaceState({}, "", `${window.location.pathname}?${params}`);
}

/** Switch the Users workspace to a named mode from outside this module. */
export function openUsersMode(mode) {
  if (mode === "recycle") {
    openAdRecycleSearch();
    return;
  }
  switchUserEditorMode(mode).catch((err) => showToast(String(err), "error"));
}

/** Open the account named in the query string, if there is one.
 *
 * The mode is left alone: the detail column is beside the master panel, so
 * whatever list you came from — directory, search, lookup — stays on screen.
 * Create is the one exception, since it hides the detail column.
 */
export async function openUserFromUrl({ dn = "", cloudId = "" } = {}) {
  if (!dn && !cloudId) return false;
  if (!$("user-editor-create-panel")?.classList.contains("hidden")) {
    setUserEditorMode("find");
  }
  await loadUser({ dn, cloudId });
  return true;
}

function collectKeepAliases() {
  const keepStale = $("ue-keep-stale-aliases")?.checked;
  if (!keepStale || !currentUser?.proxy_diff?.entries) return [];
  return currentUser.proxy_diff.entries
    .filter((entry) => entry.status === "stale")
    .map((entry) => entry.address);
}

function userRef(match) {
  if (match?.cloud_id) return { cloudId: match.cloud_id };
  return { dn: match.distinguished_name };
}

function currentUserRef() {
  if (!currentUser) return {};
  if (currentUser.cloud_id) return { cloudId: currentUser.cloud_id };
  return { distinguishedName: currentUser.distinguished_name };
}

function formatPasswordLastSet(value) {
  const raw = String(value || "").trim();
  if (!raw) return "—";
  if (raw === "Must change at next logon") return raw;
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

function populateForm(user) {
  currentUser = user;
  const detail = $("user-editor-detail");
  detail?.classList.remove("hidden");
  // The pane itself is what appears — there is no "select an account"
  // placeholder to hide any more, because an empty pane is simply not shown.
  detailOpen = true;
  usersShell?.openInspector();

  const cloudOnly = Boolean(user.cloud_only);
  document.querySelectorAll(".ue-onprem-only").forEach((el) => {
    el.classList.toggle("hidden", cloudOnly);
  });

  $("user-editor-title").textContent = user.display_name || user.sam_account_name || "User detail";
  const subtitle = user.distinguished_name
    || (user.cloud_id ? `Cloud-only · ${user.cloud_id}` : user.user_principal_name || "");
  $("user-editor-subtitle").textContent = subtitle;

  const pill = $("user-editor-enabled-pill");
  if (pill) {
    pill.className = `status-pill ${user.enabled ? "status-pill-ok" : "status-pill-error"}`;
    pill.textContent = user.enabled ? "Enabled" : "Disabled";
  }

  for (const control of document.querySelectorAll("[data-user-field]")) {
    const key = control.dataset.userField;
    const value = user[key];
    if (control.dataset.userType === "bool") {
      control.checked = Boolean(value);
    } else {
      control.value = value ?? "";
    }
  }

  $("ue-read-ou").textContent = user.ou || "—";
  $("ue-read-guid").textContent = user.object_guid || "—";
  $("ue-read-created").textContent = user.when_created || "—";
  $("ue-read-password-set").textContent = formatPasswordLastSet(user.password_last_set);
  $("ue-read-logon").textContent = user.last_logon || "—";

  renderProxyDiff(user.proxy_diff);
  resetPilotPanel(user);
  resetBannerPanel(user);
  resetAccountActionInputs();
  renderLifecyclePanel(user);
  // After renderLifecyclePanel, never before: the rail mirrors the gates that
  // call applies, so rendering it first would copy last account's answers.
  renderAccountRail(user);
  resetCloudCheck();

  // Re-baseline after every load, including the reloads that follow a live
  // mutation — those are saved changes, not unsaved ones.
  editBaseline = editSignature();

  // After the .ue-onprem-only toggles above: which tabs apply is a property of
  // the account, and a cloud-only record has no on-prem panels to put in them.
  renderUserTabs();
  resetUserDirtyBaseline();
}

/**
 * Empty every action input in the inspector, because the account changed.
 *
 * The account card is one pane that different people flow through, and the
 * fields in it split cleanly in two. The attribute fields are *about* the
 * record and are rewritten from it on every load — `[data-user-field]`, above.
 * These are the other kind: nothing reads them off the account, so nothing put
 * them back, and they sat there holding the last person's answers.
 *
 * That is a correctness problem rather than an untidiness one. Each of these
 * arms an action against whoever is on screen now:
 *
 * * the SSO address — the reported case: a handout addressed to the student
 *   before this one;
 * * the MFA phone — a number typed for someone else, one click from being
 *   written onto this account's Entra record, and anyone holding that number
 *   can then complete this person's MFA;
 * * the reset password — a value typed for someone else, one click from being
 *   set on this account, and displayed nowhere, so nothing gives it away;
 * * the restore OU — the previous account's destination, applied to this one;
 * * keep-stale-aliases — a per-account judgement about that account's proxies.
 *
 * Everything here therefore resets to its *inert* value: no address, no phone,
 * "leave in current OU", nothing kept. `ue-sync-after-heal` is deliberately not
 * in this list — it says how the operator likes to run a heal, which is about
 * them and not about the account, and it is the same answer for the next one.
 */
function resetAccountActionInputs() {
  resetSsoControls({
    selectId: "ue-sso-mode",
    addressId: "ue-sso-address",
    addressWrapId: "ue-sso-address-wrap",
    newAccountId: "ue-sso-new-account",
    attachPdfId: "ue-sso-attach-pdf",
  });
  // Cleared here rather than in `renderAuthPhone`, which runs later and only on
  // the path where the Graph lookup answered — a lookup that fails must not
  // leave the previous account's number in an armed box.
  const phone = $("ue-auth-phone-input");
  if (phone) phone.value = "";
  const enableOu = $("ue-enable-ou");
  // "" is the "Leave in current OU" option every restore select carries.
  if (enableOu) enableOu.value = "";
  const keepStale = $("ue-keep-stale-aliases");
  if (keepStale) keepStale.checked = false;
  // A password typed for the last person is the worst of these to leave armed:
  // one click sets it on whoever is on screen now, and nothing displays it, so
  // there is no way to notice it is still there. Back to the standard formula.
  const passwordMode = $("ue-password-mode");
  if (passwordMode) passwordMode.value = "formula";
  const passwordInput = $("ue-password-input");
  if (passwordInput) {
    passwordInput.value = "";
    // Back to dots as well as empty: a generated password reveals the field,
    // and that must not outlive the account it was generated for.
    passwordInput.type = "password";
  }
  $("ue-password-wrap")?.classList.add("hidden");
  const forceChange = $("ue-password-force");
  if (forceChange) forceChange.checked = false;
}

function resetPilotPanel(user) {
  pilotPreviewRow = null;
  const panel = $("ue-pilot-panel");
  if (!panel) return;
  const info = user?.student_pilot;
  const eligible = Boolean(info?.eligible) && !user?.cloud_only;
  panel.classList.toggle("hidden", !eligible);
  $("ue-pilot-preview")?.classList.add("hidden");
  const migrateBtn = $("ue-pilot-migrate-btn");
  if (migrateBtn) migrateBtn.disabled = true;
  if (!eligible) return;
  const legacy = info.legacy_address || user.mail || user.user_principal_name || "";
  const intro = $("ue-pilot-intro");
  if (intro) {
    intro.textContent =
      `Legacy student ${legacy} can migrate to a @${info.pilot_domain} identity. ` +
      "The old address is kept as a secondary alias; sign-in becomes the new UPN. Dry-run first.";
  }
}

// ---------- Banner (SIS) student email ----------

/**
 * Ask once whether this install can post to Banner at all.
 *
 * A failure here is not an error to show: an install with no Banner access is
 * the normal case, and the panel simply stays hidden. Only a positive answer
 * turns it on.
 */
async function loadBannerStatus() {
  try {
    bannerStatus = await fetchBannerEmailStatus();
  } catch {
    bannerStatus = null;
  }
}

/** The ID and address a preview was run for, so a stale one cannot arm a post. */
function bannerPreviewMatches() {
  if (!bannerPreview) return false;
  const id = ($("ue-banner-id")?.value || "").trim().toUpperCase();
  const email = ($("ue-banner-email")?.value || "").trim().toLowerCase();
  return bannerPreview.studentId === id && bannerPreview.emailAddress === email;
}

/**
 * Enable the live Post button only while a dry-run for exactly what is in the
 * boxes is on screen. Editing the address after previewing disarms it, because
 * the plan shown — which row would be ended, which address loses the preferred
 * flag — was computed for a different address and may not hold for this one.
 */
function syncBannerPostButton() {
  const button = $("ue-banner-post-btn");
  if (!button) return;
  const armed = bannerPreviewMatches();
  button.disabled = !armed;
  if (!armed) {
    $("ue-banner-preview")?.classList.add("hidden");
    button.title = "Run a dry-run for this address first";
    return;
  }
  applyPermissionGate(button, "user.update", {
    enabledTitle: "Write this address onto the student's Banner record",
    roleHint: "Observer and above",
    commits: true,
  });
}

/**
 * Point the panel at the account on screen, or explain why it cannot act.
 *
 * Everything here is per-account and therefore reset on every load, for the
 * reason `resetAccountActionInputs` gives: the address box arms a write against
 * whoever is on screen now, and a value left from the last student would post
 * their address onto this student's Banner record.
 */
function resetBannerPanel(user) {
  bannerPreview = null;
  const panel = $("ue-banner-panel");
  if (!panel) return;

  const configured = bannerStatus?.configured && !user?.cloud_only;
  panel.classList.toggle("hidden", !configured);
  $("ue-banner-preview")?.classList.add("hidden");
  if (!configured) return;

  const studentId = (user?.extension_attribute3 || "").trim();
  const idInput = $("ue-banner-id");
  if (idInput) idInput.value = studentId;
  const emailInput = $("ue-banner-email");
  if (emailInput) emailInput.value = (user?.mail || "").trim();

  const target = $("ue-banner-target");
  if (target) {
    const code = bannerStatus.email_type_code || "?";
    target.textContent = `${code} on ${bannerStatus.dsn || bannerStatus.endpoint_url || "Banner"}`;
  }

  // A student with no campus ID cannot be matched to a Banner person at all,
  // and an empty ID must never be sent — SPRIDEN would either miss or, worse,
  // match something unintended. Say so instead of offering a dead button.
  const blocked = $("ue-banner-blocked");
  const form = $("ue-banner-form");
  if (studentId) {
    blocked?.classList.add("hidden");
    form?.classList.remove("hidden");
  } else {
    if (blocked) {
      blocked.textContent =
        "This account has no campus ID (extensionAttribute3), so there is nothing to match "
        + "it to in Banner. Set the ID on the Identity tab first.";
      blocked.classList.remove("hidden");
    }
    form?.classList.add("hidden");
  }

  applyPermissionGate($("ue-banner-dry-btn"), "user.update", {
    enabledTitle: "Show what posting this address would do in Banner — writes nothing",
    roleHint: "Observer and above",
  });
  syncBannerPostButton();
}

function renderBannerPreview(job, { studentId, emailAddress }) {
  const row = job.rows?.[0] || {};
  const failed = row.status === "FAILED";
  bannerPreview = failed ? null : { studentId, emailAddress, row };

  $("ue-banner-preview")?.classList.remove("hidden");
  const status = $("ue-banner-status");
  if (status) {
    status.textContent = `${row.status || "?"} — ${row.message || ""}`.trim();
    status.className = failed ? "mb-2 feedback-warning" : "mb-2 text-slate-300";
  }
  const list = (value) => (Array.isArray(value) && value.length ? value.join(", ") : "—");
  $("ue-banner-pidm").textContent = row.pidm ?? "—";
  $("ue-banner-code").textContent = row.email_type || "—";
  $("ue-banner-old").textContent = row.old_email || "(none on this code)";
  $("ue-banner-new").textContent = row.new_email || "—";
  $("ue-banner-superseded").textContent = list(row.superseded_emails);
  $("ue-banner-preferred").textContent = list(row.preferred_cleared);
  syncBannerPostButton();
  return row;
}

function bannerInputs() {
  const studentId = ($("ue-banner-id")?.value || "").trim().toUpperCase();
  const emailAddress = ($("ue-banner-email")?.value || "").trim().toLowerCase();
  if (!studentId) throw new Error("This account has no campus ID to match in Banner.");
  if (!emailAddress) throw new Error("Enter the address to post to Banner.");
  return { studentId, emailAddress };
}

async function handleBannerDryRun(button) {
  const { studentId, emailAddress } = bannerInputs();
  return withLoading(button, async () => {
    const job = await postBannerStudentEmail({ studentId, emailAddress, dryRun: true });
    const row = renderBannerPreview(job, { studentId, emailAddress });
    if (row.status === "FAILED") {
      showToast(row.message || "Banner dry-run failed", "error");
    } else {
      showToast("Banner dry-run ready — read the plan before posting", "info");
    }
    return job;
  }, { loadingLabel: "Checking Banner…" });
}

async function handleBannerPost(button) {
  const { studentId, emailAddress } = bannerInputs();
  if (!bannerPreviewMatches()) throw new Error("Run the dry-run for this address first.");
  const row = bannerPreview.row || {};
  const who = currentUser?.display_name || studentId;

  // The notes carry the two side effects the address diff does not show. Both
  // are read off the dry-run rather than assumed, so the dialog describes this
  // student's actual rows.
  const notes = [`Banner is the system of record; AD reads downstream of it.`];
  if (Array.isArray(row.superseded_emails) && row.superseded_emails.length) {
    notes.push(`Ends the current ${row.email_type} row: ${row.superseded_emails.join(", ")}.`);
  }
  if (Array.isArray(row.preferred_cleared) && row.preferred_cleared.length) {
    notes.push(
      `Moves the preferred flag off ${row.preferred_cleared.join(", ")} — Banner keeps one `
      + "preferred address per person.",
    );
  }

  const confirmed = await confirmAction({
    title: `Post ${who}'s email to Banner`,
    tier: "high",
    intent: `Writes the ${row.email_type || "student"} email row on Banner ID ${studentId}.`,
    diff: [
      { label: `Banner ${row.email_type || "email"}`, from: row.old_email || "—", to: emailAddress },
    ],
    notes,
    phrase: "POST",
    confirmLabel: "Post to Banner",
  });
  if (confirmed !== CONFIRMED) return null;

  return withLoading(button, async () => {
    const job = await postBannerStudentEmail({ studentId, emailAddress, dryRun: false });
    const posted = renderBannerPreview(job, { studentId, emailAddress });
    if (posted.status === "UPDATED") {
      showToast(`Posted to Banner — ${posted.new_email}`, "success");
    } else if (posted.status === "NO_CHANGE") {
      showToast("Banner already carried this address; nothing changed", "info");
    } else {
      showToast(posted.message || "Banner post failed", "error");
    }
    // A completed write makes its own preview stale: the row it described is no
    // longer the row in Banner, so the button must be re-armed by a fresh one.
    bannerPreview = null;
    syncBannerPostButton();
    return job;
  }, { loadingLabel: "Posting to Banner…" });
}

function renderPilotPreview(job) {
  const row = job.rows?.[0] || {};
  const plan = row.plan || {};
  pilotPreviewRow = row.status === "DRY_MIGRATE" ? row : null;
  $("ue-pilot-preview")?.classList.remove("hidden");
  const status = $("ue-pilot-status");
  if (status) status.textContent = `${row.status || "?"} — ${(row.messages || []).join(" ")}`;
  $("ue-pilot-new-upn").textContent = plan.new?.user_principal_name || "—";
  $("ue-pilot-new-mail").textContent = plan.new?.mail || "—";
  $("ue-pilot-new-sam").textContent = plan.new?.sam_account_name || "—";

  const aliasList = $("ue-pilot-alias-list");
  if (aliasList) {
    aliasList.innerHTML = "";
    const aliases = plan.legacy_aliases || [];
    if (!aliases.length) {
      const li = document.createElement("li");
      li.className = "text-slate-500";
      li.textContent = "No legacy aliases to preserve";
      aliasList.appendChild(li);
    }
    for (const alias of aliases) {
      const li = document.createElement("li");
      li.textContent = `+ ${alias}`;
      aliasList.appendChild(li);
    }
  }

  const proxyList = $("ue-pilot-proxy-list");
  if (proxyList) {
    proxyList.innerHTML = "";
    for (const address of plan.proxy_addresses_after || []) {
      const li = document.createElement("li");
      li.textContent = address;
      proxyList.appendChild(li);
    }
  }

  const messages = $("ue-pilot-messages");
  if (messages) {
    messages.innerHTML = (row.messages || [])
      .map((msg) => `<li>${escapeHtml(msg)}</li>`)
      .join("");
  }

  const migrateBtn = $("ue-pilot-migrate-btn");
  if (migrateBtn) migrateBtn.disabled = !pilotPreviewRow;
}

async function handlePilotPreview(button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  await withLoading(button, async () => {
    const job = await migrateStudentPilot({
      distinguishedName: currentUser.distinguished_name,
      dryRun: true,
    });
    renderPilotPreview(job);
    showToast("Dry-run migration preview ready", "info");
    return job;
  }, { loadingLabel: "Previewing…" });
}

async function handlePilotMigrate(button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  if (!pilotPreviewRow) throw new Error("Run the dry-run preview first.");
  const newUpn = pilotPreviewRow.plan?.new?.user_principal_name || "";
  const label = currentUser.display_name || currentUser.sam_account_name || "this user";
  const confirmed = await confirmAction({
    title: `Migrate ${label} to the students domain`,
    tier: "high",
    intent: "Sign-in becomes the new UPN.",
    diff: [
      { label: "UPN (sign-in)", from: currentUser.user_principal_name || "—", to: newUpn },
      { label: "Mail", from: currentUser.mail || "—", to: pilotPreviewRow.plan?.new?.mail || "—" },
    ],
    notes: [
      `The old @${currentUser.student_pilot?.legacy_domain || "mvsu.edu"} address is kept as a secondary alias.`,
    ],
    phrase: "MIGRATE",
    confirmLabel: "Migrate identity",
  });
  if (confirmed !== CONFIRMED) return;
  const runAdsync = Boolean($("ue-sync-after-heal")?.checked);
  await withLoading(button, async () => {
    const job = await runJobActivity({
      title: `Migrate to ${newUpn}`,
      activeLabel: runAdsync ? "Migrating + syncing…" : "Migrating…",
      work: () => migrateStudentPilot({
        distinguishedName: currentUser.distinguished_name,
        dryRun: false,
        runAdsync,
      }),
      after: async (result) => {
        const row = result.rows?.[0] || {};
        if (row.status === "MIGRATED") await loadUser(userRef(currentUser));
      },
    });
    const row = job.rows?.[0] || {};
    if (row.status && row.status !== "MIGRATED") {
      showToast(`${row.status} — ${(row.messages || []).join(" ")}`, "error");
    }
    return job;
  }, { loadingLabel: "Migrating…" });
}

// ---------- lifecycle: status and the SSO handout ----------

/** The payload every account-level write takes, from the record on screen. */
function currentAccountPayload() {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  return {
    distinguished_name: currentUser.distinguished_name,
    display_name: currentUser.display_name || "",
    extension_attribute3: currentUser.extension_attribute3 || "",
    extension_attribute1: currentUser.extension_attribute1 || "",
    sam_account_name: currentUser.sam_account_name || "",
    mail: currentUser.mail || "",
    user_principal_name: currentUser.user_principal_name || "",
    category: "USER_DETAIL",
  };
}

function openJobReport(jobId) {
  if (jobId) window.dispatchEvent(new CustomEvent("warden:open-job", { detail: { jobId } }));
}

/**
 * Reflect the loaded account in the Lifecycle panels.
 *
 * The gates are re-applied per record rather than once at wiring time, because
 * `populateForm` is what puts the panels on screen and a disabled control with
 * a stale reason is worse than none.
 *
 * The same argument applies to the values in these panels, and used not to be
 * made: every control here describes an action aimed at *this* account, so a
 * value left over from the last one is a value aimed at the wrong person. See
 * `resetAccountActionInputs`.
 */
function renderLifecyclePanel(user) {
  const state = $("ue-status-state");
  if (state) {
    state.textContent = user?.enabled ? "Currently enabled" : "Currently disabled";
    state.className = user?.enabled ? "feedback-success text-xs" : "feedback-warning text-xs";
  }

  const who = user?.display_name || user?.sam_account_name || "this account";
  applyPermissionGate($("ue-disable-dry-btn"), "user.disable", {
    enabledTitle: `Rehearse disabling ${who} — writes nothing`,
    roleHint: "Operator and above",
  });
  applyPermissionGate($("ue-disable-btn"), "user.disable", {
    enabledTitle: `Disable ${who} and move it to the DISABLED OU`,
    roleHint: "Operator and above",
  });
  applyPermissionGate($("ue-enable-dry-btn"), "user.enable", {
    enabledTitle: `Rehearse enabling ${who} — writes nothing`,
    roleHint: "Operator and above",
  });
  applyPermissionGate($("ue-enable-btn"), "user.enable", {
    enabledTitle: `Enable ${who} and move it to the chosen OU`,
    roleHint: "Operator and above",
  });
  applyAccountDeleteGate($("ue-delete-dry-btn"), `Rehearse deleting ${who} — writes nothing`);
  applyAccountDeleteGate(
    $("ue-delete-btn"),
    `Delete ${who} from Active Directory — cannot be undone`,
  );

  applyPermissionGate($("ue-password-dry-btn"), "user.password_reset", {
    enabledTitle: `Rehearse resetting ${who}'s password — writes nothing`,
    roleHint: "Operator and above",
  });
  applyPermissionGate($("ue-password-btn"), "user.password_reset", {
    enabledTitle: `Set a new password on ${who}`,
    roleHint: "Operator and above",
    commits: true,
  });

  applyPermissionGate($("ue-cloud-diagnose-btn"), "sync.view", {
    enabledTitle: "Ask AD Connect on the sync host why this object has not exported",
    roleHint: "Reader and above",
  });
  applyPermissionGate($("ue-cloud-link-dry-btn"), "entra.link", {
    enabledTitle: `Rehearse linking ${who} to its Entra object — writes nothing`,
    roleHint: "Admin only",
  });
  applyPermissionGate($("ue-cloud-link-btn"), "entra.link", {
    enabledTitle: `Write ${who}'s AD source anchor onto the Entra object`,
    roleHint: "Admin only",
  });

  applyPermissionGate($("ue-sso-dry-btn"), "notification.send", {
    enabledTitle: "Show the address the handout would go to — sends nothing",
    roleHint: "Operator and above",
  });
  applySsoSendGate($("ue-sso-send-btn"), `Email the SSO handout for ${who}`);

  const from = $("ue-sso-from");
  if (from) {
    const address = ssoSendFromAddress();
    from.textContent = address ? `from ${address}` : "";
  }
}

async function handleDisableAccount(dryRun, button) {
  const account = currentAccountPayload();
  const who = account.display_name || account.sam_account_name || "this account";
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Disable ${who}`,
      tier: "high",
      intent: "The account is disabled and moved to the DISABLED OU. Reversible.",
      rows: accountRows([account], { tone: "warn" }),
      phrase: "DISABLE",
      confirmLabel: "Disable account",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleDisableAccount(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: `Disable ${who}`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Disabling…",
      work: () => runRemediation({
        actions: [{ action: "DISABLE", ...account }],
        dryRun,
        targetOu: "",
      }),
      after: async (result) => {
        openJobReport(result.job_id);
        const movedTo = result.rows?.[0]?.distinguished_name;
        if (!dryRun && movedTo) await loadUser({ dn: movedTo });
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Disabling…" });
}

async function handleEnableAccount(dryRun, button) {
  const account = currentAccountPayload();
  const who = account.display_name || account.sam_account_name || "this account";
  const targetOu = $("ue-enable-ou")?.value || "";
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Enable ${who}`,
      tier: "high",
      intent: targetOu
        ? `The account is enabled and moved to ${targetOu}.`
        : "The account is enabled and left in its current OU.",
      rows: accountRows([account], { tone: "warn" }),
      notes: targetOu
        ? []
        : ["An account left in the DISABLED OU can sign in but stays hidden from the directory grid."],
      phrase: "ENABLE",
      confirmLabel: "Enable account",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleEnableAccount(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: `Enable ${who}`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Enabling…",
      work: () => enableAdAccounts({ accounts: [account], targetOu, dryRun }),
      after: async (result) => {
        openJobReport(result.job_id);
        const movedTo = result.rows?.[0]?.distinguished_name;
        if (!dryRun && movedTo) await loadUser({ dn: movedTo });
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Enabling…" });
}

async function handleDeleteAccount(dryRun, button) {
  const account = currentAccountPayload();
  const who = account.display_name || account.sam_account_name || "this account";
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Delete ${who} from Active Directory`,
      tier: "high",
      intent: "The account and its addresses are removed from Active Directory.",
      rows: accountRows([account], { tone: "crit" }),
      notes: [
        "This cannot be undone from Warden. Recovery depends on the AD Recycle Bin.",
        "The matching Entra account goes on the next sync.",
        "Disable instead if you may want it back.",
      ],
      phrase: "DELETE",
      // Never skipped by the admin opt-out. That toggle is for confirmations of
      // things that can be done again; this one cannot be undone from Warden.
      suppressible: false,
      confirmLabel: "Delete account",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleDeleteAccount(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: `Delete ${who}`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Deleting…",
      work: () => deleteAdAccounts({ accounts: [account], dryRun, confirm: "DELETE" }),
      after: async (result) => {
        openJobReport(result.job_id);
        if (!dryRun) {
          currentUser = null;
          editBaseline = null;
          detailOpen = false;
          $("user-editor-detail")?.classList.add("hidden");
          usersShell?.closeInspector({ notify: false });
        }
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Deleting…" });
}

async function handleSendSsoDocument(dryRun, button) {
  const account = currentAccountPayload();
  await runSsoDispatch({
    accounts: [account],
    options: readSsoOptions({
      selectId: "ue-sso-mode",
      addressId: "ue-sso-address",
      newAccountId: "ue-sso-new-account",
      attachPdfId: "ue-sso-attach-pdf",
    }),
    dryRun,
    button,
  });
}

function resetCloudCheck() {
  const health = $("ue-cloud-health");
  if (health) {
    health.textContent = "Not checked";
    health.className = "theme-text-faint text-xs";
  }
  $("ue-cloud-messages") && ($("ue-cloud-messages").innerHTML = "");
  $("ue-cloud-user")?.classList.add("hidden");
  $("ue-cloud-deleted")?.classList.add("hidden");
  $("ue-cloud-fix")?.classList.add("hidden");
  $("ue-cloud-fix-result")?.classList.add("hidden");
  $("ue-cloud-link")?.classList.add("hidden");
  $("ue-cloud-link-result")?.classList.add("hidden");
  $("ue-cloud-diagnose-list")?.classList.add("hidden");
  $("ue-cloud-recommendations") && ($("ue-cloud-recommendations").innerHTML = "");
}

// State -> how loudly the Cloud tab says it. Only the two repairable states
// offer the hard-match buttons; everything else is diagnosis plus next step.
const SYNC_LINK_TONE = {
  LINKED: { label: "Linked", className: "text-xs text-emerald-400" },
  ANCHOR_SET: { label: "Anchor set — awaiting sync", className: "text-xs text-sky-400" },
  UNLINKED: { label: "Not linked", className: "text-xs text-amber-400" },
  ANCHOR_MISMATCH: { label: "Anchor mismatch", className: "text-xs text-red-400" },
  ANCHOR_HELD_BY_DELETED: { label: "Anchor held by deleted object", className: "text-xs text-red-400" },
  NO_CLOUD_USER: { label: "No Entra object", className: "text-xs text-amber-400" },
};

function renderSyncLink(link) {
  const wrap = $("ue-cloud-link");
  if (!wrap) return;
  if (!link || !link.applicable) {
    wrap.classList.add("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  const tone = SYNC_LINK_TONE[link.state] || { label: link.state, className: "text-xs text-slate-400" };
  const state = $("ue-cloud-link-state");
  if (state) {
    state.textContent = tone.label;
    state.className = tone.className;
  }
  const summary = $("ue-cloud-link-summary");
  if (summary) summary.textContent = [link.summary, ...(link.details || [])].join(" ");
  $("ue-cloud-link-expected").textContent = link.expected_immutable_id || "—";
  $("ue-cloud-link-actual").textContent = link.cloud_immutable_id || "(not set)";
  $("ue-cloud-link-actions")?.classList.toggle("hidden", !link.fixable);
  // Diagnostics answer "the anchor is right and nothing happened", so they stay
  // available for every unlinked state, not just the repairable ones.
  $("ue-cloud-diagnose-btn")?.classList.toggle("hidden", Boolean(link.linked));
}

const DIAGNOSE_TONE = {
  blocker: "feedback-warning",
  warning: "feedback-info",
  info: "theme-text-dim",
};

function renderSyncDiagnostics(result) {
  const list = $("ue-cloud-diagnose-list");
  if (!list) return;
  list.innerHTML = "";
  const findings = result?.findings || [];
  if (!findings.length) {
    list.classList.add("hidden");
    showToast("AD Connect reported nothing unusual for this object", "info");
    return;
  }
  for (const finding of findings) {
    const li = document.createElement("li");
    li.className = DIAGNOSE_TONE[finding.severity] || "theme-text-dim";
    const title = document.createElement("span");
    title.className = "font-semibold";
    title.textContent = finding.title;
    const detail = document.createElement("p");
    detail.className = "theme-text-dim";
    detail.textContent = [finding.detail, finding.action].filter(Boolean).join(" → ");
    li.append(title, detail);
    list.appendChild(li);
  }
  if (result.partial) {
    const li = document.createElement("li");
    li.className = "theme-text-dim";
    li.textContent =
      "Object-level checks did not run — the findings above cover the connector only.";
    list.appendChild(li);
  }
  list.classList.remove("hidden");
}

async function handleDiagnoseSync(button) {
  if (!currentUser) throw new Error("Load a user first.");
  const { distinguishedName } = currentUserRef();
  if (!distinguishedName) throw new Error("AD Connect diagnostics need an on-prem account.");
  await withLoading(button, async () => {
    renderSyncDiagnostics(await diagnoseSync({ distinguishedName }));
  }, { loadingLabel: "Asking AD Connect…" });
}

function proxyEntryStyle(status) {
  if (status === "ok") return { icon: "✓", color: "feedback-success" };
  if (status === "kept") return { icon: "○", color: "theme-text-dim" };
  if (status === "missing") return { icon: "!", color: "feedback-info" };
  return { icon: "✗", color: "feedback-warning" };
}

function renderProxyEntryList(list, diff) {
  if (!list) return;
  list.innerHTML = "";
  if (!diff) return;
  const entries = diff.entries?.length
    ? diff.entries
    : (diff.current || []).map((address) => ({ address, status: "ok", detail: "" }));
  for (const entry of entries) {
    const li = document.createElement("li");
    const { icon, color } = proxyEntryStyle(entry.status);
    li.className = color;
    li.textContent = `${icon} ${entry.address}${entry.detail ? ` — ${entry.detail}` : ""}`;
    list.appendChild(li);
  }
}

function renderProxyDiff(diff) {
  const list = $("ue-proxy-list");
  const health = $("ue-proxy-health");
  if (!list || !health) return;
  list.innerHTML = "";
  if (!diff) {
    health.textContent = "No mail — proxy check skipped";
    return;
  }
  health.textContent = diff.healthy ? "Healthy" : "Needs attention";
  health.className = diff.healthy ? "feedback-success text-xs" : "feedback-warning text-xs";
  renderProxyEntryList(list, diff);
}

function renderCloudCheck(result) {
  const health = $("ue-cloud-health");
  const messages = $("ue-cloud-messages");
  const userWrap = $("ue-cloud-user");
  const deletedWrap = $("ue-cloud-deleted");
  const recs = $("ue-cloud-recommendations");
  if (!health || !messages) return;

  if (result.error && !result.configured) {
    health.textContent = "Not configured";
    health.className = "theme-text-faint text-xs";
    messages.innerHTML = `<li>${escapeHtml(result.error)}</li>`;
    return;
  }

  if (result.error) {
    health.textContent = "Check failed";
    health.className = "text-xs text-red-400";
    messages.innerHTML = `<li>${escapeHtml(result.error)}</li>`;
    return;
  }

  health.textContent = result.healthy ? "Aligned" : "Drift detected";
  health.className = result.healthy ? "text-xs text-emerald-400" : "text-xs text-amber-400";

  messages.innerHTML = "";
  for (const line of result.messages || []) {
    const li = document.createElement("li");
    li.textContent = line;
    messages.appendChild(li);
  }

  renderSyncLink(result.sync_link);

  const cloudUser = result.cloud_user;
  if (cloudUser) {
    userWrap?.classList.remove("hidden");
    $("ue-cloud-upn").textContent = cloudUser.user_principal_name || "—";
    $("ue-cloud-mail").textContent = cloudUser.mail || "—";
    $("ue-cloud-sync").textContent = cloudUser.on_premises_sync_enabled ? "Yes" : "No";
    renderProxyEntryList($("ue-cloud-proxy-list"), result.cloud_proxy_diff);
  } else {
    userWrap?.classList.add("hidden");
  }

  const deleted = result.deleted_conflicts || [];
  if (deleted.length) {
    deletedWrap?.classList.remove("hidden");
    const list = $("ue-cloud-deleted-list");
    list.innerHTML = "";
    for (const item of deleted) {
      const li = document.createElement("li");
      li.className = "flex flex-wrap items-center gap-2";
      const label = document.createElement("span");
      label.textContent = `${item.display_name || item.user_principal_name || item.id} — deleted ${item.deleted_date_time || "?"}`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-danger text-[11px]";
      btn.textContent = "Purge permanently…";
      btn.addEventListener("click", () => {
        handleRemoveDeleted(item, btn).catch((err) => showToast(String(err), "error"));
      });
      li.append(label, btn);
      list.appendChild(li);
    }
  } else {
    deletedWrap?.classList.add("hidden");
  }

  const cloudDrift = result.cloud_user && result.cloud_proxy_diff && !result.cloud_proxy_diff.healthy;
  const graphOnlyDrift =
    result.graph_proxy_diff && !result.graph_proxy_diff.healthy && result.cloud_proxy_diff?.healthy;
  if (cloudDrift) {
    $("ue-cloud-fix")?.classList.remove("hidden");
  } else if (graphOnlyDrift) {
    $("ue-cloud-fix")?.classList.add("hidden");
  } else {
    $("ue-cloud-fix")?.classList.add("hidden");
  }

  if (result.cloud_proxy_source === "exo") {
    const note = document.createElement("li");
    note.className = "text-slate-400";
    note.textContent = "Cloud aliases verified via Exchange Online (authoritative for routing).";
    messages.appendChild(note);
  }

  if (recs) {
    recs.innerHTML = "";
    for (const line of result.recommendations || []) {
      const li = document.createElement("li");
      li.textContent = `→ ${line}`;
      recs.appendChild(li);
    }
  }
}

function renderMatches(matches) {
  const wrap = $("user-editor-matches");
  const list = $("user-editor-match-list");
  if (!wrap || !list) return;
  if (matches.length <= 1) {
    wrap.classList.add("hidden");
    list.innerHTML = "";
    return;
  }
  wrap.classList.remove("hidden");
  list.innerHTML = "";
  for (const match of matches) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-secondary justify-start text-left text-xs";
    btn.innerHTML = `<span class="font-medium">${escapeHtml(match.display_name || match.sam_account_name)}</span>
      <span class="ml-2 text-slate-500">${escapeHtml(match.mail || match.extension_attribute3 || "")}</span>
      ${match.cloud_only ? '<span class="ml-2 text-sky-400">cloud-only</span>' : ""}`;
    btn.addEventListener("click", async () => {
      if (!(await confirmLeaveEdits())) return;
      loadUser(userRef(match)).catch((err) => showToast(String(err), "error"));
    });
    list.appendChild(btn);
  }
}

export async function loadUser({ dn = "", cloudId = "" } = {}) {
  const user = await fetchAdUserDetail({ dn, cloudId });
  populateForm(user);
  rememberRecentUser(user);
  writeUserUrl(user);
  $("user-editor-matches")?.classList.add("hidden");
  if (user.cloud_only) {
    const cloudResult = await cloudCheckAdUser({ cloudId: user.cloud_id });
    renderCloudCheck(cloudResult);
  }
  await loadAuthPhone(user).catch((err) => renderAuthPhoneError(String(err)));
  return user;
}

const RISK_STYLES = {
  critical: { border: "border-rose-500/50", bg: "bg-rose-500/10", text: "text-rose-200", label: "Lockout risk" },
  warning: { border: "border-amber-500/50", bg: "bg-amber-500/10", text: "text-amber-200", label: "Live MFA change" },
  info: { border: "border-slate-600", bg: "bg-slate-800/40", text: "text-slate-300", label: "Low risk" },
};

function renderAuthPhoneRisk(risk) {
  const box = $("ue-auth-phone-risk");
  const title = $("ue-auth-phone-risk-title");
  const list = $("ue-auth-phone-risk-list");
  const ackWrap = $("ue-auth-phone-ack-wrap");
  const ack = $("ue-auth-phone-ack");
  if (!box || !title || !list) return;

  if (ack) ack.checked = false;
  if (!risk || !(risk.warnings || []).length) {
    box.classList.add("hidden");
    ackWrap?.classList.add("hidden");
    ackWrap?.classList.remove("flex");
    return;
  }

  const style = RISK_STYLES[risk.severity] || RISK_STYLES.info;
  box.className = `mb-3 rounded-md border p-2 text-xs ${style.border} ${style.bg}`;
  title.className = `font-semibold ${style.text}`;
  title.textContent = style.label;
  list.className = `mt-1 list-disc space-y-0.5 pl-4 ${style.text}`;
  list.replaceChildren(
    ...risk.warnings.map((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      return li;
    }),
  );

  const needsAck = Boolean(risk.requires_acknowledgement);
  ackWrap?.classList.toggle("hidden", !needsAck);
  ackWrap?.classList.toggle("flex", needsAck);
}

function renderAuthPhone(data) {
  const status = $("ue-auth-phone-status");
  const current = $("ue-auth-phone-current");
  const sms = $("ue-auth-phone-sms");
  const result = $("ue-auth-phone-result");
  result?.classList.add("hidden");
  const mobile = (data.phones || []).find((row) => row.phone_type === "mobile");
  if (status) status.textContent = mobile?.phone_number ? "Loaded" : "No mobile phone";
  if (current) current.textContent = mobile?.phone_number || "—";
  if (sms) sms.textContent = mobile?.sms_sign_in_state || "—";
  renderAuthPhoneRisk(data.risk);
}

function renderAuthPhoneError(message) {
  const status = $("ue-auth-phone-status");
  const current = $("ue-auth-phone-current");
  const sms = $("ue-auth-phone-sms");
  if (status) status.textContent = "Unavailable";
  if (current) current.textContent = "—";
  if (sms) sms.textContent = "—";
  renderAuthPhoneRisk(null);
  const result = $("ue-auth-phone-result");
  if (result) {
    result.textContent = message;
    result.classList.remove("hidden");
  }
}

async function loadAuthPhone(user) {
  const data = await getAuthPhone({
    distinguishedName: user.distinguished_name || "",
    cloudId: user.cloud_id || "",
  });
  renderAuthPhone(data);
}

async function handleAuthPhone(dryRun, button) {
  if (!currentUser) throw new Error("Load a user first.");
  const phoneNumber = $("ue-auth-phone-input")?.value.trim();
  if (!phoneNumber) throw new Error("Enter a mobile number.");
  const ackWrap = $("ue-auth-phone-ack-wrap");
  const needsAck = ackWrap && !ackWrap.classList.contains("hidden");
  const acknowledged = Boolean($("ue-auth-phone-ack")?.checked);
  if (!dryRun && needsAck && !acknowledged) {
    throw new Error("Confirm the number belongs to this user before applying the change.");
  }
  if (!dryRun) {
    const choice = await confirmAction({
      title: "Change the Entra MFA phone",
      tier: "high",
      intent: "Entra applies this immediately, without asking the user to confirm.",
      diff: [{ label: "Mobile", from: $("ue-auth-phone-current")?.textContent || "—", to: phoneNumber }],
      notes: ["Anyone holding this number can complete MFA for the account."],
      phrase: "PHONE",
      confirmLabel: "Update auth phone",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleAuthPhone(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const data = await setAuthPhone({
      distinguishedName: currentUser.distinguished_name || "",
      cloudId: currentUser.cloud_id || "",
      phoneNumber,
      dryRun,
      acknowledgeRisk: acknowledged,
    });
    const row = data.rows?.[0] || {};
    const message = (row.messages || []).join(" ") || row.status || "Done";
    const failed = row.status === "FAILED";
    const result = $("ue-auth-phone-result");
    if (result) {
      result.textContent = `${row.status || "?"} — ${message}`;
      result.classList.remove("hidden");
      result.classList.toggle("text-rose-400", failed);
      result.classList.toggle("text-slate-300", !failed);
    }
    if (failed) {
      showToast(`${row.status} — ${message}`, "error");
    } else {
      showToast(dryRun ? "Dry-run complete" : "Authentication phone updated", dryRun ? "info" : "success");
    }
    if (!dryRun) {
      // Re-read from Entra either way so the panel always shows the real stored value.
      await loadAuthPhone(currentUser);
      if (!failed) $("ue-auth-phone-input").value = "";
    }
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Updating…" });
}

function resetRecycleHint() {
  $("ue-recycle-hint")?.classList.add("hidden");
}

function inferRecycleSearchMode(query) {
  const text = String(query || "").trim();
  if (!text) return "query";
  if (text.includes("@")) return "mail";
  if (/^\d+$/.test(text)) return "ext3";
  return "sam";
}

function showRecycleHint({ query, mode, count, label }) {
  const wrap = $("ue-recycle-hint");
  if (!wrap) return;
  const text = $("ue-recycle-hint-text");
  if (text) {
    text.textContent = label
      || (count === 1
        ? "Matching object in AD Recycle Bin"
        : `${count} matching object(s) in AD Recycle Bin`);
  }
  const btn = $("ue-recycle-hint-open");
  if (btn) {
    btn.onclick = () => openAdRecycleSearch({ query, mode, search: true });
  }
  wrap.classList.remove("hidden");
}

async function probeRecycleBinForQuery(query) {
  const mode = inferRecycleSearchMode(query);
  try {
    const data = await searchAdRecycleBin({ query, mode });
    const rows = data.rows || [];
    if (!rows.length) return null;
    const first = rows[0];
    const label = rows.length === 1
      ? `Matching object in AD Recycle Bin — ${first.display_name || first.sam_account_name || query}`
      : `${rows.length} matching object(s) in AD Recycle Bin`;
    return { query, mode, count: rows.length, label };
  } catch {
    return null;
  }
}

async function handleSearch(button) {
  const query = $("user-editor-query")?.value.trim();
  if (!query) throw new Error("Enter a search term.");
  if (!(await confirmLeaveEdits())) return;
  resetRecycleHint();
  await withLoading(button, async () => {
    const data = await searchAdUsers(query);
    const matches = data.matches || [];
    if (!matches.length) {
      $("user-editor-detail")?.classList.add("hidden");
      usersShell?.closeInspector({ notify: false });
      currentUser = null;
      editBaseline = null;
      detailOpen = false;
      const recycleHit = await probeRecycleBinForQuery(query);
      if (recycleHit) {
        showRecycleHint(recycleHit);
        showToast("No live AD user — check Recycle Bin hint below", "warning");
        return;
      }
      showToast("No users found", "warning");
      return;
    }
    if (matches.length === 1) {
      await loadUser(userRef(matches[0]));
      showToast("User loaded", "success");
      return;
    }
    renderMatches(matches);
    showToast(`${matches.length} matches — select one`, "info");
  }, { loadingLabel: "Searching…" });
}

async function handleEdit(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: "Apply attribute changes",
      tier: "medium",
      intent: `Writes the edited attributes to ${currentUser.display_name || currentUser.sam_account_name || "this account"}.`,
      diff: pendingEditDiff(),
      confirmLabel: "Apply changes",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleEdit(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: "Save attribute changes",
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Saving…",
      work: () => editAdUser({
        distinguishedName: currentUser.distinguished_name,
        updates: collectUpdates(),
        dryRun,
      }),
      after: async () => {
        if (!dryRun) await loadUser(userRef(currentUser));
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Saving…" });
}

async function handleHeal(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: "Heal proxy addresses",
      tier: "medium",
      intent: "Proxy addresses are replaced with the expected set derived from the account's name.",
      notes: $("ue-keep-stale-aliases")?.checked
        ? ["Stale aliases are kept as secondary smtp for mail continuity."]
        : ["Stale aliases are dropped. Tick 'Keep stale aliases' first if mail continuity matters."],
      confirmLabel: "Heal proxies",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleHeal(true, button);
    if (choice !== CONFIRMED) return;
  }
  const runAdsync = Boolean($("ue-sync-after-heal")?.checked);
  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: "Heal proxy addresses",
      dryRun,
      activeLabel: dryRun ? "Simulating…" : runAdsync ? "Healing + syncing…" : "Healing…",
      work: () => healAdUserProxies({
        distinguishedName: currentUser.distinguished_name,
        dryRun,
        keepAliases: collectKeepAliases(),
        runAdsync: !dryRun && runAdsync,
      }),
      after: async () => {
        if (!dryRun) await loadUser(userRef(currentUser));
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Healing…" });
}

// Alphabets for the generated password, chosen for a credential that gets read
// down a phone line before it gets typed.
//
// `q` is out because it wants a `u` after it and the generator does not know
// that. `0` and `1` are out because they are `O` and `l` to anyone reading a
// sticky note; dropping them is also what lets the letters keep `o` and `l`,
// since with the digits gone there is nothing left to confuse them with. No
// symbols at all: they are the part people get wrong out loud, and Active
// Directory's default policy asks for three of its four character classes —
// upper, lower and digit is three.
const PASSWORD_CONSONANTS = "bcdfghjklmnprstvwxyz";
const PASSWORD_VOWELS = "aeiou";
const PASSWORD_DIGITS = "23456789";

/**
 * A uniform index into an alphabet, from the CSPRNG rather than `Math.random`.
 *
 * `Math.random` is seeded predictably enough to reconstruct, and this value
 * becomes somebody's password. The rejection loop is the other half: `% n` over
 * the whole 32-bit range would hand the first `2^32 % n` letters a slightly
 * larger share, so values in the short tail are drawn again rather than folded.
 */
function randomIndex(limit) {
  const ceiling = Math.floor(0xffffffff / limit) * limit;
  const buffer = new Uint32Array(1);
  let value;
  do {
    crypto.getRandomValues(buffer);
    [value] = buffer;
  } while (value >= ceiling);
  return value % limit;
}

function pick(alphabet) {
  return alphabet[randomIndex(alphabet.length)];
}

/**
 * Twelve characters: five consonant-vowel syllables, then two digits.
 *
 * Pronounceable on purpose — "Tomifekano47" survives being spoken, written on a
 * note and typed by someone who is flustered, and a random-ASCII string of the
 * same length does not. That is the whole trade: this is a temporary credential
 * whose job is to be transmitted accurately once.
 *
 * Roughly 39 bits of entropy (100 syllables ^ 5, times 64 digit pairs). Less
 * than a passphrase and far more than anything a person picks under pressure,
 * which is the alternative it actually competes with. It is sized for a
 * password that gets used and replaced, not one that guards an account for a
 * year — which is what the "require a change at next sign-in" box is for.
 *
 * Capitalising the first letter is what supplies the uppercase class, and the
 * first character is always a consonant, so the capital is never `I` or `O`.
 */
export function generateFriendlyPassword() {
  let syllables = "";
  for (let i = 0; i < 5; i += 1) {
    syllables += pick(PASSWORD_CONSONANTS) + pick(PASSWORD_VOWELS);
  }
  const digits = pick(PASSWORD_DIGITS) + pick(PASSWORD_DIGITS);
  return syllables.charAt(0).toUpperCase() + syllables.slice(1) + digits;
}

/**
 * Fill the password box with a generated value, and reveal it.
 *
 * Revealing is not a convenience here, it is the point. In the typed case the
 * operator already knows what they entered and the dots cost them nothing; a
 * generated password nobody has seen is one nobody can pass on, so a masked
 * field would make the button useless. It goes back to dots when the account
 * changes or the reset commits — see `resetAccountActionInputs`.
 */
function handleGeneratePassword() {
  const input = $("ue-password-input");
  if (!input) return;
  input.value = generateFriendlyPassword();
  input.type = "text";
  input.focus();
  input.select();
}

/**
 * Reset the loaded account's password.
 *
 * The confirm dialog names the mode rather than the value, because there is no
 * value to name: in formula mode nothing was typed, and in custom mode showing
 * it back would put a live credential on a screen at a help desk.
 */
async function handleResetPassword(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  const mode = $("ue-password-mode")?.value === "custom" ? "custom" : "formula";
  const newPassword = mode === "custom" ? ($("ue-password-input")?.value || "") : "";
  if (mode === "custom" && !newPassword) throw new Error("Type a password, or switch back to the standard formula.");
  const forceChange = Boolean($("ue-password-force")?.checked);
  const who = currentUser.display_name || currentUser.sam_account_name || "this account";
  if (!dryRun) {
    const choice = await confirmAction({
      title: `Reset ${who}'s password`,
      tier: "high",
      intent: "The current password stops working immediately. Sessions already signed in keep running until they expire.",
      diff: [
        {
          label: "New password",
          from: "current password",
          to: mode === "custom" ? "the password typed above" : "the standard formula",
        },
        {
          label: "At next sign-in",
          from: "—",
          to: forceChange ? "must be changed" : "stays as set",
        },
      ],
      phrase: "RESET",
      confirmLabel: "Reset password",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleResetPassword(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: `Reset ${who}'s password`,
      dryRun,
      activeLabel: dryRun ? "Simulating…" : "Resetting…",
      work: () => resetAdUserPassword({
        distinguishedName: currentUser.distinguished_name,
        mode,
        newPassword,
        forceChange,
        dryRun,
      }),
      after: async (result) => {
        openJobReport(result.job_id);
        // Clear the box on the way out rather than on the way in: a typed
        // password has done its job the moment the request returns, and a
        // second click would otherwise re-send it at whoever is loaded then.
        const input = $("ue-password-input");
        if (input && !dryRun) {
          input.value = "";
          input.type = "password";
        }
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Resetting…" });
}

async function handleRename(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  const givenName = $("ue-given-name")?.value.trim();
  const surname = $("ue-surname")?.value.trim();
  if (!givenName || !surname) throw new Error("Given name and surname are required for rename.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: "Rename this account",
      tier: "high",
      intent: "Updates identity attributes, renames the CN, and heals proxy addresses.",
      diff: [
        { label: "Given name", from: currentUser.given_name || "—", to: givenName },
        { label: "Surname", from: currentUser.surname || "—", to: surname },
      ],
      phrase: "RENAME",
      confirmLabel: "Rename account",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleRename(true, button);
    if (choice !== CONFIRMED) return;
  }
  const runAdsync = Boolean($("ue-sync-after-heal")?.checked);
  await withLoading(button, async () => {
    const data = await runJobActivity({
      title: "Rename account",
      dryRun,
      activeLabel: dryRun ? "Simulating…" : runAdsync ? "Renaming + syncing…" : "Renaming…",
      work: () => renameAdUser({
        distinguishedName: currentUser.distinguished_name,
        givenName,
        surname,
        dryRun,
        healProxies: true,
        keepAliases: collectKeepAliases(),
        runAdsync: !dryRun && runAdsync,
      }),
      after: async (result) => {
        if (!dryRun && result.rows?.[0]?.distinguished_name) {
          await loadUser(userRef(result.rows[0]));
        }
      },
    });
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Renaming…" });
}

function renderCloudFixResult(job) {
  const row = job.rows?.[0] || {};
  const wrap = $("ue-cloud-fix-result");
  wrap?.classList.remove("hidden");
  const status = $("ue-cloud-fix-status");
  if (status) {
    const messages = (row.messages || []).join(" ");
    status.textContent = `${row.status || "?"} — ${messages}`;
  }
  const planList = $("ue-cloud-fix-plan");
  if (planList) {
    planList.innerHTML = "";
    const plan = row.plan || {};
    for (const address of plan.add || []) {
      const li = document.createElement("li");
      li.className = "text-emerald-400";
      li.textContent = `+ ${address}`;
      planList.appendChild(li);
    }
    for (const address of plan.remove || []) {
      const li = document.createElement("li");
      li.className = "text-amber-400";
      li.textContent = `− ${address}`;
      planList.appendChild(li);
    }
  }
  const scriptEl = $("ue-cloud-fix-script");
  if (scriptEl) scriptEl.textContent = row.script || "";
}

async function handleCloudFix(dryRun, button) {
  if (!currentUser) throw new Error("Load a user first.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: "Fix the onmicrosoft alias",
      tier: "medium",
      intent: "Exchange Online rewrites the stale @onmicrosoft.com alias. Canvas and other services key on it.",
      confirmLabel: "Fix cloud alias",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleCloudFix(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const job = await runJobActivity({
      title: "Fix cloud alias",
      dryRun,
      activeLabel: dryRun ? "Planning…" : "Fixing…",
      work: () => fixCloudAlias({
        ...currentUserRef(),
        dryRun,
      }),
      after: (result) => {
        renderCloudFixResult(result);
        const status = result.rows?.[0]?.status;
        if (status === "MANUAL") {
          showToast("Manual mode — copy the generated script into an EXO session", "warning");
        }
      },
    });
    return job;
  }, { loadingLabel: dryRun ? "Planning…" : "Fixing…" });
}

async function handleLinkSyncAnchor(dryRun, button) {
  if (!currentUser) throw new Error("Load a user first.");
  if (!dryRun) {
    const choice = await confirmAction({
      title: "Link this Entra user to AD",
      tier: "high",
      intent:
        "Writes the on-prem source anchor onto the cloud object, so AD Connect claims it as this " +
        "AD user. Aimed at the wrong pair, it hands one person's mailbox to another account.",
      confirmLabel: "Link to AD",
      dryRunLabel: "Dry-run instead",
    });
    if (choice === DRY_RUN) return handleLinkSyncAnchor(true, button);
    if (choice !== CONFIRMED) return;
  }
  await withLoading(button, async () => {
    const job = await runJobActivity({
      title: "Link sync anchor",
      dryRun,
      activeLabel: dryRun ? "Planning…" : "Linking…",
      work: () => linkSyncAnchor({ ...currentUserRef(), dryRun }),
      after: (result) => {
        const row = result.rows?.[0] || {};
        const note = $("ue-cloud-link-result");
        if (note) {
          note.textContent = (row.messages || []).join(" ");
          note.classList.toggle("hidden", !(row.messages || []).length);
        }
        if (row.status === "LINKED") {
          showToast("Anchor written — run an AD sync, then re-check", "success");
        }
      },
    });
    return job;
  }, { loadingLabel: dryRun ? "Planning…" : "Linking…" });
}

async function handleRemoveDeleted(item, button) {
  const label = item.display_name || item.user_principal_name || item.id;
  const choice = await confirmAction({
    title: "Permanently purge a deleted Entra object",
    tier: "high",
    intent: "The object and its addresses are removed from the Entra recycle bin for good.",
    rows: [{ label, detail: item.user_principal_name || item.id || "", tone: "crit" }],
    notes: ["This cannot be undone. The addresses become available for reuse immediately."],
    phrase: "PURGE",
    // Never skipped by the admin opt-out. That toggle is for confirmations of
    // things that can be done again; this one cannot be undone from Warden.
    suppressible: false,
    confirmLabel: "Purge permanently",
  });
  if (choice !== CONFIRMED) {
    return;
  }
  await withLoading(button, async () => {
    // `typed` was the local the old window.prompt() flow held the phrase in;
    // the dialog gates on it instead, so the header is the phrase the route
    // declares. As it was, this threw a ReferenceError before the fetch.
    const job = await removeDeletedObject({ objectId: item.id, dryRun: false, confirm: "PURGE" });
    const row = job.rows?.[0] || {};
    showToast(`${row.status || "?"} — ${(row.messages || []).join(" ")}`, row.status === "REMOVED" ? "success" : "error");
    if (row.status === "REMOVED") await handleCloudCheck($("ue-cloud-check-btn"));
    return job;
  }, { loadingLabel: "Purging…" });
}

async function handleCloudCheck(button) {
  if (!currentUser) throw new Error("Load a user first.");
  await withLoading(button, async () => {
    const result = await cloudCheckAdUser(currentUserRef());
    renderCloudCheck(result);
    showToast(result.healthy ? "Cloud check: aligned" : "Cloud check: drift detected", result.healthy ? "success" : "warning");
    return result;
  }, { loadingLabel: "Checking cloud…" });
}

function selectedCreateUserType() {
  return document.querySelector('input[name="ue-create-type"]:checked')?.value || "student";
}

function updateCreateIdLabel() {
  const label = $("ue-create-id-label");
  if (label) {
    label.textContent = selectedCreateUserType() === "staff" ? "Employee ID" : "Student ID";
  }
}

function collectCreateForm() {
  const useOverride = Boolean($("ue-create-use-school-email")?.checked);
  return {
    userType: selectedCreateUserType(),
    givenName: $("ue-create-given")?.value.trim() || "",
    surname: $("ue-create-surname")?.value.trim() || "",
    studentId: $("ue-create-id")?.value.trim() || "",
    ucid: $("ue-create-ucid")?.value.trim() || "",
    mailOverride: useOverride ? ($("ue-create-mail-override")?.value.trim() || "") : "",
  };
}

function renderCreatePreview(result) {
  createPlan = result;
  const row = result.planned_row || {};
  $("user-editor-create-preview")?.classList.remove("hidden");
  $("ue-create-preview-status").textContent = row.status || "—";
  $("ue-create-preview-action").textContent = row.action || "—";
  $("ue-create-preview-display").textContent = row.display_name || "—";
  $("ue-create-preview-sam").textContent = row.sam_account_name || "—";
  $("ue-create-preview-mail").textContent = row.mail || row.user_principal_name || "—";
  $("ue-create-preview-ou").textContent = result.target_ou || row.target_ou || "—";

  const messagesEl = $("ue-create-preview-messages");
  if (messagesEl) {
    messagesEl.innerHTML = (row.messages || [])
      .map((msg) => `<li>${escapeHtml(msg)}</li>`)
      .join("");
  }

  const flagsEl = $("ue-create-preview-flags");
  if (flagsEl) {
    flagsEl.innerHTML = (row.flags || [])
      .map((flag) => `<span class="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-amber-200">${escapeHtml(flag)}</span>`)
      .join("");
  }

  const liveBtn = $("ue-create-live-btn");
  if (liveBtn) liveBtn.disabled = !result.can_create;
}

function clearCreateTemplate() {
  $("ue-create-template-banner")?.classList.add("hidden");
  const label = $("ue-create-template-label");
  if (label) label.textContent = "—";
}

function applyCreateTemplate(template) {
  createPlan = null;
  $("user-editor-create-preview")?.classList.add("hidden");
  $("ue-create-live-btn") && ($("ue-create-live-btn").disabled = true);

  const defaults = template?.defaults || {};
  const source = template?.source || {};
  const userType = defaults.user_type || "student";
  const typeInput = document.querySelector(`input[name="ue-create-type"][value="${userType}"]`);
  if (typeInput) typeInput.checked = true;
  updateCreateIdLabel();

  $("ue-create-given").value = "";
  $("ue-create-surname").value = "";
  $("ue-create-id").value = "";
  $("ue-create-ucid").value = "";

  const useSchool = Boolean(defaults.use_school_email);
  const useSchoolEl = $("ue-create-use-school-email");
  if (useSchoolEl) useSchoolEl.checked = useSchool;
  $("ue-create-mail-override")?.classList.toggle("hidden", !useSchool);
  if ($("ue-create-mail-override")) $("ue-create-mail-override").value = "";

  const banner = $("ue-create-template-banner");
  const label = $("ue-create-template-label");
  if (banner && label) {
    const typeLabel = userType === "staff" ? "Staff" : "Student";
    const name = source.display_name || source.mail || source.user_principal_name || "user";
    label.textContent = `${name} (${typeLabel})`;
    banner.classList.remove("hidden");
  }

  setUserEditorMode("create");
}

async function handleUseAsTemplate(button) {
  if (!currentUser) throw new Error("Load a user first.");
  await withLoading(button, async () => {
    const ref = currentUserRef();
    const template = await fetchCreateTemplate({
      dn: ref.distinguishedName || "",
      cloudId: ref.cloudId || "",
    });
    applyCreateTemplate(template);
    showToast(`Create form prefilled from ${template.source?.display_name || "template"}`, "success");
    return template;
  }, { loadingLabel: "Loading template…" });
}

// [mode, panel id, button id, panel is a flex column]
// The flex flag exists because `hidden` and `flex` are competing display
// utilities: a panel that lays itself out as a column has to have `flex` removed
// when hidden, or stylesheet order decides which wins. setWorkspace does the same.
const USER_EDITOR_MODES = [
  ["directory", "user-editor-directory-panel", "user-editor-mode-directory", true],
  ["find", "user-editor-find-panel", "user-editor-mode-find", false],
  ["lookup", "user-editor-lookup-panel", "user-editor-mode-lookup", true],
  ["create", "user-editor-create-panel", "user-editor-mode-create", false],
  ["duplicates", "user-editor-duplicates-panel", "user-editor-mode-duplicates", true],
];

/**
 * Switch mode, asking first if that would throw away unsaved edits.
 *
 * The guard is async — it opens the consent dialog — so it lives here rather
 * than as a flag on the synchronous switch below. Callers that have nothing to
 * lose keep calling `setUserEditorMode` directly and stay synchronous.
 *
 * @returns {Promise<boolean>} false when the operator kept their edits.
 */
async function switchUserEditorMode(mode) {
  if (!(await confirmLeaveEdits())) return false;
  setUserEditorMode(mode);
  return true;
}

function setUserEditorMode(mode) {
  const active = USER_EDITOR_MODES.some(([name]) => name === mode) ? mode : "directory";
  for (const [name, panelId, buttonId, isFlex] of USER_EDITOR_MODES) {
    const isActive = name === active;
    const panel = $(panelId);
    panel?.classList.toggle("hidden", !isActive);
    if (isFlex) panel?.classList.toggle("flex", isActive);
    // Create is the one button in this list that is not a tab — it stays a
    // primary button beside the strip, so its active state is the panel being
    // open, not a tab underline it does not have.
    $(buttonId)?.classList.toggle("workspace-tab-item-active", isActive);
    $(buttonId)?.setAttribute("aria-selected", String(isActive));
  }

  // The account pane exists when there is an account in it, and not before.
  //
  // This used to be shown for every mode except Create, so switching tabs put an
  // empty bordered column titled "Account" beside the grid — 320px of width
  // spent saying nothing, which is the arrangement the shell was built to get
  // rid of everywhere else. Create is still excluded outright: its two-column
  // form does not survive being squeezed into half the workspace, so it takes
  // the whole row whether or not an account was loaded earlier.
  //
  // `detailOpen` rather than `currentUser`: closing the pane with its X is a
  // choice about the pane, not about the account, and a mode switch must not
  // undo it. The account stays loaded and comes back with the next row opened.
  const showDetail = active !== "create" && detailOpen;
  const detailColumn = $("user-editor-detail-column");
  detailColumn?.classList.toggle("hidden", !showDetail);
  detailColumn?.classList.toggle("flex", showDetail);
  // The splitter has nothing to split when the detail column is gone.
  const divider = $("user-editor-divider");
  divider?.classList.toggle("hidden", !showDetail);
  divider?.classList.toggle("flex", showDetail);
  if (active === "directory") onDirectoryShown();
  if (active === "duplicates") onDuplicatesShown();
  return true;
}

// Loaded once per session — a full-domain grouping is stable enough that
// re-fetching on every visit to the tab would just spend the scan cache.
let duplicateIdsLoaded = false;

// dn -> the account payload the bulk actions need. Keyed by DN so a reload that
// re-renders the table keeps whatever is still selected and still present.
const duplicateSelection = new Map();
// Campus ID -> how many accounts it has, for warning about clusters a bulk
// action would empty entirely.
let duplicateClusterSizes = new Map();
// The clusters as last rendered, so the check-all box can select accounts it
// never drew a handler for.
let duplicateClusters = [];

const DUPLICATE_SEVERITY = {
  conflict: ["text-rose-300", "several live accounts"],
  stale: ["text-amber-300", "one live, rest disabled or hidden"],
  hidden: ["text-slate-400", "no live account"],
};

function onDuplicatesShown() {
  if (duplicateIdsLoaded) return;
  loadDuplicateIds().catch((err) => showToast(String(err), "error"));
}

async function loadDuplicateIds({ refresh = false } = {}) {
  const body = $("ue-dup-body");
  const count = $("ue-dup-count");
  if (!body) return;
  body.innerHTML = `<tr><td colspan="5" class="px-3 py-14 text-center text-slate-500">Scanning…</td></tr>`;
  const data = await fetchDuplicateCampusIds({ refresh });
  duplicateIdsLoaded = true;

  const clusters = data.clusters || [];
  const summary = data.summary || {};
  renderSnapshotAge(data.snapshot);
  if (count) {
    count.textContent = clusters.length
      ? `${summary.id_count} ID${summary.id_count === 1 ? "" : "s"} · ${summary.account_count} accounts · ${data.scanned_total} scanned`
      : `No duplicates in ${data.scanned_total} accounts`;
  }
  if (!clusters.length) {
    body.innerHTML = `<tr><td colspan="5" class="px-3 py-14 text-center text-slate-500">No campus ID is on more than one account.</td></tr>`;
    duplicateClusters = [];
    renderDuplicateSelectionBar();
    return;
  }

  duplicateClusterSizes = new Map(
    clusters.map((cluster) => [cluster.student_id, cluster.accounts.length]),
  );
  duplicateClusters = clusters;
  // Anything selected that the rescan no longer returns is gone from AD (or is
  // no longer a duplicate), so it must not linger in the selection.
  const present = new Set(clusters.flatMap((cluster) => cluster.accounts.map((a) => a.dn)));
  for (const dn of [...duplicateSelection.keys()]) {
    if (!present.has(dn)) duplicateSelection.delete(dn);
  }

  body.innerHTML = "";
  for (const cluster of clusters) {
    const [severityClass, severityNote] = DUPLICATE_SEVERITY[cluster.severity] || DUPLICATE_SEVERITY.hidden;
    const tr = document.createElement("tr");
    tr.className = "align-top hover:bg-slate-800/40";
    tr.innerHTML = `
      <td class="px-2 py-2 font-mono text-xs text-slate-200">${escapeText(cluster.student_id)}</td>
      <td class="px-2 py-2 text-xs ${severityClass}" title="${escapeText(severityNote)}">${escapeText(cluster.severity)}</td>
      <td class="px-2 py-2 text-xs text-slate-400">
        <div class="space-y-0.5">${cluster.accounts
          .map(
            (account) =>
              `<div class="flex items-start gap-2">
                 <input type="checkbox" class="dup-select mt-0.5 shrink-0 rounded border-slate-600 bg-slate-800" data-dn="${escapeText(
                   account.dn,
                 )}" aria-label="Select ${escapeText(account.dn)}"${
                   duplicateSelection.has(account.dn) ? " checked" : ""
                 } />
                 <button type="button" class="dup-open shrink-0 text-slate-400 underline decoration-dotted hover:text-sky-400" data-dn="${escapeText(
                   account.dn,
                 )}">open</button>
                 <span class="font-mono text-[11px] ${account.enabled ? "text-slate-300" : "text-slate-500"}">${escapeText(
                   account.dn,
                 )}</span>
                 <span class="shrink-0 text-[11px] ${account.enabled ? "text-emerald-400/70" : "text-slate-600"}">${
                   account.enabled ? "enabled" : "disabled"
                 }${account.excluded_ou ? " · hidden OU" : ""}</span>
               </div>`,
          )
          .join("")}</div>
      </td>
      <td class="px-2 py-2 text-xs text-slate-400">
        <div class="space-y-0.5">${cluster.accounts.map(signInCell).join("")}</div>
      </td>
      <td class="px-2 py-2 text-xs text-slate-400">${escapeText((cluster.names || []).join(" / "))}</td>
    `;
    for (const button of tr.querySelectorAll(".dup-open")) {
      button.addEventListener("click", async () => {
        if (!(await confirmLeaveEdits())) return;
        loadUser({ dn: button.dataset.dn }).catch((err) => showToast(String(err), "error"));
      });
    }
    for (const box of tr.querySelectorAll(".dup-select")) {
      const account = cluster.accounts.find((item) => item.dn === box.dataset.dn);
      box.addEventListener("change", () => {
        if (box.checked) duplicateSelection.set(account.dn, duplicateAccountPayload(cluster, account));
        else duplicateSelection.delete(account.dn);
        renderDuplicateSelectionBar();
      });
    }
    body.appendChild(tr);
  }
  renderDuplicateSelectionBar();
}

function duplicateAccountPayload(cluster, account) {
  return {
    distinguished_name: account.dn,
    display_name: account.display_name || "",
    extension_attribute3: cluster.student_id,
    sam_account_name: account.sam_account_name || "",
    mail: account.mail || "",
    category: "DUPLICATE_ID_CLEANUP",
  };
}

function duplicateAccountCount() {
  return duplicateClusters.reduce((total, cluster) => total + cluster.accounts.length, 0);
}

/**
 * Tick or clear every account in the table.
 *
 * Selecting all of a duplicates table means selecting the live account in every
 * cluster too, which is never the whole intent — but it is a reasonable starting
 * point to untick from, and the bulk action still names any cluster the
 * selection would empty before it runs.
 */
function setAllDuplicatesSelected(selected) {
  for (const cluster of duplicateClusters) {
    for (const account of cluster.accounts) {
      if (selected) duplicateSelection.set(account.dn, duplicateAccountPayload(cluster, account));
      else duplicateSelection.delete(account.dn);
    }
  }
  for (const box of document.querySelectorAll("#ue-dup-body .dup-select")) {
    box.checked = duplicateSelection.has(box.dataset.dn);
  }
  renderDuplicateSelectionBar();
}

function renderDuplicateSelectAll() {
  const box = $("ue-dup-select-all");
  if (!box) return;
  const total = duplicateAccountCount();
  const chosen = duplicateSelection.size;
  box.checked = total > 0 && chosen >= total;
  box.indeterminate = chosen > 0 && chosen < total;
  box.disabled = total === 0;
}

/**
 * One account's last sign-in, labelled with where it came from.
 *
 * "not in M365" is deliberately distinct from "never": an AD account with no
 * cloud object was never synced, which is a strong hint it is the dead one.
 * Shown as "never" it would look identical to a synced account that is idle.
 */
function signInCell(account) {
  if (account.last_sign_in_state === "no_cloud_account") {
    return `<div class="text-slate-600" title="No matching Entra object — this account was never synced">not in M365</div>`;
  }
  if (account.last_sign_in_state === "never" || account.last_sign_in_days === null) {
    return `<div class="text-slate-600">never</div>`;
  }
  const days = account.last_sign_in_days;
  const label = days === 0 ? "today" : `${days}d ago`;
  const source = account.last_sign_in_source === "m365" ? "M365" : "AD";
  const tone = days > 365 ? "text-slate-600" : days > 90 ? "text-amber-300/80" : "text-slate-300";
  return `<div class="${tone}">${escapeText(label)} <span class="text-[10px] text-slate-500">${source}</span></div>`;
}

function renderSnapshotAge(snapshot) {
  // Keep the rail chip in step: this table just read a snapshot, so the rail
  // knows its age without asking the server again.
  publishSnapshot(snapshot);

  const label = $("ue-dup-snapshot");
  if (!label) return;
  if (!snapshot) {
    label.textContent = "";
    return;
  }
  const cloud = snapshot.has_cloud
    ? "AD + M365"
    : `AD only — ${snapshot.sources?.m365?.error || "no M365 data"}`;
  label.textContent = `snapshot: ${cloud}, ${formatRelativeAge(snapshot.age_seconds)}`;
  label.classList.toggle("text-amber-400/80", !snapshot.has_cloud);
}

function renderDuplicateSelectionBar() {
  const bar = $("ue-dup-selection-bar");
  const count = $("ue-dup-selection-count");
  const deleteBtn = $("ue-dup-delete-btn");
  if (!bar) return;
  const total = duplicateSelection.size;
  bar.classList.toggle("hidden", total === 0);
  bar.classList.toggle("flex", total > 0);
  if (count) count.textContent = `${total} account${total === 1 ? "" : "s"} selected`;
  renderDuplicateSelectAll();
  // Visible either way: hiding it left operators hunting for a button that the
  // config switch or the ad.delete permission had quietly removed.
  applyAccountDeleteGate(
    deleteBtn,
    "Delete the selected accounts from Active Directory — cannot be undone",
  );
}

function clearDuplicateSelection() {
  duplicateSelection.clear();
  loadDuplicateIds().catch((err) => showToast(String(err), "error"));
}

/**
 * Campus IDs where every account is selected. Emptying a cluster is legitimate —
 * sometimes an ID belongs to nobody — but it is worth saying out loud, because
 * a selection made cluster by cluster can add up to it without anyone deciding.
 */
function fullySelectedClusters() {
  const perCluster = new Map();
  for (const account of duplicateSelection.values()) {
    const id = account.extension_attribute3;
    perCluster.set(id, (perCluster.get(id) || 0) + 1);
  }
  return [...perCluster.entries()]
    .filter(([id, selectedCount]) => selectedCount >= (duplicateClusterSizes.get(id) || Infinity))
    .map(([id]) => id);
}

async function runDuplicateBulkAction(mode, button) {
  const accounts = [...duplicateSelection.values()];
  if (!accounts.length) {
    showToast("Select at least one account first", "info");
    return;
  }

  const deleting = mode === "delete";
  const emptied = fullySelectedClusters();

  const choice = await confirmAction({
    title: deleting
      ? `Delete ${accounts.length} account${accounts.length === 1 ? "" : "s"} from AD`
      : `Retire ${accounts.length} account${accounts.length === 1 ? "" : "s"} to the DISABLED OU`,
    tier: "high",
    intent: deleting
      ? "The accounts and their addresses are removed from Active Directory."
      : "Each account is disabled and moved to the DISABLED OU. Reversible.",
    rows: accountRows(accounts, { tone: deleting ? "crit" : "warn" }),
    notes: [
      ...(deleting
        ? [
          "This cannot be undone from Warden. Recovery depends on the AD Recycle Bin.",
          "The matching Entra accounts go on the next sync.",
        ]
        : []),
      ...(emptied.length
        ? [`This removes every account for ${emptied.length} campus ID${emptied.length === 1 ? "" : "s"}: ${emptied.slice(0, 5).join(", ")}${emptied.length > 5 ? "…" : ""}.`]
        : []),
    ],
    phrase: deleting ? "DELETE" : "DISABLE",
    confirmLabel: deleting ? `Delete ${accounts.length}` : `Retire ${accounts.length}`,
  });
  if (choice !== CONFIRMED) return;

  await withLoading(
    button,
    async () => {
      const job = await runJobActivity({
        title: deleting
          ? `Delete ${accounts.length} account${accounts.length === 1 ? "" : "s"}`
          : `Retire ${accounts.length} account${accounts.length === 1 ? "" : "s"}`,
        activeLabel: deleting ? "Deleting…" : "Retiring…",
        work: () => (deleting
          ? deleteAdAccounts({ accounts, dryRun: false, confirm: "DELETE" })
          : runRemediation({
              actions: accounts.map((account) => ({ action: "DISABLE", ...account })),
              dryRun: false,
              targetOu: "",
            })),
        after: async () => {
          duplicateSelection.clear();
          await loadDuplicateIds();
        },
      });
      openJobReport(job.job_id);
      return job;
    },
    { loadingLabel: deleting ? "Deleting…" : "Retiring…" },
  );
}

function escapeText(value) {
  const node = document.createElement("span");
  node.textContent = value ?? "";
  return node.innerHTML;
}

async function handleCreatePreview(button) {
  const form = collectCreateForm();
  if (!form.givenName || !form.surname || !form.studentId) {
    throw new Error("Given name, surname, and ID are required.");
  }
  await withLoading(button, async () => {
    const result = await planAdUserCreate(form);
    renderCreatePreview(result);
    showToast(
      result.can_create ? "Preview ready — safe to create" : "Preview complete — review collisions",
      result.can_create ? "success" : "warning",
    );
    return result;
  }, { loadingLabel: "Planning…" });
}

async function handleCreateLive(button) {
  if (!createPlan?.planned_row) throw new Error("Run Preview create first.");
  if (!createPlan.can_create) throw new Error("Create blocked — resolve collisions shown in preview.");
  const row = createPlan.planned_row;
  const choice = await confirmAction({
    title: "Create this account in Active Directory",
    tier: "medium",
    intent: `A new account is created in ${createPlan.target_ou || "the configured target OU"}.`,
    diff: [
      { label: "Display name", from: "—", to: row.display_name || "—" },
      { label: "sAMAccountName", from: "—", to: row.sam_account_name || "—" },
      { label: "Mail / UPN", from: "—", to: row.mail || row.user_principal_name || "—" },
    ],
    notes: ["The password is generated server-side and never shown in the UI."],
    confirmLabel: "Create in AD",
  });
  if (choice !== CONFIRMED) return;

  await withLoading(button, async () => {
    const runAdsync = Boolean($("ue-create-run-adsync")?.checked);
    const assignLicense = Boolean($("ue-create-assign-license")?.checked);
    const phases = [
      { id: "create", label: "Create in AD" },
      ...(runAdsync ? [{ id: "sync", label: "AD Connect sync" }] : []),
      ...(assignLicense ? [{ id: "license", label: "Assign license" }] : []),
      { id: "report", label: "Report" },
    ];
    const job = await runWithActivity("Create account", phases, async ({ setPhase, log }) => {
      setPhase("create", "active", "Creating in Active Directory…");
      const result = await createAdUser({
        plannedRow: row,
        dryRun: false,
        runAdsync,
        assignLicense,
        password: $("ue-create-password")?.value || "",
      });
      const created = result.rows?.[0];
      const status = created?.status || (result.summary?.CREATED ? "CREATED" : created?.status);
      setPhase("create", status === "CREATED" ? "done" : "warn", status || "Complete");
      if (runAdsync) setPhase("sync", "done", "Included in create");
      if (assignLicense) setPhase("license", "done", "Included in create");
      if (result.job_id) log(`Job ${result.job_id}`);
      setPhase("report", "done", "Report ready");
      if (status && status !== "CREATED") {
        showToast(`${status} — ${(created?.messages || []).join(" ")}`, "warning");
      }
      if (created?.distinguished_name) {
        setUserEditorMode("find");
        await loadUser({ dn: created.distinguished_name });
      }
      return result;
    });
    return job;
  }, { loadingLabel: "Creating…" });
}

/** First view of the Users workspace loads the directory — never at app boot. */
export function onUserEditorWorkspaceShown() {
  if (!$("user-editor-directory-panel")?.classList.contains("hidden")) {
    onDirectoryShown();
  }
}

let usersShell = null;

export function wireUserEditor() {
  usersShell = initShell({
    name: "users",
    containerId: "users-shell",
    // No source pane: the mode stack that filled it is a tab strip above the
    // shell now, and nothing else in this workspace configures a scan from a
    // left-hand column. initShell skips the source wiring when it has no ids.
    inspectorId: "user-editor-detail-column",
    inspectorDividerId: "user-editor-divider",
    inspectorCloseId: "user-editor-detail-close",
    minInspectorPx: 380,
    maxInspectorPx: 760,
  });

  // Closing the pane with its X is a choice about the pane, so a later mode
  // switch has to respect it. The account stays loaded — reopening a row brings
  // the pane straight back with it.
  usersShell?.onInspectorClose(() => {
    detailOpen = false;
  });

  initUserInspector();

  // Asked once, not per account: whether Banner is reachable is a property of
  // the install. Deliberately not awaited — the panel is hidden until it
  // answers, and an install without Banner never has to wait on the failure.
  loadBannerStatus().then(() => {
    if (currentUser) resetBannerPanel(currentUser);
  });

  wireDirectory({
    onSelect: async ({ dn }) => {
      // The grid stays put — the account opens in the detail column beside it,
      // so clicking through a filtered list never costs you the list.
      if (!(await confirmLeaveEdits())) return;
      loadUser({ dn }).catch((err) => showToast(String(err), "error"));
    },
  });
  $("user-editor-mode-directory")?.addEventListener("click", async () => {
    if (await switchUserEditorMode("directory")) clearCreateTemplate();
  });
  $("user-editor-mode-find")?.addEventListener("click", async () => {
    if (await switchUserEditorMode("find")) clearCreateTemplate();
  });
  $("user-editor-mode-lookup")?.addEventListener("click", async () => {
    if (await switchUserEditorMode("lookup")) clearCreateTemplate();
  });
  $("user-editor-mode-create")?.addEventListener("click", async () => {
    if (await switchUserEditorMode("create")) updateCreateIdLabel();
  });
  $("user-editor-mode-duplicates")?.addEventListener("click", async () => {
    if (await switchUserEditorMode("duplicates")) clearCreateTemplate();
  });
  // Refreshing the snapshot lives in the System rail now — it replaces what
  // every screen reads, so it was never this panel's to own. Re-read the table
  // when the rail says the snapshot changed underneath us.
  onSnapshotRefreshed(() => {
    if (!duplicateIdsLoaded) return;
    return loadDuplicateIds();
  });
  $("ue-dup-retire-btn")?.addEventListener("click", (event) =>
    runDuplicateBulkAction("retire", event.currentTarget),
  );
  $("ue-dup-delete-btn")?.addEventListener("click", (event) =>
    runDuplicateBulkAction("delete", event.currentTarget),
  );
  $("ue-dup-select-all")?.addEventListener("change", (event) => {
    setAllDuplicatesSelected(event.target.checked);
  });
  $("ue-dup-clear-selection-btn")?.addEventListener("click", clearDuplicateSelection);
  window.addEventListener("beforeunload", (event) => {
    if (!isEditDirty() && !isCreateDirty()) return;
    // Browsers show their own wording; returnValue just has to be set.
    event.preventDefault();
    event.returnValue = "";
  });
  renderRecentUsers();
  $("ue-copy-link-btn")?.addEventListener("click", () => {
    if (!currentUser) return;
    writeUserUrl(currentUser);
    const link = window.location.href;
    navigator.clipboard?.writeText(link).then(
      () => showToast("Link copied", "success"),
      () => showCopyFallback(link, { title: "Copy link to this account" }),
    );
  });
  $("ue-use-template-btn")?.addEventListener("click", (e) => {
    handleUseAsTemplate(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  document.querySelectorAll('input[name="ue-create-type"]').forEach((input) => {
    input.addEventListener("change", updateCreateIdLabel);
  });
  $("ue-create-use-school-email")?.addEventListener("change", (e) => {
    $("ue-create-mail-override")?.classList.toggle("hidden", !e.target.checked);
  });
  $("ue-create-preview-btn")?.addEventListener("click", (e) => {
    handleCreatePreview(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-create-live-btn")?.addEventListener("click", (e) => {
    handleCreateLive(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("user-editor-search-btn")?.addEventListener("click", (e) => {
    handleSearch(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("user-editor-query")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      handleSearch($("user-editor-search-btn")).catch((err) => showToast(String(err), "error"));
    }
  });
  $("ue-edit-dry-btn")?.addEventListener("click", (e) => {
    handleEdit(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-edit-btn")?.addEventListener("click", (e) => {
    handleEdit(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-heal-dry-btn")?.addEventListener("click", (e) => {
    handleHeal(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-heal-btn")?.addEventListener("click", (e) => {
    handleHeal(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  registerRestoreOuSelect($("ue-enable-ou"));
  wireSsoAddressMode({ selectId: "ue-sso-mode", addressWrapId: "ue-sso-address-wrap" });
  $("ue-disable-dry-btn")?.addEventListener("click", (e) => {
    handleDisableAccount(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-disable-btn")?.addEventListener("click", (e) => {
    handleDisableAccount(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-enable-dry-btn")?.addEventListener("click", (e) => {
    handleEnableAccount(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-enable-btn")?.addEventListener("click", (e) => {
    handleEnableAccount(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-delete-dry-btn")?.addEventListener("click", (e) => {
    handleDeleteAccount(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-delete-btn")?.addEventListener("click", (e) => {
    handleDeleteAccount(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-sso-dry-btn")?.addEventListener("click", (e) => {
    handleSendSsoDocument(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-sso-send-btn")?.addEventListener("click", (e) => {
    handleSendSsoDocument(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-password-mode")?.addEventListener("change", (e) => {
    $("ue-password-wrap")?.classList.toggle("hidden", e.currentTarget.value !== "custom");
  });
  $("ue-password-generate-btn")?.addEventListener("click", () => {
    handleGeneratePassword();
  });
  $("ue-create-password-generate-btn")?.addEventListener("click", () => {
    const input = $("ue-create-password");
    if (!input) return;
    input.value = generateFriendlyPassword();
    // Revealed for the same reason the reset panel reveals: a generated
    // password nobody has read is one nobody can hand over.
    input.type = "text";
    input.focus();
    input.select();
  });
  $("ue-password-dry-btn")?.addEventListener("click", (e) => {
    handleResetPassword(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-password-btn")?.addEventListener("click", (e) => {
    handleResetPassword(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-rename-dry-btn")?.addEventListener("click", (e) => {
    handleRename(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-rename-btn")?.addEventListener("click", (e) => {
    handleRename(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-pilot-preview-btn")?.addEventListener("click", (e) => {
    handlePilotPreview(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-pilot-migrate-btn")?.addEventListener("click", (e) => {
    handlePilotMigrate(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-banner-dry-btn")?.addEventListener("click", (e) => {
    handleBannerDryRun(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-banner-post-btn")?.addEventListener("click", (e) => {
    handleBannerPost(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  // Editing the address disarms the post: the plan on screen was computed for
  // the address that was in the box when the dry-run ran.
  $("ue-banner-email")?.addEventListener("input", () => {
    syncBannerPostButton();
  });
  $("ue-cloud-check-btn")?.addEventListener("click", (e) => {
    handleCloudCheck(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-fix-dry-btn")?.addEventListener("click", (e) => {
    handleCloudFix(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-fix-btn")?.addEventListener("click", (e) => {
    handleCloudFix(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-diagnose-btn")?.addEventListener("click", (e) => {
    handleDiagnoseSync(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-link-dry-btn")?.addEventListener("click", (e) => {
    handleLinkSyncAnchor(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-link-btn")?.addEventListener("click", (e) => {
    handleLinkSyncAnchor(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-auth-phone-dry-btn")?.addEventListener("click", (e) => {
    handleAuthPhone(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-auth-phone-btn")?.addEventListener("click", (e) => {
    handleAuthPhone(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
}
