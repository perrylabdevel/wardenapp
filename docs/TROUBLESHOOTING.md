# Troubleshooting

## Sign-in and off-site access

| Symptom | Cause | Fix |
|---------|-------|-----|
| Startup names missing `client_secret` but value is in `.env` | OIDC secrets are read from `os.environ` only | `[Environment]::SetEnvironmentVariable('WARDEN_OIDC_CLIENT_SECRET', '...', 'Machine')` then restart |
| HTTP 400 "Invalid host header" | `trusted_hosts` omits the Host you used | Add the tailnet hostname **and** `127.0.0.1` / `localhost` for console access |
| Sign-in loops in the browser | `redirect_url` ≠ Entra redirect URI (character for character, including port) | Fix one to match the other exactly |
| Signed in, everything 403 | No Warden app role on your account | Enterprise applications → Users and groups → assign a role → sign out and back in |
| HTTP 401 on API calls | Sign-in enabled; no session cookie | Sign in via the HTTPS tailnet URL, not loopback HTTP |
| HTTP 403 "Missing or invalid CSRF token" | Stale tab from before sign-in | Reload the page |
| HTTP 428 on delete/restart/purge | Destructive route needs typed confirmation | Use the UI or send `X-Warden-Confirm` with the phrase from the error |
| Everyone signed out at once | Sessions live in process memory; process restarted | Expected — sign in again |
| `Test-WardenDeployment.ps1` parser errors | UTF-8 script without BOM on PowerShell 5.1 | Use current `master` scripts |
| `pytest` ~34 errors at startup | `auth.enabled: true` in `config.yaml` but no `WARDEN_OIDC_CLIENT_SECRET` in the shell | Export the machine variable before running tests |

Full rollout troubleshooting: [SETUP-GUIDE.md](SETUP-GUIDE.md#troubleshooting).

## A create or password reset fails with `WILL_NOT_PERFORM` (0000052D)

```
set password: the password was refused by the domain password policy …
(… 0000052D: SvcErr: DSID-031A126C, problem 5003 (WILL_NOT_PERFORM), data 0)
```

`0000052D` is Active Directory's code for **the password did not satisfy the policy**. The write
itself reached the DC and was refused; the connection, the rights and the OU are all fine.

Warden builds an account's first password as `{ID}@{FirstInitial}{LastInitial}` — so
`201247742@AK` for Ashley Kingsbury. **Check the ID**, in this order:

1. **Does the ID contain the person's own name?** This is the one that catches people, because it
   has nothing to do with length. Complexity refuses any password containing the account's
   `sAMAccountName`, or a three-character-or-longer token of its display name — AD splits the
   display name on commas, periods, dashes, underscores, `#`, spaces and tabs. So an ID like
   `VENDOR:hailey.estrada` builds `VENDOR:hailey.estrada@HE`, which contains the sAMAccountName
   `hailey.estrada` in full, and **can never be accepted** however long it is. Use an ID without the
   name in it — `VENDOR-4821`. The create preview names this before the write is attempted.
2. **Is the ID short?** A three-digit ID makes a six-character password. `net accounts` on a DC
   prints the domain minimum; anything shorter is refused.
3. **Is there a fine-grained password policy (PSO)** on the target OU with a higher minimum than
   the domain default? `Get-ADUserResultantPasswordPolicy` on the account, or
   `Get-ADFineGrainedPasswordPolicy -Filter *`, shows which one wins.

The character-class half of complexity is not usually the problem: the formula gives a digit, a
symbol and a capital, which is three of AD's four classes and satisfies the default rule. A custom
password filter on the DC can ask for more.

**Nothing is left behind by the failure.** `create_user` deletes the half-made object and re-raises,
so a create that dies at the password step leaves no disabled account in the target OU.

The typed-password path in the Users workspace has its own floor
(`user_editor.password_min_length`), and the dice generates twelve characters, so neither hits this.

## LDAPS certificate verification

`ad.tls.verify` decides whether Warden checks each domain controller's certificate. Off, LDAPS and
StartTLS still encrypt, but nothing proves the other end is a DC: anyone able to intercept LDAP
traffic (ARP or DNS spoofing on the server VLAN) can present any certificate and read
`AD_BIND_PASSWORD`, an account that can create, disable and delete users. While it is off, every
start logs a warning and **Health → dependencies** reports `ldap_tls: disabled`.

**Turning it on**

1. Make the enterprise root CA trusted on the Warden host. On a domain-joined server it is usually
   already in *Trusted Root Certification Authorities* (pushed by Group Policy) — check with
   `certutil -store Root`. If it is, leave `ca_file` empty. Otherwise export it on the CA with
   `certutil -ca.cert C:\Warden\mvsu-root.cer` and set `ca_file: C:\Warden\mvsu-root.cer`
   (DER or PEM both work).
2. Each `ad.servers[].host` must be the DC's DNS name as it appears on the DC certificate
   (`MVSU-DC6.mvsu.edu`, not an IP). The `ip:` fallback is still used when DNS fails, and is
   checked against that same hostname.
3. Set `ad.tls.verify: true`, restart, and open **Health → dependencies**: `ldap_tls` should read
   `ok` and `ldap` should connect.

**If LDAP stops connecting after turning it on**, the error ends with a certificate hint. Common
causes: the DC certificate was issued by a CA this host does not trust (fix the trust store or
`ca_file`); the certificate does not carry the DC's FQDN (reissue the DC's *Kerberos
Authentication* / *Domain Controller Authentication* certificate); or a `host:` entry is an IP.
Set `verify: false` again to restore service while you fix it — that is the documented fallback,
not a workaround.

