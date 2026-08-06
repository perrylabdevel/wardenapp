/**
 * Theme manager — palette + light/dark/system mode.
 *
 * The defaults, the storage key and the legacy-id migration all live in the
 * generated `themes/boot.js`, which has to know them anyway to apply a palette
 * before first paint. This module reads them off `window.__WARDEN_THEMES__`
 * rather than restating them: they were written in four places, and the copies
 * were the kind that stay right until the day one of them does not.
 */

import { paletteFallsShort } from "./theme-readability.js";
import { setGalleryNames } from "./theme-editor.js";

const boot = () => window.__WARDEN_THEMES__;

function storageKeys() {
  const themes = boot();
  return {
    key: themes?.storageKey || "warden-theme-v1",
    legacyKey: themes?.legacyStorageKey || "argos-theme-v1",
  };
}

function readState() {
  const themes = boot();
  if (themes) return themes.readState();
  return { mode: "system", paletteId: "" };
}

function writeState(state) {
  try {
    localStorage.setItem(storageKeys().key, JSON.stringify(state));
  } catch {
    // Private mode, or a full quota. The theme still applies for this session.
  }
}

export function getThemeState() {
  return readState();
}

export function resolveMode(mode) {
  const themes = boot();
  if (themes) return themes.resolveMode(mode);
  if (mode === "light" || mode === "dark") return mode;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function applyTheme(paletteId, mode) {
  const themes = boot();
  const resolved = resolveMode(mode);
  if (!themes) return resolved;
  themes.applyTheme(paletteId, resolved);
  document.documentElement.dataset.themeMode = mode;
  return resolved;
}

export function setThemeMode(mode) {
  const state = getThemeState();
  state.mode = mode;
  writeState(state);
  applyTheme(state.paletteId, mode);
  syncModeToggle(state.mode);
  syncPaletteCards(state.paletteId);
}

export function setPalette(paletteId) {
  const state = getThemeState();
  state.paletteId = paletteId;
  writeState(state);
  applyTheme(paletteId, state.mode);
  syncPaletteCards(paletteId);
}

function syncModeToggle(mode) {
  document.querySelectorAll("[data-theme-mode]").forEach((btn) => {
    const active = btn.getAttribute("data-theme-mode") === mode;
    btn.classList.toggle("theme-mode-btn-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function syncPaletteCards(paletteId) {
  document.querySelectorAll("[data-theme-palette]").forEach((card) => {
    const active = card.getAttribute("data-theme-palette") === paletteId;
    card.classList.toggle("theme-palette-card-active", active);
    card.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

/**
 * A colour value we are willing to hand to the style engine.
 *
 * Swatches used to be interpolated into a `style` attribute inside an innerHTML
 * string, which is fine for four hexes committed to the repo and is script
 * injection the moment a palette can be named, coloured or imported by whoever
 * is using it. Nothing here builds markup from a string any more, and a value
 * that is not plainly a colour never reaches the DOM at all.
 */
const COLOR_PATTERN = /^(#[0-9a-f]{3,8}|rgba?\([0-9.,%\s/]+\))$/i;

function applySwatchColor(el, value) {
  if (typeof value === "string" && COLOR_PATTERN.test(value.trim())) {
    el.style.backgroundColor = value.trim();
  }
}

function paletteCard(palette) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "theme-palette-card";
  btn.dataset.themePalette = palette.id;
  btn.setAttribute("aria-pressed", "false");

  const swatches = document.createElement("span");
  swatches.className = "theme-palette-swatches";
  (palette.swatches || []).slice(0, 4).forEach((color) => {
    const chip = document.createElement("span");
    chip.className = "theme-swatch";
    applySwatchColor(chip, color);
    swatches.appendChild(chip);
  });

  const name = document.createElement("span");
  name.className = "theme-palette-name";
  name.textContent = palette.name || palette.id;

  const desc = document.createElement("span");
  desc.className = "theme-palette-desc";
  desc.textContent = palette.description || "";

  btn.append(swatches, name, desc);

  // A palette can be edited into something that cannot be read. That is
  // allowed — but it should not be a mystery later, so the card says so.
  if (paletteFallsShort(palette.id)) {
    const mark = document.createElement("span");
    mark.className = "theme-palette-warn feedback-warning";
    mark.textContent = "Below the readable minimum";
    btn.appendChild(mark);
  }

  btn.addEventListener("click", () => setPalette(palette.id));
  return btn;
}

function actionButton(label, title, handler) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "theme-palette-action";
  btn.title = title;
  btn.setAttribute("aria-label", title);
  btn.textContent = label;
  btn.addEventListener("click", handler);
  return btn;
}

function fire(name, detail) {
  window.dispatchEvent(new CustomEvent(name, { detail }));
}

/**
 * A card plus its actions.
 *
 * The actions sit beside the card rather than inside it because the card is a
 * `<button>` and a button inside a button is not markup a browser will keep.
 */
function paletteSlot(palette, custom) {
  const slot = document.createElement("div");
  slot.className = "theme-palette-slot";
  slot.append(paletteCard(palette));

  const actions = document.createElement("div");
  actions.className = "theme-palette-actions";
  actions.dataset.paletteActions = palette.id;
  actions.append(
    actionButton("✎", `Customize ${palette.name}`, () =>
      fire("warden:edit-palette", { paletteId: palette.id }),
    ),
  );
  if (custom) {
    actions.append(
      actionButton("⭳", `Export ${palette.name}`, () =>
        fire("warden:export-palette", { paletteId: palette.id }),
      ),
      actionButton("✕", `Delete ${palette.name}`, () =>
        fire("warden:delete-palette", { paletteId: palette.id }),
      ),
    );
  }
  slot.append(actions);
  return slot;
}

/** The same four colours the build derives for a built-in's chip. */
function swatchesFor(paletteId) {
  const variants = window.__WARDEN_THEMES__?.variantsFor(paletteId);
  if (!variants) return [];
  return [variants.dark["bg-0"], variants.dark.accent, variants.light.accent, variants.light["bg-0"]];
}

function customEntries() {
  const themes = window.__WARDEN_THEMES__;
  if (!themes) return [];
  return Object.values(themes.customPalettes()).map((palette) => ({
    id: palette.id,
    name: palette.name,
    description: `Edited from ${builtInNames[palette.basePalette] || palette.basePalette}`,
    swatches: swatchesFor(palette.id),
    custom: true,
  }));
}

let builtInNames = {};
let manifestPalettes = [];

function paint() {
  const host = document.getElementById("theme-palette-gallery");
  if (!host) return;
  const entries = [...manifestPalettes, ...customEntries()];
  setGalleryNames(Object.fromEntries(entries.map((entry) => [entry.id, entry.name])));
  host.replaceChildren(...entries.map((entry) => paletteSlot(entry, Boolean(entry.custom))));
  syncPaletteCards(getThemeState().paletteId);
}

function renderPaletteGallery() {
  const host = document.getElementById("theme-palette-gallery");
  if (!host) return;
  fetch("/static/themes/manifest.json")
    .then((r) => r.json())
    .then((manifest) => {
      manifestPalettes = manifest.palettes || [];
      builtInNames = Object.fromEntries(manifestPalettes.map((p) => [p.id, p.name]));
      paint();
    })
    .catch(() => {});
}

function initGalleryActions() {
  document.getElementById("theme-palette-new")?.addEventListener("click", () => {
    fire("warden:edit-palette", { paletteId: getThemeState().paletteId });
  });

  const file = document.getElementById("theme-palette-import");
  document.getElementById("theme-palette-import-btn")?.addEventListener("click", () => file?.click());
  file?.addEventListener("change", async () => {
    const chosen = file.files?.[0];
    if (!chosen) return;
    fire("warden:import-palette", { text: await chosen.text() });
    file.value = "";
  });

  window.addEventListener("warden:palettes-changed", paint);
  window.addEventListener("warden:import-palette-result", (event) => {
    const status = document.getElementById("theme-palette-import-status");
    if (!status) return;
    status.textContent = event.detail?.ok
      ? `Imported “${event.detail.name}”.`
      : event.detail?.error || "That palette could not be imported.";
    status.classList.toggle("feedback-danger", !event.detail?.ok);
    status.classList.toggle("feedback-success", Boolean(event.detail?.ok));
  });
}

export function initThemeManager() {
  const state = getThemeState();
  applyTheme(state.paletteId, state.mode);
  syncModeToggle(state.mode);
  renderPaletteGallery();
  initGalleryActions();

  document.querySelectorAll("[data-theme-mode]").forEach((btn) => {
    btn.addEventListener("click", () => setThemeMode(btn.getAttribute("data-theme-mode")));
  });

  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  mq.addEventListener("change", () => {
    if (getThemeState().mode === "system") applyTheme(getThemeState().paletteId, "system");
  });
}
