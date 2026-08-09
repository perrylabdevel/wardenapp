/**
 * The consent layer — one in-app dialog for every destructive action.
 *
 * Warden used to gate live directory writes behind `window.confirm` and
 * `window.prompt`. Twenty-four call sites, and every one of them had the same
 * four problems:
 *
 * * a native dialog renders one line of plain text, so "Apply DISABLE to 47
 *   selected account(s)?" could never say *which* 47, or that six of them were
 *   flagged as service accounts;
 * * it ignores the theme entirely, so the riskiest moment in the app was also
 *   the only unstyled one;
 * * after a few dialogs the browser offers "prevent this page from creating
 *   more", which silently removes the guard rail;
 * * it blocks the event loop, freezing job polling and the activity pane while
 *   an operator reads it.
 *
 * The typed-phrase paths were worse still: `confirm()` followed by `prompt()`,
 * two stacked OS boxes, the second with no reference to what it was confirming.
 *
 * This module replaces all of that with a single `<dialog>` whose shell lives in
 * index.html. It shows the impact — a row manifest, an attribute diff, the
 * target OU — and puts the typed phrase inline. Where a dry run exists, it is
 * offered *inside* the dialog, so the safe path is one click from the dangerous
 * one rather than a cancel-and-hunt away.
 *
 * The API returns a string rather than a boolean because there are three
 * outcomes, not two:
 *
 *     const choice = await confirmAction({ ... });
 *     if (choice !== CONFIRMED) return;   // covers cancel *and* dry-run
 *
 * The server still enforces the typed phrase on the endpoints that require it.
 * This is the UI half of a control, never the whole of it.
 */

import { $, confirmationsSuppressed, showToast } from "./ui.js";
import { escapeHtml } from "./format.js";

export const CONFIRMED = "confirm";
export const DRY_RUN = "dry-run";
export const CANCELLED = "";

/** How many manifest rows to render before falling back to a count. */
const MANIFEST_LIMIT = 200;

/**
 * Turn directory rows into a manifest, whatever shape they arrived in.
 *
 * Audit findings, job report rows, directory rows and user-editor candidates
 * all name their fields differently, and none of them carries every field. This
 * picks the most human label available and the most identifying detail, so a
 * caller can hand over whatever it already has.
 */
export function accountRows(rows = [], { tone = "" } = {}) {
  return rows.map((row) => ({
    label:
      row.display_name
      || row.sam_account_name
      || row.user_principal_name
      || row.mail
      || "(unnamed account)",
    detail:
      row.user_principal_name
      || row.mail
      || row.distinguished_name
      || row.cloud_id
      || "",
    tone,
  }));
}

let openResolve = null;

function dialogEl() {
  return $("consent-dialog");
}

/**
 * Rows the operator is about to affect, rendered as a scrollable manifest.
 *
 * Each row is `{ label, detail, tone }` — tone drives the severity stripe and is
 * one of "", "ok", "warn", "crit". Anything longer than MANIFEST_LIMIT is
 * truncated with an honest note rather than silently cut.
 */
function renderManifest(rows) {
  const wrap = $("consent-manifest");
  const body = $("consent-manifest-rows");
  const note = $("consent-manifest-note");
  if (!wrap || !body || !note) return;

  if (!rows?.length) {
    wrap.classList.add("hidden");
    note.classList.add("hidden");
    body.innerHTML = "";
    return;
  }

  const shown = rows.slice(0, MANIFEST_LIMIT);
  body.innerHTML = shown
    .map((row) => {
      const tone = row.tone ? ` consent-row-${escapeHtml(row.tone)}` : "";
      return `<tr class="consent-row${tone}">
        <td class="consent-row-label">${escapeHtml(row.label ?? "")}</td>
        <td class="consent-row-detail">${escapeHtml(row.detail ?? "")}</td>
      </tr>`;
    })
    .join("");
  wrap.classList.remove("hidden");

  const hidden = rows.length - shown.length;
  if (hidden > 0) {
    note.textContent = `Showing ${shown.length} of ${rows.length} — ${hidden} more will also be affected.`;
    note.classList.remove("hidden");
  } else {
    note.textContent = `${rows.length} row${rows.length === 1 ? "" : "s"}`;
    note.classList.remove("hidden");
  }
}

