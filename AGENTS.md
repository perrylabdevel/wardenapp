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
  ad/client.py         LDAP/LDAPS user create, discovery, lookups, user editor
  ad/sync.py           Azure AD Connect sync (PowerShell, Windows only)
  ad/exo.py            Exchange Online script execution (WinRM)
  azure/graph_client.py  Graph sign-in + directory lookups
  transform/           Argos CSV parse, name rules, proxy/exo planning
  services/            import, audit, remediation, user_editor
  audit/logger.py      Per-job JSON + CSV reports in data/audit/
  static/              Web UI (import, audit, user editor, settings)
config.yaml            Non-secret settings (DCs, OUs, domains, adsync, user_editor)
.env                   AD_BIND_*, AZURE_* (never commit)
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

### Collision handling (reconcile mode — `plan_user_reconcile`)

Rows carry a `suggested_action` and an `action`. UPDATE/LINK are only ever suggestions — the default `action` is **SKIP** so mutable AD writes require an explicit operator choice in the UI.

| Condition | Suggested | Default action / status |
|-----------|-----------|-------------------------|
| `extensionAttribute3` matches Argos ID | SKIP | **SKIP**, status `DUPLICATE_ID` |
| `extensionAttribute3` found but identifier differs | SKIP | **SKIP**, status `NEEDS_REVIEW`, flag `ID_EXISTS_IN_AD` |
| `mail`/UPN in AD with a different ID | UPDATE | **SKIP**, status `NEEDS_REVIEW`, flags `MAIL_EXISTS_IN_AD`, `ID_MISMATCH` |
| `mail`/UPN in AD with the same ID | LINK | **SKIP**, status `NEEDS_REVIEW`, flag `MAIL_EXISTS_IN_AD` |
| `mail`/UPN in AD without any ID | UPDATE | **SKIP**, status `NEEDS_REVIEW`, flag `MAIL_EXISTS_IN_AD` |
| `SCHOOL`/`EMAIL_ADDRESS` populated, not in AD | CREATE | **CREATE** using that email; flag `USES_SCHOOL_EMAIL` |
| Assigned email empty (or non-institutional), not in AD | CREATE | **CREATE** with derived `firstname.lastname@domain` |
| `sAMAccountName` taken (derived name) | CREATE | **CREATE** with suffixed SAM; flag `SAM_SUFFIXED` |
| `sAMAccountName` taken (assigned email is fixed) | SKIP | **SKIP**, status `NEEDS_REVIEW`, flag `SAM_EXISTS_IN_AD` |
| Re-import same file | — | Safe — IDs skipped, not duplicated |

`DUPLICATE_MAIL` status only exists in the legacy planner (`plan_user` in `app/transform/planner.py`, kept for tests); the live app uses the reconcile flow above.

### Import defaults

- Accounts **enabled**, no forced password change
- `msNPAllowDialin = True` on every created user
- Target OU for students: `OU=process,OU=MVSU Students,DC=mvsu,DC=edu`
- Target OU for staff: `OU=process,OU=MVSU Employees,DC=mvsu,DC=edu`
- **M365 licensing** (when `licensing.enabled: true`): after live import + AD sync, assign **Office A1 Students** (student) or **Office A1 Faculty** (staff) via Graph with **usage location United States** (`US`). Requires `Organization.Read.All` + `LicenseAssignment.ReadWrite.All` (+ `User.ReadWrite.All` to set usage location).

## AD / LDAP quirks (learned in production)

