# User editor — operator guide

Single-user lookup (AD + **cloud-only** Entra accounts), attribute edit, on-prem proxy heal, rename, Entra cloud check, and Exchange Online onmicrosoft alias fix. Sidebar tab: **Users**.

**Why the onmicrosoft alias matters at MVSU:** downstream services (e.g. **Canvas**) key on the `@mvsu.onmicrosoft.com` alias spelling. A stale alias after a rename is a real login problem — it must be fixed in **Exchange Online**, not via LDAP.

## Prerequisites

| Item | Where |
|------|--------|
| AD bind credentials | `.env` — `AD_BIND_USER`, `AD_BIND_PASSWORD` |
| Graph (cloud check) | `.env` — `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` + `User.Read.All`, `Directory.Read.All` |
| Auth phone (MFA mobile) | Same Graph app + `UserAuthenticationMethod.ReadWrite.All` (application permission, admin consent) |
| EXO alias fix (unattended) | `config.yaml` → `user_editor.exo` + certificate on MVSU-AZURE — see [DEPLOYMENT.md](DEPLOYMENT.md#exchange-online-app-only-certificate-auth) |
| Deleted-object purge | `user_editor.allow_deleted_object_removal: true` + `User.ReadWrite.All` + typed PURGE in UI |
| Password reset | LDAPS to a DC (`ad.use_ssl: true`, port 636) + `user_editor.allow_password_reset: true` + typed RESET in UI |
| Send SSO document | Same Graph app + `Mail.Send` (granted, `helpdesk@mvsu.edu`) + `notifications.sso_document.enabled` + typed SEND in UI |
| Post email to Banner | `.env` — `BANNER_DB_DSN`, `BANNER_DB_USER`, `BANNER_DB_PASSWORD`, `BANNER_DB_EMAIL_CODE` — see [BANNER-DIRECT-DB.md](BANNER-DIRECT-DB.md) |

## Directory (browse)

The Users tab opens on **Directory** — a filterable grid of AD accounts, so you can find someone
without already knowing the exact spelling of an identifier. Clicking a row loads that account in
the detail card, exactly as a search would.

| Filter | Notes |
|--------|-------|
| Search box | Substring across display name, SAM, mail/UPN, ID, and UCID — **partial IDs work here**, unlike Find |
| Status | Enabled / disabled |
| Type | Student / staff / other, from `extensionAttribute1` then OU |
| OU | Subtree of the selected OU |
| Last sign-in | No sign-in in 90 / 180 / 365 days — includes accounts that never signed in |
| Missing | No mail, no ID (`extensionAttribute3`), or no **UCID** (`extensionAttribute9`) |
| Service accounts | Off by default; shows accounts the non-person classifier excludes |
| Excluded OUs | Off by default; shows OUs hidden by `ad_audit.exclude_ous` — **needed to see accounts in the DISABLED OU** |

Columns sort, drag to reorder, and resize; the layout is remembered per browser. **UCID
(ext9)** is one of them, and is included in the CSV export.

A value that is present but blank — a single space, which AD returns as readily as an empty
attribute — counts as missing. It used to hide from the filter meant to find it.

### Filling a missing UCID from Banner

**Banner already holds one.** It is the system of record for the UCID, so the value AD
is missing exists there for every person Banner knows — which makes the spreadsheet
round trip below the fallback rather than the method.

1. Filter **Missing → Missing UCID (ext9)**, select the accounts.
2. **Dry-run UCID fill** shows what Banner has for each. Then **Fill UCID from Banner**
   (typed `FILL`) writes `extensionAttribute9`.

Requires the direct Banner connection (`BANNER_DB_*`) — the ORDS backend exposes one
email endpoint and cannot answer this. The read is SELECT-only.

| Row status | Meaning |
|---|---|
| `FILLED` / `DRY_FILL` | AD had none, Banner has one; written (or would be) |
| `NO_CHANGE` | AD already matches Banner |
| `CONFLICT` | **AD holds a different value — left alone** |
| `SKIPPED` | No campus ID on the account, or Banner has no UCID for it |

**A conflict is never resolved automatically.** A UCID that disagrees can mean AD is
stale — or that the account is matched to the wrong person entirely, which is precisely
the case an automatic overwrite would bury. Those rows are reported for a human.

#### Confirming the source table first

Which Banner table holds the UCID is a local decision, so it is configuration rather than
an assumption in a query:

```ini
BANNER_DB_UCID_TABLE=GOBUMAP          # Ellucian's UDC identifier map
BANNER_DB_UCID_COLUMN=GOBUMAP_UDC_ID
BANNER_DB_UCID_PIDM_COLUMN=GOBUMAP_PIDM
```

The defaults are where a GUID-shaped UCID normally lives, but **confirm them before
filling anything** — a wrong table would write the wrong value onto every selected
account at once. The preflight prints what it resolves for a known ID:

```bash
python scripts/check_banner_db.py 200293426
```

Check that UCID against the student before trusting the fill. If it is wrong, point the
three settings at the right table; `GORGUID` (Ethos GUIDs) is the other common answer.

### Filling a missing UCID from an import

Use this when Banner is not the source — a UCID list from elsewhere, or accounts Banner
does not know.

1. Filter: **Type** to student (or staff), **Missing → Missing UCID (ext9)**.
2. **Export for import** — the button beside Export CSV. The file uses the *importer's*
   column names (`ID, FNAME, LNAME, UCID, SCHOOL` for students; `ID, FIRST_NAME,
   LAST_NAME, UCID, EMAIL_ADDRESS` for staff), with the `UCID` column empty.
3. Fill the `UCID` column and run **Import → Preview**. Rows for accounts that already
   exist come back suggesting **`FILL`** with the flag `FILLABLE_GAPS`.

**Export CSV vs Export for import.** The first answers *what does AD hold* — the grid's
columns and labels, plus the DN, for work outside Warden. The second answers *what do I
feed back in to fill it*, and uses the header names
[FIELD-MAPPING.md](FIELD-MAPPING.md) documents, so the file goes straight back into
Preview instead of being re-shaped by hand. Matching those two files up in a spreadsheet
was the step this removes.

The importer detects student vs staff from the header row and rejects a file carrying
both, so an import-shaped export needs **Type** set to student or staff. Warden says so
rather than handing over a file Preview would refuse.

`FILL` writes **only attributes that are empty in AD**, re-reading each account at write
time, so nothing already set is overwritten. That is what makes it safe across a batch you
have not read row by row. Use `UPDATE` only when AD holds a *wrong* UCID rather than none —
it overwrites every mapped attribute.

On a wide screen (1280px and up) the grid sits on the **left** and the account you click opens on
the **right** — the list stays put, so you can work through a filtered set without losing your
place. Narrower screens stack the two full-width. **+ Create user** takes the whole width, since
it is a form rather than a list.

**Drag the divider** between the two panes to give one more room; double-click it to even them out
again. It runs vertically when the panes are side by side and horizontally when they stack, and
each layout remembers its own size in your browser. It is keyboard-reachable too — tab to it and
use the arrow keys (hold shift for bigger steps).

The same grip appears in two other places: between the **sidebar and the workspace** (double-click
resets it to the default width), and in **Jobs**, between the job list and the report sheet.

### Paste list

**Paste list** in the Directory toolbar takes a list of campus IDs — from an email, a
ticket, a spreadsheet, a Word table — and narrows the grid to exactly those accounts.
Everything else then works as normal: selection, the full action bar, columns, Copy TSV,
both exports.

Surrounding text is ignored, so the thing people actually send pastes as-is:

```
Bryant    Taurus    Rashad     V00192594
Buford    Dakira    Keshunna   V00192595
Any assistance you can provide would be greatly appreciated.
```

IDs are found wherever they sit on the line — `V` followed by digits, or nine bare
digits — deduplicated, and matched against `extensionAttribute3` in either spelling, so a
pasted `V00192594` finds the account whether AD stores the V-form or the bare digits.

**IDs that found nobody are named** above the grid: *"Showing 9 of 10 pasted ID(s). No
account for: V00197348."* That line is the point of the feature as often as the grid is —
an ID with no account and an ID nobody pasted look identical in a list of results, and
the first is usually why the list was sent.

Applying a paste **clears the other filters** and turns on service accounts and excluded
OUs. A "cannot log in" list is exactly where a disabled account or one sitting in the
DISABLED OU turns up, and leaving a stale filter in place would report those as having no
account at all.

**Clear** drops the list and returns the grid to its filters.

This differs from the **Paste list mode** beside Directory, which resolves *names* with
candidate disambiguation and shows a found/not-found report. Use that when you have names
and no IDs; use this when you have IDs and want to act on the accounts.

### Export CSV

**Export CSV** in the Directory toolbar downloads **every account the current filters match** — not
the page on screen, and not only the ticked rows. The columns are the ones the grid shows, in the
same order, plus the distinguished name on the end, because a CSV is for work outside Warden and
the DN is what identifies an account to everything else that will touch it.

- It reads the **cached scan the grid is already showing** and never forces a refresh, so the file
  and the screen agree and a download cannot become a full LDAP sweep. Hit **Refresh** first if you
  want current data.
- `Enabled` is written `Yes`/`No` rather than Python's `True`/`False`, and an empty value is empty
  rather than the word `None`.
- The file is UTF-8 with a BOM, so Excel opens accented names correctly without an import step.
- Needs the **`user.export`** permission (Operator and above). It is deliberately separate from
  `user.browse`: paging a grid and walking every account out of the building as a spreadsheet are
  different disclosures, and an install may want the first without the second. When it is missing
  the button is visible but disabled, with the reason on hover.

Ticked rows still have **Copy TSV**, which is the right tool for pasting a handful of accounts into
a mail or a ticket.

### Bulk actions

Tick rows (or the header box to take the whole page) and a selection bar appears. The selection is
kept by account, so **it survives paging** — the count tells you how many are selected in total and
how many of those are on the page you are looking at. A partly-selected page shows the header box
half-ticked rather than on or off.

| Action | What it does |
|--------|--------------|
| Dry-run proxy heal / Heal proxies | Replaces `proxyAddresses` with the expected set on every selected account |
| Dry-run disable / Disable accounts | Disables and moves to the DISABLED OU |
| Restore to … + Dry-run enable / Enable accounts | Re-enables and moves to the OU you pick — the undo for Disable |
| Dry-run delete / Delete accounts | Deletes the AD objects outright — see the gates below |
| SSO doc to … + Dry-run SSO email / Send SSO document | Emails each selected account its login instructions |
| Dry-run UCID fill / Fill UCID from Banner | Reads each account's UCID from Banner and writes `extensionAttribute9` where AD has none |
| Dry-run Banner post / Post to Banner | Writes each selected account's mail address onto its Banner record, matched on the campus ID |
| Copy TSV | The selected rows, as shown, to the clipboard |

Dry-run is always available and writes nothing. A live run additionally requires typing `HEAL`,
`DISABLE`, `ENABLE`, or `DELETE`, and the resulting job opens in the Jobs workspace — one job for the whole
batch, one row per account. If a single account fails, it is recorded `FAILED` and the rest of the
batch still runs.

**Enable** is the way back from Disable, and the **Restore to** box beside it decides where the
account lands. There is no default destination on purpose: AD does not record which OU an account
was retired from, so Warden cannot know, and it will not guess. The choices are

- **Leave in current OU** — flips the account back on and moves nothing. Use it when the account was
  disabled in place. Beware of using it on something in the DISABLED OU: the account can sign in
  again, but `ad_audit.exclude_ous` still hides it from this grid.
- the **configured process OUs** for students and staff, which is where a returning account normally
  belongs, and
- **any OU the directory scan actually saw** — so an install with its own layout is not stuck.

The DISABLED OU itself is never offered. The **Jobs** report grid carries the same control on
`ad_audit`, `ad_compare`, `ad_remediate`, `ad_delete`, and `ad_enable` reports, sharing one OU list
with this screen — so a retire run can be undone from the report that made it. Enabling is not deletion, so it needs no config switch —
only the `user.enable` permission (Operator and above), which is deliberately separate from
`user.disable`: taking an account out of service and putting one back are different trusts. The
resulting `ad_enable` job records the account, the destination OU, and whether it moved, plus a
note when the account turned out to be enabled already.

If the account's CN collides with an existing object in the destination, the move renames it the
same way the retire path does, and the job row says so.

In the **Duplicate IDs** tab, the box in the *Accounts* header ticks or clears every account in the
table. That includes the live account in each cluster, so it is a starting point to untick from —
the bulk action still names any campus ID the selection would empty before it runs.

**Delete** is the same operation the Duplicate IDs tab offers, behind the same three gates: the
`ad.delete` permission (Admin), `remediation.allow_account_delete: true` in `config.yaml`, and the
typed `DELETE`. When either of the first two is missing, the button stays on screen but disabled and
says which gate is in the way — hover it. Prefer disable: it is reversible and takes the account out
of import lookups just as effectively.

#### Post to Banner (SIS)

Also available on a **live import report** in the Jobs workspace — see
[Post to Banner from a job report](#post-to-banner-from-a-job-report) below.


Only appears when the install has Banner access configured — see
[BANNER-DIRECT-DB.md](BANNER-DIRECT-DB.md). The label beside it names the email code
and the database it is aimed at, because this is the one bulk action that writes to a
system other than AD.

There is no address to type: each account posts **its own** `mail`, since a batch has
no single address. Two kinds of account are dropped rather than sent, and the
confirmation says how many of each — an account with **no campus ID** cannot be matched
to a Banner person, and one with **no mail** has nothing to post. Both are ordinary in
an unfiltered selection, and sending either would fail the whole request at the API's
field validation, taking the postable accounts down with it.

**The dry-run is required, not optional.** The live button stays disabled until a
dry-run has run for exactly this selection, and changing the selection disarms it again.
Every other bulk action can be judged from the grid; this one cannot — what a post
disturbs in Banner (an address it ends, a preferred flag it moves off another email
code) is not on screen anywhere until the dry-run reads it. The confirmation then
carries the aggregate: how many rows are new, updated, or already correct, how many
students have an address being ended, and how many have a preferred flag moving.

Both halves send the typed `CONFIRM` the route requires; only the live half asks you to
type it. The dry-run opens its job report, which is where the per-student plan is —
read that, not just the counts.

Two batch conditions worth expecting:

- **A campus ID appearing twice** (see the Duplicate IDs tab) is posted once. The second
  row is recorded `DUPLICATE_REQUEST` and sent nowhere, so two AD accounts claiming one
  Banner person cannot race each other.
- **A row that fails** — an address outside the allowed domains, an ID with no active
  Banner person — is recorded `FAILED` and the rest of the batch still runs.

Because the addresses come off the grid, they are only as fresh as the scan cache
(`ad_audit.scan_cache_seconds`, default 600). **Refresh** first if the selection follows
a rename or a heal.

Two limits worth knowing: `user_editor.bulk_max` (default 50) caps a batch, and a bulk heal
**never keeps stale aliases** — that is a per-account judgement, so it stays in the single-user
panel where you can see the addresses first.

The grid reads the **same cached AD scan** the audit and name-lookup paths use
(`ad_audit.scan_cache_seconds`, default 600). The toolbar shows how many accounts were scanned and
how long ago, so you can tell a cached sweep from a live one; **Refresh** forces a new scan.
Browsing therefore also warms the cache for the next audit.

Browsing requires the `user.browse` permission (Reader and above by default). Each bulk action
carries its own permission on top of that — `user.update` to heal, `user.disable` to disable,
`user.enable` to re-enable, `ad.delete` to delete, `notification.send` to email the SSO handout,
`user.update` (plus `write.execute` to leave dry-run) to post to Banner —
enforced by the API whatever the grid shows.

## Paste list (was the Name lookup workspace)

**Act on found** in the results toolbar carries the resolved accounts into the
Directory grid, where the selection and the whole action bar live. This screen resolves
*names*, which the Directory's paste box cannot; the Directory has the actions, which
this screen does not — so the found rows are handed over rather than either screen
growing the other's machinery.

Only `FOUND` rows go. An ambiguous row has candidates rather than an answer, and a
not-found or parse-error row has no account at all; carrying either into a grid of
things to act on would invite an action against somebody nobody identified. Pick the
candidate for an ambiguous row first and it joins the found set.

If your list is **IDs rather than names**, the Directory's own **Paste list** button is
the shorter path — it ignores surrounding text entirely, so a pasted table produces no
parse errors.

The **Paste list** mode is the former Name lookup workspace, now living in Users. Paste names, run
the lookup, and get the same found / not-found / ambiguous triage, with the same status filter,
CSV report links, and **Copy for email** summary.

What is new: on an ambiguous row, each candidate is a **button**. Clicking one opens that account
in the detail card, so resolving an ambiguity no longer means retyping the name into Find.

The old `?workspace=name-lookup` link still works — it opens Users with this mode selected.
Requires the `user.lookup_batch` permission (Reader and above by default); it used to run under
`audit.run`.

## Links, history, and unsaved edits

**Link to an account.** The address bar tracks what you are looking at, so a loaded account can be
copied straight out of it — or use **Copy link** in the detail card. The link
(`?workspace=users&dn=…`, or `&cloud_id=…` for cloud-only) reopens that account directly, and a
refresh keeps your place. `?workspace=jobs`, `…=audit`, and so on work the same way.

**Recent.** The last 8 accounts you opened appear as chips above the mode buttons. They are stored
in your browser only — not shared, not on the server.

**Unsaved edits are no longer lost silently.** If you have typed changes in the edit form (or the
create form) and then switch modes, click a directory row, pick a search match, start a new
search, or close the tab, Warden asks first. Confirming discards the changes and puts the fields
back to the loaded values; cancelling leaves you exactly where you were with your typing intact.

A reload triggered by an applied change is not treated as unsaved work — those edits are saved.

## Find user

Search by student ID (`extensionAttribute3`), SAM, mail/UPN, display name, or proxy address.

**Limitation (resolved for cloud-only):** LDAP search is primary; when no on-prem match exists, Entra is searched for **cloud-only** accounts (`onPremisesSyncEnabled = false`). Example: `Wynn, A'Tasha` — load via mail/UPN in **Users** → cloud check / fix cloud alias.

Apostrophes in names work when the account exists in AD (e.g. `alyssa.smith@mvsu.edu`).

## Create user

Use **+ Create user** in the Users tab for a single on-prem account outside the source CSV import flow.

1. Choose **Student** or **Staff** — sets target OU and extensionAttribute1 from `config.yaml`.
2. Enter given name, surname, ID, optional UCID.
3. Optionally use a fixed school/assigned email instead of derived `firstname.lastname@domain`.
4. **Preview create** — AD collision checks (same as import reconcile).
5. **Create in AD** — live write with confirm. Password is `{ID}@{FInitial}{LInitial}` (server-side only).
6. Optional **Run AD sync** and **Assign M365 license** after create.

Audit: `run_type: user_create`. Requires `user_editor.allow_create: true`.

### Create from template

On any loaded user, click **Use as template** to open the create form with:

- **Student / Staff** preset from `extensionAttribute1` or OU
- **Use school email** checkbox when the template account uses a non-derived mail address
- Target OU shown from config (not copied from the template user's DN)

Enter the **new** person's name and ID — identity fields are never copied from the template.

```
GET /api/ad/users/create-template?dn=...  or  ?cloud_id=...
```

## Workflows

### Edit attributes

Load user → change fields → **Dry-run save** → **Apply changes**. Allowed fields are in `config.yaml` → `user_editor.editable_attributes`. Audit: `run_type: user_edit`.

### On-prem proxy heal

Checks **on-prem** `proxyAddresses` against expected `SMTP:{mail}` (+ `smtp:{upn}` when UPN ≠ mail).

- Does **not** require `smtp:...@mvsu.onmicrosoft.com` on-prem — MOERA is cloud-owned; Entra discards on-prem `*.onmicrosoft.com` values.
- Preserves **every non-`smtp:` entry** — `x500:`, `SIP:`, `SPO:` (SharePoint Online), `EUM:`,
  migration-tool prefixes, anything. Warden owns the smtp routing set and computes it from mail and
  UPN; the other prefixes belong to Exchange, SharePoint, or Skype, and are neither ours to judge
  nor ours to remove. They are listed as `○ … preserved on heal`, with an unfamiliar prefix named
  rather than hidden.
- Optional: keep stale `smtp:` aliases (checkbox) for mail continuity.

Audit: `run_type: user_heal`. Optional delta sync after live heal.

### Account status — disable, enable, delete

On the **Lifecycle** tab of the account card. These are the same three writes the Directory
selection bar offers, on the one account already open: someone who reached a person through Find, a
deep link, or a Jobs row should not have to go back to a grid, tick the row they were just reading,
and act there.

| Control | What it does |
|---------|--------------|
| Dry-run disable / Disable account | Disables the account and moves it to the DISABLED OU — reversible |
| Restore to … + Dry-run enable / Enable account | Re-enables it and moves it to the OU you pick |
| Dry-run delete / Delete account | Deletes the AD object outright |

Same gates, same jobs, same typed phrases as the bulk path — `DISABLE`, `ENABLE`, `DELETE` — and
each writes a one-row `ad_remediate`, `ad_enable`, or `ad_delete` job that opens in Jobs. A live
disable or enable **moves the object**, so the card reloads from the DN the job reports rather than
the one it sent; a live delete closes the card, because there is nothing left to show.

Deleting stays behind the `ad.delete` permission and `remediation.allow_account_delete: true`. When
either is missing the button is visible but disabled, with the gate named on hover.

### Creating an account the formula cannot serve

**Password (optional)** on the create form. Blank uses the standard
`{ID}@{FirstInitial}{LastInitial}`, which is what every import does and what nearly every create
should. Typing one overrides it for that single create, and the dice generates a readable
twelve-character password the same way the reset panel does.

It exists for one real case. Warden derives the first password from the campus ID, so an ID that
carries the person's own name — a vendor or contractor keyed as `VENDOR:jane.doe` — produces a
password containing the `sAMAccountName`. Active Directory's complexity rule refuses that **at any
length**, so before this the account simply could not be created. The create preview names the
collision when it sees one and points at this field.

The typed password is sent once, written to AD and stored nowhere: `PlannedUser.to_dict()` omits it,
so no job row, report or response carries the value. **Import is unchanged** — `dicts_to_planned_users`
still regenerates the password and still refuses one from the client, because import rows come from
a spreadsheet nobody reads one at a time. The override applies only to the single-account form,
where a human is looking at what they typed.

### Account action rail

Eight icons in the account card header, visible from every tab. They are the same actions the
card already offers — what changed is that finding them no longer requires knowing which tab they
were filed under.

| Icon | Action | Behaviour |
|------|--------|-----------|
| Key | Reset password | **Opens** the panel, on the mode select |
| Envelope | Send SSO document | **Opens** the panel, on the recipient select |
| Power | Disable | **Fires** — disable and move to the DISABLED OU |
| Power | Enable | **Opens** the panel, on the restore-to-OU select |
| Wrench | Heal proxy addresses | **Opens** the panel |
| Cloud | Check the cloud object | **Fires** the read-only Entra comparison |
| Phone | Authentication phone | **Opens** the panel, on the number field |
| Tag | Rename account | **Opens** the panel, on the given-name field |
| Bin | Delete account | **Fires** — the `DELETE` dialog always appears, even for an admin |

Disable and Enable share a slot: the card knows the account's state, so the rail offers the move
that applies and never the other one.

**An icon clicks the control that owns the action; it never reimplements it.** Every write has one
path, and that path carries the permission gate, the dry-run sibling and the typed confirmation —
so firing an icon opens the same consent dialog, with the same phrase to type and the same
"Dry-run instead" escape. The rail cannot become a second way in because it has no way of its own:
`app/static/js/account-actions.js` imports nothing from `api.js`, and a test asserts it never will.

**An icon fires only where the action means exactly one thing.** Firing accepts every default in
the owning panel, and where that panel carries a choice, the choice is usually why someone opened
it: a reset is typed as often as it is built from the formula, an SSO handout says *"your password
has not changed"* unless told otherwise — wrong in exactly the case that follows a reset — and an
enable has to be told which OU to restore into. Those open their panel, scroll it into view and put
the cursor on the first choice. Only disable, delete and the cloud check fire, because none of them
has anything to decide.

Rename and the authentication phone would open regardless: their handlers refuse an empty form
before any dialog appears, so there is no action to fire until somebody types.

A jump never focuses the live button — that would leave a write one Enter away from a navigation.

**Delete always asks.** `confirmations.suppress_for_admins` lets an admin skip consent dialogs, and
that is right for a disable or a heal — both can simply be done again. It is the wrong answer for a
delete: with the dialog skipped the client sends the typed phrase itself, so the only human gate on
destroying an account would be the click that started it. Every confirmation for something that
cannot be undone — the six `DELETE` paths and the `PURGE` — is marked `suppressible: false` and
renders whatever the setting says. A test asserts it stays that way.

**Gates are mirrored, not re-derived.** A rail button reads `disabled` and the tooltip reason off
the button it owns, so it is right by construction and stays right when a gate changes. An action
that does not *apply* is not rendered at all — a cloud-only record gets only the cloud check and
the auth phone — but an action you simply lack the permission for renders disabled with the reason
on hover, because an absent control looks like a broken build.

Every rail entry is also a command-palette entry, from the same registry.

### Reset password

On the **Lifecycle** tab of the account card, under `user.password_reset` (Operator and above),
`user_editor.allow_password_reset: true`, and a typed `RESET`. Writes a one-row
`user_password_reset` job.

| Control | What it does |
|---------|--------------|
| New password → Standard formula | Sets `{ID}@{FInitial}{LInitial}`, built server-side from this account's `extensionAttribute3`, `givenName` and `sn` — the same password an import would have generated |
| New password → Type one instead… | Sets a password the operator types. Floor of `user_editor.password_min_length` characters; the domain policy decides everything else |
| Dice icon in the password box | Fills in a generated 12-character password and reveals it. Five consonant-vowel syllables then two digits — `Faroralepi46` — so it survives being read down a phone line. No `0`/`1` (they are `O`/`l` on a note), no `q`, no symbols; capital, lower-case and digit is three of AD's four character classes. Drawn from `crypto.getRandomValues`, ~39 bits — sized for a credential that is handed over once, not one that guards an account for a year |
| Require a change at next sign-in | On, writes `pwdLastSet: 0`. Off, writes `-1` — "set just now", which also clears a must-change flag an earlier reset left behind |
| Dry-run reset / Reset password | Rehearse, then commit |

The generated one is *shown* — deliberately, and only in the box the operator is about to submit:
a password nobody has seen is one nobody can pass on. It is masked again as soon as the account
changes or the reset commits, and it is never returned by the server or written to the job.

**No password is ever displayed, returned, or stored.** The response is an ordinary job record, and
the row says which mode ran and whether a change was forced — never the value. That is the same rule
import follows for the passwords it generates, and it is why the formula mode exists: whoever is at
the desk already knows the formula, so nothing has to be read back to them.

Requires **LDAPS**. The `unicodePwd` write is refused over a plaintext connection by AD and by
Warden alike, and the dry run says so rather than leaving it to be discovered on the commit.

**Hybrid timing.** This writes on-prem only. Password hash sync carries it to Entra on the next
cycle — usually a couple of minutes — and until then the cloud sign-in still wants the old password.
Forcing a change at next sign-in is an *on-prem* prompt: a student who only ever signs in to M365
never reaches it.

### Send SSO document

Also on the **Lifecycle** tab, and on the Directory selection bar and Jobs report grid. Emails the
account's login instructions whenever they are asked for, rather than only at the moment the account
is made.

**The message body is the handout.** It carries the whole document — credentials, where to sign in,
campus Wi-Fi, the Help Desk — in a single column at 17&nbsp;px, so it reflows to a phone instead of
arriving as a US&nbsp;Letter page scaled to roughly a third of its designed size. The Help Desk
number is a `tel:` link that dials from the message, and dark mode is declared rather than left for
iOS Mail to invent. The plain-text part carries the same content for clients that strip HTML.

- **Send to** — *this account's campus mailbox*, or *another address* you type. The Directory
  selection offers the same two (one typed address covers the whole batch); a **job report** adds a
  third, *the personal address on file*, because `FINAID` came off the source CSV and lives on the
  report and nowhere else. AD has no personal-address attribute.
- **This account is new** — off by default. Off, the message says the existing password has not
  changed, which is the only thing Warden can honestly say about an account it did not just create.
  On, it carries the temporary-password *formula* (never a password, here or anywhere).
- **Attach the printable PDF as well** — on by default, and on the account card you can turn it off.
  The body already says everything the PDF does, so a Help Desk resend to someone holding a phone
  does not need one; keep it for a person who will print or file the page. The bulk paths always
  attach.
- **Dry-run send** resolves every address and reports what it would do without sending or writing a
  PDF. It stays available while sending is switched off — seeing who would receive one is how you
  decide whether to ask for the grant.

**These options do not follow you to the next account.** Send-to, the typed address, "this account
is new" and the PDF checkbox all reset when a different account is loaded into the inspector — and
on the bulk paths, when the Directory selection is cleared or a different job report is opened. They
describe *this* mailing, so an address typed for one student is not one the next send should inherit.

**Students and staff alike.** The handout needs a campus ID (`extensionAttribute3` — an employee ID
for staff, a student ID for students), a username, a display name, and a campus email; the document
itself says "University ID" throughout, so it reads correctly for either. A row missing any of the
four is reported `NOT_ELIGIBLE` **naming what it lacks**, rather than mailed. Note this differs from
the *automatic* create-time notice, which remains student-only because the staff export carries no
personal-address column to send to. Each run writes an
`sso_dispatch` job — one row per account, carrying the address used and where it came from — and the
generated PDFs are attached to that job, so what was sent is downloadable afterwards.

Gates: the `notification.send` permission (Operator and above), a typed `SEND`, and
`notifications.sso_document.enabled` in `config.yaml` (Settings → SSO document email), which is
**separate from the account-created notice** — arming an automatic notice for new accounts is not
the same decision as arming a button that mails an arbitrary selection. Both ride on the Graph
`Mail.Send` grant for `helpdesk@mvsu.edu`, which is in place; this switch is **on**, and the
automatic create-time notice remains off. See
[design/ACCOUNT-CREATED-EMAIL.md](design/ACCOUNT-CREATED-EMAIL.md).

### Rename account

Updates identity attributes, heals on-prem proxies, renames CN. Derives SAM/UPN/mail from `names.py`. Audit: `run_type: user_rename`.

### Post email to Banner (SIS)

**Mail & proxies** tab, on the account card. Writes the address onto the student's
Banner record, matched on the campus ID (`extensionAttribute3`) via `SPRIDEN`.
Audit: `run_type: banner_email_update`.

The panel appears only when the install has Banner access configured
(`BANNER_DB_*` in `.env` — see [BANNER-DIRECT-DB.md](BANNER-DIRECT-DB.md)) and the
account is not cloud-only. An account with **no campus ID** shows why it cannot
act instead of an unusable button: with no ID there is nothing to match a Banner
person on.

The header names what the post is aimed at — the email code and the database —
because this is the one action in the card that writes to a system other than AD,
and pointing it at PROD instead of TEST looks identical from here otherwise.

**Dry-run post** first; it is the only way to arm the live button. The plan shows:

| Row | Read it for |
|---|---|
| Banner PIDM | That the ID resolved to one person, and the right one |
| Current address | What Banner has on this email code today |
| Would become | The address being posted |
| Made inactive | A different address under the same code that this post ends |
| Loses preferred flag | An address, **possibly under another email code**, that the preferred flag moves off |

That last row is the one to read even when everything else looks routine: Banner
keeps one preferred address per person, so posting a preferred `SCH` address takes
the flag off whatever holds it now — which may be an address this post does not
otherwise touch.

**Editing the address after a dry-run disarms the post.** The plan on screen was
computed for the address that was in the box when it ran; which row would be ended
and which loses the flag can both differ for another address, so the dry-run has
to be re-run. A completed post disarms it the same way, because the row it
described is no longer the row in Banner.

Live posting needs `user.update` **and** `write.execute`, and a typed `POST`. An
Observer can rehearse the whole thing and cannot commit it.

### Cloud check (Entra ID)

Read-only Graph comparison plus optional **Exchange Online mailbox verification** (when EXO WinRM is configured). EXO is authoritative for routing; Graph `proxyAddresses` may lag after a fix.

**Check cloud** button in the detail card. No audit job (read-only).

The check also diagnoses the **hybrid sync link** — see below.

### Hybrid sync link (source anchor)

`Sync enabled: No` on an account that plainly exists in both directories means the two objects are
not linked: Entra holds the cloud user under its own authority, so on-prem edits never reach it
even though mail routing keeps working. A recycle-bin **Restore** leaves exactly this state —
restore returns the object, not its source anchor.

Cloud check compares the anchor AD Connect would export (`mS-DS-ConsistencyGuid` when populated,
otherwise `objectGUID`, base64 of the GUID's little-endian bytes) against Entra's
`onPremisesImmutableId`:

| State | Meaning | Repairable in Warden |
|-------|---------|----------------------|
| `LINKED` | Entra syncs this account from AD | — |
| `ANCHOR_SET` | Anchor already correct; `onPremisesSyncEnabled` flips on the next export | No — run an AD sync |
| `UNLINKED` | Cloud object carries no anchor (the restore case) | **Yes** — hard match |
| `ANCHOR_MISMATCH` (not synced) | Anchor points at a different AD object | **Yes** — repoint, after confirming ownership |
| `ANCHOR_MISMATCH` (synced) | Another AD object owns this cloud user | No — AD Connect's to resolve |
| `ANCHOR_HELD_BY_DELETED` | A recycle-bin object holds the anchor; a write would 409 | No — purge or restore that object first |
| `NO_CLOUD_USER` | AD object never provisioned into Entra | No — run a sync; check connector scope |

Warden reads both candidate anchors (`objectGUID` and `mS-DS-ConsistencyGuid`) **on the sync
host** and asks AD Connect which one it is configured to export
(`Get-ADSyncGlobalSettings` → `Microsoft.SourceAnchorAttribute`). A mismatch between that and
Entra's value is decisive: the export can never hard-match, and it looks exactly like a sync that
quietly does nothing. **Link to AD** writes the exported attribute's value, falling back to
Warden's own LDAP read only when the sync host cannot be reached.

**Link to AD (hard match)** writes `onPremisesImmutableId` on the cloud object so the next AD
Connect cycle claims it instead of provisioning a duplicate. Dry-run shows the anchor it would
write. Requires `entra.link` (Admin) and a typed high-impact confirmation; Warden refuses accounts
Entra already syncs, since the anchor is AD Connect's to own there. Audit: `run_type:
user_sync_link`. After a live link, run **AD sync** (delta) and re-run the cloud check.

### Diagnose AD Connect

**Link to AD** fixes the cloud half. When the anchor is already correct and `Sync enabled` still
reads **No**, the export itself never happened — and a sync cycle's own status cannot tell you
that, because a clean cycle exports nothing for an object it never imported.

**Diagnose AD Connect** (in the same panel, `sync.view`, read-only) runs a connector-space query on
the sync host and reports what it finds:

| Finding | Meaning |
|---------|---------|
| AD Connect exports a different anchor than Entra holds | The source anchor AD Connect uses does not match `onPremisesImmutableId` — the export cannot hard-match |
| AD Connect is in staging mode | The server imports and synchronizes but never exports |
| Run on '…' ended completed-export-errors | An export failure in recent run history, not just the last run |
| CONNECTOR DOWN: '…' cannot run | The connector could not run at all — nothing syncs for anyone; see the [runbook](TROUBLESHOOTING.md#runbook-ad-connect-is-down-nothing-is-syncing) |
| The OU is inside / outside the connector's sync scope | Read from the connector's partition filter — most specific container wins |
| The AD object is not in the connector space | Never imported — OU filter excludes it, or no import has run |
| A sync rule filters this object out | `cloudFiltered=True` — attribute-based filtering, not OU scope |
| Imported, but not joined to a metaverse object | A disconnector (`Connector = False`) — a sync rule is discarding it |
| adminDescription filters this object out of sync | The out-of-box `User_`/`Group_` filter, read over LDAP |
| Last run on '…' ended completed-export-errors | A connector-wide error is holding back the batch |
| A delta cycle will not pick this up | Nothing is wrong on the connector — see below |
| The ADSync service is not running / session is not elevated | The per-object query could not reach AD Connect's management endpoint; connector-wide findings still stand |

That last one is the common trap. **Delta only reprocesses objects that changed on-prem.** Writing
the anchor changed the *cloud* object, so delta after delta is a no-op. Run a full (**Initial**)
cycle from the system rail, or touch the AD object so the next delta reprocesses it.

Requires `adsync.enabled` and, from a non-sync host, `adsync.execution: winrm`.

Two tiers of check, with different dependencies: **connector-level** findings (staging mode, OU
scope, run results) read the sync database and keep working even when the per-object endpoint
does not; **object-level** findings (connector space, `cloudFiltered`, metaverse join) go through
the ADSyncManagement named pipe, which needs the ADSync service running and an elevated session on
the sync host. When only the second tier fails, the result is marked `partial`.

This makes `adsync.sync_ou_scope` a fallback rather than the source of truth: when the connector
answers, Warden reports the filter AD Connect actually has.

Set `adsync.sync_ou_scope` to the connector's OU filter to have the check also report an account
whose DN sits outside the synced OUs. Left empty, Warden says nothing about OU scope rather than
guessing at it.

### Authentication phone (Entra MFA)

Updates the user's **MFA mobile number** in Entra via Microsoft Graph `authentication/phoneMethods`. This is separate from on-prem LDAP attributes and from the source CSV `PHONE_NUMBER1` contact field.

Works for hybrid accounts (load by DN — the app resolves the Entra object by UPN/mail) and cloud-only accounts (load by `cloud_id`).

1. Load a user in **Users**.
2. The **Authentication phone** panel shows the current mobile MFA number and SMS sign-in state.
3. Enter the new number as `6625551212` or `+1 6625551212`. The box empties whenever a different
   account is loaded — a number typed for one person is one click from being written onto another's
   Entra record, and whoever holds that number can then complete their MFA.
4. **Dry-run update** shows the planned create/update without writing.
5. **Update auth phone** applies the change in Entra.

Audit: `run_type: user_auth_phone`. Requires `user_editor.auth_phone.enabled: true` and Graph permission `UserAuthenticationMethod.ReadWrite.All`.

#### Why this needs care

A phone method written through Graph is **pre-verified**. The number becomes the live SMS and
voice target the moment it is saved — Entra never asks the user to confirm it. A wrong number
hands MFA for that account to whoever owns the phone. App-only Graph also bypasses the portal
restriction that stops an admin from editing their **own** authentication methods, so Warden can
change your own account in ways the Entra portal will not.

The panel therefore reads the user's full method list and sign-in preferences first and shows a
risk banner:

| Severity | Meaning | Gate |
|----------|---------|------|
| **Lockout risk** (critical) | Phone is the *only* registered MFA method. A wrong number leaves the user unable to sign in at all. | Checkbox required |
| **Live MFA change** (warning) | Challenges currently land on the phone, so the new number takes over immediately. | Checkbox required |
| **Low risk** (info) | An app method (for example Authenticator push) is system-preferred, so challenges should not reach the phone. | None |

Dry-run lists the same warnings, so review it before applying. The acknowledgement is enforced
server-side as well — a live request without `acknowledge_risk` is rejected, not just hidden in the UI.

Password and email methods are deliberately **not** counted as fallbacks: password is the first
factor, and email is self-service password reset only.

`signInPreferences` is only exposed on the Graph **beta** endpoint. If it is unavailable the
assessment degrades to the method list alone, which still catches the lockout case.

### Fix cloud alias (Exchange Online)

For stale `@mvsu.onmicrosoft.com` aliases only (rename misspellings, Canvas routing).

1. **Check cloud** — confirms drift on the cloud side.
2. **Dry-run cloud fix** — shows add/remove plan and PowerShell script.
3. **Fix cloud alias** — runs via WinRM on MVSU-AZURE when `user_editor.exo.execution: winrm`.

Uses `IsExchangeCloudManaged` → `Set-Mailbox -EmailAddresses` → hand authority back to on-prem in a `finally` block.

Audit: `run_type: user_cloud_fix`.

**Verified live (2026-07-08):** A'Kayla Smith — dry-run job `f896d280`, live fix `df5a26dc` / `eba5fd64` — plan `+ smtp:alyssa.smith@mvsu.onmicrosoft.com`, `− smtp:alyssa.smtih@mvsu.onmicrosoft.com`, status `FIXED` via WinRM.

### Post to Banner from a job report

Jobs workspace, on the report of any **live** job that gave a student their campus
identity: `import`, `user_create`, `user_edit`, `user_rename`, `user_pilot_migration`. A
rename changes the address Banner needs just as much as an import does, and the account
behind it may have been created years earlier.

Dry runs are excluded, and refused by the API as well: their rows describe accounts that
were never written, so posting them would invent students in the system of record.

**Which rows qualify is the server's answer, not a status you have to know.**
`GET /api/jobs/{job_id}/banner-candidates` returns the job's postable identities using the
same classification that builds its student-emails roster CSV — so `CREATED`, `UPDATED`,
`LINKED`, `MIGRATED` and completed `READY` rows all count, while failures, non-students
and rows with no ID or address do not. Tick the whole page and the rest drop out on their
own; the confirmation says how many were skipped.

The error *"none of the selected rows can be posted"* means the selection and the job's
candidate set do not overlap — it names how many candidates the job has, so a mismatch is
diagnosable rather than flat.

The addresses come from the report rather than from a fresh read of AD. That is sound
because of what a `CREATED` row is — the address Warden itself just wrote — and it stops
being sound as the report ages and accounts are renamed underneath it. **A report a day
or more old says so in the confirmation** and points at the Directory, which reads a
current scan, for anything that may have moved since.

The dry-run **stays on the import report** rather than opening the job it just made,
which is the one place this differs from every other action here. Opening a job clears
the row selection, and that selection is what arms **Post to Banner** — so navigating
would throw the plan away at the moment it became useful. The counts, the rows that end
an address or move a preferred flag, and any failures are written to the activity pane
where you are; the full report is in the job list to open whenever. Re-selecting the same
rows after reading it re-arms the button without re-running the dry-run, because the plan
is keyed to the rows rather than to the screen.

A live post does open its report — the arming is spent, and the report is the record.

Otherwise it behaves as the Directory action does: the dry-run is required, the live
button arms only for the selection it was run against, and changing the selection
disarms it.

### Purge deleted Entra object

When cloud check finds a deleted object holding a conflicting address. Gated by `allow_deleted_object_removal` and typed **PURGE** confirmation. Audit: `run_type: deleted_object_removal`.

## API

```
GET  /api/ad/users/search?q=...
GET  /api/ad/users/detail?dn=...&cloud_id=...
GET  /api/ad/users/create-template
POST /api/ad/users/plan-create
POST /api/ad/users/create
PUT  /api/ad/users/edit
POST /api/ad/users/heal-proxies
POST /api/ad/users/fill-ucid
POST /api/ad/users/rename
POST /api/ad/users/cloud-check
GET  /api/ad/users/auth-phone?dn=...|cloud_id=...
POST /api/ad/users/auth-phone
POST /api/ad/users/fix-cloud-alias
POST /api/ad/users/link-sync-anchor
POST /api/ad/users/diagnose-sync
POST /api/ad/users/remove-deleted-object
POST /api/notifications/sso-document
GET  /api/banner/student-email/status
POST /api/banner/student-email
POST /api/banner/student-email/batch
GET  /api/jobs/{job_id}/banner-candidates
```

## Config (`config.yaml`)

```yaml
user_editor:
  enabled: true
  onmicrosoft_domain: mvsu.onmicrosoft.com
  allow_rename: true
  allow_proxy_heal: true
  cloud_check_enabled: true
  allow_deleted_object_removal: false
  exo:
    enabled: true
    execution: winrm          # manual | winrm | local
    winrm_host: MVSU-AZURE.mvsu.edu
    app_id: "<app-registration-client-id>"
    certificate_thumbprint: "<cert-thumbprint-on-MVSU-AZURE>"
    organization: mvsu.onmicrosoft.com
```

## Hybrid address ownership (quick reference)

| Address | Owner | Fix via |
|---------|-------|---------|
| `SMTP:user@mvsu.edu` | On-prem AD | User editor heal / rename → sync |
| `smtp:user@mvsu.onmicrosoft.com` (MOERA) | Exchange Online | Fix cloud alias |
| `x500:...`, `SIP:...`, `SPO:...` | Exchange / Skype / SharePoint internal | Leave alone (preserved on heal) |

## Related

- Manual **Create user** — implemented in Users workspace (see form at bottom of tab); design history in [design/USER-CREATE.md](design/USER-CREATE.md)
- Batch stale onmicrosoft scan/fix: **AD Audit → Cloud alias audit**
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — common errors
- `app/transform/proxy.py`, `app/transform/exo_script.py` — core logic
