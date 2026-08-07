# Quick search — Ctrl+Shift+P, and why finding a person is slow today

Status: **shipped** — all three phases.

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
  keystroke. Measured on a real snapshot (§2.7): **~5 ms** per query over 12,659
  records and seven fields, against a fresh LDAPS bind for the same answer
  today. No tree or trigram index is needed — but the **case- and accent-folded
  key cache is not optional**: without it the same scan is ~39 ms, eight times
  worse, because it re-normalises every field of every record on every
  keystroke. Build it once when the snapshot is loaded (~47 ms) and hang it off
  `_rebuild_indexes`, which exists for exactly this.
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

1. exact `extension_attribute3` (campus ID), in either format, compared on
   digits — typing `V00195688` or the bare nine-digit form should produce the
   row it identifies, not a prefix scan;
2. exact `sam_account_name`, `user_principal_name`, or `mail`;
3. prefix match on `surname`, `given_name`, `display_name`, `sam_account_name`;
4. substring anywhere in those, plus the local part of `mail`;
5. a two-token query (`mel ell`) matching given name and surname in either
   order — "smith john" should find John Smith.

**The campus ID needs its own matching rule, and it is not the obvious one.**
Three facts from the snapshot, each of which breaks a naive approach:

* **There are two ID formats.** 9,815 IDs (81%) are **all digits**, nine of them;
  2,192 (18%) are a `V` followed by eight digits. A rule written for one format
  misses four accounts in five, or one in five. Normalise by stripping a leading
  `V` and compare digits — the two spaces do not collide (no V-form ID has the
  same digits as an existing all-numeric one), so this is safe both ways: typing
  the digits finds the `V` account, typing `V…` finds the numeric one. A further
  119 IDs are neither — 45 of shape `123456789@XX`, the rest `VENDOR:`/
  `SERVICE:` prefixed, matching the `vendor_ext3_prefixes` the non-person
  classifier already knows about. Match those literally.
* **A prefix match is nearly useless, because the prefix is a year.** The numeric
  IDs cluster on `202…` (7,728 of them), then `201…` and `200…`, so the leading
  digits carry almost no information:

  | Query width | First N digits | Last N digits |
  | --- | --- | --- |
  | 3 | 866 accounts on average, worst 7,728 | 11 on average, worst 24 |
  | 4 | **205** on average, worst 2,007 | **1.9** on average, worst 13 |
  | 5 | 148 on average | 1.4 on average |
  | 6 | 31 on average | 1.0 on average |

  **The last four digits are about a hundred times more selective than the first
  four.** So the ID rule is *exact, then suffix* — prefix only once the query is
  seven digits or longer, where it finally averages 6 accounts. Under four
  digits a numeric query is not an ID lookup at all; it falls through to names
  and mail.
* **Never substring.** `v001` substring-matches 2,193 accounts (1,647 even after
  the OU filter of §2.6) — that is the entire `V`-prefixed population. Rule 4
  covers names and mail; it must not cover `extension_attribute3`.

**An exact ID can legitimately match more than one account.** Eight IDs in this
snapshot are held by two accounts each. The result list must not assume
uniqueness or auto-open a lone hit without showing it — and since `DUPLICATE_ID`
is a status this console already reports, surfacing the collision is the useful
behaviour rather than an inconvenience to design around.

**Two-token matching is load-bearing, not a nicety.** In the measured snapshot
the most common surname is shared by **247 accounts**, and **1,396 of 4,107
distinct surnames** belong to more than one person. A surname alone will
routinely fail to identify anyone, which is also why the secondary line on a
result row (UPN and campus ID) is part of the design rather than decoration.

Case-folded and accent-folded once when the snapshot is loaded, cached beside
it, so matching never re-normalises 6,000 records per keystroke.

**Cloud-only accounts** live in `snapshot.cloud_users` and should be searched
too, marked as such, since an account that exists only in Entra is exactly the
kind of thing someone is hunting when a lookup surprises them. This is not an
edge case: **2,328 of 7,042** cloud objects in the measured snapshot have no
matching AD account.

