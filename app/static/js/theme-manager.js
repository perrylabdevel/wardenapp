/**
 * Theme manager — palette + light/dark/system mode.
 *
 * The defaults, the storage key and the legacy-id migration all live in the
 * generated `themes/boot.js`, which has to know them anyway to apply a palette
 * before first paint. This module reads them off `window.__WARDEN_THEMES__`
 * rather than restating them: they were written in four places, and the copies
 * were the kind that stay right until the day one of them does not.
 */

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
  btn.addEventListener("click", () => setPalette(palette.id));
  return btn;
}

function renderPaletteGallery() {
  const host = document.getElementById("theme-palette-gallery");
  if (!host) return;
  fetch("/static/themes/manifest.json")
    .then((r) => r.json())
    .then((manifest) => {
      host.replaceChildren(...(manifest.palettes || []).map(paletteCard));
      syncPaletteCards(getThemeState().paletteId);
    })
    .catch(() => {});
}

export function initThemeManager() {
  const state = getThemeState();
  applyTheme(state.paletteId, state.mode);
  syncModeToggle(state.mode);
  renderPaletteGallery();

  document.querySelectorAll("[data-theme-mode]").forEach((btn) => {
    btn.addEventListener("click", () => setThemeMode(btn.getAttribute("data-theme-mode")));
  });

  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  mq.addEventListener("change", () => {
    if (getThemeState().mode === "system") applyTheme(getThemeState().paletteId, "system");
  });
}
