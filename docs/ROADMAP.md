# Roadmap - outstanding work

Reviewed 2026-10-19 against the checkout and GitHub issues. This is the current
index; historical design documents describe the original plans.

## Integration dependency

The reviewed install runs `claude/banner-id-posting-integration-05rq8x`, whose
21 Banner/directory commits have not reached `master`. Review and integrate that
branch separately before treating its features as shipped on `master`.
The reliability follow-up PR #38 targets that branch so its diff contains only
the review fixes. Retarget it to `master` after the parent changes are integrated.

## Reliability and configuration - tracked in #37

The review branch addresses these faults:

- An updater stash conflict must preserve the active `config.yaml`, retain the
  recovery stash and conflict index, and stop before restart. This applies to
  both the browser and PowerShell update paths.
- Unit tests that set service configuration must prevent a later reload from
  replacing it with install settings and invoking unmocked EXO or sync calls.
- Settings saves must retain YAML comments, quotes and untouched list comments.
- Report polling on Windows can briefly block atomic replacement of job files.
  Retry Windows sharing/access errors for at most 310 ms, then surface a
  persistent failure. Temporary report files have unique names per write.

`config.yaml` remains tracked install configuration, as required by AGENTS.md.
Host-specific settings remain local to each host. Do not untrack it or replace it
with the example as part of cleanup. Follow the documented update recovery path
when local edits conflict with an incoming change.

## Banner acceptance - #25

Direct Oracle is implemented and takes precedence when `BANNER_DB_*` is set.
The older ORDS adapter is an optional fallback, not the current MVSU blocker.

The latest recorded acceptance notes still require:

- a dedicated least-privilege Oracle account instead of the TEST owner account;
- DBA confirmation of the maintained email code (`SCH`), data-origin value, and
  UCID source table;
- a first controlled live run on Banner TEST of the single post, Directory batch,
  job-report post, opt-in import post and UCID fill, followed by a small batch.

See [BANNER-DIRECT-DB.md](BANNER-DIRECT-DB.md#still-pending). No live validation is
implied by passing mocked unit tests. Do not infer the DBA answers from defaults.

## Security deployment acceptance - #17

Entra sign-in, role authorization, CSRF and destructive confirmation are
implemented. This install's tracked configuration enables sign-in. Tailwind is
vendored and CSP uses `script-src 'self'`; #18 is implementation-complete.

Remaining acceptance is host-specific: verify app-role assignments, successful
sign-in at the production URL, session/CSRF enforcement, proxy/firewall exposure,
and secret provisioning using [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md) and
the setup guide. A repository review does not establish network exposure or
production tenant grants. The example/default posture is not evidence that this
host runs with authentication disabled.

## Deferred functional work

| Work | Remaining scope | Tracking |
|---|---|---|
| Non-person filter | Per-run inclusion override; classification and exclusion-reason CSV columns | #19 |
| Non-person coverage | Apply the classifier to alias audit, paste-list lookup and import planning; fetch descriptions before adding description deny rules | #20 |
| Mixed batches | Compare each file with its detected account type instead of rejecting a mixed upload; results user-type filter | #21 |
| Jobs | Column visibility menu; virtualization only when paging becomes insufficient | #22 |
| Paste-list disambiguation | Record a chosen ambiguous match in the job and CSV; existing candidate buttons only open account details | #23 |
| Student-domain rollout | Review pilot results; decide broader migration and whether naming should prefer a unique source `EXT` value | #24 |
| Directory | Include cloud-only accounts in the browse grid; currently the grid uses LDAP records | [design/USERS-DIRECTORY.md](design/USERS-DIRECTORY.md) |

Single files containing both student and staff column sets remain outside the
mixed-compare scope. Pilot expansion changes identity policy and requires a
specific rollout decision.

## Notifications

Transport is granted and on-demand SSO dispatch is enabled, per
[design/ACCOUNT-CREATED-EMAIL.md](design/ACCOUNT-CREATED-EMAIL.md). Automatic
create-time notices remain off by operator choice. Staff notices need an upstream
personal-address source; `WORK1` is not a safe general fallback.

## Maintenance

The remaining cleanup includes splitting the large route, application JavaScript
and workspace HTML files, and removing the palette compatibility layer after
markup migration. See [CLEANUP-PLAN.md](CLEANUP-PLAN.md). Its historical line
numbers and counts are not current measurements.

The issue backlog has already been seeded. Keep `.github/issues-backlog.yml`
aligned with open issues, use `docs/design/` links, and do not recreate completed
Tailwind or legacy ORDS implementation tasks. The student migration route has one
registration; the old duplicate-route note is obsolete.

The legacy role/environment aliases remain compatibility provisions. Remove them
only after confirming that every deployed installation and operator assignment
has migrated.
