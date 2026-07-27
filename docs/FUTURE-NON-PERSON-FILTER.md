# Future feature — non-person account filter (audit hygiene)

> **Implemented** (2026-07). AD Audit and Full cloud audit share one classifier in `app/transform/person_classify.py`, configured under `ad_audit.non_person` (config.yaml or Settings UI): silent exclude with a `NON_PERSON_EXCLUDED` summary count, or report mode that tags `NON_PERSON` rows. This file is the original design spec.

**Status:** implemented (Phase 1 explicit rules + Phase 2 name-alignment heuristic, vendor prefixes, report mode. Deferred: Phase 3 per-run "include non-person" override and `person_classification`/`exclusion_reason` CSV export columns; Phase 4 alias-audit/name-lookup/import-planner integration; `description`/`adminDescription` deny patterns — the LDAP scan does not fetch `description`)  
**Tracked in:** #3  
**Related:** `app/transform/person_classify.py` (classifier), `app/ad/audit_analyze.py`, `app/transform/cloud_audit_analyze.py`, `app/transform/names.py`, `app/ad/client.py` (`exclude_machine_accounts`), AD Audit + Full cloud audit workspaces.

## Problem

AD Audit and Full cloud audit are meant to help operators triage **people** — students, staff, vendors with human names, cloud-only mailboxes that look like users. Today the scans are broad:

| What we already skip | What still floods findings |
|----------------------|----------------------------|
| Machine accounts (`sAMAccountName` ends with `$`) when `exclude_machine_accounts: true` | Service / integration accounts (`AAD`, `ILS_ANONYMOUS_USER`, `SQLService`, …) |
| OUs in `ad_audit.exclude_ous` (e.g. `DISABLED`) | Vendor rows with synthetic IDs (`VENDOR:erin.hartley`) — person-shaped but not roster people |
| — | Display names with no person tokens (`Conference Room`, `Printer`, `Test Account`) |
| — | Mail/SAM with no overlap to `givenName` / `sn` / `displayName` |

Operators waste time on **NON_PERSON** (or borderline) rows in stale, duplicate, and disable workflows. Some accounts are legitimate production services (should be **excluded** or tagged `Service`), not stale students.

### Examples from MVSU production (2026)

| Account | Why it is not a “person” audit target |
|---------|----------------------------------------|
| `ILS_ANONYMOUS_USER` | Integration; description says ILS Server; in `User Accounts` OU |
| `AAD` | Azure AD Connect / sync service identity |
| `VENDOR:erin.hartley` | Vendor staff pattern — may be a real human but not an roster student/staff row |
| DirsyncTesting pattern accounts | Often test mailboxes; may be person-named but out of operator scope |

## Goals

1. **Reduce noise** in AD Audit and Full cloud audit without hiding real people.
2. **Configurable strictness** — default “likely person” filter; optional report-only mode that tags `NON_PERSON` instead of dropping rows.
3. **Reuse explicit MVSU conventions** before heuristics (`extensionAttribute1=Service`, `SERVICE:` ext3 prefix, Services OU).
4. **Explain every exclusion** — `details` / `flags` on findings when report-only; summary count `NON_PERSON_EXCLUDED` when silent.
5. **Same core logic** for on-prem (`ADUserRecord`) and cloud (`CloudUserRecord`) with thin adapters.
6. **Operator override** — allowlist SAM / UPN / `cloud_id` in config; “include non-person” checkbox on audit run for investigations.

## Non-goals (v1)

- ML / LLM classification of accounts.
- Automatic disable or move of non-person accounts (audit filter only).
- Perfect detection of every edge case (shared mailboxes, rooms, conference accounts) — prefer false negatives (keep person) over false positives (drop student).
- Replacing `exclude_ous` or `exclude_machine_accounts` — this complements them.

---

## Classification model (proposed)

Each scanned account gets a **`person_likelihood`** before findings are generated:

```
EXPLICIT_SERVICE  → always exclude (or category SERVICE_ACCOUNT if report-only)
LIKELY_NON_PERSON → exclude when filter enabled
LIKELY_PERSON     → include in hygiene findings
UNKNOWN           → include by default (safe); flag NEEDS_REVIEW in report-only mode
```

### Tier 0 — Explicit rules (highest confidence)

Config + AD/Entra attributes. No fuzzy matching.

