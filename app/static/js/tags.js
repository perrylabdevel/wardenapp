/**
 * Clickable value tags.
 *
 * Every grid in the app prints the same handful of controlled vocabularies —
 * a status, a category, an action, a flag, a user type — and until now they
 * were the fastest thing on the row to read and the only thing you could not
 * act on. Seeing `DUPLICATE_EXT3` on an audit finding meant scrolling back to
 * the toolbar and retyping it into a filter box that already had an entry for
 * exactly that value.
 *
 * A tag is that same value rendered as a button. Clicking one drives the
 * table's *own* filter control rather than holding a second, hidden filter
 * state: the select above the grid moves, and an operator can see what is
 * applied and clear it the way they always could. Clicking the tag that is
 * already applied clears it, so a tag is a toggle rather than a one-way door.
 *
 * Tone is derived here, once, from the value itself. The colour maps used to
 * live in three files — `STATUS_COLORS` in ui.js, `AUDIT_CATEGORY_COLORS`
 * beside it, another `STATUS_COLORS` in name-lookup.js — and they disagreed
 * about `SOFT_DELETED` and about whether `DISABLED` was a warning. One map
 * means a value reads the same in every table it appears in.
 */

import { escapeHtml } from "./format.js";

/** Tones, in the app's existing feedback vocabulary. */
const OK = "ok";
const WARN = "warn";
const DANGER = "danger";
const INFO = "info";
const ALT = "alt";
const NEUTRAL = "neutral";

/**
 * Value → tone. Anything absent falls back to neutral, which is the right
 * answer for a vocabulary this module has not been told about: a grey tag is
 * still clickable, it just makes no claim about severity.
 */
const TAG_TONES = new Map(Object.entries({
  // Import / reconcile outcomes
  READY: OK,
  CREATED: OK,
  UPDATED: OK,
  LINKED: OK,
  FILLED: OK,
  ENABLED: OK,
  RESTORED: OK,
  NEEDS_REVIEW: WARN,
  DUPLICATE_ID: WARN,
  DUPLICATE_MAIL: WARN,
  SKIPPED: NEUTRAL,
  SKIP: NEUTRAL,
  SAM_SUFFIXED: INFO,
  EMAIL_SUFFIXED: INFO,
  FAILED: DANGER,
  DELETED: DANGER,
  DRY_DELETE: WARN,
  DRY_ENABLE: INFO,

  // Reconcile actions
  CREATE: OK,
  MIGRATE: INFO,
  FILL: INFO,
  UPDATE: WARN,
  LINK: WARN,

  // Audit categories
  DUPLICATE_EXT3: DANGER,
  DUPLICATE_UPN: DANGER,
  DUPLICATE_SAM: DANGER,
  CSV_MISSING_AD: DANGER,
  CSV_DUPLICATE_ID_IN_AD: DANGER,
  MISSPELLING: DANGER,
  STALE_ONMICROSOFT: DANGER,
  STALE: WARN,
  MISSING_EXT3: WARN,
  NAME_ORDER: WARN,
  MISSING_ONMICROSOFT: WARN,
  CSV_MAIL_OTHER_ID: WARN,
  CSV_ID_MAIL_MISMATCH: WARN,
  CSV_MATCH: OK,
  GRAPH_LAG: OK,
  OU_SUMMARY: INFO,
  SOFT_DELETED: ALT,
  AD_DELETED: ALT,
  DOMAIN_GLUED: ALT,
  AD_ONLY: ALT,
  DISABLED: NEUTRAL,

  // Sync health. The engine-wide categories read DANGER because while one of
  // them is true nothing syncs for anyone — the account rows underneath are a
  // snapshot of the last cycle that ran, not a second set of problems.
  SERVICE_STOPPED: DANGER,
  STAGING_MODE: DANGER,
  SCHEDULER_DISABLED: DANGER,
  CONNECTOR_DOWN: DANGER,
  SCHEMA_ATTRIBUTE_MISSING: DANGER,
  SCHEDULER_STALLED: WARN,
  // Not an outcome at all: a check that could not run. It reads WARN because
  // "we could not look" must never sit quieter than "we looked and it is fine".
  CHECK_DID_NOT_RUN: WARN,
  RUN_ERRORS: WARN,
  PENDING_EXPORTS: WARN,
  DUPLICATE_PROXY_ADDRESS: DANGER,
  DUPLICATE_ATTRIBUTE: DANGER,
  INVALID_SOFT_MATCH: DANGER,
  INVALID_ATTRIBUTE_VALUE: WARN,
  LARGE_ATTRIBUTE: WARN,
  FEDERATED_DOMAIN_CHANGE: WARN,
  OBJECT_SYNC_ERROR: WARN,
  DRY_HEAL: INFO,
  APPLIED: OK,

  // Roster licensing. Only the values this map does not already carry: READY,
  // NOT_FOUND and AMBIGUOUS are here from the import and lookup vocabularies,
  // and re-declaring them would silently retone those grids — a later key wins
  // in an object literal, so a duplicate is not a duplicate, it is an override.
  ALREADY_ASSIGNED: OK,
  ASSIGNED: OK,
  DRY_ASSIGN: INFO,
  NO_CLOUD_USER: WARN,
  NO_UPN: WARN,
  LOOKUP_FAILED: DANGER,
  INVALID_ID: WARN,
  NO_ID: WARN,
  DUPLICATE: NEUTRAL,
  PENDING: NEUTRAL,
  GROUP_LICENSED: WARN,
  NEEDS_GROUP_MOVE: INFO,
  GROUP_MOVE_PENDING: INFO,
  DRY_GROUP_MOVE: INFO,
  QUEUED: INFO,
  REPLACED: OK,

  // Name lookup
  FOUND: OK,
  NOT_FOUND: DANGER,
  AMBIGUOUS: WARN,
  PARSE_ERROR: NEUTRAL,

  // Notification outcomes
  SENT: OK,
  NO_ADDRESS: WARN,
  SUPPRESSED: NEUTRAL,
  NOT_ATTEMPTED: NEUTRAL,
}));

