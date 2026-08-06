/**
 * The command palette — Ctrl K.
 *
 * Finding one person is the most common thing anyone does here, and it took
 * four clicks: Users, then the mode, then the field, then the result. This makes
 * it two keystrokes and a name.
 *
 * One field resolves three kinds of thing:
 *
 * * **navigation** — the workspaces, read from the tabs themselves, so a
 *   workspace added to the markup is reachable without touching this file;
 * * **commands** — registered by `app.js` from the same shape the action tray
 *   uses. This is why plan 07 was sequenced after 05: a registry is readable,
 *   sixteen button ids in `index.html` were not;
 * * **records** — a person, looked up in the directory snapshot rather than in
 *   the directory: the live path opened an LDAPS bind and then called Graph on
 *   every debounced keystroke, and the snapshot answers the same question in
 *   about three milliseconds. It falls back to the live search only when no
 *   snapshot has been taken, because that is the one case where the round trip
 *   buys something.
 *
 * Two rules the palette does not get to bend:
 *
 * * **it never performs a destructive action itself.** A command that changes
 *   Active Directory hands off to the control that already owns it, and that
 *   control still raises the consent dialog. The palette is a way to reach a
 *   thing, not a second path around the guard rail in front of it.
 * * **every command shows its own shortcut**, because a shortcut nobody is told
 *   about is a shortcut nobody uses — which was true of Ctrl+B and Alt+1…5
 *   until this listed them.
 */

import { findDirectoryUsers, searchAdUsers } from "./api.js";
import { debounce } from "./format.js";

const $ = (id) => document.getElementById(id);
const MIN_QUERY = 2;

let commands = [];
let results = [];
let cursor = 0;
let searchToken = 0;

/** Registered by app.js. Same shape as the action tray's entries. */
export function registerCommands(list) {
  commands = list || [];
}

function navigationItems() {
  return Array.from(document.querySelectorAll("[data-workspace]")).map((tab, index) => ({
    kind: "Go to",
    label: tab.textContent.trim(),
    hint: `Alt+${index + 1}`,
    run: () => tab.click(),
  }));
}

function commandItems() {
  return commands
    .filter((command) => !command.available || command.available())
    .map((command) => ({
      kind: "Command",
      label: command.label,
      hint: command.hint || "",
      run: command.run,
    }));
}

function matches(item, query) {
  return `${item.kind} ${item.label}`.toLowerCase().includes(query);
}

function render() {
  const list = $("palette-results");
  if (!list) return;
  list.innerHTML = "";
  if (!results.length) {
    list.innerHTML = '<li class="palette-empty">No matches</li>';
    return;
  }
  results.forEach((item, index) => {
    const li = document.createElement("li");
    li.className = `palette-item${index === cursor ? " palette-item-active" : ""}`;
    li.id = `palette-item-${index}`;
    li.setAttribute("role", "option");
    li.setAttribute("aria-selected", String(index === cursor));
    li.innerHTML = `<span class="palette-kind"></span><span class="palette-label"></span>`
      + `<span class="palette-hint"></span>`;
    li.querySelector(".palette-kind").textContent = item.kind;
    li.querySelector(".palette-label").textContent = item.label;
    li.querySelector(".palette-hint").textContent = item.hint || "";
    li.addEventListener("click", () => choose(index));
    list.appendChild(li);
  });
  $("palette-input")?.setAttribute("aria-activedescendant", `palette-item-${cursor}`);
  list.querySelector(".palette-item-active")?.scrollIntoView({ block: "nearest" });
}

function collect(query) {
  const q = query.trim().toLowerCase();
  const local = [...navigationItems(), ...commandItems()];
  return q ? local.filter((item) => matches(item, q)) : local;
}

/**
 * Look up people, and merge them in without disturbing what is already there.
 *
 * Late responses are dropped by token rather than by time: typing "mel" then
 * "mell" can land in either order, and the older answer arriving second would
 * otherwise replace the newer one.
 */
const searchPeople = debounce(async (query) => {
  const token = ++searchToken;
  if (query.trim().length < MIN_QUERY) return;
  let found = [];
  try {
    // The snapshot first: it answers in about five milliseconds where the live
    // path opens an LDAPS bind and then asks Graph, on every keystroke. It
    // returns `snapshot: null` rather than pretending when there is nothing
    // stored, and only then is the slow path worth its cost.
    //
    // A server that does not have the endpoint at all lands in the same place:
    // the fast lookup is an optimisation, so failing to reach it has to mean a
    // slower search, never no search.
    let quick = null;
    try {
      quick = await findDirectoryUsers(query.trim());
    } catch {
      quick = null;
    }
    if (quick && quick.snapshot) {
      found = (quick.matches || []).slice(0, 8);
    } else {
      const live = await searchAdUsers(query.trim());
      found = (live.matches || []).slice(0, 8);
    }
  } catch {
    return; // The palette still works as a navigator when AD is unreachable.
  }
  if (token !== searchToken || !isOpen()) return;
  results = [
    ...collect(query),
    ...found.map((user) => ({
      kind: "Account",
      label: user.label || user.display_name || user.sam_account_name || user.user_principal_name || "",
      // Where an account sits is the most useful thing about it after its name:
      // almost every live account is in one of two staging OUs, so two people
      // with the same surname are told apart by this line and nothing else.
      hint: [user.sam_account_name, user.ou].filter(Boolean).join(" · "),
      run: () => {
        window.dispatchEvent(
          new CustomEvent("warden:open-user", {
            detail: { dn: user.distinguished_name || "", cloudId: user.cloud_id || "" },
          }),
        );
      },
    })),
  ];
  cursor = Math.min(cursor, Math.max(results.length - 1, 0));
  render();
}, 250);

function refresh(query) {
  results = collect(query);
  cursor = 0;
  render();
  searchPeople(query);
}

function choose(index) {
  const item = results[index];
  close();
  item?.run?.();
}

export function isOpen() {
  return Boolean($("palette")?.open);
}

export function openPalette() {
  const dialog = $("palette");
  const input = $("palette-input");
  if (!dialog || dialog.open) return;
  input.value = "";
  refresh("");
  dialog.showModal();
  input.focus();
}

export function close() {
  const dialog = $("palette");
  if (dialog?.open) dialog.close();
}

export function initPalette() {
  const dialog = $("palette");
  const input = $("palette-input");
  if (!dialog || !input) return;

  input.addEventListener("input", () => refresh(input.value));

  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!results.length) return;
      cursor = (cursor + (event.key === "ArrowDown" ? 1 : -1) + results.length) % results.length;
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
    const key = event.key.toLowerCase();
    if (!(event.ctrlKey || event.metaKey) || event.altKey || key !== "k") return;
    // Ctrl+K is Chrome's address-bar search; in an app context taking it is the
    // convention operators already expect from every other console.
    event.preventDefault();
    if (isOpen()) close();
    else openPalette();
  });
}
