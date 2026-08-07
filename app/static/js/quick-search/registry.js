/**
 * What quick search can find, and how to add another kind of thing.
 *
 * The palette that came before this resolved three kinds of result — a
 * workspace, a command, a person — and knew about all three by name. Adding a
 * fourth meant editing the search function, the merge, and the renderer, and the
 * people branch had its own race handling inline. That is the shape that makes
 * "we should also be able to look up X" a project rather than an afternoon.
 *
 * So the palette knows nothing about what it can find. It reads this registry,
 * asks whatever is in it, and renders what comes back. **Adding a source of
 * results is adding a file that calls `registerProvider`.**
 *
 * A provider:
 *
 * ```js
 * registerProvider({
 *   id: "people",           // unique; registering the same id twice replaces it
 *   kind: "Account",        // the group heading, and the badge on each row
 *   prefix: "@",            // optional: the sigil that narrows to just this
 *   order: 10,              // where its group sits among the others
 *   minQuery: 2,            // below this many characters it is not asked
 *   emptyQuery: false,      // true to offer results before anything is typed
 *   search: async (query, { signal }) => [item, …],
 *   run: (item) => { … },   // what Enter does
 *   actions: (item) => [ { label, hint, run }, … ],   // optional, phase 3
 * });
 * ```
 *
 * An item is `{ label, hint, detail, data }` — `label` is the line someone
 * reads, `hint` the right-hand column, `detail` an optional second line, and
 * `data` whatever `run` needs. Everything is rendered as text; a provider
 * cannot inject markup, which matters because one of them returns names out of
 * Active Directory.
 *
 * Two optional shapes a provider can reach for:
 *
 * * **`search` may return `{ items, note }`** instead of a bare array. The note
 *   goes in the footer — how old the snapshot behind these results is, or that
 *   they came from the live directory instead. It is where a result set says
 *   something about itself that no single row can.
 * * **an item may set `keepOpen: true`.** Running it leaves the palette open
 *   and re-runs the search, which is what lets a row widen its own result set —
 *   "show the 3 more in excluded OUs" is an item, not a second control.
 *
 * Two rules a provider does not get to bend, inherited from the palette this
 * replaces and just as binding here:
 *
 * * **`run` reaches for the control that owns the action, never the handler
 *   behind it.** A command that changes Active Directory clicks the button, and
 *   that button still raises the consent dialog. Quick search is a way to reach
 *   a thing, not a second path around the guard rail in front of it.
 * * **every entry shows its shortcut**, because a shortcut nobody is told about
 *   is a shortcut nobody uses.
 */

const providers = new Map();

export function registerProvider(provider) {
  if (!provider?.id || typeof provider.search !== "function") {
    throw new Error("a quick-search provider needs an id and a search function");
  }
  providers.set(provider.id, {
    order: 100,
    minQuery: 0,
    emptyQuery: false,
    kind: provider.id,
    prefix: "",
    actions: () => [],
    ...provider,
  });
}

export function clearProviders() {
  providers.clear();
}

/** Registered providers, in the order their groups should appear. */
export function allProviders() {
  return [...providers.values()].sort((a, b) => a.order - b.order || a.id.localeCompare(b.id));
}

/** The sigils that narrow a search, for the scope chips and the Tab cycle. */
export function scopes() {
  return allProviders()
    .filter((provider) => provider.prefix)
    .map((provider) => ({ prefix: provider.prefix, kind: provider.kind, id: provider.id }));
}

/**
 * Split a raw input into the scope it selects and the text to search for.
 *
 * The sigil is part of the query string rather than a separate control on
 * purpose: it survives typing, backspacing over it widens the search again, and
 * a scope can be reached without taking a hand off the keyboard.
 */
export function parseInput(raw) {
  const text = String(raw ?? "");
  for (const scope of scopes()) {
    if (text.startsWith(scope.prefix)) {
      return { prefix: scope.prefix, query: text.slice(scope.prefix.length).trimStart() };
    }
  }
  return { prefix: "", query: text };
}

export function providersFor(prefix) {
  const all = allProviders();
  return prefix ? all.filter((provider) => provider.prefix === prefix) : all;
}

/**
 * Ask every provider in scope, and hand results back as they land.
 *
 * `onResults` is called once per provider rather than once at the end, so the
 * three that answer from memory paint immediately and the one that makes a
 * request fills in behind them. A provider that throws is skipped and the rest
 * still render — quick search stays a navigator when the directory is
 * unreachable.
 *
 * Cancellation is by token, not by time: typing "mel" then "mell" can land in
 * either order, and the older answer arriving second would otherwise replace
 * the newer one.
 *
 * `onResults(provider, items, token, note)`.
 */
export function runSearch(raw, { token, onResults }) {
  const { prefix, query } = parseInput(raw);
  const trimmed = query.trim();

  for (const provider of providersFor(prefix)) {
    if (!trimmed && !provider.emptyQuery) continue;
    if (trimmed && trimmed.length < provider.minQuery) continue;

    let outcome;
    try {
      outcome = provider.search(trimmed, { prefix, token });
    } catch {
      continue;
    }

    const deliver = (result) => {
      // A bare array or `{ items, note }` — the second form only exists so a
      // provider can say something about the set as a whole.
      const items = Array.isArray(result) ? result : result?.items || [];
      const note = Array.isArray(result) ? "" : result?.note || "";
      onResults(provider, items, token, note);
    };

    if (outcome && typeof outcome.then === "function") {
      outcome.then(deliver).catch(() => {});
    } else {
      deliver(outcome);
    }
  }
}