/** The tone a value reads in, in any table. */
export function tagTone(value) {
  const key = String(value ?? "").trim().toUpperCase();
  if (!key) return NEUTRAL;
  if (TAG_TONES.has(key)) return TAG_TONES.get(key);
  // A dry-run variant of an outcome carries the outcome's meaning at a lower
  // volume — DRY_DISABLE is a planned disable, not an unknown word.
  if (key.startsWith("DRY_") && TAG_TONES.has(key.slice(4))) return WARN;
  return NEUTRAL;
}

/** `DUPLICATE_EXT3` reads as `DUPLICATE EXT3` — same word, less shouting. */
export function tagLabel(value) {
  return String(value ?? "").replace(/_/g, " ");
}

/**
 * One tag.
 *
 * `filter` is the value handed to the click handler, and defaults to the raw
 * value — the two differ only where the label is prettied up but the filter
 * has to stay exact, which is every status and category in the app.
 *
 * A tag with no `filter` renders as a static chip: same shape and tone, no
 * button, no pointer. That is what a value nothing can be filtered by should
 * look like, rather than a control that does nothing when clicked.
 *
 * `mini` is for a tag riding alongside another in one narrow cell — the
 * Student/Staff mark next to a status. At full size the pair no longer fits a
 * 100px column and wraps, which costs every row in the grid a second line.
 */
export function tagHtml(value, { label, tone, title, filter, active = false, kind = "", mini = false } = {}) {
  const text = label ?? tagLabel(value);
  if (text === "") return "";
  const classes = [
    "grid-tag",
    `grid-tag-${tone || tagTone(value)}`,
    mini ? "grid-tag-mini" : "",
    active ? "grid-tag-active" : "",
  ].filter(Boolean).join(" ");

  const filterValue = filter === undefined ? String(value ?? "") : filter;
  if (filterValue === "" || filterValue === null) {
    return `<span class="${classes}">${escapeHtml(text)}</span>`;
  }

  const hint = title ?? (active
    ? `Showing only ${text} — click to clear the filter`
    : `Filter this table to ${text}`);
  return `<button type="button" class="${classes}" data-tag="${escapeHtml(filterValue)}"`
    + `${kind ? ` data-tag-kind="${escapeHtml(kind)}"` : ""}`
    + ` title="${escapeHtml(hint)}">${escapeHtml(text)}</button>`;
}

/** Several tags in a row — flags, parse notes, anything list-shaped. */
export function tagListHtml(values, options = {}) {
  const list = Array.isArray(values) ? values : [values];
  const html = list
    .map((value) => String(value ?? "").trim())
    .filter(Boolean)
    .map((value) => tagHtml(value, options))
    .join("");
  return html ? `<span class="grid-tag-row">${html}</span>` : "";
}

/**
 * Wire a table's tags to its filters.
 *
 * Delegated, and bound once: every grid here rebuilds its `<tbody>` on each
 * filter pass — some of them in chunks — so a listener on the tags themselves
 * would only ever see the first batch rendered.
 *
 * The click is stopped rather than allowed to bubble because in three of these
 * tables a click on a row means "open this record". Filtering to a category and
 * opening the row you happened to click are different intentions.
 */
export function wireTagFilters(root, onPick) {
  if (!root || root.dataset.tagFiltersWired === "true") return;
  root.dataset.tagFiltersWired = "true";
  root.addEventListener("click", (event) => {
    const tag = event.target.closest("button.grid-tag");
    if (!tag || !root.contains(tag)) return;
    event.preventDefault();
    event.stopPropagation();
    onPick?.(tag.dataset.tag || "", tag.dataset.tagKind || "", tag);
  });
}

/**
 * Set a `<select>` to a value, or clear it when it is already there.
 *
 * Returns false when the select has no such option, which is how a caller
 * knows to fall back to the free-text search box — the audit category select
 * is built from the rows on screen, and a tag can name a value that a *different*
 * filter has already hidden every row of.
 */
export function toggleSelectFilter(select, value, { emptyValue = "" } = {}) {
  if (!select) return false;
  const wanted = String(value ?? "");
  const next = select.value === wanted ? emptyValue : wanted;
  const has = [...select.options].some((option) => option.value === next);
  if (!has) return false;
  select.value = next;
  return true;
}

/** The same toggle for a free-text filter box. */
export function toggleTextFilter(input, value) {
  if (!input) return false;
  const wanted = String(value ?? "");
  input.value = input.value.trim() === wanted ? "" : wanted;
  return true;
}

/** Whether a filter control is currently pinned to this value. */
export function filterIsActive(control, value) {
  if (!control) return false;
  return String(control.value ?? "").trim() === String(value ?? "").trim();
}
