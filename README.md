# Argos AD Importer

Cross-platform web application for importing Argos CSV exports into on-premises Active Directory (hybrid with Azure AD Connect / Entra ID).

**Documentation**

| Doc | Audience |
|-----|----------|
| [AGENTS.md](AGENTS.md) | AI agents — start here in a new chat |
| [docs/USER-EDITOR.md](docs/USER-EDITOR.md) | Single-user edit, proxy heal, cloud alias fix |
| [docs/FIELD-MAPPING.md](docs/FIELD-MAPPING.md) | Argos → AD column rules |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common errors and fixes |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | MVSU-AZURE production, EXO certificate auth |

## Features

### Import

- Upload Argos CSV (student or staff `emails.csv` format)
- Preview with reconcile mode (CREATE / SKIP / explicit UPDATE-LINK choices)
- Dry-run and live import; optional delta sync after import
- Password `{ID}@{FInitial}{LInitial}` generated server-side only

### AD Audit

- Read-only hygiene scan (duplicate IDs/mail, stale accounts, OU inventory)
- Argos CSV vs AD compare
- Remediation dry-run / live (move to process OU, disable)
- Optional M365 sign-in enrichment (Graph)

### User editor

- Find user by ID, SAM, mail/UPN, display name
- Edit attributes with dry-run / live
- On-prem proxy heal (preserves `x500`/`sip`; MOERA checked cloud-side)
- Guided rename (identity + CN + proxy heal)
- **Cloud check** — Entra alias drift vs on-prem
- **Fix cloud alias** — stale `@mvsu.onmicrosoft.com` via Exchange Online (Canvas routing)
- Deleted Entra object purge (opt-in, confirmed)

### Settings

- Edit `config.yaml` fields from the UI (OUs, domains, audit thresholds, etc.)

## Requirements

- Python 3.11+
- Network access to domain controllers (LDAPS recommended)
- Service account with rights to create users in target OUs and set passwords
- Optional: Azure app registration for Graph (audit sign-in, user editor cloud check)
- Optional: EXO app-only certificate on MVSU-AZURE for unattended cloud alias fix

## Setup

```bash
cd argos-ad-importer
python -m venv .venv
source .venv/Scripts/activate   # Windows Git Bash
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env`:

```env
AD_BIND_USER=svc-warden@mvsu.edu
AD_BIND_PASSWORD=your-password

# Optional — cloud check, audit M365 sign-in, deleted-object scan
AZURE_TENANT_ID=
AZURE_CLIENT_ID=
AZURE_CLIENT_SECRET=
```

Edit `config.yaml` — DC list, `ous.student` / `ous.staff`, `user_editor.exo` for cloud alias fix.

## Run

```bash
python -m app.main          # start (auto-stops a previous instance on the same port)
python -m app.main stop     # stop cleanly
python -m app.main status    # check if running
```

Open http://127.0.0.1:8080

## API (summary)

| Area | Endpoints |
|------|-----------|
| Health / config | `GET /api/health`, `/api/config`, `/api/config/settings` |
| Import | `POST /api/preview`, `POST /api/import` |
| AD audit | `POST /api/ad/audit`, `/api/ad/compare`, `/api/ad/remediate` |
| AD sync | `GET /api/ad/sync/status`, `POST /api/ad/sync` |
| User editor | `GET /api/ad/users/search`, `/detail`; `PUT /edit`; `POST /heal-proxies`, `/rename`, `/cloud-check`, `/fix-cloud-alias`, `/remove-deleted-object` |
| Jobs | `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/jobs/{id}/report/{type}` |

Full list in [AGENTS.md](AGENTS.md).

Audit CSV/JSON per job in `data/audit/`.

## Azure AD Connect sync

Sync runs on **MVSU-AZURE**. From other machines, use WinRM:

```yaml
adsync:
  execution: winrm
  winrm_host: MVSU-AZURE.mvsu.edu
  require_local_host: false
```

Uses `AD_BIND_USER` / `AD_BIND_PASSWORD` from `.env`. Off-domain clients:

```powershell
Set-Item WSMan:\localhost\Client\TrustedHosts -Value 'MVSU-AZURE.mvsu.edu' -Concatenate -Force
```

Details: [DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Domain Controllers

- `MVSU-DC6.mvsu.edu` (`10.0.0.6`)
- `mvsu-dc9.mvsu.edu` (`10.0.0.9`)
- `MVSU-DC3.mvsu.edu` (`10.0.1.3`)

LDAPS (636) preferred, LDAP (389) fallback.

## Safety

- Bind `127.0.0.1` by default
- Dry-run before live import and user-editor mutations
- Duplicate `extensionAttribute3` skipped on import
- Audit logs contain PII — protect `data/audit/`

## Planned features

- [docs/FUTURE-CLOUD-ALIAS-AUDIT.md](docs/FUTURE-CLOUD-ALIAS-AUDIT.md) — batch onmicrosoft alias scan/remediation in AD Audit
- [docs/FUTURE-NAME-LOOKUP.md](docs/FUTURE-NAME-LOOKUP.md) — paste name list → AD lookup
- [docs/FUTURE-MIXED-BATCH.md](docs/FUTURE-MIXED-BATCH.md) — mixed student/staff CSV uploads
