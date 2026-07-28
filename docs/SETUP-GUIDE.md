# Setup guide — off-site access, step by step

This installs the new release **beside** the one you are running today, proves
it works, and only then cuts over. The running install is never the thing under
test, and every phase has a stated rollback.

This work lives on the **`claude/ad-system-argos-rebrand-pkjr92`** branch, which carries the sign-in
release *and* the Warden rename. `master` deliberately
does not carry it yet, so nothing you do here can disturb the current
production checkout.

Read [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md) once for the design. This
document is the checklist.

For a **clean build** on a new domain-joined host (no live instance to protect),
see [SETUP-GUIDE-SERVER-2025.md](SETUP-GUIDE-SERVER-2025.md) instead — console
mode first, WinSW last.

> **Never `git pull` or `git switch` inside the live application directory.**
> `config.yaml` is tracked in git and this release changes it — the loopback
> bind and the whole `security` block. Switching branches in the live checkout
> either fails on your local edits or silently replaces your production config,
> and the next service restart then binds loopback. Always work in a second
> directory.

Throughout:

- `<host>` is the Tailscale hostname of the Warden server, e.g. `mvsu-azure.tailXXXX.ts.net`.
- Elevated PowerShell on the Warden server unless stated otherwise.
- Commands assume the repository is checked out at the application root.

---

## What changes when this release goes live

Three things behave differently even before you enable sign-in. Know them before
you start.

| Change | Effect |
|--------|--------|
| `server.host` is now `127.0.0.1` | Anyone reaching the UI over the LAN at `:8080` loses access. Startup **refuses to boot** on a non-loopback address unless both `security.binding.allow_non_loopback` and `security.binding.acknowledge_insecure_binding` are set. |
| Four destructive endpoints require `X-Warden-Confirm` | The bundled UI sends it. Any script or bookmark calling `DELETE /api/jobs/…`, cloud remediate, purge deleted object, or server restart directly gets HTTP 428 until updated. |
| New dependency `pyjwt[crypto]` | `pip install -r requirements.txt` is required; the service will not start without it. |

Enabling `security.auth.enabled` is a separate, later decision (Phase 5).

---

## Phase 0 — Before you touch the server

**Do this from your workstation.**

1. Confirm how people reach Warden today. If anyone uses `http://MVSU-AZURE:8080`
   over the LAN, they will need the tailnet URL instead after cutover. Tell them
   now, not at cutover.
2. Confirm Tailscale is healthy on the server and that you can reach the node:
   ```powershell
   tailscale status
   tailscale ip -4
   ```
3. Note your current release so you can roll back:
   ```powershell
   cd C:\Warden
   git rev-parse --short HEAD
   ```
4. Back up `C:\Warden\data\audit` and `config.yaml` to an approved
   encrypted target. The audit tree contains student and employee PII — it does
   not go to a personal drive or a CI artifact.

**Rollback:** nothing has changed yet.

---

## Phase 1 — Install the test instance beside the live one

The two instances share nothing but the machine and the directory they talk to.

1. Clone to a second directory — **not** a pull or branch switch in the live one:
   ```powershell
   git clone https://github.com/perrylabdevel/warden.git C:\Warden-next
   cd C:\Warden-next
   ```
   Then pick the code under test:
   ```powershell
   # The sign-in release branch — what the new importer deploys from.
   # master deliberately does not carry this work yet.
   git switch claude/ad-system-argos-rebrand-pkjr92
   ```
   `claude/ad-system-argos-rebrand-pkjr92` is the current integration branch: it merges
   `release/entra-signin` and renames the project to Warden. Once it lands on
   `master`, switch this step to `master`.
   Pick up later changes with `git pull` in this same directory; your edited
   `config.yaml` is not overwritten unless the branch itself changes that file,
   and git will stop and tell you if it would.
