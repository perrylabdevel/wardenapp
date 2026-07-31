/**
 * Shared display formatters.
 *
 * "How long ago" used to be written four times — `"14 min ago"` in the directory
 * pager, `"14m ago"` in the duplicates banner, `"3d ago"` in the job history,
 * `"today"` in the sign-in column. Four vocabularies for one idea meant an
 * operator had to re-read the units on every screen. One function, one dialect.
 */

/**
 * Age as an operator reads it: compact, no units they have to decode.
 *
 * @param {number|null|undefined} seconds — age in seconds; null renders as "".
 * @param {{ now?: string }} options — label for an age under a minute.
 */
export function formatRelativeAge(seconds, { now = "just now" } = {}) {
  if (seconds == null || Number.isNaN(Number(seconds))) return "";
  const total = Math.max(0, Math.floor(Number(seconds)));
  if (total < 60) return now;

  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes}m ago`;

  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;

  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

/** The same scale, from a day count that is already whole (sign-in columns). */
export function formatDayAge(days, { today = "today" } = {}) {
  if (days == null || Number.isNaN(Number(days))) return "";
  const whole = Math.max(0, Math.floor(Number(days)));
  return whole === 0 ? today : `${whole}d ago`;
}

/**
 * Escape text for interpolation into HTML.
 *
 * There used to be two of these — an exported one in `ui.js` and a private copy
 * in `user-editor.js` — and they disagreed. `ui.js` used `String(value)`, so a
 * null directory attribute rendered as the literal word "null" in a table cell;
 * the copy used `String(value ?? "")` and rendered nothing. The stricter one
 * wins, because "null" is not a value any account has.
 *
 * `'` is escaped too. Neither original did, and single-quoted attributes are
 * common enough in the templates here that leaving it out is a latent hole.
 */
export function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * Trailing-edge debounce. Defined twice before this, in `app.js` and
 * `name-lookup.js`, both with the same 180ms default.
 */
export function debounce(fn, ms = 180) {
  let timer = null;
  return (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}
