# UI plan — unified Activity pane

**Status:** phase 1–2 implemented (shared pane + import + license assign + cloud delete remediation progress); remaining phases planned  
**Related:** `app/static/js/ui.js`, `app/static/index.html` (`#activity-pane`)

## Problem

Operators run long, multi-step workflows (live import, AD sync, cloud alias audit, batch EXO fix, user create + license). Feedback today is fragmented:

| Channel | Issue |
|---------|--------|
| **Toasts** | Auto-dismiss (~4.5s); easy to miss during 10-minute sync waits |
| **Button labels** | Only show the current step; no history or timestamps |
| **Import-only progress** | Was buried inside the import form — invisible on other tabs |
| **Debug panel** | JSON dump at bottom of results; not operator-friendly |
| **Report history** | Shows completed jobs, not in-flight phases |

This caused confusion when preview finished quickly but live import appeared “stuck” on step 1.

## Goals

1. **One persistent pane** at the top of the main workspace, visible on **every tab** (Import, AD Audit, Users, Settings).
2. **Phased progress** — numbered steps with state (`pending` / `active` / `done` / `error` / `skipped`), timestamp when started, and a detail line (elapsed time, counts, server messages).
3. **Append-only log** — short human-readable lines for milestones and errors (complements phases; survives until dismiss).
4. **Dismiss without losing history** — optional: keep last run in session until replaced (phase 1: dismiss hides; phase 2: collapse to summary chip).
5. **Single JS API** — all workspaces call the same helpers; no duplicate progress markup per tab.

## Non-goals

- Replacing audit job JSON / CSV reports (Activity pane is operational UX, not the system of record).
- Real-time server push (SSE/WebSockets) in v1 — client polls or awaits HTTP; SSE optional in phase 4.
- Removing toasts entirely — toasts remain for quick confirmation; Activity pane is for long runs.

---

## Layout (implemented — phase 1)

```
┌─────────────────────────────────────────────────────────────┐
│ Header (AD pill, Sync pill)                                  │
├──────────┬──────────────────────────────────────────────────┤
│ Sidebar  │ ┌─ Activity pane (shared) ─────────────────────┐ │
│          │ │ M365 license assignment          [Dismiss]   │ │
│          │ │ ◉ 1. Verify accounts in Entra    12:52:18 PM │ │
│          │ │     Checking Entra — elapsed 42s              │ │
│          │ │ ○ 2. Assign Office A1 licenses               │ │
│          │ │ 12:52:18 — Job abc… waiting for Graph         │ │
│          │ └──────────────────────────────────────────────┘ │
│          │ ┌─ Workspace content (import / audit / users) ─┐ │
│          │ │ …                                             │ │
│          │ └──────────────────────────────────────────────┘ │
└──────────┴──────────────────────────────────────────────────┘
```

**DOM IDs**

| Element | Purpose |
|---------|---------|
| `#activity-pane` | Container; `hidden` when idle |
| `#activity-pane-title` | Run title (“Live import”, “Cloud alias audit”, …) |
| `#activity-pane-phases` | Ordered list of phase rows |
| `#activity-pane-log` | Timestamped log lines |
| `#activity-pane-dismiss` | Hide pane (does not cancel server work) |

**JS API** (`ui.js`)

| Function | Use |
|----------|-----|
| `resetActivityPane(title, phases)` | Start a new run; `phases = [{ id, label }]` |
| `setActivityPhase(id, state, detail?)` | Update step state |
| `startActivityPhaseTimer(id, prefix)` | Update detail every 1s with elapsed |
| `stopActivityPhaseTimer()` | Clear timer when phase completes |
| `appendActivityLog(message, { level })` | Add log line (`info` / `success` / `warning` / `error`) |
| `hideActivityPane()` | Dismiss |

Legacy aliases `resetImportProgress` / `setImportPhase` / `hideImportProgress` remain for gradual migration.

---

## Workspace migration map

### Phase 1 — done

| Workspace | Operation | Activity title | Phases |
|-----------|-----------|----------------|--------|
| **Import** | Live import (staged) | Live import | Create AD → AD Connect sync → Entra + license |
| **Import** | Assign M365 licenses (button) | M365 license assignment | Verify Entra → Assign licenses |
| **AD Audit** | Live Entra soft-delete (cloud remediation) | Live delete in Entra | Submit → Per-account Graph delete (polls job meta) |

