# Bulk licensing — a roster of campus IDs, one license

**Where:** the **Licensing** workspace (its own tab)
**Endpoints:** `GET /api/licensing/skus`, `POST /api/licensing/roster/preview`, `POST /api/licensing/assign`
**Jobs:** `license_roster` (the preview), `license_assign` (the write)
**Permission:** `license.manage` throughout; a live assign also needs `write.execute` and a typed `ASSIGN`

## What it is for

Warden could already license accounts it had just created, as the last step of an import.
This is the other half: a list of people who already exist, sent by a department as a
spreadsheet, who need one specific license.

```
ID          Full Name              First Name   Middle Name   Last Name      Type
202145017   Zander Boyden         Zander                    Boyden         MCIS Major
202146400   Temitope Oladipupo   Temitope                    Oladipupo   MCIS Major
202244961   Tyler Patterson        Tyler                      Patterson      MCIS Major
```

Only the **ID** column is read — `extensionAttribute3`, this app's primary dedup key. The
names come along so a mismatch is visible; `Type` is the department's word and Warden does
not act on it.

**Both ID forms are accepted**: `202145017` and `V00189207`. Both are live here — the student
identity pilot's allowlist in `config.yaml` carries one of each — and a `V` prefix is
case-folded, so `V00196533` and `v00196533` are one person and one row rather than two.

## Using it

1. **Pick the license.** The dropdown is the tenant's own subscription list, by the name a
   licensing page uses — *Office 365 A3 for students use benefit*, not
   `ENTERPRISEPACKPLUS_STUUSEBNFT` — with seats shown: `60 of 100 free`.
2. **Upload the roster**, or paste a column of IDs. CSV, TSV and a bare list all work; the
   delimiter is read from the header line and a UTF-8 BOM or a cp1252 export is handled.
3. **Preview.** Read-only. Every ID is resolved to an account and given a verdict.
4. **Tick the rows** you want and use the action bar. Dry run is the tray's mode; a live run
   needs the typed `ASSIGN`.

## What the preview can say

| Verdict | Meaning |
|---|---|
| `READY` | One AD account, present in Entra, without this license. The row a run acts on |
| `ALREADY_ASSIGNED` | Nothing to do; kept in the report so the roster is fully accounted for |
| `NOT_FOUND` | No AD account carries that campus ID |
| `AMBIGUOUS` | **Two or more accounts share the ID.** Never guessed — that is a `DUPLICATE_EXT3` finding for the AD audit, and picking one here would license whichever sorted first |
| `NO_CLOUD_USER` | The AD account exists but has not reached Entra. Run a sync and preview again |
| `NO_UPN` | The AD account has no UPN or mail to match on |
| `NEEDS_GROUP_MOVE` | The license is carried by a dynamic group and Warden can read its rule. The row names the attribute and value that move the account — see **Move licence group** below |
| `GROUP_MOVE_PENDING` | The attribute is already right; the license has not followed yet. A sync cycle and a rule evaluation are still owed |
| `GROUP_LICENSED` | **The account already holds a license from a group.** A direct assignment cannot win here: if the two SKUs' service plans are mutually exclusive Graph refuses the add, and no user-level call can remove a group-inherited license. The account has to move between groups |
| `LOOKUP_FAILED` | AD or Graph refused the read; the row carries the error |
| `INVALID_ID` / `NO_ID` / `DUPLICATE` | Roster lines that carry no usable ID, or repeat one |

Unusable lines are **reported, not dropped**. A line silently skipped is a person who never
gets a license and never appears in a report.

Only `READY` and `ALREADY_ASSIGNED` rows can be selected for an assignment; the endpoint
refuses the others by name even if the request is made directly.

### Replace & assign

When the blocker is a licence the account holds **directly** — no group involved — the action
bar's **Replace & assign** swaps them in one call. It is evidence-based rather than
predictive: the first attempt is what identifies the conflict, since Microsoft publishes no
exclusivity table, and only the licences named in Graph's own refusal are removed. A licence
held through a group is never removed, however clearly it is named, because no user-level call
can remove one.

## Group-based licensing

If licenses at your install are delivered by **dynamic groups**, a direct assignment is the
wrong lever and this feature will say so rather than fail per row. Two facts drive that:

* **Membership of a dynamic group cannot be changed through any API.** Graph refuses an add
  or a remove — the membership rule owns it. The only lever is the attribute the rule reads.
* **A group-inherited license cannot be removed on the user.** So when Graph answers
  `service plans … are mutually exclusive`, the blocking license is not something Warden can
  clear; the account must stop matching the old group's rule.

`GET /api/licensing/dynamic-groups` lists every dynamic group that carries a license, with
the rule that fills it, split into rules Warden can read as one attribute and one value and
rules it cannot. A compound rule is reported unparsed and never acted on: one attribute write
cannot satisfy it with confidence, and a wrong write moves somebody into the wrong license.

### Move licence group

When the chosen license is carried by a dynamic group with a readable rule, the preview turns
`GROUP_LICENSED` into **`NEEDS_GROUP_MOVE`** and states the write:

> Set extensionAttribute2 to 'A3Student' (currently 'A1Student') — that is what puts this
> account in Lic-A3-Students and takes it out of Lic-A1-Students.

The **Move licence group** action then writes that attribute, through the user editor's own
edit path (validated, logged, dry-runnable). It is a separate action from Assign because it
is a different write with a different ending.

