# Agent guide — Argos AD Importer

Read this file first in a new chat. It replaces re-explaining this project from conversation history.

## What this is

Cross-platform **Python/FastAPI** web app that imports **Argos CSV** student exports into **on-premises Active Directory** (`mvsu.edu`, hybrid with Azure AD Connect). Operators upload CSVs, preview changes, run dry-run or live import, and optionally trigger AD sync on **MVSU-AZURE**.

**Repo path:** `C:\Users\admin\Projects\argos-ad-importer`

## Architecture

```
app/
  main.py              FastAPI entry, static UI
  api/routes.py        REST endpoints
  ad/client.py         LDAP/LDAPS user create, discovery, lookups
  ad/sync.py           Azure AD Connect sync (PowerShell, Windows only)
  transform/           Argos CSV parse, name rules, collision planning
  services/import_service.py   Orchestrates preview + import
  audit/logger.py      Per-job JSON + CSV reports in data/audit/
  static/              Web UI (upload, preview, import, sync buttons)
config.yaml            Non-secret settings (DCs, OUs, domains, adsync)
.env                   AD_BIND_USER, AD_BIND_PASSWORD (never commit)
scripts/retry_import.py   CLI retry loop for batch imports
```

## Business rules (do not change without user approval)

### Argos CSV → AD mapping

| Argos | AD attribute | Rule |
|-------|--------------|------|
| `FNAME` | `givenName` | trim |
| `LNAME` | `sn` | trim |
| `FNAME` + `LNAME` | `displayName`, `name` | `"First Last"` |
| `ID` | `extensionAttribute3` | **primary dedup key** |
| `UCID` | `extensionAttribute9` | as-is |
| (config) | `extensionAttribute1` | `Student` or `Staff` |
| `ID` + initials | password | `{ID}@{FInitial}{LInitial}` e.g. `201247742@LH` |
| `FNAME.LNAME` | `sAMAccountName` | lowercase, sanitize, max **20 chars** |
| `FNAME.LNAME@{domain}` | `userPrincipalName`, `mail` | domain from `config.yaml` (`mvsu.edu` default) |
| `US` | country / location | see AD quirks below |

### Collision handling

| Condition | Action |
|-----------|--------|
| `extensionAttribute3` exists in AD | **Skip**, flag `DUPLICATE_ID` |
| `mail` / `userPrincipalName` already in AD | **Skip**, flag `DUPLICATE_MAIL` |
| `SCHOOL` populated, not in AD | **Create** using that email; flag `USES_SCHOOL_EMAIL` |
| `SCHOOL` empty, not in AD | **Create** with derived `firstname.lastname@domain` |
| `sAMAccountName` taken (derived name only) | **Suffix** SAM; flag `SAM_SUFFIXED` |
| Re-import same file | Safe — IDs skipped, not duplicated |

### Import defaults

- Accounts **enabled**, no forced password change
- `msNPAllowDialin = True` on every created user
- Target OU for students: `OU=process,OU=MVSU Students,DC=mvsu,DC=edu`
- Target OU for staff: `OU=process,OU=MVSU Employees,DC=mvsu,DC=edu`

## AD / LDAP quirks (learned in production)

1. **Password on live import:** Preview API does **not** return passwords. `dicts_to_planned_users()` must regenerate via `build_password()` — empty password causes `WILL_NOT_PERFORM`.
2. **`usageLocation`:** Not in this forest's AD schema. App sets **`c=US`** instead. Do not fail import trying to write `usageLocation` unless schema is extended.
3. **LDAPS required** for `unicodePwd`. Connection prefers port 636.
4. **User create flow:** add disabled (514) → set password → enable (512) → set `c` → set `msNPAllowDialin` (separate modifies).
5. **`Connection(raise_exceptions=True)`:** LDAP errors throw; wrap in `_modify()` with step names.

## Infrastructure

| Item | Value |
|------|-------|
| Domain | `mvsu.edu` |
| Base DN | `DC=mvsu,DC=edu` |
| DCs | `MVSU-DC6` (10.0.0.6), `mvsu-dc9` (10.0.0.9), `MVSU-DC3` (10.0.1.3) |
| Service account | `AD_BIND_USER` in `.env` (Global Domain Account) |
| AD sync host | **MVSU-AZURE** (`execution: winrm` from other machines) |
| Dev machine | `AN1-IT-TECH` — LDAP import works; sync via WinRM to MVSU-AZURE |
| Web UI | `http://127.0.0.1:8080` |

## Commands

```bash
cd C:/Users/admin/Projects/argos-ad-importer
source .venv/Scripts/activate
python -m app.main                    # start server (replaces stale instance)
python -m app.main stop               # stop server
python -m app.main status             # check server
pytest -q                             # unit tests
PYTHONPATH=. python scripts/retry_import.py   # CLI batch import
```

Port conflicts: startup auto-stops a prior Argos instance when `server.auto_stop_existing: true` (default). Otherwise use `python -m app.main stop` or change `server.port` in `config.yaml`.

## API quick reference

- `GET /api/health`, `/api/config`
- `GET /api/ad/test-connection`, `/api/ad/discover`
- `GET /api/ad/sync/status`, `POST /api/ad/sync?policy_type=delta|initial`
- `POST /api/preview` (multipart CSV + query params)
- `POST /api/import` (JSON with `planned_rows`, `dry_run`, optional `run_adsync`)
- `GET /api/jobs/{job_id}`

## When editing code

- **Minimal diffs** — match existing style (FastAPI, ldap3, dataclasses).
- **Reload config** on each request (`ImportService.reload_config()`), don't cache stale `config.yaml`.
- **Never commit** `.env` or audit files with real user data.
- **Don't paste** full job JSON in chat — read `data/audit/{job_id}-results.csv` or `.json` instead.
- Add tests in `tests/` for pure logic (names, host matching); AD tests need live LDAP.

## Status (as of initial build)

- v0.1 working: Argos import, preview, dry-run, live import, audit, OU discovery, AD sync hooks
- Successfully imported 9 students from `fall_2026_students.csv` (job `044e99dd-dae3-48ac-957a-b7e63d92182d`)
- v2 candidates: auth, email reports, staff workflow, deploy as Windows service on MVSU-AZURE

## More docs

- [docs/FIELD-MAPPING.md](docs/FIELD-MAPPING.md) — detailed CSV column reference
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — errors and fixes
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — MVSU-AZURE production notes
- [README.md](README.md) — operator setup
