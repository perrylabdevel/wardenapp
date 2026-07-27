# GitHub workflow

How we track and ship work on **argos-ad-importer**.

## Principles

| Step | Artifact |
|------|----------|
| Discover a bug or want a feature | **Open an issue** (or pick an existing one) |
| Implement the fix/feature | **Pull request** that references the issue |
| Large design | Keep `docs/FUTURE-*.md`; link the issue from the doc header |

**Do not** commit `.env`, `data/audit/*`, uploads, or scan caches. See `.gitignore`.

## Branching

- `master` — stable operator-facing builds (does not yet include the Entra sign-in release)
- `release/entra-signin` — integration branch for off-site access, sign-in, RBAC, and deployment tooling; merge target for that work until it lands on `master`
- `feature/<short-name>` — one theme per branch (e.g. `feature/students-domain-pilot`)
- Open a PR into `master` (or into `release/entra-signin` while that release is in flight) when the branch is ready; use **Fixes #N** in the description to auto-close issues on merge

## Pull requests

The [PR template](../.github/pull_request_template.md) asks for:

1. Summary and linked issues
2. Test plan (`pytest -q` minimum; manual UI / live AD when relevant)
3. Operator notes (config changes, restart required, etc.)

Even for solo development, PRs preserve **why** a change happened and give a reviewable diff.

## Issues

### Templates

Use **Bug report**, **Feature request**, or **Ops / deployment** when creating issues in the GitHub UI.

### Labels

| Label | Use |
|-------|-----|
| `bug` | Broken behavior |
| `feature` | New capability |
| `enhancement` | Improve existing behavior |
| `pilot` | `@students.mvsu.edu` identity pilot |
| `docs` | Documentation only |
| `ops` | Hosts, WinRM, certificates, deployment |
| `good first issue` | Small starter task |

Labels are created from [`.github/labels.yml`](../.github/labels.yml) when you run the backlog script with `--sync-labels` (uses `gh label create`, compatible with older `gh` versions).

### Seed backlog from manifest

A starter backlog lives in [`.github/issues-backlog.yml`](../.github/issues-backlog.yml).

**Important:** issue bodies must use **absolute** GitHub URLs (`https://github.com/.../blob/master/docs/...`). Relative `../docs/...` links 404 on GitHub issue pages. The repo default branch is **`master`**, not `main`.

```bash
# Preview
python scripts/create_github_issues.py --dry-run

# Create issues (skips titles that already exist)
python scripts/create_github_issues.py --sync-labels

# Fix broken doc links on issues already created
python scripts/create_github_issues.py --repair-bodies
```

After issues are created, add `Tracked in #N` to the matching `docs/FUTURE-*.md` header.

## What stays in docs vs issues

| Keep in `docs/FUTURE-*.md` | Keep in GitHub issues |
|----------------------------|------------------------|
| Architecture, UX mockups, field mapping | Actionable tasks, assignee, milestone |
| Business rules and edge cases | Bug reports with repro steps |
| Long-form design rationale | "Done" state and PR links |

Implemented features: set **Status: implemented** in the FUTURE doc and close the issue when the PR merges.

## PII / audit hygiene

- Reference `job_id` in issues; do not paste full audit JSON or CSV with real student names
- Agents and operators: read `data/audit/{job_id}-results.csv` locally instead of pasting into chat

## Quick commands

```bash
gh issue list
gh issue create
gh pr create --title "..." --body "Fixes #12"
pytest -q
```