Three things follow it, none of them Warden's: AD Connect syncs the attribute, the group
re-evaluates its rule, and group-based licensing acts. So a live run reports **`QUEUED`**, not
assigned, and the way to confirm is to preview the roster again later. A row whose attribute
is already correct but whose license has not arrived reads `GROUP_MOVE_PENDING`, and says
**which of the two waits it is in** by comparing the on-prem value with Entra's copy:

* *"…is 'A3' on-prem but Entra still reads nothing, so the change has not synced yet"* — owed
  by AD Connect. If it persists, the export is failing rather than slow; check
  **AD Audit → Sync health**.
* *"…is 'A3' on-prem and in Entra, so AD Connect has carried it"* — owed by the group's rule
  evaluation and group licensing. Nothing left to write.

**When a group carries the license, no row is offered a direct assignment** — not even one
that looks otherwise ready. Assigning directly there hands out a license the group is about to
hand out too, leaving the account holding it from two sources.

Two guards worth knowing:

* **One value per run.** A selection needing two different writes is refused — two license
  outcomes under one confirmation is not a batch, it is two batches.
* **Attributes Warden owns, minus the ones that mean something else.** Only
  `extensionAttribute2` is writable for a licence move. `extensionAttribute1` (user type),
  `extensionAttribute3` (campus ID) and `extensionAttribute9` (UCID) are refused **by name and
  with the reason** — a licence decision is not allowed to rewrite an identity fact. A rule
  reading `department` or `accountEnabled` is refused too: those belong to HR and to the
  account lifecycle.

  This is not hypothetical. MVSU's *Office 365 A1 for students* group keyed on
  `(user.extensionAttribute1 -eq "Student")`, and dropping a student out of it by changing that
  field would tell import, reconcile, the audits and the non-person filter that they are no
  longer a student. **A licence group should key on a field that only means licensing.**

### The rule pair to aim for

`extensionAttribute4` exists for this and nothing else — AD ships fifteen, AD Connect syncs
them all, and Warden used only 1, 2, 3 and 9:

```
A1:  (user.extensionAttribute1 -eq "Student") -and (user.extensionAttribute4 -ne "A3")
A3:  (user.extensionAttribute1 -eq "Student") -and (user.extensionAttribute4 -eq "A3")
```

One write — `extensionAttribute4 = "A3"` — moves a student across. The A1 rule stops holding
the moment it is set, so the old licence releases itself and the mutually-exclusive refusal
never happens. Nothing about who the person is changes.

The A3 rule can drop its user-type clause — `(user.extensionAttribute4 -eq "A3")` alone —
when staff need the licence too. That is simpler for Warden, not harder: a single equality is
the shape it plans best, and the releasing is done by the **exclusion on the group being
left**, not by the target rule.

Which is the thing to get right: **every licence group that could still match needs the
exclusion.** A faculty A1 group keyed only on `(user.extensionAttribute1 -eq "Staff")` has
nothing to stop it matching once the marker is set, so a staff member would hold both and
Entra would refuse the pair — the original error, one population over. The preview names such
a group per account as still matching, before the write.

Warden reads that shape directly. For an `-and` of equalities it checks the clauses it can
read, and where exactly one is outstanding **that clause is the write** — "is a student"
already holds and is left alone. Two outstanding clauses is refused rather than half-applied:
the other one is usually an identity fact. An `-or` is never reasoned about clause by clause,
because breaking one branch says nothing about the other.

The two rules also have to be **mutually exclusive**. If the old rule still matches after the
attribute changes, the account keeps the old license and the new one goes on being refused —
the preview names the groups that will still match, so that is visible before the run.

## Seats

The preview compares what is ready against what the subscription has left and raises
`LICENSE_SEATS_SHORT` when the roster is bigger. That is a decision to make before the run,
not a failure to discover during it — a batch that exhausts a subscription assigns until it
runs out and fails the rest. The confirmation dialog repeats the shortfall, and the picker
re-reads seat counts after every live run.

## What actually writes

`app.azure.licensing.assign_license_for_user` — the same function the import path uses. It
sets `usageLocation` when the account lacks it, refuses to double-assign, and retries the
race where a freshly-set location has not settled. There is deliberately no second
implementation here: one write path per operation is the rule that keeps this correct.

## Configuration

```yaml
licensing:
  enabled: true          # the whole feature is off without this
  usage_location: US     # set on accounts that lack one
  roster_max: 2000       # IDs one upload may resolve
  assign_max: 500        # accounts one write may license
```

The `licensing.student` / `licensing.staff` SKUs are unrelated — those are the defaults the
**import** path assigns. Roster licensing always uses the license chosen on screen.

## Why it is not an AD Audit mode

It was one until 2026-08-13, and it did not belong there. Every audit mode reads the
directory, finds problems, and offers a repair on what it found; this reads a spreadsheet
somebody sent and **writes licences** — the rows are not problems discovered, they are a
request being fulfilled. The give-away was in the markup: it was the one mode that did not
use the scan toolbar, because it was not scanning.

The workspace is source + results with **no inspector**, the same two-pane shape as Jobs.
Every verdict already resolves to one prose `details` line built to be read in the grid, and
the thing a resolved row points at is a person — which is the Users workspace. A licensing
job opened from Jobs lands here rather than in AD Audit.

## Reports

Both jobs land in Jobs with their own columns: roster line number, both names (the
department's and AD's, with `name_mismatch` when they disagree), the resolved account, the
license, and the verdict. The CSV export carries the same, so a report can go back to
whoever sent the list.