/** Attribute changes as before/after pairs. */
function renderDiff(diff) {
  const wrap = $("consent-diff");
  if (!wrap) return;
  if (!diff?.length) {
    wrap.classList.add("hidden");
    wrap.innerHTML = "";
    return;
  }
  wrap.innerHTML = diff
    .map(
      (entry) => `<div class="consent-diff-row">
        <span class="consent-diff-label">${escapeHtml(entry.label ?? "")}</span>
        <span class="consent-diff-from">${escapeHtml(entry.from ?? "—")}</span>
        <span class="consent-diff-arrow" aria-hidden="true">→</span>
        <span class="consent-diff-to">${escapeHtml(entry.to ?? "—")}</span>
      </div>`,
    )
    .join("");
  wrap.classList.remove("hidden");
}

/** Free-text warnings shown above the action buttons. */
function renderNotes(notes) {
  const list = $("consent-notes");
  if (!list) return;
  if (!notes?.length) {
    list.classList.add("hidden");
    list.innerHTML = "";
    return;
  }
  list.innerHTML = notes.map((note) => `<li>${escapeHtml(note)}</li>`).join("");
  list.classList.remove("hidden");
}

/**
 * Gate the confirm button on an exact typed phrase.
 *
 * Comparison is case-insensitive and trimmed, matching what the old
 * `confirmHighImpact` accepted, so muscle memory still works.
 */
function wirePhraseGate(phrase) {
  const wrap = $("consent-phrase-wrap");
  const input = $("consent-phrase-input");
  const label = $("consent-phrase");
  const confirmBtn = $("consent-confirm");
  if (!wrap || !input || !label || !confirmBtn) return;

  input.value = "";
  if (!phrase) {
    wrap.classList.add("hidden");
    confirmBtn.disabled = false;
    return;
  }

  label.textContent = phrase;
  wrap.classList.remove("hidden");
  confirmBtn.disabled = true;
  input.oninput = () => {
    confirmBtn.disabled = input.value.trim().toUpperCase() !== phrase.toUpperCase();
  };
}

function settle(result) {
  const resolve = openResolve;
  openResolve = null;
  const dialog = dialogEl();
  if (dialog?.open) dialog.close();
  if (resolve) resolve(result);
}

/**
 * Ask the operator to confirm something that changes the directory.
 *
 * @param {object} options
 * @param {string} options.title      What is about to happen, as a headline.
 * @param {string} [options.intent]   One line of detail — the target OU, the new value.
 * @param {"low"|"medium"|"high"} [options.tier]  Drives styling and the default phrase.
 * @param {Array}  [options.rows]     Manifest of `{ label, detail, tone }`.
 * @param {Array}  [options.diff]     Attribute changes as `{ label, from, to }`.
 * @param {Array}  [options.notes]    Warnings shown above the buttons.
 * @param {string} [options.phrase]   Typed phrase; defaults to "CONFIRM" at tier "high".
 * @param {string} [options.confirmLabel]
 * @param {string} [options.dryRunLabel]  When set, offers the dry-run escape hatch.
 * @param {boolean} [options.suppressible]  False for a dialog the admin toggle
 *   must never skip — see below.
 * @returns {Promise<string>} CONFIRMED, DRY_RUN, or CANCELLED.
 */
