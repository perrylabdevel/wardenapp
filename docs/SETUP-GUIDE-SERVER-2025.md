# Setup guide — Windows Server 2025 pilot, console mode

A clean build of Warden on a new domain-joined Windows Server 2025 host, run as a
foreground console process rather than a Windows service.

> **Which guide is this?** There are now two ways Warden gets published, and
> this one builds the **tailnet** posture: reachable over Tailscale Serve by
> people on the institutional tailnet. If the host is going to answer at a
> public name behind nginx — `warden.mvsu.edu` — build it with
> [SETUP-GUIDE-WARDEN-MVSU-EDU.md](SETUP-GUIDE-WARDEN-MVSU-EDU.md) instead,
> build the proxy with
> [SETUP-GUIDE-NGINX-LINUX.md](SETUP-GUIDE-NGINX-LINUX.md), and give the network
> engineer
> [NETWORK-HANDOFF-WARDEN-MVSU-EDU.md](NETWORK-HANDOFF-WARDEN-MVSU-EDU.md).
>
> Phases 0–4 and 6–8 below apply to both; only **Phase 5** (publishing) and the
> tailnet-shaped `redirect_url` / `trusted_hosts` differ.

For upgrading **beside a live install** on MVSU-AZURE, use
[SETUP-GUIDE.md](SETUP-GUIDE.md) instead.

This is **not** the same job as [SETUP-GUIDE.md](SETUP-GUIDE.md). That guide
installs a new release beside an existing one on MVSU-AZURE and cuts over. This
one assumes an empty machine with no live instance to protect, which removes the
side-by-side dance and the cutover window — but adds first-time decisions that
are far cheaper to make now than to retrofit.

Console mode is a deliberate choice for a pilot: you can watch the log, restart
freely, and you are not committing to a service account or a WinSW install
before you know you are keeping the host. Install the service last, once the
host has earned it.

Throughout:

- `<host>` is the Tailscale hostname of the pilot server, e.g. `warden-pilot.tailXXXX.ts.net`.
- Elevated PowerShell on the pilot server unless stated otherwise.
- Either PowerShell 5.1 or 7 works for the bundled scripts.

---

## Phase 0 — Decide these before you build

### The AD credential

`.env` holds `AD_BIND_USER` and `AD_BIND_PASSWORD` in plaintext, and that
credential performs every AD write. Using a Domain Admin means a leaked `.env`
exposes the whole forest.

The app needs far less than that:

| Operation | Right needed |
|-----------|--------------|
| Create and modify users | Create/Delete User objects + Write all properties, on the student and staff process OUs only |
| Set passwords on create | Reset Password on those OUs |
| Move and disable (AD audit remediation) | Write access on the disabled OU |
| Read the directory | Read on the search base |
| Trigger AD Connect sync | Local rights on MVSU-AZURE to run the sync cmdlets remotely |

Delegating those to a `svc-warden` account, scoped to the OUs in `config.yaml`,
is the single highest-value change available at build time. Phase 8 of the other
guide frames this as a WinSW service-account task, but the credential in `.env`
matters in console mode too — it is the one doing the writing.

### The tailnet identity

Remote access is published through Tailscale Serve, so whoever owns the tailnet
controls who can reach an AD-writing tool holding student and employee PII. A
tailnet under a personal account makes that dependent on one individual's
lifecycle. Use an institutional tailnet, tag the node (`tag:warden-server`), and
restrict reachability with grants/ACLs.

**If the current tailnet is under a personal account, that is a reason to move
to the public name rather than a detail to tidy up later.** Publishing at
`warden.mvsu.edu` behind the institution's own DNS, certificate and firewall
puts access under institutional control, and removes a dependency on one
person's account continuing to exist. See
[SETUP-GUIDE-WARDEN-MVSU-EDU.md](SETUP-GUIDE-WARDEN-MVSU-EDU.md).

### What console mode actually costs you

| Behaviour | Consequence |
|-----------|-------------|
| Sessions live in process memory | Every restart signs out every operator |
| No auto-start | A patch reboot leaves Warden down until someone logs in and starts it |
| Jobs run in background threads | Killing the console mid-import leaves AD partly written and the job record incomplete |
| Serve is its own system service | The tailnet endpoint stays published and returns a proxy error, so the app looks broken rather than down |

RDP **disconnect** leaves the process running; **sign out** kills it. If you rely
on that, confirm no GPO forces logoff on idle sessions. Reconcile mode makes a
re-run after an interrupted import safe — matched IDs skip rather than
duplicate — but you will be reconciling against a partial run to work out where
it stopped.

