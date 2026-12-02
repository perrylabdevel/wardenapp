# Future feature — `@students.mvsu.edu` identity pilot

**Status:** implemented (Phases 1–4)
**Related:** `app/transform/names.py`, `app/transform/reconcile.py`, `app/services/import_service.py`, `config.yaml` (`domains`, `defaults.extension_attribute1`), [FIELD-MAPPING.md](../FIELD-MAPPING.md), [MIXED-BATCH.md](MIXED-BATCH.md), [NAME-LOOKUP.md](NAME-LOOKUP.md)

## Problem

Today student (and staff) accounts are planned as:

| Field | Current rule |
|-------|----------------|
| `sAMAccountName` | `firstname.lastname` (≤20, numeric suffix on collision) |
| `mail` / `userPrincipalName` | `{sam}@mvsu.edu` (or source-assigned `SCHOOL` / `EMAIL_ADDRESS`) |
| `extensionAttribute1` | **Either** `Student` **or** `Staff` from `user_type` |

That creates two operational pains:

1. **Shared `@mvsu.edu` namespace** — students and employees collide on the same mail/UPN space; dual-role people are awkward when the same campus ID can appear as both a student and a staff account.
2. **Single role attribute** — `extensionAttribute1` cannot express “this person is both” if MVSU ever needs one AD object (or clear tagging across two objects) for dual affiliation.

IT wants to **pilot ~20 hand-picked students** on a new student identity scheme, then expand if it works. The app should expose a clear **operator toggle**: legacy scheme vs pilot scheme. Leave the toggle off for normal imports; turn it on only while testing the ~20 (and keep it until the pilot looks solid with no surprises).

## Proposed student identity (pilot)

| Field | Pilot rule | Example (John Smith) |
|-------|------------|----------------------|
| Local part | `{first_initial}{lastname}{n}` — lowercase, sanitized | `jsmith1` |
| Increment | `n` starts at **1** on first allocation; next free integer if taken | `jsmith1`, then `jsmith2`, … |
| Domain | `students.mvsu.edu` | `jsmith1@students.mvsu.edu` |
| `userPrincipalName` | Assigned student identity — **always the login** | `jsmith1@students.mvsu.edu` |
| `mail` / primary SMTP | Same as UPN — **receives email** at this address | same |
| `sAMAccountName` | Prefer **same local part** as UPN (fits SAM ≤20 for typical names) | `jsmith1` |
| Password | **Unchanged** — `{ID}@{FInitial}{LInitial}` | unchanged |
| Dedup key | Still `extensionAttribute3` = source `ID` | unchanged |

**Login vs mail (non-negotiable):** operators and students **always sign in with the assigned UPN**. Mailbox primary address matches that UPN for new pilot creates. Secondary addresses (aliases) may receive mail but are never the login.

**Compound names:** keep today’s “primary” name tokens for the local part — first letter of primary given name + sanitized primary surname (last word of last name), matching password-initial / SAM token rules in `names.py`. Example: `Mary Jane Smith Jones` → base `mjones` → `mjones1@students.mvsu.edu`.

**Domain string:** `students.mvsu.edu`. **Confirmed:** on-prem AD and the Entra tenant already accept either UPN (`@mvsu.edu` or `@students.mvsu.edu`). Pilot users **will receive email** at the new `@students.mvsu.edu` address (EXO/routing for that domain is assumed ready with the tenant setup).

### Alignment with source `EXT`

Student CSV already has an optional `EXT` column (e.g. `lhale1`) that the app **ignores** today and derives `firstname.lastname` instead. Pilot naming is closer to that that style. Open question: whether pilot should **prefer source `EXT` when present and unique**, or always compute `{f}{lastname}{n}` in-app (recommended for v1 — deterministic and AD-authoritative).

## Dual-role attributes (`extensionAttribute1` / `2`)

### Current

```yaml
defaults:
  extension_attribute1:
    student: Student
    staff: Staff
```

One value per create; a dual-role person typically becomes **two** AD users (student OU + staff OU) that can still fight over `@mvsu.edu` mail.

### Proposed convention

