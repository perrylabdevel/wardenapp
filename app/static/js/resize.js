import { isSidebarCollapsed, setSidebarCollapsed } from "./sidebar.js";

/**
 * Draggable splitters for the workspace panels.
 * The lower panel owns an explicit height; the region above it takes the
 * remaining space and scrolls when needed. Heights persist locally.
 * Dragging snaps near preset fractions; double-click cycles through them.
 */

const MIN_HEIGHT = 180;
const SNAP_PX = 10;
const PRESETS = [0.34, 0.5, 0.66]; // fractions of the workspace height

function makeResizer({ resizerId, panelId, workspaceId, storageKey }) {
  const resizer = document.getElementById(resizerId);
  const panel = document.getElementById(panelId);
  const workspace = document.getElementById(workspaceId);
  if (!resizer || !panel || !workspace) return;

  // Largest the panel may grow to, leaving room for the region above it.
  // Returns Infinity while the workspace is hidden / not yet laid out so a
  // restored value isn't clamped to the minimum on first load.
  const maxHeight = () => {
    const ws = workspace.clientHeight;
    if (ws < MIN_HEIGHT + 160) return Infinity;
    return ws - 160;
  };

  const presetHeights = () => {
    const ws = workspace.clientHeight;
    if (!ws) return [];
    const cap = maxHeight();
    return PRESETS.map((f) => Math.round(ws * f)).filter((h) => h >= MIN_HEIGHT && h <= cap);
  };

  const currentHeight = () => panel.getBoundingClientRect().height;
  const clamp = (h) => Math.min(Math.max(h, MIN_HEIGHT), maxHeight());

  const snap = (h) => {
    for (const preset of presetHeights()) {
      if (Math.abs(h - preset) <= SNAP_PX) return preset;
    }
    return h;
  };

  const apply = (h, { doSnap = false } = {}) => {
    const height = Math.round(clamp(doSnap ? snap(h) : h));
    panel.style.height = `${height}px`;
    return height;
  };

  const persist = () => localStorage.setItem(storageKey, String(Math.round(currentHeight())));

  const saved = Number(localStorage.getItem(storageKey));
  if (saved && saved >= MIN_HEIGHT) panel.style.height = `${saved}px`;

  let startY = 0;
  let startH = 0;

  const onMove = (event) => {
    // Dragging up grows the panel (its bottom edge stays fixed).
    apply(startH + (startY - event.clientY), { doSnap: true });
  };

  const onUp = () => {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    resizer.classList.remove("is-dragging");
    document.body.classList.remove("is-resizing-rows");
    persist();
  };

  resizer.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    startY = event.clientY;
    startH = currentHeight();
    resizer.classList.add("is-dragging");
    document.body.classList.add("is-resizing-rows");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  });

  // Double-click cycles to the next larger preset (wrapping to the first).
  resizer.addEventListener("dblclick", () => {
    const presets = presetHeights();
    if (!presets.length) return;
    const current = currentHeight();
    const next = presets.find((p) => p > current + SNAP_PX) ?? presets[0];
    apply(next);
    persist();
  });

  resizer.addEventListener("keydown", (event) => {
    const step = event.shiftKey ? 48 : 16;
    if (event.key === "ArrowUp") apply(currentHeight() + step);
    else if (event.key === "ArrowDown") apply(currentHeight() - step);
    else if (event.key === "Home") apply(MIN_HEIGHT);
    else if (event.key === "End") apply(maxHeight());
    else return;
    event.preventDefault();
    persist();
  });

  // Re-clamp if the window shrinks below the saved height.
  window.addEventListener("resize", () => {
    if (workspace.clientHeight) apply(currentHeight());
  });
}

/**
 * Splitter between two panes that sit side by side on wide screens and stack on
 * narrow ones. The same grip drags horizontally in one layout and vertically in
 * the other, so it matches whichever way the panes are arranged.
 *
 * The leading pane owns an explicit size (a flex-basis percentage when split, a
 * pixel height when stacked); the trailing pane takes what is left. The two
 * layouts persist separately — a width you chose on a wide monitor should not
 * become a height on a laptop.
 */
