# Roadmap — outstanding work

Single index of what is designed, what is built, and what is genuinely left.
Compiled 2026-07 by auditing `docs/FUTURE-*.md`, `docs/OFFSITE-DEPLOYMENT.md`,
`.github/issues-backlog.yml`, **and every unmerged branch** against the code.

**Read this first:** most of what looks "missing" from `master` is not unbuilt — it is
**built and unmerged**. Two substantial feature lines live on branches that have never
landed. Judge the project by the branches, not by `master`.

---

## 1. Built but unmerged

### `release/entra-signin` — off-site security program, **implemented**

The entire six-PR program from [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md) (PR A
through PR F) is implemented on this branch, along with several features beyond it.
That branch's own doc states: *"The plan below is implemented in this repository."*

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

Test coverage on that branch: `test_security_oidc.py`, `test_security_authz.py`,
`test_security_web.py`, `test_security_config.py`, `test_security_audit_attribution.py`.

Also on this branch, beyond the original plan: Entra MFA authentication-phone editing
with a lockout guard (`app/transform/auth_phone.py`), a Server 2025 console-mode setup
guide, a test-environment guide with a collision-heavy seed generator
(`scripts/seed_test_data.py`), and the student SSO document rebuilt to the approved OIT
design.

**Status caveats:**

- Sign-in ships **off by default** (`security.auth.enabled: false`) so console-only
  development installs keep working. It must be turned on before any off-site access.
- CSRF is enforced **only when a session exists** — with sign-in disabled there is no
  session to bind a token to.
- CSP still permits the Tailwind CDN and `unsafe-eval`. Vendoring Tailwind locally is
  the follow-up that lets `script-src` tighten to `'self'`.

**Outstanding here is merge and rollout, not implementation.**

### `agent/banner-student-email-api` — Banner ORDS email API, **blocked on the DBA**

Complete application-side implementation: `app/banner/` (client, models),
`app/services/banner_email_service.py`, `app/api/banner_routes.py`, an OpenAPI contract,
and a 708-line Oracle/ORDS SQL package.

Blocked externally, not by us. The shipped `MVSU_BANNER_EMAIL_IMPL` package is a
**fail-closed adapter stub that raises until the DBA implements two procedures**. Also
awaiting DBA confirmation of the email type code and the allowed-domain whitelist.
See [BANNER-STUDENT-EMAIL-API.md](BANNER-STUDENT-EMAIL-API.md) on that branch.

### `claude/draft-pr-review-implement-4c2nni` — redundant

Fully contained in `release/entra-signin` (verified with `git merge-base --is-ancestor`).
Every commit is an ancestor of the release branch. Safe to delete once the release lands.

---

## 2. Deferred polish inside shipped features

All seven `docs/FUTURE-*.md` feature designs are implemented in their main path. These
are the explicit deferrals recorded in each doc's status line.

### Jobs workspace ([FUTURE-JOBS-DASHBOARD.md](FUTURE-JOBS-DASHBOARD.md))

Phases 1–5 shipped. Deferred: per-column show/hide menu; list/grid virtualization
(paging keeps the DOM small enough at current history sizes).

### Mixed student/staff batch ([FUTURE-MIXED-BATCH.md](FUTURE-MIXED-BATCH.md))

Phases 1–2 shipped; Phase 3 partial — `/api/ad/compare` rejects mixed uploads rather
than comparing per file. Deferred: per-file `user_type` in compare; results-table
user-type filter dropdown; splitting a single file containing both column sets.

### Non-person account filter ([FUTURE-NON-PERSON-FILTER.md](FUTURE-NON-PERSON-FILTER.md))

Phases 1–2 shipped. Deferred: **Phase 3** per-run "include non-person" override and
`person_classification` / `exclusion_reason` CSV export columns; **Phase 4** applying the
classifier to cloud alias audit, name lookup, and the import planner;
`description` / `adminDescription` deny patterns — blocked because the LDAP scan does not
fetch `description`.

### Name lookup ([FUTURE-NAME-LOOKUP.md](FUTURE-NAME-LOOKUP.md))

Phases 1–3 shipped. Deferred: operator candidate-pick disambiguation for `NEEDS_REVIEW`
rows (view-only today).

### Student identity pilot ([FUTURE-STUDENTS-DOMAIN-PILOT.md](FUTURE-STUDENTS-DOMAIN-PILOT.md))

Phases 1–4 shipped, including the Users-tab migrate action. Intentionally gated on pilot
results, not on engineering: mass migration of existing `@mvsu.edu` students beyond the
~20-account cohort, and eventually making pilot naming the default (or removing the
toggle). Open design question: whether pilot naming should prefer the source `EXT` column
when present and unique instead of always computing `{f}{lastname}{n}` in-app.

### Cloud alias audit ([FUTURE-CLOUD-ALIAS-AUDIT.md](FUTURE-CLOUD-ALIAS-AUDIT.md))

Shipped. Explicit v1 non-goals still open if ever wanted: fixing on-prem `proxyAddresses`
in the same batch; scheduled/automatic scans; bulk deleted-object purging.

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
- **Rebrand coverage** — the Argos → Warden rename was applied to `master` only
  (~305 references). `release/entra-signin` carries ~631, including file names that must
  also be renamed: `deploy/winsw/ArgosImporter.xml`,
  `deploy/winsw/Install-ArgosService.ps1`, `deploy/winsw/Manage-ArgosService.ps1`,
  `deploy/tailscale/Set-ArgosFirewall.ps1`, `deploy/tailscale/Test-ArgosDeployment.ps1`.
  The rename must be re-run over that branch's files before or after it merges.
- **Repository rename** — the GitHub repo, the local checkout directory, and URLs in
  `.github/` and `AGENTS.md` still read `argos-ad-importer`. Renaming on GitHub is a
  manual step; those links 404 until it lands.
