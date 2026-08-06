# Quick search — Ctrl+Shift+P, and why finding a person is slow today

Status: **plan**. Nothing here is implemented.

The ask: a VS Code-style quick search on **Ctrl+Shift+P**, because looking up a
student is the most frequent thing anyone does in this console, built so that
**further actions can be added to it quickly and effortlessly**. Plus a
suspicion to check — that Find user is not reading the snapshot and instead runs
a fresh lookup every time.

The suspicion is correct, and it is the whole reason the feature feels slow.
That comes first, because a faster keybinding onto a slow lookup is still a slow
lookup.

---

## Part 1 — What happens today when you look someone up

### 1.1 Every keystroke is a live LDAP bind

`Ctrl+K` → `palette.js` debounces 250 ms → `searchAdUsers()` →
`GET /api/ad/users/search` → `UserEditorService.search_users`
(`app/services/user_editor_service.py:49`):

```python
def search_users(self, query, *, limit=25):
    self.reload_config()
    self._editor_enabled()
    with self._ad_client() as client:          # ← a fresh LDAP bind
        ad_matches = client.search_users(query, limit=limit)
    results = [self._attach_proxy_diff(match) for match in ad_matches]
    ...
    graph = self._graph_client(required=False)  # ← and then Microsoft Graph
    for user in graph.search_users(query, limit=limit):
```

Per search, on every debounce tick: a config reload from disk, a TCP connect and
LDAPS bind, a subtree search, a proxy-address diff computed per match, and — if
Graph is configured and AD returned fewer than `limit` — an HTTPS round trip to
Microsoft with its own auth. The snapshot is not consulted at any point.
`grep -n snapshot app/services/user_editor_service.py` finds it used for
*writes* and detail views, never for search.

So the cost of typing "mel" then "mell" then "melli" is three binds, and the
250 ms debounce is doing load-shedding rather than politeness. On a campus
network it is tolerable; off-site over the VPN, or when the DC is busy, it is
the difference between a lookup that feels instant and one you wait out.

### 1.2 The snapshot already holds the answer

`SnapshotService` (`app/services/snapshot_service.py`) keeps exactly what a
search needs — one dated fetch of **both** directories, in memory and on disk:

* `snapshot.ad_users` — a list of `ADUserRecord`, each carrying `dn`, `ou`,
  `sam_account_name`, `user_principal_name`, `mail`, `display_name`,
  `given_name`, `surname`, `extension_attribute3` (the campus ID),
  `extension_attribute9`, `enabled`, `last_logon`, `when_created`;
* `snapshot.cloud_users` — the Entra objects, already indexed by DN and by
  identity (`_cloud_by_dn`, `_cloud_by_identity`);
* `snapshot.captured_at` and `age_seconds`, so anything reading it can say how
  old the answer is.

The Users workspace already reads it — `DirectoryService.list_users`
(`directory_service.py:115`) scans the snapshot, filters, sorts and pages
entirely in memory. Search does not. That is the inconsistency: two screens
answering "who is this person" from two different sources, one of them a live
bind per keystroke.

### 1.3 The rule the snapshot module states, which this plan keeps

From the module docstring, and it is not negotiable:

> **Snapshots are for reading, never for writing.** A two-hour-old snapshot
> saying an account is disabled is not evidence it is still disabled.

So quick search may *find* from the snapshot, and must not let anything be
*done* from the snapshot's copy of a record. Opening a result re-reads the
account live — which is already how it works: results dispatch
`warden:open-user` with a DN, and the user editor fetches
`/api/ad/users/detail` for it (`app.js:1870`). Nothing about this plan changes
that boundary; it only changes where the *list of candidates* comes from.

### 1.4 What Ctrl+K already does, and what it does not

`palette.js` resolves three kinds of thing in one field: navigation (read off
the workspace tabs), commands (registered by `app.js`), and people. It is
already close to what is being asked for. Three things stop it from being it:

* **it is not extensible in the direction that matters.** Adding a new *kind* of
  result means editing `collect()`, `searchPeople()` and `render()` — the
  people branch is hardcoded, with its own token-based race handling inline.
  There is no seam where "look up a job", "look up an OU", "look up a report"
  slots in;
* **people always cost a round trip**, per §1.1;
* **one field, no scoping.** Typing `mel` searches commands and people at once.
  Fine at three sources; noisy at six.

---

## Part 2 — The design

### 2.1 Keybinding, and what each one means

Follow the convention people already have in their fingers from VS Code, rather
than inventing one:

| Keys | Opens | Scope |
| --- | --- | --- |
| **Ctrl+Shift+P** | quick search, **people scope active** | the ask: two keystrokes to a person |
| **Ctrl+K** | quick search, **everything** | what it does today, unchanged |
| **Ctrl+P** | *not bound* | leave it; the browser's print dialog is muscle memory too |

Both open the same component. Ctrl+Shift+P is Ctrl+K with the people scope
pre-selected, which is the entire difference — one palette, one code path, and
nobody has to remember which one can find what.

VS Code's actual mapping is the reverse (Ctrl+Shift+P is commands, Ctrl+P is
files). The ask is explicitly for the frequent lookup on Ctrl+Shift+P, and this
console's frequent lookup is a person. Worth stating in the code comment so the
next reader does not "fix" it.

### 2.2 Scopes, and the prefix grammar

A leading sigil narrows the search, VS Code style, and the scope is also
selectable with Tab:

| Prefix | Scope | Backed by |
| --- | --- | --- |
| *(none)* | everything, grouped by kind | all providers |
| `@` | people | the snapshot index (§2.4) |
| `>` | commands | the existing command registry |
| `#` | jobs | job history |
| `/` | navigation | the workspace tabs |

Ctrl+Shift+P opens with `@` already in the field. Backspacing over it widens the
search, which is how someone discovers the other scopes without being told.

### 2.3 The provider registry — the part the ask is really about

"Designed so further actions can always be implemented very quickly" means one
thing concretely: **adding a source of results must be adding a file, not
editing the palette.** So the palette owns no knowledge of what it can find.

```js
// app/static/js/quick-search/registry.js
registerProvider({
  id: "people",
  kind: "Account",          // the group heading and the badge on each row
  prefix: "@",
  order: 10,
  minQuery: 2,              // below this the provider is not asked
  // Synchronous providers return an array. Async ones return a promise; the
  // palette renders whatever has arrived and fills the rest in as it lands,
  // so a slow provider never blocks a fast one.
  search: (query, { signal }) => [...],
  // What Enter does. Never the handler behind a control — always the control,
  // so a destructive action still meets the consent dialog (palette.js's
  // existing rule, which this inherits and must keep).
  run: (item) => { ... },
  // Optional: the actions offered on a result without leaving the palette,
  // reached with → or Ctrl+Enter. This is the extension point that makes
  // "and then do X to them" cheap.
  actions: (item) => [
    { label: "Open in user editor", hint: "Enter", run: ... },
    { label: "Copy UPN",            hint: "Ctrl+C", run: ... },
    { label: "Open in Jobs",        hint: "",       run: ... },
  ],
});
```

The palette's own job shrinks to: read the query, pick the providers by prefix,
fan out, merge by `order` then score, render, and route the keys. Every existing
behaviour becomes a provider — navigation, commands, and people are three files
that register themselves, and the palette stops mentioning any of them by name.

Two rules carried over from `palette.js` verbatim, because they are the reason
that file is safe:

* **the palette never performs a destructive action itself** — a provider's
  `run` clicks the control that owns the action, so the consent dialog still
  fires;
* **every entry shows its shortcut**, because a shortcut nobody is told about is
  a shortcut nobody uses.

A third, new, because the result set is about to include real people:

* **a result row is a name, not a record.** It shows what identifies a person
  and nothing that would tempt someone to act on stale data — no enabled/
  disabled pill, no last-logon age. Those come from the live read after opening.

### 2.4 The people provider, and the index behind it

**New endpoint:** `GET /api/directory/find?q=…&limit=…`

```json
{
  "matches": [ { "display_name": "...", "sam_account_name": "...",
                 "user_principal_name": "...", "mail": "...",
                 "extension_attribute3": "...", "distinguished_name": "...",
                 "ou": "...", "source": "snapshot" } ],
  "snapshot": { "captured_at": "...", "age_seconds": 812 },
  "truncated": false
}
```

* **Server-side**, a new `DirectoryService.find_users(query, limit)` searching
  `snapshot.ad_users` in memory. No LDAP, no Graph, no config reload per
  keystroke. On a 6,000-account directory this is a scan of 6,000 records over
  five fields — well under a millisecond, so no index structure is needed at
  first. If it ever matters, the place to add one is `_rebuild_indexes`, which
  already exists for exactly this purpose.
* **No snapshot?** Return `matches: []` with `"snapshot": null` and let the
  palette offer *"No snapshot — search the directory live"* as a result row that
  runs the existing `/api/ad/users/search`. That keeps the current behaviour
  reachable, makes the cost explicit, and is a better answer than silently doing
  the slow thing.
