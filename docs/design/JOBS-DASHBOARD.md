# Future feature — Jobs workspace (job history dashboard)

**Status:** implemented (Phases 1–5 — Jobs tab, spreadsheet grid, filtered export, actions from selection, sidebar deep link, running badge + poll, `/api/jobs/stats`, job-index CSV export, side-by-side compare, gated job delete, column resize/reorder persistence. Deferred: per-column show/hide menu, list/grid virtualization — paging keeps the DOM small enough at current history sizes)  
**Tracked in:** #5 and #6  
**Related:** `app/audit/logger.py` (`_index.json`, row sidecars), `GET /api/jobs`, `GET /api/jobs/{id}`, sidebar `#job-history`, [PERFORMANCE.md](../PERFORMANCE.md), [UI-ACTIVITY-PANE.md](../UI-ACTIVITY-PANE.md)

## Problem

Every import, audit, remediation, cloud delete, alias fix, user edit, and license assign writes a job under `data/audit/`. Operators already have a **Report history** strip in the left sidebar, but it is not a real audit surface:

| Limitation today | Impact |
|------------------|--------|
| Cap of **50** jobs (API max **200**) | Older work disappears from the UI even when files still exist on disk |
| Tiny cards only (type + summary + CSV links) | Cannot filter, search, or compare runs without opening each job |
| Open-job jumps into Import / AD Audit workspaces | Context switch; large jobs may load empty tables (`include_rows` omitted) |
| No in-UI row browser for big jobs | Must download CSV / gunzip sidecar outside the app |
| No cross-job view | Hard to answer “how many soft-deletes this week?” or “which imports failed?” |
| Sidebar refresh after every mutation | Extra noise; history is secondary to the active workspace |

Operators need a dedicated **Jobs** workspace: fast to open, able to audit **all** retained history, and able to work results **entirely inside the UI** — including a spreadsheet-style report grid for review and actions (not “download CSV and open Excel”).

## Goals

1. **Dedicated workspace tab** — **Jobs** next to Import / AD Audit / Users / Settings.
2. **Very fast first paint** — list from `_index.json` only; no row payload until a job is selected.
3. **Full history in UI** — browse every job still retained under `data/audit/` (respect retention config; no silent 50-item cut-off in this workspace).
4. **Rich filtering & search** — by `run_type`, dry-run/live, date range, status keys in summary, source file / target OU text, job id prefix.
5. **Spreadsheet-style report grid** — Excel-like table of job rows: sticky headers, sortable columns, column filters, freeze identity columns, select cells/rows, copy/export selection — usable as the primary reporting surface.
6. **Actions from the grid** — checkbox multi-select + action bar (reuse existing remediation / license / alias APIs) without leaving Jobs; dry-run before live where those APIs already require it.
7. **Cross-job snapshot** — lightweight counts on the index (jobs by type, failed vs succeeded, recent activity) without scanning every sidecar.
8. **Keep sidebar history** as a compact “recent” strip (optional later: sync selection with Jobs workspace).

## Non-goals (v1)

- Replacing Activity pane for in-flight work (Jobs is for history + actions; Activity stays for live phases).
- Full Excel parity (formulas, pivot tables, multiple sheets, XLSX edit-in-place).
- Server-side analytics warehouse / SQL.
- Streaming log tails from Uvicorn.
- Multi-operator auth / shared remote history.
- Inventing new destructive Graph/LDAP operations that do not already exist as APIs.

---

## User experience (proposed)

### Workspace placement

Top nav tabs (order):

```
Import | AD Audit | Users | Jobs | Settings
```

Opening **Jobs** shows a two-pane dashboard (desktop). On narrow screens: list first, detail as a drill-in.

