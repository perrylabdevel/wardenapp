# Off-site deployment plan

> **Shipped on `master`.** Operator checklist: [SETUP-GUIDE.md](SETUP-GUIDE.md).
> Clean pilot host: [SETUP-GUIDE-SERVER-2025.md](SETUP-GUIDE-SERVER-2025.md).
>
> **This document is the Tailscale-published design.** Most of the security
> model — native authn/authz, WinSW, the CSP — carries over unchanged to the
> public deployment at `warden.mvsu.edu`. The one part that does *not* is
> loopback binding: with nginx on a separate host, Warden listens on the LAN and
> the protection loopback gave for free is replaced by an explicit binding
> acknowledgement, a scoped Windows Firewall rule, and `trusted_proxies`. See
> [SETUP-GUIDE-WARDEN-MVSU-EDU.md](SETUP-GUIDE-WARDEN-MVSU-EDU.md) §3.

## Goal

Allow authorized operators to use Warden away from the MVSU network while keeping Active Directory, audit data, credentials, and destructive administrative endpoints private.

The preferred deployment uses the existing Tailscale tailnet, an open-source Windows service wrapper, and native application authentication and authorization. IIS is not required.

## Recommended architecture

Run Warden on **MVSU-AZURE** or another domain-connected Windows server permanently connected to the MVSU internal network.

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
Warden Windows service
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
- **Warden** authenticates the human operator and decides what that operator may do.
- **WinSW** keeps the Python application running as an automatic Windows service.
- **Uvicorn** listens only on loopback and is not directly reachable from the LAN, tailnet, or internet.

## Immediate target configuration

### Warden listener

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

Restrict access to designated administrative users or groups. Use a tagged server identity such as `tag:warden-server` and permit only required HTTPS access.

Tailscale access is a network control, not a substitute for application authorization. Anyone allowed to reach the service must still authenticate inside Warden.

## Windows service design

Use **WinSW** as the preferred open-source Windows service wrapper. NSSM is an acceptable alternative, but WinSW should be the documented default.

Example layout:

```text
C:\Services\Warden\
    Warden.exe
    Warden.xml
    logs\

C:\Warden\
    app\
    .venv\
    config.yaml
    .env
    data\
```

