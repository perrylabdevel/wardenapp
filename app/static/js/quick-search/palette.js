/**
 * Quick search — Ctrl+Shift+P for a person, Ctrl+K for everything.
 *
 * Finding one person is the most common thing anyone does here, and it used to
 * take four clicks: Users, then the mode, then the field, then the result. This
 * makes it two keystrokes and a name.
 *
 * **The keybindings are deliberately not VS Code's.** There, Ctrl+Shift+P is
 * the command palette and Ctrl+P opens a file. Here the frequent lookup is a
 * person, so Ctrl+Shift+P goes straight to people and Ctrl+K stays the
 * everything-search it already was. Ctrl+P is left alone: print is muscle
 * memory too. If that looks like a mistake to a later reader, it is a choice.
 *
 * This module owns the dialog, the keys and the rendering. It owns no knowledge
 * of what can be found — that is `registry.js`, and every kind of result is a
 * provider registered from its own file. Adding "look up a job" does not touch
 * anything here.
 */

import { allProviders, parseInput, providersFor, runSearch, scopes } from "./registry.js";

const $ = (id) => document.getElementById(id);

let groups = [];      // [{ provider, items }] in provider order
let flat = [];        // the same items, flattened, for cursor movement
let cursor = 0;
let token = 0;

// ---------------------------------------------------------------------------
// rendering
// ---------------------------------------------------------------------------

function flatten() {
  flat = [];
  for (const group of groups) {
    for (const item of group.items) flat.push({ ...item, provider: group.provider });
  }
  cursor = Math.min(cursor, Math.max(flat.length - 1, 0));
}

function row(item, index) {
  const li = document.createElement("li");
  li.className = `palette-item${index === cursor ? " palette-item-active" : ""}`;
  li.id = `palette-item-${index}`;
  li.setAttribute("role", "option");
  li.setAttribute("aria-selected", String(index === cursor));

  const kind = document.createElement("span");
  kind.className = "palette-kind";
  kind.textContent = item.provider.kind;

  // A column, so the second line sits under the first without either one
  // becoming part of the other's text.
  const text = document.createElement("span");
  text.className = "palette-text";

  const label = document.createElement("span");
  label.className = "palette-label";
  label.textContent = item.label || "";
  text.append(label);

  // Everything here is textContent. One of these providers returns names out
  // of Active Directory, and a display name is not markup.
  if (item.detail) {
    const detail = document.createElement("span");
    detail.className = "palette-detail";
    detail.textContent = item.detail;
    text.append(detail);
  }

  const hint = document.createElement("span");
  hint.className = "palette-hint";
  hint.textContent = item.hint || "";

  li.append(kind, text, hint);
  li.addEventListener("click", () => choose(index));
  return li;
}

function render() {
  const list = $("palette-results");
  if (!list) return;
  flatten();

  if (!flat.length) {
    const empty = document.createElement("li");
    empty.className = "palette-empty";
    empty.textContent = "No matches";
    list.replaceChildren(empty);
    return;
  }

  const nodes = [];
  let index = 0;
  for (const group of groups) {
    if (!group.items.length) continue;
    // A heading per group so one noisy provider cannot look like the answer.
    const heading = document.createElement("li");
    heading.className = "palette-group";
    heading.setAttribute("role", "presentation");
    heading.textContent = group.provider.kind;
    nodes.push(heading);
    for (const item of group.items) nodes.push(row({ ...item, provider: group.provider }, index++));
  }
  list.replaceChildren(...nodes);

  $("palette-input")?.setAttribute("aria-activedescendant", `palette-item-${cursor}`);
  list.querySelector(".palette-item-active")?.scrollIntoView({ block: "nearest" });
}

function syncScope(raw) {
  const { prefix } = parseInput(raw);
  const chip = $("palette-scope");
  if (!chip) return;
  const scope = scopes().find((s) => s.prefix === prefix);
  chip.textContent = scope ? scope.kind : "Everything";
  chip.classList.toggle("palette-scope-narrowed", Boolean(scope));
}

