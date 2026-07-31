# Server restart from the UI — why it never worked, and what to do instead

> **Status:** implemented (Phases 1-4). Phase 1 — supervision detection and an
> honest refusal. Phase 2 — anonymous boot id, and a poller that survives the
> sign-out a restart causes. Phase 3 — restart routed through WinSW's `restart!`.
> Phase 4 — tests of the decisions rather than of the calls.
> The remaining open questions below are deliberate, not oversights.
> **Related:** `app/server_supervision.py`, `app/server_process.py`, `app/server_restart.py`,
> `app/api/routes.py` (`POST /api/server/restart`), `app/static/js/api.js`
> (`waitForServerRestart`), `deploy/winsw/Warden.xml`,
> [OFFSITE-DEPLOYMENT.md](../OFFSITE-DEPLOYMENT.md)

## Problem

Warden restarts itself by spawning a detached supervisor that kills the running
process and starts a replacement:

```
POST /api/server/restart
  └─ schedule_server_restart()          spawns `python -m app.server_restart`
       └─ run_restart()                 sleep → stop_server() → spawn_server_process()
```

In production Warden runs as a Windows service under WinSW
(`deploy/winsw/Warden.xml`), and **that design cannot work there**, because the
app does not own its own lifecycle. There are four independent defects. Any one
of them is enough to make the button fail; fixing three of them still leaves a
broken button.

### 1. The app fights its own service manager

WinSW is configured to restart the process whenever it exits unexpectedly:

```xml
<onfailure action="restart" delay="10 sec" />
```

So when the supervisor kills uvicorn, **two** things try to start Warden: the
supervisor's `spawn_server_process()`, and WinSW's failure action. Both race for
the same port, and `ensure_port_available(auto_stop_existing=True)` means the
loser does not back off — it *kills the winner* and takes the port. The outcome
is timing-dependent: sometimes a flap, sometimes `PortInUseError` and an exit,
occasionally a working server.

When the supervisor's copy wins, it is an orphan: not a child of the WinSW
wrapper, so the service reports Stopped/failed while Warden is running
unmanaged. The next `Restart-Service` or `Manage-WardenService.ps1 -Action
Upgrade` then leaves a zombie holding the port.

### 2. The supervisor kills itself

`stop_process()` on Windows runs:

```
taskkill /PID <server-pid> /T
```

`/T` terminates the process **and its descendants**. The supervisor was spawned
by the server process, so it is a descendant — it is issuing a kill that
includes itself. `DETACHED_PROCESS` and `CREATE_NEW_PROCESS_GROUP` change
console and signal-group membership; they do not clear the recorded parent, which
is what `/T` walks. Whether the supervisor survives long enough to reach
`spawn_server_process()` is a race.

### 3. The UI cannot observe success, even when the restart works

`waitForServerRestart` polls `GET /api/health` and waits for
`started_at > previous`. But:

- `/api/health` is classified `AUTHENTICATED` (`app/security/permissions.py`).
- Sessions live in process memory, so **a restart signs out every operator** —
  this is documented behavior, see [SETUP-GUIDE-SERVER-2025.md](../SETUP-GUIDE-SERVER-2025.md).

After a successful restart the poll therefore receives 401 for the full 120-second
timeout and reports:

> Server did not come back with a new process within the timeout.

**A perfect restart still reports failure.** This alone would make the feature
look permanently broken, and it masks whether the other three defects are even
occurring on a given host.

### 4. The tests cannot catch any of this

`tests/test_server_restart.py` mocks `Popen`, `stop_server`,
`spawn_server_process` and `time.sleep`, then asserts that they were called. It
verifies the argv we build and nothing about what happens when the commands run.
Every defect above passes the suite.

## Approach

**Stop restarting ourselves. Ask whoever supervises us to do it.**

The app should detect how it is being run and route the restart accordingly,
refusing rather than guessing when it cannot tell.

| Mode | How restart happens | Detection |
|------|--------------------|-----------|
| WinSW service | `<ServiceId>.exe restart!` — WinSW's documented self-restart, which exists precisely so a managed process can restart its own service without being killed as part of the stop | `WINSW_SERVICE_ID` env var, set from the service definition |
| systemd | `systemctl restart <unit>` | `INVOCATION_ID` / `JOURNAL_STREAM` in env |
| Bare process (dev) | Current detached-supervisor approach, with defect 2 fixed | Neither of the above |
| Unknown/unsupported | **Refuse**, and say which service manager to use | fallback |

WinSW's `restart!` verb is the key: it hands the restart to the service wrapper,
so the wrapper stops the process deliberately (not as a failure), `onfailure`
never fires, there is no second starter, and the replacement is a properly
managed child. The service stays consistent with reality throughout.

For the bare-process path, defect 2 is fixed by having the supervisor kill only
the server process (no `/T`), or by re-parenting it so it is not in the tree it
terminates.

## Phases

### Phase 1 — Be honest (small, ship first)

