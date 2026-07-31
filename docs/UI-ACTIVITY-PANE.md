# UI plan — unified Activity pane

**Status:** implemented (phases 1–2 + minimize/expand mini-bar + collapsed log + Clear when done, 2026-07-17). Used across Import, AD Audit, Users, Jobs, Settings, and Name lookup for long-running work (live import, AD sync, cloud remediation, license assign, batch EXO fix).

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
3. **Append-only log** — short human-readable lines for milestones and errors (complements phases; survives until clear).
4. **Minimize without losing history** — collapses to a one-line mini-bar (Expand restores phases); **Clear** only after the run completes or errors.
5. **Single JS API** — all workspaces call the same helpers; no duplicate progress markup per tab.

## Non-goals

- Replacing audit job JSON / CSV reports (Activity pane is operational UX, not the system of record).
- Real-time server push (SSE/WebSockets) in v1 — client polls or awaits HTTP; SSE optional in phase 4.
- Removing toasts entirely — toasts remain for quick confirmation; Activity pane is for long runs.

---

## Layout (implemented)

```
┌─────────────────────────────────────────────────────────────┐
│ Header (AD pill, Sync pill)                                  │
├──────────┬──────────────────────────────────────────────────┤
│ Sidebar  │ ┌─ Activity mini-bar ──────────────────────────┐ │
│          │ │ ◉ Live import — Syncing… elapsed 42s [Expand] │ │
│          │ └──────────────────────────────────────────────┘ │
│          │ (Expand → phases + Log details; Clear when done) │
│          │ ┌─ Workspace content ──────────────────────────┐ │
│          │ │ …                                             │ │
│          │ └──────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘
```

**DOM IDs**

| Element | Purpose |
|---------|---------|
| `#activity-pane` | Container; `hidden` when idle; `.activity-pane-collapsed` = mini-bar only |
| `#activity-mini` / `#activity-mini-status` | One-line title + current phase/detail |
| `#activity-pane-title` | Run title (“Live import”, …) |
| `#activity-pane-phases` | Ordered list of phase rows |
| `#activity-log-details` / `#activity-pane-log` | Collapsed-by-default log |
| `#activity-pane-minimize` / `#activity-pane-expand` | Collapse ↔ restore |
| `#activity-pane-clear` | Remove finished activity from UI (does not cancel work) |

**JS API** (`ui.js`)

| Function | Use |
|----------|-----|
| `resetActivityPane(title, phases)` | Start a new run (expanded) |
| `setActivityPhase(id, state, detail?)` | Update step; auto-expand on error; auto-minimize ~2.5s after complete |
| `startActivityPhaseTimer(id, prefix)` | Update detail every 1s with elapsed |
| `stopActivityPhaseTimer()` | Clear timer when phase completes |
| `appendActivityLog(message, { level })` | Add log line; opens log on warning/error |
| `minimizeActivityPane()` / `expandActivityPane()` | Collapse to mini-bar / restore |
| `clearActivityPane()` | Clear finished UI |
| `hideActivityPane()` | Alias of clear — for dry-runs that never need the pane |
| `wireActivityPane()` | Bind Minimize / Expand / Clear |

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

### Phase 4 — polish (optional)

- Floating corner chip instead of top strip
- Header pill next to AD/Sync status
- Link mini-bar into Jobs for long cloud remediation

## The System rail owns global refreshes

The sidebar's System rail (`app/static/js/system-rail.js`) holds the snapshot and
server controls, and `refreshGlobalSnapshot()` is the only thing in the app that
re-fetches both directories. It drives this pane like any other long step: one
`fetch` phase, a summary on success, the error text on failure.

Screens that render snapshot-derived data subscribe with `onSnapshotRefreshed`
rather than refreshing themselves — that is how the Users directory grid and the
duplicate-ID table stay in step without each owning a button that silently costs
a full directory read.
