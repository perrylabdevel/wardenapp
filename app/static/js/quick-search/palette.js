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

let groups = [];      // [{ provider, items, note }] in provider order
let flat = [];        // the same items, flattened, for cursor movement
let cursor = 0;
let token = 0;

/**
 * The row whose actions are on screen, or null.
 *
 * A second list rather than a second dialog: the actions replace the results in
 * place, `←` and Escape go back, and the query is still in the field when they
 * do. Anything heavier would make "and then do X to them" cost more than doing
 * X the long way, which is the opposite of the point.
 */
let actionsFor = null;

/**
 * The last query searched for.
 *
 * Not read back off the input when it is needed: Escape in a `type="search"`
 * field clears it, which is the browser's behaviour and a reasonable one — but
 * it means the field is not a reliable record of what is on screen.
 */
let lastQuery = "";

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

function actionItems() {
  if (!actionsFor) return [];
  let offered = [];
  try {
    offered = actionsFor.provider.actions(actionsFor) || [];
  } catch {
    offered = [];
  }
  return offered.map((action) => ({
    label: action.label,
    hint: action.hint || "",
    provider: { kind: "Action", run: () => action.run(actionsFor) },
  }));
}

function renderActions() {
  const list = $("palette-results");
  if (!list) return;
  flat = actionItems();
  cursor = Math.min(cursor, Math.max(flat.length - 1, 0));

  const heading = document.createElement("li");
  heading.className = "palette-group";
  heading.setAttribute("role", "presentation");
  heading.textContent = actionsFor.label;

  list.replaceChildren(heading, ...flat.map((item, index) => row(item, index)));
  $("palette-input")?.setAttribute("aria-activedescendant", `palette-item-${cursor}`);
  setNote("← back");
}

function render() {
  if (actionsFor) return renderActions();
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
  const foot = $("palette-scopes");
  if (!foot) return;
  foot.textContent = scopes().map((s) => `${s.prefix} ${s.kind.toLowerCase()}`).join("   ");
}

/**
 * What a result set says about itself.
 *
 * How old the snapshot behind these people is, or that they came from the live
 * directory instead. No single row can carry that, and leaving it unsaid is how
 * someone ends up wondering why a person hired this morning is not in the list.
 */
function setNote(text) {
  const note = $("palette-note");
  if (note) note.textContent = text || "";
}

// ---------------------------------------------------------------------------
// searching
// ---------------------------------------------------------------------------

function refresh(raw) {
  const current = ++token;
  lastQuery = raw;
  const { prefix } = parseInput(raw);
  groups = providersFor(prefix).map((provider) => ({ provider, items: [], note: "" }));
  cursor = 0;
  actionsFor = null;
  setNote("");

  runSearch(raw, {
    token: current,
    onResults: (provider, items, forToken, note) => {
      if (forToken !== token || !isOpen()) return;
      const group = groups.find((g) => g.provider.id === provider.id);
      if (!group) return;
      group.items = items;
      group.note = note;
      render();
      setNote(groups.map((g) => g.note).filter(Boolean).join(" · "));
    },
  });

  render();
  syncScope(raw);
}

function choose(index) {
  const item = flat[index];
  if (!item) return;

  // An item that widens its own result set stays put and re-runs the search.
  // Closing and reopening would lose the query someone just typed.
  const keepOpen = Boolean(item.keepOpen);
  if (!keepOpen) close();
  try {
    item.provider?.run?.(item);
  } catch {
    // A provider whose action fails must not take the palette down with it.
  }
  if (keepOpen) refresh(lastQuery);
}

function openActions() {
  const item = flat[cursor];
  if (!item?.provider?.actions) return;
  const offered = (() => {
    try {
      return item.provider.actions(item) || [];
    } catch {
      return [];
    }
  })();
  if (!offered.length) return;
  actionsFor = item;
  cursor = 0;
  render();
}

function closeActions() {
  if (!actionsFor) return false;
  actionsFor = null;
  cursor = 0;
  const input = $("palette-input");
  if (input && input.value !== lastQuery) input.value = lastQuery;
  refresh(lastQuery);
  return true;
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
  actionsFor = null;
  // Providers hold per-session state — whether people search reaches into
  // excluded OUs, how stale a cached job list is. They reset themselves on
  // this rather than the palette knowing which of them have any.
  window.dispatchEvent(new CustomEvent("warden:quick-search-opened"));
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
    // Escape means one thing here: back out one level. Left to the browser it
    // would empty the search field instead — reasonable for a search box, and
    // wrong for a palette, where it costs a second press to dismiss something
    // that should take one. The field keeps its own clear button.
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (actionsFor) closeActions();
      else close();
      return;
    }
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
    if (event.key === "ArrowRight" || (event.key === "Enter" && (event.ctrlKey || event.metaKey))) {
      // Only when the caret is at the end, or ArrowRight would stop being a
      // way to move through what someone is typing.
      const atEnd = input.selectionStart === input.value.length;
      if (event.key === "Enter" || atEnd) {
        event.preventDefault();
        openActions();
        return;
      }
    }
    if (event.key === "ArrowLeft" && actionsFor) {
      event.preventDefault();
      closeActions();
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      choose(cursor);
    }
  });

  // Escape backs out of the action list first, and only then closes.
  dialog.addEventListener("cancel", (event) => {
    if (actionsFor) {
      event.preventDefault();
      closeActions();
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