---

## Phase 1 — Prerequisites

Server 2025 ships with none of these.

1. **Python 3.11 or newer**, added to `PATH`. Verify with `python --version`.
   CI runs the suite on 3.11, so that is the floor this project actually tests;
   3.12 and 3.13 are fine and are what a fresh Server 2025 build will get from
   python.org. This line used to say 3.12 or newer, which was stricter than
   anything in the code required.
2. **git**.
3. **Tailscale**, signed in to the institutional tailnet.
4. Confirm the host is domain-joined and can reach the estate:
   ```powershell
   (Get-CimInstance Win32_ComputerSystem).PartOfDomain
   foreach ($t in @(@('MVSU-DC6.mvsu.edu',636),@('mvsu-dc9.mvsu.edu',636),@('MVSU-AZURE.mvsu.edu',5985))) {
       "{0}:{1} = {2}" -f $t[0], $t[1], (Test-NetConnection $t[0] -Port $t[1] -InformationLevel Quiet -WarningAction SilentlyContinue)
   }
   ```
   Not every DC is reachable from every subnet, and that is fine — the client
   fails over to the first DC that answers on 636. LDAPS must succeed on at
   least one.

**Verify:** at least one DC answers on 636, and MVSU-AZURE answers on 5985.

---

## Phase 2 — Install the application

```powershell
git clone https://github.com/perrylabdevel/warden.git C:\Warden
cd C:\Warden
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**Treat `config.yaml` as source of truth in git.** It is tracked install
configuration (not per-operator). Commit your pilot settings so `git pull`
updates code without hand-copying config. Secrets stay in `.env` only. When
cloning to a different host, adjust `server.port`, `security.auth.redirect_url`,
and `security.web.trusted_hosts` for that machine's Tailscale name.

---

## Phase 3 — Configure

On a fresh host there is no live instance to avoid, so take the simplest layout:
backend on **8080**, Serve on the default **443**. Your redirect URI then carries
no port, which is the form production keeps.

> **The port is a per-host choice, and the tree is not consistent about it.**
> The deploy scripts default to `8080` (`Set-TailscaleServe.ps1`,
> `Set-WardenFirewall.ps1`), the tracked `config.yaml` currently says `8081`
> because that is what the existing install runs on, and the docs quote both.
> Whichever you pick, it has to match in three places: `server.port`, the
> publishing step (Serve or the nginx upstream), and the firewall rule. If you
> are handing the host to a network technician, tell them the number — do not
> let them read it out of a document.

In `config.yaml`:

```yaml
server:
  host: 127.0.0.1     # must stay loopback; startup refuses a routable bind
  port: 8080
```

Confirm the `security:` block exists (copy from `config.example.yaml` if not) and
leave `security.auth.enabled: false` until Phase 6.

Set the host allowlist, and **keep the loopback entries** — without them, console
access and the verification script both fail with HTTP 400:

```yaml
security:
  web:
    trusted_hosts: ['<host>', '127.0.0.1', 'localhost']
```

Check `adsync` points at MVSU-AZURE over WinRM. Domain-joined means Kerberos
works without TrustedHosts entries:

```yaml
adsync:
  execution: winrm
  winrm_host: MVSU-AZURE.mvsu.edu
  require_local_host: false
```

---

## Phase 4 — Secrets

Copy `.env` from an existing install over an approved channel — it carries the AD
password and the Graph client secret. It holds:

```
AD_BIND_USER, AD_BIND_PASSWORD, AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
```

The WinRM path to MVSU-AZURE builds a `PSCredential` from `AD_BIND_USER` and
`AD_BIND_PASSWORD`, so one credential covers both LDAP and sync.

> **The OIDC secret cannot live in `.env`.** `load_security_config()` reads
> `WARDEN_OIDC_CLIENT_SECRET` from `os.environ`, and nothing in the app loads
> `.env` into the environment — `.env` is parsed into a pydantic `Settings`
> object that the security layer never consults. Put it in the real environment
> (Phase 6) or startup fails with a missing-`client_secret` error while the value
> sits in `.env` looking correct.

Smoke test before going further:

```powershell
.\.venv\Scripts\python.exe -m app.main
```

Expect `Starting Warden at http://127.0.0.1:8080`. In another window:

```powershell
Invoke-WebRequest http://127.0.0.1:8080/api/livez -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:8080/api/health/dependencies -UseBasicParsing
```

`health/dependencies` is the useful one: it proves LDAP bind, AD sync reachability,
and audit-storage writability in a single call. Stop with Ctrl+C.

---

## Phase 5 — Publish on the tailnet

```powershell
.\deploy\tailscale\Set-TailscaleServe.ps1 -BackendPort 8080
tailscale serve status
```

Funnel is never configured, and both scripts refuse to proceed if it is enabled.

Verify from the server:

```powershell
.\deploy\tailscale\Test-WardenDeployment.ps1 -BackendPort 8080 -PublicUrl https://<host>
```

`unauthenticated-refused` is expected to fail until Phase 6; everything else must
pass. **If the backend is reported open on a routable address, stop and fix
`server.host`** — that is the check that matters most.

---

## Phase 6 — Entra sign-in

Keep a console session open. A wrong `redirect_url` or `trusted_hosts` locks out
the browser path, and the console is how you fix it.

### 6a. Registration

If an `Warden` registration already exists, **add** this host's
redirect URI rather than replacing the existing one — an app registration holds
several, and the old host stays usable as a fallback.

For a new registration: single tenant, platform **Web**, redirect URI
`https://<host>/auth/callback` — exact, including any port.

Create a client secret, and four app roles with member type **Users/Groups**:

| Display name | Value |
|---|---|
| Warden Reader | `Warden.Reader` |
| Warden Observer | `Warden.Observer` |
| Warden Operator | `Warden.Operator` |
| Warden Admin | `Warden.Admin` |

`Warden.Observer` is training mode: it rehearses everything against the real
directory and applies nothing. It is what someone learning the app should hold
before they get Operator.

Then Enterprise applications → Users and groups, and assign roles. Assign to the
account you will actually sign in with — sign-in is refused outright for an
account with no Warden role, and that failure is easily mistaken for a
misconfiguration.

Sign-in requests only `openid profile email offline_access`. It needs no Graph
delegated permissions, which is why reusing the daemon app registration is
technically possible — though it couples browser sign-in to the identity doing
Graph and Exchange Online work.

### 6b. Configure

```powershell
[Environment]::SetEnvironmentVariable('WARDEN_OIDC_CLIENT_SECRET', '<secret value>', 'Machine')
```

Machine scope is not visible to already-open shells. Open a new one, or pull it
in explicitly:

```powershell
$env:WARDEN_OIDC_CLIENT_SECRET = [Environment]::GetEnvironmentVariable('WARDEN_OIDC_CLIENT_SECRET','Machine')
```

In `config.yaml`:

```yaml
security:
  auth:
    enabled: true
    tenant_id: '<directory (tenant) id>'
    client_id: '<application (client) id>'
    redirect_url: 'https://<host>/auth/callback'
```

Restart. A misconfiguration fails loudly at startup naming the missing field.

### 6c. Verify

```powershell
.\deploy\tailscale\Test-WardenDeployment.ps1 -BackendPort 8080 -PublicUrl https://<host>
```

`unauthenticated-refused` must now pass with HTTP 401. Then in a browser at
`https://<host>`:

- [ ] Redirects to Microsoft sign-in.
- [ ] You land back in Warden with your UPN and role in the header.
- [ ] The header pill and `GET /api/auth/me` agree.
- [ ] Sign out returns you to sign-in.

**Sign in through the HTTPS tailnet URL, not `http://127.0.0.1:8080`.** The
session cookie is `Secure`, so it is never set over plain HTTP, and the
registered redirect URI is the HTTPS one. Loopback sign-in presents as a
redirect loop rather than a clear error.

**Rollback:** set `security.auth.enabled: false` and restart.

---

## Phase 7 — Operating in console mode

Start it in a session you will not sign out of:

```powershell
cd C:\Warden
$env:WARDEN_OIDC_CLIENT_SECRET = [Environment]::GetEnvironmentVariable('WARDEN_OIDC_CLIENT_SECRET','Machine')
.\.venv\Scripts\python.exe -m app.main
```

| Task | Command |
|------|---------|
| Status | `python -m app.main status` |
| Stop | `python -m app.main stop` |
| Restart | stop, then start |

`auto_stop_existing` uses `data/server.pid` **relative to its own directory**, so
it will not stop an instance running from a different checkout — you get a port
bind failure instead. One install per port.

Before any restart, check the Jobs workspace for a running badge. Restarting
during a live import interrupts it, and signs out every operator.

