/**
 * The commands the action tray already offers, in the same shape it uses.
 *
 * `app.js` registers them; this provider only filters and reports. The rule
 * they inherit is the important part: a command **clicks the control that owns
 * the action**, so a destructive one still meets the consent dialog. Quick
 * search must never become a second path around that.
 */

import { registerProvider } from "../registry.js";

let commands = [];

/** Registered by app.js. Same shape as the action tray's entries. */
export function registerCommands(list) {
  commands = list || [];
}

registerProvider({
  id: "commands",
  kind: "Command",
  prefix: ">",
  order: 20,
  emptyQuery: true,
  search: (query) =>
    commands
      .filter((command) => !command.available || command.available())
      .filter((command) => !query || command.label.toLowerCase().includes(query.toLowerCase()))
      .map((command) => ({
        label: command.label,
        // Every entry shows its shortcut: a shortcut nobody is told about is a
        // shortcut nobody uses, which was true of Ctrl+B and Alt+1…5 until the
        // palette listed them.
        hint: command.hint || "",
        data: { run: command.run },
      })),
  run: (item) => item.data.run?.(),
});
