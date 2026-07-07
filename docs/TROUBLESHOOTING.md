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
