# Roadmap — outstanding work

Single index of what is designed, what is built, and what is genuinely left.
Compiled 2026-07 by auditing `docs/design/*.md`, `docs/OFFSITE-DEPLOYMENT.md`,
`.github/issues-backlog.yml`, **and every unmerged branch** against the code.

**Read this first:** most of what once looked "missing" was never unbuilt — it was built
on feature branches and is now on `master`. One feature line remains on an unmerged
branch, blocked externally.

---

## 1. Shipped on `master`

### Off-site security program — **implemented**

The entire six-PR program from [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md) (PR A
through PR F), now on `master`.

| Area | Where |
|------|-------|
| Permission catalog, roles, route authorization table | `app/security/permissions.py` |
| Operator identity + audit attribution context | `app/security/identity.py` |
| Server-side sessions (opaque cookie; tokens never reach the browser) | `app/security/sessions.py` |
| Entra OIDC authorization-code flow with PKCE | `app/security/oidc.py` |
| Sign-in, sign-out, role administration API | `app/security/routes.py` |
| Proxy trust, authz enforcement, CSRF, headers, request limits | `app/security/middleware.py` |
| Rate limiting | `app/security/ratelimit.py` |
| Config parsing + startup binding validation | `app/security/settings.py` |
| Structured security events (denials attributed too) | `app/security/events.py` |
| WinSW service files and lifecycle scripts | `deploy/winsw/` |
| Tailscale Serve, firewall, verification scripts | `deploy/tailscale/` |
| Documented example configuration | `config.example.yaml` |

Test coverage: `test_security_oidc.py`, `test_security_authz.py`, `test_security_web.py`,
`test_security_config.py`, `test_security_audit_attribution.py`.

Also merged, beyond the original plan: Entra MFA authentication-phone editing
with a lockout guard (`app/transform/auth_phone.py`), a Server 2025 console-mode setup
guide, a test-environment guide with a collision-heavy seed generator
(`scripts/seed_test_data.py`), and the student SSO document rebuilt to the approved OIT
design.

**Status caveats:**

- Sign-in ships **off by default** (`security.auth.enabled: false`) so console-only
  development installs keep working. It must be turned on before any off-site access.
- CSRF is enforced **only when a session exists** — with sign-in disabled there is no
  session to bind a token to.
- CSP no longer permits any external origin, and `script-src` is down to `'self'`:
  Tailwind is vendored at `app/static/vendor/tailwind.css`, so `'unsafe-eval'` went
  with the CDN's runtime compiler, and the theme bootstrap moved from an inline
  block in `index.html` into the generated `app/static/themes/boot.js`, which took
  `'unsafe-inline'` with it. `index.html` now carries no inline script at all —
  `tests/test_themes.py` asserts it stays that way.

**Outstanding here is rollout and enabling sign-in, not implementation.**

**Rename follow-ups that need action outside this repo:**

- **Entra app roles** are now `Warden.Reader` / `Warden.Operator` / `Warden.Admin`. The
  old `ArgosImporter.*` values stay accepted in `ROLE_ALIASES` — renaming an app role in
  Entra does not update assignments already granted, so removing them would lock out
  every existing operator. Rename the roles in the app registration when convenient; no
  rush, and no outage either way.
- **OIDC environment variables** are now `WARDEN_OIDC_CLIENT_ID` / `WARDEN_OIDC_CLIENT_SECRET`,
  with the `ARGOS_*` names read as a fallback so an already-provisioned host keeps working.
- **Tailnet tag** referenced in docs is now `tag:warden-server`; update the tailnet ACL to
  match before relying on it.
- **Service account** in deployment templates is now `MVSU\\svc-warden`. If the account was
  already created as `svc-argos`, either rename it or edit the template.
- **Session and CSRF cookies** are renamed, so existing sessions are invalidated on
  upgrade — operators sign in again once.

### `agent/banner-student-email-api` — Banner ORDS email API, **superseded**

Complete application-side implementation: `app/banner/` (client, models),
`app/services/banner_email_service.py`, `app/api/banner_routes.py`, an OpenAPI contract,
and a 708-line Oracle/ORDS SQL package.

