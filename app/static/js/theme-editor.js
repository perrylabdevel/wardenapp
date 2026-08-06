/**
 * The swatch editor — change a colour in a palette that is nearly right.
 *
 * Three decisions shape everything here.
 *
 * **A built-in palette is never mutated; editing one forks it.** The fork stores
 * only the tokens that differ from its base, so a palette that changed one
 * accent is a two-line object, a base that gains a token in a later release
 * propagates into every fork instead of leaving them stale, and "reset this
 * token" is literally *delete the override*. Copying all 32 values would have
 * made every one of those three harder.
 *
 * **The console is the preview.** Every keystroke that parses applies to the
 * real page, because a colour that looks fine in a swatch grid and wrong on a
 * dense table is exactly the mistake a preview pane hides. Cancel restores the
 * snapshot taken when the dialog opened.
 *
 * **It warns, it does not block.** The contrast meter runs the same rules the
 * build uses to refuse a palette, and says so plainly, but an operator who
 * wants a low-contrast palette on a big monitor may have one. What it will not
 * do is let that decision become unrecoverable — hence `Reset to built-in`
 * here, and `?theme=reset` in boot.js for the case where the button itself has
 * become unreadable.
 */

import { alphaOf, isColor, toHex, withAlpha } from "./color.js";
import { readabilityReport } from "./theme-readability.js";
import { getThemeState, setPalette, applyTheme } from "./theme-manager.js";

const $ = (id) => document.getElementById(id);
const boot = () => window.__WARDEN_THEMES__;

/**
 * The 32 tokens, grouped and described.
 *
 * A flat list of 32 hex fields is a wall, not an interface — the grouping is
 * what lets someone find "the colour behind a panel" without knowing the token
 * names. `tests/test_themes.py` asserts this covers the contract exactly, so a
 * token added to the palettes cannot quietly go missing from the editor.
 */
export const TOKEN_GROUPS = [
  {
    title: "Surfaces",
    tokens: [
      ["bg-0", "The page behind everything"],
      ["bg-1", "The second surface — table headers, the backdrop gradient"],
      ["panel", "Panels and dialogs, usually translucent"],
      ["panel-solid", "The same panel where nothing may show through"],
      ["surface-subtle", "Resting fill for grouped controls and settings sections"],
      ["surface-hover", "The same, under the pointer"],
      ["code-bg", "Monospace blocks and inline code"],
    ],
  },
  {
    title: "Text",
    tokens: [
      ["text", "Body copy and headings"],
      ["text-dim", "Secondary copy, labels, table headers"],
      ["text-faint", "Hints and disabled text — never load-bearing"],
      ["selection-bg", "Highlight behind selected text"],
      ["selection-text", "Selected text itself"],
    ],
  },
  {
    title: "Accent",
    tokens: [
      ["accent", "Links, primary buttons, the active tab"],
      ["accent-strong", "The accent pressed or hovered"],
      ["accent-soft", "The accent's wash behind a selected row"],
      ["accent-contrast", "Text that sits on top of the accent"],
      ["accent-alt", "The second accent — Entra panels, alternate tags"],
      ["glow-a", "First backdrop glow"],
      ["glow-b", "Second backdrop glow"],
    ],
  },
  {
    title: "Feedback",
    tokens: [
      ["success", "Created, enabled, connected"],
      ["warning", "Needs review, duplicate, stale"],
      ["danger", "Failed, deleted, unreachable"],
    ],
  },
  {
    title: "Chrome",
    tokens: [
      ["border", "Hairlines between things"],
      ["border-strong", "Borders that have to be seen"],
      ["header-bg", "The top bar"],
      ["header-border", "The line under the top bar"],
      ["sidebar-bg", "The workspace rail"],
      ["input-bg", "Inside a text field"],
      ["btn-secondary-bg", "Secondary buttons at rest"],
      ["btn-secondary-hover", "Secondary buttons under the pointer"],
    ],
  },
  {
    title: "Tables",
    tokens: [
      ["table-header-bg", "Sticky header row"],
      ["table-sticky-bg", "Frozen first columns"],
    ],
  },
];

const state = {
  paletteId: null,
  base: null,
  name: "",
  mode: "dark",
  overrides: { dark: {}, light: {} },
  snapshot: null, // { palettes, themeState } as of the moment the dialog opened
};

// ---------------------------------------------------------------------------
// the custom store
// ---------------------------------------------------------------------------

function slugify(name) {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "")
    .slice(0, 40);
  return slug || "palette";
}

