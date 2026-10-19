# Future feature — paste name list → AD account lookup

> **Implemented** (2026-07). Operator guide: **Name lookup** sidebar tab — paste names, run, download CSV or copy an email summary. This file is the original design spec.


> **Moved (2026-07).** This is no longer its own workspace — the paste list is the **Paste list** mode of **Users**, and `?workspace=name-lookup` redirects there. The Phase-4 deferral below (operator candidate-pick for ambiguous rows) has **detail navigation implemented**: candidates are buttons that open the account in the detail card. Persisting a chosen match in the job and CSV remains open in #23. The route moved from `audit.run` to `user.lookup_batch`. See [USERS-DIRECTORY.md](USERS-DIRECTORY.md).
**Status:** implemented (Phase 1 parser + cached match, Phase 2 targeted LDAP fallback + boilerplate stripping, Phase 3 "copy for email"; operator candidate-pick disambiguation remains view-only per v1)  
**Tracked in:** #2  
**Related:** `app/transform/name_lookup.py` (parser + matcher), `app/services/ad_audit_service.py` (`run_name_lookup`, AD scan cache), `app/ad/client.py` (`search_user_records`), `app/static/js/name-lookup.js` (workspace UI).

## Problem

Operators periodically receive email requests like:

> “Please confirm whether these people have accounts:  
> John Smith, Mary Jane Williams, Carlos Mendez”

These lists usually have **names only** — no source `ID`, no UCID, sometimes no email. Today the app can only reconcile against a full source CSV (ID required) or run a broad AD audit scan. There is no quick “paste a block of names → tell me who exists” workflow.

Additional difficulty: pasted text is messy. One line may contain **one person** or **several**, and a single “name” may be compound (`Mary Jane Smith`).

## Goals

1. **Fast triage:** paste → run → table of found / not found / ambiguous in under a minute for typical lists (10–50 names).
2. **Honest ambiguity:** when parsing or AD matching is uncertain, flag `NEEDS_REVIEW` instead of guessing.
3. **Reuse existing AD data:** prefer cached AD scan from a recent audit when available; fall back to targeted LDAP queries.
4. **Audit trail:** save results as a job (`run_type: name_lookup`) with CSV export for email replies.
5. **No writes:** read-only — never create, update, or disable accounts from this flow.

## Non-goals (v1)

- Fuzzy phonetic matching (Soundex, Levenshtein) across the whole directory.
- Automatic account creation for `NOT_FOUND` rows.
- Parsing PDF or Word attachments (paste text only).
- Cross-forest or Entra ID–only users with no on-prem AD object.

---

## User experience (proposed)

### Workspace placement

Add a third sidebar tab: **Name lookup** (or a section under **AD Audit** — tab keeps the workflow discoverable).

```
┌─────────────────────────────────────────┐
│ Paste names (one or more per line)      │
│ ┌─────────────────────────────────────┐ │
│ │ John Smith                          │ │
│ │ Mary Jane Williams                  │ │
│ │ Smith, Robert; Lisa Ann Brown       │ │
│ └─────────────────────────────────────┘ │
│ Search scope: [ DC=mvsu,DC=edu ▼ ]      │
│ □ Use cached AD scan if < 10 min old     │
│ [ Run lookup ]  [ Clear ]                 │
└─────────────────────────────────────────┘
```

### Results table

| Status | Parsed name | AD display name | ID (ext3) | SAM | Mail | Match notes |
|--------|-------------|-----------------|-----------|-----|------|-------------|
| `FOUND` | John Smith | John Smith | 201247742 | john.smith | john.smith@mvsu.edu | exact givenName+sn |
| `AMBIGUOUS` | Mary Jane Williams | (2 candidates) | … | … | … | compound name; see expand |
| `NOT_FOUND` | Carlos Mendez | — | — | — | — | no match in scope |

Summary chips: `12 found · 3 not found · 2 ambiguous · 1 parse error`

Export: **Copy for email** (plain-text summary) + **Download CSV** (existing audit report pattern).

---

## Parsing pasted names

### Input normalization pipeline

1. Strip email boilerplate if detected (`From:`, `Subject:`, quoted `>` lines) — optional “clean paste” button.
2. Split into **lines** on `\n` (also treat `\r\n`).
3. For each non-empty line, produce one or more **name queries** (see below).
4. Each query becomes a `NameLookupQuery` dataclass:

```python
@dataclass
class NameLookupQuery:
    line_number: int
    raw_line: str
    given_name: str          # may be full multi-token given
    surname: str             # may be full multi-token surname
    display_name_guess: str  # "First Last" as parsed
    parse_flags: list[str]   # COMPOUND_FIRST, COMPOUND_LAST, MULTI_ON_LINE, ...
    parse_confidence: str    # high | medium | low
```

### One person per line (high confidence)

| Pattern | Example | Parse rule |
|---------|---------|------------|
| First Last | `John Smith` | given=`John`, sn=`Smith` |
| First Middle Last | `Mary Jane Williams` | given=`Mary Jane`, sn=`Williams` (compound first — same as source import) |
| Last, First | `Williams, Mary Jane` | split on first comma |
| Last, First M. | `Smith, John A.` | given=`John A.`, sn=`Smith` |
| Email only | `john.smith@mvsu.edu` | lookup by mail/UPN directly (skip name parse) |
| Name + email | `John Smith <john.smith@mvsu.edu>` | prefer email match; name for display |

Reuse `name_tokens()`, `primary_first_name()`, `primary_last_name()` from `app/transform/names.py` for SAM/email **hints**, not for splitting compound names in AD (AD stores full `givenName` / `sn`).

### Multiple people on one line (the hard part)

**Strategy: delimiter-first, then validate token count.**

#### Step 1 — split on strong delimiters

If the line contains any of these **between** name-like segments, split into segments and parse each segment as its own query:

| Delimiter | Example |
|-----------|---------|
| `;` | `John Smith; Jane Doe` |
| `\|` | `John Smith \| Jane Doe` |
| ` / ` (spaced slash) | `John Smith / Jane Doe` |
| ` and ` (case-insensitive, word boundary) | `John Smith and Jane Doe` |
| Tab | `John Smith\tJane Doe` |

Flag: `MULTI_ON_LINE`.

#### Step 2 — comma-separated list (medium confidence)

If no strong delimiter, but the line matches **repeated** `Last, First` groups:

```
Smith, John, Williams, Mary Jane
```

Split on commas and pair tokens: `(Last1, First1), (Last2, First2)`. Requires an **even** number of comma-separated parts and each part looks name-like (letters, spaces, hyphens, apostrophes).

If odd count or segments fail validation → do **not** split; treat whole line as one person (flag `PARSE_LOW_CONFIDENCE`).

#### Step 3 — comma between full names (low confidence)

```
John Smith, Mary Jane Williams
```

Ambiguous: two people **or** one person with a comma in the display name (rare). Default v1 behavior:

- If **both** sides look like `First … Last` (≥2 tokens each, last token on each side is a single word), split into two queries.
- Flag each `AMBIGUOUS_PARSE` and show in UI: “Parsed as two names — confirm if wrong.”

Do **not** auto-split `Smith, John` mid-line without comma pairing logic (that is `Last, First` form, not two people).

#### Step 4 — never auto-split bare multi-token lines

```
Mary Jane Smith Jones
```

Treat as **one person** (compound first + compound last per import rules), not two people. Matching uses full tokens and derived `first.last` SAM hint.

### Parse errors

| Condition | Status |
|-----------|--------|
| Empty line | skip |
| Single token only (`Madonna`, `Smith`) | `PARSE_ERROR` — need at least first + last |
| Line is only punctuation / numbers | `PARSE_ERROR` |

---

## AD matching (read-only)

### Match tiers (stop at first tier that yields a decisive result)

For each parsed query, try in order:

| Tier | Method | Match status |
|------|--------|--------------|
| 0 | Email/UPN in line | `FOUND` if `find_user_by_mail` |
| 1 | **Exact** `givenName` + `sn` (case-insensitive, normalized) | `FOUND` if exactly one |
| 2 | **Exact** `displayName` equals parsed `display_name_guess` | `FOUND` if exactly one |
| 3 | **Derived SAM** `firstname.lastname` (import rules: primary first + primary last) | `FOUND` if `find_user_by_sam` |
| 4 | **Candidate search** — LDAP filter on normalized `displayName` or `(givenName=*)(sn=*)` with tokens | `AMBIGUOUS` if 2–5 candidates; `FOUND` if 1 |
| 5 | No hits | `NOT_FOUND` |

Compound names: tier 1 uses **full** parsed given and sn strings (`Mary Jane`, `Williams`), not primary-only. Tier 3 still uses primary tokens for SAM (consistent with account naming).