export function makeSplitResizer({
  resizerId,
  leadId,
  containerId,
  // When this matches, the panes sit side by side and the grip drags on X.
  // Panes that never stack pass a query that is always true.
  mediaQuery = "(min-width: 0px)",
  storageKey,
  // The sized pane normally sits *before* the grip, so dragging right grows it.
  // An inspector sits after it: the same drag has to shrink it instead, or the
  // pane would run away from the pointer. Only the delta's sign differs.
  invert = false,
  // "fraction" keeps the lead pane a share of the container; "pixels" keeps it
  // a fixed width, which is what a navigation rail wants on any screen size.
  sizing = "fraction",
  // "even" splits the container in half; "default" drops back to the size the
  // stylesheet gives the pane, which is what a list rail actually wants.
  doubleClick = "even",
  minFraction = 0.2,
  maxFraction = 0.8,
  minPx = 160,
  maxPx = Infinity,
  // Dragging narrower than this collapses the pane instead of fighting the
  // minimum. Without it the only thing a short drag can do is bounce off minPx.
  collapseBelowPx = 0,
  onCollapse = null,
}) {
  const resizer = document.getElementById(resizerId);
  const lead = document.getElementById(leadId);
  const container = document.getElementById(containerId);
  if (!resizer || !lead || !container) return;

  const split = () => window.matchMedia(mediaQuery).matches;
  const key = () => `${storageKey}.${split() ? "cols" : "rows"}`;

  const clampFraction = (f) => Math.min(Math.max(f, minFraction), maxFraction);
  const clampPx = (px) => Math.min(Math.max(px, minPx), maxPx);

  const applySplit = (value) => {
    if (sizing === "pixels") {
      const px = Math.round(clampPx(value));
      lead.style.flex = `0 0 ${px}px`;
      lead.style.width = `${px}px`;
      lead.style.height = "";
      return px;
    }
    const f = clampFraction(value);
    lead.style.flex = `0 0 ${(f * 100).toFixed(2)}%`;
    lead.style.width = "";
    lead.style.height = "";
    return f;
  };

  const applyStacked = (height) => {
    const total = container.clientHeight;
    const h = total
      ? Math.min(Math.max(height, total * minFraction), total * maxFraction)
      : Math.max(height, MIN_HEIGHT);
    lead.style.height = `${Math.round(h)}px`;
    lead.style.maxHeight = "none";
    lead.style.flex = "0 0 auto";
    return h;
  };

  const restore = () => {
    // A collapsed rail owns its own width. Restoring a saved one here would
    // clear the inline sizing and silently expand it — which is exactly what
    // happened when this ran after the sidebar had already applied its state.
    if (lead.dataset.collapsed === "true") return;
    // Clear the other layout's inline sizing before applying this one's.
    lead.style.flex = "";
    lead.style.width = "";
    lead.style.height = "";
    lead.style.maxHeight = "";
    resizer.setAttribute("aria-orientation", split() ? "vertical" : "horizontal");
    const saved = Number(localStorage.getItem(key()));
    if (!saved) return;
    if (split()) applySplit(saved);
    else applyStacked(saved);
  };

  const persist = (value) => {
    try {
      localStorage.setItem(key(), String(value));
    } catch {
      /* storage unavailable — the split just won't persist */
    }
  };

  const onPointerDown = (event) => {
    event.preventDefault();
    const horizontal = split();
    const startPos = horizontal ? event.clientX : event.clientY;
    const startSize = horizontal
      ? lead.getBoundingClientRect().width
      : lead.getBoundingClientRect().height;
    const total = horizontal ? container.clientWidth : container.clientHeight;
    let latest = horizontal
      ? (sizing === "pixels" ? startSize : startSize / (total || 1))
      : startSize;

    const onMove = (move) => {
      const raw = (horizontal ? move.clientX : move.clientY) - startPos;
      const delta = invert ? -raw : raw;
      const next = startSize + delta;

      // Below the threshold the pane collapses rather than clamping to minPx.
      // Dragging back out past it restores the expanded rail in the same drag.
      if (horizontal && collapseBelowPx && onCollapse) {
        if (next < collapseBelowPx) {
          onCollapse(true);
          return;
        }
        onCollapse(false);
      }

      latest = horizontal
        ? applySplit(sizing === "pixels" ? next : next / (total || 1))
        : applyStacked(next);
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      resizer.classList.remove("is-dragging");
      document.body.classList.remove(horizontal ? "is-resizing-cols" : "is-resizing-rows");
      persist(latest);
    };

    resizer.classList.add("is-dragging");
    document.body.classList.add(horizontal ? "is-resizing-cols" : "is-resizing-rows");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  resizer.addEventListener("pointerdown", onPointerDown);

  // Double-click returns to an even split.
  resizer.addEventListener("dblclick", () => {
    if (!split()) {
      persist(applyStacked(container.clientHeight / 2));
      return;
    }
    // A pixel-sized rail has no meaningful "half" — reset it to its CSS default
    // instead of splitting the window down the middle.
    if (sizing === "pixels" || doubleClick === "default") {
      lead.style.flex = "";
      lead.style.width = "";
      lead.style.height = "";
      lead.style.maxHeight = "";
      try {
        localStorage.removeItem(key());
      } catch {
        /* ignore */
      }
      return;
    }
    persist(applySplit(0.5));
  });

  resizer.addEventListener("keydown", (event) => {
    const horizontal = split();
    const grow = horizontal ? "ArrowRight" : "ArrowDown";
    const shrink = horizontal ? "ArrowLeft" : "ArrowUp";
    if (event.key !== grow && event.key !== shrink) return;
    event.preventDefault();
    const sign = (event.key === grow ? 1 : -1) * (invert ? -1 : 1);
    if (horizontal) {
      const width = lead.getBoundingClientRect().width;
      if (sizing === "pixels") {
        persist(applySplit(width + sign * (event.shiftKey ? 48 : 16)));
      } else {
        const total = container.clientWidth || 1;
        persist(applySplit(width / total + sign * (event.shiftKey ? 0.05 : 0.02)));
      }
    } else {
      const step = event.shiftKey ? 48 : 16;
      persist(applyStacked(lead.getBoundingClientRect().height + sign * step));
    }
  });

  // Swapping between the two layouts must re-read the right saved value.
  window.matchMedia(mediaQuery).addEventListener?.("change", restore);
  window.addEventListener("resize", () => {
    if (!split() && lead.style.height) applyStacked(lead.getBoundingClientRect().height);
  });
  restore();
}

export function initResizers() {
  // Users: directory / paste list beside the detail card.
  makeSplitResizer({
    resizerId: "user-editor-divider",
    leadId: "user-editor-master",
    containerId: "user-editor-split",
    mediaQuery: "(min-width: 1280px)",
    storageKey: "warden.usersSplit",
  });

  // Jobs: the job list beside its report sheet.
  makeSplitResizer({
    resizerId: "jobs-divider",
    leadId: "jobs-sidebar",
    containerId: "jobs-split",
    mediaQuery: "(min-width: 1024px)",
    storageKey: "warden.jobsSplit",
    doubleClick: "default",
    minFraction: 0.12,
    maxFraction: 0.6,
  });

  // App shell: the navigation rail. It never stacks, and it wants a fixed width
  // rather than a share of the window — a rail that grows with the monitor is
  // not what anyone means by "make the sidebar wider".
  makeSplitResizer({
    resizerId: "app-sidebar-divider",
    leadId: "app-sidebar",
    containerId: "app-shell",
    storageKey: "warden.sidebarWidth",
    sizing: "pixels",
    minPx: 180,
    maxPx: 460,
    collapseBelowPx: 150,
    onCollapse: (next) => {
      if (next !== isSidebarCollapsed()) setSidebarCollapsed(next);
    },
  });
  // AD Audit findings now fill remaining height (no drag resizer).
  makeResizer({
    resizerId: "results-resizer",
    panelId: "results-panel",
    workspaceId: "workspace-import",
    storageKey: "warden.resultsHeight",
  });
}
