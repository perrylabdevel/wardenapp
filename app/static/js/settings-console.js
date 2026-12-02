/**
 * Settings as a console rather than one long form.
 *
 * Settings was a single scrolling <form>: ten fieldsets, about sixty controls,
 * in a two-column grid that put unrelated settings side by side. Finding
 * `ad_audit.cloud_alias.stop_after_failures` meant scrolling and reading, and
 * nothing connected a control on screen to the key it writes in config.yaml —
 * so the UI and the file were two mental models for the same thing.
 *
 * This is a progressive enhancement over the existing markup rather than a
 * rewrite of it. The section list is read from the fieldsets themselves, so a
 * fieldset added to index.html appears in the nav without touching this file,
 * and nothing here needs to know what any particular setting means.
 *
 * Three things it adds:
 *
 * * a section nav, so ten groups stop competing for one scroll position;
 * * a filter that matches the visible label *and* the underlying YAML key,
 *   because operators who know the config file search for the key;
 * * the key printed beside each control, which is what makes the UI and
 *   config.yaml the same mental model instead of two.
 */

import { initShell } from "./shell.js";
import { $ } from "./ui.js";
import { debounce } from "./format.js";

/** A control's row — the smallest thing worth showing or hiding on its own. */
function rowFor(control) {
  return control.closest("label, .settings-row, div") || control.parentElement;
}

function sectionsOf(form) {
  return Array.from(form.querySelectorAll("fieldset.settings-group"));
}

function sectionTitle(fieldset) {
  return fieldset.querySelector("legend")?.textContent?.trim() || "Section";
}

/** First section that edits config.yaml — not browser-local Appearance / Server. */
function defaultSectionTitle(sections) {
  for (const fieldset of sections) {
    if (fieldset.querySelector("[data-setting]")) {
      return sectionTitle(fieldset);
    }
  }
  return sections.length ? sectionTitle(sections[0]) : "";
}

/**
 * Print each control's config key beside it.
 *
 * `data-setting` already carries the dotted path the API writes; it was just
 * never shown. Appearance has no keys at all — it is browser-local — so it
 * simply gets nothing rather than a misleading blank.
 */
function annotateKeys(form) {
  for (const control of form.querySelectorAll("[data-setting]")) {
    const key = control.dataset.setting;
    if (!key) continue;
    const row = rowFor(control);
    if (!row || row.querySelector(".settings-key")) continue;
    const tag = document.createElement("code");
    tag.className = "settings-key";
    tag.textContent = key;
    tag.title = `config.local.yaml → ${key}`;
    row.appendChild(tag);
  }
}

/** Text a row should be searchable by: its own words plus its config key. */
function haystackFor(row) {
  const key = row.querySelector("[data-setting]")?.dataset.setting || "";
  return `${row.textContent || ""} ${key}`.toLowerCase();
}

function buildNav(form, nav, onSelect) {
  nav.innerHTML = "";
  for (const fieldset of sectionsOf(form)) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "settings-nav-item";
    button.dataset.section = sectionTitle(fieldset);
    button.textContent = sectionTitle(fieldset);
    button.addEventListener("click", () => onSelect(fieldset, button));
    nav.appendChild(button);
  }
}

function markActive(nav, button) {
  for (const item of nav.querySelectorAll(".settings-nav-item")) {
    item.classList.toggle("settings-nav-active", item === button);
  }
}

export function initSettingsConsole() {
  // The nav and search box are the shell's source pane. Plan 10 built them into
  // a two-column grid of their own; the frame is shared now, so they collapse,
  // resize and persist like every other source pane. No inspector: a setting is
  // a control, not a row you open.
  initShell({
    name: "settings",
    containerId: "settings-shell",
    sourceId: "settings-source",
    sourceDividerId: "settings-source-divider",
    sourceToggleId: "settings-source-toggle",
    minSourcePx: 200,
    maxSourcePx: 420,
  });

  const form = $("settings-form");
  const nav = $("settings-nav");
  const search = $("settings-search");
  if (!form || !nav) return;

  annotateKeys(form);

  const sections = sectionsOf(form);
  let activeTitle = defaultSectionTitle(sections);

  /**
   * Show one section, or — while filtering — every section with a hit.
   *
   * Filtering deliberately overrides the section choice. Someone who types
   * "stale" wants the two matches wherever they live, not to be told the
   * section they happen to be looking at contains nothing.
   */
  const render = () => {
    const query = (search?.value || "").trim().toLowerCase();
    const filtering = query.length > 0;
    let hits = 0;

    for (const fieldset of sections) {
      const rows = Array.from(fieldset.querySelectorAll("[data-setting]"))
        .map(rowFor)
        .filter(Boolean);

      let sectionHits = 0;
      for (const row of rows) {
        const match = !filtering || haystackFor(row).includes(query);
        row.classList.toggle("settings-row-hidden", filtering && !match);
        if (match) sectionHits += 1;
      }

      // A section whose own name matches counts as a hit even when it holds no
      // data-setting rows — Appearance and Server are both like that.
      const titleMatch = filtering && sectionTitle(fieldset).toLowerCase().includes(query);
      const show = filtering
        ? sectionHits > 0 || titleMatch
        : sectionTitle(fieldset) === activeTitle;

      fieldset.classList.toggle("settings-section-hidden", !show);
      if (filtering && (sectionHits > 0 || titleMatch)) hits += sectionHits || 1;
    }

    for (const item of nav.querySelectorAll(".settings-nav-item")) {
      item.classList.toggle("settings-nav-active", !filtering && item.dataset.section === activeTitle);
      item.classList.toggle("settings-nav-dimmed", filtering);
    }

    const status = $("settings-search-status");
    if (status) {
      status.textContent = filtering ? `${hits} setting${hits === 1 ? "" : "s"} match “${query}”` : "";
      status.classList.toggle("hidden", !filtering);
    }
  };

  buildNav(form, nav, (fieldset, button) => {
    activeTitle = sectionTitle(fieldset);
    if (search) search.value = "";
    markActive(nav, button);
    render();
  });

  search?.addEventListener("input", debounce(render, 120));
  render();
  const activeNav = nav.querySelector(`[data-section="${CSS.escape(activeTitle)}"]`);
  markActive(nav, activeNav || nav.querySelector(".settings-nav-item"));
}