2. Build its own virtualenv:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. Create its config from the live one, then change three values:
   ```powershell
   Copy-Item C:\Warden\config.yaml C:\Warden-next\config.yaml
   ```
   In `C:\Warden-next\config.yaml`:
   ```yaml
   server:
     host: 127.0.0.1     # must stay loopback
     port: 8081          # NOT 8080 — that is the live instance
   ```
   Leave `paths.audit` and `paths.uploads` at their defaults; they resolve
   relative to `C:\Warden-next`, so the two instances keep separate data.
   Confirm the `security:` block exists (copy it from `config.example.yaml` if
   your old config predates it) and that `security.auth.enabled` is `false` for
   now.

   Do **not** copy the live `config.yaml` over the new one. A production config
   predating this release has `server.host: 0.0.0.0`, which this release refuses
   to boot on unless both `security.binding.allow_non_loopback` and
   `security.binding.acknowledge_insecure_binding` are set, and copying it also
   discards the new `security:` block. Start from the config the branch ships and
   change only the port.

   Then confirm the chosen port is not already published to your tailnet:
   ```powershell
   tailscale serve status
   ```
   Serve mappings persist across reboots, and a leftover mapping from earlier
   testing will expose the new instance tailnet-wide as soon as it binds — with
   `auth.enabled: false`, as `Warden.Admin`. See `docs/OFFSITE-DEPLOYMENT.md`.
4. Copy secrets across:
   ```powershell
   Copy-Item C:\Warden\.env C:\Warden-next\.env
   ```
5. Smoke test in the foreground before making it a service:
   ```powershell
   cd C:\Warden-next
   .\.venv\Scripts\python.exe -m app.main
   ```
   Expect `Starting Warden at http://127.0.0.1:8081`. In another
   window:
   ```powershell
   Invoke-WebRequest http://127.0.0.1:8081/api/livez -UseBasicParsing
   ```
   Stop it with Ctrl+C, then **confirm it actually died** — closing the window
   instead of interrupting leaves the process running, holding every `.pyd` in
   `.venv` open, and it will block teardown later:
   ```powershell
   Get-CimInstance Win32_Process -Filter "Name LIKE '%python%'" |
       Where-Object { $_.ExecutablePath -like 'C:\Warden-next\*' } |
       Select-Object ProcessId, ExecutablePath
   ```
   No output means it stopped cleanly. Any row is a survivor:
   `Stop-Process -Id <ProcessId> -Force`.
6. Install it as its own service:
   ```powershell
   cd C:\Warden-next
   .\deploy\winsw\Install-WardenService.ps1 `
       -WinSwExe C:\Downloads\WinSW-x64.exe `
       -ServiceId WardenNext `
       -DisplayName 'Warden (next)' `
       -AppRoot C:\Warden-next `
       -ServiceRoot C:\Services\WardenNext
   ```
7. Confirm both services are running and the live one is untouched:
   ```powershell
   Get-Service Warden, WardenNext
   ```

**Verify:** the live instance still answers exactly as it did this morning.

**Rollback / teardown:**

Run this from `C:\` — **not** from inside `C:\Warden-next`. Windows will not delete
a directory that is any running process's current directory, including your own
shell's, and the failure message blames "another process" without naming yours.

```powershell
Set-Location C:\
C:\Warden-next\deploy\winsw\Manage-WardenService.ps1 -Action Uninstall `
    -ServiceId WardenNext -AppRoot C:\Warden-next
Remove-Item -Recurse -Force C:\Warden-next, C:\Services\WardenNext -ErrorAction SilentlyContinue
```

The uninstall step is safe to run even if you stopped before installing the service
at step 6 — it reports that nothing is installed and moves on. It also kills a
foreground instance left over from the step 5 smoke test, which otherwise holds
every `.pyd` in `.venv` open and blocks the removal.

If the directory itself still will not delete after that, nothing in it is running
any more — it is an empty folder held by an Explorer window or another terminal.
Close those, or leave it: it disappears on the next reboot and costs nothing until
then. See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#folder-in-use-when-removing-a-test-instance).

---

## Phase 2 — Publish the test instance on the tailnet

The live endpoint keeps port 443; the test instance gets 8443.

```powershell
cd C:\Warden-next
.\deploy\tailscale\Set-TailscaleServe.ps1 -BackendPort 8081 -HttpsPort 8443
tailscale serve status
```

