# Warden

Cross-platform web console for **Active Directory account maintenance** at MVSU — roster import, directory hygiene audits, on-prem and cloud remediation, and single-user lifecycle editing across on-premises AD and Entra ID (hybrid with Azure AD Connect).

Warden started as a one-way CSV importer and now covers the full account lifecycle: create, reconcile, audit, remediate, rename, license, and sync.

**Documentation**

| Doc | Audience |
|-----|----------|
| [AGENTS.md](AGENTS.md) | AI agents — start here in a new chat |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Outstanding / unimplemented work |
| [docs/USER-EDITOR.md](docs/USER-EDITOR.md) | Directory browse, single-user edit, proxy heal, cloud alias fix |
| [docs/SYNC-HEALTH.md](docs/SYNC-HEALTH.md) | Sync error scan, per-error reasons, and the repairs that clear them |
| [docs/BULK-LICENSING.md](docs/BULK-LICENSING.md) | Assign one M365 license to a roster of campus IDs |
| [docs/FIELD-MAPPING.md](docs/FIELD-MAPPING.md) | Source CSV → AD column rules |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common errors and fixes |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | MVSU-AZURE production, EXO certificate auth |
| [docs/OFFSITE-DEPLOYMENT.md](docs/OFFSITE-DEPLOYMENT.md) | Secure off-site access: Tailscale Serve, Entra sign-in, RBAC, and the WinSW service |
| [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md) | Step-by-step off-site rollout beside a live install |
| [docs/SETUP-GUIDE-SERVER-2025.md](docs/SETUP-GUIDE-SERVER-2025.md) | Clean build on Windows Server 2025 in console mode (pilot host) |
| [docs/TEST-ENVIRONMENT.md](docs/TEST-ENVIRONMENT.md) | Isolated test AD forest and cloud tenant, with a collision-heavy seed generator |
| [docs/GITHUB-WORKFLOW.md](docs/GITHUB-WORKFLOW.md) | Issues, PRs, labels, backlog seed script |

## Features

### Import

- Upload source CSV (student or staff `emails.csv` format)
- Preview with reconcile mode (CREATE / SKIP / explicit FILL / UPDATE / LINK choices)
- **Repair accounts created by hand in ADUC** — `FILL` writes only the attributes that are
  empty in AD (e.g. a forgotten UCID) and never overwrites; bulk-set every reviewable row at once
- Dry-run and live import; optional delta sync after import
- Password `{ID}@{FInitial}{LInitial}` generated server-side only

### AD Audit

- Read-only on-prem hygiene scan (duplicate IDs/mail, stale accounts, OU inventory)
- **Full cloud audit** — cloud-only Entra accounts (stale sign-in, duplicates, disabled)
- Source CSV vs AD compare
- On-prem remediation dry-run / live (move to process OU, disable → DISABLED OU)
- **Cloud remediation** — Entra soft-delete for selected cloud audit rows (recycle bin ~30 days),
  restore from the recycle bin, and **enable** accounts that are disabled rather than deleted
- **Cloud alias audit** — batch stale `@mvsu.onmicrosoft.com` scan + EXO batch fix
- Optional M365 sign-in enrichment (Graph)

### Bulk licensing

- **Upload a roster of campus IDs** (CSV, TSV, or a pasted column) and assign one license
  chosen from the tenant's own subscriptions — by the name the licensing page uses, with
  seats left shown beside it
- **Preview first** — every ID resolves to an account and a verdict: ready, already
  licensed, not in AD, not yet in Entra, or shared by two accounts (never guessed between)
- Unusable and duplicate roster lines are reported rather than dropped
- Dry run, typed confirmation, one job per run, CSV export to send back to whoever asked

### Sync health

- **Every sync error in one list** — Entra's own per-object provisioning errors
  (the ones the "Sync errors detected" alert counts) alongside AD Connect's engine
  state: staging mode, scheduler, connector run history, unconfirmed exports, and
  the ADSync event log. Connector-wide findings first, because account errors are
  downstream of them
