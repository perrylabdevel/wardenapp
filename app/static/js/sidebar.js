/**
 * The command rail — a collapsed state for the sidebar.
 *
 * The sidebar was already resizable, clamped at 180px. That solved half the
 * problem: an operator could make it narrower, but never get the space back
 * entirely. At 1440px it held 224–256px permanently, in every workspace,
 * whether or not its Directory and Azure AD Connect buttons applied to what was
 * on screen — and in four of the five workspaces they do not.
 *
 * Collapsed, the sidebar becomes a 56px icon rail: navigation stays, labels go,
 * and roughly 200px returns to the grid — about two more table columns before
 * anything scrolls sideways.
 *
 * Two things deliberately survive the collapse:
 *
 * * the System rail, because a control for a global resource that can be
 *   scrolled or squeezed away is not a control an operator can rely on;
 * * every button's accessible name. The labels are hidden with `font-size: 0`
 *   rather than removed, so screen readers still announce them, and this module
 *   copies each one into a `title` so a sighted operator gets it on hover.
 *
 * Collapse is reachable three ways — the header toggle, dragging the divider
 * below the collapse threshold, and Ctrl+B — and the choice persists.
 */

const STORAGE_KEY = "warden.sidebarCollapsed";

/** Width of the collapsed rail. Must match --rail-collapsed-width in styles.css. */
export const RAIL_WIDTH = 56;

let collapsed = false;

function sidebar() {
  return document.getElementById("app-sidebar");
}

function readStored() {
  try {
    return localStorage.getItem(STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

function persist(value) {
  try {
    localStorage.setItem(STORAGE_KEY, String(value));
  } catch {
    /* storage unavailable — the choice just won't survive a reload */
  }
}

/**
 * Apply the collapsed state to the DOM.
 *
 * The inline width has to be cleared on expand: resize.js writes one when the
 * operator drags the divider, and it would otherwise pin the sidebar at the
 * collapsed width forever.
 */
function render() {
  const el = sidebar();
  if (!el) return;

  el.dataset.collapsed = String(collapsed);
  if (collapsed) {
    el.style.flex = `0 0 ${RAIL_WIDTH}px`;
    el.style.width = `${RAIL_WIDTH}px`;
  } else {
    el.style.flex = "";
    el.style.width = "";
  }

  const toggle = document.getElementById("sidebar-toggle");
  if (toggle) {
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.title = collapsed ? "Expand the sidebar (Ctrl+B)" : "Collapse to a rail (Ctrl+B)";
  }

  const divider = document.getElementById("app-sidebar-divider");
  if (divider) divider.setAttribute("aria-expanded", String(!collapsed));
}

export function isSidebarCollapsed() {
  return collapsed;
}

export function setSidebarCollapsed(next, { persistChoice = true } = {}) {
  collapsed = Boolean(next);
  if (persistChoice) persist(collapsed);
  render();
}

export function toggleSidebar() {
  setSidebarCollapsed(!collapsed);
}

/**
 * Give every sidebar control a hover label.
 *
 * Derived from the button's own text so the two can never drift, and only where
 * the markup has not already said something more useful — several buttons carry
 * a `title` that explains a consequence rather than repeating the label.
 */
function deriveTooltips() {
  const root = sidebar();
  if (!root) return;
  for (const button of root.querySelectorAll("button")) {
    if (button.title) continue;
    const label = button.textContent?.trim();
    if (label) button.title = label;
  }
}

/**
 * Alt+1…5 jumps between workspaces.
 *
 * The tabs are read from the DOM rather than listed here, so a workspace added
 * to the markup is reachable without touching this file. Alt is used because
 * Ctrl+number is the browser's own tab switching.
 */
function wireShortcuts(onWorkspace) {
  document.addEventListener("keydown", (event) => {
    if (event.ctrlKey && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "b") {
      // Ctrl+B is not spoken for in a browser chrome context.
      event.preventDefault();
      toggleSidebar();
      return;
    }

    if (!event.altKey || event.ctrlKey || event.metaKey) return;
    const index = Number(event.key);
    if (!Number.isInteger(index) || index < 1) return;

    const tabs = Array.from(document.querySelectorAll("[data-workspace]"));
    const tab = tabs[index - 1];
    if (!tab) return;
    event.preventDefault();
    if (onWorkspace) onWorkspace(tab.dataset.workspace, tab);
    else tab.click();
  });
}

export function initSidebar({ onWorkspace } = {}) {
  collapsed = readStored();
  render();
  deriveTooltips();
  wireShortcuts(onWorkspace);

  document.getElementById("sidebar-toggle")?.addEventListener("click", () => {
    toggleSidebar();
  });
}