/**
 * The scope hints, read off the registry every time the palette opens.
 *
 * Rendering this once at startup was wrong in the way that matters: a provider
 * registered later — which is the whole point of the registry — would work but
 * never say so, and a sigil nobody is told about is a sigil nobody uses.
 */
function syncFooter() {
  const foot = $("palette-foot");
  if (!foot) return;
  foot.textContent = scopes().map((s) => `${s.prefix} ${s.kind.toLowerCase()}`).join("   ");
}

// ---------------------------------------------------------------------------
// searching
// ---------------------------------------------------------------------------

function refresh(raw) {
  const current = ++token;
  const { prefix } = parseInput(raw);
  groups = providersFor(prefix).map((provider) => ({ provider, items: [] }));
  cursor = 0;

  runSearch(raw, {
    token: current,
    onResults: (provider, items, forToken) => {
      if (forToken !== token || !isOpen()) return;
      const group = groups.find((g) => g.provider.id === provider.id);
      if (!group) return;
      group.items = items;
      render();
    },
  });

  render();
  syncScope(raw);
}

function choose(index) {
  const item = flat[index];
  close();
  try {
    item?.provider?.run?.(item);
  } catch {
    // A provider whose action fails must not take the palette down with it.
  }
}

// ---------------------------------------------------------------------------
// opening and closing
// ---------------------------------------------------------------------------

export function isOpen() {
  return Boolean($("palette")?.open);
}

/** Open with an optional starting scope, e.g. `openPalette("@")` for people. */
export function openPalette(prefix = "") {
  const dialog = $("palette");
  const input = $("palette-input");
  if (!dialog || !input) return;
  input.value = prefix;
  if (!dialog.open) dialog.showModal();
  syncFooter();
  refresh(input.value);
  input.focus();
  // Past the sigil, so typing continues the query rather than replacing it.
  input.setSelectionRange(input.value.length, input.value.length);
}

export function close() {
  const dialog = $("palette");
  if (dialog?.open) dialog.close();
}

// ---------------------------------------------------------------------------
// keys
// ---------------------------------------------------------------------------

function cycleScope(backwards) {
  const input = $("palette-input");
  if (!input) return;
  const { prefix, query } = parseInput(input.value);
  const order = ["", ...scopes().map((s) => s.prefix)];
  const at = order.indexOf(prefix);
  const next = order[(at + (backwards ? -1 : 1) + order.length) % order.length];
  input.value = next + query;
  refresh(input.value);
  input.setSelectionRange(input.value.length, input.value.length);
}

export function initQuickSearch() {
  const dialog = $("palette");
  const input = $("palette-input");
  if (!dialog || !input) return;

  input.addEventListener("input", () => refresh(input.value));

  input.addEventListener("keydown", (event) => {
    if (event.key === "Tab") {
      event.preventDefault();
      cycleScope(event.shiftKey);
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!flat.length) return;
      cursor = (cursor + (event.key === "ArrowDown" ? 1 : -1) + flat.length) % flat.length;
      render();
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      choose(cursor);
    }
  });

  // Clicking the backdrop closes it — a <dialog> gets the click on itself
  // rather than on its contents.
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) close();
  });

  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
    const key = event.key.toLowerCase();

    // Ctrl+K is Chrome's address-bar search and Ctrl+Shift+P is Firefox's
    // private window; in an app context taking them is the convention
    // operators already expect from every other console.
    if (key === "k" && !event.shiftKey) {
      event.preventDefault();
      if (isOpen()) close();
      else openPalette("");
      return;
    }
    if (key === "p" && event.shiftKey) {
      event.preventDefault();
      const people = allProviders().find((provider) => provider.id === "people");
      openPalette(people?.prefix || "");
    }
  });
}
