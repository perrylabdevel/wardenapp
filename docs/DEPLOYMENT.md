# Deployment notes

## Environments

| Host | Role | Capabilities |
|------|------|--------------|
| **MVSU-AZURE** | Production target for app + AD Connect | LDAP to DCs, `Start-ADSyncSyncCycle`, full workflow |
| **AN1-IT-TECH** | Developer workstation | LDAP import works; AD sync blocked by host check |
| Domain controllers | `MVSU-DC6`, `mvsu-dc9`, `MVSU-DC3` | LDAPS 636, LDAP 389 |

## Production checklist (MVSU-AZURE)

1. Clone/copy repo to server
2. Python 3.11+, `pip install -r requirements.txt`
3. Copy `.env.example` → `.env` with service account credentials
4. Verify `config.yaml` OUs and DC list
5. `python -m app.main` or run as Windows Service / scheduled task
6. Confirm `GET /api/ad/test-connection` and `/api/ad/discover`
7. Dry-run import before live
8. After live import, use **Force Delta Sync** or enable `adsync.auto_sync_after_import`

## Security (v1)

- HTTP binds `127.0.0.1` only — use RDP tunnel or reverse proxy for remote access
- No UI authentication in v1
- Credentials in `.env` only
- Audit logs in `data/audit/` contain student PII — protect accordingly

## Service account permissions

Needs on student/staff target OUs:

- Create user objects
- Reset password (`unicodePwd` over LDAPS)
- Write extension attributes 1, 3, 9
- Write `msNPAllowDialin`, `c`, `userAccountControl`

## Azure AD Connect sync

```yaml
adsync:
  execution: winrm              # local = on MVSU-AZURE only; winrm = remote Invoke-Command
  winrm_host: MVSU-AZURE.mvsu.edu
  require_local_host: false     # only enforced when execution: local
```

**WinRM prerequisites (IT on MVSU-AZURE):**

1. `Enable-PSRemoting` / WinRM service running
2. Firewall allows WMI/WinRM from importer clients
3. Your domain account in local Administrators on MVSU-AZURE (or delegated rights to run ADSync cmdlets)

**Test from AN1-IT-TECH:**

```powershell
Invoke-Command -ComputerName MVSU-AZURE.mvsu.edu -ScriptBlock {
  Import-Module ADSync
  Get-ADSyncScheduler
}
```

Uses **current Windows login** (Kerberos) — no extra password in config if you're domain-authenticated.

## Future hardening

Accounts are created **on-prem**. Azure AD Connect syncs to Entra ID. Allow a delta sync cycle after bulk imports before expecting cloud-only features (M365 licensing, etc.).

## Future hardening

- API key or Windows integrated auth
- Run behind IIS/nginx with TLS
- Install as Windows Service
- Email summary after import
- Separate `usageLocation` if schema extended for M365
