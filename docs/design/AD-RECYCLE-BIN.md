# AD Recycle Bin — design and status

**Status:** implemented (Phases 1–4)

Tracked work for on-prem **Active Directory Recycle Bin** search, audit, and restore inside Warden. This is distinct from Entra soft-delete / restore (cloud remediation).

## Problem

Deleted AD user objects live in the forest recycle bin for the configured tombstone lifetime. Operators triaging import collisions (`SAM_EXISTS_IN_AD`, `MAIL_EXISTS_IN_AD`) or a failed Find often need to know whether the conflicting identity is a **tombstone** rather than a live account. Warden surfaces that without leaving the console.

## Architecture

```
LDAP (DeletedUserSearch)          PowerShell / WinRM (recycle_bin.py)
        │                                    │
        ├─ search / audit scan               ├─ forest status probe
        │  SHOW_DELETED control              └─ Restore-ADObject
        ▼
AdRecycleService  →  audit jobs (ad_recycle_audit, ad_recycle_restore)
        │
        ├─ Users workspace → Recycle bin mode (recycle-bin-loader.js)
        └─ AD Audit workspace → Recycle mode + Jobs report actions
```

| Layer | Module | Role |
|-------|--------|------|
| LDAP | `app/ad/deleted_search.py` | Targeted search and paged scan of `CN=Deleted Objects` with `isDeleted=TRUE` |
| Restore | `app/ad/recycle_bin.py` | `Restore-ADObject` via WinRM to a domain controller |
| Service | `app/services/ad_recycle_service.py` | Config, caches, job orchestration, background restore |
| Analyze | `app/transform/recycle_analyze.py` | Normalize tombstones into audit-style rows |
| API | `app/api/routes.py` + `recycle_routes.py` | Status, search, restore, full audit |
| UI | `recycle-bin-loader.js`, `api-recycle.js` | Users Recycle mode; AD Audit recycle tray |
| Authz | `app/security/permissions.py` | `ad.recycle.view`, `ad.restore` |

### WinRM to DC

Restore and the optional PowerShell status probe run on the host named in `ad_audit.recycle_bin.winrm_host`, falling back to the first configured DC (`ad.servers[0].host`) and then `adsync.winrm_host`. The bind account is `AD_SYNC_USER` when set, else `AD_BIND_USER`. Restore requires an account that can run `Restore-ADObject` on that host.

### `recycle_authz.py`

`app/security/recycle_authz.py` is a **runtime fallback** for installs where `permissions.py` could not be patched at deploy time. After inline integration (`scripts/integrate_ad_recycle_bin.py`), route constants and `ROUTE_PERMISSIONS` entries live in `permissions.py` and `apply_recycle_authz()` becomes a no-op. Keep the module for older trees; new installs should not depend on it.

## Permissions

| Permission | Default role | Endpoints / UI |
|------------|--------------|----------------|
| `ad.recycle.view` | Reader+ | `POST /api/ad/recycle-bin/search`, Users Recycle mode |
| `ad.restore` | Admin | `POST /api/ad/recycle-bin/restore` (typed `RESTORE`) |
| `audit.run` | Operator+ | `GET /api/ad/recycle-bin/status`, `POST /api/ad/audit/recycle-bin` |

Destructive restore is listed in `DESTRUCTIVE_ROUTES` and uses the consent dialog phrase **RESTORE**.

## Configuration

Under `ad_audit.recycle_bin` in `config.yaml` (see `docs/recycle-bin-config-snippet.yaml`):

- `enabled` — master switch for recycle features
- `restore_enabled` — allow live restore (dry run still available when false)
- `search_max` — cap per targeted search (default 25)
- `audit_max_rows` — cap for full audit scan
- `winrm_host` / `ad_server` — override DC for PowerShell

## UI surfaces

1. **Users → Recycle bin** — search by SAM, mail, UPN, campus ID, or any field; multi-select restore with dry run.
2. **AD Audit → Recycle** — full tombstone audit job; restore from Jobs report selection.
3. **Import reconcile inspector** — when `SAM_EXISTS_IN_AD` or `MAIL_EXISTS_IN_AD` is set, a read-only hint links to Recycle mode with the planned SAM or mail pre-filled.
4. **Users → Find** — when live AD returns no match, Warden optionally probes the recycle bin and shows a banner with a deep link (same pattern as Entra deleted-conflict hints on the Cloud tab).

Deep link: `?workspace=users&mode=recycle&recycle_q=…&recycle_mode=sam|mail|upn|ext3|query`.

## Jobs

| `run_type` | Purpose |
|------------|---------|
| `ad_recycle_audit` | Full scan → `AD_DELETED` rows |
| `ad_recycle_restore` | Per-account restore results (`RESTORED` / `FAILED`) |

## Install integration

`scripts/integrate_ad_recycle_bin.py` merges recycle config into `config.example.yaml` and removes legacy runtime route registration from `sync_remediation_routes.py` when present. Permissions and UI are tracked in git on current branches.

## Deliberately not implemented

- **Purge** — permanent removal from the recycle bin (no API; would need a separate destructive grant and cmdlet review).
- **Automatic restore on import** — collisions stay `SKIP` / `NEEDS_REVIEW`; recycle is triage only.

## Tests

- `tests/test_deleted_search.py` — LDAP filter / sort helpers
- `tests/test_recycle_analyze.py` — row shape + reconcile hint helpers
- `tests/test_recycle_audit.py`, `test_recycle_dry_run.py`, `test_recycle_restore_background.py`
- `tests/test_recycle_authz.py`, `test_recycle_bin_ps.py`
- `tests/test_security_authz.py::test_every_registered_route_is_classified`
