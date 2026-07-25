# Off-site deployment plan

## Goal

Allow authorized operators to use Argos AD Importer away from the MVSU network while keeping Active Directory, audit data, credentials, and destructive administrative endpoints private.

## Recommended architecture

Run the application on **MVSU-AZURE** or another Windows server permanently connected to the MVSU internal network. Do not move the active application workload to an ordinary public cloud host unless that host has a managed private tunnel into MVSU and is treated as an internal privileged server.

```text
Off-site administrator
        |
        | HTTPS + identity/MFA
        v
Private-access gateway / campus VPN / identity-aware proxy
        |
        | internal HTTPS only
        v
IIS reverse proxy on MVSU-AZURE (or dedicated internal app server)
        |
        | http://127.0.0.1:8080
        v
Argos AD Importer Windows service
        |
        +--> LDAPS 636 to MVSU domain controllers
        +--> local or WinRM AD Connect sync on MVSU-AZURE
        +--> Microsoft Graph over HTTPS
        +--> Exchange Online automation
        +--> protected local data/audit storage
```

### Preferred access choices

1. **Campus VPN** with MFA, then access an internal DNS name such as `https://argos-importer.mvsu.edu`.
2. **Identity-aware private access** such as Microsoft Entra Private Access, Cloudflare Access plus Tunnel, or an equivalent university-approved zero-trust product. The connector/tunnel must originate from the internal server; no inbound firewall rule should expose the app directly.
3. **RDP to a managed workstation/server** as an interim solution. This is less convenient but safer than publishing the current unauthenticated application.

Do **not** expose `0.0.0.0:8080` through NAT, port forwarding, or a public reverse proxy without strong authentication and application hardening.

## Why the application must remain network-adjacent to MVSU

The importer currently depends on:

- LDAPS/LDAP access to private MVSU domain controllers.
- A privileged AD service account capable of creating users and setting passwords.
- WinRM or local PowerShell access to MVSU-AZURE for Azure AD Connect synchronization.
- Exchange Online and Microsoft Graph application credentials.
- Local retained audit files containing student and employee data.

A public-cloud-only installation would therefore require a site-to-site VPN or equivalent private network path, DNS resolution for the internal domain, certificate trust for LDAPS, firewall changes, and secure remote-management access. That adds complexity without removing the primary risk.

## Current blockers to direct internet publication

Before any internet-facing access is considered, address these items:

- The web UI/API has no application authentication or authorization.
- The API includes live AD creation, edit, rename, disable/move, Entra deletion/restore, licensing, EXO alias repair, settings changes, job downloads, and report deletion.
- `config.yaml` currently binds the application to `0.0.0.0`.
- Audit reports and generated SSO documents contain personally identifiable information.
- The app stores privileged credentials in a local `.env` file.
- There is no explicit CSRF protection, trusted-proxy policy, request-size policy, rate limiting, or security-header policy.
- Local configuration contains environment-specific identifiers and should be separated from the repository defaults.

## Phase 1 — safe internal service

### 1. Dedicated runtime identity

Create a dedicated service identity rather than running under an administrator's personal account.

- Grant only the required OU permissions.
- Grant only the rights needed to run AD Connect sync or EXO actions.
- Prefer a group-managed service account where compatible.
- Deny interactive logon where practical.
- Document certificate-private-key access for EXO automation.

### 2. Install as a Windows service

Use WinSW, NSSM, or a native service wrapper to run:

```powershell
C:\ArgosImporter\.venv\Scripts\python.exe -m app.main
```

Operational requirements:

- Automatic delayed start.
- Restart on failure.
- Working directory fixed to the repository/application directory.
- Logs written to a protected directory or Windows Event Log.
- Service recovery configured without running multiple instances.
- Deployment performed from a tagged or pinned commit.

### 3. Bind only to loopback

Production configuration should use:

```yaml
server:
  host: 127.0.0.1
  port: 8080
  auto_stop_existing: false
```

Only IIS/nginx/Caddy or the approved local access connector should communicate with the Uvicorn listener.

### 4. Add an HTTPS reverse proxy

For a Windows-first deployment, use IIS with URL Rewrite and Application Request Routing, or another approved reverse proxy.

Minimum proxy behavior:

- HTTPS only.
- University-issued or publicly trusted certificate.
- Redirect HTTP to HTTPS.
- Restrict accepted host names.
- Set `X-Forwarded-Proto` and `X-Forwarded-For` correctly.
- Apply sensible upload/body-size limits for Argos CSV files.
- Disable directory browsing.
- Add `Cache-Control: no-store` for API responses containing PII where appropriate.
- Add HSTS, `X-Content-Type-Options: nosniff`, frame restrictions, and an appropriate Content Security Policy.

### 5. Restrict network access

Allow the service host only the network paths it needs:

- TCP 636 from app host to approved domain controllers.
- TCP 5985/5986 to MVSU-AZURE only when WinRM is required remotely.
- TCP 443 outbound to Microsoft Graph, login, and Exchange Online endpoints.
- HTTPS from the VPN/private-access gateway to the reverse proxy.
- No inbound access to port 8080 from other systems.

## Phase 2 — authentication and authorization

Implement defense in depth even when a VPN or identity-aware proxy is used.

### Recommended application model

Add OpenID Connect authentication with Microsoft Entra ID.

- Require tenant-only accounts.
- Require MFA through Conditional Access.
- Deny guest and consumer identities unless explicitly approved.
- Use group- or app-role-based authorization.
- Maintain server-side sessions with secure, HTTP-only, same-site cookies.
- Record the authenticated operator in every audit event.

Suggested roles:

| Role | Access |
|------|--------|
| `ArgosImporter.Reader` | View jobs/reports and run read-only audits |
| `ArgosImporter.Operator` | Preview, dry-run, and perform approved imports |
| `ArgosImporter.Admin` | User editor, remediation, settings, licensing, sync, deletion/restore |

All mutating routes should require `Operator` or `Admin`; destructive routes should require `Admin` and keep their existing confirmation mechanisms.

### Interim proxy authentication

An identity-aware proxy may provide the first authentication layer before native OIDC is implemented. Treat this only as an interim control unless the application validates a cryptographically protected identity assertion from a trusted proxy and rejects direct access.

## Phase 3 — secrets and configuration

### Separate safe defaults from production configuration

The repository should not carry live infrastructure values as its generic defaults.

Recommended layout:

```text
config.example.yaml         safe documented defaults
config.yaml                 production file, ignored by Git
.env                        secrets, ignored by Git
```

At minimum, remove or template:

- Internal IP addresses and host-specific deployment values where not needed for development.
- Entra application IDs.
- Certificate thumbprints.
- Student pilot allowlists.
- Any future tenant-specific secret or identifier.

### Secret storage

Preferred order:

1. Windows Credential Manager, DPAPI-protected secret file, managed identity-supported vault, or university-approved secrets manager.
2. A tightly ACL-protected `.env` file as a transitional solution.

Requirements:

- Only the service identity and designated administrators can read secrets.
- Rotate the AD password and Graph client secret after deployment work.
- Prefer certificate credentials or managed identities over long-lived client secrets where supported.
- Never copy production audit data or `.env` into Codex prompts, PRs, CI artifacts, or support bundles.

## Phase 4 — storage, backup, and retention

The `data/audit` directory includes sensitive reports and generated documents.

- Store it on an encrypted NTFS volume.
- Restrict ACLs to the service identity and designated administrators.
- Define a retention period rather than unlimited retention.
- Back up encrypted data only to an approved institutional target.
- Test restore procedures.
- Exclude audit files, uploaded CSVs, logs containing PII, and secrets from GitHub Actions artifacts.
- Consider deleting uploaded source files immediately after parsing when operationally acceptable.

## Phase 5 — reliability and observability

Add or verify:

- A health endpoint that distinguishes process health from LDAP/Graph/WinRM dependency health.
- Structured security/audit logs including operator identity, route/action, target object, dry-run/live mode, outcome, timestamp, and correlation/job ID.
- Windows service monitoring and alerts.
- Disk-capacity monitoring for `data/audit`.
- Certificate-expiration monitoring for HTTPS, LDAPS trust, and EXO authentication certificates.
- Backup status monitoring.
- A documented emergency stop and credential-revocation procedure.

## Codex implementation backlog

Implement the work in small pull requests rather than one large security rewrite.

### PR A — configuration safety and deployment documentation

- Add this deployment document.
- Add `config.example.yaml` with no live allowlists or environment identifiers.
- Ignore production `config.yaml` only after introducing a migration path that does not break existing installs.
- Add a startup warning when binding to a non-loopback address without an explicit acknowledgement setting.
- Update README and AGENTS documentation.
- Add tests for host-binding safety logic.

### PR B — reverse-proxy awareness and security headers

- Add a trusted-proxy configuration allowlist.
- Honor forwarded scheme/client address only from trusted proxies.
- Add configurable security headers.
- Add request-body limits for uploads.
- Add no-store response policy for sensitive downloads and API routes.
- Add tests that reject spoofed forwarded headers from untrusted clients.

### PR C — Entra OIDC login

- Add login, callback, logout, and session middleware.
- Validate issuer, tenant, audience, nonce, and state.
- Require authentication for UI and API routes, leaving only a minimal liveness endpoint anonymous.
- Avoid exposing access or ID tokens to browser JavaScript.
- Add session expiry and reauthentication behavior.
- Add tests with mocked OIDC validation.

### PR D — role-based authorization and audit attribution

- Map Entra app roles/groups to Reader, Operator, and Admin.
- Create reusable FastAPI dependencies for authorization.
- Classify every endpoint as read-only, mutating, or destructive.
- Store authenticated operator identity in job metadata and audit logs.
- Add authorization matrix tests.

### PR E — production service assets

- Add a WinSW/NSSM deployment example without credentials.
- Add IIS reverse-proxy documentation or scripts.
- Add firewall-rule examples scoped to approved sources/destinations.
- Add install, upgrade, rollback, backup, and restore runbooks.

## Acceptance test checklist

From an off-site device:

1. Access is impossible without VPN/private access and MFA.
2. Direct access to the server IP or port 8080 fails.
3. Reader can view reports but cannot run imports or mutations.
4. Operator can preview/dry-run and perform approved imports but cannot change privileged settings or destructive cloud actions.
5. Admin actions require the Admin role and retain typed confirmations.
6. LDAPS user lookup and dry-run succeed.
7. A controlled test account can be created and verified in the target OU.
8. AD Connect delta sync can be triggered and its result displayed.
9. Graph and EXO operations succeed without exposing credentials.
10. Audit records include the authenticated operator.
11. Sensitive downloads are not cached by the browser/proxy.
12. Service restart, server reboot, backup, and rollback are tested.

## Recommended immediate deployment decision

For the first production off-site release:

- Host the app on MVSU-AZURE or a dedicated internal Windows application server.
- Bind Uvicorn to `127.0.0.1`.
- Put IIS HTTPS in front of it.
- Require campus VPN with MFA or an approved identity-aware private-access product.
- Do not publish the current app directly to the internet.
- Complete native Entra OIDC and role-based authorization before treating the UI as broadly remotely accessible.