### Performance: cache vs live LDAP

| Mode | When |
|------|------|
| **Cached scan** (default) | Reuse `ad_audit_service` scan cache when younger than `ad_audit.scan_cache_seconds`; match in Python over `ADUserRecord` list |
| **Live LDAP** | Cache miss or user unchecks “use cache”; batch `search` with filters per query (slower) |

Target: 50 names against a 30k-user cached scan ≈ sub-second Python matching. Live LDAP: acceptable up to ~20 queries; beyond that suggest running AD audit first.

### Ambiguous matches

When tier 4 returns multiple candidates, show expandable row with:

- displayName, givenName, sn, extensionAttribute3, mail, OU, enabled
- Operator picks **“This is the match”** (updates row to `FOUND`, stores chosen DN) — optional v1.1; v1 can be view-only.

Never auto-pick the first LDAP result when counts > 1.

---

## API sketch

```
POST /api/ad/name-lookup
Content-Type: application/json

{
  "names_text": "John Smith\nMary Jane Williams\n...",
  "search_base": "DC=mvsu,DC=edu",   // optional
  "use_scan_cache": true
}
```

Response: standard job envelope (`job_id`, `rows`, `summary`, `report_urls`) with `run_type: "name_lookup"`.

Row shape:

```json
{
  "line_number": 3,
  "raw_line": "Smith, John; Williams, Mary",
  "parse_flags": ["MULTI_ON_LINE"],
  "given_name": "John",
  "surname": "Smith",
  "status": "FOUND",
  "match_tier": "exact_given_sn",
  "extension_attribute3": "201247742",
  "sam_account_name": "john.smith",
  "mail": "john.smith@mvsu.edu",
  "distinguished_name": "CN=...",
  "candidates": []
}
```

`GET /api/jobs/{id}` reloads like other audit jobs.

---

## UI copy helpers

**“Copy for email”** template:

```
AD account lookup — {date}
Found (9): John Smith, ...
Not found (2): Carlos Mendez, ...
Needs review (1): Mary Jane Williams (2 possible matches)
```

---

## Config (optional)

```yaml
name_lookup:
  enabled: true
  max_lines: 200
  max_names_per_line: 10
  use_scan_cache: true
  search_base: ""   # default: ad_audit.search_base
```

---

## Testing plan

| Test | Type |
|------|------|
| Parse `First Last`, `Last, First`, compound names | unit (`tests/test_name_lookup_parser.py`) |
| Split `;` and ` and ` multi-name lines | unit |
| Do not split `Mary Jane Smith Jones` into two people | unit |
| Comma list `John Smith, Mary Jane Williams` → 2 queries + ambiguous flag | unit |
| Match exact given+sn against fixture users | unit |
| Multiple LDAP hits → `AMBIGUOUS` | unit (mock) |
| API returns job + CSV | integration |

---

## Rollout phases

### Phase 1 — parser + cached match (MVP)

- Textarea UI, parse pipeline, match against cached AD scan only.
- Statuses: `FOUND`, `NOT_FOUND`, `AMBIGUOUS`, `PARSE_ERROR`.
- CSV export.

### Phase 2 — live LDAP fallback + email paste cleanup

- Targeted queries when cache stale.
- Strip common email reply prefixes.

### Phase 3 — operator disambiguation + “copy for email”

- Pick candidate from UI; persist choice in audit row.
- Plain-text summary for replies.

---

## Open questions (for operator input)

1. **Typical paste format** — are multi-name lines usually `;`-separated, comma lists, or “and”?
2. **Staff vs student** — should lookup scope filter by OU (`MVSU Students` / `MVSU Employees`) or always search entire `DC=mvsu,DC=edu`?
3. **Nickname tolerance** — is `Bob Smith` → `Robert Smith` in scope for v2 fuzzy matching, or exact only for v1?
4. **Preferred tab name** — “Name lookup”, “Account check”, or under AD Audit?

---

## References

- [FIELD-MAPPING.md](../FIELD-MAPPING.md) — compound name rules (aligned with parser)
- [MIXED-BATCH.md](MIXED-BATCH.md) — similar future-feature doc pattern
- `app/transform/names.py` — `name_tokens`, `primary_first_name`, `primary_last_name`
- `app/ad/client.py` — `find_user_by_mail`, `find_user_by_sam`, `scan_users`