- **A reason, not a code** — each finding explains why it stops the sync, what it
  looks like from the outside, and what clears it
- **Repairs from the findings** — refresh a connector schema (naming the attribute
  read out of the event log), restart the sync service, re-enable the scheduler,
  flush unconfirmed exports, run a full cycle, or heal proxy addresses on-prem.
  Dry run first, typed confirmation for a live run, one job per repair
- Read-only scan; anything Warden will not automate is reported with the manual steps

### User editor

- **Directory** — browse and filter every AD account (status, type, OU, stale sign-in, missing
  mail/ID) in a sortable grid; click a row to open it. Partial IDs match here, unlike search
- Find user by ID, SAM, mail/UPN, display name (LDAP; Graph fallback for cloud-only)
- **Paste list** — the former Name lookup workspace, now a Users mode; ambiguous rows have a
  clickable candidate picker
- **Bulk actions** from a directory selection — proxy heal and disable, dry-run then typed
  confirmation, one job per batch
- Deep links (`?workspace=users&dn=…`) with **Copy link**, a recently-viewed strip, and a prompt
  before typed edits would be discarded
- **Create user** — manual single-account create with same rules as source import
- Edit attributes with dry-run / live
- On-prem proxy heal (preserves `x500`/`sip`; MOERA checked cloud-side)
- Guided rename (identity + CN + proxy heal)
- **Reset password** — the standard `{ID}@{FInitial}{LInitial}` rebuilt from the account, or a
  typed one, or a generated 12-character password built to be read down a phone line; optional
  change-at-next-sign-in. LDAPS only, typed confirmation, and no password is ever returned by the
  server or written to the job
- **Cloud check** — Entra alias drift vs on-prem
- **Fix cloud alias** — stale `@mvsu.onmicrosoft.com` via Exchange Online (Canvas routing)
- Deleted Entra object purge (opt-in, confirmed)

### Jobs

- Full retained job history with filters and a stats snapshot (totals, FAILED, last 7 days, running)
- Spreadsheet-style report grid (sort, filter, page, select, copy TSV, export filtered CSV)
- Column resize + drag-reorder, remembered per job type
- Actions from selection (cloud soft-delete, alias fix, AD disable, assign licenses)
- Running jobs show a badge and auto-refresh until they finish
- Compare two jobs side-by-side (summary diff)
- Export the job list itself as CSV; delete a job report after typed confirmation
- Sidebar history opens large jobs directly in the Jobs workspace

### Settings

- Edit `config.yaml` fields from the UI (OUs, domains, audit thresholds, etc.)

## Requirements

- Python 3.11+
- Network access to domain controllers (LDAPS recommended)
- Service account with rights to create users in target OUs and set passwords
- Optional: Azure app registration for Graph (audit sign-in, user editor cloud check)
- Optional: EXO app-only certificate on MVSU-AZURE for unattended cloud alias fix

## Setup

```bash
cd warden
python -m venv .venv
source .venv/Scripts/activate   # Windows Git Bash
pip install -r requirements.txt
cp .env.example .env
```

The UI's CSS is committed at `app/static/vendor/tailwind.css`, so **running Warden needs
no Node**. Only rebuild it if you change markup or add Tailwind classes:

```bash
npm install          # once
npm run build:css    # regenerates app/static/vendor/tailwind.css
```

Edit `.env`:

```env
AD_BIND_USER=svc-warden@mvsu.edu
AD_BIND_PASSWORD=your-password

# Optional — cloud check, audit M365 sign-in, cloud audit, cloud delete remediation, licensing
AZURE_TENANT_ID=
AZURE_CLIENT_ID=
AZURE_CLIENT_SECRET=
```

`config.yaml` is tracked in git (install configuration, no secrets). Clone and
pull carry it machine to machine; copy `.env` separately on each host. Adjust
`server.port`, `security.auth.redirect_url`, and `security.web.trusted_hosts`
only when the Tailscale hostname or listener port differs.

