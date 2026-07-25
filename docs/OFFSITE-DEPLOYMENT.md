# Off-site deployment plan

## Goal

Allow authorized operators to use Argos AD Importer away from the MVSU network while keeping Active Directory, audit data, credentials, and destructive administrative endpoints private.

The preferred deployment uses the existing Tailscale tailnet, an open-source Windows service wrapper, and native application authentication and authorization. IIS is not required.

## Recommended architecture

Run Argos on **MVSU-AZURE** or another domain-connected Windows server permanently connected to the MVSU internal network.

```text
Off-site administrator
        |
        | Tailscale encrypted tailnet
        | HTTPS + tailnet policy
        v
Tailscale Serve on the Windows server
        |
        | http://127.0.0.1:8080
        v
Argos AD Importer Windows service
        |
        +--> Entra ID OIDC authentication
        +--> application permission/RBAC enforcement
        +--> LDAPS 636 to MVSU domain controllers
        +--> local or WinRM AD Connect sync
        +--> Microsoft Graph over HTTPS
        +--> Exchange Online automation
        +--> protected local data/audit storage
```

This design separates responsibilities:

- **Tailscale** provides private network reachability, HTTPS termination, device identity, and tailnet access policy.
- **Argos** authenticates the human operator and decides what that operator may do.
- **WinSW** keeps the Python application running as an automatic Windows service.
- **Uvicorn** listens only on loopback and is not directly reachable from the LAN, tailnet, or internet.

## Immediate target configuration

### Argos listener

Production configuration should use:

```yaml
server:
  host: 127.0.0.1
  port: 8080
  auto_stop_existing: false
```

Do not bind the production service to `0.0.0.0` unless an explicit, documented exception is required.

### Tailscale Serve

Configure Tailscale Serve on the application server to proxy the tailnet HTTPS hostname to Argos:

```powershell
tailscale serve --bg http://127.0.0.1:8080
tailscale serve status
```

Use **Tailscale Serve**, not Tailscale Funnel. Funnel would intentionally publish the service outside the private tailnet.

No inbound public firewall rule or NAT rule should expose TCP 8080. When practical, the Windows Firewall should also prevent other LAN systems from reaching the backend port.

### Tailnet policy

Restrict access to the Argos server to designated administrative users or groups. Use a tagged server identity such as `tag:argos-server` and permit only the required HTTPS access.

Tailscale access is a network control, not a substitute for application authorization. Anyone allowed to reach the service must still authenticate inside Argos.

## Windows service design

Use **WinSW** as the preferred open-source Windows service wrapper. NSSM is an acceptable alternative, but WinSW should be the documented default.

Example layout:

```text
C:\Services\ArgosImporter\
    ArgosImporter.exe
    ArgosImporter.xml
    logs\

C:\ArgosImporter\
    app\
    .venv\
    config.yaml
    .env
    data\
```

Example WinSW configuration:

```xml
<service>
  <id>ArgosImporter</id>
  <name>Argos AD Importer</name>
  <description>Argos AD Importer FastAPI service</description>

  <executable>C:\ArgosImporter\.venv\Scripts\python.exe</executable>
  <arguments>-m app.main</arguments>
  <workingdirectory>C:\ArgosImporter</workingdirectory>

  <startmode>Automatic</startmode>
  <delayedAutoStart>true</delayedAutoStart>

  <onfailure action="restart" delay="10 sec" />
  <onfailure action="restart" delay="30 sec" />
  <onfailure action="restart" delay="60 sec" />

  <stoptimeout>30 sec</stoptimeout>

  <logpath>C:\Services\ArgosImporter\logs</logpath>
  <log mode="roll-by-size">
    <sizeThreshold>10240</sizeThreshold>
    <keepFiles>10</keepFiles>
  </log>
</service>
```

Operational requirements:

- Automatic delayed start.
- Restart on failure.
- Fixed working directory.
- Rolling logs in a protected directory.
- No duplicate service instances.
- Deployment from a tagged or pinned commit.
- Clean stop behavior during upgrades and server shutdown.

## Service identity

Do not run the production service under an administrator's personal account.

Prefer a dedicated domain service identity, and evaluate a group-managed service account where all required libraries and remote services are compatible.

The runtime identity needs only the permissions required for:

- Approved OU and user-management operations.
- AD Connect sync execution, locally or over WinRM.
- Exchange Online certificate private-key access.
- Reading application configuration and secrets.
- Writing protected logs, jobs, and audit data.

