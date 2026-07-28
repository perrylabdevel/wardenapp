// Shared spreadsheet-grid behavior: column order/width persistence, drag-reorder,
// and resize. Extracted from jobs.js so the Users directory renders the same grid
// rather than growing a second one.
//
// Callers pass the full localStorage key as `gridId` rather than a bare name, so
// Jobs can keep emitting `jobs.cols.v1.<run_type>` — the exact key it used before
// this module existed. Column layouts operators already saved keep working.

const MIN_COLUMN_WIDTH = 48;

function prefsKey(gridId) {
  return gridId || "grid.cols.v1.default";
}

export function loadColPrefs(gridId) {
  try {
    return JSON.parse(localStorage.getItem(prefsKey(gridId))) || {};
  } catch {
    return {};
  }
}

export function saveColPrefs(gridId, prefs) {
  try {
    localStorage.setItem(prefsKey(gridId), JSON.stringify(prefs));
  } catch {
    /* storage unavailable — column prefs just won't persist */
  }
}

export function clearColPrefs(gridId) {
  try {
    localStorage.removeItem(prefsKey(gridId));
  } catch {
    /* ignore */
  }
}

export function applySavedColumnOrder(gridId, cols) {
  const order = loadColPrefs(gridId).order;
  if (!Array.isArray(order) || !order.length) return cols;
  const known = order.filter((col) => cols.includes(col));
  const rest = cols.filter((col) => !known.includes(col));
  return [...known, ...rest];
}

export function savedColumnWidth(gridId, col) {
  const widths = loadColPrefs(gridId).widths || {};
  const width = Number(widths[col]);
  return Number.isFinite(width) && width >= MIN_COLUMN_WIDTH ? Math.round(width) : 0;
}

export function widthStyleFor(gridId, col) {
  const width = savedColumnWidth(gridId, col);
  return width ? ` style="width:${width}px;min-width:${width}px;max-width:${width}px"` : "";
}

export function cellText(value) {
  if (value == null) return "";
  if (Array.isArray(value)) return value.join("; ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** Make a header cell a drag-reorder source and drop target. */
export function wireColumnDrag(th, gridId, cols, onReorder) {
  th.addEventListener("dragstart", (event) => {
    event.dataTransfer.setData("text/plain", th.dataset.col || "");
    event.dataTransfer.effectAllowed = "move";
  });
  th.addEventListener("dragover", (event) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    th.classList.add("grid-col-drop-target");
  });
  th.addEventListener("dragleave", () => th.classList.remove("grid-col-drop-target"));
  th.addEventListener("drop", (event) => {
    event.preventDefault();
    th.classList.remove("grid-col-drop-target");
    const from = event.dataTransfer.getData("text/plain");
    const to = th.dataset.col || "";
    if (!from || !to || from === to || !cols.includes(from)) return;
    const order = cols.filter((col) => col !== from);
    order.splice(order.indexOf(to), 0, from);
    const prefs = loadColPrefs(gridId);
    prefs.order = order;
    saveColPrefs(gridId, prefs);
    onReorder?.();
  });
}

/** Make a header cell's handle resize its column and persist the width. */
export function wireColumnResize(th, gridId, tableEl) {
  const handle = th.querySelector(".grid-col-resize");
  if (!handle) return;
  const col = th.dataset.col || "";
  const applyWidth = (width) => {
    tableEl?.querySelectorAll(`[data-col="${CSS.escape(col)}"]`).forEach((cell) => {
      cell.style.width = `${width}px`;
      cell.style.minWidth = `${width}px`;
      cell.style.maxWidth = `${width}px`;
    });
  };
  handle.addEventListener("click", (event) => event.stopPropagation());
  handle.addEventListener("mousedown", (event) => {
    event.preventDefault();
    event.stopPropagation();
    const startX = event.clientX;
    const startWidth = th.getBoundingClientRect().width;
    let width = Math.round(startWidth);
    const onMove = (move) => {
      width = Math.max(MIN_COLUMN_WIDTH, Math.round(startWidth + move.clientX - startX));
      applyWidth(width);
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      const prefs = loadColPrefs(gridId);
      prefs.widths = { ...(prefs.widths || {}), [col]: width };
      saveColPrefs(gridId, prefs);
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  });
  // A drag on the resize handle must never start a column-reorder drag.
  handle.addEventListener("dragstart", (event) => {
    event.preventDefault();
    event.stopPropagation();
  });
}

/** Header cell markup shared by every grid: sortable, draggable, resizable. */
export function headerCellHtml({ col, label, gridId, sortMark = "", frozen = false, escape }) {
  const classes = frozen ? ' class="grid-col-frozen"' : "";
  return (
    `<th${classes} data-sort="${escape(col)}" data-col="${escape(col)}"${widthStyleFor(gridId, col)}`
    + ` draggable="true" title="Click to sort · drag to reorder">${escape(label)}${sortMark}`
    + `<span class="grid-col-resize" title="Drag to resize"></span></th>`
  );
}