Edit `config.yaml` — DC list, `ous.student` / `ous.staff`, `user_editor.exo` for cloud alias fix.
Start from [`config.example.yaml`](config.example.yaml) for a fresh install; it documents every
section including the `security` block.

## Run

```bash
python -m app.main          # start (auto-stops a previous instance on the same port)
python -m app.main stop     # stop cleanly
python -m app.main status    # check if running
```

Open http://127.0.0.1:8080

## API (summary)

| Area | Endpoints |
|------|-----------|
| Health / config | `GET /api/livez` (anonymous), `GET /api/health`, `/api/health/dependencies`, `/api/config`, `GET/PUT /api/config/settings` |
| Sign-in | `GET /auth/login`, `/auth/callback`, `/auth/logout`, `GET /api/auth/me`, `GET /api/auth/roles` |
| Import | `POST /api/preview`, `POST /api/import`, `POST /api/jobs/{id}/assign-licenses` |
| AD audit | `POST /api/ad/audit`, `/api/ad/compare`, `/api/ad/remediate` |
| Cloud audit | `POST /api/ad/audit/cloud`, `POST /api/ad/remediate/cloud` |
| Cloud alias | `POST /api/ad/audit/cloud-alias`, `POST /api/ad/remediate/cloud-alias` |
| AD sync | `GET /api/ad/sync/status`, `POST /api/ad/sync` |
| User editor | `GET /api/ad/users/directory`, `/search`, `/detail`, `/create-template`; `POST /plan-create`, `/create`, `/heal-proxies`, `/rename`, `/cloud-check`, `/fix-cloud-alias`, `/remove-deleted-object`; `PUT /edit` |
| Users bulk | `POST /api/ad/users/bulk-heal-proxies`, `POST /api/ad/name-lookup` |
| Jobs | `GET /api/jobs`, `/stats`, `/export`, `/{id}`, `/{id}/rows`, `/{id}/export`, `/{id}/report/{type}`; `DELETE /api/jobs/{id}` |

Full list in [AGENTS.md](AGENTS.md).

Audit CSV/JSON per job in `data/audit/`.

## Azure AD Connect sync

Sync runs on **MVSU-AZURE**. From other machines, use WinRM:

```yaml
adsync:
  execution: winrm
  winrm_host: MVSU-AZURE.mvsu.edu
  require_local_host: false
```

Uses `AD_BIND_USER` / `AD_BIND_PASSWORD` from `.env`. Off-domain clients:

```powershell
Set-Item WSMan:\localhost\Client\TrustedHosts -Value 'MVSU-AZURE.mvsu.edu' -Concatenate -Force
```

