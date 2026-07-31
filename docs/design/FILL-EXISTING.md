# Filling gaps on accounts created outside Warden

> **Implemented** (2026-07). Operator guide: [FIELD-MAPPING.md](../FIELD-MAPPING.md) and the
> Import workspace.

**Status:** implemented — `FILL` action, ID-match drift detection, bulk action setter.
**Related:** `app/transform/reconcile.py`, `app/ad/client.py`, `app/services/import_service.py`,
[FIELD-MAPPING.md](../FIELD-MAPPING.md)

## Problem

Accounts get created in Active Directory Users and Computers by people who are not using
Warden, and they arrive missing attributes — most often **UCID (`extensionAttribute9`)**, but
also `extensionAttribute1`, display name, or a correctly derived mail address.

The obvious repair is to re-run the source CSV through Import and let it fill the blanks. That
did not work, because `_suggest_action_and_status` treated an ID match as a dead end:

```python
if ad_by_id:
    if ad_id == source_id:
        return RowAction.SKIP, RowStatus.DUPLICATE_ID, ...   # no way past this
```

If whoever created the account got the student ID right — the likeliest case, since it is the
field they were told to set — the row came back `SKIP / DUPLICATE_ID` and the operator had no
option to write the missing attributes. Nothing in the preview grid could override it.

The failure is quiet in a bad way. `DUPLICATE_ID` reads as *"already handled"* when what it
actually means is *"an account exists and I will not tell you whether it is correct."*

Two lesser faults in the same area:

- **Duplicate risk.** If the manual account also used a different mail spelling, no branch
  matched at all and the row suggested `CREATE`, producing a second account for one person.
- **Batch friction.** The reconcile action is a per-row `<select>` with no bulk setter, so
  repairing thirty accounts meant thirty dropdowns.

## Goals

1. An ID match reports **what differs**, rather than swallowing the row.
2. A safe repair that **only writes empty attributes** and cannot overwrite deliberate edits.
3. Keep the existing `UPDATE` for the case where the source really is authoritative.
4. No new way to write to AD without an explicit operator choice.
5. Make a thirty-row repair a two-click operation.

## Non-goals

- Automatic repair. Nothing here writes without the operator selecting an action per run.
- Reconciling attributes Warden does not own (`description`, group membership, manager).
- Merging two accounts that turn out to be the same person. That stays manual.

---

## FILL versus UPDATE

The distinction is the whole design:

| Action | Writes | Use when |
|--------|--------|----------|
| `FILL` | Only attributes **currently empty** in AD | Someone created the account by hand and missed fields |
| `UPDATE` | Every mapped attribute, overwriting | The source export is authoritative and AD has drifted |

`FILL` cannot overwrite anything. It re-reads the account at write time and skips every
attribute that already holds a value, so a display name someone deliberately set by hand
survives a fill. That property is what makes it safe to run across a batch of rows an operator
has not individually inspected — which is exactly how it will be used.

`UPDATE` keeps its existing meaning and its existing risk. It is still the right answer when the
manual account has a *wrong* value rather than a missing one.

### Attributes in scope

The ones `ADClient.update_user` already maps, i.e. those Warden owns:

`givenName`, `sn`, `displayName`, `mail`, `userPrincipalName`, `extensionAttribute1`,
`extensionAttribute3`, `extensionAttribute9`, and usage location (`usageLocation` / `c`).

`sAMAccountName` is deliberately excluded. Changing it on a live account breaks sign-in, and a
roster import is not the place to decide that.

## What an ID match now reports

When the source ID matches an existing account, the row is compared field by field and lands in
one of these states:

| Everything matches | `SKIP` / `DUPLICATE_ID` | Unchanged from before |
| Any gaps (AD empty, source has a value) | suggests `FILL` / `NEEDS_REVIEW`, flag `FILLABLE_GAPS` | The manual-creation case |
| Conflicts *and* gaps | still suggests `FILL`, flags `FILLABLE_GAPS` + `ATTRIBUTE_CONFLICT` | Fill the blanks; the conflict is reported but untouched |
| Conflicts only (nothing to fill) | suggests `UPDATE` / `NEEDS_REVIEW`, flag `ATTRIBUTE_CONFLICT` | Overwriting is the only useful action |

**Gaps win the recommendation, even alongside a conflict.** The first cut had any conflict steer
the suggestion to `UPDATE`, which was wrong in practice: an account made by hand almost always
differs on something cosmetic — a display name carrying a middle initial that the derived value
lacks — so the `FILL` suggestion disappeared on precisely the rows that needed it. `FILL` cannot
overwrite, so a conflict is never a reason to steer away from it. The conflict is still reported,
with a note that `FILL` will leave those attributes alone.

The message names the fields, so the preview says *"UCID, extensionAttribute1 empty in AD"*
rather than leaving the operator to diff two screens. Conflicts also quote the AD value —
*`display name (AD: "Marcus T. Davis")`* — because "differs" alone is not enough to decide on.

