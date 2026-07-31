# Future feature — mixed student/staff CSV batch

> **Implemented** (2026-07). Strict mode (default) rejects mixed student/staff uploads at preview with a per-file breakdown (`400 MIXED_BATCH`); enabling `import.allow_mixed_batch` in Settings routes each row to its own OU, email domain, and `extensionAttribute1` by file format. This file is the original design spec.

**Status:** implemented (Phase 1 strict detection + UI warning + API 400, Phase 2 per-row `user_type` in `preview_rows` behind `allow_mixed_batch` with `batch_summary` + per-row type badges. Phase 3 partially done: `/api/ad/compare` rejects mixed uploads instead of per-file compare; deferred: per-file compare `user_type`, results-table type filter dropdown, splitting one file containing both column sets)  
**Tracked in:** #4  
**Related:** `app/transform/source_parser.py` (`detect_csv_format`, `summarize_batch_formats`), `app/services/import_service.py` (`preview_rows`, `resolve_batch_mode`, `MixedBatchError`), `app/api/routes.py` (`/api/preview` `batch_mode` param), import UI user-type dropdown + mixed-batch banner.

## Problem

Today each preview/import run uses a **single** `user_type` query parameter (`student` or `staff`). The parser auto-detects CSV layout **per file** (`FNAME`/`LNAME` vs `FIRST_NAME`/`LAST_NAME`), but:

- All files in one upload are planned with the same `user_type` (wrong OU, wrong `extensionAttribute1`, wrong email domain if they diverge).
- The UI auto-detects from the **first file only** and sets the dropdown; later files with a different format are silently mis-planned.
- Compare (`POST /api/ad/compare`) has the same limitation.

Operators sometimes receive separate student and staff exports in one session, or accidentally multi-select both formats. We should either block that clearly or support it intentionally.

## Goals

1. **Safe default:** never create staff in the student OU (or vice versa) because of a single global `user_type`.
2. **Clear UX:** mixed batches are obvious before live import.
3. **Minimal operator friction:** common case (one format per upload) stays one click.
4. **Auditability:** each planned row records which format/user type was used.

## Non-goals (v1 of mixed batch)

- Merging student and staff rows from the **same** CSV file (one file = one format).
- Different AD domains per row beyond existing `config.yaml` `domains.student` / `domains.staff`.
- Auto-splitting one malformed file that contains both column sets.

## Proposed behavior

### Mode A — strict (current, keep as default)

| Upload contents | Behavior |
|-----------------|----------|
| All student-format files | Plan as `student` (current) |
| All staff-format files | Plan as `staff` (current) |
| Mixed formats | **Reject** at preview with `400` and a structured issue listing each file + detected format |

UI: after file selection, if formats differ → warning banner + disable Preview until user removes files or splits into two uploads. No silent first-file wins.

### Mode B — mixed batch (opt-in)

Config / UI flag: `import.allow_mixed_batch: true` (default `false`).

| Upload contents | Behavior |
|-----------------|----------|
| Mixed formats | **Allow** preview; each row planned with `user_type` derived from its source file's `csv_format` |
| Single format | Same as today |

Preview response adds:

```json
{
  "batch_summary": {
    "student_files": 1,
    "staff_files": 1,
    "student_rows": 240,
    "staff_rows": 37,
    "mixed_batch": true
  }
}
```

Results table: optional **Type** column (`Student` / `Staff`) or badge on ID column. Filter by type.

Live import: `planned_rows` already carry `user_type` per row; `execute_import` must group creates by `target_ou` (already per-row on `PlannedUser`). Verify UPDATE/LINK paths respect row-level `user_type`.

## Backend changes

### 1. Parser (no change to detection)

`detect_csv_format()` and `SourceRow.csv_format` already exist. Add helper:

```python
def summarize_batch_formats(rows: list[SourceRow]) -> dict[str, list[str]]:
    """Map csv_format -> list of source_file names."""
```

### 2. Import service — per-row planning

Replace single `user_type` parameter with resolution per row:

```python
def _resolve_user_type(row: SourceRow, *, batch_mode: str, default_user_type: str) -> str:
    if batch_mode == "mixed":
        return row.csv_format  # "student" | "staff"
    if batch_mode == "strict":
        return default_user_type
```