| Attribute | Meaning | Pilot write |
|-----------|---------|-------------|
| `extensionAttribute1` | Student affiliation flag | Set to `Student` on **student** creates (pilot and legacy) |
| `extensionAttribute2` | Staff affiliation flag | Set to `Staff` on **staff** creates; leave empty on pure students |
| `extensionAttribute3` | Campus ID (unchanged) | source `ID` |
| `extensionAttribute9` | UCID (unchanged) | source `UCID` |

**Dual-role reality (two accounts):** student object has `ext1=Student`, staff object has `ext2=Staff` (and ideally does **not** overwrite `ext1` with Staff). Same `extensionAttribute3` may exist on both objects — reconcile and audit must treat that as **expected** when domains differ, not always as a hard error.

**Dual-role on one object (out of pilot scope unless IT requires it):** allow both `ext1=Student` and `ext2=Staff` on a single DN; importer would need an explicit “link affiliation” action. Not required for the 20-user mail pilot.

**Migration note:** existing staff users already have `extensionAttribute1=Staff`. A later cleanup job (or heal) can copy Staff → `extensionAttribute2` and clear/repurpose `extensionAttribute1` only after reporting. Do **not** mass-rewrite attributes in the pilot; only apply the new write rules on **new** creates / explicit pilot updates.

## Pilot control — toggle (primary UX)

Until the pilot is trusted, the tool must let the operator choose **per run** (or persist a default in Settings):

| Toggle state | Student identity used |
|--------------|------------------------|
| **Off** (default) | Today’s rules: `firstname.lastname@mvsu.edu` |
| **On** | Pilot rules: `jsmith1@students.mvsu.edu` (+ increment on collision) |

Suggested placement:

1. **Import workspace** — toggle near Student/Staff / dry-run, labeled e.g. **Use `@students.mvsu.edu` pilot naming**. Visible label + short helper text so it is obvious when the new scheme is active.
2. **Users → Create** — same toggle (or inherits Settings default) so manual creates match import.
3. **Settings** — optional persisted default (`student_identity_pilot.enabled`) so the Import toggle can start On or Off; Import can still override for one preview/import.

While the toggle is **On**, optionally restrict to an **allowlist of source IDs** (~20 hand-picks) so a full CSV cannot accidentally create everyone on the new domain. When the toggle is **Off**, ignore the allowlist entirely.

### Paste list import (pilot roster)

Operators will often receive a **plain-text roster** (email, spreadsheet copy, or notes) — not an source CSV. The pilot UI should accept a **paste box** that turns each line into a planned student row and runs the normal preview → dry-run → live import path with **pilot naming On**.

**Example input** (initial ~20 test students):

```
Tyler Crowell-V00191090

Porsha Vance-Dale-V00191273
Sidney Marshall-202354414
Kaiden Parks-V00195688

Mariah Reed-Jones-V00196042

Courtney Barrett-V00195682
I'Xyla Winters-202244443
Jamie Hunter-V00195343

Joyce Musoke-V00195543
Adriana Tyler-V00191278

Ja'la Douglas-202342278
Ka'Mira Nelson-V00195687

Te'Lana Lee-Ross-V00196073
Briana Block-V00195750
Keanna Cobb-202356889
```

#### Parse rules (v1)

1. Split on newlines; skip blank lines.
2. For each non-empty line, extract **campus ID** from the **right end**:
   - `V` + digits (e.g. `V00191090`), or
   - nine-digit numeric ID (e.g. `202354414`, `202342278`).
3. Everything before the separating hyphen is the **display name** (may contain spaces, apostrophes, and internal hyphens such as `Vance-Dale`, `Reed-Jones`, `Lee-Ross`).
4. Map name → `givenName` / `sn`:
   - Default: last whitespace-separated token = `sn`; remainder = `givenName` (compound first names stay together: `Te'Lana Lee-Ross` → given `Te'Lana`, sn `Lee-Ross`).
   - Flag `COMPOUND_SURNAME` when `sn` contains a hyphen.
5. `extensionAttribute3` = parsed ID (as-is, including leading `V` when present).
6. `UCID` empty unless a second ID column is added later.
7. Rows that do not match the ID suffix pattern → `PARSE_ERROR` (show line number + raw text).

**Do not** treat internal hyphens as ID boundaries — only the **final** `-{ID}` segment.

#### Import behavior