**The primary label cannot be `display_name`.** It is populated on only **69.9%**
of AD records — 3,809 accounts have none, and 3,804 of those do have
`given_name`/`surname`. So the label falls back
`display_name` → `given_name surname` → `sam_account_name`, or a third of
results render blank.

### 2.5 Measured against a real snapshot

Everything above is calibrated against `latest.json` from an actual install,
captured 2026-08-06, ~1 h old when measured, both sources reporting `ok`.

| | |
| --- | --- |
| AD accounts | 12,659 |
| Entra objects | 7,042 (2,328 with no AD match) |
| On disk | 13 MB |
| Naive scan, 7 folded fields | **~5 ms** per query |
| Same scan without the folded cache | ~39 ms |
| Building the folded cache | ~47 ms, once per snapshot |

Field coverage, which is what the ranking and the result row have to survive:

| Field | Populated |
| --- | --- |
| `sam_account_name` | 100% |
| `user_principal_name` | 99.9% |
| `given_name` / `surname` | 99.6% / 99.5% |
| `mail` | 97.1% |
| `extension_attribute3` (campus ID) | 95.8% — in two formats, see below |
| `display_name` | **69.9%** |
| `extension_attribute9` | 26.1% |

Note this is the **live campus directory**, not a lab — see the caveat below.

That answers the open question this plan opened with — snapshots do get taken,
and a fresh one was sitting there. It also moved four things:
the perf claim (§2.4, I had guessed sub-millisecond and it is five), the folded
cache from "nice" to required, the campus-ID matching rule, and the
`display_name` fallback.

**This is production.** 12,517 of the 12,659 accounts sit in `DISABLED`,
`DirsyncTesting OU` or `TEMP`, leaving 142 in the named staff and student OUs —
which reads like a test forest and is not one. Cleaning that up is part of what
this console is for, so quick search has to work well *in* that state rather
than assume it away. Two consequences, both in §2.6.

### 2.6 Which accounts are searchable at all

The single biggest decision, and the measured snapshot is what makes it obvious.
**63% of AD accounts (7,945 of 12,659) are disabled**, and almost all of them are
in one place: `OU=DISABLED` holds 7,943, which is the only entry in this
install's `ad_audit.exclude_ous`.

So the people provider **applies `ad_audit.exclude_ous` by default**, exactly as
browse does — not a new judgement, the existing one, applied consistently. That
takes `smith` from **203 hits to 73**, `joh` from 315 to 143.

Two consequences to build in:

* a result footer saying `N more in excluded OUs` with a way to include them,
  because "the account I want is in DISABLED" is a real and frequent case —
  re-enabling someone starts by finding them;
* the toggle is per-search and not sticky, so nobody ends up permanently
  searching a directory that is two-thirds tombstones without remembering why.

**Do not extend the filter beyond what is configured.** The next two OUs by size
are `DirsyncTesting OU` (3,113) and `TEMP` (1,461) — together **97% of the 4,716
accounts that survive the DISABLED filter**. They look like staging debris and
they are real production accounts; excluding them would hide most of the
directory from search, and finding an account parked in `TEMP` is exactly the
kind of thing this console exists to help with. The config file decides what is
out of scope, and one line in `config.yaml` remains the way to change that.

**Show each result's OU on the row.** This is the design point the real data
argues for hardest: when 97% of live accounts are in two staging OUs, *where an
account is* is the most informative thing about it after its name. Two people
named Smith, one in `MVSU Active Employees` and one in `TEMP`, are not
ambiguous at all once the row says so.

**Ranking on `enabled` would buy nothing anyway.** Of the 4,716 accounts outside
`OU=DISABLED`, **4,712 are enabled** — the OU and the flag agree to within four
accounts, so the filter already does that work. Which is convenient, because the
provider must not rank on it regardless: the OU filter is a config-driven
scoping rule, while enabled/disabled is a *fact about the account right now*,
and the snapshot is not evidence of it (§1.3). Scope by OU, re-read on open, and
let the user editor be the thing that says what state an account is in.

### 2.7 Interface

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

### 2.8 Retiring the old palette

`palette.js` becomes the people/navigation/command providers plus a thin shim,
and `Ctrl+K` opens the new component. Doing it in one change rather than running
two palettes side by side matters: two search fields with different capabilities
on adjacent shortcuts is worse than either alone.