Deny interactive logon where practical and document every delegated permission.

## Application authentication

Tailscale determines whether a device or user may reach the server. Argos must separately determine the identity of the operator.

Implement Microsoft Entra ID authentication through OpenID Connect.

Requirements:

- Tenant-only accounts.
- MFA enforced through Conditional Access.
- Guest and consumer identities denied unless explicitly approved.
- Authorization based on Entra application roles or approved groups.
- Server-side sessions.
- Secure, HTTP-only, same-site cookies.
- Configurable idle and absolute session expiration.
- Login, callback, logout, and forced reauthentication behavior.
- Validation of issuer, tenant, audience, state, nonce, and token timestamps.
- Tokens must not be exposed to browser JavaScript.
- Every UI and API route requires authentication except a minimal liveness endpoint.

A local break-glass administrator should not be enabled by default. If implemented later, it must use a separately protected credential, strong password hashing, explicit enablement, prominent audit events, and documented emergency-only procedures.

## Permission-based authorization

Avoid scattered checks such as `if user.is_admin`. Build one centralized authorization layer using FastAPI dependencies.

Each route should declare a permission, for example:

```python
@router.post("/users/{username}/unlock")
async def unlock_user(
    username: str,
    operator=Depends(require_permission("user.unlock")),
):
    ...
```

Suggested initial roles:

| Role | Intended access |
|------|-----------------|
| `ArgosImporter.Reader` | View jobs, reports, health details, and read-only audits |
| `ArgosImporter.Operator` | Preview, dry-run, approved imports, unlocks, resets, and selected user changes |
| `ArgosImporter.Admin` | Settings, role administration, licensing, sync, destructive cloud actions, and all operator functions |

Suggested permissions include:

```text
job.view
report.view
audit.run
import.preview
import.execute
user.unlock
user.password_reset
user.update
user.disable
user.rename
entra.restore
entra.delete
license.manage
sync.trigger
settings.manage
role.manage
audit.export
```

Rules:

- Read-only routes require an explicit read permission.
- Mutating routes require a specific operator permission.
- Destructive routes require a specific administrator permission and retain typed confirmation safeguards.
- UI controls may be hidden based on permissions, but every API endpoint must independently enforce authorization.
- Default-deny any route without an explicit authorization classification.

## Audit attribution

Every security-sensitive operation must record:

- Authenticated operator object ID and user principal name.
- Application role and effective permissions.
- Source IP as interpreted through a trusted proxy policy.
- Tailscale identity or device information when safely available.
- Session and correlation/job identifiers.
- Target object.
- Action requested.
- Dry-run or live mode.
- Success, failure, and error category.
- UTC timestamp.

Do not trust arbitrary client-supplied Tailscale identity headers. Only consume identity assertions that are documented, cryptographically protected where applicable, and received through the expected local proxy path.

## Web security controls

Application authentication and RBAC must be accompanied by:

- CSRF protection for state-changing browser requests.
- Secure cookie settings.
- Trusted-host validation.
- Trusted-proxy configuration.
- Request-body and upload-size limits.
- Rate limiting for login and destructive operations.
- `Cache-Control: no-store` on sensitive responses and downloads.
- HSTS on the external HTTPS endpoint.
- `X-Content-Type-Options: nosniff`.
- Frame restrictions.
- An appropriate Content Security Policy.
- Generic client-facing errors with detailed server-side logging.

Forwarded headers must only be honored from the expected local Tailscale Serve proxy path. Spoofed forwarded headers from ordinary clients must be rejected or ignored.

## Secrets and configuration

Recommended layout:

```text
config.example.yaml         safe documented defaults
config.yaml                 production file, ignored by Git
.env                        transitional secret file, ignored by Git
```

Preferred secret-storage order:

1. Windows Credential Manager, DPAPI-protected storage, or an approved institutional secrets manager.
2. A tightly ACL-protected `.env` file as a transitional solution.

Requirements:

- Only the service identity and designated administrators may read secrets.
- Prefer certificates or managed identities over long-lived client secrets where supported.
- Rotate credentials after deployment work.
- Never place `.env`, tokens, production audit data, or private certificates in Codex prompts, PRs, CI artifacts, or support bundles.

## Storage, backup, and retention

The `data/audit` directory may contain student and employee information.

- Store it on an encrypted NTFS volume.
- Restrict ACLs to the service identity and designated administrators.
- Define retention periods.
- Back up only to an approved encrypted institutional target.
- Test restore procedures.
- Exclude PII, uploaded CSVs, audit files, and secrets from CI artifacts.
- Consider deleting uploaded source files immediately after parsing when operationally acceptable.

