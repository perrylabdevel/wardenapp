# Cloud alias audit — batch onmicrosoft report + remediation

> **Implemented** (2026-07). Operator guide: **AD Audit → Cloud alias audit** + batch fix. This file is the original design spec.

**Status:** implemented (scan + batch remediation + EXO pre-check in AD Audit; sanitize-aware matching in shared proxy logic)
**Related:** `app/services/ad_audit_service.py`, `app/transform/exo_script.py`, `app/ad/exo.py`, [USER-EDITOR.md](../USER-EDITOR.md) (single-user fix, implemented)

## Problem

A one-off tenant scan (2026-07-08, saved to `data/stale_onmicrosoft_scan.json`) found **383 of
17,561 cloud users** with a stale `@mvsu.onmicrosoft.com` alias — the local part no longer matches
the account's current mail/UPN. Downstream services (**Canvas** and others) key on this alias, so
each one is a real login/routing defect, not cosmetic.

The User editor fixes these **one account at a time** (cloud check → fix cloud alias). At 383
accounts that is not a practical cleanup path. We need the AD Audit treatment: scan the tenant,
categorize findings, review, and remediate selected rows in bulk with dry-run and an audit trail.

### Why this lives in AD Audit (not the User editor)

Same shape as the existing audit flows: expensive scan → findings table → operator selects →
confirmed dry-run/live remediation → `run_type` job. The User editor stays the single-account
deep-dive; the audit workspace owns "find them all."

### Finding categories (from the real scan)

| Category | Example | Action |
|----------|---------|--------|
| `MISSPELLING` | `alyssa.smtih@…` vs mail `alyssa.smith@mvsu.edu` | Fix (add correct, remove stale) |
| `NAME_ORDER` | `nelson.akira@…` vs `akira.nelson@mvsu.edu` | Fix |
| `DOMAIN_GLUED` | `aaron.doylemvsu.edu@…` (UPN suffix flattened into MOERA) | Fix; mostly disabled accounts — low priority |
| `SANITIZED` | `A_Tasha.Wynn@…` for `A'Tasha.Wynn@mvsu.edu` | **False positive — no action.** Apostrophes/illegal chars are substituted by Entra; the "correct" alias would be rejected by EXO |

## Goals

1. **Tenant-wide scan** via Graph (read-only) listing every account whose onmicrosoft alias
   mismatches its current identity, categorized as above.
2. **Sanitization-aware comparison** so `SANITIZED` rows are never flagged (fix belongs in shared
   `app/transform/proxy.py` logic and also benefits the single-user cloud check).
3. **Findings table** in the AD Audit workspace with filters (category, enabled, synced) and
   per-row/bulk selection.
4. **Batch remediation** through one EXO session (single `Connect-ExchangeOnline`, loop
   `Set-Mailbox`, disconnect) — not 383 separate connects.
5. **Audit everything:** `run_type: cloud_alias_audit` (scan) and `cloud_alias_batch_fix`
   (remediation) with before/after per mailbox; CSV export for review.

## Non-goals (v1)

- Fixing on-prem `proxyAddresses` in the same batch (separate concern; on-prem heal exists per-user).
- Touching any non-onmicrosoft address (same rule as the single-user fix).
- Automatic scheduled scans (operator-triggered only, like other audits).
- Deleted-object purging in bulk (stays per-object, confirmed, in the User editor).

---

## User experience (proposed)

AD Audit workspace gains a scan type selector (or second button): **Cloud alias audit**.

```
[ Run AD audit ]  [ Cloud alias audit ]        Graph: configured ✓
```

Results table:

| ✓ | Category | Display name | Mail | Stale alias | Correct alias | Enabled | Synced |
|---|----------|--------------|------|-------------|---------------|---------|--------|
| ☑ | MISSPELLING | A'Kayla Smith | alyssa.smith@mvsu.edu | …smtih@… | …smith@… | Yes | Yes |
| ☐ | DOMAIN_GLUED | Aaron Doyle | aaron.doyle@mvsu.edu | …doylemvsu.edu@… | …doyle@… | No | Yes |

- Filters: category, enabled-only, synced-only. Default view: enabled + fixable categories.
- Bulk select respects filters ("select all visible").
- `[ Dry-run fix (N selected) ]` → per-row plan preview → `[ Fix N mailboxes ]` with the same
  typed-confirmation pattern as remediation.
- Batch cap per run (config, default 50) to keep EXO sessions short and reviewable; operator
  re-runs for the next slice.

## Backend design

### Scan

