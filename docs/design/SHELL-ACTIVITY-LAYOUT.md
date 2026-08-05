# Shell, activity dock, and density layout

**Status:** implemented (2026-08)

## Activity dock

- Lives at the bottom of the **main column** (`#app-main-workspaces` + `#activity-pane`), not fixed to the viewport.
- **Always visible** as a minimized strip when idle (`activity-pane-collapsed`).
- Expanded during long runs; auto-minimizes ~2s after success.
- `localStorage`: `warden.activityCollapsed`, `warden.activityIdleSummary`.
- CSS variable `--activity-dock-height` keeps toasts above the dock.

## Shell panes

- `shell-results` / `shell-source` panels are full-bleed frames (no panel padding).
- Content padding lives on `.shell-pane-body-pad` (density-aware).
- Sizes persist under `warden.shell.<workspace>.*` via `resize.js` / `shell.js`.

## Toast vs activity

| Use activity pane | Keep toast |
|-------------------|------------|
| AD / cloud / alias audits | Quick saves, copy, validation errors |
| CSV compare, on-prem remediation | AD connection test, OU discover |
| Live import, dry-run import, cloud remediation, license assign | Settings reload |
| EXO alias batch fix | Preview row counts |
| Users: disable/enable/delete, edit, heal, rename, create, migrate, cloud fix | Search hits, cloud check readout, manual EXO script hint |
| Directory bulk heal/disable/enable/delete | Copy TSV, filter acks |
| SSO document dispatch (all three screens) | — |

## Shell persistence

- Inspector width is restored from `warden.shell.<name>.inspector.cols` when `openInspector()` runs.
- First visit without a saved source width gets `minSourcePx` as the default.
- **Reset pane layout** (command palette) clears `warden.shell.*` and `warden.sidebarWidth.*`; reload to apply.

## API (`ui.js`)

- `runWithActivity(title, phases, runner)` — standard wrapper for phased HTTP work.
- `runJobActivity({ title, dryRun, work, after })` — two-phase job writes (apply/simulate → report).
- `logJobSummary(data, log)` — job id + summary counts in the activity log.
- `setActivityIdleSummary(text)` — mini-bar text when idle.
- `updateActivityDockHeight()` — sync `--activity-dock-height` (ResizeObserver).
