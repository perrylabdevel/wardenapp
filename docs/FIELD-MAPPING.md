# Field mapping — source CSV → Active Directory

## Source file format

The importer auto-detects **student** vs **staff** CSV layouts from the header row.

### Student export (SIS enrollment)

| Column | Required | Example | Notes |
|--------|----------|---------|-------|
| `ID` | yes | `201247742`, `V00195705` | Student ID → `extensionAttribute3` |
| `FNAME` | yes | `Lakeisha` | |
| `LNAME` | yes | `Hale` | |
| `UCID` | yes | `0A1B2C3D...` | → `extensionAttribute9` |
| `SCHOOL` | no | `adriana.gates@mvsu.edu` | Assigned `@mvsu.edu` email — used as mail/UPN when creating if not already in AD |
| `TERM` | no | `202710` | Parsed but not written to AD in v1 |
| `EXT` | no | `lhale1` | **Not used** — app derives `sAMAccountName` as `firstname.lastname` |
| `PHONE_AREA_CODE1`, `PHONE_NUMBER1` | no | `504`, `2757157` | Contact columns — carried through planning, reports, and the Jobs grid; not written to AD |
| `FINAID` | no | `adelynkirkland13@example.com` | **Personal email address.** Populated on ~93% of rows. Carried, not written to AD |
| `WORK1` | no | `Parentcontact22@example.net` | Work/alternate address, ~2% of rows. **Frequently a parent, guardian, or the person's own `@mvsu.edu` staff mailbox — not a reliable personal address.** See [design/ACCOUNT-CREATED-EMAIL.md](design/ACCOUNT-CREATED-EMAIL.md) |

`FINAID` and `WORK1` are projected by `communication_fields()` in `app/transform/source_parser.py`
and reach `PlannedRow`, the audit CSVs, and the Jobs grid. Nothing consumes them yet — they are
staged for the account-created notification email.

### Staff export (`emails.csv` style)

| Column | Required | Example | Notes |
|--------|----------|---------|-------|
| `ID` | yes | `201646050` | Employee ID → `extensionAttribute3` |
| `FIRST_NAME` | yes | `Zahir` | Maps to `givenName` |
| `LAST_NAME` | yes | `Azeem` | Maps to `sn` |
| `UCID` | yes | `0A1B2C3D...` | → `extensionAttribute9` |
| `EMAIL_ADDRESS` | no | `zahir.azeem@mvsu.edu` | Same role as student `SCHOOL` when `@mvsu.edu` |
| `JOB_TITLE`, `DEPARTMENT`, `EXT`, `LDP`, `SALT` | no | | Parsed into `raw` but not written to AD in v1 |

Personal/non-`@mvsu.edu` values in `EMAIL_ADDRESS` are ignored; the importer derives `firstname.lastname@mvsu.edu` instead.

The staff layout has **no personal-address column** — no `FINAID`, no `WORK1`. `communication_fields()`
runs on staff rows but returns empty strings, so staff cannot be notified at a personal address until
such a column is added upstream.

Other source columns are ignored in v1.

## Generated AD attributes

| AD attribute | Source / rule |
|--------------|---------------|
| `givenName` | `FNAME` |
| `sn` | `LNAME` |
| `displayName`, `name` | `{FNAME} {LNAME}` |
| `sAMAccountName` | `firstname.lastname` (lowercase, sanitized, ≤20 chars) |
| `userPrincipalName` | `{sAMAccountName local part}@{domain}` |
| `mail` | same as UPN |
| `extensionAttribute1` | `Student` (or `Staff` from config) |
| `extensionAttribute3` | `ID` |
| `extensionAttribute9` | `UCID` (omitted when blank) |
| `unicodePwd` | `{ID}@{F}{L}` uppercase initials |
| `c` | `US` (country code; `usageLocation` not in forest schema) |
| `msNPAllowDialin` | `TRUE` |
| `userAccountControl` | `512` (enabled) after password set |

### Compound names (two first or two last names)

When `FNAME` or `LNAME` contains multiple words (e.g. `Mary Jane`, `Smith Jones`):