| Step | Behavior |
|------|----------|
| Paste → **Preview** | Build synthetic `SourceRow`-like records; run `plan_user_reconcile` with **pilot toggle On** |
| Allowlist | If `allowlist_only: true`, only IDs in `allowlist_ids` get pilot naming; others on the paste list → `SKIP` / `NOT_ON_ALLOWLIST` |
| Seed allowlist | **Import from paste** button can append parsed IDs into Settings allowlist (operator confirm) |
| Password | `{ID}@{FInitial}{LInitial}` per existing rules (`V00191090@TC`, `202354414@SM`, etc.) |
| Target OU | Student process OU from config (same as CSV import) |
| Audit | `run_type: import` with `source_files: []` and meta `input_mode: paste_roster` |

#### UX placement

- **Import workspace** — tab or sub-mode: **CSV file** | **Paste roster** (pilot).
- When **Paste roster** is active, show pilot toggle + textarea; hide file drop zone.
- Preview table matches CSV import (same columns/actions).

#### API sketch

```
POST /api/preview/paste-roster
{
  "names_text": "...",
  "user_type": "student",
  "student_identity_pilot": true,
  "email_domain": "students.mvsu.edu"
}

POST /api/import
{
  "planned_rows": [...],
  "dry_run": true,
  "student_identity_pilot": true,
  ...
}
```

Parser lives in `app/transform/paste_roster.py` (new); unit tests in `tests/test_paste_roster_parser.py`.

#### Initial pilot allowlist (reference)

Store in `config.yaml` when ready to run the first live pilot:

```yaml
student_identity_pilot:
  allowlist_ids:
    - V00191090   # Tyler Crowell
    - V00191273   # Porsha Vance-Dale
    - "202354414" # Sidney Marshall
    - V00195688   # Kaiden Parks
    - V00196042   # Mariah Reed-Jones
    - V00195682   # Courtney Barrett
    - "202244443" # I'Xyla Winters
    - V00195343   # Jamie Hunter
    - V00195543   # Joyce Musoke
    - V00191278   # Adriana Tyler
    - "202342278" # Ja'la Douglas
    - V00195687   # Ka'Mira Nelson
    - V00196073   # Te'Lana Lee-Ross
    - V00195750   # Briana Block
    - "202356889" # Keanna Cobb
```

Cross-check IDs against the authoritative roster before live create; paste import does not validate that the name matches an official export.

```
[ Import options ]
  ☐ Use students.mvsu.edu pilot naming     ← master switch
  Allowlist (when On): 2012…, 2024…        ← optional safety net
```

### Suggested control in `config.yaml`

```yaml
student_identity_pilot:
  enabled: false                    # Settings default for the UI toggle
  domain: students.mvsu.edu
  pattern: initial_lastname_number
  number_start: 1
  sam_matches_upn_local: true
  # When toggle is On and this is non-empty, only these IDs get pilot naming
  allowlist_ids: []
  # If true and allowlist is non-empty: other student rows stay on legacy naming even with toggle On
  allowlist_only: true
```

### Operator flow

1. Leave toggle **Off** for normal production imports.  
2. Turn toggle **On**, set allowlist to the ~20 IDs (or leave allowlist empty only if you intentionally want every student row in the file on pilot naming).  
3. **Preview** — pilot rows show `jsmith1@students.mvsu.edu`, flag `STUDENT_IDENTITY_PILOT`; if a legacy `@mvsu.edu` account already exists for that ID → **SKIP** / `NEEDS_REVIEW` (no silent rename).  
4. Dry-run, then live for the pilot set.  
5. Keep the toggle available until the pilot is solid; turn it Off anytime to fall back to legacy naming for subsequent work.

### What the pilot is *not*

- Mass rename of existing `@mvsu.edu` students (that is **Phase 4 migration**, after pilot success).
- Changing staff identity (`@mvsu.edu` / `firstname.lastname` stays for staff in this pilot).
- Using an alias as login — login remains the assigned UPN only.

## Later migration (existing `@mvsu.edu` → `@students.mvsu.edu`)

After the pilot succeeds, a dedicated migrate path (User editor and/or batch) will convert existing student accounts. Required behavior:

| Attribute | After migrate |
|-----------|----------------|
| `userPrincipalName` | New assigned identity, e.g. `jsmith1@students.mvsu.edu` — **login** |
| `mail` / primary SMTP (`SMTP:`) | Same as new UPN — primary mailbox address |
| Former `@mvsu.edu` address | Kept as a **secondary alias** (`smtp:john.smith@mvsu.edu` or whatever the old mail was) so mail to the old address still delivers |
| Other proxies / MOERA | Preserve/heal per existing proxy rules; do not drop the old `@mvsu.edu` alias |

Example:

- Before: UPN/mail `john.smith@mvsu.edu`
- After: UPN/mail `jsmith1@students.mvsu.edu`, alias `smtp:john.smith@mvsu.edu`
- Sign-in: always `jsmith1@students.mvsu.edu` (not the alias)

Pilot **new creates** do not need a `@mvsu.edu` alias unless one already existed; migration is what preserves the old address.

## Collision & reconcile rules (pilot rows)

| Situation | Behavior |
|-----------|----------|
| Base `jsmith` free → try `jsmith1` | Use `jsmith1` if SAM + UPN + mail free |
| `jsmith1` taken | Try `jsmith2`, … until free (respect SAM max length) |
| Same source ID already in AD with `@mvsu.edu` | **SKIP** / `NEEDS_REVIEW` — pilot does not auto-migrate; operator decides rename vs leave |
| Same source ID already on a **staff** account | Expected dual-role; student create still allowed if student SAM/UPN free; flag `DUAL_ROLE_ID` |
| Source `SCHOOL` is `@mvsu.edu` but row is allowlisted | Prefer **pilot identity** over `SCHOOL` for create (flag `IGNORES_SCHOOL_FOR_PILOT`) unless config says otherwise |
| Local part would exceed 20 chars | Truncate surname portion, keep trailing digits (same spirit as today’s suffix reserve) |

LDAP uniqueness checks: search `sAMAccountName`, `mail`, `userPrincipalName` (and optionally proxyAddresses) forest-wide before allocate.

## App areas to change (implementation sketch)

| Area | Change |
|------|--------|
| Import + Users UI | Master **toggle** (pilot vs legacy); optional allowlist editor; **paste roster** textarea (pilot) |
| `app/transform/paste_roster.py` | Parse `Name-{ID}` lines → synthetic source rows |
| `config.yaml` + Settings | Persist toggle default + domain + allowlist |
| Preview / import API | Accept `student_identity_pilot: true|false` (or read config) so each run is explicit |
| `app/transform/names.py` | `build_pilot_student_local(fname, lname, n)` + length helpers |
| `app/transform/reconcile.py` / planner | Branch: toggle On (+ allowlist rules) → pilot mail/SAM; else legacy |
| `app/ad/client.py` | Lookup helpers for “next free `jsmith{n}`” (or batch-load prefix matches) |
| Import preview flags | `STUDENT_IDENTITY_PILOT`, `DUAL_ROLE_ID`, etc. |
| User editor create | Same toggle as Import |
| Proxy / EXO / cloud check | Treat `students.mvsu.edu` as institutional primary; migration keeps old `@mvsu.edu` as `smtp:` alias; login = UPN only |
| Migrate action (Phase 4) | Set new UPN/mail/SAM; add former `@mvsu.edu` to `proxyAddresses`; sync-aware |
| AD / cloud audit | Optional filter “pilot domain”; dual-role ID not always a hygiene error |
| Docs | FIELD-MAPPING, AGENTS business rules (gated behind toggle) |

### Write path for extension attributes

On **student** create (pilot or legacy):

- `extensionAttribute1` = `Student`
- do **not** set `extensionAttribute2` (leave unset)

On **staff** create:

- `extensionAttribute2` = `Staff`
- stop writing `Staff` into `extensionAttribute1` (config change + code)
- optionally leave `extensionAttribute1` empty on new staff, or set only if already Student from a prior process (no auto dual-tag in v1)

## Phased delivery

### Phase 1 — Toggle + naming engine + dry-run preview

- Import/Users **toggle** (default Off) + config persistence  
- Optional allowlist when On  
- **Paste roster** parser + preview (no file required for pilot cohort)  
- `build_pilot_student_local` + uniqueness loop  
- Preview/dry-run so the ~20 can be validated with no live write  

### Phase 2 — Live create while toggle On