It sat blocked externally for months: the shipped `MVSU_BANNER_EMAIL_IMPL` package is a
**fail-closed adapter stub that raises until the DBA implements two procedures**, and that
never happened. The DBA instead granted direct `GOREMAL` access, so **posting the ID
number to Banner now runs over a direct Oracle connection** (`app/banner/oracle.py`) and no
longer waits on ORDS. See [BANNER-DIRECT-DB.md](BANNER-DIRECT-DB.md).

The ORDS client stays in the tree and stays supported — `BannerEmailService.backend()`
picks direct Oracle when `BANNER_DB_*` is set and falls back to ORDS otherwise — so an
install whose DBA later prefers the REST boundary needs no code change.

### `claude/draft-pr-review-implement-4c2nni` — redundant, safe to delete

Fully contained in `master` (verified with `git merge-base --is-ancestor`).
Nothing on it is unique.

---

## 2. Deferred polish inside shipped features

All seven `docs/design/*.md` feature designs are implemented in their main path. These
are the explicit deferrals recorded in each doc's status line.

### Jobs workspace ([design/JOBS-DASHBOARD.md](design/JOBS-DASHBOARD.md))

Phases 1–5 shipped. Deferred: per-column show/hide menu; list/grid virtualization
(paging keeps the DOM small enough at current history sizes).

### Mixed student/staff batch ([design/MIXED-BATCH.md](design/MIXED-BATCH.md))

Phases 1–2 shipped; Phase 3 partial — `/api/ad/compare` rejects mixed uploads rather
than comparing per file. Deferred: per-file `user_type` in compare; results-table
user-type filter dropdown; splitting a single file containing both column sets.

### Non-person account filter ([design/NON-PERSON-FILTER.md](design/NON-PERSON-FILTER.md))

Phases 1–2 shipped. Deferred: **Phase 3** per-run "include non-person" override and
`person_classification` / `exclusion_reason` CSV export columns; **Phase 4** applying the
classifier to cloud alias audit, name lookup, and the import planner;
`description` / `adminDescription` deny patterns — blocked because the LDAP scan does not
fetch `description`.

### Name lookup ([design/NAME-LOOKUP.md](design/NAME-LOOKUP.md))

Phases 1–3 shipped, and the candidate-pick deferral is now **closed**: ambiguous rows list their
candidates as buttons that open the account in the detail card. The workspace itself is gone —
the paste list is the **Paste list** mode of Users, `?workspace=name-lookup` redirects there, and
the route moved from `audit.run` to its own `user.lookup_batch`.

### Users directory ([design/USERS-DIRECTORY.md](design/USERS-DIRECTORY.md))

Phase 1 shipped: browsable, filterable account grid at **Users → Directory**, served from the
shared TTL scan cache, with the grid helpers extracted to `app/static/js/grid.js` and a separable
`user.browse` permission.

Phase 2 shipped: deep links (`?workspace=users&dn=…`, plus **Copy link** and a URL that tracks the
visible workspace), a recently-viewed strip, and an unsaved-change guard over both the edit and
create forms.

Phase 3 shipped: the paste list folded into Users with candidate disambiguation, a separable
`user.lookup_batch` permission, and multi-select bulk actions (proxy heal, disable) with dry-run,
typed confirmation, one job per batch, and a `user_editor.bulk_max` cap.

The master–detail layout landed too: the grid sits beside the detail card at `xl` and above, and
**clicking a row no longer hides the grid** — the change operators actually feel, since working
through a filtered list previously cost the list on every click. The two panes are separated by a
draggable divider that switches between vertical and horizontal with the layout, and the detail
card now wraps long values (x500 addresses, DNs) instead of overflowing the column.

Deferred:

- **Cloud-only accounts in the grid** — the scan is LDAP, so they remain reachable only through
  Find's Graph fallback.
- **More bulk actions** — licence assignment and cloud alias fix already have batch paths in the
  Jobs workspace; pointing them at a directory selection is mechanical now the selection model
  exists.

### Student identity pilot ([design/STUDENTS-DOMAIN-PILOT.md](design/STUDENTS-DOMAIN-PILOT.md))

Phases 1–4 shipped, including the Users-tab migrate action. Intentionally gated on pilot
results, not on engineering: mass migration of existing `@mvsu.edu` students beyond the
~20-account cohort, and eventually making pilot naming the default (or removing the
toggle). Open design question: whether pilot naming should prefer the source `EXT` column
when present and unique instead of always computing `{f}{lastname}{n}` in-app.