---

## Part 3 — Sequencing

| Phase | Work | Independent value |
| --- | --- | --- |
| **1** ✅ | `find_users` on `DirectoryService` + `GET /api/directory/find`, snapshot-backed, with the ranking of §2.4 and the folded-key cache | Shipped. Ctrl+K points at it; a lookup went from an LDAPS bind plus a Graph call to ~5 ms |
| **2** ✅ | The provider registry and the new palette component; port navigation, commands and people onto it; bind Ctrl+Shift+P and Ctrl+K | Shipped. Ctrl+Shift+P goes straight to people; adding a kind of result is a file |
| **3** ✅ | Per-result actions (`→`), the jobs provider, live-search fallback row, snapshot-age footer | Shipped. The jobs provider is one file and touched nothing else, which is the seam holding |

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

* ~~**Does the snapshot exist often enough?**~~ **Answered — yes.** See §2.5.
* **Should quick search refresh the snapshot itself** when it is older than some
  threshold? It would make the feature self-sufficient, and it would also mean a
  keystroke can trigger a full two-directory fetch. Leaning no: offer the
  refresh, do not perform it.
* **Ctrl+Shift+P is taken by Firefox** (private window). Chromium and Edge are
  free. Given the console is used in Edge and Chrome this is acceptable, but the
  binding should be listed in the palette itself so a Firefox user can discover
  Ctrl+K instead.

---

## What Phase 1 actually shipped

`app/transform/people_search.py` (matching and ranking, pure functions),
`DirectorySnapshot.search_index()` (the folded cache), `DirectoryService.find_users`,
and `GET /api/directory/find` under the same `USER_VIEW` permission as the live
lookup — the same capability, a different cost. `palette.js` asks it first and
falls back to the live search when there is no snapshot **or when the endpoint
cannot be reached at all**, because a faster lookup that is unavailable has to
mean a slower search, never no search.

Measured end to end against the production snapshot, 12,659 AD accounts and
7,042 Entra objects:

| | |
| --- | --- |
| A typical lookup (`smith`, `mel`, `4331`) | **~5 ms** |
| Two-token (`john smith`) | ~12 ms |
| Worst realistic case (a single letter, 6,220 matches) | ~47 ms |
| Building the folded index | ~280 ms, once per snapshot |
| What it replaced | a config parse, an LDAPS bind, a subtree search, and a Graph call — per keystroke |

### Two things the plan did not predict

**The folded index costs 280 ms to build, not the ~47 ms estimated in §2.4.**
The estimate was for folding seven fields into tuples; the real index carries
14,987 accounts as structured records, including the cloud-only ones. It is
still built once per snapshot and dropped on any mutation, so the first search
after a refresh pays it and nothing else does — but it is a 280 ms first
keystroke, and worth knowing before someone tries to make it eager.

**The config reload was the whole cost, not the search.** The first working
version answered in 89 ms, and 86 of those were `reload_config()` parsing
`config.yaml` twice — once for the directory service, once for the snapshot
service — at ~43 ms a parse. That is the same "config reload from disk" this
document criticises in §1.1, reproduced faithfully in its replacement. The fix
is in `app/services/base.py`: the parse is cached against the file's
`(mtime_ns, size)`, so the "always current" contract holds and an unchanged file
is not re-parsed. Every read path in the app got faster, not just this one.

### Deliberately not built

* **No refresh.** A keystroke must never trigger a two-directory fetch. No
  snapshot means `snapshot: null` and an empty list; whether to search live or
  take a snapshot is the operator's call.
* **No account state in a row.** Rows carry identity and location — `label`,
  `sam_account_name`, `user_principal_name`, `mail`, `extension_attribute3`,
  `distinguished_name`, `ou`, `source`, and `matched_on`. No `enabled`, no
  `last_logon`. A snapshot is a dated observation, and what an account *is* now
  comes from the live read that opening it already performs.
* **No new permission.** Finding one person by name or ID is the capability
  `USER_VIEW` already covers. Reading a snapshot instead of the directory
  changes the cost, not who should be allowed to ask.