function uniqueId(name) {
  const themes = boot();
  const taken = themes.customPalettes();
  const stem = themes.customPrefix + slugify(name);
  if (!taken[stem]) return stem;
  for (let n = 2; ; n += 1) {
    const candidate = `${stem}-${n}`;
    if (!taken[candidate]) return candidate;
  }
}

function isCustom(paletteId) {
  return Boolean(boot().customPalettes()[paletteId]);
}

function persist(palettes) {
  boot().writeCustom(palettes);
  window.dispatchEvent(new CustomEvent("warden:palettes-changed"));
}

function storeSnapshot() {
  return JSON.parse(JSON.stringify(boot().customPalettes()));
}

/** Every token of a palette as it currently resolves, base plus overrides. */
function resolved(paletteId, mode) {
  return boot().variantsFor(paletteId)[mode];
}

function baseTokens(mode) {
  return boot().palettes[state.base][mode];
}

// ---------------------------------------------------------------------------
// live application
// ---------------------------------------------------------------------------

function working() {
  return {
    id: state.paletteId,
    name: state.name,
    basePalette: state.base,
    variants: {
      dark: { ...state.overrides.dark },
      light: { ...state.overrides.light },
    },
  };
}

/** Push the in-progress fork onto the page without writing it to storage. */
function preview() {
  boot().previewCustom(working());
  applyTheme(state.paletteId, getThemeState().mode);
}

// ---------------------------------------------------------------------------
// readability meter
// ---------------------------------------------------------------------------

function renderReport() {
  const host = $("theme-editor-report");
  if (!host) return;
  const rows = readabilityReport(resolved(state.paletteId, state.mode));
  const failures = rows.filter((row) => !row.ok);

  const summary = $("theme-editor-report-summary");
  if (summary) {
    summary.textContent = failures.length
      ? `${failures.length} pair${failures.length === 1 ? "" : "s"} below the readable minimum`
      : "Every pair clears the readable minimum";
    summary.classList.toggle("feedback-danger", failures.length > 0);
    summary.classList.toggle("feedback-success", failures.length === 0);
  }

  host.replaceChildren(
    ...(failures.length ? failures : rows.slice(0, 4)).map((row) => {
      const li = document.createElement("li");
      li.className = `theme-report-row${row.ok ? "" : " theme-report-row-bad"}`;
      const label = document.createElement("span");
      label.textContent = row.label;
      const value = document.createElement("span");
      value.className = "theme-report-value";
      value.textContent = row.ok ? row.value : `${row.value} (needs ${row.needs})`;
      li.append(label, value);
      return li;
    }),
  );
}

// ---------------------------------------------------------------------------
// the token rows
// ---------------------------------------------------------------------------

function setToken(token, value) {
  if (!isColor(value)) return false;
  const baseValue = baseTokens(state.mode)[token];
  if (value === baseValue) delete state.overrides[state.mode][token];
  else state.overrides[state.mode][token] = value;
  preview();
  renderReport();
  return true;
}

function clearToken(token) {
  delete state.overrides[state.mode][token];
  preview();
  renderReport();
}