## `git pull`: "Your local changes to the following files would be overwritten by merge: config.yaml"

The host has edited the tracked `config.yaml` in place, and the update changes it too. Move the
host's values into `config.local.yaml` once and this stops happening:

```powershell
git stash push config.yaml -m "local config"
git pull
git stash pop
.\.venv\Scripts\python.exe scripts\split_local_config.py           # lists what will move
.\.venv\Scripts\python.exe scripts\split_local_config.py --apply   # writes config.local.yaml, restores config.yaml
Restart-Service Warden
```

Use Warden's own Python (`.venv\Scripts\python.exe`): a bare `python` on the server is a
different interpreter without Warden's packages and fails with `No module named 'yaml'`.

If the script reports **"formatting only"**, every setting already matches the committed file and
the difference is text alone, typically a Settings save writing `\u2014` as a literal `—`.
`--apply` then just restores the committed file. The tracked `config.yaml` is kept in the form a
save produces (`tests/test_config_round_trip.py`), so a save of unchanged settings no longer leaves
a change behind.

`config.local.yaml` is gitignored and laid over `config.yaml` at startup; Settings saves keep each
overridden key in it. Back it up with `.env` — both exist only on this host.

## Port 8080 already in use

```
ERROR: [Errno 10048] ... only one usage of each socket address ...
```

Another process is listening on the configured port (often a previous `python -m app.main`).

**Automatic fix (default):** `auto_stop_existing: true` in `config.yaml` stops a prior Warden instance on startup.

```bash
python -m app.main stop    # stop cleanly via PID file + port
python -m app.main status  # check if running
python -m app.main         # start (replaces stale instance if ours)
```

If another application owns the port, change `server.port` in `config.yaml` or stop that process manually:

```bash
netstat -ano | grep 8080 | grep LISTENING
taskkill //F //PID <pid>
```

## Target OU not configured

```
Target OU for 'student' is not configured
```

1. Click **Discover OUs** in the UI, or `GET /api/ad/discover`
2. Set `ous.student` in `config.yaml`
3. Restart server if using an old build (newer builds reload config each request)

## `invalid attribute type usageLocation`

ldap3 cannot encode `usageLocation` (missing from loaded schema). This forest also has **no** `usageLocation` attribute in AD schema.

**Fix (implemented):** write `c=US` instead. Do not regress to setting `usageLocation` on add/modify without schema extension.

## `WILL_NOT_PERFORM` on live import (all rows FAILED)

Common causes:

| Cause | Symptom | Fix |
|-------|---------|-----|
| Empty password | All rows fail at password step | Regenerate in `dicts_to_planned_users()` |
| Password policy | Specific passwords fail | Verify `{ID}@{FI}{LI}` meets domain policy |
| No LDAPS | Password set fails | Ensure connection uses port 636 |
| Insufficient rights | Password or create fails | Grant service account create + reset password on target OU |

**Diagnose:** run step-by-step create in Python or read `messages` in audit JSON (`data/audit/{job_id}.json`).

## AD sync: wrong host

With `execution: local`, sync only runs on MVSU-AZURE. Set `execution: winrm` and `winrm_host` to trigger remotely. See [docs/DEPLOYMENT.md](DEPLOYMENT.md).

## AD sync: `0x80090324` — "There is a time and/or date difference between the client and server"

**Symptom:** a sync status read or a sync trigger fails, often intermittently, with:

```
WinRM cannot process the request. The following error with error code 0x80090324
occurred while using Negotiate authentication: There is a time and/or date
difference between the client and server. ... add the server name to the
TrustedHosts list ...
```

**Cause: the clock, not the credential and not the trust.** Kerberos timestamps every
ticket request and a KDC refuses one more than **five minutes** out. The app host and
MVSU-AZURE have drifted past that. **Ignore the TrustedHosts advice in the message** —
it is WinRM's generic text for the whole `0x8009xxxx` family and does nothing here.

It presents as *unreliability* rather than as a broken configuration, which is what
makes it confusing: a clock that drifts crosses the tolerance and comes back, and a
host that resyncs its time on reboot works again until it drifts out.

**Fix — measure first, on the app host:**

```powershell
w32tm /stripchart /computer:MVSU-AZURE.mvsu.edu /samples:3 /dataonly   # the offset is the diagnosis
w32tm /query /source                                                   # where it thinks time comes from
w32tm /resync /force                                                   # domain-joined: resync the hierarchy
```

Not domain-joined (a dev box such as AN1-IT-TECH), point it at a DC:

```powershell
w32tm /config /manualpeerlist:"mvsu-dc6.mvsu.edu" /syncfromflags:manual /update
w32tm /resync
```

Check the **time zone and DST** as well as the time — an offset of exactly one hour
reads at the KDC the same way sixty minutes of drift does. If the offset returns,
the Windows Time service is not running or is not pointed at the domain; fix that
rather than resyncing by hand each time.

Warden names this cause itself now (`_WINRM_FAILURES` in `app/ad/sync.py`), and a live
import **stops on the first attempt** instead of retrying a hop that cannot open —
`adsync.wait_max_attempts: 0` means unbounded retries, and this used to consume them.

## AD sync: `ConvertTo-SecureString` / `Microsoft.PowerShell.Security` could not be loaded