## Reliability and observability

Add or verify:

- A minimal anonymous liveness endpoint.
- An authenticated dependency-health endpoint for LDAP, Graph, WinRM, EXO, storage, and certificate status.
- Structured operational and security logs.
- Windows service monitoring and alerting.
- Disk-capacity monitoring.
- Certificate-expiration monitoring.
- Backup monitoring.
- A documented emergency stop, tailnet-revocation, session-revocation, and credential-revocation procedure.

## Codex implementation backlog

Implement this work as small, reviewable pull requests.

### PR A — service and configuration safety

- Add `config.example.yaml` with safe defaults.
- Add startup validation that rejects unsafe production binding unless explicitly acknowledged.
- Add WinSW service files and install, start, stop, upgrade, rollback, and uninstall scripts.
- Document service-account permissions.
- Add tests for host-binding and configuration validation.

### PR B — Tailscale Serve deployment

- Add PowerShell scripts to configure, display, reset, and verify Tailscale Serve.
- Keep Uvicorn on `127.0.0.1:8080`.
- Add Windows Firewall examples that prevent direct backend access.
- Document tailnet tags and least-privilege grants without embedding organization-specific secrets.
- Add a verification script that confirms the backend is local-only and the tailnet HTTPS endpoint is healthy.

### PR C — proxy safety and web hardening

- Add trusted-host and trusted-proxy configuration.
- Honor forwarded scheme and client address only from trusted proxy paths.
- Add security headers, no-store policies, CSRF protection, and request-size limits.
- Add rate limiting for authentication and high-impact operations.
- Add tests for spoofed forwarding headers and cross-site state-changing requests.

### PR D — Entra OIDC authentication

- Add login, callback, logout, and session middleware.
- Validate issuer, tenant, audience, state, nonce, timestamps, and signature.
- Require authentication for all UI/API routes except liveness.
- Keep tokens server-side.
- Add idle and absolute expiration.
- Add mocked OIDC tests.

### PR E — permission-based RBAC

- Define a permission catalog and default Reader, Operator, and Admin mappings.
- Implement reusable FastAPI authorization dependencies.
- Classify every endpoint and default-deny unclassified routes.
- Enforce authorization in APIs independently of the UI.
- Add a complete authorization-matrix test suite.

### PR F — audit attribution and administration

- Store authenticated operator identity and effective permission with every action.
- Add session and correlation IDs.
- Add role-mapping configuration and an administrator view.
- Add protected audit export.
- Add tests confirming failed and denied operations are also attributed and logged.

## Acceptance test checklist

From an off-site managed device:

1. The Argos backend listens only on `127.0.0.1:8080`.
2. TCP 8080 is not reachable directly through the internet, LAN, or tailnet.
3. The Tailscale HTTPS hostname is reachable only by approved tailnet identities.
4. Tailscale Funnel is not enabled.
5. An unauthenticated user receives no application data and cannot call privileged APIs.
6. A Reader can view approved reports but cannot mutate users or settings.
7. An Operator can run approved imports and selected account operations but cannot perform administrator-only actions.
8. An Admin can perform explicitly granted high-impact actions while typed confirmation remains required.
9. LDAPS user lookup and dry-run succeed.
10. A controlled test account can be created and verified in the target OU.
11. AD Connect delta sync can be triggered and its result displayed.
12. Graph and EXO operations succeed without exposing credentials.
13. Audit records contain the authenticated operator, target, action, outcome, and correlation ID.
14. Spoofed identity and forwarded headers do not change audit attribution or authorization.
15. Sensitive responses and downloads are not cached.
16. Service restart, server reboot, Tailscale restart, upgrade, backup, restore, and rollback are tested.

## Recommended immediate deployment decision

For the first secured off-site release:

- Keep Argos on MVSU-AZURE or another approved domain-connected Windows server.
- Install Argos as an automatic WinSW service under a dedicated domain identity.
- Bind Uvicorn only to `127.0.0.1:8080`.
- Use Tailscale Serve for private HTTPS access.
- Restrict the server using tailnet grants or ACLs.
- Do not use IIS unless a future institutional requirement specifically calls for it.
- Do not enable Tailscale Funnel.
- Complete native Entra OIDC authentication and permission-based RBAC before expanding access beyond a tightly controlled administrator group.