### Phase 2 — AD Audit & remediation (partial)

| Operation | Phases |
|-----------|--------|
| AD hygiene scan | LDAP scan → Graph sign-in (optional) → Results |
| Full cloud audit | Entra Graph scan (cloud-only filter) → Results |
| Cloud alias audit | Entra Graph scan → EXO pre-check (if enabled) |
| Cloud alias batch fix | EXO session → Per-mailbox results |
| CSV compare | Parse CSV → LDAP compare |
| On-prem remediation move/disable | Dry-run or live batch |

**Audit findings table — visual enhancements**

| Enhancement | Status | Notes |
|-------------|--------|-------|
| Created / AD logon / M365 sign-in columns | done | `ui.js` `buildAuditRow`, CSV export |
| M365 sign-in on all finding types | done | `audit_analyze._finding` + Graph map |
| **Shade rows past stale threshold** | done | Yellow / orange / red by severity; unshaded = within threshold |
| Sort by last activity / category | planned | Header click or dropdown |
| Stale-only quick filter | planned | Toggle “hide recently active” |
| Row tooltips (full ISO timestamps) | partial | Date columns have `title` attributes |

Shading uses `summary.STALE_THRESHOLD_DAYS`. Rows **within** the threshold are unshaded. Past threshold: **yellow** (up to 1.5×), **orange** (1.5×–2×), **red** (2×+). **OU_SUMMARY** rows are never shaded.

**Implementation notes**

- Reuse `withLoading` + `resetActivityPane` at start of each handler in `app.js`.
- For scans with cached Graph: log “Using cached Entra list (N min)” via `appendActivityLog`.
- Cloud alias EXO pre-check: only when `exo_precheck_scan: true`; show sub-phase with batch N of M.

### Phase 3 — Users workspace (partial)

| Operation | Phases |
|-----------|--------|
| Manual create + sync + license | Plan → Create AD → Sync → Entra + license |
| Cloud check | Graph → EXO verify (optional) |
| Cloud alias fix (single user) | Plan → EXO script |
| Proxy heal | Dry-run or live heal |

Wire from `user-editor.js`; import shared API from `ui.js`.

### Phase 4 — Infrastructure sidebar (planned)

| Operation | Phases |
|-----------|--------|
| Force delta/full sync | Start → Wait for cycle (client poll, same as import) |
| Test connection / Discover OUs | Single phase with result |

Consider **not** opening full pane for sub-second actions — use toast only, or a one-line log entry.

---

## Backend alignment (optional enhancements)

| Enhancement | Benefit |
|-------------|---------|
| `POST /import` returns `phases[]` with timestamps | Replay in UI after refresh |
| `GET /jobs/{id}/progress` | Poll long jobs without holding HTTP connection |
| SSE `GET /api/activity/stream` | True live updates for EXO batches |
| Structured `issues[]` with `phase` field | Map server errors to Activity step |

Not required for phase 1–2; client-side phase tracking matches current REST model.

---

## Interaction rules

1. **New run replaces pane** — `resetActivityPane` clears phases and log.
2. **Errors mark phase `error`** — do not leave `active` spinning after HTTP failure.
3. **Toasts + Activity** — toast on completion; Activity holds detail.
4. **Tab switches** — pane stays visible until dismiss (operator can switch to Audit while sync runs).
5. **Concurrent runs** — disallow starting a second long run while pane has `active` phase (phase 2: disable buttons or queue).

---

## Testing checklist

- [ ] Live import 3 CREATE / 946 SKIP — create phase completes in seconds; sync shows elapsed.
- [ ] Assign licenses on job — Entra wait shows elapsed; log lines on success/failure.
- [ ] Dismiss hides pane; next run reopens.
- [ ] Switch to AD Audit tab during import sync — pane still visible.
- [ ] Failed import — create phase `error`, toast + log.

---

## References

- Import staged flow: `app/static/js/app.js` → `handleImport`
- License assign: `handleAssignLicenses`
- Server Entra wait: `ImportService.wait_for_created_users_in_entra`
- Performance: [PERFORMANCE.md](PERFORMANCE.md)