- Import + manual Users create  
- Write `ext1=Student`; staff path writes `ext2=Staff`  
- Audit trail flags  

### Phase 3 — Dual-role + reporting

- Reconcile awareness of same ID on student `@students…` + staff `@mvsu.edu`  
- Jobs / audit badges  

### Phase 4 — Migrate existing students (after pilot looks clean)

- Select legacy `@mvsu.edu` students → assign new `jsmith{n}@students.mvsu.edu` UPN/mail/SAM  
- **Add previous `@mvsu.edu` as `smtp:` alias** (required) so old mail keeps working  
- Login remains the **new assigned UPN** only  
- Dry-run + live; EXO/proxy heal if cloud still holds the old primary  
- Broader rollout; eventually toggle can become the new default (or go away)  

### Phase 4b — Directory batch + advance notice (implemented)

Users → Directory selection bar, for the whole-student-body switch:

1. **Dry-run address notice** — reads each selected account and reports the address and username it
   *would* be told, sending nothing. **Send address notice** mails it to the account's current
   (`@mvsu.edu`) mailbox, optionally naming the switch date, and **reserves** that address
   (`data/audit/pilot-identity-reservations.json`). Gated by `notifications.pilot_migration_notice.enabled`.
2. **Dry-run migrate** — plans every row; **Migrate to @students** is armed only behind a dry run of
   the same selection. "Only notified" (on by default) skips students who were never sent the notice.
3. A reserved address is assigned exactly. If someone else took it since, the row is `CONFLICT` and
   nothing is written — re-send the notice to give that student a new address first. Imports skip
   addresses promised to someone else.
4. With `allowlist_only: false` the allowlist no longer limits who may migrate.

After a live migration, send the SSO handout from the job report to confirm the new sign-in.

### Phase 4c — Licences survive the switch (implemented)

A migration rewrites UPN, mail, sAMAccountName and proxyAddresses in **one** LDAP modify (as two,
a failure between them left the new UPN beside the old primary SMTP). What that does to a student's
M365 licence depends on where the licence comes from, and Warden reads it per account rather than
assuming (`app/transform/pilot_license_guard.py`):

| Licence source | After the rename |
|---|---|
| Assigned directly to the user | Kept — it is on the user object |
| Static group | Kept — membership is a list, not a rule |
| Dynamic group, rule reads none of UPN / mail / proxyAddresses / onPremisesSamAccountName | Kept |
| Dynamic group whose rule reads one of those | **Dropped** once AD Connect syncs — so the row is held back as `LICENSE_AT_RISK`, naming the group and attribute |
| A group Warden cannot read, or licences it cannot read at all | Held back as `LICENSE_AT_RISK` — "could not check" is not "safe" |

Before any write the run also checks the tenant: `students.mvsu.edu` must be a **verified** domain
with the Email service, or AD Connect gives every migrated student an `@…onmicrosoft.com` sign-in.
A live run is refused until it is; a dry run still runs and names the problem
(`PILOT_DOMAIN_NOT_READY`). Each row records `licenses_before` (SKU and source).

**Verify in Entra** (Jobs → a live `user_pilot_migration` report) re-reads every `MIGRATED` account:
`VERIFIED` (new sign-in synced, every licence still held), `NOT_SYNCED_YET` (Entra still shows the
old UPN — sync, then verify again), `LICENSE_MISSING` (names the SKU it lost), `NO_CLOUD_ACCOUNT`,
or `VERIFY_FAILED`. Counts land on the summary as `VERIFY_*` badges, which filter the grid.

**The onmicrosoft alias.** Exchange Online makes a mailbox's `@mvsu.onmicrosoft.com` address from the
mailbox alias when the mailbox is created and does not regenerate it on a rename, so a migrated
student keeps `Nora.Pruitt@mvsu.onmicrosoft.com` and has none for `npruitt1`. The old one is
**kept** — the cloud check shows it as `kept`, heal preserves it, and no alias fix removes it
(`is_pilot_legacy_cloud_alias`). Verify records `alias_status` per synced row (`OK` / `MISSING`,
with the address in `alias_add`) and `ALIAS_MISSING` on the summary; it does not change
`verify_status`, because mail delivery and sign-in do not depend on it. **Add missing aliases** on
the same report (`POST /api/jobs/{job_id}/fix-pilot-aliases`, `cloud.remediate`, dry run first)
adds exactly those addresses through the cloud alias batch fix — plans built server-side from the
report, add-only, `ad_audit.cloud_alias.batch_max` per EXO job — and stamps `ALIAS_ADDED`.