function tokenRow(token, description) {
  const value = resolved(state.paletteId, state.mode)[token] || "";
  const overridden = Object.prototype.hasOwnProperty.call(state.overrides[state.mode], token);

  const row = document.createElement("div");
  row.className = "theme-token-row";
  row.dataset.token = token;

  const label = document.createElement("div");
  label.className = "theme-token-label";
  const name = document.createElement("code");
  name.className = "theme-token-name";
  name.textContent = `--${token}`;
  const note = document.createElement("span");
  note.className = "theme-token-desc";
  note.textContent = description;
  label.append(name, note);

  const well = document.createElement("input");
  well.type = "color";
  well.className = "theme-token-well";
  well.value = toHex(value);
  well.setAttribute("aria-label", `${token} colour`);

  const field = document.createElement("input");
  field.type = "text";
  field.className = "field-input theme-token-field font-mono";
  field.value = value;
  field.spellcheck = false;
  field.setAttribute("aria-label", `${token} value`);

  // Alpha only appears where the token already carries it. A slider on
  // --text would invite someone to make body copy translucent.
  const alpha = document.createElement("input");
  alpha.type = "range";
  alpha.className = "theme-token-alpha";
  alpha.min = "0";
  alpha.max = "100";
  alpha.value = String(Math.round(alphaOf(value) * 100));
  alpha.hidden = alphaOf(value) >= 1;
  alpha.setAttribute("aria-label", `${token} opacity`);

  const reset = document.createElement("button");
  reset.type = "button";
  reset.className = "theme-token-reset";
  reset.title = "Reset this token to the base palette";
  reset.textContent = "↺";
  reset.hidden = !overridden;

  const sync = (next) => {
    field.value = next;
    well.value = toHex(next);
    alpha.value = String(Math.round(alphaOf(next) * 100));
    alpha.hidden = alphaOf(next) >= 1;
    reset.hidden = !Object.prototype.hasOwnProperty.call(state.overrides[state.mode], token);
    field.classList.remove("theme-token-field-invalid");
  };

  field.addEventListener("input", () => {
    if (setToken(token, field.value)) {
      well.value = toHex(field.value);
      alpha.value = String(Math.round(alphaOf(field.value) * 100));
      alpha.hidden = alphaOf(field.value) >= 1;
      reset.hidden = false;
      field.classList.remove("theme-token-field-invalid");
    } else {
      // Rejected, not corrected: someone mid-way through typing a hex should
      // not have the field fight them, but the value never leaves this input.
      field.classList.add("theme-token-field-invalid");
    }
  });

  well.addEventListener("input", () => {
    const next = withAlpha(well.value, alphaOf(field.value));
    if (setToken(token, next)) sync(next);
  });

  alpha.addEventListener("input", () => {
    const next = withAlpha(field.value, Number(alpha.value) / 100);
    if (setToken(token, next)) sync(next);
  });

  reset.addEventListener("click", () => {
    clearToken(token);
    sync(baseTokens(state.mode)[token]);
    reset.hidden = true;
  });

  row.append(label, well, field, alpha, reset);
  return row;
}

function renderTokens() {
  const host = $("theme-editor-tokens");
  if (!host) return;
  host.replaceChildren(
    ...TOKEN_GROUPS.map((group) => {
      const section = document.createElement("section");
      section.className = "theme-token-group";
      const heading = document.createElement("h4");
      heading.className = "theme-token-group-title";
      heading.textContent = group.title;
      section.append(heading, ...group.tokens.map(([token, note]) => tokenRow(token, note)));
      return section;
    }),
  );
}