```
┌──────────────────────────────────────────────────────────────────────────┐
│ Jobs                                                                     │
│ Filters: [All types ▾] [Live|Dry|All] [From… To…] [Search…………] [Refresh] │
│ Snapshot: 184 jobs · 12 cloud delete · 3 failed · last 7d: 41            │
├──────────────────┬───────────────────────────────────────────────────────┤
│ Job list         │ Job header + summary badges + CSV downloads           │
│ ● Live delete    │ Action bar: [☐ 12 selected] Dry-run…  Live…  Export… │
│ ● Full cloud…    ├───────────────────────────────────────────────────────┤
│ ● Import live    │ Spreadsheet report (sticky hdr · sort · filter · ☑) │
│ …                │ ☑ | status   | display_name | mail      | details   │
│                  │ ☑ | DELETED  | Jane Doe     | j.doe@…   | Soft-del… │
│                  │ ☐ | FAILED   | …            | …         | Graph…    │
│                  │ … [« Prev] Page 3/26 [Next »]  Showing 100 of 2527  │
└──────────────────┴───────────────────────────────────────────────────────┘
```

Default focus after selecting a job: the **report grid** (not a JSON dump). Meta/issues stay in a compact header above the sheet.

### List pane (must stay snappy)

Each row from index meta only:

| Column | Source |
|--------|--------|
| Type | `run_type` + dry_run badge |
| When | `created_at` (relative + full tooltip) |
| Size | `row_count` / `issue_count` |
| Headline | Compact summary (e.g. `2527 DELETED`, `9 CREATED`) |
| Context | `source_files` or `target_ou` |

- Virtualize or window the list (same pattern as audit table windowing in PERFORMANCE.md).
- Default sort: newest first.
- Selection persists in `sessionStorage` so refresh keeps the open job.

### Detail header (compact)

1. **Title row** — human label (`runTypeLabel`), job id (copy), dry/live chip, created time.
2. **Summary badges** — reuse audit/import styling; hide `PROGRESS_*` unless running/failed.
3. **Issues** — expandable (collapsed by default).
4. **Extras** — `adsync` / `licensing` short blocks when present.
5. **File reports** — still offer CSV download (`results` / `summary` / `issues`) as backup to the in-UI sheet.

### Spreadsheet report grid (primary surface)

Treat the job’s rows like a **worksheet** operators can work in — inspired by Excel, implemented as a fast HTML/CSS grid (not an embedded Office control).

| Excel-like behavior | Jobs grid behavior |
|---------------------|--------------------|
| Sheet of rows/columns | One row per job event / finding; columns from `run_type` preset |
| Filter / AutoFilter | Per-column filter chips + global search; status/category dropdown |
| Sort | Click column header (asc/desc); server or client sort on current page / filtered set |
| Freeze panes | Sticky header + sticky checkbox + identity columns (mail / UPN / display_name) |
| Select rows | Checkbox column; select-all **on filtered set** (with “select all N matching” for multi-page) |
| Copy | Ctrl/Cmd+C copies selected rows as TSV (paste into Excel/Sheets) |
| Export | **Export filtered** → CSV of current filter (not only the original full job CSV) |
| Find | `/` or search box — substring across identity + details fields |
| Status colors | Cell/row tint by `status` / `category` (DELETED green-muted, FAILED rose, etc.) |

**Performance:** windowed/virtualized body (same idea as audit table). Page size default **100**, options 50/250. Never mount 3k `<tr>` nodes at once.

**Column presets** (examples — extend per type):

| `run_type` | Default columns |
|------------|-----------------|
| `import` / `preview` | status, action, suggested_action, display_name, sam, mail, upn, ext3, flags, messages |
| `cloud_audit` | category, display_name, mail, upn, cloud_id, last_sign_in, stale, cloud_only |
| `cloud_remediate` | status, display_name, mail, upn, cloud_id, details |
| `ad_audit` / `ad_compare` | category, display_name, sam, mail, dn, last_logon, details |
| `cloud_alias_*` | category, display_name, mail, upn, stale_alias, planned_alias, status |
| user editor jobs | status, action, dn/cloud_id, fields changed, details |

Operators can **show/hide columns** (saved in `localStorage` per `run_type`).

### Actions from the grid

Rows carry checkboxes with a **check-all box in the sheet header** that takes or clears the whole
page (half-ticked when the page is partly selected). Selection drives an **action bar** above the
sheet. Actions call **existing** APIs; Jobs is the front-end workbench, not a second remediation engine.