| Signal | Source | Action |
|--------|--------|--------|
| `extensionAttribute1` = `Service` (case-insensitive) | AD | `EXPLICIT_SERVICE` |
| `extensionAttribute3` starts with `SERVICE:` | AD | `EXPLICIT_SERVICE` |
| DN under `ous.service` (new config, e.g. `OU=Services Accounts,…`) | AD | `EXPLICIT_SERVICE` |
| `description` / `adminDescription` matches deny patterns (`ILS Server`, `service account`, …) | AD | `LIKELY_NON_PERSON` |
| Config `non_person.sam_denylist` / `upn_denylist` | config.yaml | `EXPLICIT_SERVICE` |
| Config `non_person.cloud_id_allowlist` | config.yaml | force `LIKELY_PERSON` |

Cloud-only: no ext3 — use Graph `onPremisesExtensionAttributes` only if synced; otherwise rely on tiers 1–2 + denylist.

### Tier 1 — Name ↔ identity alignment (core heuristic)

Reuse `app/transform/names.py` tokenization (`normalize_name`, `name_tokens`, `sanitize_account_part`).

**Person tokens** from:

- `givenName` + `sn` (AD), or Graph `givenName` + `surname`
- Fallback: `displayName` when given/surname empty

**Identity tokens** from:

- `sAMAccountName` (split on `.`, `_`, `-`)
- Mail / UPN local part (before `@`)
- Optional: first + last initial patterns

**Rules (all must be tunable):**

1. **Minimum person tokens:** at least two alphabetic tokens across given+sn (or displayName) unless allowlisted.
2. **Overlap:** at least one person token (length ≥ 2) must appear in SAM or mail local part (case-insensitive, sanitized).
3. **Synthetic ID patterns:** `extensionAttribute3` matching `VENDOR:`, `SERVICE:`, all-numeric-only with no mail match → `LIKELY_NON_PERSON` or separate `VENDOR` bucket (operator choice).
4. **Acronym SAM:** `^[A-Z]{2,8}$` with no given/surname tokens → `LIKELY_NON_PERSON` (catches `AAD` when display name is also non-person).
5. **No vowels in SAM** (optional, strict): integration accounts — off by default (too many false positives).

**Examples:**

| displayName | SAM | mail local | Verdict |
|-------------|-----|------------|---------|
| Erin Hartley | erin.hartley | erin.hartley | `LIKELY_PERSON` |
| AAD | AAD | AAD@mvsu.edu | `LIKELY_NON_PERSON` (no person tokens) |
| ILS Anonymous Account | ILS_ANONYMOUS_USER | ils_anonymous_user | `LIKELY_NON_PERSON` (tokens don’t align) |
| Jasmine R Wade | jasmine.wade | jasmine.wade | `LIKELY_PERSON` |

### Tier 2 — Pattern denylist (lowest confidence)

Configurable regex / substring lists applied to `displayName`, `samAccountName`, `mail`:

- `anonymous`, `service`, `scanner`, `printer`, `room`, `calendar`, `shared`, `test`, `admin`, `svc`, `sql`, `exchange`, …
- Accounts matching **only** tier 2 without tier 0/1 → `UNKNOWN` or `LIKELY_NON_PERSON` based on `non_person.strict_mode`.

---

## Where it runs

```
                    ┌─────────────────────┐
  LDAP scan ───────►│ ADUserRecord[]      │
                    └──────────┬──────────┘
                               │
                    ┌──────────▼──────────┐
                    │ classify_person()   │◄── config non_person.*
                    └──────────┬──────────┘
                               │
              exclude ─────────┼───────── include
                               │
                    ┌──────────▼──────────┐
                    │ analyze_users()       │──► findings (STALE, DUPLICATE, …)
                    └─────────────────────┘

  Graph audit users ─► CloudUserRecord[] ─► same classify_person() ─► analyze_cloud_users()
```

**Insertion point:** new module `app/transform/person_classify.py` with:

- `classify_ad_user(ADUserRecord) -> PersonClassification`
- `classify_cloud_user(CloudUserRecord) -> PersonClassification`
- `filter_to_person_accounts(records, *, mode: exclude | report) -> (included, excluded)`

Called from:

- `AdAuditService.run_audit()` — after `_filter_scanned_users`, before `analyze_users()`
- `CloudAuditService.run_audit()` — after `graph_user_to_record()`, before `analyze_cloud_users()`
- Optionally **not** applied to cloud alias audit (stale MOERA on a service mailbox may still matter for Canvas — separate toggle)

---

## User experience (proposed)

### Settings (`config.yaml` + Settings UI)

```yaml
ad_audit:
  non_person:
    enabled: true
    mode: exclude          # exclude | report (add NON_PERSON finding rows)
    strict: false          # tier-2-only matches → exclude when true
    require_ext3_for_person: false   # optional: no ext3 → NON_PERSON (dangerous for cloud-only)
    sam_denylist:
      - AAD
      - ILS_ANONYMOUS_USER
    name_denylist_substrings:
      - anonymous
      - service account
    vendor_ext3_prefixes:
      - "VENDOR:"
      - "SERVICE:"
```

