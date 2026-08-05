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
| Live import, cloud remediation, license assign | Settings reload |
| EXO alias batch fix | Preview row counts |

## API (`ui.js`)

- `runWithActivity(title, phases, runner)` — standard wrapper for phased HTTP work.
- `setActivityIdleSummary(text)` — mini-bar text when idle.
- `updateActivityDockHeight()` — sync `--activity-dock-height` (ResizeObserver).
