# Agent guide — Warden

Read this file first in a new chat. It replaces re-explaining this project from conversation history.

## What this is

**Warden** is a cross-platform **Python/FastAPI** web console for **Active Directory account maintenance** at MVSU (`mvsu.edu`, hybrid with Azure AD Connect / Entra ID). It covers the full account lifecycle:

- **Import** — upload **source CSV** student/staff exports, preview, dry-run or live create, optional AD sync on **MVSU-AZURE**
- **Audit** — on-prem hygiene scans, full cloud (Entra) audit, cloud alias drift, source CSV vs AD compare
- **Remediate** — on-prem moves/disables/re-enables, Entra soft-delete, EXO batch alias fixes
- **User editor** — find, inspect, create, edit, rename, proxy-heal, license, and purge single accounts
- **Jobs** — retained history of every run with a spreadsheet-style report grid

It began as a one-way CSV importer; the name and module layout still carry some of that history (`services/import_service.py`, `transform/source_parser.py`).

**Repo path:** `C:\Users\admin\Projects\warden` on the dev box, `C:\Warden` on the MVSU-WARDEN
app server. Job files live under `data/audit/` **relative to the install**, are gitignored, and
therefore exist only on the host that ran the job — a job id cannot be read from a clone.

## Architecture

```
app/
  main.py              FastAPI entry, static UI
  api/routes.py        REST endpoints
  ad/client.py         LDAP/LDAPS user create, discovery, lookups, user editor
  ad/sync.py           Azure AD Connect sync (PowerShell, Windows only)
  ad/exo.py            Exchange Online script execution (WinRM)
  azure/graph_client.py  Graph directory, sign-in, licensing, soft-delete
  transform/           source CSV parse, name rules, proxy/exo planning, cloud audit analyze
  services/base.py     ConfigBackedService — config reload, _ad_client, Graph client (required= flag)
  services/            import, ad_audit, cloud_audit, cloud_remediation, cloud_alias, remediation, user_editor
  audit/logger.py      Per-job JSON + CSV reports in data/audit/ (+ operator attribution)
  security/            Entra OIDC sign-in, sessions, RBAC route table, web hardening
  static/              Web UI (import, audit, user editor, settings)
  static/js/system-rail.js  System rail — the snapshot and server controls, visible in every workspace
  static/js/format.js       Shared formatters: relative age, escapeHtml, debounce
config.yaml            Install settings (DCs, OUs, domains, auth, sync) — tracked, no secrets
config.example.yaml    Documented template for a fresh install
deploy/                WinSW service files + Tailscale Serve / firewall / verification scripts
.env                   AD_BIND_*, AZURE_* (never commit — copy per host)
scripts/retry_import.py   CLI retry loop for batch imports
scripts/check_graph_permissions.py  Diagnose granted Graph app permissions (roles claim + live probe)
scripts/check_banner_db.py Preflight the Banner Oracle connection — grants, and a dry-run for one Banner ID; writes nothing
scripts/read_entra_audit.py  Read Entra directory audit events (read-only change triage)
scripts/read_entra_signins.py  One account's failed Entra sign-ins (incl. background), grouped by app/IP/device — lockout triage. Needs AuditLog.Read.All
scripts/Test-AccountCompromise.ps1  Read-only compromise + lockout check for one account: sign-ins (token replay, abused mail-client app IDs, wrong passwords), sign-in methods, directory audit, consents, CA exclusions, mailbox rules/forwarding/UAL, per-DC bad passwords and 4740/4771/4776/4625 sources, optional NPS. Writes a findings list + CSV evidence folder; changes nothing
scripts/Diagnose-HybridSyncLink.ps1  Run ON the AAD Connect server: read-only end-to-end hybrid sync diagnosis for one account (environment, cloud connectivity + TLS + sync service account, AD object + anchors, connector filters, run history, both connector spaces, Entra, EXO). Paired runbook: docs/TROUBLESHOOTING.md "Runbook: AD Connect is down"
scripts/export_agent_transcripts.py  Export Cursor Agent JSONL → .specstory/history markdown
scripts/build_themes.py   Generate static/themes/boot.js + manifest.json from the palette JSON, and refuse a palette that fails the readability rules (--check in CI)
scripts/derive_palette.py Derive the post-Midnight built-in palettes from their seed anchors (--check in CI, --audit prints the contrast table)
scripts/color_tools.py    Colour parsing, alpha compositing, WCAG contrast, OKLab distance — no dependency
```

## Business rules (do not change without user approval)

### Source CSV → AD mapping

| Source | AD attribute | Rule |
|-------|--------------|------|
| `FNAME` | `givenName` | trim |
| `LNAME` | `sn` | trim |
| `FNAME` + `LNAME` | `displayName`, `name` | `"First Last"` |
| `ID` | `extensionAttribute3` | **primary dedup key** |
| `UCID` | `extensionAttribute9` | as-is |
| (config) | `extensionAttribute1` | `Student` or `Staff` |
| `ID` + initials | password | `{ID}@{FInitial}{LInitial}` e.g. `201247742@LH` |
| `FNAME.LNAME` | `sAMAccountName` | lowercase, sanitize, max **20 chars** |
| `FNAME.LNAME@{domain}` | `userPrincipalName`, `mail` | domain from `config.yaml` (`mvsu.edu` default) |
| `US` | country / location | see AD quirks below |

### Collision handling (reconcile mode — `plan_user_reconcile`)

Rows carry a `suggested_action` and an `action`. UPDATE/LINK are only ever suggestions — the default `action` is **SKIP** so mutable AD writes require an explicit operator choice in the UI.

| Condition | Suggested | Default action / status |
|-----------|-----------|-------------------------|
| `extensionAttribute3` matches source ID | SKIP | **SKIP**, status `DUPLICATE_ID` |
| `extensionAttribute3` found but identifier differs | SKIP | **SKIP**, status `NEEDS_REVIEW`, flag `ID_EXISTS_IN_AD` |
| `mail`/UPN in AD with a different ID | UPDATE | **SKIP**, status `NEEDS_REVIEW`, flags `MAIL_EXISTS_IN_AD`, `ID_MISMATCH` |
| `mail`/UPN in AD with the same ID | LINK | **SKIP**, status `NEEDS_REVIEW`, flag `MAIL_EXISTS_IN_AD` |
| `mail`/UPN in AD without any ID | UPDATE | **SKIP**, status `NEEDS_REVIEW`, flag `MAIL_EXISTS_IN_AD` |
| `SCHOOL`/`EMAIL_ADDRESS` populated, not in AD | CREATE | **CREATE** using that email; flag `USES_SCHOOL_EMAIL` |
| Assigned email empty (or non-institutional), not in AD | CREATE | **CREATE** with derived `firstname.lastname@domain` |
| `sAMAccountName` taken (derived name) | CREATE | **CREATE** with suffixed SAM; flag `SAM_SUFFIXED` |
| `sAMAccountName` taken (assigned email is fixed) | SKIP | **SKIP**, status `NEEDS_REVIEW`, flag `SAM_EXISTS_IN_AD` |
| Legacy `@mvsu.edu` student, pilot naming on | MIGRATE | **SKIP**, status `NEEDS_REVIEW`, flag `PILOT_MIGRATION` (bulk "Set reviewable rows to MIGRATE" touches only these rows; the server refuses MIGRATE on any other row) |
| Address is another object's `smtp:` alias, or a contact/group address (`find_address_holders`) | SKIP | **SKIP**, status `NEEDS_REVIEW`, flag `MAIL_ALIAS_IN_AD` |
| Address already planned by an earlier row of the same batch | SKIP | **SKIP**, status `NEEDS_REVIEW`, flag `DUPLICATE_IN_BATCH` (a username-only clash is suffixed instead, `SAM_SUFFIXED`; pilot rows just get the next number) |
| Display name's CN already taken in the target OU | — | CN becomes `First Last (sam)`; `displayName` stays `First Last` |
| Re-import same file | — | Safe — IDs skipped, not duplicated |