Then verify from your workstation, on the tailnet:

```powershell
# Windows PowerShell 5.1 (default on Server) or PowerShell 7 both work.
.\deploy\tailscale\Test-WardenDeployment.ps1 -BackendPort 8081 -TailnetUrl https://<host>:8443
```

Every check must pass except `unauthenticated-refused`, which is expected to
fail while sign-in is still off — the script reports it plainly.

Open `https://<host>:8443` in a browser. The UI should load and behave exactly
like the current one, with a "Sign-in disabled — local development" pill in the
header.

**If the script reports the backend is open on a routable address**, stop and
fix `server.host` before going further. That is the check that matters most.

**Rollback:** `.\deploy\tailscale\Reset-TailscaleServe.ps1` clears *all* Serve
config including the live endpoint — re-run `Set-TailscaleServe.ps1` (no
`-HttpsPort`) to restore it. To drop only the test endpoint:
```powershell
tailscale serve --https 8443 off
```

---

## Phase 3 — Functional testing, sign-in still off

Use the test instance at `https://<host>:8443`. Sign-in is off, so you have full
rights and are testing the application, not the access control.

Work through the operations you actually depend on:

- [ ] Upload a CSV and preview it. Row counts and planned actions match the live instance.
- [ ] Run a dry-run import. Compare the result to the same dry-run on the live instance.
- [ ] Run an AD audit and a compare.
- [ ] Run a name lookup.
- [ ] Open the Jobs workspace: list, filter, sort, export CSV, open a report.
- [ ] Open the User editor: search, view detail, dry-run an edit.
- [ ] Check Settings loads and saves.
- [ ] Confirm AD sync status reads correctly (do **not** trigger a sync yet).

**Do not perform live writes from the test instance yet.** Both instances bind
the same directory with the same service account.

Two changes you should deliberately exercise:

- [ ] Delete a job from the Jobs workspace. You are prompted to type `DELETE`
      after the confirm dialog. That second prompt is new and expected.
- [ ] Any script you own that calls the API directly — run it against `:8081`
      and confirm it either works or fails with 428 on a destructive call.

**Rollback:** stop the test service. Nothing about the live instance changed.

---

## Phase 4 — One controlled live write

Pick a window when nobody is importing on the live instance.

1. Announce that the live instance is not to be used for the next 30 minutes.
2. On the test instance, create a single account into a scratch OU — not the
   production student or staff OU.
3. Confirm the account in AD, then confirm the job record:
   ```powershell
   Invoke-WebRequest http://127.0.0.1:8081/api/jobs?limit=1 -UseBasicParsing
   ```
   The job should carry an `operator` block and a `correlation_id`. With sign-in
   off, the operator reads `local-development` — that is correct and is exactly
   why sign-in must be on before off-site use.
4. Trigger an AD Connect delta sync from the test instance and confirm it
   completes.
5. Clean up the scratch account.

**Rollback:** disable or delete the scratch account. Stop the test service.

---

## Phase 5 — Enable Entra sign-in on the test instance

Everything up to here changed nothing about access control. This phase does.

**Keep a console or RDP session open on the server throughout.** A wrong
`redirect_url` or `trusted_hosts` value locks out the browser path, and the
console is how you fix it.

### 5a. Register the application in Entra

> **If this tenant already has app registrations for this system, identify them
> before creating anything.** An estate that ran the pre-rename `ArgosImporter`
> release typically has **two**: a service registration used for AD/Graph
> (client-credentials, no user sign-in) and, if browser sign-in was ever set up, a
> separate one carrying the web redirect URI and the app roles. They are not
> interchangeable, and the one whose client ID sits in `.env` as `AZURE_CLIENT_ID`
> is usually the *service* app, not the sign-in app.
>
> Sign-in belongs to the registration that has **both** a Web redirect URI **and**
> the `Warden.*` / `ArgosImporter.*` app roles. Confirm by client ID, not by name —
> names after a rename are an unreliable guide.
>
> Pointing `client_id` at the service app produces `AADSTS500113: No reply address
> is registered for the application`, which is accurate but easy to misread as a
> redirect URI that failed to save. See the troubleshooting table at the end of
> this guide.
>
> **A client secret belongs to one registration.** Switching `client_id` to a
> different app requires a new secret from that app; the old value yields
> `AADSTS7000215: Invalid client secret provided`.

