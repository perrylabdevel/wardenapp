# Argos AD Importer

Cross-platform web application for importing Argos CSV student exports into on-premises Active Directory.

**Documentation**

| Doc | Audience |
|-----|----------|
| [AGENTS.md](AGENTS.md) | AI agents — start here in a new chat |
| [docs/FIELD-MAPPING.md](docs/FIELD-MAPPING.md) | Argos → AD column rules |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common errors and fixes |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | MVSU-AZURE production notes |

## Features

- Upload one or more Argos CSV files (student enrollment export or staff `emails.csv` format)
- Transform rows into AD attributes (`sAMAccountName`, `userPrincipalName`, `mail`, extension attributes, password)
- Query AD for duplicate student IDs, account names, and email addresses
- Configurable `sAMAccountName` suffix strategies
- Dry-run and live import modes
- **Read-only AD audit scan** — duplicate IDs/mail/UPN/SAM, stale accounts, missing extAttr3, OU inventory
- **Argos CSV vs AD compare** — match, missing, mail/ID mismatch, AD-only accounts
- **Remediation dry-run / live** — move selected accounts to process OU, disable accounts
- Audit log per import job
- AD discovery endpoint for OU selection

## Requirements

- Python 3.11+
- Network access to domain controllers (LDAPS recommended)
- Service account with rights to create users in the target OU and set passwords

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
```

Edit `config.yaml`:

- Confirm DC list (`MVSU-DC6.mvsu.edu`, etc.)
- Set `ous.student` and `ous.staff` after running discovery

## Run

```bash
python -m app.main          # start (auto-stops a previous instance on the same port)
python -m app.main stop     # stop cleanly
python -m app.main status   # check if running
```

Open http://127.0.0.1:8080

If port 8080 is held by another application, change `server.port` in `config.yaml`.

## API

- `GET /api/health`
- `GET /api/ad/test-connection`
- `GET /api/ad/discover`
- `GET /api/ad/sync/status`
- `POST /api/ad/sync?policy_type=delta|initial`
- `POST /api/ad/audit` — read-only AD hygiene scan (optional `search_base`, `stale_days`)
- `POST /api/ad/compare` — cross-reference Argos CSV against AD (multipart CSV upload)
- `POST /api/ad/remediate` — move/disable selected accounts (`dry_run` defaults to true)
- `POST /api/preview`
- `POST /api/import`
- `GET /api/jobs/{job_id}`
- `GET /api/jobs/{job_id}/report/{results|summary|issues}` — download CSV

Every preview, dry-run, and live import writes CSV reports to `data/audit/`:

- `{job_id}-results.csv` — one row per student
- `{job_id}-summary.csv` — status counts
- `{job_id}-issues.csv` — parse/dedupe issues (when present)

## Domain Controllers

Configured defaults:

- `MVSU-DC6.mvsu.edu` (`10.0.0.6`)
- `mvsu-dc9.mvsu.edu` (`10.0.0.9`)
- `MVSU-DC3.mvsu.edu` (`10.0.1.3`)

The client tries LDAPS (636) first, then LDAP (389).

## Azure AD Connect sync

Sync runs on **MVSU-AZURE** (where the `ADSync` module is installed). From other machines (e.g. AN1-IT-TECH), use **WinRM** remoting:

```yaml
adsync:
  execution: winrm          # local | winrm
  winrm_host: MVSU-AZURE.mvsu.edu
  require_local_host: false
```

Uses **AD_BIND_USER** and **AD_BIND_PASSWORD** from `.env` via WinRM `-Credential` (password passed through subprocess env, not the command line). Required on **non-domain-joined** machines.

```yaml
adsync:
  execution: winrm
  winrm_host: MVSU-AZURE.mvsu.edu
  winrm_authentication: Negotiate   # try CredSSP or Basic if off-domain fails
  winrm_use_ssl: false              # set true with HTTPS WinRM (port 5986)
```

**Off-domain client setup** (run once on your PC as admin):

```powershell
Set-Item WSMan:\localhost\Client\TrustedHosts -Value 'MVSU-AZURE.mvsu.edu' -Concatenate -Force
```

**Test:**

```powershell
$sec = ConvertTo-SecureString $env:AD_BIND_PASSWORD -AsPlainText -Force
$cred = New-Object PSCredential($env:AD_BIND_USER, $sec)
Invoke-Command -ComputerName MVSU-AZURE.mvsu.edu -Credential $cred -Authentication Negotiate -ScriptBlock {
  Import-Module ADSync; Get-ADSyncScheduler
}
```

## Safety

- Bind to `127.0.0.1` by default
- Use dry-run before live imports
- Duplicate student IDs (`extensionAttribute3`) are skipped and reported
- Email/account suffixes are flagged for review
