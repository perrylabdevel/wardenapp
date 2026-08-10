# Sync health — find, explain, and heal sync errors

**Where:** AD Audit workspace → **Sync health** mode
**Endpoints:** `POST /api/ad/sync/health`, `POST /api/ad/sync/heal`, `GET /api/ad/sync/heal-actions`
**Jobs:** `sync_health` (the scan), `sync_heal` (a connector repair), `user_heal` (an account repair)

## What it answers

The tenant sends an alert that reads:

> Sync errors detected on your Microsoft Entra Connect service — 4 sync errors at the
> time of last export.

The count is real and the cause is almost never in it. Entra counts **per-object**
export failures; AD Connect knows **why the export ran the way it did**, and neither
half can see the other. Warden had a per-account connector-space diagnostic
(Users → Cloud → Diagnose) and a Graph client, but nothing that asked the tenant-wide
question. Sync health does:

| Source | What it contributes |
|--------|---------------------|
| Entra (Graph) | `onPremisesProvisioningErrors` on every **user, group and contact** — the errors the alert counts |
| Sync host (PowerShell/WinRM) | scheduler, service state, staging mode, per-connector run history and step counters, unconfirmed exports, and the ADSync Application event log |

Groups and contacts are in that list because the tenant's report counts them. A scan that
walked `/users` alone answered "no errors" to an alert counting a mail-enabled group's
duplicate address — a group's error is reported here, but the on-prem heals are not offered
for it, since proxy heal reads and writes a *user* object.

Findings are one list, **connector-wide first**. That order is the triage order:
while an import cannot run, the account errors are a snapshot of the last cycle
that did, and healing them one at a time changes nothing.

A scan is read-only. Either source may fail on its own — an unreachable sync host
still leaves the account errors worth reading — and whatever was not read is named
in the job's issues (`SYNC_HOST_UNREADABLE`, `ENTRA_UNREADABLE`) and in the Activity
pane. Only a scan where *neither* side answered is refused, because an empty
findings list would otherwise read as a clean bill of health.

## A check that could not run is not a check that passed

This is the rule the first version of the feature broke, so it is worth stating plainly.

Every section of the sync-host read — run history, connector statistics, the event log —
records its own failure and reports it as a `CHECK_DID_NOT_RUN` finding. It used to catch
the error and move on, which produced an empty list, no finding, and a green
**"0 engine finding(s)"** at an install whose every Export was ending
`completed-export-errors` every 30 minutes. The run-history call had failed; nothing said so.

Two things make that state impossible to mistake for health now:

* a warning row per skipped check, naming the section, the error and what it would have found;
* a `SYNC_HEALTH_COVERAGE` line on every scan — connectors, run results, event entries, users,
  groups and contacts actually read — plus an **"N check(s) did not run — results incomplete"**
  badge on the summary strip.

### The endpoint some checks need

`Get-ADSyncScheduler` and `Get-ADSyncConnector` read the sync database. **Run history and
connector-space lookups do not** — they reach the engine through a local WCF named pipe
(`net.pipe://localhost/ADSyncManagement`) hosted by the ADSync service. So a scan can list
your connectors and still be refused their run history, which is exactly the shape of the
false-clean above.

That endpoint refuses an **unelevated** caller, and over WinRM a session is elevated only when
the connecting account is a **local administrator on the sync host**. That is why the same
cmdlet works when you run it there by hand and fails from Warden. Membership in **ADSyncAdmins
does not fix it** — that group governs the sync-database cmdlets, which are the ones that did
answer. The finding names which of the three causes applies (service stopped, session not
elevated, endpoint down pending a restart) using the session state the scan collects.

Two ways out, and the repairs need the same one — every engine-driving repair (run profiles,
sync cycles, schema refresh) goes through this endpoint:

