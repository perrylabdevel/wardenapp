# Deployment notes

## Environments

| Host | Role | Capabilities |
|------|------|--------------|
| **MVSU-AZURE** | Production target for app + AD Connect + EXO automation | LDAP to DCs, `Start-ADSyncSyncCycle`, Exchange Online app-only auth |
| **AN1-IT-TECH** | Developer workstation | LDAP import; AD sync + EXO scripts via WinRM to MVSU-AZURE |
| Domain controllers | `MVSU-DC6`, `mvsu-dc9`, `MVSU-DC3` | LDAPS 636, LDAP 389 |

## Production checklist (MVSU-AZURE)

1. Clone/copy repo to server
2. Python 3.11+, `pip install -r requirements.txt`
3. Copy `.env.example` → `.env` with service account credentials
4. Verify `config.yaml` OUs, DC list, `user_editor.exo` block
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
- Write `msNPAllowDialin`, `c`, `userAccountControl`, `proxyAddresses` (user editor heal)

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

Uses **current Windows login** (Kerberos) when domain-authenticated — or `AD_BIND_USER` / `AD_BIND_PASSWORD` via the app's WinRM wrapper.

## Microsoft Graph (cloud check + audit sign-in)

`.env`:

```env
AZURE_TENANT_ID=
AZURE_CLIENT_ID=
AZURE_CLIENT_SECRET=
```

**App registration permissions (application, admin consent):**

| Permission | Used for |
|------------|----------|
| `AuditLog.Read.All` | AD audit M365 sign-in staleness |
| `User.Read.All` | User editor cloud check, cloud audit scan, mailbox proxy read |
| `Directory.Read.All` | Deleted-object conflict scan |
| `User.ReadWrite.All` | Entra soft-delete (cloud remediation), usage location on license assign, deleted-object purge |
| `Organization.Read.All` | M365 licensing — list subscribed SKUs |
| `LicenseAssignment.ReadWrite.All` | M365 licensing — assign/remove licenses |

## Exchange Online app-only certificate auth

Required for unattended **Fix cloud alias** (`user_editor.exo.execution: winrm`).

### 1. Create certificate on MVSU-AZURE (elevated PowerShell)

Run as **three separate commands** in the same session:

```powershell
$cert = New-SelfSignedCertificate -Subject "CN=Warden-EXO-Automation" -CertStoreLocation "Cert:\LocalMachine\My" -KeyExportPolicy NonExportable -KeySpec Signature -KeyLength 2048 -KeyAlgorithm RSA -HashAlgorithm SHA256 -NotAfter (Get-Date).AddYears(2)

$cert.Thumbprint

New-Item -ItemType Directory -Path C:\temp -Force | Out-Null; Export-Certificate -Cert $cert -FilePath C:\temp\warden-exo.cer
```

Grant the AD bind account **Read** on the private key: `certlm.msc` → Personal → Certificates → Warden-EXO-Automation → Manage Private Keys.

### 2. Entra app registration

1. **Certificates & secrets** → upload `C:\temp\warden-exo.cer` (public key only)
2. **API permissions** → Office 365 Exchange Online → Application → **Exchange.ManageAsApp** → **Grant admin consent**
3. **Roles and administrators** → **Exchange Recipient Administrator** → assign the **app** (service principal)

### 3. Install module on MVSU-AZURE

```powershell
Install-Module ExchangeOnlineManagement -Scope AllUsers
```

### 4. Test

```powershell
Connect-ExchangeOnline -AppId "<client-id>" -CertificateThumbprint "<thumbprint>" -Organization "mvsu.onmicrosoft.com" -ShowBanner:$false
Get-Mailbox alyssa.smith | Select-Object DisplayName, EmailAddresses
Disconnect-ExchangeOnline -Confirm:$false
```

### 5. `config.yaml`

```yaml
user_editor:
  exo:
    execution: winrm
    winrm_host: MVSU-AZURE.mvsu.edu
    app_id: "<client-id>"
    certificate_thumbprint: "<thumbprint>"
    organization: mvsu.onmicrosoft.com
```

Certificate expires in ~2 years — renew before expiry.

## Future hardening

- API key or Windows integrated auth
- Run behind IIS/nginx with TLS
- Install as Windows Service
- Email summary after import
- Separate `usageLocation` if schema extended for M365