| Source job type | Typical selection | Actions offered |
|-----------------|-------------------|-----------------|
| `cloud_audit` | rows with `cloud_id` | Dry-run / live **soft-delete** (`POST /api/ad/remediate/cloud`), **restore** for SOFT_DELETED rows, **enable** for the rest (`POST /api/ad/users/enable-cloud`) |
| `cloud_remediate` | `FAILED` rows | **Retry delete** (same remediate API) |
| `cloud_alias_audit` | actionable alias rows | Dry-run / live **batch alias fix** |
| `ad_audit` / `ad_compare` | rows with DN | Dry-run / live **move** / **disable→DISABLED OU**, **enable→chosen OU** (`POST /api/ad/users/enable`), dry-run / live **delete** (`POST /api/ad/users/delete`) |
| `ad_remediate` | the rows a retire run just disabled | **Enable→chosen OU**, undoing that run from the report that made it |
| `import` (live) | — (job-level) | **Assign licenses** for CREATED (`POST /api/jobs/{id}/assign-licenses`) |
| Any | filtered rows | **Copy TSV**, **Export filtered CSV**, **Open in Users** (lookup by mail/id) |

Rules:

- Confirm + dry-run defaults match AD Audit / cloud remediation UX.
- Live actions open Activity pane progress (same as today); on completion, offer **reload this job** or **open the new remediation job** in Jobs.
- Multi-page “select all matching filter” must send **ids/keys** (or re-query filter server-side), not only the current page’s checkboxes.
- Disabled for rows missing required keys (no `cloud_id` / no DN).
- **AD enable** brings its **Restore to** select with it — the same list the Directory offers, from
  the same module, so an operator does not meet two different lists. The report that disabled a
  batch is the best place to undo it, since the rows are already the ones that moved.
- **AD delete** carries its own gates on top of the run type: the `ad.delete` permission, the
  `remediation.allow_account_delete` switch, and typed `DELETE`. When a gate is closed the button
  stays visible but disabled and names the gate on hover — an audit row is exactly where an operator
  looks for it, so silently omitting it read as a broken build. Its report (`run_type: ad_delete`)
  exports in the remediation CSV shape, so the DN and the per-account `details` survive the export.

The action bar grows with the run type, and an AD report now carries disable, enable with an OU
picker, and delete. On a 720px-tall screen the wrapped bar squeezed the grid to nothing, so the
report sheet keeps a 12rem floor (`.jobs-sheet-wrap` in `styles.css`) and the detail column scrolls
below it. That floor is hand-written CSS rather than a Tailwind utility on purpose: the vendored
build is scanned at build time, so an arbitrary-value class added afterwards is inert.

### Snapshot strip (index-only)

Computed client-side or via a tiny `/api/jobs/stats` from the same index:

- Total jobs retained
- Counts by `run_type`
- Count with `FAILED` / non-zero `issue_count`
- Jobs in last 24h / 7d
- Optional: active cloud remediation job id (reuse `/api/ad/remediate/cloud/status`)

No Graph/LDAP calls.

---

## Job types to support

All existing `run_type` values (extend as new ones appear):

| `run_type` | Label (UI) |
|------------|------------|
| `preview` | Preview |
| `import` | Dry run / Live import |
| `ad_audit` | AD audit |
| `ad_compare` | CSV compare |
| `ad_remediate` | AD remediation |
| `cloud_audit` | Full cloud audit |
| `cloud_remediate` | Cloud remediation (soft-delete) |
| `cloud_alias_audit` | Cloud alias audit |
| `cloud_alias_batch_fix` | Cloud alias fix |
| `user_create` | Create user |
| `user_edit` / heal / rename / cloud_* (as present) | User editor actions |

Detail column maps should live in one JS module (`jobs-dashboard.js` or `ui.js` helpers) keyed by `run_type`.

---

## Backend design

### What already works

- `_index.json` + mtime cache → cheap list
- `{job_id}.json` meta + `{job_id}-rows.json.gz` sidecars
- `GET /api/jobs?limit=` (ETag)
- `GET /api/jobs/{id}?include_rows=false` for meta-only
- CSV report download endpoints