1. Entra admin centre → App registrations → New registration.
   - Name: `Warden`
   - Supported account types: **this organizational directory only**
   - Redirect URI: **Web** → `https://<host>:8443/auth/callback`
     (this is the *test* URL; you add the production one at cutover)
2. Certificates & secrets → New client secret. Copy the value now; it is shown
   once. Record its expiry in your calendar.
3. App roles → create three, all with allowed member type **Users/Groups**:

   | Display name | Value | Description |
   |---|---|---|
   | Warden Reader | `Warden.Reader` | View jobs, reports, and read-only audits |
   | Warden Operator | `Warden.Operator` | Preview, import, and approved user changes |
   | Warden Admin | `Warden.Admin` | Settings, roles, licensing, and destructive actions |

4. Enterprise applications → Warden → Users and groups. Assign
   yourself `Warden.Admin`. Assign one colleague `Warden.Reader`
   for the permission test in Phase 6.
5. Conditional Access: require MFA for this application. Sign-in works without
   this, but do not skip it — it is the control that makes off-site access
   defensible.

### 5b. Configure the test instance

Secrets go in the environment, never in `config.yaml`:

```powershell
# Machine-scoped so the service account sees them
[Environment]::SetEnvironmentVariable('WARDEN_OIDC_CLIENT_ID', '<application id>', 'Machine')
[Environment]::SetEnvironmentVariable('WARDEN_OIDC_CLIENT_SECRET', '<secret value>', 'Machine')
```

> **`.env` does not work for these.** The app has no `load_dotenv` call, so `.env`
> is never read into the process environment — it is consumed by other tooling
> only. OIDC values must be real environment variables (as above) or literal
> values in `config.yaml`.
>
> **Only the names above are read.** `client_id` falls back to
> `WARDEN_OIDC_CLIENT_ID` then `ARGOS_OIDC_CLIENT_ID`; `client_secret` to
> `WARDEN_OIDC_CLIENT_SECRET` then `ARGOS_OIDC_CLIENT_SECRET`. An existing
> `AZURE_CLIENT_ID` is **not** consulted — it belongs to the AD/Graph service app
> and is a different registration. Only `tenant_id` falls back to
> `AZURE_TENANT_ID`, since the tenant is shared. Setting a variable under any other
> name leaves the value empty and startup fails naming the missing field.
>
> The client ID is not a secret and may be written directly into `config.yaml`
> when that is clearer than a machine variable. The secret must not be.

> **OIDC secrets are not read from `.env`.** `load_security_config()` reads
> `WARDEN_OIDC_CLIENT_SECRET` from `os.environ` only. `.env` covers
> `AD_BIND_*` and `AZURE_*` (Graph) but not sign-in. If startup names a missing
> `client_secret` while the value sits in `.env`, move it to the machine
> environment as above.

In `C:\Warden-next\config.yaml`:

```yaml
security:
  auth:
    enabled: true
    tenant_id: '<directory (tenant) id>'
    redirect_url: 'https://<host>:8443/auth/callback'
  web:
    trusted_hosts:
    - '<host>'
    - '127.0.0.1'
    - 'localhost'
```

Include the loopback entries so console access and the deployment verification
script still work. Without them, `http://127.0.0.1:8081` returns HTTP 400
"Invalid host header."

Restart and watch the log:

```powershell
.\deploy\winsw\Manage-WardenService.ps1 -Action Restart -ServiceId WardenNext -AppRoot C:\Warden-next
Get-Content C:\Services\WardenNext\logs\WardenNext.out.log -Tail 40
```

A misconfiguration fails loudly at startup with a message naming the missing
field. Fix it and restart; the service will not start half-configured.

### 5c. Verify sign-in is actually enforced