---

## Phase 8 — Install the service, once the host is a keeper

Only after the pilot has proven itself:

```powershell
.\deploy\winsw\Install-WardenService.ps1 `
    -WinSwExe C:\Downloads\WinSW-x64.exe `
    -ServiceId Warden `
    -AppRoot C:\Warden `
    -ServiceRoot C:\Services\Warden
```

Then finish the hardening:

- [ ] `deploy\tailscale\Set-WardenFirewall.ps1` to block inbound TCP 8080.
- [ ] Tailnet grants/ACLs restricting the node.
- [ ] Run the service as the delegated identity: `sc.exe config Warden obj= "MVSU\svc-warden" password= "<from vault>"`
- [ ] `data\audit` ACLs limited to the service identity and named admins.
- [ ] Diary the Entra client secret expiry.
- [ ] Confirm `data\audit` is covered by backups — it holds the PII.

---

## Gotchas learned in the field

Things that cost time and are not obvious from the code.

| Symptom | Cause | Fix |
|---------|-------|-----|
| Startup says `client_secret` missing, but it is in `.env` | The security layer reads `os.environ`; nothing loads `.env` into it | Set `WARDEN_OIDC_CLIENT_SECRET` as a real environment variable |
| Secret set, but the app still cannot see it | Machine-scoped variables are not inherited by already-open shells | New shell, or pull it in with `[Environment]::GetEnvironmentVariable(...,'Machine')` |
| Everything returns HTTP 400 "Invalid host header" after setting `trusted_hosts` | The allowlist is an exact match on the Host header, and loopback was omitted | Include `127.0.0.1` and `localhost` alongside the tailnet host |
| Sign-in loops when testing on loopback | `cookie_secure: true` means the session cookie is never set over HTTP, and the redirect URI is the HTTPS one | Sign in via the tailnet HTTPS URL |
| Signed in, everything returns 403 | The account holds no Warden app role | Assign a role, then sign out and back in |
| Everyone signed out at once | Sessions are in process memory and the process restarted | Expected — sign in again |
| ~~`pytest` errors out ~34 tests on a configured host~~ | **No longer true.** `tests/conftest.py` neutralizes the install's *deployment* posture for the suite — sign-in off, `testserver` added to `trusted_hosts` — so a fresh clone, a CI runner and a configured host all run the same tests without secrets | Nothing to do; if you see this, the fixture is missing |
| A deploy script dies in a wall of parser errors | Windows PowerShell 5.1 misreads UTF-8 without a BOM | Fixed in-tree by adding BOMs; if you add a script, keep it ASCII or BOM it |
| `funnel-disabled` fails though Funnel is off | `funnel status` echoes the Serve config once Serve exists, so its text cannot prove Funnel is off | Fixed in-tree — the check now reads `AllowFunnel` from `serve status --json` |
| Tailnet URL answers but the app is dead | Serve is a separate system service and outlives the console process | Restart the console process |
| Licensing or the soft-deleted cloud audit fails | The Graph app is missing `Organization.Read.All` (SKU reads) or `Directory.Read.All` (deleted objects) | Grant and admin-consent the missing permissions |
| HTTP 428 on delete/restart/purge | Destructive routes need a typed confirmation | Use the UI, or send `X-Warden-Confirm` |
| The console renders blank or unstyled behind a proxy, with CSP errors | `script-src` is now plain `'self'` — `index.html` carries no inline script at all — so anything that injects into the HTML is blocked rather than tolerated | Exclude the host from HTML rewriting / content injection on the proxy or the firewall |

## More

- [SETUP-GUIDE-WARDEN-MVSU-EDU.md](SETUP-GUIDE-WARDEN-MVSU-EDU.md) — the same host published at a public name behind nginx, and the OS decision behind it
- [SETUP-GUIDE-NGINX-LINUX.md](SETUP-GUIDE-NGINX-LINUX.md) — the Linux reverse proxy that terminates TLS for that name
- [NETWORK-HANDOFF-WARDEN-MVSU-EDU.md](NETWORK-HANDOFF-WARDEN-MVSU-EDU.md) — self-contained, for the network engineer: the FortiGate only
- [SETUP-GUIDE.md](SETUP-GUIDE.md) — side-by-side upgrade and cutover on an existing host
- [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md) — the security design
- [DEPLOYMENT.md](DEPLOYMENT.md) — MVSU-AZURE production, EXO certificate auth
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — application errors and fixes