Details: [DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Domain Controllers

- `MVSU-DC6.mvsu.edu` (`10.0.0.6`)
- `mvsu-dc9.mvsu.edu` (`10.0.0.9`)
- `MVSU-DC3.mvsu.edu` (`10.0.1.3`)

LDAPS (636) preferred, LDAP (389) fallback.

## Safety

- Binds `127.0.0.1` only. Startup **refuses** any other listener address unless
  `security.binding.allow_non_loopback` *and*
  `security.binding.acknowledge_insecure_binding` are both set in `config.yaml`
- Dry-run before live import and user-editor mutations
- Duplicate `extensionAttribute3` skipped on import
- Audit logs contain PII — protect `data/audit/`
- For remote use, follow [docs/OFFSITE-DEPLOYMENT.md](docs/OFFSITE-DEPLOYMENT.md); never expose port 8080 directly to the internet — publish it with Tailscale Serve, never Tailscale Funnel

## Access control

Sign-in is **off by default** (`security.auth.enabled: false`), which is only
appropriate for a development install on the console of the machine itself. In
that mode every request runs as a local development operator with full rights.

Turn it on before anyone reaches Warden from off-site:

1. Deploy from the branch carrying this work (see [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md)).
2. Register an Entra app with app roles `Warden.Reader`,
   `Warden.Operator`, `Warden.Admin`.
3. Set `WARDEN_OIDC_CLIENT_SECRET` as a **machine-scoped environment variable**
   (not in `.env` — the security layer does not read OIDC secrets from `.env`).
   Optionally set `WARDEN_OIDC_CLIENT_ID` the same way, or put `client_id` in
   `config.yaml`.
4. Set `security.auth.enabled: true`, `tenant_id`, `redirect_url`, and
   `security.web.trusted_hosts` in `config.yaml`.
5. Publish via Tailscale Serve; never bind `:8080` to the network or enable Funnel.

Once enabled, every UI and API route requires a session except `GET /api/livez`
and the sign-in endpoints, each endpoint enforces a specific permission
regardless of what the UI shows, destructive actions require a typed
confirmation, and every job records the operator and a correlation id.
Full setup and emergency procedures: [docs/OFFSITE-DEPLOYMENT.md](docs/OFFSITE-DEPLOYMENT.md).

## Implemented features (design docs retained)

- [docs/design/JOBS-DASHBOARD.md](docs/design/JOBS-DASHBOARD.md) — Jobs workspace
- [docs/design/NAME-LOOKUP.md](docs/design/NAME-LOOKUP.md) — paste name list → AD lookup
- [docs/design/MIXED-BATCH.md](docs/design/MIXED-BATCH.md) — mixed student/staff CSV uploads
- [docs/design/NON-PERSON-FILTER.md](docs/design/NON-PERSON-FILTER.md) — service / non-person account filter in audits
- [docs/design/STUDENTS-DOMAIN-PILOT.md](docs/design/STUDENTS-DOMAIN-PILOT.md) — `@students.mvsu.edu` identity pilot
- [docs/design/CLOUD-ALIAS-AUDIT.md](docs/design/CLOUD-ALIAS-AUDIT.md) — batch onmicrosoft-alias audit
- [docs/design/USER-CREATE.md](docs/design/USER-CREATE.md) — manual user create in Users workspace
- [docs/design/USERS-DIRECTORY.md](docs/design/USERS-DIRECTORY.md) — Users directory grid, deep links, and the merged paste list
- [docs/design/FILL-EXISTING.md](docs/design/FILL-EXISTING.md) — filling gaps on accounts created outside Warden
- [docs/OFFSITE-DEPLOYMENT.md](docs/OFFSITE-DEPLOYMENT.md) — Entra sign-in, RBAC, Tailscale Serve, WinSW

## Outstanding work

See **[docs/ROADMAP.md](docs/ROADMAP.md)** for the full audited list. Headlines:

- **Enable sign-in.** The security layer is merged but ships **off by default**; it must be
  turned on before any off-site access (see Access control above).
- **UCID fill from Banner** — `extensionAttribute9` is read from Banner and written to
  accounts that have none (Users → Directory), so the attribute no longer has to be
  reconciled by hand. Confirm `BANNER_DB_UCID_*` points at the right table first.
- **Banner ID posting** — writing a student's institutional email into Banner `GOREMAL`
  runs over a direct Oracle connection, from the account card (one student), the
  Directory selection bar (a batch), or the report of any live job that set a
  student's address (import, create, edit, rename, migration). Neither has run live beyond a test student, and the
  DBA has yet to confirm the email code and supply a least-privilege Oracle account. See
  [docs/BANNER-DIRECT-DB.md](docs/BANNER-DIRECT-DB.md).
- **Deferred polish** inside shipped features (Jobs column menu, mixed-batch compare,
  non-person filter Phases 3-4, name-lookup disambiguation).
- **Student identity pilot broad rollout** — gated on pilot results, not on engineering.
- **Vendor Tailwind locally** so the CSP can drop the CDN allowance and `unsafe-eval`.
