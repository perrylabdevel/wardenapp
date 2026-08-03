/**
 * Recent reports, as a menu on the top bar.
 *
 * This list used to be a section of the sidebar, and it was in the wrong place
 * twice over.
 *
 * It took the sidebar's whole remaining height — `flex-1` under three button
 * groups — in every workspace, permanently, to show four or five entries that
 * were only worth reading right after a run finished. Navigation, which is what
 * a sidebar is for, got whatever was left.
 *
 * And in the one workspace where it mattered it was a duplicate: Jobs renders
 * the same history in its source pane, with filters, search, paging, compare
 * and delete. Two lists of the same jobs, side by side, disagreeing about which
 * one you were meant to click.
 *
 * As a menu it keeps what the sidebar list was actually good for — "the import
 * just finished, open its report" — from anywhere, at any sidebar width,
 * without holding 300px hostage for it. What it deliberately does not try to be
 * is the Jobs workspace: eight entries and a link through to the real thing.
 *
 * The unseen dot exists because moving the list behind a button is what created
 * the problem it solves. On the sidebar, a report appearing was visible whether
 * or not you were looking for it; here nothing would be, so a run that records
 * a job while the menu is closed marks the button instead.
 */

const $ = (id) => document.getElementById(id);

let unseen = 0;
let onOpenJobs = null;

function panel() {
  return $("report-history-panel");
}

function toggle() {
  return $("report-history-toggle");
}

export function isReportMenuOpen() {
  return panel()?.hidden === false;
}

function renderUnseen() {
  const dot = $("report-history-dot");
  if (!dot) return;
  dot.hidden = unseen === 0;
  dot.title = unseen === 1 ? "1 new report" : `${unseen} new reports`;
}

export function openReportMenu() {
  const el = panel();
  if (!el) return;
  el.hidden = false;
  toggle()?.setAttribute("aria-expanded", "true");
  unseen = 0;
  renderUnseen();
  // Focus the first entry so the menu is usable from the keyboard the moment it
  // opens, and Escape has something to return focus from.
  el.querySelector("button, a")?.focus();
}

export function closeReportMenu({ restoreFocus = false } = {}) {
  const el = panel();
  if (!el || el.hidden) return;
  el.hidden = true;
  toggle()?.setAttribute("aria-expanded", "false");
  if (restoreFocus) toggle()?.focus();
}

export function toggleReportMenu() {
  if (isReportMenuOpen()) closeReportMenu({ restoreFocus: true });
  else openReportMenu();
}

/**
 * A run finished and recorded a job while the menu was closed.
 *
 * Called by app.js from `recordJob`, which is the one place every workspace's
 * completed run passes through.
 */
export function markReportUnseen() {
  if (isReportMenuOpen()) return;
  unseen += 1;
  renderUnseen();
}

export function initReportMenu({ onOpenJobsWorkspace } = {}) {
  onOpenJobs = onOpenJobsWorkspace;
  const el = panel();
  if (!el) return;

  toggle()?.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleReportMenu();
  });

  $("report-history-open-jobs")?.addEventListener("click", () => {
    closeReportMenu();
    onOpenJobs?.();
  });

  // Anywhere outside closes it. The panel stops its own clicks so choosing a
  // report — or hitting Refresh inside it — does not immediately dismiss it;
  // opening a report closes the menu explicitly, from app.js's onSelect.
  el.addEventListener("click", (event) => event.stopPropagation());
  document.addEventListener("click", () => closeReportMenu());

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && isReportMenuOpen()) {
      event.preventDefault();
      closeReportMenu({ restoreFocus: true });
    }
  });

  renderUnseen();
}
