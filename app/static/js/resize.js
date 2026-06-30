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

export function initResizers() {
  makeResizer({
    resizerId: "audit-resizer",
    panelId: "audit-findings-panel",
    workspaceId: "workspace-audit",
    storageKey: "argos.auditFindingsHeight",
  });
  makeResizer({
    resizerId: "results-resizer",
    panelId: "results-panel",
    workspaceId: "workspace-import",
    storageKey: "argos.resultsHeight",
  });
}