---

## What Phase 2 actually shipped

`quick-search/registry.js` (providers, scopes, fan-out), `quick-search/palette.js`
(the dialog, the keys, the rendering — and no knowledge of what can be found),
and three providers under `quick-search/providers/`: navigation reads the
workspace tabs, commands wraps the existing registry, people calls
`/api/directory/find`. `palette.js` is now a shim that imports the three and
re-exports the component, so `app.js` did not change.

Ctrl+Shift+P opens with the people scope; Ctrl+K opens everything; `/`, `>` and
`@` narrow, and Tab cycles. Results are grouped by kind with a heading each, so
one talkative provider cannot look like the answer, and a person's row carries
the UPN and the OU on a second line — with two accounts named "Maria Elliott" in
the list, that line is the only thing telling them apart.

### Three things worth recording

**The extensibility claim is a test, not a comment.**
`test_a_provider_registered_from_outside_appears` registers a provider at
runtime, from the test, touching nothing in the palette — then expects it to be
searchable, scoped, grouped, advertised in the footer, and runnable. It failed
the first time for a real reason: the footer was rendered once at startup, so a
provider added later worked but never said so. It reads the registry on every
open now. If that test ever needs a change inside the palette to keep passing,
the seam has stopped being a seam.

**`test_frontend_wiring.py` could not see any of this.** It globbed the top
level of `js/` and understood `export function` but not `export { … } from`, so
a directory of new modules was unchecked and the shim looked like a module that
exported nothing. It now walks subdirectories, resolves relative imports, and
reads re-exports — which is how it should have been before there was anything
for it to miss.

**Results arrive per provider, not all at once.** Navigation and commands answer
from memory and paint immediately; people arrive behind them when the request
lands. A provider that throws is skipped and the rest still render, so quick
search stays a navigator when the directory is unreachable.

### Still Phase 3

Per-result actions (`→` for "copy UPN", "open in Jobs"), the jobs provider, the
snapshot-age footer, and the "search live instead" row when no snapshot exists.
The registry already carries an `actions` hook for the first of those.

---

## What Phase 3 actually shipped

**Per-result actions.** `→` (or Ctrl+Enter) opens the focused row's actions in
place of the results; `←` and Escape back out with the query intact. A person
offers open-in-editor and copy for the UPN, the account name and the campus ID.
Two additions to the provider contract carry it: `search` may return
`{ items, note }`, and an item may set `keepOpen`.

**The jobs provider** searches run history on `#`, matching what someone
actually remembers about a job — its type, the file it ran against, the day —
and its id, because that is what a colleague's message contains. It is **one
file that touched nothing else**, which was the whole point of Phase 2. It
caches the index per palette session: job history changes when a job runs, not
between keystrokes.

**The footer says what a result set cannot.** `snapshot 15m old`, or
`live directory — no snapshot` when the fast path was unavailable. A person
hired this morning is not in last night's snapshot, and without the age that
reads as "no such account" rather than "refresh".

**Accounts in excluded OUs are offered, not hidden** — a trailing row,
`Show 3 more in excluded OUs`, which widens the search in place rather than
closing the palette. Per search and reset on every open, so nobody ends up
permanently searching a directory that is two-thirds tombstones.

### Deviating from §2.4 on the no-snapshot case

The plan wanted an explicit "search the directory live" row rather than an
automatic fallback, to make the cost visible. Phase 2 shipped the automatic
fallback, and this phase kept it: an extra keystroke on *every* lookup, for as
long as no snapshot exists, is a worse trade than a footer that names the cost.
The note does the work the row was meant to do.

### Two things the browser found

**Escape was being eaten by the search field.** `type="search"` clears on
Escape before anything else sees it, so dismissing a palette someone had typed
into took two presses, and backing out of the action list left the results
showing a query the field no longer held. Escape now means one thing — back out
one level — and the query is remembered rather than read back off an input the
browser is allowed to empty.

**A test hard-coded the number of scopes.** `test_tab_cycles_the_scopes` walked
four Tab presses and expected to be home; adding the jobs provider made that
five. It reads the count from the registry now, so the next provider joins the
cycle without a test failing for the wrong reason.
