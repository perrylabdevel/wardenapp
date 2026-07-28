/**
 * Theme manager — palette + light/dark/system mode (Phase 1).
 */
const STORAGE_KEY = "warden-theme-v1";
// Pre-rename key/palette id — read once so saved preferences survive the upgrade.
const LEGACY_STORAGE_KEY = "argos-theme-v1";
const LEGACY_PALETTE_IDS = { "argos-midnight": "warden-midnight" };

function readState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY) ?? localStorage.getItem(LEGACY_STORAGE_KEY);
    if (!raw) return {};
    const state = JSON.parse(raw);
    if (state.paletteId && LEGACY_PALETTE_IDS[state.paletteId]) {
      state.paletteId = LEGACY_PALETTE_IDS[state.paletteId];
    }
    return state;
  } catch {
    return {};
  }
}

function writeState(state) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
}

export function getThemeState() {
  const saved = readState();
  return {
    mode: saved.mode || "system",
    paletteId: saved.paletteId || "warden-midnight",
  };
}

export function resolveMode(mode) {
  if (mode === "light" || mode === "dark") return mode;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function applyTheme(paletteId, mode) {
  const boot = window.__WARDEN_THEMES__;
  if (!boot) return resolveMode(mode);
  const resolved = mode === "light" || mode === "dark" ? mode : resolveMode(mode);
  boot.applyTheme(paletteId, resolved);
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

function renderPaletteGallery() {
  const host = document.getElementById("theme-palette-gallery");
  if (!host) return;
  fetch("/static/themes/manifest.json?v=2")
    .then((r) => r.json())
    .then((manifest) => {
      host.innerHTML = "";
      for (const palette of manifest.palettes || []) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "theme-palette-card";
        btn.dataset.themePalette = palette.id;
        btn.setAttribute("aria-pressed", "false");
        const swatches = (palette.swatches || [])
          .slice(0, 4)
          .map((c) => `<span class="theme-swatch" style="background:${c}"></span>`)
          .join("");
        btn.innerHTML = `<span class="theme-palette-swatches">${swatches}</span><span class="theme-palette-name">${palette.name}</span><span class="theme-palette-desc">${palette.description || ""}</span>`;
        btn.addEventListener("click", () => setPalette(palette.id));
        host.appendChild(btn);
      }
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
