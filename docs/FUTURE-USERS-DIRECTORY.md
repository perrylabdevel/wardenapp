# Users directory — browse-and-filter grid, and folding Find into Users

> **Phases 1–2 implemented** (2026-07). Operator guide: **Users → Directory**. Phase 3 below is
> design only.

**Status:** Phase 1 implemented (cached directory list, filter toolbar, sortable/paged grid,
row → detail). Phase 2 implemented except the master–detail relayout (deep links, recently
viewed, unsaved-change guard). Phase 3 designed, not built.
**Related:** `app/services/directory_service.py`, `app/api/routes.py`,
`app/static/js/directory.js`, `app/static/js/grid.js`,
[USER-EDITOR.md](USER-EDITOR.md), [FUTURE-NAME-LOOKUP.md](FUTURE-NAME-LOOKUP.md),
[FUTURE-JOBS-DASHBOARD.md](FUTURE-JOBS-DASHBOARD.md)

## Problem

The Users workspace starts from an empty search box, and `ADClient.search_users` matches
`extensionAttribute3`, `sAMAccountName`, `mail`, and `userPrincipalName` **exactly** — only
`displayName` and `cn` get wildcards. Typing a partial student ID returns nothing, which reads
as *"no such user"* rather than *"type the whole ID."* An operator who does not already know the
exact spelling of an identifier has no way in.

There is also no way to answer directory-shaped questions at all — *which accounts in the student
OU have no mail?*, *who was created last week?*, *which enabled accounts have never signed in?* —
short of running a full AD audit and reading a findings table built for a different purpose.

Meanwhile the **Find** workspace (name lookup) is a second, separate answer to the same underlying
question — *which AD account is this person?* — reached from a different sidebar tab, with its own
results table and its own filters.

### Why this is cheap to build

The expensive parts already exist and are used by other features:

| Piece | Where | What it provides |
|-------|-------|------------------|
| Full directory scan | `ADClient.scan_users()` | Paged LDAP sweep of every person account |
| `USER_SCAN_ATTRS` | `ADClient` | displayName, SAM, UPN, mail, ext1/3/9, `lastLogonTimestamp`, `userAccountControl`, `whenCreated` |
| TTL scan cache | `AdAuditService._scan_users_cached` | Process-wide, keyed by (base DN, exclude-machine-accounts), `ad_audit.scan_cache_seconds` (default 600) |
| Non-person classifier | `app/transform/person_classify.py` | Service-account detection, already config-driven |
| Grid behaviors | `app/static/js/jobs.js` | Sort, filter, page, select, copy TSV, export CSV, column drag-reorder and resize |

Name lookup already borrows the same cache through `_fresh_cached_scan`. A directory view is
mostly assembly: one endpoint over the cached scan, plus the Jobs grid pointed at it.

## Goals

1. **Browse before searching.** Land in the Users workspace on a grid of real accounts, not an
   empty box.
2. **Filter, don't guess.** Enabled/disabled, student/staff, OU, stale sign-in, created-since,
   missing mail or ID — all from attributes the scan already returns.
3. **Reuse the scan cache**, so opening Directory warms the cache for audits and name lookup and
   vice versa, rather than adding a third independent sweep of the directory.
4. **Row → detail.** Clicking a row loads the existing user detail card. Browse becomes the entry
   point to every action the Users workspace already has.
5. **Generalize the grid** so Directory and Jobs share one implementation of column
   order/width persistence, drag-reorder, and resize.

## Non-goals (Phase 1)

- Writing anything. Directory is strictly read-only; every mutation stays in the detail card
  behind its existing dry-run and confirmation gates.
- Bulk actions from the grid (selecting N rows and healing all of them). Designed in Phase 3.
- Cloud-only Entra accounts. The scan is LDAP; cloud-only accounts remain reachable through
  search, which already falls back to Graph.
- Replacing the AD Audit workspace. Directory answers *"show me accounts"*; audit answers
  *"show me problems"* and writes a job.
- Virtualization. Server-side paging keeps the DOM small, the same call Jobs made.

---

## Phase 1 — the Directory grid (implemented)

### User experience

**Users** gains a third mode button, and it is the default landing mode:

```
[ Directory ]  [ Find user ]  [ + Create user ]
```

```
Search…            Status ▾   Type ▾   OU ▾   Stale ▾   Missing ▾   ☐ Include service accounts
                                        Scanned 4 min ago · [ Refresh ]   [ Export CSV ]
```

| Display name | SAM | Mail / UPN | ID (ext3) | Type | OU | Enabled | Last sign-in | Created |
|---|---|---|---|---|---|---|---|---|
| Teresa Jones | tjones | teresa.jones@mvsu.edu | 201247742 | Student | Students / Undergrad | Yes | 3 d | 2024-08-19 |

- Columns sort, reorder by drag, and resize; the layout persists per grid in `localStorage`.
- Clicking a row opens that account in the detail card — the same card search produces.
- The result count and an explicit truncation notice are always visible, so a capped result set
  never reads as "that's all there is."

### Backend

`GET /api/ad/users/directory`

| Parameter | Meaning |
|-----------|---------|
| `q` | Substring over display name, SAM, mail, UPN, ext3 |
| `status` | `all` \| `enabled` \| `disabled` |
| `user_type` | `all` \| `student` \| `staff` \| `other` (from `extensionAttribute1`) |
| `ou` | DN suffix match |
| `stale_days` | Accounts whose last sign-in is older than N days, or never |
| `missing` | `mail` \| `id` — accounts lacking that attribute |
| `include_non_person` | Default `false`; when false, `person_classify` removes service accounts |
| `include_excluded_ous` | Default `false`; when false, `ad_audit.exclude_ous` applies (see below) |
| `sort`, `order` | Column key and `asc`/`desc` |
| `offset`, `limit` | Paging; `limit` capped at 500 |
| `refresh` | Bypass the TTL cache and re-scan |

Response carries the page plus the cache state the toolbar renders:

```json
{
  "rows": [...],
  "total": 1841,
  "scanned_total": 17420,
  "offset": 0,
  "limit": 100,
  "cached": true,
  "cache_age_seconds": 243,
  "search_base": "DC=mvsu,DC=edu",
  "non_person_excluded": 96,
  "excluded_ou_count": 312,
  "facets": { "ou": [...], "user_type": [...] },
  "ou_dns": { "MVSU Students / process": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu" }
}
```

`ou_dns` maps the readable OU label the grid shows back to a filterable DN, so the OU dropdown can
send a real subtree filter rather than a display string.

`DirectoryService` (`app/services/directory_service.py`) composes `AdAuditService` for the cached
scan rather than duplicating the cache, filters and sorts in Python over the cached
`list[ADUserRecord]`, and returns one page. Filtering in memory over an already-warm scan costs
milliseconds; the round trip is what a local operator perceives as instant.

**Excluded OUs are honored.** `ad_audit.exclude_ous` already removes OUs an operator should not
be browsing; Directory applies the same filter so the two views cannot disagree.

### Permissions

Browsing the whole directory exposes far more PII than looking up one person, so it gets its own
permission rather than riding on `USER_VIEW`:

| Permission | Route | Roles |
|------------|-------|-------|
| `user.browse` | `GET /api/ad/users/directory` | Reader, Operator, Admin |

It is granted to Reader by default — the same tier that can already search and read user detail —
but it is separable, so a deployment that wants lookup-only access can drop it from the Reader
override in `config.yaml` without also breaking single-user search.

### Shared grid module

`app/static/js/grid.js` holds what Jobs and Directory both need:

- `loadColPrefs` / `saveColPrefs` / `applySavedColumnOrder` / `savedColumnWidth`
- `wireColumnDrag` / `wireColumnResize`
- `cellText`

Callers pass the full `localStorage` key rather than a bare name, so Jobs keeps emitting
`jobs.cols.v1.<run_type>` — the exact key it used before the extraction — and **column layouts
operators already saved keep working**. Directory passes `directory.cols.v1`. Jobs is refactored
onto the shared module in the same change with no behavior change.

The grid CSS moved with it: the shared rules are now `.data-sheet` / `.grid-col-*` /
`.grid-row-selected` instead of `.jobs-sheet` / `.jobs-col-*`, since a directory table carrying
`jobs-` class names is exactly the kind of thing that misleads the next reader.