**Symptom:** WinRM sync fails on the machine running the app (e.g. AN1-IT-TECH) before `Invoke-Command` reaches MVSU-AZURE:

```
ConvertTo-SecureString : ... module 'Microsoft.PowerShell.Security' ... could not be loaded
```

**Cause:** The WinRM wrapper used `ConvertTo-SecureString` to build credentials. On some hosts (restricted module paths, certain PowerShell installs) that module fails to autoload.

**Fix (implemented):** `app/ad/sync.py` builds the credential via `[System.Net.NetworkCredential]` instead, which does not depend on `Microsoft.PowerShell.Security`. Restart the app after updating.

**If sync still fails:** confirm `AD_BIND_USER` / `AD_BIND_PASSWORD` in `.env`, WinRM to `winrm_host` from the app host, and that the bind account may run `Start-ADSyncSyncCycle` on MVSU-AZURE.

## Duplicate student on re-import

Expected. Rows with existing `extensionAttribute3` are **skipped** and reported as `DUPLICATE_ID`.

## Row flagged NEEDS_REVIEW / MAIL_EXISTS_IN_AD

Expected when `firstname.lastname@mvsu.edu` (or the assigned `SCHOOL`/`EMAIL_ADDRESS` email) already exists in AD. The row's **suggested action** may be UPDATE or LINK, but the **default action is SKIP** — the operator must explicitly pick UPDATE/LINK in the preview table before a live import will touch the existing account. The importer does **not** create suffixed emails (`name1@mvsu.edu`).

(`DUPLICATE_MAIL` as a status only comes from the legacy planner; the app uses reconcile mode.)

## SCHOOL column vs Active Directory

The source `SCHOOL` column holds the **assigned** `@mvsu.edu` address. That does not mean the AD account exists yet. The importer checks AD:

- Student ID or mail/UPN already in AD → skipped by default (flagged for review, see above)
- `SCHOOL` filled but account missing in AD → create using that email (Carlos Mendez scenario)
- `SCHOOL` empty and account missing → create with derived `firstname.lastname@mvsu.edu`

## Stale config after editing `config.yaml`

Older builds cached config at startup. Current code calls `reload_config()` per request. Restart server after code changes.

## Orphaned disabled users after failed import

Failed imports attempt `delete(user_dn)` on rollback. If delete fails, a disabled user (UAC 514) may remain. Clean up manually in AD or:

```python
# search sAMAccountName in OU=process,OU=MVSU Students,...
# delete if extensionAttribute3 matches failed test row
```

## Checking a past import

```bash
cat data/audit/<job_id>.json
# or GET /api/jobs/<job_id>
```

Successful batch example: job `044e99dd-dae3-48ac-957a-b7e63d92182d` — 9× `CREATED`.

## User editor: Find user returns no matches

**Symptom:** Account appears in a cloud audit, cloud alias scan, or Entra portal but not in User editor search.

**Cause:** Search tries **on-prem LDAP first**. If no match, it falls through to **Microsoft Graph** for cloud-only accounts (`onPremisesSyncEnabled != true`). Hybrid accounts with a valid on-prem DN still require LDAP.

**Check:** In Entra, note `onPremisesDistinguishedName`. If LDAP lookup on that DN returns `noSuchObject`, the AD object is gone — use mail/UPN search or load by `cloud_id` via detail API.

**Batch cloud cleanup:** Use **AD Audit → Full cloud audit** (refresh cache after deletes) and **Live delete in Entra** for soft-delete. For stale onmicrosoft aliases, use **Cloud alias audit** + batch fix. Single-account work stays in **Users** tab.

## Cloud remediation: accounts still in audit table after delete

**Expected.** Soft-delete removes users from the active Entra list (they appear under **Deleted users** for ~30 days). The audit table is a **cached Graph scan** until you re-run **Full cloud audit** with **refresh cache** checked.

Large live delete jobs (>50 rows) keep the prior audit table visible; progress is in the Activity pane and job History (`run_type: cloud_remediate`).

## "Restore in Entra" refuses a row that plainly has a cloud id

**Restore is recycle-bin only.** It calls the Graph *restore deleted user* API, so it applies to
`SOFT_DELETED` rows and nothing else. A `DISABLED` row was never deleted — it is still in the
tenant with `accountEnabled: false` — so there is nothing for restore to undo, and the refusal was
never about the object id.

Use **Enable in Entra** beside it: that sets `accountEnabled: true`. It is available on cloud audit
and cloud remediation reports in **Jobs**, and in the **AD Audit** cloud action bar. Dry-run first
as usual; the live run asks you to type `ENABLE`.

Earlier builds worded the refusal as "Select SOFT_DELETED rows with a cloud_id", which read as a
complaint about a missing id. It now names the categories you actually selected.

**Synced accounts are refused.** If the account came from on-premises AD, Entra takes
`accountEnabled` from AD Connect and would revert the change on the next cycle, so Warden records
`FAILED` with a pointer rather than pretending. Enable those in **Users → Directory → Enable
accounts**, which also lets you pick the OU to restore them to.

## `Authorization_RequestDenied` on one row, not the whole batch

**The account is probably an admin.** Entra refuses application-permission writes against anything
holding a **directory role**, no matter how the app registration is consented — you cannot delete,
disable, or enable a role holder with `User.ReadWrite.All`. Service accounts like a mail relay
often carry Exchange Administrator for exactly this reason.