1. **Password on live import:** Passwords never leave the server — `PlannedUser.to_dict()` excludes `password`, so API responses and audit sidecars contain none. `dicts_to_planned_users()` always regenerates via `build_password()` (never trusts the client payload) — empty password causes `WILL_NOT_PERFORM`.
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
- `GET /api/config/settings`, `PUT /api/config/settings` (operator-editable `config.yaml` fields from Settings UI)
- `GET /api/ad/test-connection`, `/api/ad/discover`
- `GET /api/ad/sync/status`, `POST /api/ad/sync?policy_type=delta|initial`
- `POST /api/ad/audit` (full AD scan; `?refresh=true` bypasses cache), `POST /api/ad/compare`, `POST /api/ad/remediate` (move/disable)
- `POST /api/ad/audit/cloud-alias` (stale onmicrosoft tenant scan), `POST /api/ad/remediate/cloud-alias` (batch EXO fix)
- `GET /api/ad/users/detail?dn=` or `?cloud_id=` for cloud-only users
- `GET /api/ad/users/search`, `GET /api/ad/users/detail`, `PUT /api/ad/users/edit`, `POST /api/ad/users/heal-proxies`, `POST /api/ad/users/rename`, `POST /api/ad/users/cloud-check`, `POST /api/ad/users/fix-cloud-alias`, `POST /api/ad/users/remove-deleted-object`
- `POST /api/preview` (multipart CSV + query params)
- `POST /api/import` (JSON with `planned_rows`, `dry_run`, optional `run_adsync`)
- `GET /api/jobs`, `GET /api/jobs/{job_id}`, `GET /api/jobs/{job_id}/report/{type}`
- `POST /api/jobs/{job_id}/assign-licenses` — assign M365 licenses for CREATED rows in a past live import job

## When editing code

- **Minimal diffs** — match existing style (FastAPI, ldap3, dataclasses).
- **Reload config** on each request (`ImportService.reload_config()`), don't cache stale `config.yaml`.
- **Never commit** `.env` or audit files with real user data.
- **Don't paste** full job JSON in chat — read `data/audit/{job_id}-results.csv` or `.json` instead.
- Add tests in `tests/` for pure logic (names, host matching); AD tests need live LDAP.

## Status (as of 2026-07-08)

- **Import:** Argos CSV preview/import, reconcile mode, dry-run/live, audit, AD sync via WinRM
- **AD Audit:** hygiene scan, CSV compare, remediation, optional M365 sign-in (Graph)
- **Settings UI:** operator-editable `config.yaml` fields
- **User editor:** lookup, edit, on-prem proxy heal, rename, cloud check, EXO alias fix (WinRM + cert auth on MVSU-AZURE). See [docs/USER-EDITOR.md](docs/USER-EDITOR.md).
- **Live verified:** import batch job `044e99dd`; cloud alias fix A'Kayla Smith job `df5a26dc` (2026-07-08)
- **Planned:** batch cloud alias audit ([FUTURE-CLOUD-ALIAS-AUDIT.md](docs/FUTURE-CLOUD-ALIAS-AUDIT.md)), name lookup, non-person audit filter ([FUTURE-NON-PERSON-FILTER.md](docs/FUTURE-NON-PERSON-FILTER.md)), mixed-batch uploads

## More docs

- [docs/USER-EDITOR.md](docs/USER-EDITOR.md) — user editor operator guide (implemented)
- [docs/FIELD-MAPPING.md](docs/FIELD-MAPPING.md) — detailed CSV column reference
- [docs/UI-ACTIVITY-PANE.md](docs/UI-ACTIVITY-PANE.md) — unified Activity pane (progress + messages) across workspaces
- [docs/FUTURE-NAME-LOOKUP.md](docs/FUTURE-NAME-LOOKUP.md) — planned paste-name-list AD account check
- [docs/FUTURE-CLOUD-ALIAS-AUDIT.md](docs/FUTURE-CLOUD-ALIAS-AUDIT.md) — planned batch onmicrosoft-alias report + remediation in AD Audit
- [docs/FUTURE-NON-PERSON-FILTER.md](docs/FUTURE-NON-PERSON-FILTER.md) — planned smart filter for service / non-person accounts in AD and cloud audits
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — errors and fixes
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — MVSU-AZURE production, EXO certificate auth
- [README.md](README.md) — operator setup