### Names are compared as names, not as strings

`givenName`, `sn` and `displayName` are compared with punctuation, accents and case folded away.
A roster carrying `A’Layna` (U+2019, as Banner and Excel produce it) against an account reading
`A'Layna` (U+0027) is one person typed through two systems, and reporting it wasted the operator's
attention on nothing. `O'Neil` vs `ONeil`, `José` vs `Jose`, and `Smith-Jones` vs `Smith Jones`
fold the same way.

**`mail` and `userPrincipalName` are deliberately excluded** from this and stay exact. In an
address, punctuation *is* the value — `a.layna.hollis@` and `alayna.hollis@` are two different
mailboxes, not two spellings of one.

A genuinely different name still conflicts, and so does a given name where AD holds
`First M` against a source `First` — that is extra content rather than different typing, and it
needs its own decision rather than being folded away silently.

### Display-name variants are not conflicts

Warden derives `First Last`. An account created by hand very often carries `First M. Last`, the
full middle name, or a generational suffix. That is a *better* display name than the derived one,
so treating it as drift produced false positives in bulk — on one real 1081-row roster it accounted
for 65 of the 148 conflicts, and made 19 accounts look like they needed review when nothing was
wrong.

`display_names_compatible()` treats two names as the same person when the first and last tokens
agree, ignoring case, punctuation, and generational suffixes; anything between them is extra
detail. A different first or last name is still a real conflict.

Two boundaries worth keeping in mind:

- **An empty display name is still a gap**, so `FILL` populates it as before. Tolerating variants
  only affects the non-empty case.
- **`UPDATE` still normalizes display name** to the derived value, and no longer warns that it
  will. That is the deliberate cost of removing the noise; `FILL`, the action this workflow
  actually uses, never touches an existing value.

The same tolerance is **not** applied to `givenName`, where a hand-made account may hold
`First M`. That needs its own rule and its own decision, since a differing given name can equally
mean a nickname or a genuinely wrong name.

### An ID on the wrong account is never offered a write

Both halves of the name disagreeing is not attribute drift — it says the student ID may be sitting
on somebody else's account. A real roster turned up seven, including ID `V00190323` on an account
named *Philip Georgiou* while the source said *Callie Jordan-Pierce*, and one on an account
literally named *Johnny Doe*. Warden previously suggested `UPDATE` for these, which would have
renamed a real person into someone else's identity.

Those rows now carry `POSSIBLE_IDENTITY_MISMATCH`, name both identities in the message, and
suggest **`SKIP`** — no write is recommended at all. A single differing name is still ordinary
drift: a surname change on marriage is a rename, not a wrong account.

### Pilot-domain accounts are not mail drift

An account already on `student_identity_pilot.domain` (`@students.mvsu.edu`) is one Warden itself
migrated. The roster derives the legacy `@mvsu.edu` address, so the two differ by design, and
reporting it invites an `UPDATE` that would rewrite the UPN and break that student's sign-in.
`mail` and `userPrincipalName` on the pilot domain are therefore not treated as conflicts. Any
other address difference still is.

**Known gap:** the same pilot address in the source `SCHOOL` column is still rejected by
`institutional_email()`, which only accepts the configured institutional domain — hence the
*"Ignoring non-institutional SCHOOL: cbarrett1@students.mvsu.edu"* message. That only affects which
address a **create** would derive, not the conflict reporting above, but it should be fixed by
accepting the pilot domain as institutional.

**Suggested is not selected.** `default_action()` already forces `UPDATE` and `LINK` to default
to `SKIP`; `FILL` joins them. A suggestion changes what the dropdown recommends, never what
runs. Live import still writes only what the operator explicitly chose.

## Bulk action setter

The preview toolbar gains **Set reviewable rows to…**, which applies one action to every row
currently showing `NEEDS_REVIEW`. It respects the visible filter, so a filtered view sets only
what is on screen.

It deliberately does **not** touch rows with other statuses. A bulk control that could flip a
`READY` create into an `UPDATE` is a foot-gun; this one only operates on the rows that were
already asking for a decision.

## Safety properties

Worth stating plainly, because this is the live import path:

- **A dry run reports the real plan, per row.** It reads each target account and computes the
  same attribute set the live run would (`update_user(..., plan_only=True)`), writing
  `attributes_written` and a message reading *"Would write: displayName, extensionAttribute9"* —
  or *"Would write nothing"* when every mapped attribute is already populated. The first cut only
  stamped `DRY_FILL` and computed nothing, which made the rehearsal useless for deciding whether
  to proceed. If AD is unreachable the dry run degrades to naming the actions rather than
  failing.
- `FILL` re-reads the account inside the write transaction rather than trusting the preview.
  A preview from ten minutes ago cannot cause an overwrite if someone edited the account since.
- An empty source value never clears an AD attribute, under either action — `set_attr` skips
  blanks. Import cannot be used to blank a field.
- Every row records which attributes were written, so the job report answers "what did this
  actually change?" without re-reading AD.
