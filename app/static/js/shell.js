/**
 * The workspace shell — source, results, inspector.
 *
 * Five workspaces had five layouts and three separately-wired dividers for one
 * mental model: *choose a source → get rows → act on a row*. Import put its
 * form on top and its table below; Audit stacked a toolbar over a grid with no
 * divider at all; Jobs and Users each grew their own list-beside-detail split,
 * with their own resize wiring. Three independent solutions to the same problem
 * is the tell — the problem was never workspace-specific.
 *
 * This module is that geometry, once:
 *
 * * a **source** pane on the left, collapsible to a labelled strip, holding
 *   whatever chooses the work — a file, a mode, a query;
 * * a **results** grid that owns every pixel the other two are not using;
 * * an **inspector** on the right that appears when a row is selected and goes
 *   away when it is not. It is never shown empty.
 *
 * Both dividers come from `makeSplitResizer`, the one already dragging the
 * sidebar — so drag, double-click-to-reset, arrow keys and persistence behave
 * identically here without being written a fourth time. Sizes persist per
 * workspace under `warden.shell.<name>.*`, because the width that suits an
 * audit toolbar is not the width that suits an import form.
 *
 * What deliberately does *not* persist is whether the inspector is open. It
 * mirrors the selection, and a pane restored open against no selection would be
 * a pane showing last week's row.
 */

import { makeSplitResizer } from "./resize.js";

/** Width of the collapsed source strip. Must match --shell-rail-width in styles.css. */
export const SOURCE_RAIL_WIDTH = 34;

/** Below this the panes stack and the dividers stand down. */
const SPLIT_QUERY = "(min-width: 1024px)";

function read(key, fallback = null) {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}

function write(key, value) {
  try {
    localStorage.setItem(key, String(value));
  } catch {
    /* storage unavailable — the choice just won't survive a reload */
  }
}

/**
 * Wire one workspace's three panes.
 *
 * Every id is optional except the container: a workspace can adopt the shell
 * with a source and results pane and grow an inspector later, which is how
 * Audit is expected to be followed by Import, Users and Jobs.
 *
 * Returns a controller the workspace's own module drives — it knows what a row
 * is; this module only knows where the pane goes.
 */