### Gaps to close

| Gap | Proposal |
|-----|----------|
| List capped at 200 | `GET /api/jobs` raise max (e.g. **5000**) for Jobs workspace; or dedicated `GET /api/jobs/history` with `limit`/`offset` and default high |
| No server filter | v1: filter **client-side** on full index payload (index is small). v1.1: query params `run_type`, `dry_run`, `q`, `since`, `until` if index grows huge |
| Large row sets | `GET /api/jobs/{id}/rows?offset=0&limit=100&status=&q=` — stream/slice from gzip sidecar without loading full job into Import/Audit UI |
| Stats | Optional `GET /api/jobs/stats` aggregating `_sorted_items()` (O(n) on index only) |
| Running jobs | Surface `PROGRESS_STATUS` from meta in list (badge “running”) |

### Suggested API additions

```
GET /api/jobs?limit=5000&offset=0          # or keep /jobs and raise le=
GET /api/jobs/stats                         # optional snapshot

GET /api/jobs/{job_id}/rows
    ?offset=0&limit=100
    &status=DELETED          # equality on row.status or row.category
    &q=smith                 # substring on identity + details fields
    &sort=mail               # optional column key
    &order=asc|desc
→ { job_id, total, offset, limit, rows: [...], columns?: [...] }

GET /api/jobs/{job_id}/export
    ?status=&q=&format=csv   # filtered export for “Export filtered” (stream CSV)
→ text/csv attachment
```

Action endpoints: **reuse** existing `POST /api/ad/remediate`, `/remediate/cloud`, `/remediate/cloud-alias`, `/jobs/{id}/assign-licenses` — Jobs UI builds the same action payloads AD Audit already builds from selected rows.

Implementation notes:

- Prefer **not** decompressing the whole sidecar into memory on every page if avoidable; for v1, loading gzip once per request and slicing in Python is acceptable for ~few MB sidecars (measure on largest cloud_remediate jobs).
- Cache decompressed rows in-process with TTL keyed by `(job_id, mtime)` only if profiling shows need (keep simple first).
- Filtered export should apply the same filter logic as `/rows` so the sheet and the CSV match.
- For “select all N matching,” either return stable `row_key`s from `/rows` or accept filter params on a future bulk endpoint; v1 can require exporting keys from paged fetches until a `keys_only=true` mode exists.

### Retention

Jobs workspace shows whatever retention keeps (`reports.retention_max_jobs` / `retention_max_age_days`). Document clearly: “dashboard = retained jobs on this host,” not a permanent archive. Settings UI already exposes retention — link from Jobs empty state.

---

## Frontend design

### Files

| File | Role |
|------|------|
| `app/static/index.html` | Tab + `#workspace-jobs` layout |
| `app/static/js/jobs.js` (new) | List, header, spreadsheet grid, selection, action bar |
| `app/static/js/api.js` | `fetchJobs`, `fetchJobMeta`, `fetchJobRows`, `exportJobRows`, `fetchJobStats` |
| `app/static/js/ui.js` | `setWorkspace('jobs')`, shared badges / escape / TSV copy helpers |
| `app/static/js/app.js` | Wire tab; optional: sidebar click → open Jobs detail |
| CSS (existing or small jobs block) | Sticky thead, frozen columns, compact cell padding (sheet feel) |

### Performance rules (non-negotiable)

1. First paint: **index list only** (one `/api/jobs` or `/api/jobs/stats` + list).
2. Selecting a job: **meta** (`include_rows=false`) then **first page of rows**.
3. Never call full `GET /api/jobs/{id}` with rows for jobs with `row_count > 200` from this workspace.
4. Virtualize list if > ~150 visible cards; **window/virtualize the spreadsheet body**.
5. Debounce search / column filters (150–250 ms).
6. Clipboard copy and filtered export must not force-load all pages into the DOM (prefer server export or batched fetch).

### Sidebar coexistence