| Field | Rule | Example |
|-------|------|---------|
| `givenName`, `sn`, `displayName` | Full source value preserved | `Mary Jane Smith Jones` |
| `sAMAccountName`, email local part | **First** given name + **last** surname | `mary.jones` |
| Password initials | First letter of first given + first letter of last surname | `@MJ` |

Preview flags: `COMPOUND_FIRST_NAME`, `COMPOUND_LAST_NAME` when applicable.

## Email domain

Configured in `config.yaml`:

```yaml
domains:
  student: mvsu.edu
  staff: mvsu.edu
```

**`@students.mvsu.edu` pilot (implemented):** when `student_identity_pilot.enabled`
is true and the row is on the allowlist, students get
`initial_lastname_number@students.mvsu.edu` instead of `firstname.lastname@mvsu.edu`.
See [design/STUDENTS-DOMAIN-PILOT.md](design/STUDENTS-DOMAIN-PILOT.md).

## sAMAccountName truncation example

`trezman.richardson` (18 chars) → fits.

Long names truncate before suffix reserve:

- Base: `christopher.williamson` (22 chars)
- Truncated to 17 chars (reserve 3 for suffix) → `christopher.willi`
- On collision → `christopher.willi1`

Email/UPN are **not** truncated to 20 chars.

## Password examples

| Student | ID | Password |
|---------|-----|----------|
| Lakeisha Hale | `201247742` | `201247742@LH` |
| Alexius McPherson | `V00195705` | `V00195705@AM` |
| JaNiya Brown | `V00193034` | `V00193034@JB` |

Initials use first character of normalized first/last name (Unicode combining marks stripped).

## Repairing accounts created outside Warden

**Getting the file:** Users → Directory, filter to the accounts you mean, then **Export for
import**. It writes the exact column names below, so the file can be filled in and handed
straight back to Preview. See
[USER-EDITOR.md](USER-EDITOR.md#filling-a-missing-ucid-from-an-import).

An account created by hand in ADUC often arrives missing attributes — most often **UCID
(`extensionAttribute9`)**. Re-run the source CSV through **Import → Preview** and the row will
now say what is missing instead of stopping at `DUPLICATE_ID`:

| Preview shows | Meaning |
|---|---|
| `SKIP` / `DUPLICATE_ID` | The account exists and every mapped attribute already matches |
| suggests `FILL`, flag `FILLABLE_GAPS` | Attributes are empty in AD and the source can supply them |
| suggests `UPDATE`, flag `ATTRIBUTE_CONFLICT` | AD holds a *different* value; UPDATE would overwrite it |

**`FILL` only writes attributes that are empty in AD.** It re-reads the account at write time and
skips anything already set, so a display name someone chose by hand survives. That makes it safe
across a batch you have not inspected row by row.

**`UPDATE` overwrites** every mapped attribute from the source. Use it when the manual account
has a *wrong* value rather than a missing one.

**Names are compared loosely; addresses are not.** Given name, surname and display name ignore
punctuation, accents and case, so `A’Layna` from the roster and `A'Layna` in AD are the same name.
`mail` and `userPrincipalName` are still compared exactly, because punctuation changes an address.

**Display-name variants are not reported as conflicts.** Warden derives `First Last`, so an
account holding `First M. Last`, a full middle name, or a suffix like `Jr` is treated as the same
name — that is a better display name, not drift. A different first or last name still flags. An
*empty* display name is still filled as normal. Note that choosing `UPDATE` will still normalize
the display name to the derived form without warning you; `FILL` never touches it.

Neither runs by itself: both default to `SKIP`, so you choose them per row — or set them across
every reviewable row at once with **Set reviewable rows to…** in the results toolbar. That control
only touches rows marked `NEEDS_REVIEW`, never a `READY` create.

`sAMAccountName` is never rewritten by either action; changing it breaks sign-in, and a roster
import is not the place to decide that.

Full design: [design/FILL-EXISTING.md](design/FILL-EXISTING.md).

## Legacy manual template

Previously built `AD_UPLOAD_TEMPLATE_*.csv` by hand. The app replaces that step — upload source export directly.

Template columns for reference:

`extensionAttribute1`, `extensionAttribute3`, `extensionAttribute9`, `givenName`, `sn`, `password`, `name`, `displayName`, `sAMAccountName`, `userPrincipalName`, `mail`, `UsageLocation`