`GraphDirectoryClient.scan_stale_onmicrosoft()` — page `/users?$select=displayName,
userPrincipalName,mail,proxyAddresses,accountEnabled,onPremisesSyncEnabled&$top=999`, apply the
same helpers the single-user plan uses (`_address_key`, `_has_reserved_cloud_suffix`,
`_identity_local_parts`) plus new sanitization-aware matching. ~18 pages / ~30 s for this tenant;
cache under the existing `ad_audit.graph_cache_seconds` TTL pattern.

Categorization is pure logic in `app/transform/` (testable without Graph):

```python
def classify_stale_alias(alias_local: str, identity_locals: set[str]) -> str:
    # SANITIZED if sanitize(identity) == alias_local  → not a finding
    # DOMAIN_GLUED if alias_local == identity_local + domain-without-dots
    # NAME_ORDER if sorted name tokens match
    # else MISSPELLING
```

`sanitize()` mirrors Entra's MOERA rules (strip/substitute characters illegal in the local part,
e.g. apostrophes → `_`).

### Remediation

Reuse `plan_cloud_alias_fix()` per selected row, then render **one** batch script:

```powershell
Connect-ExchangeOnline …   # app-only cert auth, same as single-user fix
foreach mailbox: Set-Mailbox -Identity … -EmailAddresses @{Add=…; Remove=…}
Disconnect-ExchangeOnline
```

Executed via `run_exo_script()` (reuses `user_editor.exo` config — winrm/local/manual). Output
parsed per-mailbox so partial failures mark individual rows `FAILED` without aborting the batch;
stop-on-error threshold (config, default 5 consecutive) as a circuit breaker.

### API sketch

```
POST /api/ad/audit/cloud-alias            → scan; returns findings + job (run_type: cloud_alias_audit)
POST /api/ad/remediate/cloud-alias        → { rows: [...], dry_run: true } → job (cloud_alias_batch_fix)
```

### Config

```yaml
ad_audit:
  cloud_alias:
    enabled: true
    include_disabled: false        # default view skips disabled accounts
    batch_max: 50                  # mailboxes per remediation run
    stop_after_failures: 5
# EXO connection reused from user_editor.exo (app_id, certificate_thumbprint, winrm_host)
```

### Safety rails

- Read-only scan; remediation is a separate explicit action with dry-run default.
- `SANITIZED` rows are excluded from findings entirely (not just unticked).
- Only `smtp:*@*.onmicrosoft.com` addresses are ever added/removed — enforced in
  `plan_cloud_alias_fix`, same as the single-user path.
- Batch cap + failure circuit breaker; every mailbox gets a before/after audit row.
- Scan snapshot saved with the job so remediation runs against reviewed data, with a staleness
  warning if the scan is older than the cache TTL.

## Testing plan

| Test | Type |
|------|------|
| `classify_stale_alias` all four categories + sanitize rules (apostrophes, spaces, diacritics) | unit |
| Sanitization-aware diff stops flagging `SANITIZED` in single-user cloud check too | unit |
| Batch script renders N mailboxes, escaping, per-row status parse | unit |
| Batch cap and circuit breaker honored | unit |
| Scan endpoint returns findings + job (mock Graph) | integration |
| Live: scan tenant, fix a 2–3 account slice in DirsyncTesting-adjacent accounts | manual |

## Rollout phases

1. **Phase 1 — scan + report:** findings table, categories, CSV export, sanitize fix in shared
   proxy logic. Read-only; immediately useful for triaging the 383.
2. **Phase 2 — batch remediation:** selected-row fix with batch cap, dry-run, audit jobs.
3. **Phase 3 (maybe) — drift watch:** re-scan on demand after import/rename waves; badge count in
   the sidebar.

## Open questions

1. Should `DOMAIN_GLUED` on **disabled** accounts be fixed at all, or left until (re)enable?
   (They don't affect Canvas while disabled.)
2. Is 50 the right batch cap, or should it scale with a per-run time budget?
3. Should the scan also record accounts **missing** an onmicrosoft alias entirely (rare; usually
   unlicensed) or is mismatch-only enough for v1?

## References

- `data/stale_onmicrosoft_scan.json` — 2026-07-08 baseline scan (383 findings)
- [USER-EDITOR.md](../USER-EDITOR.md) — single-user cloud fix (implemented)
- `app/transform/exo_script.py`, `app/ad/exo.py` — plan + execution primitives to reuse
- `app/services/ad_audit_service.py` — scan/cache/findings pattern to mirror