### Rollout runbook — switching the student body

1. **Tenant:** `students.mvsu.edu` verified, Email enabled. Warden refuses a live migration otherwise.
2. **Licence rules:** if a student licence comes from a dynamic group, its rule must not read
   UPN, mail or proxy addresses (key it on `extensionAttribute1` or `extensionAttribute4`). The
   migration dry run lists every student it would hold back as `LICENSE_AT_RISK` and why — fix the
   rule, then re-run the dry run until there are none.
3. **New accounts:** set `student_identity_pilot.enabled: true` at switch-over, or imports keep
   creating `@mvsu.edu` students after everyone else has moved.
4. **Notice:** Directory selection → *Send address notice* (reserves each address).
5. **Migrate** in slices of up to `migration_bulk_max` (250): dry run, then live with *Run AD sync*.
6. **Verify:** once the sync has run, Jobs → the migration report → **Verify in Entra**. Repeat until
   nothing reads `NOT_SYNCED_YET`. Re-license any `LICENSE_MISSING` row from the Licensing workspace
   and stop to fix the group rule before the next slice. If the summary shows `ALIAS_MISSING`,
   **Add missing aliases** (dry run, then live).
7. **Banner:** *Post to Banner* from the same report (GOREMAL gets the new address).
8. **Handout:** *Send SSO document* from the same report, to the new campus address.

### Infrastructure (done / in scope)

- On-prem + Entra already accept either UPN (`@mvsu.edu` or `@students.mvsu.edu`).
- Pilot accounts **receive email** at `@students.mvsu.edu` (primary SMTP = UPN).
- Migration keeps `@mvsu.edu` as an alias for delivery continuity; it is not used for login.

## Safety

- Toggle **Off** by default — normal imports unchanged.  
- Optional `allowlist_only` when On — limits blast radius to the ~20.  
- Dry-run before live for the pilot set.  
- Do not change password formula or `extensionAttribute3` semantics.  
- Do not delete or disable the old `@mvsu.edu` account automatically if one exists for the same ID.

## Defaults if we do not get more input

| Topic | Default for v1 |
|-------|----------------|
| Domain | `students.mvsu.edu` (accepted in AD + Entra already) |
| Login | Always assigned UPN |
| Primary mail | Same as UPN (pilot creates receive mail there) |
| Post-migrate old `@mvsu.edu` | Secondary `smtp:` alias only |
| SAM | Same as UPN local part (`jsmith1`) |
| Source `SCHOOL` when toggle On | Prefer pilot identity over `SCHOOL` |
| Dual-role accounts | Treat student vs staff objects independently |
| Existing `@mvsu.edu` student with same ID | SKIP / review during pilot; migrate path later |

## Success criteria (pilot)

- Operator can flip a **toggle** and preview/create `jsmith1@students.mvsu.edu`-style identities; flip it Off and behavior returns to today’s rules.  
- With allowlist, only the ~20 are affected while toggle is On.  
- Live create for those IDs succeeds; they can sign in and receive mail at the new UPN; AD sync + licensing still work.  
- New staff creates write Staff on `extensionAttribute2`, not `extensionAttribute1`.  
- Dual-role IDs do not block student pilot creates solely because a staff account shares `extensionAttribute3`.  
- Migration (Phase 4): new UPN for login/primary mail; former `@mvsu.edu` retained as alias.  

## Related

- [FIELD-MAPPING.md](../FIELD-MAPPING.md) — current `firstname.lastname@mvsu.edu` rules; source `EXT` unused today  
- [MIXED-BATCH.md](MIXED-BATCH.md) — student vs staff batch routing  
- [NAME-LOOKUP.md](NAME-LOOKUP.md) — read-only name paste (no import); share delimiter/parsing ideas  
- [USER-CREATE.md](USER-CREATE.md) — manual create should share pilot planner  
- [UPN-Standardization-Internal-Discussion.md](../UPN-Standardization-Internal-Discussion.md) / SOW (repo root) — broader UPN program context if present  