---

## Phase 2 — deep links, history, and the unsaved-change guard (implemented)

The Users workspace had no URL state: an account could not be linked to, and a refresh lost your
place. With a grid in front, the row already knows the DN.

**Deep links.** `?workspace=users&dn=<dn>` (or `&cloud_id=` for cloud-only) opens straight to that
account's detail card. The URL is rewritten with `history.replaceState` whenever an account loads,
so the address bar always names what is on screen, and **Copy link** in the detail card puts it on
the clipboard. `?workspace=` alone works for every workspace — `users` is accepted as the friendly
spelling of the internal `user-editor` id, since that is what a shared link should read. Unknown
values fall back to the import workspace rather than erroring.

**Recently viewed.** The last 8 accounts, per browser, as a chip strip above the mode buttons.
Clicking one reloads it. Mirrors the Jobs sidebar history.

**Unsaved-change guard.** `user-editor.js` now baselines the edit form on every load and compares
against it. Navigation that would discard typed edits — switching modes, clicking a directory row,
picking a search match, running a new search, or leaving the page — prompts first. Two details
that matter:

- **Confirming actually discards.** The form is reverted to the loaded account's values. Leaving
  the typed values in place would keep the form dirty and re-prompt on every later navigation.
- **Reloads after a live mutation re-baseline.** `populateForm` sets the baseline, so the reload
  that follows an applied edit is not mistaken for unsaved work.

The create form is guarded separately, since a half-filled create form is worth the same warning.

### Still open from this phase

The **master–detail relayout** is not built:

```
Users
├─ left:  Directory grid + filters   ← default landing; search box filters the same grid
└─ right: detail card (edit / heal / rename / cloud / auth phone / create)
```

The Users workspace is a vertical stack of sections, and the detail card lays its own fields out
`lg:grid-cols-2`. Halving its width makes that inner grid cramped, so a true two-column split
means redesigning the detail card as well — a much larger, mostly cosmetic change than the three
functional items above, and one worth doing on its own rather than bundled with them.

What the layout was meant to fix — scrolling past a tall grid to reach the detail card — is
partly addressed already: the grid is capped at 58vh and switching to Find hides it. Collapsing
the Directory panel when an account loads would close most of the remaining gap at a fraction of
the risk, and is the cheaper next step if the two-column layout is not wanted for its own sake.

## Phase 3 — fold Find into Users (designed)

A single search and a pasted list of 40 names are the same operation at n=1 and n=40. Merging
them removes a top-level tab and, more usefully, gives the name-lookup deferral a home: ROADMAP
records that `NEEDS_REVIEW` rows are view-only with no operator candidate-pick. Merged, an
ambiguous row clicks through to a candidate picker and then the detail card — the disambiguation
UI becomes the thing already built.

**Paste list becomes a sheet over the Directory grid**, not a fourth mode button. Four modes on
that row is where this gets muddy; master–detail keeps one mental model — *pick a person, act on
them* — and batch results become a filtered state of the same grid.

Two constraints this must respect:

- **Do not bury the batch output.** Name lookup is not only a resolver: it writes an audit job
  with report links and a "Copy for email" summary that operators send back to a requester. Those
  stay on the grid toolbar when the grid is showing lookup results.
- **Two permissions on one screen.** Search is `USER_VIEW`; name lookup is `AUDIT_RUN`
  (`permissions.py`). Merged, one screen spans both. Either the paste-list action stays separately
  gated inside the Users screen, or the lookup route moves to `USER_VIEW` — a deliberate decision,
  not an accident of layout.

With the grid in place, multi-select from the grid + an existing per-user action is the natural
shape for bulk operations (heal proxies on 4 selected accounts), reusing the Jobs selection-action
pattern. That remains gated on the same dry-run and typed-confirmation rules as the single-user
path — the grid changes how rows are chosen, never what a mutation requires.

## Sequencing

Phase 1 stood alone and was useful immediately. Phase 2 was much easier once the grid existed,
because a row already carries the DN a deep link needs. Phase 3 last: doing the merge before the
grid means rebuilding it afterwards.