The shipped definition, `deploy/winsw/Warden.xml`, is a template:
`Install-WardenService.ps1` substitutes `{{SERVICE_ID}}`, `{{DISPLAY_NAME}}`,
`{{APP_ROOT}}`, and `{{SERVICE_ROOT}}` from its parameters and writes the
rendered file next to the WinSW executable. One template therefore installs
several independent instances (see [Side-by-side validation](#side-by-side-validation)).

```xml
<service>
  <id>{{SERVICE_ID}}</id>
  <name>{{DISPLAY_NAME}}</name>
  <executable>{{APP_ROOT}}\.venv\Scripts\python.exe</executable>
  <arguments>-m app.main</arguments>
  <workingdirectory>{{APP_ROOT}}</workingdirectory>
  <startmode>Automatic</startmode>
  <delayedAutoStart>true</delayedAutoStart>
  <onfailure action="restart" delay="10 sec" />
  <stoptimeout>30 sec</stoptimeout>
  <logpath>{{SERVICE_ROOT}}\logs</logpath>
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

Tailscale determines whether a device or user may reach the server. Warden must separately determine the identity of the operator.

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

Roles (implemented in `app/security/permissions.py`):

| Role | Intended access |
|------|-----------------|
| `Warden.Reader` | View jobs, reports, health details, and read-only audits |
| `Warden.Observer` | Training mode: everything an Operator can *preview*, run against the real directory, and nothing it can apply |
| `Warden.Operator` | Preview, dry-run, approved imports, unlocks, resets, and selected user changes |
| `Warden.Admin` | Settings, role administration, licensing, sync, destructive cloud actions, and all operator functions |

Permission catalog, grouped by the lowest role that holds it. Two reader-tier
permissions are deliberately separable from `user.view`, because both expose far
more of the directory in one request than a single-account lookup does:
`user.browse` (the Users directory grid) and `user.lookup_batch` (the paste
list). A deployment that overrides `role_permissions` for `reader` must list them
explicitly, or those two surfaces return 403 while single-user search still works.

```text
Reader     job.view  report.view  audit.run  settings.view
           server.view  sync.view  user.view  user.browse
           user.lookup_batch

Observer   import.preview  import.execute  user.update  user.disable
           user.enable  user.rename  notification.send  cloud.remediate
           entra.enable

Operator   user.unlock  user.password_reset  write.execute  artifact.download
           sync.trigger  audit.export

Admin      entra.restore  entra.delete  entra.link  license.manage  settings.manage
           role.manage  server.restart  job.delete  ad.delete
```

`write.execute` is the odd one and worth reading twice. It gates no route. For
almost every mutating feature the preview and the live write are the *same*
endpoint, told apart by a `dry_run` field the client picks — so route permission
cannot tell them apart, and the permission that lets someone preview a disable is
the one that performs it. `write.execute` is checked once, where a request body
asks for `dry_run: false`. An account without it reaches every preview and no
commit; that is the whole of `Warden.Observer`.

Two consequences worth stating:

- `artifact.download` exists because an Observer holds `import.execute` in order
  to dry-run a create, and student SSO packets carry initial passwords. "May
  preview a create" must not imply "may read the credentials a real one
  produced".
- Endpoints with no dry run at all — sync, licence assignment, job deletion,
  settings, restart, the exports — cannot be protected by `write.execute`,
  because there is nothing to catch. An Observer is kept out of those by not
  holding their permission, which `COMMITTING_ROUTES` in `permissions.py` asserts.

Roles are strictly nested: Admin holds every permission, Operator holds every
Observer permission, Observer holds every Reader permission. `GET /api/auth/roles` returns the live mapping together with
the full route matrix, and role overrides may be set in
`security.auth.role_permissions` (an unknown permission name fails startup).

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
config.example.yaml         documented template for a fresh install
config.yaml                 live install settings, tracked in Git (no secrets)
.env                        secrets only, ignored by Git
```

`config.yaml` is **install configuration** — OUs, domains, sync, audit, auth
tenant/client IDs, Tailscale redirect URL, and feature flags. It is not
per-operator: everyone who signs into this Warden reads the same file. Commit it
in a private repo so every clone gets the same application settings; copy
`.env` separately on each host.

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

## Implementation status

The plan below is implemented in this repository. Sign-in is **off by default**
(`security.auth.enabled: false`) so a console-only development install keeps
working; it must be turned on before any off-site access.

> **A loopback bind does not make an instance private while Tailscale Serve is
> configured.** Serve proxies *from* the tailnet *into* `127.0.0.1`, so
> `server.host: 127.0.0.1` stops LAN access but not tailnet access — the two controls
> defend against different things. An instance started on a port that Serve already
> publishes is reachable tailnet-wide the moment it binds, and with
> `security.auth.enabled: false` every one of those requests runs as
> `Warden.Admin`. Serve configuration also **persists across reboots and app restarts**,
> so a mapping left over from earlier testing silently applies to whatever next listens
> on that port.
>
> Before starting any instance with sign-in disabled, check what is published:
>
> ```powershell
> tailscale serve status
> ```
>
> Either pick a port that Serve does not map, or clear the mapping
> (`tailscale serve --https=<port> off`). This applies to test instances too: they are
> typically wired to the same `.env` and the same live AD credentials as production.

| Area | Where |
|------|-------|
| Permission catalog, roles, route table | `app/security/permissions.py` |
| Operator identity and audit attribution context | `app/security/identity.py` |
| Server-side sessions and login state | `app/security/sessions.py` |
| Entra OIDC code flow with PKCE | `app/security/oidc.py` |
| Sign-in, sign-out, role administration API | `app/security/routes.py` |
| Proxy trust, authz, CSRF, headers, limits | `app/security/middleware.py` |
| Config parsing and startup validation | `app/security/settings.py` |
| Structured security events | `app/security/events.py` |
| WinSW service files and lifecycle scripts | `deploy/winsw/` |
| Tailscale Serve, firewall, verification scripts | `deploy/tailscale/` |
| Documented example configuration | `config.example.yaml` |

### PR A — service and configuration safety

- `config.example.yaml` carries safe documented defaults.
- `validate_server_binding()` refuses to start on a non-loopback listener unless
  both `security.binding.allow_non_loopback` and
  `security.binding.acknowledge_insecure_binding` are set. The check runs before
  the socket is opened and again during application startup.
- `deploy/winsw/Warden.xml` plus `Install-WardenService.ps1` and
  `Manage-WardenService.ps1` (start, stop, restart, status, upgrade, rollback,
  uninstall). Upgrade and rollback deploy a pinned git ref and then run the
  deployment verification script.
- Service-account guidance is in the service definition and in this document.
- Tests: `tests/test_security_config.py`.

### PR B — Tailscale Serve deployment

- `deploy/tailscale/Set-TailscaleServe.ps1` publishes `http://127.0.0.1:8080`
  and refuses to run when Funnel is enabled (checks `AllowFunnel` in
  `serve status --json`, not the text of `funnel status`, which echoes the
  Serve config once Serve exists).
- `Reset-TailscaleServe.ps1` clears Serve and Funnel for emergency revocation.
- `Set-WardenFirewall.ps1` blocks inbound TCP 8080 as defense in depth. Loopback
  is unaffected, so the local Serve proxy keeps working.
- `Test-WardenDeployment.ps1` verifies loopback liveness, that no routable
  address answers on the backend port, that Funnel is off, that Serve points at
  loopback, and that the tailnet endpoint refuses unauthenticated API calls.
  Runs under Windows PowerShell 5.1 and PowerShell 7 (deploy scripts ship with
  a UTF-8 BOM so 5.1 parses them correctly).

### PR C — proxy safety and web hardening

- Forwarded scheme and client address are honored **only** when the socket peer
  is in `security.web.trusted_proxies`; a spoofed header from any other peer is
  ignored and attribution falls back to the socket address.
- `security.web.trusted_hosts` rejects unexpected Host headers.
- Security headers on every response: CSP, `X-Content-Type-Options`,
  `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`,
  `Cross-Origin-Opener-Policy`, and HSTS on HTTPS.
- `Cache-Control: no-store` on API responses and on every download.
- Double-submit CSRF on state-changing requests, bound to the server-side session.
- `Content-Length` limit, login rate limiting, and destructive-operation rate
  limiting.
- Tests: `tests/test_security_web.py`.

### PR D — Entra OIDC authentication

- Authorization-code flow with PKCE, single-use state, and nonce.
- The ID token is validated for signature (tenant JWKS), issuer, audience,
  tenant, nonce, and timestamps before a session exists.
- Tokens stay server-side; the browser receives an opaque session id in an
  HTTP-only, Secure, SameSite=Lax cookie.
- Idle and absolute session expiry, sign-out, and bulk session revocation.
- Guest and external identities are refused unless `allow_guests` is set.
- A sign-in with no mapped Warden role is refused outright.
- Tests: `tests/test_security_oidc.py` (mocked tenant, real RSA signatures).

### PR E — permission-based RBAC

- One route table classifies every endpoint. A path with no classification never
  reaches a handler.
- `tests/test_security_authz.py::test_every_registered_route_is_classified`
  fails the build when a new endpoint is added without a decision, and startup
  logs the same finding.
- Route matching uses this table's own path templates rather than the web
  framework's route tree, so authorization does not depend on framework internals.
- Enforcement is in the middleware, ahead of the endpoint, so hiding a UI control
  is never what protects an operation.

### PR F — audit attribution and administration

- Every job records the operator object id, UPN, display name, roles, effective
  permissions, session id, source IP, Tailscale identity when trustworthy, and a
  correlation id. `AuditLogger.create_job()` reads them from a request-scoped
  context, so no service signature had to change.
- The job index and its CSV export carry operator and correlation id.
- `X-Correlation-ID` is returned on every response.
- Denied, unauthenticated, and failed operations emit structured security events
  with the same attribution.
- `GET /api/auth/roles` returns the role/permission mapping and the full route
  matrix; `POST /api/auth/sessions/revoke-all` is the emergency session cut-off.
- Tests: `tests/test_security_audit_attribution.py`.

## Deliberate refinements to the original plan

- **`sync.trigger` is an operator permission**, not administrator-only. Staged
  live import drives create → sync → license from the browser, so an operator
  who may import must be able to trigger the sync that import depends on.
- **Student SSO artifact downloads require `import.execute`**, not `report.view`.
  Those packets contain initial credentials and are not reader-level material.
- **`/static` is anonymous.** The app shell must load before sign-in so the login
  redirect can render. It contains no application data.
- **Cloud remediation uses the phrase `CONFIRM`** because one endpoint serves
  both soft-delete and restore.
- **`config.yaml` stays tracked in Git.** It holds no secrets, and the running
  install depends on it. Secrets come from the environment; `config.example.yaml`
  is the documented template.
- **CSP allows no external origin, and no script loosener.** Tailwind is built into
  `app/static/vendor/tailwind.css` and committed, so `script-src` is plain `'self'`:
  `'unsafe-eval'` left with the CDN compiler, and `'unsafe-inline'` left when the
  theme bootstrap moved out of `index.html` and into the generated
  `app/static/themes/boot.js`. Regenerate the CSS
  with `npm run build:css` after changing markup or class names; Node is a build-time
  dependency only, never a runtime one.
- **CSRF is enforced only when a session exists.** With sign-in disabled there is
  no session to bind a token to; this is one more reason not to run that way
  off-site.

## Side-by-side validation

A new release can run beside the current one on the same host so the running
install is never the thing under test. Instances are independent because the
port, pid file, and data directory all come from each install's own
`config.yaml`, and startup only ever stops a listener on *its own* port
(`ensure_port_available()` in `app/server_process.py`).

| | Current | Under test |
|---|---------|-----------|
| Application root | `C:\Warden` | `C:\Warden-next` |
| Service id | `Warden` | `WardenNext` |
| `server.port` | 8080 | 8081 |
| `server.pid_file` | `data/server.pid` | `data/server.pid` (its own tree) |
| `paths.audit` | `data/audit` | `data/audit` (its own tree) |
| Tailnet endpoint | `https://<host>` | `https://<host>:8443` |

```powershell
.\deploy\winsw\Install-WardenService.ps1 -WinSwExe C:\Downloads\WinSW-x64.exe `
    -ServiceId WardenNext -DisplayName 'Warden (next)' `
    -AppRoot C:\Warden-next -ServiceRoot C:\Services\WardenNext

.\deploy\tailscale\Set-TailscaleServe.ps1 -BackendPort 8081 -HttpsPort 8443
.\deploy\tailscale\Test-WardenDeployment.ps1 -BackendPort 8081
```

Three constraints while both are running:

- **Only one instance performs live writes at a time.** Both bind the same
  directory with the same service account; the isolation is process-level, not
  directory-level. Use dry-run and read-only audits on the test instance, and
  schedule any live write test for a window when nobody is importing.
- **Do not point both instances at one `paths.audit` directory.** Concurrent
  writers to `_index.json` can drop entries. Keep the trees separate and copy
  the old `data/audit` across at cutover; the index rebuilds if absent.
- **The test instance needs its own virtualenv** — this release adds
  `pyjwt[crypto]`.

Step-by-step operator instructions, including the cutover and rollback points,
are in [SETUP-GUIDE.md](SETUP-GUIDE.md).

## Operating notes

### Enabling sign-in

1. Register an Entra application with redirect URI
   `https://<tailnet-host>/auth/callback` (Web platform).
2. Define app roles `Warden.Reader`, `Warden.Observer`, `Warden.Operator`, and
   `Warden.Admin`, and assign them to operators. `Warden.Observer` is the one to
   hand out while people are still learning the tool: it reaches every preview
   and no live write.
3. Require MFA for the application through Conditional Access.
4. Set `WARDEN_OIDC_CLIENT_ID` and `WARDEN_OIDC_CLIENT_SECRET` in the service
   environment (never in `config.yaml` or `.env` — the security layer reads OIDC
   secrets from `os.environ` only).
5. In `config.yaml` set `security.auth.enabled: true`, `tenant_id`,
   `redirect_url`, and `security.web.trusted_hosts` to the tailnet hostname
   (include `127.0.0.1` and `localhost` if operators also use console access).
6. Restart the service and confirm `GET /api/jobs` returns 401 without a session.

### Emergency procedures

| Situation | Action |
|-----------|--------|
| Revoke remote access | `deploy/tailscale/Reset-TailscaleServe.ps1` |
| Revoke every operator session | `POST /api/auth/sessions/revoke-all` with `X-Warden-Confirm: REVOKE` |
| Stop the service | `Manage-WardenService.ps1 -Action Stop` |
| Roll back a release | `Manage-WardenService.ps1 -Action Rollback -Ref <tag>` |
| Verify the deployment | `deploy/tailscale/Test-WardenDeployment.ps1 -PublicUrl https://<host>` |

Restarting the service invalidates all sessions by design: sessions live in
process memory.

## Acceptance test checklist

"Automated" items run in `pytest`; "script" items run from
`deploy/tailscale/Test-WardenDeployment.ps1`. The rest need a live environment.

| # | Check | Covered by |
|---|-------|-----------|
| 1 | Backend listens only on `127.0.0.1:8080` | Automated + script |
| 2 | TCP 8080 not reachable from internet, LAN, or tailnet | Script |
| 3 | Tailnet hostname reachable only by approved identities | Manual (tailnet ACL review) |
| 4 | Tailscale Funnel is not enabled | Script |
| 5 | Unauthenticated users receive no application data | Automated |
| 6 | Reader cannot mutate users or settings | Automated |
| 7 | Operator cannot perform administrator-only actions | Automated |
| 8 | Admin high-impact actions require typed confirmation | Automated |
| 9 | LDAPS lookup and dry-run succeed | Manual (live directory) |
| 10 | Controlled account creation succeeds in the target OU | Manual (live directory) |
| 11 | AD Connect delta sync succeeds | Manual (live directory) |
| 12 | Graph and EXO operations succeed without exposing credentials | Manual (live tenant) |
| 13 | Audit records contain operator, target, action, outcome, correlation id | Automated |
| 14 | Spoofed identity and forwarded headers do not alter authz or attribution | Automated |
| 15 | Sensitive responses and downloads are not cached | Automated |
| 16 | Restart, reboot, Tailscale restart, upgrade, backup, restore, rollback | Manual + `Manage-WardenService.ps1` |

Run the automated set with:

```bash
pytest -q tests/test_security_config.py tests/test_security_authz.py \
         tests/test_security_web.py tests/test_security_oidc.py \
         tests/test_security_audit_attribution.py
```

## Recommended immediate deployment decision

- Keep Warden on MVSU-AZURE or another approved domain-connected Windows server.
- Install Warden as an automatic WinSW service under a dedicated domain identity.
- Bind Uvicorn only to `127.0.0.1:8080`.
- Use Tailscale Serve for private HTTPS access.
- Restrict the server using tailnet grants or ACLs.
- Do not use IIS unless a future institutional requirement specifically calls for it.
- Do not enable Tailscale Funnel.
- Complete native Entra OIDC authentication and permission-based RBAC before expanding access beyond a tightly controlled administrator group.
