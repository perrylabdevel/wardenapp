# Troubleshooting

## Port 8080 already in use

```
ERROR: [Errno 10048] ... only one usage of each socket address ...
```

Another process is listening on the configured port (often a previous `python -m app.main`).

**Automatic fix (default):** `auto_stop_existing: true` in `config.yaml` stops a prior Argos AD Importer instance on startup.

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

The Argos `SCHOOL` column holds the **assigned** `@mvsu.edu` address. That does not mean the AD account exists yet. The importer checks AD:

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

## Cloud remediation: Graph permission errors

Live Entra soft-delete requires **`User.ReadWrite.All`** (application permission, admin consent). Read-only permissions are enough for cloud audit scan but not delete.

## User editor: on-prem "Needs attention" but M365 portal looks fine

**Expected in hybrid.** The on-prem checker reads LDAP `proxyAddresses`; the portal shows Entra/EXO aliases. They can differ — e.g. only `x500:` on-prem while cloud has correct SMTP aliases.

Use **Check cloud** in the User editor. If cloud is healthy, on-prem heal is **optional** (aligns AD with Entra for sync hygiene, not urgent for routing).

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

## User editor: apostrophe names (O'Brien, A'Kayla)

LDAP search handles apostrophes when the account **exists in AD**. Search by UPN (`alyssa.smith@mvsu.edu`) is most reliable.