Warden asks Graph which roles the account holds when it sees this error, so the job row now reads:

> `Authorization_RequestDenied: … — this account holds the Exchange Administrator role. Entra will
> not let an application change or delete a directory-role holder.`

Remove the role assignment first, then re-run — or do that one account in the Entra portal as a
Global Administrator.

**Tell the two causes apart by the shape of the failure:**

| What failed | Cause |
|-------------|-------|
| One or two rows, the rest succeeded | Those accounts hold directory roles |
| Every row, same message | The app registration is missing `User.ReadWrite.All` — run `PYTHONPATH=. python scripts/check_graph_permissions.py` |

To check an account **before** attempting anything, pass it to the same script — it now reports
directory roles alongside the granted permissions:

```bash
PYTHONPATH=. python scripts/check_graph_permissions.py mailman@mvsu.edu
```

> `PROTECTED — holds directory role(s): Exchange Administrator`

## Cloud remediation: Graph permission errors

Live Entra soft-delete requires **`User.ReadWrite.All`** (application permission, admin consent). Read-only permissions are enough for cloud audit scan but not delete. **Enable in Entra** patches the
user object, so it needs the same `User.ReadWrite.All`.

## User editor: on-prem "Needs attention" but M365 portal looks fine

**Expected in hybrid.** The on-prem checker reads LDAP `proxyAddresses`; the portal shows Entra/EXO aliases. They can differ — e.g. only `x500:` on-prem while cloud has correct SMTP aliases.

Use **Check cloud** in the User editor. If cloud is healthy, on-prem heal is **optional** (aligns AD with Entra for sync hygiene, not urgent for routing).

## User editor: account exists in both directories but `Sync enabled: No`

**Symptom:** Cloud check finds the Entra user, mail routes correctly, EXO aliases verify — and
**Sync enabled** still reads **No**. On-prem edits never appear in Entra.

**Cause:** The two objects are not linked. Entra holds the cloud user under its own authority
because it carries no `onPremisesImmutableId` matching the AD source anchor. The usual way in is a
recycle-bin **Restore**: it returns the object without its anchor, so AD Connect no longer
recognises it as this AD user's cloud half.

**Diagnosis:** The **Hybrid sync link** panel in the Cloud tab names the state and shows both
anchors — the one AD would export (`mS-DS-ConsistencyGuid`, else `objectGUID`) and the one Entra
holds. `UNLINKED` means no anchor at all; `ANCHOR_MISMATCH` means it points at a different AD
object; `ANCHOR_HELD_BY_DELETED` means a recycle-bin object still owns it.

**Fix:**

1. `UNLINKED` or unsynced `ANCHOR_MISMATCH` → **Link to AD (hard match)** (dry-run first;
   `entra.link`, Admin). Then run **AD sync** (delta) and re-check — `Sync enabled` flips on the
   next successful export.
2. `ANCHOR_HELD_BY_DELETED` → purge (or restore) the deleted object holding the anchor first; the
   write is rejected as a duplicate while it exists.
3. Synced `ANCHOR_MISMATCH` → another AD object owns that cloud user. Warden will not repoint an
   anchor Entra is actively syncing; resolve it in AD Connect.

## User editor: anchor matches but `Sync enabled` still says No after a sync

**Symptom:** The Hybrid sync link panel reads `ANCHOR_SET` — expected and actual
`onPremisesImmutableId` are identical — a delta sync ran clean, and nothing changed.

**Cause (usual):** A **delta cycle only reprocesses objects that changed on-prem.** Writing the
anchor changed the cloud object, not the AD one, so delta has nothing to pick up and reports
success.

**Fix:** Run a full (**Initial**) cycle from the system rail, or touch the AD object (re-save a
harmless attribute) so the next delta reprocesses it.

**If a full cycle does not flip it:** the next suspect is the **source anchor attribute**. AD
Connect installs since 1.1.524 export `mS-DS-ConsistencyGuid`, not `objectGUID`. When that
attribute is populated with a value that is not derived from `objectGUID` (a rebuilt AD object, a
previous tenant), AD Connect exports an anchor Entra does not hold — the export cannot hard-match,
finds no object to claim, and the cycle still reports success. Diagnose AD Connect reads both
candidate anchors on the sync host and reports the mismatch.

## Runbook: AD Connect is down (nothing is syncing)

Use this when run history shows the Entra connector failing to run at all
(`stopped-server-down`, `stopped-extension-dll-exception`), or when Warden's Diagnose AD Connect
reports **CONNECTOR DOWN**. In that state no per-account investigation is meaningful: the whole
tenant is stale, and every account-level symptom is downstream.

**Start in the app:** AD Audit → **Sync health** reads the same state without a session on the
sync host — scheduler, staging mode, connector run history, unconfirmed exports, the ADSync event
log, and Entra's own per-object errors — names the cause of each, and offers the repairs
(schema refresh, service restart, export flush, full cycle) with a dry run.
See [SYNC-HEALTH.md](SYNC-HEALTH.md). Fall through to the manual checks below when the scan cannot
reach the host, or when the fix is one Warden deliberately does not automate.

Everything below runs on the sync host (**MVSU-AZURE**) in an **elevated Windows PowerShell 5.1**
session unless it says portal. `scripts/Diagnose-HybridSyncLink.ps1` collects checks 4, 5 and 6
automatically (section 1b) alongside the rest.

### 1. Read the import error itself