export function initShell({
  name,
  containerId,
  sourceId,
  sourceDividerId,
  sourceToggleId,
  inspectorId,
  inspectorDividerId,
  inspectorCloseId,
  minSourcePx = 240,
  maxSourcePx = 560,
  // How wide the source pane starts, as opposed to how narrow it may be
  // dragged. These were one number, so every workspace opened at its own floor
  // — the narrowest arrangement its controls tolerate rather than the one they
  // read best in. Defaults to minSourcePx, so a workspace that has not been
  // given a starting width behaves exactly as it did.
  defaultSourcePx = minSourcePx,
  minInspectorPx = 260,
  maxInspectorPx = 620,
} = {}) {
  const container = document.getElementById(containerId);
  if (!container) return null;

  const source = sourceId ? document.getElementById(sourceId) : null;
  const inspector = inspectorId ? document.getElementById(inspectorId) : null;
  const inspectorDivider = inspectorDividerId ? document.getElementById(inspectorDividerId) : null;

  const collapsedKey = `warden.shell.${name}.sourceCollapsed`;
  let sourceCollapsed = read(collapsedKey) === "true";
  let onClose = null;

  function renderSource() {
    if (!source) return;
    source.dataset.collapsed = String(sourceCollapsed);
    if (sourceCollapsed) {
      // Inline, not a class: makeSplitResizer writes inline sizing too, and the
      // collapsed width has to win over a width the operator dragged earlier.
      source.style.flex = `0 0 ${SOURCE_RAIL_WIDTH}px`;
      source.style.width = `${SOURCE_RAIL_WIDTH}px`;
    } else {
      source.style.flex = "";
      source.style.width = "";
    }
    const toggle = sourceToggleId ? document.getElementById(sourceToggleId) : null;
    if (toggle) {
      toggle.setAttribute("aria-expanded", String(!sourceCollapsed));
      toggle.title = sourceCollapsed ? "Show the source pane" : "Collapse the source pane";
    }
  }

  function setSourceCollapsed(next, { persistChoice = true } = {}) {
    sourceCollapsed = Boolean(next);
    if (persistChoice) write(collapsedKey, sourceCollapsed);
    renderSource();
  }

  function isInspectorOpen() {
    return Boolean(inspector) && !inspector.classList.contains("hidden");
  }

  function applySavedInspectorWidth() {
    if (!inspector || !window.matchMedia(SPLIT_QUERY).matches) return;
    const saved = Number(read(`warden.shell.${name}.inspector.cols`));
    if (!saved) return;
    const px = Math.round(saved);
    inspector.style.flex = `0 0 ${px}px`;
    inspector.style.width = `${px}px`;
  }

  function applyDefaultSourceWidth() {
    if (!source || sourceCollapsed || !window.matchMedia(SPLIT_QUERY).matches) return;
    if (read(`warden.shell.${name}.source.cols`)) return;
    const px = Math.min(Math.max(defaultSourcePx, minSourcePx), maxSourcePx);
    source.style.flex = `0 0 ${px}px`;
    source.style.width = `${px}px`;
  }

  /**
   * Show the inspector with `content` in it.
   *
   * The divider is hidden along with the pane rather than left hanging over a
   * closed one — a grip that resizes nothing is worse than no grip.
   */
  function openInspector(content) {
    if (!inspector) return;
    applySavedInspectorWidth();
    if (content instanceof Node) {
      inspector.querySelector("[data-shell-inspector-body]")?.replaceChildren(content);
    } else if (typeof content === "string") {
      const body = inspector.querySelector("[data-shell-inspector-body]");
      if (body) body.innerHTML = content;
    }
    inspector.classList.remove("hidden");
    inspectorDivider?.classList.remove("hidden");
    container.dataset.inspector = "open";
  }

  function closeInspector({ notify = true } = {}) {
    if (!inspector || !isInspectorOpen()) return;
    inspector.classList.add("hidden");
    inspectorDivider?.classList.add("hidden");
    container.dataset.inspector = "closed";
    if (notify) onClose?.();
  }

  if (source && sourceDividerId) {
    makeSplitResizer({
      resizerId: sourceDividerId,
      leadId: sourceId,
      containerId,
      mediaQuery: SPLIT_QUERY,
      storageKey: `warden.shell.${name}.source`,
      sizing: "pixels",
      doubleClick: "default",
      minPx: minSourcePx,
      maxPx: maxSourcePx,
      collapseBelowPx: Math.round(minSourcePx * 0.65),
      onCollapse: (next) => {
        if (next !== sourceCollapsed) setSourceCollapsed(next);
      },
    });
  }

  if (inspector && inspectorDividerId) {
    makeSplitResizer({
      resizerId: inspectorDividerId,
      leadId: inspectorId,
      containerId,
      mediaQuery: SPLIT_QUERY,
      storageKey: `warden.shell.${name}.inspector`,
      sizing: "pixels",
      doubleClick: "default",
      invert: true,
      minPx: minInspectorPx,
      maxPx: maxInspectorPx,
    });
  }

  // After the resizer: its restore() clears the inline sizing on the pane it
  // owns, which would silently expand a source pane saved as collapsed. The
  // sidebar hit exactly this and the ordering is the fix in both places.
  renderSource();
  applyDefaultSourceWidth();

  if (sourceToggleId) {
    document.getElementById(sourceToggleId)?.addEventListener("click", () => {
      setSourceCollapsed(!sourceCollapsed);
    });
  }
  if (inspectorCloseId) {
    document.getElementById(inspectorCloseId)?.addEventListener("click", () => closeInspector());
  }

  // Escape closes the inspector — but only when nothing modal is up. The
  // consent dialog is also listening for Escape, and cancelling a destructive
  // action must not additionally tear down the pane behind it.
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !isInspectorOpen()) return;
    if (document.querySelector("dialog[open]")) return;
    if (container.closest(".hidden")) return;
    closeInspector();
  });

  return {
    openInspector,
    closeInspector,
    isInspectorOpen,
    setSourceCollapsed,
    toggleSource: () => setSourceCollapsed(!sourceCollapsed),
    isSourceCollapsed: () => sourceCollapsed,
    /** Called when the operator dismisses the pane, so the grid can deselect. */
    onInspectorClose: (fn) => {
      onClose = fn;
    },
  };
}
