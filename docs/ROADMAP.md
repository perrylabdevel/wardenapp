# Roadmap — outstanding work

Single index of everything designed but **not yet implemented**. Compiled 2026-07 by auditing
every `docs/FUTURE-*.md` status line, `docs/OFFSITE-DEPLOYMENT.md`, and `.github/issues-backlog.yml`
against the code.

**Summary:** all seven `FUTURE-*.md` feature designs are implemented in their main path. What
remains is (1) the entire off-site security/deployment program, (2) a set of small deferred
polish items inside shipped features, and (3) one Phase 4 rollout that is intentionally gated on
pilot results.

---

## 1. Off-site deployment & security hardening — **not started**

The largest outstanding block. Design: [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md). None of
these six PRs exist in the codebase today (no `config.example.yaml`, no WinSW service files, no
PowerShell deployment scripts, no auth/authorization layer). Warden currently has **no
authentication and no authorization at all** — it relies entirely on binding to `127.0.0.1`.

| ID | Scope | Status |
|----|-------|--------|
| **PR A** | Service & configuration safety — `config.example.yaml`, startup validation rejecting unsafe production binding, WinSW service files + install/start/stop/upgrade/rollback/uninstall scripts, service-account permission docs, host-binding tests | Not started |
| **PR B** | Tailscale Serve deployment — configure/show/reset/verify scripts, Uvicorn stays on `127.0.0.1:8080`, Windows Firewall examples, tailnet tags and least-privilege grants, backend-is-local-only verification script | Not started |
| **PR C** | Proxy safety & web hardening — trusted-host/trusted-proxy config, forwarded scheme/client honored only from trusted paths, security headers, no-store policies, CSRF protection, request-size limits, rate limiting, spoofed-header tests | Not started |
| **PR D** | Entra OIDC authentication — login/callback/logout + session middleware, full token validation (issuer, tenant, audience, state, nonce, timestamps, signature), auth required on all routes except liveness, server-side tokens, idle + absolute expiration, mocked OIDC tests | Not started |
| **PR E** | Permission-based RBAC — permission catalog, Reader/Operator/Admin mappings, reusable FastAPI authorization dependencies, every endpoint classified, default-deny for unclassified routes, API-level enforcement independent of the UI, authorization-matrix test suite | Not started |
| **PR F** | Audit attribution & administration — operator identity + effective permissions on every action, session and correlation IDs, role-mapping config, admin view, protected audit export, attribution for failed/denied operations | Not started |

Acceptance criteria for the whole program are the 16-point checklist in
[OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md#acceptance-test-checklist).

---

## 2. Deferred polish inside shipped features

### Jobs workspace ([FUTURE-JOBS-DASHBOARD.md](FUTURE-JOBS-DASHBOARD.md))

Phases 1–5 shipped. Deferred:

- Per-column show/hide menu on the report grid
- List/grid virtualization (paging keeps the DOM small enough at current history sizes)

### Mixed student/staff batch ([FUTURE-MIXED-BATCH.md](FUTURE-MIXED-BATCH.md))

Phase 1 (strict detection + UI warning + `400 MIXED_BATCH`) and Phase 2 (per-row `user_type`
behind `import.allow_mixed_batch`) shipped. Phase 3 is partial — `/api/ad/compare` rejects mixed
uploads rather than comparing per file. Deferred:

- Per-file `user_type` in compare instead of outright rejection
- Results-table user-type filter dropdown
- Splitting a single file that contains both student and staff column sets

### Non-person account filter ([FUTURE-NON-PERSON-FILTER.md](FUTURE-NON-PERSON-FILTER.md))

Phases 1–2 shipped (explicit rules, name-alignment heuristic, vendor prefixes, report mode).
Deferred:

- **Phase 3** — per-run "include non-person" override on the audit form; `person_classification`
  and `exclusion_reason` columns in CSV export
- **Phase 4** — apply the classifier to cloud alias audit, name lookup, and the import planner
- `description` / `adminDescription` deny patterns — blocked because the LDAP scan does not
  currently fetch `description`

### Name lookup ([FUTURE-NAME-LOOKUP.md](FUTURE-NAME-LOOKUP.md))

Phases 1–3 shipped. Deferred:

- Operator candidate-pick disambiguation for `NEEDS_REVIEW` rows (currently view-only)

### Student identity pilot ([FUTURE-STUDENTS-DOMAIN-PILOT.md](FUTURE-STUDENTS-DOMAIN-PILOT.md))

Phases 1–4 shipped, including the Users-tab migrate action. Intentionally gated:

- **Broad rollout** — mass migration of existing `@mvsu.edu` students beyond the ~20-account
  pilot cohort, and eventually making the pilot naming scheme the default (or removing the
  toggle). Blocked on the pilot running clean, not on engineering.
- Open design question: whether pilot naming should prefer the source `EXT` column when present
  and unique, instead of always computing `{f}{lastname}{n}` in-app.

### Cloud alias audit ([FUTURE-CLOUD-ALIAS-AUDIT.md](FUTURE-CLOUD-ALIAS-AUDIT.md))

Shipped. Explicit v1 non-goals, still open if ever wanted:

- Fixing on-prem `proxyAddresses` in the same batch
- Scheduled/automatic scans (operator-triggered only today)
- Bulk deleted-object purging (stays per-object and confirmed in the Users tab)

---

## 3. Housekeeping

- **Duplicate route registration** — `app/api/routes.py` declares
  `POST /ad/users/migrate-student-pilot` **twice** (once taking `StudentPilotMigrationRequest`,
  once taking `MigrateStudentPilotRequest`). FastAPI serves the first registration; the second
  handler and its request model are dead code. Needs a decision on which contract is canonical.
- **Issue backlog never seeded** — `.github/issues-backlog.yml` describes eight issues but the
  repository has zero open issues. Several entries are now stale (the favicon 404 is fixed; the
  pilot migrate button and Jobs Phases 4–5 are implemented). Prune before running
  `scripts/create_github_issues.py`.
- **Repository rename** — the GitHub repo, the local checkout directory, and the URLs in
  `.github/` and `AGENTS.md` still read `argos-ad-importer`. Renaming the repo on GitHub is a
  manual step; do it before rewriting those links, since they 404 until the rename lands.