`preview_rows()` loop:

```python
for row in unique_rows:
    row_user_type = _resolve_user_type(row, batch_mode=..., default_user_type=user_type)
    domain = self.config["domains"][row_user_type]
    target_ou = self.resolve_target_ou(row_user_type, target_ou_override)
    ext_attr = self.config["defaults"]["extension_attribute1"][row_user_type]
    user = plan_user_reconcile(row, client, user_type=row_user_type, domain=domain, target_ou=target_ou, ...)
```

**Strict mode pre-check** (before LDAP):

```python
formats = {row.csv_format for row in unique_rows}
if len(formats) > 1:
    raise ValueError("Mixed student/staff CSV formats in one batch. Remove files or enable mixed batch in Settings.")
```

### 3. API

| Endpoint | Change |
|----------|--------|
| `POST /api/preview` | Optional `batch_mode=strict|mixed` (default from config). Return `batch_summary`. |
| `POST /api/import` | No change if rows include `user_type`; validate all rows share compatible `target_ou` or allow per-row OUs. |
| `POST /api/ad/compare` | Per-file `user_type` or reject mixed; compare findings tagged with `user_type`. |

### 4. Config

```yaml
import:
  allow_mixed_batch: false   # enables Mode B in UI + API
  default_batch_mode: strict # strict | mixed
```

### 5. Performance note

Preview still does N× LDAP lookups per row. Mixed batch does not add round-trips; grouping by OU only affects import ordering (optional: sort creates by OU to reuse one connection context).

## UI changes

### File selection

1. After files added, run client-side format detection **per file** (reuse `detectCsvUserType` logic).
2. Show file list with format badge: `fall_2026_students.csv · Student`, `emails.csv · Staff`.
3. If mixed:
   - **strict:** amber panel: "This upload mixes student and staff CSV formats. Remove one set or upload separately." Disable Preview.
   - **mixed allowed:** info panel: "Mixed batch — rows will be routed to the correct OU by file format." Enable Preview; hide or disable single global User type dropdown (or show "Mixed" read-only).

### Settings

Toggle: **Allow mixed student/staff uploads** → writes `import.allow_mixed_batch`.

### Results table

- Column or badge for `user_type`.
- Summary chips: `240 student · 37 staff`.

## Edge cases

| Case | Handling |
|------|----------|
| Same ID in student and staff files | `dedupe_rows` already flags `DUPLICATE_IN_FILE`; cross-file duplicate IDs → second row `DUPLICATE_IN_FILE` or `NEEDS_REVIEW` |
| User type dropdown vs auto-detect | In mixed mode, dropdown hidden; in strict mode, all files must match dropdown or warn |
| Staff file with only student columns mis-labeled | Parser fails `MISSING_COLUMNS` — unchanged |
| Discover OUs | Still two OUs in config; mixed batch uses both |
| Retry script `scripts/retry_import.py` | Pass explicit `user_type` or enable mixed in config |

## Testing plan

| Test | Type |
|------|------|
| `summarize_batch_formats` | unit |
| strict mode rejects two-format row list | unit |
| mixed mode plans student row → student OU, staff → staff OU | unit (mock client) |
| preview API returns `batch_summary` | integration |
| UI file list shows per-file badges | manual / browser |

## Rollout

1. **Phase 1 (small):** strict-mode mixed detection + UI warning + API 400 (no new planning logic).
2. **Phase 2:** per-row `user_type` in `preview_rows` behind `allow_mixed_batch`.
3. **Phase 3:** compare workspace + audit labels for mixed batches.

## References

- Student columns: `ID`, `FNAME`, `LNAME`, `UCID` — `STUDENT_REQUIRED_COLUMNS`
- Staff columns: `ID`, `FIRST_NAME`, `LAST_NAME`, `UCID` — `STAFF_REQUIRED_COLUMNS`
- [FIELD-MAPPING.md](../FIELD-MAPPING.md)
- [AGENTS.md](../../AGENTS.md) — collision / reconcile rules apply per row regardless of type