Synchronization Service Manager (`C:\Program Files\Microsoft Azure AD Sync\UIShell\miisclient.exe`)
-> **Operations** -> click the failed Entra-connector run. The lower-right pane holds the error.

```powershell
Import-Module ADSync
$aad = Get-ADSyncConnector | Where-Object { $_.Type -ne 'AD' }
Get-ADSyncRunProfileResult -ConnectorId $aad.Identifier -NumberRequested 5 |
    Select-Object StartDate, RunProfileName, Result
(Get-ADSyncRunProfileResult -ConnectorId $aad.Identifier -NumberRequested 1).RunStepResults |
    Format-List *
```

`stopped-server-down` = could not reach or authenticate to the tenant.
`stopped-extension-dll-exception` = the connector's own code threw, typically a partial upgrade.

### 1a. Known cause: `Schema could not get attribute reasonFiltered`

**Confirmed at MVSU, August 2026.** Full Import on the Entra connector failed with
`stopped-extension-dll-exception` at a fixed object count, and the Application event log carried:

```
Schema could not get attribute reasonFiltered
```

**Cause:** on 2026-06-26 the **Azure AD Connect Agent Updater** (1.5.4846.0) auto-updated the AAD
connector DLL. The new connector uses the `ImportV2` import path, which requires the
`reasonFiltered` attribute - but the stored connector schema had not been updated to include it, so
every import crashed the moment the code reached it.

**Fix:** refresh the connector schema so it carries `reasonFiltered` (Entra Connect wizard ->
Configure -> **Refresh directory schema**), then run Full Import.

**Why the object count is a fixed number:** the crash happens at the point in the import stream
where the attribute is first needed, not on a "poison object". A deterministic staging count is
therefore *not* proof of a corrupt tenant object - check the event log for a schema error before
concluding otherwise.

**Note the pairing:** `stopped-extension-dll-exception` on Full Import (schema, local, fixable) can
coexist with `stopped-server-down` / Error Code 78 on Delta Import (service-side). Treat them as
two findings, not one.

### 1b. Read event 109 before blaming the local install

`stopped-extension-dll-exception` names the *wrapper*, not the cause: the connector raises it when
the tenant-side service throws during import. The real error is event **109** in the Application
log:

```
Failure while importing entries from Windows Azure Active Directory.
Exception: An error occurred. Error Code: 78. Error Description: An internal error has occurred.
This operation will be retried during the next synchronization. If the issue persists for more
than 24 hours, contact Technical Support. Tracking ID: <guid>
```

**Error Code 78 with a Tracking ID is a service-side failure.** Repairing or upgrading the local
installation does not address it, and neither do credentials, Conditional Access, or TLS - which is
worth checking against the run history: **if Export succeeds while only Import fails, authentication
and connectivity are proven good** and only the import path is broken.

What to do:

1. Wizard -> **Configure** -> **Refresh directory schema**. Clears an import failure caused by a
   stale connector schema after tenant-side changes. Cheap and supported.
2. Re-run **Full Import** and compare the staging count where it stops. A consistent count (for
   example 739 objects every time) means a specific tenant object is deterministically breaking
   the import - useful evidence for support.
3. **Open a Microsoft support case** with the Tracking IDs from the 109 events. The message asks
   for this after 24 hours; the tracking IDs let support find the server-side failure directly.

#### Finding the object that breaks the import

A Full Import that stops at the same staging count every time is failing on one specific object.
That object is **not** in the connector space - it never staged - so Search Connector Space cannot
show it. Connector tracing can:

1. Note the current staging count where the import stops (the boundary).
2. Edit `C:\Program Files\Microsoft Azure AD Sync\Bin\miiserver.exe.config`. Under
   `<system.diagnostics>` find the source used by the connectors (commonly `ConnectorsLog`) and set
   `switchValue="Verbose"`. Keep a copy of the original file.
3. Restart the **Microsoft Azure AD Sync** service.
4. Run **Full Import** on the Entra connector so it fails again.
5. Read the newest `C:\ProgramData\AADConnect\trace-*.log`. The tail holds the exception; the
   last object identifiers logged before it are the boundary, and the object after them is the one
   the service could not return.
6. **Set the trace level back** and restart the service. Verbose tracing writes large files
   containing directory data.

To capture what did stage, for comparison: Connectors -> the Entra connector -> Actions ->
**Export Connector Space**, then run `CSExportAnalyzer` over the XML.

Remember the import covers every synced object type - a group, contact, or device can be the poison
object, not a user.

There is no local stack trace for this class of failure. The Connection Status and Synchronization
Errors panes in Synchronization Service Manager stay empty because the run failed at the connector
level, not on an object - the event log is the detail.

### 2. Application event log

```powershell
Get-WinEvent -LogName Application -MaxEvents 300 |
    Where-Object { $_.ProviderName -match 'ADSync|Directory Sync|Azure AD' -and
                   $_.LevelDisplayName -in 'Error','Warning' } |
    Select-Object TimeCreated, ProviderName, Id, LevelDisplayName, Message | Format-List
```

Event IDs worth reading: **6803** (export errors), **6900/6941**, **904/905** (service start),
**6100**.

### 3. The sync service account (most common cause)

```powershell
(Get-ADSyncConnector | Where-Object { $_.Type -ne 'AD' }).ConnectivityParameters |
    Select-Object Name, Value
```