### AD Audit / Full cloud audit UI

- Checkbox: **Person accounts only** (default on) — maps to `non_person.enabled`.
- Checkbox: **Show excluded non-person in report** — maps to `mode: report`.
- Summary badge: `42 non-person excluded` (not mixed with `365 STALE THRESHOLD DAYS`).
- Optional filter category: `NON_PERSON` when report-only.

### Users workspace (later)

When marking service accounts (`extensionAttribute1=Service`, move to Services OU), classification becomes Tier 0 on next audit — closes the loop.

---

## Findings behavior

| `mode` | Behavior |
|--------|----------|
| `exclude` | Non-person accounts never enter `analyze_*`; count in `summary.NON_PERSON_EXCLUDED` |
| `report` | One row per excluded account: `category: NON_PERSON`, `actionable: false`, `details: why` |

Do **not** emit duplicate `STALE` + `NON_PERSON` for the same account in report mode — `NON_PERSON` suppresses other hygiene categories when filter is on.

---

## API / audit job shape

No new endpoints required — same `POST /api/ad/audit` and `POST /api/ad/audit/cloud`.

Job `summary` additions:

```json
{
  "USERS_SCANNED": 4200,
  "NON_PERSON_EXCLUDED": 318,
  "STALE": 120,
  "STALE_THRESHOLD_DAYS": 365
}
```

Job `issues` optional info line:

`Excluded 318 non-person account(s) (person-only filter enabled).`

---

## Testing strategy

Pure functions in `tests/test_person_classify.py`:

| Fixture | Expected |
|---------|----------|
| Normal student `givenName`+`sn` + `firstname.lastname` SAM | `LIKELY_PERSON` |
| `AAD` / `ILS_ANONYMOUS_USER` | `LIKELY_NON_PERSON` or `EXPLICIT_SERVICE` with ext1 |
| `VENDOR:erin.hartley` + human name | configurable: `VENDOR` vs `LIKELY_PERSON` |
| `Mary Jane Smith` compound first name | `LIKELY_PERSON` (tokens overlap) |
| Empty given/sn, SAM `sqlbackup` | `LIKELY_NON_PERSON` |
| Allowlisted SAM | `LIKELY_PERSON` |

Integration: extend `tests/test_ad_audit_analyze.py` with filtered user list — ensure service row does not produce `STALE`.

---

## Implementation phases

### Phase 1 — Explicit rules only (1–2 days)

- `person_classify.py` with Tier 0 + config denylist
- Wire into AD audit + cloud audit (`exclude` mode only)
- Settings UI for `enabled` + denylist SAMs
- Summary `NON_PERSON_EXCLUDED`

**Delivers:** immediate relief for known service accounts (`AAD`, `ILS_*`, Services OU).

### Phase 2 — Name alignment heuristic (2–3 days)

- Tier 1 overlap logic using `names.py`
- `vendor_ext3_prefixes` / `SERVICE:` handling
- `mode: report` with `NON_PERSON` rows
- Tests from production examples (anonymized)

**Delivers:** catches unnamed integration accounts without maintaining huge denylists.

### Phase 3 — Operator polish (1–2 days)

- Allowlist / per-run “include non-person” override on audit panel
- CSV column `person_classification` + `exclusion_reason` on audit exports
- Docs in operator guide: when to mark `Service` vs exclude OU

### Phase 4 — Optional extensions

- Cloud alias audit toggle `non_person.apply_to_alias_audit: false` (default)
- Name lookup workspace respects same classifier (paste list → skip service SAM collisions)
- Import planner hint: `VENDOR:` rows flagged before live create

---

## Open questions for operators

1. **Vendor accounts (`VENDOR:first.last`)** — treat as people for stale/disable, or always exclude from student/staff hygiene?
2. **Cloud-only with human name but no ext3** — include (current) or exclude until linked?
3. **DirsyncTesting OU** — exclude via OU vs rely on person classifier? (Today: in scope for hybrid testing.)
4. **Report-only vs silent exclude** — default preference for first rollout?

---

## References

- [AGENTS.md](../AGENTS.md) — business rules, audit paths
- [FUTURE-NAME-LOOKUP.md](FUTURE-NAME-LOOKUP.md) — name tokenization reuse
- `app/ad/client.py` — `exclude_machine_accounts` LDAP filter (`!(sAMAccountName=*$)`)
- Conversation notes: `AAD`, `ILS_ANONYMOUS_USER`, `VENDOR:` import failures, Services OU convention
