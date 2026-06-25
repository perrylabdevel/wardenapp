# Field mapping — Argos CSV to Active Directory

## Source file format

Argos export columns used by the importer:

| Column | Required | Example | Notes |
|--------|----------|---------|-------|
| `ID` | yes | `201247742`, `V00195705` | Student ID → `extensionAttribute3` |
| `FNAME` | yes | `Lakeisha` | |
| `LNAME` | yes | `Hale` | |
| `UCID` | yes | `0A1B2C3D...` | → `extensionAttribute9` |
| `SCHOOL` | no | `adriana.gates@mvsu.edu` | Assigned `@mvsu.edu` email — used as mail/UPN when creating if not already in AD |
| `TERM` | no | `202710` | Parsed but not written to AD in v1 |
| `EXT` | no | `lhale1` | **Not used** — app derives `sAMAccountName` as `firstname.lastname` |

Other Argos columns (address, phone, email in `SCHOOL`/`WORK1`) are ignored in v1.

## Generated AD attributes

| AD attribute | Source / rule |
|--------------|---------------|
| `givenName` | `FNAME` |
| `sn` | `LNAME` |
| `displayName`, `name` | `{FNAME} {LNAME}` |
| `sAMAccountName` | `firstname.lastname` (lowercase, sanitized, ≤20 chars) |
| `userPrincipalName` | `{sAMAccountName local part}@{domain}` |
| `mail` | same as UPN |

### Compound names (two first or two last names)

When `FNAME` or `LNAME` contains multiple words (e.g. `Mary Jane`, `Smith Jones`):

| Field | Rule | Example |
|-------|------|---------|
| `givenName`, `sn`, `displayName` | Full Argos value preserved | `Mary Jane Smith Jones` |
| `sAMAccountName`, email local part | **First** given name + **last** surname | `mary.jones` |
| Password initials | First letter of first given + first letter of last surname | `@MJ` |

Preview flags: `COMPOUND_FIRST_NAME`, `COMPOUND_LAST_NAME` when applicable.
| `extensionAttribute1` | `Student` (or `Staff` from config) |
| `extensionAttribute3` | `ID` |
| `extensionAttribute9` | `UCID` |
| `unicodePwd` | `{ID}@{F}{L}` uppercase initials |
| `c` | `US` (country code; `usageLocation` not in forest schema) |
| `msNPAllowDialin` | `TRUE` |
| `userAccountControl` | `512` (enabled) after password set |

## Email domain

Configured in `config.yaml`:

```yaml
domains:
  student: mvsu.edu
  staff: mvsu.edu
```

Future: `student.mvsu.edu`, `staff.mvsu.edu`.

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

## Legacy manual template

Previously built `AD_UPLOAD_TEMPLATE_*.csv` by hand. The app replaces that step — upload Argos export directly.

Template columns for reference:

`extensionAttribute1`, `extensionAttribute3`, `extensionAttribute9`, `givenName`, `sn`, `password`, `name`, `displayName`, `sAMAccountName`, `userPrincipalName`, `mail`, `UsageLocation`