The account is `Sync_<server>_<hex>@<tenant>.onmicrosoft.com`. In the Entra admin center:

- **Users** -> confirm it is enabled and holds **Directory Synchronization Accounts**
- **Sign-in logs**, filtered to that account, last 7 days. Failure codes:
  - **53003 / 50076 / 50079** - blocked by **Conditional Access**. The sync account must be
    *excluded* from policies requiring MFA or a compliant device. A newly deployed or tightened CA
    policy takes sync down instantly and silently, and is the single most common cause of a sudden
    `stopped-server-down`.
  - **50126 / 50053** - bad or locked credentials.
- **Protection -> Conditional Access** -> check policies modified around the date sync stopped.

Correlate with `onPremisesLastSyncDateTime` (check 6) to find the date, then look for a change on
that date.

### 4. Connectivity and TLS

```powershell
Test-NetConnection login.microsoftonline.com -Port 443
Test-NetConnection adminwebservice.microsoftonline.com -Port 443
netsh winhttp show proxy

Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\.NETFramework\v4.0.30319' |
    Select-Object SystemDefaultTlsVersions, SchUseStrongCrypto
Get-ItemProperty 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\.NETFramework\v4.0.30319' |
    Select-Object SystemDefaultTlsVersions, SchUseStrongCrypto
```

Both .NET keys should be `1`. An explicit `0` breaks TLS 1.2; absent is fine on current .NET.
Server hardening that sets these to `0` presents as `stopped-server-down`.

### 5. Version and upgrade state

```powershell
Get-ItemProperty HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\* |
    Where-Object { $_.DisplayName -match 'Azure AD Connect|Microsoft Entra Connect' } |
    Select-Object DisplayName, DisplayVersion, InstallDate
```

An `InstallDate` matching the breakage, or logs under `C:\ProgramData\AADConnect\`, point at a
failed upgrade. Launch the Azure AD Connect wizard to complete or repair it.

### 6. Blast radius

Warden: **Audit -> Full cloud audit** (refresh). Or precisely:

```powershell
Connect-MgGraph -Scopes User.Read.All
Get-MgUser -All -Property userPrincipalName,onPremisesSyncEnabled,onPremisesLastSyncDateTime |
    Where-Object { $_.OnPremisesSyncEnabled -eq $true } |
    Sort-Object OnPremisesLastSyncDateTime |
    Select-Object -First 25 UserPrincipalName, OnPremisesLastSyncDateTime
