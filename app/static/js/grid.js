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

/* ---------- Schema layer ----------
   The helpers above take a column list and hand back one header cell at a time,
   which was enough while only Jobs and the Users directory used them. The three
   remaining tables — results, audit findings, name lookup — wrote their headers
   into index.html and their cells as fixed-order template strings, so adopting
   the module meant rewriting each renderer by hand.

   A column schema removes that. A table declares its columns once, as data:

     { key, label, render(row), cls, frozen, sortable }

   and gets the header, the cells, saved widths, drag-reorder and resize from
   here. `render` returns HTML for the cell body and is the only thing a table
   still writes itself — that is where the per-column formatting lives, and it
   is not something a shared module can guess. */

/** Columns in the operator's saved order, minus any they have hidden. */
export function orderedColumns(gridId, schema) {
  const hidden = new Set(loadColPrefs(gridId).hidden || []);
  const byKey = new Map(schema.map((col) => [col.key, col]));
  const keys = applySavedColumnOrder(gridId, schema.map((col) => col.key));
  return keys.filter((key) => !hidden.has(key)).map((key) => byKey.get(key));
}

export function isColumnHidden(gridId, key) {
  return (loadColPrefs(gridId).hidden || []).includes(key);
}

/**
 * Show or hide a column.
 *
 * Hiding is per grid and persists beside width and order, so an operator who
 * never looks at "Created" stops paying for it on every screen.
 */
export function setColumnHidden(gridId, key, hidden) {
  const prefs = loadColPrefs(gridId);
  const set = new Set(prefs.hidden || []);
  if (hidden) set.add(key);
  else set.delete(key);
  prefs.hidden = [...set];
  saveColPrefs(gridId, prefs);
}

/**
 * Render a schema-driven header into `headEl` and wire its behaviour.
 *
 * `leadHtml` is for a table that owns a column the schema does not describe —
 * a select-all checkbox, say — which must not be draggable or resizable.
 */
/** A column label may be a function, for headings that depend on app state. */
export function columnLabel(col) {
  return typeof col.label === "function" ? col.label() : col.label;
}

export function renderGridHead({
  headEl,
  gridId,
  schema,
  escape,
  leadHtml = "",
  sortMark = () => "",
  onSort = null,
  onReorder = null,
  tableEl = null,
}) {
  if (!headEl) return [];
  const cols = orderedColumns(gridId, schema);

  headEl.innerHTML = `<tr>${leadHtml}${cols
    .map((col) =>
      headerCellHtml({
        col: col.key,
        label: columnLabel(col),
        gridId,
        sortMark: col.sortable === false ? "" : sortMark(col.key),
        frozen: Boolean(col.frozen),
        escape,
      }),
    )
    .join("")}</tr>`;

  const keys = cols.map((col) => col.key);
  headEl.querySelectorAll("th[data-sort]").forEach((th) => {
    const col = schema.find((entry) => entry.key === th.dataset.sort);
    if (onSort && col?.sortable !== false) {
      th.addEventListener("click", () => onSort(th.dataset.sort));
    }
    wireColumnDrag(th, gridId, keys, onReorder);
    wireColumnResize(th, gridId, tableEl);
  });

  return cols;
}

/**
 * Cells for one row, in the operator's column order.
 *
 * Every cell carries `data-col` because that is what wireColumnResize looks for
 * when it applies a width — a grid whose body cells lack it resizes its header
 * and nothing else.
 */
export function renderGridCells(cols, row, gridId, { rowIndex = 0 } = {}) {
  return cols
    .map((col) => {
      const cls = ["grid-cell", col.cls || "", col.frozen ? "grid-col-frozen" : ""]
        .filter(Boolean)
        .join(" ");
      const title = col.title ? ` title="${col.title(row)}"` : "";
      return (
        `<td data-col="${col.key}" class="${cls}"${widthStyleFor(gridId, col.key)}${title}>`
        + `${col.render(row, rowIndex)}</td>`
      );
    })
    .join("");
}

/**
 * A "Columns" menu: one checkbox per column, plus a reset.
 *
 * Hiding columns is the fastest real-estate win on a wide grid, and it was the
 * one thing none of the five tables offered.
 */
export function renderColumnMenu({ container, gridId, schema, onChange }) {
  if (!container) return;
  container.innerHTML = "";
  for (const col of schema) {
    const label = document.createElement("label");
    label.className = "grid-col-menu-item";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.className = "theme-control rounded";
    box.checked = !isColumnHidden(gridId, col.key);
    box.addEventListener("change", () => {
      setColumnHidden(gridId, col.key, !box.checked);
      onChange?.();
    });
    label.appendChild(box);
    label.appendChild(document.createTextNode(` ${columnLabel(col)}`));
    container.appendChild(label);
  }

  const reset = document.createElement("button");
  reset.type = "button";
  reset.className = "btn btn-secondary grid-col-menu-reset";
  reset.textContent = "Reset columns";
  reset.addEventListener("click", () => {
    clearColPrefs(gridId);
    onChange?.();
  });
  container.appendChild(reset);
}