> **Shipped.** `app/server_supervision.py`; `POST /api/server/restart` returns 409 with the `Manage-WardenService.ps1` command when the wrapper cannot be located, and `GET /api/server/supervision` lets the UI ask before offering the button.

Detect the supervision mode and surface it. Under WinSW with no `restart!`
wired up yet, `POST /api/server/restart` returns a clear refusal — *"Warden runs
as the `Warden` Windows service; restart it with `Manage-WardenService.ps1
-Action Restart`"* — instead of scheduling something that will not work. The
button explains rather than lying.

This is worth shipping on its own: today the failure is silent and mysterious,
and an operator has no way to learn that the supported path is the PowerShell
script.

**Touches:** new `app/server_supervision.py`, `POST /api/server/restart`,
Settings panel copy.

### Phase 2 — Make the UI able to see a restart

> **Shipped.** `boot_id` on `/api/livez`, `readBootId()`, and `waitForServerRestart` polling the anonymous endpoint. The confirm dialog now says everyone will be signed out.

Independent of Phase 3 and needed by it.

Add an **anonymous** restart-observation endpoint. Do not simply add
`started_at` to `/api/livez` — that endpoint deliberately "returns no
application data", and process uptime is information. Instead return an opaque
**boot id**: a random UUID generated once per process at lifespan startup.

```
GET /api/livez  ->  {"status": "ok", "boot_id": "9f2c…"}
```

It leaks nothing, and "the value changed" is exactly the question the poller
asks. `waitForServerRestart` then:

1. Reads `boot_id` before restarting.
2. Polls `/api/livez` (anonymous — survives the session loss).
3. Succeeds when `boot_id` differs.
4. Tells the operator they have been signed out and sends them to login, rather
   than reporting a timeout.

The confirm dialog should say up front that restarting signs everyone out and
cancels nothing that is running — see the Jobs-in-progress note below.

**Touches:** `app/main.py` lifespan, `GET /api/livez`, `app/static/js/api.js`,
`app/static/js/app.js`.

### Phase 3 — Restart through the service manager

> **Shipped.** `Warden.xml` exports `WINSW_SERVICE_ID` and `WARDEN_SERVICE_ROOT`; the install script already substitutes both placeholders. Bare mode keeps the supervisor, now passing `include_children=False`.

Implement the routing table above. WinSW path spawns
`<ServiceRoot>\<ServiceId>.exe restart!` detached and returns immediately;
`Warden.xml` gains `<env name="WINSW_SERVICE_ID" value="{{SERVICE_ID}}" />` and
`Install-WardenService.ps1` substitutes it, so detection needs no guessing about
paths. Bare-process path keeps the supervisor with the `/T` fix.

**Touches:** `app/server_supervision.py`, `app/server_process.py`,
`app/server_restart.py`, `deploy/winsw/Warden.xml`,
`deploy/winsw/Install-WardenService.ps1`.

### Phase 4 — Tests that could actually fail

> **Shipped.** `tests/test_server_supervision.py`, `tests/test_restart_endpoint.py`, plus tree-kill coverage in `tests/test_server_restart.py`.

Replace assert-we-called-Popen with tests of the decisions:

- Mode detection for each environment shape, including the ambiguous one.
- WinSW mode issues `restart!` and **never** calls `stop_server` or
  `spawn_server_process` — the specific thing that starts the port fight.
- Unsupported mode refuses and names the service manager.
- Bare-process supervisor does not pass `/T` on Windows.
- Boot id changes across lifespan startup; `/api/livez` stays anonymous and
  exposes nothing else.
- A route-classification test that `/api/livez` is still `ANONYMOUS`, so nobody
  later "secures" the one endpoint the restart poller depends on.

## Open questions

**Should the button exist at all in service mode?** WinSW `restart!` makes it
*possible*, but `Manage-WardenService.ps1 -Action Restart` already exists, is
auditable, and is what the deployment guide teaches. A UI button that restarts
production from a browser is a different risk posture than one that tells you
the command to run. Phase 1 is deliberately the honest-refusal version so this
can be decided with the mechanism understood rather than in the abstract.

**Running jobs are not protected.** Nothing checks for an import or audit in
flight before restarting; [SETUP-GUIDE-SERVER-2025.md](../SETUP-GUIDE-SERVER-2025.md)
tells operators to check the Jobs workspace manually. A restart mid-import
leaves AD half-written with no in-app record of where it stopped. Refusing (or
hard-warning) when a job is running is arguably higher value than the restart
button itself, and is independent of everything above.

**Session loss is inherent, not a restart bug.** Sessions are in process memory,
so any restart signs everyone out. Phase 2 makes this honest rather than
mysterious. Persisting sessions is a separate piece of work.

## What is no longer a concern

The directory snapshot now persists to disk (`data/snapshots/latest.json`), so a
restart no longer throws away the expensive AD + M365 sweep. Before that work, a
restart meant the next screen paid for a full re-scan — which made the button
costly as well as broken.
