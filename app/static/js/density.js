/**
 * Display density — how much Warden fits on the screen it has.
 *
 * The results panel was pinned to `height: 55vh` inline in the markup, padding
 * was `p-3 lg:p-4` everywhere regardless of what a panel held, and row height
 * was whatever Tailwind's `py-2` gave it. The effect was that a 27-inch monitor
 * showed about the same number of rows as a laptop: the extra pixels went into
 * whitespace rather than into data.
 *
 * Density is a token tier rather than per-component CSS, so one switch moves
 * table rows, panel padding, buttons and inputs together — a grid that tightened
 * while its toolbar stayed loose would just look broken.
 *
 * The tiers:
 *
 * * **comfortable** — the original spacing, unchanged. Still the default,
 *   because an operator who liked what they had should not have to go find a
 *   setting to get it back.
 * * **compact** — the everyday triage setting.
 * * **dense** — roughly 22px rows, for reading a long audit on a big monitor.
 *
 * Applied to `<html>` as a data attribute so the tokens cascade to everything,
 * including markup this module never sees.
 */

const STORAGE_KEY = "warden.density";
const DEFAULT_DENSITY = "comfortable";

export const DENSITIES = [
  { id: "comfortable", label: "Comfortable", hint: "The original spacing" },
  { id: "compact", label: "Compact", hint: "Tighter rows and padding" },
  { id: "dense", label: "Dense", hint: "Most rows per screen" },
];

const VALID = new Set(DENSITIES.map((entry) => entry.id));

export function getDensity() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return VALID.has(saved) ? saved : DEFAULT_DENSITY;
  } catch {
    return DEFAULT_DENSITY;
  }
}

export function applyDensity(density) {
  const value = VALID.has(density) ? density : DEFAULT_DENSITY;
  document.documentElement.dataset.density = value;
  for (const button of document.querySelectorAll("[data-density-option]")) {
    button.setAttribute("aria-pressed", String(button.dataset.densityOption === value));
  }
  return value;
}

export function setDensity(density) {
  const value = applyDensity(density);
  try {
    localStorage.setItem(STORAGE_KEY, value);
  } catch {
    /* storage unavailable — the choice just won't survive a reload */
  }
  return value;
}

/** Render the picker into any container that asks for it. */
function renderPicker(container) {
  container.innerHTML = "";
  for (const { id, label, hint } of DENSITIES) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "density-btn";
    button.dataset.densityOption = id;
    button.textContent = label;
    button.title = hint;
    button.setAttribute("aria-pressed", "false");
    button.addEventListener("click", () => setDensity(id));
    container.appendChild(button);
  }
}

export function initDensity() {
  for (const container of document.querySelectorAll("[data-density-picker]")) {
    renderPicker(container);
  }
  applyDensity(getDensity());
}