export function confirmAction({
  title,
  intent = "",
  tier = "medium",
  rows = [],
  diff = [],
  notes = [],
  phrase = "",
  confirmLabel = "Confirm",
  dryRunLabel = "",
  suppressible = true,
} = {}) {
  // The admin opt-out. It answers CONFIRMED without rendering anything, which is
  // the whole of what it does — the caller then runs exactly the request it was
  // always going to run, typed-confirmation header and all, and the server
  // applies every check it applied before.
  //
  // The toast is not decoration. Suppressing the dialog removes the only place
  // the app said out loud what an action was about to do, and an admin who has
  // mis-clicked deserves to find that out from something other than the job
  // report. It names the action and stays on screen; it does not ask.
  //
  // `suppressible: false` is for the dialogs that are not action confirmations
  // at all. The two discard guards in the user editor are the case: their
  // "confirm" throws away edits the operator typed and cannot get back, and it
  // does so with no job, no report and no undo. Skipping those would not be
  // trusting an admin with a dangerous button, it would be deleting their work
  // for them because they navigated.
  if (suppressible && confirmationsSuppressed()) {
    showToast(`${title || "Action"} — confirmed automatically`, "warning");
    return Promise.resolve(CONFIRMED);
  }

  const dialog = dialogEl();

  // No dialog in the DOM should never silently mean "yes". Refusing is the safe
  // failure, and it is loud enough that a missing shell gets noticed.
  if (!dialog || typeof dialog.showModal !== "function") {
    showToast("Confirmation dialog unavailable — action cancelled", "error");
    return Promise.resolve(CANCELLED);
  }

  // A second call while one is open would orphan the first promise.
  if (openResolve) settle(CANCELLED);

  const effectivePhrase = phrase || (tier === "high" ? "CONFIRM" : "");

  $("consent-title").textContent = title || "Confirm";
  const intentEl = $("consent-intent");
  intentEl.textContent = intent;
  intentEl.classList.toggle("hidden", !intent);

  const tierEl = $("consent-tier");
  tierEl.textContent = tier === "high" ? "High impact" : tier === "low" ? "Confirm" : "Live change";
  tierEl.className = `consent-tier consent-tier-${tier}`;

  renderDiff(diff);
  renderManifest(rows);
  renderNotes(notes);
  wirePhraseGate(effectivePhrase);

  const confirmBtn = $("consent-confirm");
  confirmBtn.textContent = confirmLabel;
  confirmBtn.className = tier === "high" ? "btn btn-danger" : "btn btn-primary";

  const dryBtn = $("consent-dry-run");
  dryBtn.textContent = dryRunLabel || "Dry-run instead";
  dryBtn.classList.toggle("hidden", !dryRunLabel);

  dialog.dataset.tier = tier;
  dialog.showModal();

  // Focus the safest control, not the destructive one. With a typed phrase the
  // input is the only way forward, so it wins.
  if (effectivePhrase) $("consent-phrase-input").focus();
  else $("consent-cancel").focus();

  return new Promise((resolve) => {
    openResolve = resolve;
  });
}

/**
 * Show text the clipboard API refused to take.
 *
 * This replaces a `window.prompt` used as a copy fallback — not a confirmation,
 * but the same objection applies: it was an unstyled OS box, and its text was
 * not selectable in a way that helped.
 */
export function showCopyFallback(text, { title = "Copy" } = {}) {
  const dialog = $("copy-dialog");
  const area = $("copy-dialog-text");
  const heading = $("copy-dialog-title");
  if (!dialog || !area || typeof dialog.showModal !== "function") {
    showToast("Copy failed — clipboard unavailable", "error");
    return;
  }
  if (heading) heading.textContent = title;
  area.value = text;
  dialog.showModal();
  area.focus();
  area.select();
}

/**
 * Wire the dialog shells once at startup.
 *
 * The footer buttons resolve the open promise; `close` catches every other way
 * out — Esc, the backdrop, a programmatic close — and treats them all as cancel.
 */
export function wireConfirmDialog() {
  const dialog = dialogEl();
  if (dialog) {
    $("consent-confirm")?.addEventListener("click", (event) => {
      event.preventDefault();
      settle(CONFIRMED);
    });
    $("consent-dry-run")?.addEventListener("click", (event) => {
      event.preventDefault();
      settle(DRY_RUN);
    });
    $("consent-cancel")?.addEventListener("click", (event) => {
      event.preventDefault();
      settle(CANCELLED);
    });
    // Esc and backdrop dismissal both land here.
    dialog.addEventListener("close", () => {
      if (openResolve) settle(CANCELLED);
    });
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) settle(CANCELLED);
    });
  }

  const copyDialog = $("copy-dialog");
  if (copyDialog) {
    $("copy-dialog-close")?.addEventListener("click", (event) => {
      event.preventDefault();
      copyDialog.close();
    });
    copyDialog.addEventListener("click", (event) => {
      if (event.target === copyDialog) copyDialog.close();
    });
  }
}
