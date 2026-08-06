/**
 * The workspaces, read off the tabs themselves.
 *
 * A workspace added to the markup is reachable from quick search without
 * anyone touching this file — which is why it reads the DOM rather than
 * carrying its own list.
 */

import { registerProvider } from "../registry.js";

function tabs() {
  return Array.from(document.querySelectorAll("[data-workspace]"));
}

function matches(label, query) {
  return !query || label.toLowerCase().includes(query.toLowerCase());
}

registerProvider({
  id: "navigation",
  kind: "Go to",
  prefix: "/",
  order: 10,
  // Worth offering before anything is typed: with an empty box, "where can I
  // go" is the most likely question.
  emptyQuery: true,
  search: (query) =>
    tabs()
      .map((tab, index) => ({
        label: tab.textContent.trim(),
        hint: `Alt+${index + 1}`,
        data: { index },
      }))
      .filter((item) => matches(item.label, query)),
  run: (item) => tabs()[item.data.index]?.click(),
});