```powershell
.\deploy\tailscale\Test-WardenDeployment.ps1 -BackendPort 8081 -TailnetUrl https://<host>:8443
```

`unauthenticated-refused` must now **pass**. Then in a browser:

- [ ] `https://<host>:8443` redirects to Microsoft sign-in.
- [ ] After signing in you land back in Warden, and the header shows your UPN and role.
- [ ] The header pill and `GET /api/auth/me` agree on your roles.
- [ ] Sign out, then confirm the UI redirects to sign-in again.

**Rollback:** set `security.auth.enabled: false` in the test config and restart.
The live instance was never touched.

---

## Phase 6 — Verify the permissions actually bite

This is the phase that proves the access control, and it needs a second person
holding the Reader role.

Ask your Reader colleague to sign in to `https://<host>:8443` and confirm:

- [ ] They can view Jobs, reports, and run an AD audit.
- [ ] Settings is refused (403).
- [ ] Deleting a job is refused (403).
- [ ] Any import or user edit is refused (403).

As Admin, confirm from a terminal that hiding UI controls is not what protects
these operations — a direct API call is refused on its own:

```powershell
# From the Reader's browser session this must return 403, not 200
# (Developer tools → Console, on https://<host>:8443)
# await fetch('/api/config/settings', {method:'PUT', headers:{'Content-Type':'application/json'}, body:'{"updates":{}}'}).then(r=>r.status)
```

Finally, confirm attribution landed:

- [ ] Run a dry-run import as yourself, then open the job. Its `operator` block
      now names *you*, not `local-development`.
- [ ] Export the job index CSV and confirm the `operator` and `correlation_id`
      columns are populated.

**Rollback:** as Phase 5.

---

## Phase 7 — Cutover

Only when Phases 3–6 all passed.

1. Announce a maintenance window. Confirm no jobs are running on the live
   instance (Jobs workspace shows no running badge).
2. Stop the live service:
   ```powershell
   .\deploy\winsw\Manage-WardenService.ps1 -Action Stop
   ```
3. Move the job history from the old install to the new one:
   ```powershell
   Copy-Item C:\Warden\data\audit\* C:\Warden-next\data\audit\ -Recurse -Force
   ```
   Delete `C:\Warden-next\data\audit\_index.json` afterwards — it rebuilds
   on first use and will otherwise reflect only the test jobs.
4. Add the production redirect URI `https://<host>/auth/callback` to the Entra
   app registration (keep the `:8443` one until you retire the test instance).
5. Point the test instance at the production port and URL. In
   `C:\Warden-next\config.yaml`:
   ```yaml
   server:
     port: 8080
   security:
     auth:
       redirect_url: 'https://<host>/auth/callback'
   ```
6. Republish Serve on the default endpoint and restart:
   ```powershell
   .\deploy\tailscale\Set-TailscaleServe.ps1 -BackendPort 8080
   .\deploy\winsw\Manage-WardenService.ps1 -Action Restart -ServiceId WardenNext -AppRoot C:\Warden-next
   .\deploy\tailscale\Test-WardenDeployment.ps1 -BackendPort 8080 -TailnetUrl https://<host>
   ```
7. Confirm at `https://<host>`: sign-in works, job history is complete, a
   dry-run import runs.

**Rollback (under 5 minutes):**
```powershell
.\deploy\winsw\Manage-WardenService.ps1 -Action Stop -ServiceId WardenNext -AppRoot C:\Warden-next
.\deploy\tailscale\Set-TailscaleServe.ps1 -BackendPort 8080   # old instance also on 8080
.\deploy\winsw\Manage-WardenService.ps1 -Action Start
```
The old install and its data were never modified.

---

## Phase 8 — Settle and decommission

Leave the old service installed but stopped for at least a week.

Then:

```powershell
.\deploy\winsw\Manage-WardenService.ps1 -Action Uninstall
```

Keep `C:\Warden` on disk until the next backup cycle confirms the new
install's audit tree is being backed up.

Optionally rename the new install to the conventional paths during a later
window, so the layout matches the documentation.

Finish the hardening that only makes sense once you are live:

- [ ] Run `deploy\tailscale\Set-WardenFirewall.ps1` to block inbound TCP 8080.
- [ ] Restrict the node with tailnet grants/ACLs (`tag:warden-server`).
- [ ] Move the service off any personal account to a dedicated domain identity:
      `sc.exe config WardenNext obj= "MVSU\svc-warden" password= "<from vault>"`
- [ ] Confirm `data\audit` ACLs allow only the service identity and named admins.
- [ ] Diary the Entra client secret expiry.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Service will not start; log says `server.host is '0.0.0.0'` | The binding guard is doing its job | Set `server.host: 127.0.0.1`. Publish via Tailscale Serve, not by binding wide. |
| Service will not start; log names missing `client_id`/`redirect_url` | `security.auth.enabled: true` with an incomplete config | Fill the named field, or set `enabled: false` to get back in. |
| Browser loops between Warden and Microsoft | `redirect_url` does not exactly match the Entra registration | They must match character for character, including port. |
| `AADSTS500113: No reply address is registered` | The registration named by `client_id` has **no** Web redirect URI — often because `client_id` points at the AD/Graph service app rather than the sign-in app | Compare `client_id` against the registration that actually holds the redirect URI and the app roles. Adding the URI to the wrong app leaves the error unchanged. |
| `AADSTS7000215: Invalid client secret provided` | The secret belongs to a different registration than `client_id` | Create a new secret on the app named by `client_id`; secrets are per-registration. |
| Login page appears but `client_id` in the URL is unexpected | `config.yaml` and the machine env vars disagree; `config.yaml` wins | Read the `client_id` query parameter from `/auth/login`'s redirect — that is the app Entra is being asked about. |
| HTTP 400 "Invalid host header" | `security.web.trusted_hosts` does not list the hostname you used | Add the exact hostname **and** `127.0.0.1` / `localhost` for console access |
| Sign-in works over HTTPS but loops on `http://127.0.0.1` | Session cookie is `Secure`; redirect URI is the HTTPS tailnet URL | Sign in via `https://<host>` (or `:8443` during side-by-side test), not loopback |
| Startup says `client_secret` missing but it is in `.env` | OIDC secrets are not loaded from `.env` | Set `WARDEN_OIDC_CLIENT_SECRET` as a machine environment variable |
| `Test-WardenDeployment.ps1` parser errors on Server | Old copies lacked UTF-8 BOM for PowerShell 5.1 | Use the current `claude/ad-system-argos-rebrand-pkjr92` scripts (BOM added in-tree) |
| Signed in, but everything returns 403 | Your account has no Warden app role | Assign a role in Enterprise applications → Users and groups, then sign out and back in. |
| Sign-in refused with "no Warden application role" | Same as above, caught at sign-in | As above. |
| HTTP 428 on delete/restart/purge | Typed confirmation missing | Use the UI, or send `X-Warden-Confirm` with the phrase in the error message. |
| HTTP 403 "Missing or invalid CSRF token" | A stale browser tab from before sign-in | Reload the page. |
| Everyone signed out unexpectedly | Sessions live in process memory; the service restarted | Expected. Sign in again. |
| The old and new instance fight over a port | Both configured for 8080 | Each instance needs its own `server.port` until cutover. |

Useful checks:

```powershell
# Which ports are actually listening
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 8080,8081

# Service logs
Get-Content C:\Services\WardenNext\logs\WardenNext.out.log -Tail 50 -Wait

# Dependency health (requires a session with server.view)
Invoke-WebRequest https://<host>/api/health/dependencies -UseBasicParsing
```

## Emergency procedures

| Situation | Action |
|-----------|--------|
| Revoke all remote access immediately | `deploy\tailscale\Reset-TailscaleServe.ps1` |
| Force every operator to sign in again | `POST /api/auth/sessions/revoke-all` with header `X-Warden-Confirm: REVOKE`, or simply restart the service |
| Suspected compromise of the client secret | Rotate it in Entra, update `WARDEN_OIDC_CLIENT_SECRET`, restart |
| Stop everything | `Manage-WardenService.ps1 -Action Stop` |