function syncModeTabs() {
  document.querySelectorAll("[data-editor-mode]").forEach((btn) => {
    const active = btn.getAttribute("data-editor-mode") === state.mode;
    btn.classList.toggle("theme-mode-btn-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

// ---------------------------------------------------------------------------
// open / close
// ---------------------------------------------------------------------------

/**
 * Open the editor on `paletteId`, forking it first if it is a built-in.
 *
 * The fork happens on open rather than on first edit so the palette being
 * previewed is the palette being saved — there is never a moment where the
 * page shows edits attributed to a built-in.
 */
export function openThemeEditor(paletteId) {
  const dialog = $("theme-editor");
  const themes = boot();
  if (!dialog || !themes) return;

  const custom = themes.customPalettes()[paletteId];
  if (custom) {
    state.paletteId = custom.id;
    state.base = custom.basePalette;
    state.name = custom.name;
    state.overrides = {
      dark: { ...custom.variants.dark },
      light: { ...custom.variants.light },
    };
  } else {
    const source = themes.palettes[paletteId] ? paletteId : themes.defaultPaletteId;
    const sourceName = galleryName(source) || source;
    state.base = source;
    state.name = `${sourceName} (edited)`;
    state.paletteId = uniqueId(state.name);
    state.overrides = { dark: {}, light: {} };
  }

  state.mode = themes.resolveMode(getThemeState().mode);
  state.snapshot = { palettes: storeSnapshot(), themeState: getThemeState() };

  const nameField = $("theme-editor-name");
  if (nameField) nameField.value = state.name;
  const baseLabel = $("theme-editor-base");
  if (baseLabel) baseLabel.textContent = galleryName(state.base) || state.base;

  preview();
  setPalette(state.paletteId);
  syncModeTabs();
  renderTokens();
  renderReport();
  dialog.showModal();
}

let galleryNames = {};

/** Display names, fed by theme-manager.js when it renders the gallery. */
export function setGalleryNames(names) {
  galleryNames = names || {};
}

function galleryName(paletteId) {
  return galleryNames[paletteId];
}

function restoreSnapshot() {
  const snapshot = state.snapshot;
  if (!snapshot) return;
  boot().writeCustom(snapshot.palettes);
  setPalette(snapshot.themeState.paletteId);
  window.dispatchEvent(new CustomEvent("warden:palettes-changed"));
}

function close() {
  const dialog = $("theme-editor");
  if (dialog?.open) dialog.close();
}

function save() {
  const palettes = storeSnapshot();
  palettes[state.paletteId] = working();
  persist(palettes);
  setPalette(state.paletteId);
  state.snapshot = null;
  close();
}

function cancel() {
  restoreSnapshot();
  state.snapshot = null;
  close();
}

// ---------------------------------------------------------------------------
// palette-level actions
// ---------------------------------------------------------------------------

export function deleteCustomPalette(paletteId) {
  // Ask before deleting, not after: once the entry is gone the saved
  // preference no longer resolves to it, and "was this the one showing?"
  // stops being answerable.
  const wasShowing = getThemeState().paletteId === paletteId;
  const palettes = storeSnapshot();
  delete palettes[paletteId];
  persist(palettes);
  if (wasShowing) setPalette(boot().defaultPaletteId);
}

export function exportPalette(paletteId) {
  const themes = boot();
  const custom = themes.customPalettes()[paletteId];
  const payload = custom
    ? { warden: "palette", version: 1, palette: custom }
    : {
        warden: "palette",
        version: 1,
        palette: {
          id: paletteId,
          name: galleryName(paletteId) || paletteId,
          basePalette: paletteId,
          variants: { dark: {}, light: {} },
        },
      };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${paletteId.replace(/[^a-z0-9-]+/gi, "-")}.json`;
  link.click();
  URL.revokeObjectURL(url);
}

/**
 * Take a palette from a file.
 *
 * Everything in that file came from outside this browser, so it goes through
 * the same validation a stored palette does — unknown keys dropped, unparseable
 * values dropped, the name treated as text — and it lands under a fresh id so
 * an import can never overwrite a palette someone already has.
 */
export function importPaletteFromText(text) {
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, error: "That file is not JSON." };
  }
  const incoming = parsed && (parsed.palette || parsed);
  if (!incoming || typeof incoming !== "object" || !incoming.variants) {
    return { ok: false, error: "That file does not look like a Warden palette." };
  }

  const name = typeof incoming.name === "string" && incoming.name.trim() ? incoming.name : "Imported palette";
  const id = uniqueId(name);
  const cleaned = boot().previewCustom({
    id,
    name,
    basePalette: incoming.basePalette,
    variants: incoming.variants,
  });
  if (!cleaned) return { ok: false, error: "That palette could not be read." };

  const palettes = storeSnapshot();
  palettes[id] = cleaned;
  persist(palettes);
  return { ok: true, id, name: cleaned.name };
}

// ---------------------------------------------------------------------------
// wiring
// ---------------------------------------------------------------------------

export function initThemeEditor() {
  const dialog = $("theme-editor");
  if (!dialog) return;

  document.querySelectorAll("[data-editor-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.mode = btn.getAttribute("data-editor-mode");
      // Editing a mode means looking at it: switch the page too, or the live
      // preview would be showing the mode that is not being edited.
      applyTheme(state.paletteId, state.mode);
      syncModeTabs();
      renderTokens();
      renderReport();
    });
  });

  $("theme-editor-name")?.addEventListener("input", (event) => {
    state.name = event.target.value;
    preview();
  });

  $("theme-editor-save")?.addEventListener("click", save);
  $("theme-editor-cancel")?.addEventListener("click", cancel);
  $("theme-editor-export")?.addEventListener("click", () => {
    const palettes = storeSnapshot();
    palettes[state.paletteId] = working();
    boot().writeCustom(palettes);
    exportPalette(state.paletteId);
  });
  $("theme-editor-revert")?.addEventListener("click", () => {
    state.overrides = { dark: {}, light: {} };
    preview();
    renderTokens();
    renderReport();
  });

  // Escape closes a <dialog> natively; make that mean cancel, not save.
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    cancel();
  });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) cancel();
  });

  // The gallery talks to the editor through events rather than imports. It is
  // not ceremony: the gallery needs the readability check to mark a palette,
  // the editor needs the gallery's palette list, and a direct import each way
  // is a cycle.
  window.addEventListener("warden:edit-palette", (event) => openThemeEditor(event.detail?.paletteId));
  window.addEventListener("warden:export-palette", (event) => exportPalette(event.detail?.paletteId));
  window.addEventListener("warden:delete-palette", (event) => deleteCustomPalette(event.detail?.paletteId));
  window.addEventListener("warden:import-palette", (event) => {
    const result = importPaletteFromText(event.detail?.text || "");
    window.dispatchEvent(new CustomEvent("warden:import-palette-result", { detail: result }));
    if (result.ok) setPalette(result.id);
  });
}

export { isCustom };
