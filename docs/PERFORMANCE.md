# Performance & caching plan

> **Status (2026-07-27):** **P0-1** and **P0-2** addressed — `data/audit/_index.json` + `{job_id}-rows.json.gz` sidecars; `/api/jobs` no longer parses full row payloads. **P1-4** / **P1-5** partially addressed — `scan_cache_seconds` and `graph_cache_seconds` TTLs in `config.yaml`. **Jobs workspace** (2026-07) adds client-side paging/filtering on large report grids, which mitigates DOM cost for big jobs without full virtualization. **P0-3** (refetch full history after every action) and **P2-6** (DOM table virtualization) remain open. Re-measure before further work.

Goal: fix the slowdowns Alex is seeing — report history getting slower as it
grows, and large root-OU audits being slow — plus the related bottlenecks found
while investigating. Findings below are grounded in the current code and the
live `data/audit/` directory.

## Resolved (since 2026-07-08)

| Item | Fix |
|------|-----|
| **P0-1** History list re-parses entire corpus | `_index.json` + mtime cache in `AuditLogger.list_jobs()` |
| **P0-2** 30 MB job JSON with all rows | Metadata JSON + `{job_id}-rows.json.gz`; `GET /api/jobs/{id}?include_rows=false` for progress polls |
| **P1-4** Uncached LDAP scan | `ad_audit.scan_cache_seconds` (default 600) |
| **P1-5** Uncached Graph user list | `ad_audit.graph_cache_seconds` (default 1800); cloud audit has its own cache |

## What the data showed (pre-fix baseline)

Measured on the current working tree:

- `data/audit/` holds **117 job JSON files totalling ~556 MB**.
- The largest individual audit JSONs are **30–33 MB each**.
- `/api/jobs` (the sidebar history) **reads and `json.load()`s every one of
  those files on every call**, then reaches into `payload["rows"]` just to count
  them — so it parses the full ~556 MB corpus each time.
- The frontend calls `refreshJobHistory()` after **every** action (preview,
  import, audit, compare, remediate) and on startup.

That combination is the direct cause of "as report history builds up, things
take longer to show up." Each action pays a full-corpus parse, and the cost
grows linearly with history.

## Established bottlenecks

### P0-1 — History list re-parses the entire audit corpus
`AuditLogger.list_jobs()` (`app/audit/logger.py`) globs `*.json`, fully parses
each file, and counts `rows`/`issues` from the parsed payload. With 30 MB files
this is hundreds of MB of JSON parsing per `/api/jobs` request. This is the
single biggest contributor to the reported slowdown.

### P0-2 — Job JSON duplicates every result row (30 MB files)
`AuditLogger.save_job()` writes all findings into the JSON **and** into the
results CSV. The `rows` array is essentially the entire 30 MB. `get_job` then
returns the whole JSON (all rows) to the browser, so reopening a past large
audit re-sends ~30 MB and re-renders everything.

### P0-3 — Frontend refetches full history after every action
`refreshJobHistory()` in `app/static/js/app.js` is awaited after every mutation
and on every job load. Even with a cheap backend this is wasteful; combined with
P0-1 it multiplies the parse cost.

### P1-4 — Full-root LDAP scan runs every time, uncached
`run_audit` / `run_compare` (`app/services/ad_audit_service.py`) each call
`client.scan_users(DC=mvsu,DC=edu, …)` — a full subtree scan of every person
object (~4,745 + excluded). It is paged (good), but nothing is cached, so running
an audit and then a compare re-scans AD twice, and re-running an audit re-scans
from scratch.

### P1-5 — M365 Graph sign-in fetch re-runs every audit, uncached
`_load_cloud_sign_in` → `GraphSignInClient.fetch_sign_in_by_identity()` pages
through **all** Entra users (~7,953 seen) and acquires a fresh MSAL token on
every audit, serialized **before** analysis. Sign-in data changes slowly, so
this is repeated expensive work.

### P2-6 — Audit table renders all rows into the DOM
`applyAuditFilters` / `renderRows` (`app/static/js/ui.js`) build one `<tr>` per
finding via `innerHTML` for potentially thousands of rows, re-render the whole
table on every filter keystroke, and run a fade-in animation per row.

### P3-7 — Static assets have no long-lived cache headers
`StaticFiles` serves JS/CSS with ETag/Last-Modified (304 works) but no
`max-age`. Assets are already cache-busted with `?v=`, so they can safely be
`immutable, max-age=1y` to remove revalidation round-trips.

### P3-8 — Config/clients rebuilt per request
`get_service()`, `get_audit_service()`, and `_get_audit()` re-read `config.yaml`
and rebuild objects on every request; audit calls also `reload_config()`.
Cheap individually, but it compounds with P0-1.

## Fix plan (prioritized)

### Phase 1 — History (kills the main slowdown)
1. **Add a history index.** Maintain `data/audit/index.json` (or a small SQLite
   db) with one compact record per job: `job_id, created_at, run_type, dry_run,
   source_files, target_ou, summary, row_count, issue_count`. Append in
   `save_job`; `list_jobs` reads only the index. Turns a ~556 MB parse into a
   few-KB read. Include a one-time migration that builds the index from existing
   files.
2. **Stop storing `rows` in the job JSON for audit/compare/remediate.** Keep the
   metadata + summary + issues in JSON; keep the full rows only in the results
   CSV (already written). `load_job` reads rows from the CSV when needed. This
   shrinks new JSONs from ~30 MB to a few KB. Add a migration/cleanup to strip or
   gzip the existing large JSONs.
3. **In-memory cache for the assembled list**, invalidated by the index file
   mtime, plus an `ETag`/`Cache-Control` on `/api/jobs` so an unchanged history
   returns `304`.
4. **Client-side history update.** After an action, prepend the returned job to
   the existing list instead of refetching the whole thing; reserve a full
   refresh for the explicit Refresh button.

### Phase 2 — Audit & Graph caching
5. **Cache the LDAP scan snapshot** with a short TTL (e.g. 10 min) keyed by
   `(search_base, exclude flags)` so audit→compare and repeat audits reuse one
   scan. Bump `paged_size` 500→1000 to cut round-trips.
6. **Cache the Graph sign-in snapshot** with a TTL (e.g. 30–60 min) and reuse the
   MSAL token cache; **run the Graph fetch concurrently** with the LDAP scan
   rather than serially.

### Phase 3 — Rendering & misc
7. **Virtualize / window the audit table** (render only visible rows, or
   "show more"), debounce the search filter, and only animate the first paint.
8. **`immutable` cache headers for `/static`** (we already version assets).
9. **Cache parsed `config.yaml`** by mtime and reuse a single `AuditLogger`.

### Phase 4 — Data hygiene
10. **Retention/archive** for `data/audit/` (cap count or age, optional gzip),
    and a note in the troubleshooting doc. Prevents the 556 MB → multi-GB drift.

## Suggested order of implementation
P0-1 + P0-2 + P0-3 together (Phase 1) deliver the bulk of the user-visible win
and shrink the data dir dramatically. Phase 2 targets large-audit latency.
Phase 3 smooths very large result sets. Phase 4 keeps it from regressing.

## Risk / compatibility notes
- Removing `rows` from JSON changes the on-disk shape. Keep `get_job` returning
  rows (read from CSV) so the current frontend keeps working unchanged, or move
  the UI to a paginated rows endpoint as a follow-up.
- The index must be rebuildable from the JSON/CSV files so a lost/corrupt index
  is self-healing.
- All caches need explicit invalidation (new job saved; TTL expiry) to avoid
  stale history or stale audit data.