### Cloud alias audit ([design/CLOUD-ALIAS-AUDIT.md](design/CLOUD-ALIAS-AUDIT.md))

Shipped. Explicit v1 non-goals still open if ever wanted: fixing on-prem `proxyAddresses`
in the same batch; scheduled/automatic scans; bulk deleted-object purging.

---

## 2a. Built, waiting on a tenant grant

### Account-created notification email ([design/ACCOUNT-CREATED-EMAIL.md](design/ACCOUNT-CREATED-EMAIL.md))

Emails the student at their personal address after a live create, attaching the SSO PDF
Warden already generates, from `helpdesk@mvsu.edu`. This is the consumer for the `FINAID` /
`WORK1` columns PR #12 staged and called "future-dispatch fields."

Implemented in `app/notifications/` (address resolution, message composition, Graph
`sendMail` sender, job pass), wired after `StudentSsoDocumentService` in the import
pipeline, with `notification_status` / `notification_address` on the results CSV, the Jobs
grid, and row search, plus a Settings panel and clickable job-detail chips.

**Ships disabled.** Enabling it needs the `Mail.Send` application permission **with an
`ApplicationAccessPolicy` scoping it to the Help Desk mailbox** — ungated, that permission
sends as any mailbox in the tenant. `helpdesk@mvsu.edu` is confirmed a real mailbox.

Two scope findings from measuring a real 1,116-row export, both recorded in the design doc:
`WORK1` is **not** a safe fallback — it is a parent, guardian, or campus mailbox more often
than the person's own address, and enabling it reaches **zero** additional people on that
export — and **staff cannot be notified at all**, because the staff layout has no
personal-address column. Staff support needs an upstream Banner/Argos change first.

---

## 3. Housekeeping

- **Duplicate route registration** — `app/api/routes.py` declares
  `POST /ad/users/migrate-student-pilot` **twice** (once taking
  `StudentPilotMigrationRequest`, once taking `MigrateStudentPilotRequest`). FastAPI
  serves the first registration; the second handler and its request model are dead code.
  Needs a decision on which contract is canonical.
- **Issue backlog never seeded** — `.github/issues-backlog.yml` describes eight issues
  but the repository has zero open issues. Several entries are stale: the favicon 404 is
  fixed, and the pilot migrate button and Jobs Phases 4–5 are implemented. Prune before
  running `scripts/create_github_issues.py`.
- **Rebrand coverage** — complete on `master`. One deliberate exception:
  `app/server_process.py` still matches the legacy `argos-ad-importer` string when
  detecting a running instance, so an install in a not-yet-renamed checkout directory
  is still recognized. Drop it once every install directory is renamed.
- **Banner integration — shipped, unproven live, blocked on the DBA.** Posting a student's
  email (account card, Directory selection, a job report, or the opt-in step at the end of
  a live import) and reading the UCID back into `extensionAttribute9` are all on screen,
  dry-run gated and audited. **Nothing has written to Banner beyond a dry run.** Four
  things are outstanding from the DBA, confirmed still open:
  - a **least-privilege Oracle account** — TEST connects as `BANINST1`, the Banner owner
    schema, which can write every table in the product and makes Warden's rows
    indistinguishable from any other process, since `GOREMAL_USER_ID` is stamped from
    Oracle's `USER`;
  - **`SCH`** as the email code Warden may maintain;
  - the **`GOREMAL_DATA_ORIGIN`** value to stamp (`Banner` today, from the reference
    statement);
  - the **UCID source table** — `BANNER_DB_UCID_*` defaults to `GOBUMAP` on the strength of
    a GUID-shaped sample, and the wrong table would write the wrong value onto every
    selected account at once.

  Grants, defaults and the preflight that confirms them are in
  [BANNER-DIRECT-DB.md](BANNER-DIRECT-DB.md).
- **`agent/banner-student-email-api` needs the rename applied** when it merges — it was
  branched before the rebrand and still carries `Argos` naming (including a
  `## Argos configuration` section in its DBA handoff doc).
- **Local checkout directory** — the GitHub repo is now `perrylabdevel/warden` and links
  are updated. Rename the working copy on disk (`C:\\Users\\admin\\Projects\\warden`) to
  match the paths now documented in AGENTS.md.
