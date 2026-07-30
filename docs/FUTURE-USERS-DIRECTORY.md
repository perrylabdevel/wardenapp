# Users directory — browse-and-filter grid, and folding Find into Users

> **Implemented** (2026-07). Operator guide: **Users** — Directory, Find, Paste list, Create.

**Status:** fully implemented. Phase 1 — cached directory list, filter toolbar, sortable/paged
grid, row → detail. Phase 2 — deep links, recently viewed, unsaved-change guard, master–detail
layout. Phase 3 — paste list folded into Users with candidate disambiguation, `user.lookup_batch`,
and bulk actions.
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

### Master–detail layout (implemented)

```
Users
├─ left  (#user-editor-master)         Directory / Find / Paste list / Create
└─ right (#user-editor-detail-column)  detail card, or a placeholder when nothing is loaded
```

This was originally deferred on the theory that the detail card's `lg:grid-cols-2` field layout
would need redesigning to survive half the width. **That concern was overstated.** Measured at
1600px the columns are 650px each, and the card's inner grid resolves cleanly into a field column
plus a read-only/actions column — it reads better than the full-width stack did.

The real constraint turned out to be the breakpoint, not the card. At `lg` (1024px) the columns
land at 362px with a 156px text input, which is too tight. **The split is therefore `xl`
(1280px)**; below that the two columns stack full-width, which is the pre-existing behavior.

The behavioral change matters more than the layout: **clicking a directory row no longer switches
mode.** It previously called `setUserEditorMode("find")`, which hid the grid — so working through
a filtered list meant losing the list on every click. The grid now stays put and the account opens
beside it. The same applies to picking a lookup candidate and to opening a deep link.

Create is the one exception: it hides the detail column — and the divider with it — and takes the
full row, because it is a form to fill in rather than a list to work through.

**The divider is one element with two orientations.** `makeSplitResizer` in `resize.js` drags
horizontally when the panes are side by side and vertically when they stack, matching whichever
way they are arranged. The two layouts persist under separate keys, so a width chosen on a wide
monitor never comes back as a height on a laptop. Double-click evens the split; arrow keys work
when it has focus.

### Long values must wrap, not widen

Grid and flex children default to `min-width: auto`, so a single unbreakable string — an x500
proxy address, a DN — stretched the detail card and put a horizontal scrollbar under the whole
column. The fix is in `styles.css`: `min-width: 0` on the detail card's grid and flex tracks, and
`overflow-wrap: anywhere` on the values themselves. The panel header rows also gained `flex-wrap`,
because their right-hand status label ("Needs attention", "Not checked") was being clipped rather
than wrapping.

This is worth remembering when adding a panel to the detail card: anything that can hold an
Exchange system address needs to be able to wrap.

## Phase 3 — fold Find into Users, and bulk actions (implemented)

A single search and a pasted list of 40 names are the same operation at n=1 and n=40. The **Name
lookup** sidebar tab is gone; the paste list is now a **Paste list** mode of the Users workspace.
`?workspace=name-lookup` redirects into Users with that mode open, so old links and bookmarks keep
working, and opening a `name_lookup` job from history lands there too.

**Candidate disambiguation shipped with it.** Lookup rows already carried full candidate records
including DNs — they were merely printed. Candidates on an ambiguous row are now buttons that open
that account in the detail card, which is the operator pick the feature never had.

### Deviation from the original design

This was specified as *"a sheet over the Directory grid, not a fourth mode button"*, on the
grounds that four modes gets muddy. It shipped as the fourth mode button anyway. The paste list
produces a persistent, scrollable, filterable report with export links — a workflow, not a quick
action — and an overlay that covers the grid is a worse home for that than a peer panel. The
muddiness concern is also weaker in practice than on paper, because the change **removes a
top-level sidebar tab** in exchange: the app has one fewer workspace, not one more control.

The batch output survives the move intact — status filter, search filter, report links, and the
"Copy for email" summary an operator sends back to a requester.

### Permission

Name lookup ran under `AUDIT_RUN`, which made no sense once it stopped living in an audit-shaped
workspace. It now has its own reader-tier `user.lookup_batch`. Splitting it rather than folding it
into `USER_VIEW` keeps batch roster resolution separable from single-account lookup, the same
argument that gave `user.browse` its own permission.

### Bulk actions

Directory rows carry checkboxes with a select-all for the current page. Selection is keyed by DN
and **survives paging**, which is safe because every action sends explicit DNs — never "everything
that matches the filter."

| Action | Endpoint | Permission |
|--------|----------|------------|
| Proxy heal | `POST /api/ad/users/bulk-heal-proxies` | `user.update` |
| Disable → DISABLED OU | `POST /api/ad/remediate` (existing) | `user.disable` |
| Enable → chosen OU | `POST /api/ad/users/enable` | `user.enable` |
| Delete AD object | `POST /api/ad/users/delete` (existing) | `ad.delete` + `remediation.allow_account_delete` |
| Copy TSV | none (clipboard) | — |

Rules the grid does not get to relax:

- **Dry-run first, always available.** Live runs additionally require a typed phrase (`HEAL`,
  `DISABLE`, `ENABLE`, `DELETE`) through `confirmHighImpact`, matching every other destructive path.
- **Enable asks where.** The restore OU is a select beside the button with no default destination:
  AD does not record which OU an account was retired from, so any default would be a guess dressed
  as a fact. "Leave in current OU" is offered as an explicit choice, the configured process OUs come
  first, and the DISABLED OU is excluded from the list.
- **A gate that removes a button explains itself.** Delete is doubly gated — admin permission and a
  config switch — so it renders disabled with the reason in its tooltip rather than vanishing.
  Delete was previously offered only in the Duplicate IDs tab and the import duplicate picker, and
  an operator working from the grid could not tell a missing feature from a closed gate.
- **One job, one row per account.** Bulk heal writes a single `user_heal` job rather than N jobs,
  so a batch is reviewable as a unit, and the resulting job opens in the Jobs workspace.
- **A single bad account does not abandon the batch** — it is recorded `FAILED` and the run
  continues.
- **`user_editor.bulk_max` (default 50)** caps a batch, mirroring the cloud-alias `batch_max`.
- **Stale aliases are never kept in a bulk heal.** The single-user panel offers that as a
  deliberate per-account choice; applying it blindly across a selection would preserve addresses
  nobody looked at.
- Bulk and single-user heal share one `_heal_one` implementation, so the reviewed behavior of the
  single path is exactly what a batch does.

## Sequencing

Phase 1 stood alone and was useful immediately. Phase 2 was much easier once the grid existed,
because a row already carries the DN a deep link needs. Phase 3 last: doing the merge before the
grid would have meant rebuilding it afterwards.

## What remains

- **Cloud-only accounts in the grid.** The scan is LDAP, so cloud-only Entra accounts are still
  reachable only through Find, which falls back to Graph. A cloud tab or a merged source column
  would close that, at the cost of a second expensive scan to cache.
- **Bulk actions beyond heal, disable, and delete.** Licence assignment and cloud alias fix already have
  batch paths elsewhere (Jobs selection actions); pointing them at a directory selection is
  mechanical now that the selection model exists.
