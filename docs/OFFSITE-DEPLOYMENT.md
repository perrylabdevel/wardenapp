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

```yaml
server:
  host: 127.0.0.1
  port: 8080
  auto_stop_existing: false
```

Do not bind the production service to `0.0.0.0` unless an explicit, documented exception is required.

### Tailscale Serve

```powershell
tailscale serve --bg http://127.0.0.1:8080
tailscale serve status
```

Use **Tailscale Serve**, not Tailscale Funnel. No inbound public firewall rule or NAT rule should expose TCP 8080. When practical, Windows Firewall should also prevent other LAN systems from reaching the backend port.

### Tailnet policy

Restrict access to designated administrative users or groups. Use a tagged server identity such as `tag:argos-server` and permit only required HTTPS access.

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

The runtime identity needs only the permissions required for approved OU/user operations, AD Connect sync, Exchange Online certificate access, configuration/secrets, and protected application data. Deny interactive logon where practical and document every delegated permission.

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
- Validation of issuer, tenant, audience, state, nonce, token timestamps, and signature.
- Tokens must not be exposed to browser JavaScript.
- Every UI and API route requires authentication except a minimal liveness endpoint.

A local break-glass administrator should not be enabled by default. If implemented later, it must use separately protected credentials, strong password hashing, explicit enablement, prominent audit events, and documented emergency-only procedures.

## Permission-based authorization

Avoid scattered checks such as `if user.is_admin`. Build one centralized authorization layer using FastAPI dependencies.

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

Suggested permissions:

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
- Destructive routes require a specific administrator permission and typed confirmation.
- UI controls may be hidden based on permissions, but every API endpoint must independently enforce authorization.
- Default-deny any route without an explicit authorization classification.

## Audit attribution

Every security-sensitive operation must record:

- Authenticated operator object ID and user principal name.
- Application role and effective permissions.
- Source IP through trusted proxy handling.
- Tailscale identity or device information when safely available.
- Session and correlation/job identifiers.
- Target object and action.
- Dry-run or live mode.
- Success, failure, and error category.
- UTC timestamp.

Do not trust arbitrary client-supplied Tailscale identity headers. Only consume documented identity assertions received through the expected local proxy path.

## Web security controls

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

Forwarded headers must only be honored from expected local proxy paths. Spoofed forwarded headers must be rejected or ignored.

## Secrets and configuration

```text
config.example.yaml         safe documented defaults
config.yaml                 production file, ignored by Git
.env                        transitional secret file, ignored by Git
```

Preferred secret storage:

1. Windows Credential Manager, DPAPI-protected storage, or an approved institutional secrets manager.
2. A tightly ACL-protected `.env` file as a transitional solution.

Only the service identity and designated administrators may read secrets. Prefer certificates or managed identities over long-lived client secrets. Never place `.env`, tokens, production audit data, or private certificates in Codex prompts, PRs, CI artifacts, or support bundles.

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

- A minimal anonymous liveness endpoint.
- An authenticated dependency-health endpoint for LDAP, Graph, WinRM, EXO, storage, and certificate status.
- Structured operational and security logs.
- Windows service monitoring and alerting.
- Disk-capacity and certificate-expiration monitoring.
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
- Add Windows Firewall examples preventing direct backend access.
- Document tailnet tags and least-privilege grants without organization secrets.
- Add a verification script confirming the backend is local-only and the tailnet HTTPS endpoint is healthy.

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

- Store authenticated operator identity and effective permissions with every action.
- Add session and correlation IDs.
- Add role-mapping configuration and an administrator view.
- Add protected audit export.
- Test that failed and denied operations are also attributed and logged.

## Acceptance test checklist

1. Backend listens only on `127.0.0.1:8080`.
2. TCP 8080 is not directly reachable through the internet, LAN, or tailnet.
3. Tailscale HTTPS hostname is reachable only by approved tailnet identities.
4. Tailscale Funnel is not enabled.
5. Unauthenticated users receive no application data.
6. Reader cannot mutate users or settings.
7. Operator cannot perform administrator-only actions.
8. Admin high-impact actions still require typed confirmation.
9. LDAPS lookup and dry-run succeed.
10. Controlled account creation succeeds in the target OU.
11. AD Connect delta sync succeeds.
12. Graph and EXO operations succeed without exposing credentials.
13. Audit records contain operator, target, action, outcome, and correlation ID.
14. Spoofed identity and forwarded headers do not alter authorization or attribution.
15. Sensitive responses and downloads are not cached.
16. Service restart, server reboot, Tailscale restart, upgrade, backup, restore, and rollback are tested.

## Recommended immediate deployment decision

- Keep Argos on MVSU-AZURE or another approved domain-connected Windows server.
- Install Argos as an automatic WinSW service under a dedicated domain identity.
- Bind Uvicorn only to `127.0.0.1:8080`.
- Use Tailscale Serve for private HTTPS access.
- Restrict the server using tailnet grants or ACLs.
- Do not use IIS unless a future institutional requirement specifically calls for it.
- Do not enable Tailscale Funnel.
- Complete native Entra OIDC authentication and permission-based RBAC before expanding access beyond a tightly controlled administrator group.
