# Deployment notes

> These notes describe the **tailnet** posture — Warden on loopback, published by
> Tailscale Serve. For the move to a public name behind nginx
> (`warden.mvsu.edu`), see
> [SETUP-GUIDE-WARDEN-MVSU-EDU.md](SETUP-GUIDE-WARDEN-MVSU-EDU.md) (the Windows
> host), [SETUP-GUIDE-NGINX-LINUX.md](SETUP-GUIDE-NGINX-LINUX.md) (the proxy
> host), and
> [NETWORK-HANDOFF-WARDEN-MVSU-EDU.md](NETWORK-HANDOFF-WARDEN-MVSU-EDU.md) (the
> FortiGate ask, for the network engineer).
> Everything below about which host can reach what still applies to both.

## Environments

| Host | Role | Capabilities |
|------|------|--------------|
| **MVSU-AZURE** | Production target for app + AD Connect + EXO automation | LDAP to DCs, `Start-ADSyncSyncCycle`, Exchange Online app-only auth |
| **AN1-IT-TECH** | Developer workstation | LDAP import; AD sync + EXO scripts via WinRM to MVSU-AZURE |
| Domain controllers | `MVSU-DC6`, `mvsu-dc9`, `MVSU-DC3` | LDAPS 636, LDAP 389 |

## Production checklist (MVSU-AZURE)

The sign-in and off-site access release is on **`master`**. For a first install
or side-by-side upgrade, follow [SETUP-GUIDE.md](SETUP-GUIDE.md). For a clean
domain-joined pilot host run in console mode, see
[SETUP-GUIDE-SERVER-2025.md](SETUP-GUIDE-SERVER-2025.md).

1. Clone the repo and `git switch master`
2. Python 3.11+, `python -m venv .venv`, `pip install -r requirements.txt`
3. Copy `.env.example` → `.env` with service account credentials
4. Verify `config.yaml` — OUs, DC list, `user_editor.exo`, and the `security:` block
5. Confirm `server.host: 127.0.0.1` (startup refuses a routable bind otherwise)
6. Smoke test: `python -m app.main`, then `GET /api/health/dependencies`
7. Install as a WinSW service (`deploy/winsw/`) or run in console mode for a pilot
8. Publish with Tailscale Serve (`deploy/tailscale/Set-TailscaleServe.ps1`) — never bind `:8080` wide or use Funnel
9. Enable Entra sign-in before any off-site use (Phase 5 of the setup guide)
10. Dry-run import before live; after live import use **Force Delta Sync** or `adsync.auto_sync_after_import`

## Security and remote access

Warden binds **loopback only** (`127.0.0.1:8080`). Remote operators reach it
through **Tailscale Serve** on HTTPS, never by opening TCP 8080 to the LAN or
internet.

| Layer | What it does |
|-------|----------------|
| Tailscale | Private reachability, HTTPS termination, tailnet ACLs |
| Entra OIDC | Operator sign-in, MFA (via Conditional Access), app roles |
| Warden RBAC | Per-route permissions; destructive actions need typed confirmation |
| WinSW / console | Keeps the Python process running |

Sign-in is **off by default** (`security.auth.enabled: false`) for console-only
development. Never publish the app off-site with sign-in disabled — every
request then runs as a full-rights local operator.

**Secrets:**

- `.env` — `AD_BIND_*`, `AZURE_*` (Graph daemon app for audit, licensing, EXO)
- Machine environment — `WARDEN_OIDC_CLIENT_SECRET` (and optionally
  `WARDEN_OIDC_CLIENT_ID`). The security layer reads OIDC secrets from
  `os.environ` only; putting them in `.env` does not work.

Full design: [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md). Step-by-step rollout:
[SETUP-GUIDE.md](SETUP-GUIDE.md). Verification script:
`deploy/tailscale/Test-WardenDeployment.ps1` (runs under Windows PowerShell 5.1
or PowerShell 7).

Audit logs in `data/audit/` contain student PII — restrict ACLs to the service
identity and named administrators; back up only to approved encrypted targets.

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
| `UserAuthenticationMethod.ReadWrite.All` | User editor — update Entra MFA authentication phone |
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

- Separate `usageLocation` attribute if the AD schema is extended for M365
- Email summary after import
- Dedicated `svc-warden` domain identity with OU-scoped delegation (see setup guides)