* **A stale snapshot** is not an error. The palette shows its age in the footer
  (`Snapshot 14m old · R to refresh`), the same phrasing the Users workspace
  uses. Someone hired this morning will not be in a snapshot from last night —
  the live-search row covers that, and the age is what tells you to use it.

**Matching**, in the order results should rank:

1. exact `extension_attribute3` (campus ID) — typing `V00195688` should produce
   one row, not a prefix scan;
2. exact `sam_account_name`, `user_principal_name`, or `mail`;
3. prefix match on `surname`, `given_name`, `display_name`, `sam_account_name`;
4. substring anywhere in those, plus the local part of `mail`;
5. a two-token query (`mel ell`) matching given name and surname in either
   order — "smith john" should find John Smith.

Case-folded and accent-folded once when the snapshot is loaded, cached beside
it, so matching never re-normalises 6,000 records per keystroke.

**Cloud-only accounts** live in `snapshot.cloud_users` and should be searched
too, marked as such, since an account that exists only in Entra is exactly the
kind of thing someone is hunting when a lookup surprises them.

### 2.5 Interface

A `<dialog>`, same chrome as the command palette and the consent layer.

* one input, the scope prefix shown as a chip rather than raw text once typed;
* results grouped by kind with a heading per group, capped per group (eight
  people, five commands) so one noisy provider cannot crowd the rest out;
* each row: kind badge, primary label, secondary line (UPN and campus ID for a
  person), shortcut hint on the right;
* `↑`/`↓` move, `Enter` runs the default action, `→` or `Ctrl+Enter` opens the
  row's action list, `Esc` closes, `Tab` cycles scopes;
* footer: snapshot age and the hint for the action list;
* **no results** is a state with an offer in it, not a dead end — the live-search
  row, or "Refresh snapshot", depending on why.

### 2.6 Retiring the old palette

`palette.js` becomes the people/navigation/command providers plus a thin shim,
and `Ctrl+K` opens the new component. Doing it in one change rather than running
two palettes side by side matters: two search fields with different capabilities
on adjacent shortcuts is worse than either alone.

---

## Part 3 — Sequencing

| Phase | Work | Independent value |
| --- | --- | --- |
| **1** | `find_users` on `DirectoryService` + `GET /api/directory/find`, snapshot-backed, with the ranking of §2.4 and the folded-key cache | Yes — the existing Ctrl+K people search can point at it and get faster with no UI change |
| **2** | The provider registry and the new palette component; port navigation, commands and people onto it; bind Ctrl+Shift+P and Ctrl+K | The ask |
| **3** | Per-result actions (`→`), the jobs provider, live-search fallback row, snapshot-age footer | Where "further actions, effortlessly" gets proven — if adding the jobs provider is not a single small file, phase 2 got the seam wrong |

Phase 1 is worth doing on its own even if the palette work slips: it is the part
that makes looking someone up fast, and it is a bug fix as much as a feature —
two screens in the same console currently answer the same question from two
different sources.

## Part 4 — Tests

* **Python**, `test_directory_find.py`: ranking (campus ID beats prefix beats
  substring), two-token names in both orders, accent folding, the empty-snapshot
  response shape, and — the one that matters — **that no LDAP client is
  constructed**, asserted with a fake that raises if it is bound.
* **Browser**, `test_quick_search_browser.py`: Ctrl+Shift+P opens with the
  people scope; typing filters; `↑`/`↓`/`Enter` reach the right row; Enter on a
  person dispatches `warden:open-user` with the DN; a provider registered in the
  test appears in results without touching the palette's own source — that last
  one is the extensibility claim, and it should be a test rather than a promise.

## Part 5 — Open questions

* **Does the snapshot exist often enough?** If most operators never refresh it,
  quick search is empty most of the time and this plan's premise is wrong. Worth
  checking `data/snapshots/` on the live install before building phase 1. If it
  is usually absent, the fix is upstream — refresh on first use, or on a
  schedule — and quick search should wait for it.
* **Should quick search refresh the snapshot itself** when it is older than some
  threshold? It would make the feature self-sufficient, and it would also mean a
  keystroke can trigger a full two-directory fetch. Leaning no: offer the
  refresh, do not perform it.
* **Ctrl+Shift+P is taken by Firefox** (private window). Chromium and Edge are
  free. Given the console is used in Edge and Chrome this is acceptable, but the
  binding should be listed in the palette itself so a Firefox user can discover
  Ctrl+K instead.