- Keep **Report history** for last ~20–50 jobs as a quick jump.
- Clicking a sidebar item can `setWorkspace('jobs')` + select that `job_id` (better than jumping into Audit with empty rows for large cloud deletes).
- Or keep current behavior for small import/audit jobs and route large `cloud_remediate` / `cloud_audit` into Jobs — decide in phase 2.

---

## Safety & privacy

- Job JSON and rows contain **PII** (same as today’s history). Jobs workspace stays localhost-bound like the rest of the app.
- Grid **actions** are write operations — same confirms / dry-run defaults as AD Audit; never silent live deletes.
- Clipboard and filtered CSV exports leave the browser; treat like downloading today’s report CSVs.
- Do not dump full row payloads into the Activity pane log.

---

## Testing

| Area | Tests |
|------|-------|
| Rows paging / sort / filter | Unit: AuditLogger slice helper returns correct window + total |
| Filtered export | CSV row count matches filter |
| Action payload build | Selected cloud_audit rows → same shape as AD Audit remediate |
| List limit | API accepts high limit; ETag still works |
| Regression | Existing `list_jobs` default 50 for sidebar unchanged |

Manual: open a multi-thousand-row `cloud_remediate` job; filter `FAILED`; select rows; copy TSV into Excel; retry delete dry-run from Jobs.

---

## Implementation phases

### Phase 1 — Workspace shell + full index list (fast win)

- Add **Jobs** tab and layout (list + detail header).
- Load all index jobs (raised API limit or new endpoint).
- Filters: run_type, dry/live, text search on id/files/ou/summary keys.
- Meta + issues + full-job CSV links; snapshot strip.
- Placeholder for the report grid.

### Phase 2 — Spreadsheet report grid

- `GET /api/jobs/{id}/rows` with offset/limit/status/q/sort.
- Sticky header, column presets, show/hide columns, status colors.
- Checkbox selection (page + “select all matching” plan).
- Copy selection as TSV; **Export filtered** CSV endpoint.
- This phase delivers “in-UI reporting like Excel” for review.

### Phase 3 — Actions from the grid

- Action bar wired to existing remediate / alias-fix / assign-licenses APIs.
- Confirms + Activity pane for live runs; refresh or jump to new job when done.
- “Open in Users” for a single selected identity.

### Phase 4 — Polish & integration

- Sidebar → Jobs deep link (especially large jobs).
- Running-job badge + poll while `PROGRESS_STATUS=running`.
- Optional `/api/jobs/stats`.
- Document in AGENTS.md / README; mark this doc **implemented**.

### Phase 5 (optional later)

- Job-index export (list of jobs as CSV).
- Compare two jobs side-by-side (summary diff).
- Delete job from UI (gated confirm).
- Column resize / reorder persistence beyond show/hide.

---

## Open questions

1. **Sidebar behavior:** replace open-in-Audit with open-in-Jobs for all types, or only when `row_count` is large?
2. **Default page size** for the sheet: 50 vs 100 vs 250?
3. Should **preview** jobs appear by default, or hide behind “Show previews”?
4. **Select-all matching** across pages: required in Phase 2, or Phase 3 with actions?
5. Prefer **native HTML grid** (lighter, matches app) vs a small grid library for freeze/sort — default recommendation: native + virtualize to avoid dependency weight.

---

## Success criteria

- Jobs tab opens and shows **all retained** jobs within ~300 ms on the current audit directory size (index-backed).
- Operator can open a large job, work it like a sheet (filter, sort, select, copy to Excel), and run an allowed action **without** leaving the UI or hunting CSV files.
- Filtered export matches what the grid shows.
- No full-corpus JSON parse on list; no 30 MB browser payloads for the sheet.
- Activity pane and in-flight cloud remediation remain unaffected.

---

## Related

- [PERFORMANCE.md](../PERFORMANCE.md) — index + gzip sidecars (foundation for this feature)
- [UI-ACTIVITY-PANE.md](../UI-ACTIVITY-PANE.md) — live progress vs historical Jobs
- [TROUBLESHOOTING.md](../TROUBLESHOOTING.md) — “checking a past import”
- `data/audit/_index.json` — source of truth for the list pane