**The run re-checks every row; the preview is advice.** `execute_import` runs `_preflight_row` on
every non-SKIP row, dry run included, against fresh AD reads — the rows come back from the browser,
so `status`, `flags`, `target_ou` and the extension attributes are never trusted as decisions.
Config-owned fields (ext1/ext2, usage location, dial-in, ext3 = the row's ID) are re-derived. CREATE
needs the ID, every address (incl. aliases) and the username free in AD and in the run; UPDATE/LINK/
FILL need a target matched by **ID or address — never username alone**; MIGRATE eligibility is
re-derived (pilot on, legacy student account holding the ID, own pilot address, promised address
honoured), not read from `PILOT_MIGRATION`. A check that cannot reach AD fails that row, not the
batch. Covered by `tests/test_import_gate.py`.

`DUPLICATE_MAIL` status only exists in the legacy planner (`plan_user` in `app/transform/planner.py`, kept for tests); the live app uses the reconcile flow above.

### Import defaults

- Accounts **enabled**, no forced password change
- `msNPAllowDialin = True` on every created user
- Target OU for students: `OU=process,OU=MVSU Students,DC=mvsu,DC=edu`
- Target OU for staff: `OU=process,OU=MVSU Employees,DC=mvsu,DC=edu`
- **M365 licensing** (when `licensing.enabled: true`): after live import + AD sync, assign **Office A1 Students** (student) or **Office A1 Faculty** (staff) via Graph with **usage location United States** (`US`). Requires `Organization.Read.All` + `LicenseAssignment.ReadWrite.All` (+ `User.ReadWrite.All` to set usage location).

## AD / LDAP quirks (learned in production)

1. **Password on live import:** Passwords never leave the server — `PlannedUser.to_dict()` excludes `password`, so API responses and audit sidecars contain none. `dicts_to_planned_users()` always regenerates via `build_password()` (never trusts the client payload) — empty password causes `WILL_NOT_PERFORM`.
2. **`usageLocation`:** Not in this forest's AD schema. App sets **`c=US`** instead. Do not fail import trying to write `usageLocation` unless schema is extended.
3. **Encrypted bind only.** `unicodePwd` needs LDAPS or StartTLS. Connection tries LDAPS on 636, then StartTLS on 389; a plain simple bind (password in clear text) only with `ad.allow_plaintext_bind: true`.
   **Certificates are verified only with `ad.tls.verify: true`** (off until the enterprise root CA is
   trusted on the host). On: `CERT_REQUIRED` against `ad.tls.ca_file` (DER or PEM) or the machine's
   trust store, and the hostname must match `servers[].host` — passed as ldap3 `valid_names`, so the
   `ip:` fallback is checked against the DC's name too. Off: every start logs a warning and
   `/api/health/dependencies` reports `ldap_tls: disabled`. Runbook: docs/TROUBLESHOOTING.md
   "LDAPS certificate verification". `tests/test_ldap_tls_verify.py` handshakes with a real TLS
   endpoint and a throwaway CA (which needs SKI/AKI: Python 3.13 verifies X.509 strictly).
4. **User create flow:** add disabled (514) → set password → enable (512) → set `c` → set `msNPAllowDialin` (separate modifies).
5. **`Connection(raise_exceptions=True)`:** LDAP errors throw; wrap in `_modify()` with step names.
6. **`proxyAddresses` holds more than email.** Only `smtp:`/`SMTP:` entries are Warden's — every
   other prefix (`x500`, `SIP`, `SPO`, `EUM`, migration tools) is system-owned and must be preserved
   by heal and never reported as drift. `is_preserved_proxy_address` is "not smtp", deliberately not
   an allowlist: an allowlist made each unseen prefix a false positive that a heal would then strip.
7. **Graph: a 404 on a write is a failure, and only safe requests are repeated.** Every Graph call
   goes through `GraphHttp.send` (`app/azure/graph_http.py`): one long-lived connection per client,
   429 retried for any method honouring `Retry-After`, 502/503/504 and timeouts retried only for
   GET/PUT/PATCH/DELETE or a POST declared `idempotent=True` (`assignLicense` is; `sendMail` and
   `restore` are not), a connection that never opened retried for anything. `_request` used to
   return `{}` on *any* 404, so a restore/enable/licence write to a vanished object was reported
   as RESTORED/ENABLED/ASSIGNED; now only a GET's 404 means "not found" and a write raises
   `GraphNotFound`. A timed-out `sendMail` returns `SendResult(uncertain=True)` worded "may have
   been delivered — check Sent Items", because re-sending blind mails the student twice.
   Tested against `httpx.MockTransport` in `tests/test_graph_directory.py` and
   `tests/test_mail_sender_http.py`.
8. **Entra protects directory-role holders.** No application permission lets you delete, disable, or
   enable an account holding a directory role — Graph answers `Authorization_RequestDenied`
   regardless of consent. Cloud remediation looks the roles up and names them in the failed row
   (`_explain_graph_failure`); a batch where *every* row fails that way is a missing grant instead.

## Infrastructure

| Item | Value |
|------|-------|
| Domain | `mvsu.edu` |
| Base DN | `DC=mvsu,DC=edu` |
| DCs | `MVSU-DC6` (10.0.0.6), `mvsu-dc9` (10.0.0.9), `MVSU-DC3` (10.0.1.3) |
| Service account | `AD_BIND_USER` in `.env` (Global Domain Account) |
| Sync host account | `AD_SYNC_USER` in `.env`, optional — falls back to `AD_BIND_*`. Needs to be a **local administrator on MVSU-AZURE**: several ADSync cmdlets (run history, connector space, run profiles, sync cycles, schema refresh) go through a local named pipe that refuses an unelevated caller, and a WinRM session is elevated only when the connecting account is one. Kept separate so the LDAP bind account is not promoted to get it |
| AD sync host | **MVSU-AZURE** (`execution: winrm` from other machines) |
| App server | **MVSU-WARDEN**, installed at `C:\Warden`, run as a WinSW service. This is the machine that makes the WinRM hop to MVSU-AZURE, so **its** clock is the one Kerberos compares against the sync host's — see the `0x80090324` entry in [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) |
| Dev machine | `AN1-IT-TECH` — LDAP import works; sync via WinRM to MVSU-AZURE |
| Web UI | `https://warden.mvsu.edu` in production (`server.host: 10.0.0.10`, `server.port: 8081`). A fresh clone's default is loopback; `server.port` is one of the host-specific keys, and **8080 on MVSU-WARDEN belongs to something else** |

## Commands

```bash
# Windows (the usual dev box)
cd C:/Users/admin/Projects/warden
source .venv/Scripts/activate

# Linux / macOS (CI, containers, remote sessions)
cd ~/warden && source .venv/bin/activate

python -m app.main                    # start server (replaces stale instance)
python -m app.main stop               # stop server
python -m app.main status             # check server
pytest -q                             # unit tests (also runs in CI on every push)
python -m pyflakes app/ scripts/      # lint (Python) — CI keeps both clean
npm run lint:js                       # lint (browser JS) — ESLint, correctness only
PYTHONPATH=. python scripts/build_themes.py     # regenerate themes/boot.js + manifest.json after a palette edit
PYTHONPATH=. python scripts/build_themes.py --check    # CI: fail if either is stale
PYTHONPATH=. python scripts/derive_palette.py          # rewrite the derived palettes from their seeds
PYTHONPATH=. python scripts/derive_palette.py --audit  # contrast + colour-distance table for all eight
PYTHONPATH=. python scripts/retry_import.py   # CLI batch import
PYTHONPATH=. python scripts/export_agent_transcripts.py   # Agent-mode chat → .specstory/history
PYTHONPATH=. python scripts/seed_test_data.py          # synthetic collision-heavy CSVs for a test forest
PYTHONPATH=. python scripts/check_graph_permissions.py [upn]   # decode Graph token roles, probe phoneMethods
python scripts/check_banner_db.py [banner-id] [email]   # Banner Oracle preflight: grants + dry-run, no writes (no PYTHONPATH needed)
PYTHONPATH=. python scripts/read_entra_audit.py --hours 4 --target UPN --verbose   # Entra audit triage
```

Port conflicts: startup auto-stops a prior Warden instance when `server.auto_stop_existing: true` (default). Otherwise use `python -m app.main stop` or change `server.port` in `config.yaml`.

## API quick reference

- `GET /api/livez` (anonymous liveness), `GET /api/health`, `GET /api/health/dependencies`, `/api/config`
- `GET /auth/login`, `/auth/callback`, `/auth/logout`; `GET /api/auth/me`, `GET /api/auth/roles`, `POST /api/auth/sessions/revoke-all`
- `GET /api/config/settings`, `PUT /api/config/settings` (operator-editable `config.yaml` fields from Settings UI)
- `GET /api/ad/test-connection`, `/api/ad/discover`
- `GET /api/ad/sync/status`, `POST /api/ad/sync?policy_type=delta|initial`
- `POST /api/ad/audit` (full AD scan; `?refresh=true` bypasses cache), `POST /api/ad/compare`, `POST /api/ad/remediate` (on-prem move/disable)
- `GET /api/ad/users/directory` (browsable/filterable AD grid; reuses the shared TTL scan cache; `user.browse`)
- `GET /api/ad/users/directory/export` (the filtered directory as CSV — every match, not a page; `user.export`, Operator and above, separate from `user.browse`. Reads the cached scan and never refreshes, so the file matches the grid. Columns mirror the grid's, plus the DN)
- `POST /api/ad/users/bulk-heal-proxies` (proxy heal across a directory selection; one `user_heal` job, `user_editor.bulk_max` cap)
- `POST /api/ad/users/enable-cloud` (set `accountEnabled: true` on Entra accounts; `entra.enable`; refuses accounts synced from on-prem, since AD Connect would revert it. Distinct from RESTORE, which is recycle-bin only)
- `POST /api/ad/users/enable` (re-enable AD accounts and optionally move them to a chosen OU; `user.enable`; clears the ACCOUNTDISABLE bit rather than writing 512, so other userAccountControl flags survive. Writes an `ad_enable` job)
- `POST /api/ad/users/delete` (delete AD user objects; `ad.delete` + `remediation.allow_account_delete` + typed `DELETE`; offered from the Directory selection bar, the Duplicate IDs tab, the import duplicate picker, and the Jobs report grid on `ad_audit`/`ad_compare`/`ad_remediate` reports. Writes an `ad_delete` job, exported in the remediation CSV shape)
- `POST /api/ad/users/reset-password` (set one on-prem account's password; `user.password_reset` +
  typed `RESET` + `user_editor.allow_password_reset`. `mode: formula` rebuilds
  `{ID}@{FInitial}{LInitial}` server-side from the account's own attributes; `mode: custom` takes a
  typed one. Needs LDAPS. No password is returned, logged, or written to the `user_password_reset`
  job — the row records the mode and whether `pwdLastSet` forced a change)
- `POST /api/notifications/sso-document` (email the student SSO handout on demand — one account or a
  selection; `notification.send` + typed `SEND` + `notifications.sso_document.enabled` for a live
  send. `address_mode` is `campus` / `personal` / `custom`; a dry run resolves addresses and sends
  nothing. Writes an `sso_dispatch` job with the PDFs attached)
- `POST /api/ad/name-lookup` (paste name list → read-only found/not-found/ambiguous triage; reuses fresh AD scan cache, else targeted LDAP; `user.lookup_batch`)
- `POST /api/ad/audit/cloud` (full **cloud-only** Entra hygiene scan; `?refresh=true` bypasses Graph cache)
- `POST /api/ad/remediate/cloud` (Entra **soft-delete** selected cloud audit rows; live runs in background)
- `GET /api/ad/remediate/cloud/status` (optional — UI usually polls `GET /api/jobs/{id}?include_rows=false`)
- `POST /api/ad/audit/cloud-alias` (stale onmicrosoft tenant scan), `POST /api/ad/remediate/cloud-alias` (batch EXO fix)
- `GET /api/licensing/skus` (tenant subscriptions with seats left), `POST /api/licensing/roster/preview` (multipart roster or pasted IDs + `?sku=`; resolves campus IDs to accounts, read-only), `POST /api/licensing/assign` (`license.manage` + typed `ASSIGN`). Bulk licensing from a roster — see [docs/BULK-LICENSING.md](docs/BULK-LICENSING.md)
- `POST /api/ad/sync/health` (tenant-wide sync error scan — Entra's `onPremisesProvisioningErrors` plus AD Connect's scheduler, connector runs, unconfirmed exports and event log; `sync.view`, read-only, `?refresh=true` bypasses the Graph cache), `GET /api/ad/sync/heal-actions` (what each repair runs; `sync.view`), `POST /api/ad/sync/heal` (apply one whitelisted repair; `sync.heal` + typed `HEAL`). See [docs/SYNC-HEALTH.md](docs/SYNC-HEALTH.md)
- `GET /api/ad/users/detail?dn=` or `?cloud_id=` for cloud-only users
- `GET /api/ad/users/directory?ids=` — narrow the browse grid to a pasted list of campus IDs (matched via `id_digits`, so either ID spelling works); the response's `unmatched_ids` names the ones with no account. Same param on the export
- `POST /api/ad/users/fill-ucid` — read each account's UCID from Banner and write `extensionAttribute9` where AD has none (`user.update` + `write.execute`; a differing value is reported `CONFLICT` and never overwritten). Needs the direct Banner connection; source table configurable via `BANNER_DB_UCID_*`
- `GET /api/ad/users/search`, `GET /api/ad/users/detail`, `PUT /api/ad/users/edit`, `POST /api/ad/users/heal-proxies`, `POST /api/ad/users/rename`, `POST /api/ad/users/cloud-check`, `POST /api/ad/users/link-sync-anchor` (hard-match an unlinked Entra user to its AD object by writing `onPremisesImmutableId`; `entra.link`, admin-only, refuses accounts Entra already syncs), `POST /api/ad/users/diagnose-sync` (read-only connector-space query on the sync host — staging mode, OU scope, `cloudFiltered`, unjoined objects, export errors; `sync.view`),  `POST /api/ad/users/fix-cloud-alias`, `GET /api/ad/users/auth-phone`, `POST /api/ad/users/auth-phone`, `POST /api/ad/users/remove-deleted-object`
- `POST /api/ad/users/migrate-student-pilot/batch` (move a Directory selection to `@students.mvsu.edu` as one `user_pilot_migration` job; `user.update` + typed `MIGRATE`; `require_notice` (default true) skips students never sent the notice; cap `student_identity_pilot.migration_bulk_max`, default 250), `POST /api/notifications/pilot-migration-notice` (email each selected student their future address and username at their current mailbox; `notification.send` + typed `SEND` + `notifications.pilot_migration_notice.enabled` for a live send; writes a `pilot_migration_notice` job). A **sent** notice reserves the address in `data/audit/pilot-identity-reservations.json`; migration (single, batch or import MIGRATE) assigns exactly that address or reports `CONFLICT`, and import allocation skips addresses promised to someone else
- `GET /api/ad/users/create-template`, `POST /api/ad/users/plan-create`, `POST /api/ad/users/create` (manual single-user create)
- `POST /api/preview` (multipart CSV + query params incl. `batch_mode=strict|mixed`; mixed uploads rejected with `400 MIXED_BATCH` unless `import.allow_mixed_batch`)
- `POST /api/import` (JSON with `planned_rows`, `dry_run`, optional `run_adsync`; `background: true` — what the UI sends — returns the running job at once and runs rows, Banner, sync and licensing in a server thread; the browser follows it with `followImportJob` in `api.js`)
- `GET /api/jobs` (`limit` up to 5000, `offset`, server-side `run_type` / `mode` / `q` / `exclude_run_types` filters; `matched` is the filtered count, `total` every retained job — the Jobs list pages 100 at a time with Load more rather than downloading the index), `GET /api/jobs/stats` (counts by type, FAILED, running ids, last 24h/7d), `GET /api/jobs/export` (job-index CSV; `run_type`/`mode`/`q` filters)
- **A job id is never a path.** Every id Warden issues is a lowercase uuid4, and `AuditLogger` accepts nothing else (`is_job_id`; path helpers raise `InvalidJobId`, loaders return None → 404). A loaded JSON must also name itself (`job_id` inside == requested). On Windows `%5C` decodes to `\`, so `..\..\x` used to read any JSON on the host at Reader tier. `report/student_sso_zip` additionally needs `artifact.download` — it is every SSO packet of the job at once. Covered by `tests/test_job_id_paths.py`.
- `GET /api/jobs/{job_id}`, `GET /api/jobs/{job_id}/rows`, `GET /api/jobs/{job_id}/export`, `GET /api/jobs/{job_id}/report/{type}`, `DELETE /api/jobs/{job_id}` (409 while running; only removes that job's files under `data/audit/`)
- `POST /api/jobs/{job_id}/assign-licenses` — assign M365 licenses for CREATED rows in a past live import job. `background: true` (what `assignJobLicenses` in `api.js` sends) marks `job.licensing.status` `running` plus `PROGRESS_STATUS`/`PROGRESS_PHASE: licensing` on the summary, returns at once, and assigns in a server thread; a second request while it runs attaches instead of starting another pass. The startup sweep closes a cut-off pass as `LICENSING_INTERRUPTED` without touching the import's own result. The client retry loop (`assignJobLicensesUntilComplete`) stops after `maxStalledAttempts` (20) failed passes that freed no pending account
- `GET /api/banner/student-email/status` (`server.view`), `POST /api/banner/student-email`, `POST /api/banner/student-email/batch` — post a student's institutional email into Banner `GOREMAL`, keyed on the Banner ID (`user.update`; `write.execute` to leave dry-run; batch is confirm-gated, 500 rows). Writes over a direct Oracle connection when `BANNER_DB_*` is set in `.env`, else the legacy ORDS client. Posted from the account card's Mail tab (one student), the Directory selection bar (a batch), the Jobs report of any live identity job, or automatically at the end of a live import (`post_banner` on `POST /api/import`, defaulting to `banner.auto_post_after_import`; never on a dry run) (import, create, edit, rename, migration; postable rows come from `GET /api/jobs/{job_id}/banner-candidates`, not from a status check in the browser); each arms its live button only behind a matching dry-run. See [docs/BANNER-DIRECT-DB.md](docs/BANNER-DIRECT-DB.md)

## Development workflow

Track work in **GitHub issues**; ship changes via **pull requests** into `master`
(or into `master`). See
[docs/GITHUB-WORKFLOW.md](docs/GITHUB-WORKFLOW.md).

- Open an issue for bugs, features, and ops tasks (templates in `.github/ISSUE_TEMPLATE/`)
- Branch `feature/<name>` → PR with `Fixes #N` and a short test plan
- Design docs stay in `docs/design/*.md`; link `Tracked in #N` once the issue exists
- Seed backlog: `PYTHONPATH=. python scripts/create_github_issues.py --sync-labels` (requires `gh auth login`)

## Security model (read before adding endpoints)

Authorization is centralized in `app/security/`. There are no `if user.is_admin`
checks in route handlers.

- **Every new endpoint must be added to `ROUTE_PERMISSIONS`** in
  `app/security/permissions.py`. A path with no classification is denied — the
  request never reaches the handler, and
  `tests/test_security_authz.py::test_every_registered_route_is_classified` fails.
- Enforcement happens in `SecurityMiddleware` (raw ASGI, so the operator context
  variable is visible to endpoints and services).
- Destructive routes also need an entry in `DESTRUCTIVE_ROUTES` and a typed
  confirmation from the UI (`confirmHighImpact()` in `app/static/js/ui.js`).
- Sign-in is off by default (`security.auth.enabled: false`); requests then run
  as a full-rights local development operator. Never run off-site that way.
- `AuditLogger.create_job()` attributes jobs automatically from request context —
  do not thread operator identity through service signatures.
- Startup refuses a non-loopback `server.host` unless explicitly acknowledged.

See [docs/OFFSITE-DEPLOYMENT.md](docs/OFFSITE-DEPLOYMENT.md) for the design and
[docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md) for the rollout checklist.

## Configuration policy

`config.yaml` is **install configuration**, not per-operator. Commit it (private
repo) so application settings follow every clone; only `.env` stays local per
host. Host-specific keys when the Tailscale name or port differs:
`server.port`, `security.auth.redirect_url`, `security.web.trusted_hosts`.

**A host's own values go in `config.local.yaml`, not in `config.yaml`.** It is
gitignored and deep-merged over `config.yaml` by `load_yaml_config` (mappings key
by key, lists and scalars replace), so `git pull` never collides with it — edits
made in place in the tracked file stopped every pull that touched it. The
Settings UI **only ever writes `config.local.yaml`** (`save_editable_updates`): a
changed key is set there, a key set back to the committed value is removed from
it, and the tracked file is never touched — writing keys the host did not already
override into `config.yaml` kept dirtying it on the server. `scripts/split_local_config.py [--apply]` moves an existing host's
in-place edits out. Tests: `tests/test_config_local.py`.

## When editing code

- **Minimal diffs** — match existing style (FastAPI, ldap3, dataclasses).
- **Classify new routes** in `app/security/permissions.py` (see above).
- **Reload config** on each request (`ImportService.reload_config()`), don't cache stale `config.yaml`.
- **Never commit** `.env` or audit files with real user data.
- **Don't hide a gated button** — render it disabled with the gate named in its `title`
  (`applyAccountDeleteGate` in `app/static/js/ui.js`). An absent control looks like a broken build.
- **One gate painter.** `paintGate(button, reason, enabledTitle)` in `ui.js` owns the
  disabled/`opacity-50`/`cursor-not-allowed`/`title` body; the five `apply*Gate` helpers compute a
  reason and call it. Never write those four lines again — `cursor-not-allowed` must appear exactly
  once in `app/static/js/`, and `test_there_is_exactly_one_gate_painter` fails on a second copy.
- **Generated PowerShell: quote through `app/ad/powershell.py`, nothing else.** `ps_quote` /
  `ps_escape_single_quoted` double all five characters PowerShell treats as a single quote
  (`'` and U+2018–U+201B) — four private copies doubled only ASCII `'`, which let a Reader-tier
  `diagnose-sync` DN run code on MVSU-AZURE. Never put a request value in a double-quoted string or
  an `@" "@` here-string (they evaluate `$(...)`); build output lines as
  `Write-Output ('MARKER:' + 'value')`. GUIDs go through `normalize_guid`, executable paths through
  `safe_executable_path`. `tests/test_powershell_quoting.py` checks scripts against a model of the
  tokenizer, not against the helper.
- **`npm run lint:js` before you push browser code.** ESLint 9, flat config in
  `eslint.config.mjs`, in CI after pyflakes. It is scoped the way pyflakes is — correctness only,
  no style — so a finding is a defect, not a preference. Add a rule only if it fails on code that
  is *wrong*; `no-unmodified-loop-condition` was tried and rejected for firing on the
  `while (!maxAttempts || attempt < maxAttempts)` retry shape, and the config records why.
- **Tailwind is a vendored, scanned build** (`app/static/vendor/tailwind.css`, regenerated with
  `npm run build:css`). An arbitrary-value class that was not in the source when it was built —
  `min-h-[12rem]`, `max-w-[15rem]` — silently does nothing. Reuse a class already in the file, or
  write the rule in `styles.css`.
- **Don't paste** full job JSON in chat — read `data/audit/{job_id}-results.csv` or `.json` instead.
- Add tests in `tests/` for pure logic (names, host matching); AD tests need live LDAP.

## Status (as of 2026-07-27)

- **Import:** source CSV preview/import, reconcile mode, dry-run/live, audit, AD sync via WinRM, optional M365 license assign
- **A job outlives the request, the process and the proxy.** A live import used to run inside one
  HTTP request and save nothing until the end — a 3,000-row run outlasted nginx's 600 s, read as a
  failure while the thread kept writing to AD, and a restart left accounts in AD with no job at all.
  Now `execute_import` saves the job `running` before the first write and checkpoints every
  `CHECKPOINT_EVERY` rows; an error outside the rows marks it `failed` (`IMPORT_STOPPED`). At
  startup `close_interrupted_jobs` (in `main.py`) marks anything still `running` as `interrupted`
  (`JOB_INTERRUPTED`), keeping its finished rows — threads die with the process, so at that moment
  nothing can legitimately be running; `tests/conftest.py` stubs it so a suite run cannot close a
  live dev-server job. `POST /api/server/restart` and `/update` return 409 naming the running jobs
  unless `?force=true`; the rail's dialog lists them and sends `force` only when the operator
  confirmed knowing, and `Update-Warden.ps1` refuses the same way unless `-IgnoreRunningJobs`. Every
  read-modify-write of `_index.json` holds `_INDEX_LOCK` (a checkpointing thread and another
  operator's save used to lose an index entry), and retention never deletes a running job.
  Covered by `tests/test_job_durability.py`.
- **A staged import records its own sync.** The live import runs the AD Connect cycle from the
  browser so the Activity pane can show progress, and nothing wrote the result back — so
  `job.adsync` was `null` on **every** staged import, successful or not, and a report could not
  answer "did AD Connect run for this batch?" a week later, which is exactly when licences are
  found missing. `POST /api/jobs/{job_id}/adsync` takes a fixed set of scalars (not a passthrough:
  a job report field is a contract), nests the wait the way the server-side path does so a report
  reads one shape either way, and stamps `recorded_by: "client"` because a client-supplied field
  should not be indistinguishable from an observed one. Best-effort at the call site — the accounts
  exist by then, and a report field is not worth failing an import over.
- **Import licensing tells you why it did not license.** Three faults made "the import did not give
  staff a licence" unreadable, and all three are worth not reintroducing. (1) `assign_licenses_for_job`
  was the one exit from that method with no top-level `message`, so a run where every row failed
  reached the UI as a bare "License assignment failed" with the actual reason sitting in `results`.
  It now summarises the *distinct* row reasons. (2) `resolve_sku` (in `azure/licensing.py`) replaces
  the old "first tenant SKU whose part number contains FACULTY" — it matches the part number, then
  the name a licensing page shows (`SKU_FRIENDLY_NAMES`, shared with the roster path), then the
  audience, preferring a subscription **with seats left** and refusing to guess between two live
  candidates; the shipped default `sku_name` values (`Office A1 Faculty`) are not what Microsoft
  calls anything, so that last fallback is load-bearing. Every outcome now records
  `sku_part_number` / `sku_name` / `sku_matched_by`, because the job report is the only place an
  operator can check that the configured label resolved to the subscription they meant. (3) An
  **The usage location is confirmed before the licence is asked for.** `assign_license_for_user`
  wrote `usageLocation`, then attempted the assignment immediately and retried twice three seconds
  apart — so a directory that took longer than six seconds to propagate answered
  `Request_BadRequest: License assignment cannot be done for user with invalid usage location`,
  about a value Warden had set moments earlier. It now reads the value back before assigning (read
  first, sleep only between retries, so a consistent directory costs one Graph read rather than the
  interval on every row of a 500-row import) and backs off between assignment attempts. A refusal
  that still mentions the usage location names **what Entra actually holds**, whether the write was
  ever read back, and — when the account is `onPremisesSyncEnabled` — that AD Connect exports the
  on-prem `c` over any cloud value, because those two causes need opposite fixes. A failure to set
  the location is reported as itself rather than thrown: it needs `User.ReadWrite.All`, a separate
  grant from `LicenseAssignment.ReadWrite.All`, and the caller's blanket handler used to attribute
  it to the licence. Tunable via `licensing.usage_location_confirm_attempts` and
  `licensing.assign_attempts`.
  Entra-readiness **timeout no longer abandons the batch** — the accounts AD Connect has carried are
  licensed and the stragglers are named, since a second pass reads the rest as `ALREADY_ASSIGNED`.
  The client retries a partial run only while the pending count is still shrinking:
  `licensing.assign_max_attempts` is `0` (unbounded), so an account that never arrives would
  otherwise be waited on forever.
- **AD Audit:** on-prem hygiene scan, CSV compare, move/disable remediation, optional M365 sign-in (Graph)
- **Cloud audit:** full Entra scan for **cloud-only** accounts (stale sign-in, duplicates, disabled) plus recycle-bin **SOFT_DELETED** rows; Entra **soft-delete** / **restore** / **enable** via cloud remediation. Restore is recycle-bin only — a DISABLED account needs enable, not restore
- **Bulk licensing (`transform/license_roster.py`, `services/license_service.py`):** a department
  sends a spreadsheet of campus IDs and one license to give them. The **Licensing** workspace reads the
  ID column only (`extensionAttribute3`), in CSV, TSV or a bare pasted list, and previews before it
  writes: every ID resolves to `READY` / `ALREADY_ASSIGNED` / `NOT_FOUND` / `AMBIGUOUS` /
  `NO_CLOUD_USER`, and only the first two can be selected for a run. **Unusable lines are reported,
  not dropped** — a silently skipped line is a person who never gets a license and never appears in
  a report — and two accounts sharing an ID are never guessed between. The license is chosen from
  the tenant's own subscriptions by the name a licensing page uses (`Office 365 A3 for students use
  benefit`, not `ENTERPRISEPACKPLUS_STUUSEBNFT`), with seats shown, and a roster larger than the
  subscription raises `LICENSE_SEATS_SHORT` before the run rather than failures during it. The write
  delegates to `azure/licensing.assign_license_for_user`, the same one the import path uses.
  See [docs/BULK-LICENSING.md](docs/BULK-LICENSING.md).
- **Cloud alias audit:** batch stale `@mvsu.onmicrosoft.com` scan + EXO batch fix in AD Audit workspace
- **Sync health (`transform/sync_errors.py`, `services/sync_health_service.py`):** the tenant's
  "Sync errors detected" alert, turned into an answer. Entra counts **per-object** export failures
  (`onPremisesProvisioningErrors`); AD Connect knows **why the cycle ran the way it did** (scheduler,
  staging mode, connector run history, unconfirmed exports, the ADSync event log), and neither half
  can see the other. The scan reads both into one findings list, **connector-wide first** — that is
  the triage order, because while an import cannot run the account errors are a snapshot of the last
  cycle that did. Each row carries the reason in prose and the repairs that clear it; the AD Audit
  tray offers only the ones **every** selected row supports, so a mixed selection offers none rather
  than one that half-applies. Connector repairs are a **whitelist** (`HEAL_ACTION_SCRIPTS` in
  `ad/sync.py`) — an action id plus at most a connector and attribute name, never a command — and the
  account repair **delegates** to the user editor's proxy heal rather than reimplementing it. What is
  deliberately not automated: staging mode (clearing it on the wrong server of a pair exports a second
  copy of the directory), duplicate UPN (which of two people keeps it is not an attribute decision),
  and every "correct this value on-prem" error. A scan where only one source answered still reports,
  naming what it could not read (`SYNC_HOST_UNREADABLE` / `ENTRA_UNREADABLE`); a scan where neither
  did is refused, because an empty list would read as healthy. **The same rule applies per check,
  and learning that cost a shipped bug:** each section of the sync-host script used to catch its own
  failure and move on, so a run-history call the bind account could not make produced an empty list
  and a green "0 engine finding(s)" at an install whose every Export was ending
  `completed-export-errors`. Sections now record their errors as `CHECK_DID_NOT_RUN` findings, and
  every scan reports a `SYNC_HEALTH_COVERAGE` line (connectors, runs, events, users, groups,
  contacts read) so a zero can be checked rather than trusted. Two traps fixed alongside it, both
  worth remembering when touching PowerShell here: `Get-ADSyncConnectorStatistics` names the staged
  counts `ExportAdds`/`ExportUpdates`/`ExportDeletes` on 2.x and `PendingExportAdd`/… on older
  builds, and reading only the `Pending*` names casts a real backlog to `[int]$null = 0` (the
  per-account diagnostic had the same bug); and **generated PowerShell must stay ASCII** — an em-dash
  in a comment reaches a temp `.ps1`, which 5.1 reads as Windows-1252, where it ends in a curly quote
  that closes the enclosing string (`tests/test_powershell_encoding.py` now covers the generated
  scripts, and temp scripts are written with a BOM). The `reasonFiltered` outage of August 2026 and
  the repeating export errors of 10 August are both fixtures in `tests/test_sync_errors.py`.
  See [docs/SYNC-HEALTH.md](docs/SYNC-HEALTH.md).
- **The scheduled-task sync hop must never report a start it cannot prove.** With
  `adsync.winrm_scheduled_task: true` every sync call runs through
  `_winrm_invoke_script_via_scheduled_task`, and it had two faults that turned intermittent sync
  problems into invisible ones. It ended a failed run with `exit $exitCode` **inside the remote
  scriptblock** — which closes the runspace without raising anything in the calling process, so a
  refused cycle came back as returncode 0 with empty output and `_parse_sync_result` called it
  `started`; and it emitted `$stdout` only *after* that exit, so the run's own explanation was
  written to a temp file on the sync host and then deleted by the `finally`. A nonzero exit now
  **throws with the captured output attached**, and `_parse_sync_result` refuses an empty success
  outright: the script it parses always echoes `Started <policy> sync cycle.`, so silence is a lost
  hop, and naming a start that did not happen makes the import wait for a sync that is not coming
  and then licence accounts Entra has never seen. Completion is also read from the launcher's
  `exitcode.txt` rather than the task's `State` — `State` is `Ready` for a moment after
  `Start-ScheduledTask` returns and `Queued` when the scheduler is busy, and treating either as
  finished reaped the working directory out from under a run that had not started.
  "Already running" is now recognised on stdout as well as stderr, because the two hops report it
  differently and it is the same answer.
- **Licensing is its own workspace (`licensing.js`), not an AD Audit mode.** It was the seventh
  mode until 2026-08-13 and did not belong: every audit mode reads the directory and offers a
  repair on what it found, and this reads a spreadsheet somebody sent and *writes licences*. The
  give-away was in the markup — it was the one mode that did not use the scan toolbar, because it
  was not scanning. Source + results, **no inspector**, the two-pane shape Jobs uses: every verdict
  resolves to one prose `details` line meant to be read in the grid, and the thing a resolved row
  points at is a person, which is Users. It owns its selection over the shared `grid.js` — the same
  thing `jobs.js` and `directory.js` do. There is **no shared findings-panel abstraction** in this
  app and this deliberately did not invent one: `grid.js` is the shared layer, and each screen owns
  the selection and filters that mean something different on it. Licensing jobs opened from Jobs
  land here. Covered by `tests/test_licensing_browser.py`.
- **Settings UI:** operator-editable `config.yaml` fields
- **User editor:** lookup (LDAP + Graph fallback for cloud-only), edit, proxy heal, rename, manual create, cloud check, EXO alias fix (WinRM + cert auth on MVSU-AZURE). Directory bulk actions: heal, disable, **enable + restore to a chosen OU**, delete, **send SSO document**. The account card's Lifecycle tab carries the same per-account writes — disable, enable + restore OU, delete — so a person reached through Find or a deep link does not have to be found again in a grid to act on. See [docs/USER-EDITOR.md](docs/USER-EDITOR.md).
- **SSO document dispatch (`sso-dispatch.js`, `services/sso_dispatch_service.py`):** the
  login-instruction PDF, emailed **whenever it is asked for** rather than only at create time, and
  for **staff as well as students** — the document says "University ID" throughout and
  `extensionAttribute3` holds an employee ID exactly as it holds a student one, so eligibility is
  the four fields the document cannot be written without (campus ID, username, display name, campus
  email) and nothing about who the person is. A row missing one is `NOT_ELIGIBLE` *naming what it
  lacks*. The **automatic** create-time notice stays student-only for a different reason: the staff
  export has no personal-address column to send to. The artifact kind stays `student_sso_pdf` —
  it is the on-disk contract the download route and every existing job key on. One
  path, three screens — the account card, the Directory selection, a job report — sharing one
  confirmation, one typed `SEND`, and one `sso_dispatch` job. The service re-reads each DN from AD
  rather than trusting the calling screen's row, because a report records what an import *planned*.
  Addressing is `campus`, `custom` (typed), or `personal`. **`personal` reads Banner first** — the
  student's active `GOREMAL` rows in `banner.personal_email_codes` order (HOM1, then HOM2), one
  query per run, campus addresses skipped (`BannerOracleClient.fetch_personal_emails`) — and falls
  back to the import-recorded `FINAID` only when Banner has none or cannot be read
  (`BANNER_PERSONAL_EMAIL_UNREAD` on the job); `notification_source` names which. AD has no
  personal-address attribute. **A recorded personal address is used only for the campus ID it was recorded for.** The
  history lookup (`AuditLogger.find_personal_addresses`) is keyed by campus ID and reads only live
  `import` / `user_create` rows that wrote the account (`CREATED`/`UPDATED`/`LINKED`/`FILLED`/
  `MIGRATED`); a report row's own `finaid` is kept only when that row's ID equals the account's
  `extensionAttribute3` in AD now (`_vet_carried_address`). It used to match any row sharing a
  username, mail, UPN or DN — and a collided `NEEDS_REVIEW` row for a *new* John Smith carries the
  existing `john.smith@` beside the new person's FINAID, so the existing John Smith's handout went
  to a stranger. Covered at the end of `tests/test_sso_dispatch.py`. **The message body is the handout** (`sso_document_html` / `sso_document_text` in
  `notifications/message.py`), and **every account message Warden sends uses it** — the create-time
  notice included, since it was a 15px cover note pointing at an attachment nobody could read on a
  phone. `compose()` and `compose_sso_document()` are thin wrappers over one builder and differ in
  exactly two paragraphs: the notice says where it was sent and why (the SIS address is not one
  Warden can verify belongs to the student), and it promises a change-password prompt only when
  `import.force_password_change` actually wrote `pwdLastSet=0`. Password state is one value
  (`PASSWORD_NEW_FORCED` / `PASSWORD_NEW` / `PASSWORD_UNCHANGED`) rather than two booleans whose
  fourth combination is nonsense. Layout: single column, 600px cap, 17px base, tables and inline
  styles only,
  because a US Letter PDF fitted to a phone renders body copy at about 3.4pt. Dark mode is declared
  with `color-scheme` plus explicit `@media (prefers-color-scheme: dark)` rules — undeclared, iOS
  Mail invents an inversion that leaves the brand green muddy. The PDF rides along as the printable
  copy, and `attach_pdf: false` sends without one. The default wording promises no password (an
  existing account's is not knowable); `new_account` restores the create-time formula, whose worked
  example stays John Smith's — solving it for the recipient would put their real password in an
  inbox. Gated by `notifications.sso_document.enabled`,
  which deliberately does **not** fall back to `notifications.account_created.enabled` — the mailbox
  settings do. Dry runs write nothing and stay available while the switch is off. **The Graph
  `Mail.Send` grant for `helpdesk@mvsu.edu` is in place and this switch is on**; the automatic
  create-time notice (`notifications.account_created.enabled`) is still off, deliberately — it mails
  every student an import creates, which is a separate decision.
- **Activity pane:** docked in-flow at the bottom of `<main>` (always visible, collapsed when idle). Phased progress for audits, import (live + dry-run), Users/Directory writes, SSO dispatch, Jobs report actions, license assign. Use `runWithActivity` / `runJobActivity` in `ui.js`; reserve toasts for quick acks and errors. See [docs/design/SHELL-ACTIVITY-LAYOUT.md](docs/design/SHELL-ACTIVITY-LAYOUT.md).
- **Jobs workspace:** full history list + spreadsheet report grid (filter/sort/page, TSV copy, filtered CSV export, actions from selection); sidebar deep-links large jobs into Jobs; running-job badge with auto-poll; stats snapshot strip; job-index CSV export; two-job side-by-side compare; confirm-gated job delete; AD disable, AD enable (with a restore-OU picker), and AD delete straight from an audit report's selection; per-run-type column resize/reorder persistence (localStorage). See [docs/design/JOBS-DASHBOARD.md](docs/design/JOBS-DASHBOARD.md).
- **FILL action:** reconcile suggests `FILL` when an ID-matched account has empty mapped attributes
  (`FILLABLE_GAPS`) and `UPDATE` when values differ (`ATTRIBUTE_CONFLICT`). `ADClient.update_user(fill_only=True)`
  re-reads the account and writes only blanks; it returns the LDAP attributes written, recorded on the row as
  `attributes_written`. Both still default to SKIP. See [docs/design/FILL-EXISTING.md](docs/design/FILL-EXISTING.md).
- **System rail (`system-rail.js`):** the sidebar footer, outside the scroll region, present in
  every workspace. Holds the two controls that used to be buried one workspace apart — the shared
  snapshot (age, whether M365 is in it, Refresh) and the server (listener PID, Restart).
  **`refreshGlobalSnapshot()` is the only global AD + M365 re-fetch in the app**; it reports through
  the Activity pane, and screens re-read via `onSnapshotRefreshed(handler)` instead of triggering
  their own. If you add a screen that reads the snapshot, subscribe — do not add another refresh
  button. The AD Audit "Fresh pull" checkbox is the one legitimate exception: it also bypasses the
  Graph audit cache and the AD scan cache, which the rail does not own.
- **Consent dialog (`confirm-dialog.js`):** one `<dialog>` for every destructive action — a row
  manifest naming the accounts, an optional attribute diff, the typed phrase inline, and the dry run
  offered *inside* it. There are no `window.confirm` / `window.prompt` call sites left and
  `test_frontend_wiring.py` fails on a new one. `confirmAction` resolves to three values, not two:
  `CONFIRMED`, `DRY_RUN`, `CANCELLED` — branch on `!== CONFIRMED` so Escape and a dry run both land
  on the safe side. **`confirmations.suppress_for_admins`** (Settings → Confirmation dialogs) skips
  the dialog for accounts holding `settings.manage`, and both halves are required: the install
  switch *and* the permission, so an admin at an install that has not asked keeps the dialog and an
  operator at an install that has keeps it too. An unanswered `/api/auth/me` never suppresses —
  unlike every other gate in `ui.js`, "we never got an answer" is not "allowed" here. It is
  deliberately **not** a per-operator preference: preferences may only narrow (`preferences/store.py`),
  and this widens, so it stays in `config.yaml` under `settings.manage`. Suppression is UI-only —
  the typed-confirmation header (`DESTRUCTIVE_ROUTES`), the route permission and the `write.execute`
  dry-run gate are all untouched — and a skipped confirmation still raises a toast naming the action.
  Pass `suppressible: false` for a dialog the toggle must never skip; the two unsaved-changes guards
  in `user-editor.js` are the only ones, because confirming them destroys typed work with no job, no
  report and no undo.
- **Per-account inputs are cleared when the account changes.** The inspector's action controls — the
  SSO address and mode, the MFA phone, the restore OU, keep-stale-aliases — are *not* written from
  the record the way `[data-user-field]` is, so nothing used to put them back and they held the last
  person's answers. `resetAccountActionInputs()` in `user-editor.js` runs from `populateForm`;
  `resetSsoControls()` in `sso-dispatch.js` does the same for the Directory bulk bar (on
  `clearSelection`) and the Jobs action bar (on `openJob` / `closeJobDetail`). Anything read by
  `readSsoOptions` must also be named to `resetSsoControls` in the same module — `test_frontend_wiring.py`
  checks that id by id, because the failure that happened was a partial reset that left the address.
- **An expired session shows a banner; it never navigates.** `installFetchInterceptor` used to send
  the tab to `/auth/login` on any 401, so an unattended tab went through Microsoft sign-in after
  every idle timeout — and anything on that machine holding a stale password then failed there and
  counted towards the account's lockout. A signed-out *page load* is still redirected by the server.
- **A pilot migration keeps the student's licence, or does not run.** Before writing, each run
  checks that the pilot domain is verified (live refused otherwise — AD Connect would hand out
  `@…onmicrosoft.com` sign-ins) and reads every student's `licenseAssignmentStates` against every
  group's rule (`transform/pilot_license_guard.py`); a licence held through a dynamic group whose
  rule reads UPN/mail/proxyAddresses/onPremisesSamAccountName holds the row back as
  `LICENSE_AT_RISK`, and so does being unable to read it. The identity change is **one** LDAP modify
  (`update_user_attributes` takes a list for a multi-valued replace). `POST
  /api/jobs/{job_id}/verify-pilot-migration` (Jobs → **Verify in Entra**) compares Entra with the
  `licenses_before` snapshot: `VERIFIED` / `NOT_SYNCED_YET` / `LICENSE_MISSING`. It also records
  `alias_status` — EXO never regenerates the onmicrosoft alias on a rename, so the pre-migration one
  is **kept** everywhere (`is_pilot_legacy_cloud_alias`: cloud check `kept`, heal preserves, alias
  fix never removes) and the new one is added from the report with **Add missing aliases**
  (`POST /api/jobs/{job_id}/fix-pilot-aliases`, `cloud.remediate`, add-only, server-built plans). Rollout runbook in
  docs/design/STUDENTS-DOMAIN-PILOT.md. Tests: `tests/test_pilot_license_guard.py`.
- **One migration plan.** `transform/student_pilot_migration.build_migration_plan` is used by the Directory batch, the single migration and an Import MIGRATE row, so an account gets the same aliases whichever screen moved it (heal rules: every old `@mvsu.edu` address kept, stale cloud aliases dropped).
- **A refused AD bind is tried once.** `ADClient.connect()` used to retry a wrong password on every
  DC, host and port (twelve binds per request) and now stops at the first credential refusal and
  holds that password for 15 minutes (`BIND_REFUSED_COOLDOWN_SECONDS`).
- **Static assets are not versioned by hand.** There are no `?v=` query strings; `main.py` serves
  editable JS/CSS with `Cache-Control: no-cache` (ETag revalidation) and reserves `immutable` for
  `static/vendor/` and fonts. Do not reintroduce version literals.
- **Draggable pane dividers:** `resize.js` — one implementation, `makeSplitResizer`, driving the app
  sidebar (pixel width) and every one of the shell's grips — the sidebar is the only wiring left in
  `initResizers()`. One grip per split, vertical when the panes are side by side and horizontal when
  they stack; each orientation persists separately. Pass `invert: true` when the pane being sized
  sits *after* the grip, as an inspector does. There is no longer a second height-only resizer —
  Import's results panel is a shell pane now, so `makeResizer` and the `55vh` default are both gone.
  **Reset pane layout** (command palette) clears `warden.shell.*` and sidebar width keys via
  `resetShellLayout()` in `resize.js`. Inspector width is re-applied on `openInspector()`.
- **Workspace shell (`shell.js`):** the source → results → inspector frame, adopted by
  **all five workspaces**. The inspector is optional —
  Jobs takes source + results only, because the thing a report row opens is a person and that is the
  Users workspace. `initShell({name, containerId, sourceId, …})`
  wires a collapsible source pane, a results pane that takes the remaining width, and an inspector
  that is shown only while a row is selected; it returns a controller the workspace's own module
  drives. Sizes and the collapsed choice persist under `warden.shell.<name>.*`; whether the inspector
  is open deliberately does not — it mirrors the selection. Below 1024px the panes stack and the
  inspector becomes a right-hand drawer so the grid keeps its height. Call `initShell` *after*
  `initResizers()`: `makeSplitResizer`'s restore clears inline sizing and would expand a pane saved
  as collapsed. What opens the inspector differs by grid and should: Audit is a read-only grid, so a
  row click does it; Import's cells are all inputs, so a click would land in a field the operator is
  typing in, and a fixed lead-column arrow does it instead. Selecting a row for the inspector is
  never the same as checking its box — the checkboxes are what remediation acts on, and reading a
  finding must not stage it. Covered by `tests/test_shell_browser.py` (Playwright, opt-in).
- **Arbitrary Tailwind classes need the build.** `text-[11.5px]` and friends only exist in
  `vendor/tailwind.css` if they were in the source when `npm run build:css` last ran, and a class
  with no rule fails silently — the element keeps whatever it inherited. Prefer a value the build
  already has, or put the rule in `styles.css`. `test_frontend_wiring.py` fails on any bracket class
  the vendored build does not contain.
- **User inspector (`user-inspector.js`):** the account detail card as five tabs — Identity, Mail &
  proxies, Cloud, Authentication, Lifecycle — built from `data-ue-tab` attributes on the existing
  panels, the same progressive-enhancement pattern as `settings-console.js`. Call `renderUserTabs()`
  after `populateForm` toggles `.ue-onprem-only`: which tabs apply is a property of the account. The
  action bar sits **outside** the tabs and carries a live unsaved-change count, because the hazard tabs
  introduce is an edit going off screen, not an edit being discarded — switching tabs discards nothing.
- **Themes (`themes/boot.js`, `theme-manager.js`, `theme-editor.js`):** eight built-in palettes, each
  32 tokens in a dark and a light variant. `boot.js` is **generated** — run
  `PYTHONPATH=. python scripts/build_themes.py` after touching a palette, and never edit it — and it
  is the only place that applies a theme before first paint, which is why `index.html` carries no
  inline script and `script-src` is plain `'self'`. Editing a palette **forks** it into
  `localStorage["warden-theme-custom-v1"]`, storing only the tokens that differ; built-ins are never
  mutated. A palette that cannot be read is allowed but marked, and `?theme=reset` clears the store
  for the case where the undo button has itself become invisible. Adding a token means adding it to
  `TOKEN_KEYS`, to every palette, to the `:root` fallback in `styles.css`, and to `TOKEN_GROUPS` in
  `theme-editor.js` — tests fail on each of those separately, on purpose.
- **Quick search (`quick-search/`, Ctrl+K and Ctrl+Shift+P):** one dialog resolving every kind of
  result. **Ctrl+Shift+P** opens straight into people — the frequent lookup here is a person, which is
  why it is not VS Code's mapping — and **Ctrl+K** opens everything. A leading sigil narrows the
  search (`/` workspaces, `>` commands, `@` people) and Tab cycles them.
  **The palette knows nothing about what it can find.** `quick-search/registry.js` holds the
  providers, one per file under `quick-search/providers/`, and adding a kind of result is adding a
  file that calls `registerProvider` — `tests/test_quick_search_browser.py` registers one at runtime
  and asserts it appears, so that claim is checked rather than promised. `palette.js` is a shim that
  imports the three shipped providers and re-exports the component, for callers that still import it.
  Two rules a provider does not get to bend: **`run` clicks the control that owns the action**, never
  the handler behind it, so a destructive command still meets the consent dialog; and every entry
  shows its shortcut. People come from the snapshot via `/api/directory/find` (~5 ms), falling back to
  the live search only when there is no snapshot or the endpoint cannot be reached. `→` opens a row's
  actions (copy UPN / account / campus ID), `←` and Escape back out one level, and `#` searches job
  history. A provider may return `{items, note}` — the note is the footer line saying how old the
  snapshot behind the answers is — and an item may set `keepOpen` to widen its own result set, which
  is how "show N more in excluded OUs" works without a second control.
- **Value tags (`tags.js`):** the controlled vocabularies inside a grid — status, category, action,
  flag, user type — rendered as buttons that drive the table's own filter control. `tagHtml(value)`
  picks the tone; `wireTagFilters(tableEl, onPick)` binds one delegated listener per grid.
  **The tone map lives here and nowhere else** — it replaced `STATUS_COLORS` in `ui.js`, a second
  copy in `name-lookup.js` and `AUDIT_CATEGORY_COLORS`, which disagreed with each other. A tag never
  holds filter state of its own: it fills in the select or search box above the grid and re-runs the
  table's existing filter pass, so what is applied stays visible and clearable where it always was.
  Pass `filter: null` for a chip that is a label rather than a control.
- **Summary-strip badges filter too** (`.summary-badge-filter`) — a count of rows is a way into
  those rows. **Only where there is a set to open**, though: a key that describes the run rather
  than counting rows (`USERS_SCANNED`, `STALE_THRESHOLD_DAYS`) stays a static chip, and so does one
  whose rows the screen cannot reach. That is why the same `LICENSE_ASSIGNED` badge is static in
  Import and clickable in Jobs. The Import status select is built from the statuses `allRows`
  actually carry, not from the summary keys — the summary offered `USERS_SCANNED` as a status to
  filter by, and picking it emptied the grid.
- **`GET /jobs/{id}/rows?status=` also takes `field:VALUE`** (`filter_job_rows`), matching that one
  key exactly instead of status-or-category. Added for the M365 licence counts, which live on
  `license_status` as ASSIGNED / ALREADY_ASSIGNED / FAILED: a bare `ASSIGNED` reads the wrong key
  and a `q=ASSIGNED` search swallows ALREADY_ASSIGNED as a substring. The whole value goes in the
  visible Status/category box, so the filter stays legible and editable. Export honours it too.
- **Corner radii are three tokens.** `--radius-control` (buttons, inputs, icon buttons),
  `--radius-panel` (panels, popovers, menus) and `--radius-sm` / `--radius-xs` for inline chrome.
  Do not write a literal `border-radius` — the stylesheet had nine different values, several of them
  on nested elements, which is what read as clunky. Buttons are flat: one fill, one hairline border,
  no gradient and no drop shadow. They come six to a toolbar here; a call-to-action treatment on
  every one of them is noise.
- **Recent reports (`report-menu.js`):** the job history list, on the top bar. It was a sidebar
  section taking the whole remaining height in every workspace to show four entries, and duplicating
  the Jobs source pane wholesale. It renders through the same `renderJobHistory()`; `app.js` calls
  `markReportUnseen()` from `recordJob` so a run finishing behind a closed menu still shows. The
  Jobs workspace is still where a report is actually worked — the menu links through to it.
- **Action tray (`action-tray.js`):** the audit action bar. Actions are a **registry** passed from
  `app.js` (`createActionTray(...).setActions([...])`), not button ids in markup — sixteen ids became
  six entries, and a registry is readable by other features in a way markup is not. The tray mounts
  only while rows are selected and renders only the actions whose `modes` include the current audit
  mode. **Dry run is the tray's mode, and is never persisted** — every load starts in dry run, because
  "armed to write to AD" is not a preference worth remembering. `ui.js` owns *when* (selection, mode)
  via `setAuditTray`; `app.js` owns *what* (the handlers). Keep that seam.
- **Users workspace:** Directory (filterable grid, multi-select bulk heal/disable), Find, Paste list, Create.
  Deep links `?workspace=users&dn=…`; unsaved-edit guard. See [docs/design/USERS-DIRECTORY.md](docs/design/USERS-DIRECTORY.md).
- **Paste list (was Name lookup):** read-only AD triage (`run_type: name_lookup`); found/not-found/ambiguous with honest
  flags, clickable candidates on ambiguous rows, CSV export, copy-for-email. Now a **Users** mode, not its own
  workspace. See [docs/design/NAME-LOOKUP.md](docs/design/NAME-LOOKUP.md).
- **Non-person filter:** shared classifier (`app/transform/person_classify.py`) keeps service/integration accounts out of AD + cloud audit findings; `ad_audit.non_person` config (exclude or report mode, strict, allow/denylists) editable in Settings; summary `NON_PERSON_EXCLUDED` or `NON_PERSON` rows. See [docs/design/NON-PERSON-FILTER.md](docs/design/NON-PERSON-FILTER.md).
- **Mixed batch:** strict mode (default) rejects student+staff CSV mixes at preview (`400 MIXED_BATCH` with per-file breakdown); `import.allow_mixed_batch` (Settings) enables per-row routing by file format (own OU / email domain / `extensionAttribute1`), preview `batch_summary`, per-row type badges. Compare rejects mixed uploads. See [docs/design/MIXED-BATCH.md](docs/design/MIXED-BATCH.md).
- **`@students.mvsu.edu` pilot:** import toggle, paste list, allowlist, dual-role reconcile, staff ext2, MIGRATE on legacy duplicates, User editor migration panel ([design/STUDENTS-DOMAIN-PILOT.md](docs/design/STUDENTS-DOMAIN-PILOT.md))
- **Off-site access:** loopback bind guard, Tailscale Serve publishing, Entra OIDC sign-in, permission-based RBAC, CSRF and destructive confirmation, operator attribution on every job, WinSW service scripts, deployment verification. See [docs/OFFSITE-DEPLOYMENT.md](docs/OFFSITE-DEPLOYMENT.md), [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md), [docs/SETUP-GUIDE-SERVER-2025.md](docs/SETUP-GUIDE-SERVER-2025.md).
- **Test environment:** isolated AD forest guide + `scripts/seed_test_data.py` collision-heavy CSV generator. See [docs/TEST-ENVIRONMENT.md](docs/TEST-ENVIRONMENT.md).

## More docs

- [docs/USER-EDITOR.md](docs/USER-EDITOR.md) — user editor operator guide (implemented)
- [docs/FIELD-MAPPING.md](docs/FIELD-MAPPING.md) — detailed CSV column reference
- [docs/UI-ACTIVITY-PANE.md](docs/UI-ACTIVITY-PANE.md) — unified Activity pane (progress + messages) across workspaces
- [docs/design/JOBS-DASHBOARD.md](docs/design/JOBS-DASHBOARD.md) — **implemented** Jobs workspace, Phases 1–5 (spreadsheet reports, actions, polish, compare/delete/export extras)
- [docs/design/NAME-LOOKUP.md](docs/design/NAME-LOOKUP.md) — **implemented** paste-name-list AD account check (Name lookup workspace)
- [docs/design/CLOUD-ALIAS-AUDIT.md](docs/design/CLOUD-ALIAS-AUDIT.md) — **implemented** design doc for batch onmicrosoft-alias audit (see AD Audit workspace)
- [docs/design/USER-CREATE.md](docs/design/USER-CREATE.md) — **implemented** design doc for manual user create (see Users workspace)
- [docs/design/NON-PERSON-FILTER.md](docs/design/NON-PERSON-FILTER.md) — **implemented** smart filter for service / non-person accounts in AD and cloud audits (`ad_audit.non_person`)
- [docs/design/MIXED-BATCH.md](docs/design/MIXED-BATCH.md) — **implemented** mixed student/staff CSV batch handling (strict reject by default, `import.allow_mixed_batch` per-row routing)
- [docs/design/STUDENTS-DOMAIN-PILOT.md](docs/design/STUDENTS-DOMAIN-PILOT.md) — **implemented** `@students.mvsu.edu` identity pilot (paste list, MIGRATE, dual-role, User editor migration)
- [docs/GITHUB-WORKFLOW.md](docs/GITHUB-WORKFLOW.md) — issues, PRs, labels, backlog seed script
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — errors and fixes
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — MVSU-AZURE production, EXO certificate auth
- [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md) — off-site rollout beside a live install
- [docs/SETUP-GUIDE-SERVER-2025.md](docs/SETUP-GUIDE-SERVER-2025.md) — clean Server 2025 pilot (console mode)
- [docs/TEST-ENVIRONMENT.md](docs/TEST-ENVIRONMENT.md) — isolated test forest + seed generator
- [docs/OFFSITE-DEPLOYMENT.md](docs/OFFSITE-DEPLOYMENT.md) — Tailscale Serve, Entra sign-in, RBAC design
- [README.md](README.md) — operator setup