```

The newest `onPremisesLastSyncDateTime` in the tenant is when sync actually stopped. Every on-prem
change since then is unpublished.

### 7. Verify the fix, in this order

1. Entra connector -> **Run -> Full Import** must end `success`. Nothing else matters until it does.
2. AD connector -> **Run -> Full Synchronization**, then **Export**. Both `success`.
3. Re-run `Diagnose-HybridSyncLink.ps1`: no CONNECTOR DOWN flags, and the account's CS object shows
   `IsConnector = True`.
4. Warden -> Users -> the account -> **Check cloud** -> `Sync enabled: Yes`.

## AD Connect: the Entra connector cannot run (`stopped-server-down`, `stopped-extension-dll-exception`)

**Symptom:** Run history on the Entra connector shows `stopped-server-down` or
`stopped-extension-dll-exception` on Import, and every `Delta Synchronization` /
`Export` on the AD connector ends `completed-sync-errors` / `completed-export-errors`.

**This is not an account problem.** While the Entra connector cannot import, its connector space
goes stale, the sync step cannot persist provisioned objects against it ("the target object
contains an unconfirmed change"), and exports fail. **Nothing syncs for anyone** — a single account
investigated in this state will produce findings that are all downstream symptoms.

**Where to look, in order:**

1. Synchronization Service Manager -> Operations -> the failed Import run -> the error detail.
   `stopped-server-down` on the Entra connector is a connectivity or credential failure reaching
   the tenant; `stopped-extension-dll-exception` is the connector's own code failing, typically
   after a partial or failed AD Connect upgrade.
2. Application event log, source **ADSync** / **Directory Synchronization**, around the run times.
3. The AD Connect sync service account (`Sync_<server>_*@<tenant>.onmicrosoft.com`) — an expired
   credential or a revoked token presents as `stopped-server-down`.
4. Outbound TLS 1.2 and proxy configuration from the sync host.
5. AD Connect version and upgrade state — `stopped-extension-dll-exception` usually wants a repair
   or a completed upgrade of the installation.

**Warden reports this** as `CONNECTOR DOWN`, ranked above every per-account finding, because no
account-level action is meaningful while it holds.

## AD Connect: "The target object contains an unconfirmed change"

**Symptom:** A sync-rule preview (or the sync step itself) fails with *"Unable to persist entry.
The target object contains an unconfirmed change. Please run delta import or full import on
'<connector>' to confirm the change first."* The object joins correctly, every attribute flow
computes, `sourceAnchor` is right — and nothing reaches Entra.

**Cause:** The target connector space holds **staged changes that have never been imported back to
confirm them**. AD Connect refuses to persist anything new to a connector space in that state. The
sync cycle still reports success, so from outside it looks like the object is being ignored.

**Fix:** On the sync host, Synchronization Service Manager → Connectors → select the Entra
connector → Run → **Export**, then Run → **Delta Import** (Full Import also works). Then run a
full (**Initial**) sync. The provisioning that was blocked completes on that cycle.

**Warden reports this**: Diagnose AD Connect reads each connector's pending export counts and
flags any connector holding unconfirmed changes as a blocker.

**Verify "absent" before believing it.** In Synchronization Service Manager → Connectors → the AD
connector → **Search Connector Space** → Scope **DN or Anchor**, search the DN (or the base64
anchor, which survives renames). If a row comes back with **Connector = False**, the object is
present as a **disconnector**: imported, never joined or projected to a metaverse object. Nothing
downstream — scope, anchors, export — can matter until it joins. With a full sync already run, a
sync rule is discarding it: select the row, click **Preview**, generate a full sync preview, and
read which rule filters it. Warden also reports the out-of-box filters it can read over LDAP
(`adminDescription` starting `User_`/`Group_`, `isCriticalSystemObject`, a missing
`sAMAccountName`).

**If the object is genuinely absent while its OU is in scope**, the remaining
causes are: the domain **partition is not selected** on the connector (a container filter
underneath a deselected partition never applies — Warden reports this separately), the connector
filters the object before import (object class or an import-time rule), or the **DN is stale** —
both the connector-space query and the anchor comparison key on the DN, so an object renamed or
moved since Warden read it reports as missing when it is merely elsewhere.

**Also use Diagnose AD Connect** in the same panel. It queries the
connector space on the sync host and distinguishes the causes a cycle's status hides — staging
mode, an object never imported (OU filter), `cloudFiltered=True` from a sync rule, an object
imported but never joined to a metaverse object, or a connector run that ended
`completed-export-errors`. Each finding names its own next step.

**Not the cause here:** OU scope, unless `adsync.sync_ou_scope` is configured *and* the check says
the DN falls outside it. An in-scope OU with no link still will not sync — the missing anchor is
the defect, not the OU.

## Diagnose AD Connect: "no endpoint listening at net.pipe://localhost/ADSyncManagement"

**Symptom:** The connector-wide checks answer (scheduler, staging mode, connector list) but the
per-object lookup fails with a WCF named-pipe error.

**Cause:** `Get-ADSyncScheduler` and `Get-ADSyncConnector` read the sync **database**;
`Get-ADSyncCSObject` calls a **local named pipe** the ADSync service hosts. Only the second one
needs that endpoint, which is why the rest of the diagnostic works. Membership in **ADSyncAdmins
does not affect this** — the older guidance here was wrong.

Three causes, in the order Warden now checks them:

| Reported state | Cause | Fix |
|----------------|-------|-----|
| ADSync service `Stopped` | The endpoint's host is down | Start **Microsoft Azure AD Sync** on the sync host |
| ADSync service `NotInstalled` | The query ran on a machine that is not the AD Connect server | Set `adsync.execution: winrm` and point `adsync.winrm_host` at the sync host |
| Service `Running`, session not elevated | The pipe refuses a non-elevated token | The WinRM account must be a local administrator on the sync host |
| Service `Running`, session elevated | Endpoint down despite a healthy service | Restart the ADSync service (a pending AD Connect upgrade leaves it down), then confirm with `Get-ADSyncCSObject` locally in an elevated shell |

The diagnostic reports `partial` in this state: the connector-wide findings still stand, but
nothing was learned about the object itself. **OU scope is a connector-level check** — it comes
from the connector's partition filter, so it is still answered while the pipe is down.

## User editor: Fix cloud alias — UnAuthorized / role not supported

| Error | Fix |
|-------|-----|
| `UnAuthorized` on `Connect-ExchangeOnline` | Grant **Exchange.ManageAsApp** (application) + admin consent on the app registration |
| `role assigned to application ... isn't supported` | Assign **Exchange Recipient Administrator** to the app's service principal in Entra → Roles and administrators |
| Certificate errors | Upload public `.cer` to app registration; grant bind account read on private key in `certlm.msc` |