1. **Give Warden a sync-host account** (`.env`):

   ```
   AD_SYNC_USER=MVSU-AZURE\wardensync
   AD_SYNC_PASSWORD=...
   ```

   A **separate credential from `AD_BIND_*` on purpose.** The two need different things: the
   bind account needs directory rights, and this one needs to be a **local administrator on the
   sync host** so its WinRM session carries an elevated token. Promoting the LDAP bind account
   to get there would hand every LDAP operation a right it never needed. Scope this one to that
   single server — not a domain admin.

   Both halves are required; a user with no password falls back to `AD_BIND_*` rather than
   half-applying. Unset, behaviour is exactly what it was before the setting existed.

   It is **`.env`, not `config.yaml` or the Settings UI** — `config.yaml` is tracked in git and
   holds no secrets, which is the rule the whole install follows.

   **Make it a domain account that is a member of local Administrators on the sync host, not a
   local account.** A local account fails twice over WinRM:

   * *Transport.* Negotiate tries Kerberos, which cannot name a local account, and falls back to
     NTLM — which the client refuses to send to a host it has not been told to trust. The error
     is `0x8009030e … A specified logon session does not exist`, and WinRM's own advice
     (TrustedHosts) turns off server-identity verification for a credential holding local
     administrator.
   * *Token.* Even once it connects, a **local** account's remote session is filtered to standard
     rights unless `LocalAccountTokenFilterPolicy=1` is set on the target — so it authenticates,
     reads the sync database fine, and is still refused the ADSyncManagement pipe. Which is the
     problem you were trying to solve.

   A domain account in local Administrators has neither problem: Kerberos works, identity stays
   verified, and remote UAC filtering does not apply to domain accounts. If a local account is
   unavoidable, `winrm set winrm/config/client '@{TrustedHosts="…"}'` plus
   `LocalAccountTokenFilterPolicy=1`, or WinRM over HTTPS (`adsync.winrm_use_ssl: true`), are the
   two supported ways round it.

   Warden explains these failures rather than passing the transport's text through — see
   `explain_winrm_failure` in `app/ad/sync.py`, which every sync entry point funnels errors
   through.

2. Or run Warden **on** the sync host with `adsync.execution: local`.

**Confirming it worked:** the scan's coverage line names the account and its token —
`Connected to the sync host as MVSU-AZURE\wardensync (elevated).` If it still reads
*NOT elevated*, the account is not a local administrator there. No password is ever echoed.

### When the account is right and the pipe still refuses

An elevated domain account can authenticate, read the sync database, and still be refused the
pipe. At that point the account is not the problem: **WinRM authenticates as a network logon,
and this endpoint wants a full one** — which is why the same cmdlet answers when run on the host
by hand. Three ways to give it one, best first:

1. **A RunAs session configuration on the sync host** (`adsync.winrm_configuration_name`). On the
   sync host, elevated:

   ```powershell
   Register-PSSessionConfiguration -Name WardenSync `
     -RunAsCredential MVSU\svc-warden -ShowSecurityDescriptorUI
   ```

   Grant Invoke to the account Warden connects as in the dialog that opens, then set
   `adsync.winrm_configuration_name: WardenSync`. Commands run under the stored account with a
   full logon, and **no credential is delegated from the Warden host** — the sync host holds one,
   under DPAPI, and the connecting account needs only the right to invoke the endpoint.

2. **`adsync.execution: local`** — Warden on the sync host. Nothing crosses WinRM at all.

3. **`adsync.winrm_authentication: CredSSP`** — solves the same problem by delegating reusable
   credentials to the sync host. Enable on both ends (`Enable-WSManCredSSP -Role Client
   -DelegateComputer <host>` on the Warden host, `-Role Server` on the sync host). The weakest of
   the three: a compromise of the sync host exposes the delegated credential.

If `Get-ADSyncRunProfileResult` fails **locally** on the sync host too, none of the above applies
— the endpoint itself is down, and a `Restart-Service ADSync` is the fix (a pending AD Connect
upgrade leaves it that way).

**An empty answer counts too.** A connector that exists has run history — a scheduled cycle
writes to it every 30 minutes — so an empty run list with no error behind it means the read was
refused *silently*, not that nothing has run. A remote session can be handed nothing rather than
a refusal, so that case is reported as its own `CHECK_DID_NOT_RUN` row. If it appears while the
coverage line says *elevated*, the account is not the problem: the endpoint wants a full logon
rather than a network one, and the two ways to give it one are `adsync.execution: local` (Warden
on the sync host) or `adsync.winrm_authentication: CredSSP` — which must be enabled on both ends
and delegates reusable credentials to the sync host, so weigh it before turning it on.

A related version trap is fixed with it: `Get-ADSyncConnectorStatistics` reports staged counts
as `ExportAdds`/`ExportUpdates`/`ExportDeletes` on AD Connect 2.x and `PendingExportAdd`/… on
older builds. Reading only the `Pending*` names cast a real backlog to `[int]$null = 0`, so the
unconfirmed-export finding never fired on a 2.x host — the exact state it exists to catch. Both
naming schemes are read now, here and in the per-account diagnostic that had the same bug.

## Reading a finding

Click a row. The inspector carries three things the grid cannot:

* **Reason** — why this stops the sync, in prose. Not the vendor's wording:
  "PropertyConflict on ProxyAddresses" names the rule that was broken, not what to
  do about it.
* **Repairs offered** — each with what it runs and what it costs to be wrong.
  The labels and explanations come from `GET /api/ad/sync/heal-actions`, which is
  served from the same table the repairs are run from, so a heal cannot appear on
  screen without its description.
* **What clears this** — the manual steps, for findings Warden will not automate.

## Heals

Tick the rows, then use the action bar. The tray offers only the repairs **every**
selected row supports — a mixed selection offers none, rather than one that would
apply to half of it. Dry run is the tray's mode and is where every heal should
start; a live heal needs the typed phrase `HEAL` and the `sync.heal` permission
(Admin).

| Repair | Scope | What it runs |
|--------|-------|--------------|
| Refresh connector schema | connector | `Add-ADSyncConnectorAttributeInclusion` (when the event log names the attribute) then `Update-ADSyncConnectorSchema` |
| Restart the ADSync service | connector | `Restart-Service ADSync -Force` |
| Re-enable the sync scheduler | connector | `Set-ADSyncScheduler -SyncCycleEnabled $true` |
| Confirm pending exports | connector | `Invoke-ADSyncRunProfile` Export, then Delta Import, on the connector holding them |
| Run a full (Initial) sync cycle | connector | `Start-ADSyncSyncCycle -PolicyType Initial` |
| Heal proxy addresses on-prem | account | Warden's existing proxy heal, one `user_heal` job for the batch |

The connector repairs are a **whitelist** in `app/ad/sync.py` (`HEAL_ACTION_SCRIPTS`).
There is no free-text command parameter: the operator supplies an action id, and at
most a connector name and an attribute name, both quoted into single-quoted
PowerShell strings. The account repair **delegates** to the proxy heal the user
editor already owns rather than reimplementing it, so there is one write path per
repair.

### What is deliberately not automated

* **Staging mode** — on a pair of sync servers exactly one is meant to be staged,
  and clearing it on the wrong one exports a second copy of the directory. Reported
  with the steps and no button.
* **Duplicate UPN** — which of two accounts keeps a UPN is a decision about people.
* **Duplicate values on other attributes, invalid values, federated domain changes** —
  the fix is a specific on-prem edit, and guessing at it would write to an account
  nobody looked at.

## The failure this was built from

August 2026, MVSU-AZURE: the Azure AD Connect Agent Updater installed a connector
DLL whose import path needed `reasonFiltered`, an attribute the stored schema did
not list. Every full import died at 739 of ~6,600 objects with
`stopped-extension-dll-exception`, the AD connector accumulated 55 unconfirmed
exports behind it, and the scheduler's next run time drifted three hours into the
past. See [../EntraConnect-Fix-Summary.md](../EntraConnect-Fix-Summary.md).

Sync health reports that state as four rows — schema gap, unconfirmed exports,
stalled scheduler, and whatever account errors the last cycle left — names
`reasonFiltered` by reading it out of Event 109, and offers the schema refresh and
the service restart that fixed it. `tests/test_sync_errors.py` holds that payload
as its fixture.

## Configuration

```yaml
adsync:
  enabled: true            # a scan needs this for the sync-host half
  health:
    event_hours: 24        # how far back the Application log is read
    runs_per_connector: 10 # run-profile results read per connector
    heal_timeout_seconds: 900
```

Graph credentials (`AZURE_TENANT_ID` / `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET`)
supply the Entra half. The user list is cached under `ad_audit.graph_cache_seconds`;
tick **Fresh pull** to bypass it.

## Permissions

| Action | Permission |
|--------|-----------|
| Scan, read the action catalog | `sync.view` (Reader) |
| Run a heal | `sync.heal` (Admin) + `write.execute` for a live run + typed `HEAL` |