See [DEPLOYMENT.md](DEPLOYMENT.md#exchange-online-app-only-certificate-auth).

## User editor: cloud check shows drift after successful fix

**Symptom:** M365 admin portal shows the correct `@mvsu.onmicrosoft.com` alias, but **Check cloud** still flags stale Graph values.

**Cause:** After `Set-Mailbox`, **Exchange Online** (mailbox `EmailAddresses`) updates immediately — this is what the portal shows and what Canvas uses. **Entra Graph** `user.proxyAddresses` can lag until the next sync cycle.

**Fix (implemented):** When `user_editor.exo.execution` is `winrm` or `local`, cloud check also reads the live EXO mailbox and treats it as authoritative when Graph is stale. Message: *"Exchange Online mailbox aliases are correct. Entra Graph proxyAddresses still shows stale values…"*

No further cloud action needed when EXO verifies healthy.

Set `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` in `.env`. App needs `User.Read.All` and `Directory.Read.All` (application permissions, admin consent).

## User editor: auth phone returns 502 / Graph `accessDenied`

**Symptom:** The Authentication phone panel fails to load, and the server log shows:

```
GET https://graph.microsoft.com/v1.0/users/{id}/authentication/phoneMethods "HTTP/1.1 403 Forbidden"
GET /api/ad/users/auth-phone ... 502 Bad Gateway
```

**Cause:** The Graph app registration is missing the `UserAuthenticationMethod.ReadWrite.All`
**application** permission. Warden reads existing phone methods before planning a change, so both
load and update fail at the same call.

**Diagnose** — decodes the `roles` claim from a real client-credentials token, so it reports what
the tenant actually granted rather than what the portal appears to show:

```bash
PYTHONPATH=. python scripts/check_graph_permissions.py alex.morgan@mvsu.edu
```

**Fix:** On the app registration whose client ID is `AZURE_CLIENT_ID`, add Microsoft Graph →
**Application permissions** → `UserAuthenticationMethod.ReadWrite.All`, then **Grant admin consent**.
Re-run the script; the role should appear in the token and the probe should return `200`.

If the role is present but a specific user still returns 403, that user likely holds a privileged
directory role. Verify against an ordinary student or staff account first.

## User editor: auth phone reports FAILED with `DirectoryUniquenessException`

**Symptom:** The update returns `FAILED` and the Entra audit log records:

```
UserManagement/Update user   FAILURE
reason: Microsoft.Online.DirectoryServices.DirectoryUniquenessException
AlternativeSecurityId: [{"IdentityProvider":"phone","Key":"KzE2NjIyMDI3MjQz"}]
                    -> [{"IdentityProvider":"phone","Key":"KzE2NjIyMDI3MjQ0"}]
```

The `Key` values are base64 — decode them to see which numbers Entra compared.

**Cause:** Entra treats a phone method as an alternative sign-in identity. When the number has
`smsSignInState: ready`, it must be unique within the tenant, so a number already registered
elsewhere is rejected. This is a tenant data conflict, not a Warden or permission problem — the
write is refused atomically and the stored number is left unchanged.

**Confirm the real stored value** (Warden re-reads Entra after every attempt, but to check directly):

```bash
PYTHONPATH=. python scripts/read_entra_audit.py --hours 1 --target UPN --verbose
```

**Fix:** Find the account holding the number and remove or change it there first, or choose a
different number. Note that a number freed from one account may not be immediately reusable.

## User editor: apostrophe names (O'Brien, A'Kayla)

LDAP search handles apostrophes when the account **exists in AD**. Search by UPN (`alyssa.smith@mvsu.edu`) is most reliable.

## "Folder in use" when removing a test instance

Removing a side-by-side install (`C:\Warden-next`) fails with
*"The action can't be completed because the folder or a file in it is open in another
program"* or *"The process cannot access the file … because it is being used by another
process."*

Read the error carefully — it points at which of three causes you have.

**1. Files inside `.venv` fail with "Access is denied"** — specifically
`.venv\Scripts\python.exe` and every `.pyd`. That is a **running instance**: Windows locks
a live executable and the DLLs it has loaded. A foreground smoke test that was closed by
shutting the window rather than Ctrl+C is the usual source.

```powershell
Get-CimInstance Win32_Process -Filter "Name LIKE '%python%'" |
    Where-Object { $_.ExecutablePath -like 'C:\Warden-next\*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

If `watchfiles` appears among the locked files, it was started with `--reload`, which runs
a parent **and** a child — run the command twice and confirm the second returns nothing.

Do not try `python -m app.main stop` here. It needs the app's own interpreter, not
whatever `python` your profile puts on PATH (a conda base environment has no `fastapi`),
and once any files have been deleted it can no longer find `config.yaml` to locate the PID
file. Killing the process is the correct move at that point.

**2. Only the top-level directory fails** and nothing inside it does. Something has that
folder as its **current directory**. Your own shell counts:

```powershell
Get-Location      # if this is the folder, that is the cause
Set-Location C:\
```

**3. Neither** — the top-level directory is empty and still will not delete, and no process
has it as a current directory. Something holds an open handle to it. Common holders on a
developer workstation, none of which are obvious from Task Manager:

- **Editor language servers.** A `cursor-server` / VS Code node host and its
  markdown / HTML / JSON language servers keep handles on a folder that was once an open
  workspace, long after the workspace is closed.
- **Hung agent or terminal shells.** A `Get-ChildItem -Recurse` over a large tree
  (`C:\Program Files`, `C:\Services`, or the folder itself) launched from an editor-agent
  shell can hang indefinitely and leak a directory handle. If one command enumerates
  several paths, it locks all of them at once — so two unrelated folders can share a single
  holder.
- Explorer windows and other terminal tabs, the usual suspects.

Do not guess. Name the holder:

```powershell
handle64.exe -accepteula -nobanner -u "C:\Warden-next"
```

Each row is a holding process and PID; `Stop-Process -Id <pid> -Force` on those releases the
folder. Re-run the command to confirm *"No matching handles found"* before deleting. Handle
is a single self-contained executable from Sysinternals
(<https://download.sysinternals.com/files/Handle.zip>) — download it on a machine without
TLS interception if this one blocks it, since nothing else reports handles reliably.
`resmon` → **CPU** → **Associated Handles** shows the same information interactively, but
cannot be scripted.

Note that `Rename-Item` failing on the folder with the same sharing violation confirms a
genuine open kernel handle rather than a stale cache or a permissions problem.

> **A crash-looping python is a red herring here.** A python process that appears and
> disappears in Task Manager looks like the cause but usually is not — the handle belongs to
> one of the holders above. Killing python PIDs will not release the folder. Run `handle64`
> before spending time on the restart-loop theory.

If none of that clears it, stop chasing it. An emptied test instance has no code, no venv,
no service, and nothing listening — it is inert, and the next reboot removes it.

**Service teardown does not require a service.** `Manage-WardenService.ps1 -Action
Uninstall` is idempotent: it reports that nothing is installed and continues, so teardown
works on an instance you never finished installing.
