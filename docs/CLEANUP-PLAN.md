# Warden cleanup plan

A multi-session backlog of oddities, dead code, duplication and UI work found by
sweeping the whole tree on 2026-07-31. Every claim below was verified against the
code at commit `7e60c93`; file:line references are from that commit.

This document is the working memory for the cleanup. It is meant to be picked up
cold by a session with no conversation history.

---

## How to use this plan

**Resume protocol — do this first in every session:**

1. `git log --oneline -5` and read the top of this file's changelog (bottom of the doc).
2. Pick the lowest-numbered unchecked task in the current workstream.
3. Do the task. Tick its box **in the same commit as the change**, and add a
   changelog line. The plan and the code never drift.
4. Run the gate (below) before committing.

**The gate — every commit must pass:**

```bash
python -m pytest -q          # 1349 passed, 1 skipped expected (see below)
```

That count assumes **Playwright is installed**. Without it, six browser modules
skip as one line each and 132 checks never run — including the consent-dialog
suite, which exists to catch a dialog that resolves as consent when the operator
pressed Escape. `pip install playwright` locally; W6-5 is the CI half.

For UI tasks, additionally load `http://127.0.0.1:8080`, switch **both** palettes
(Warden Midnight, MVSU Valley) and **both** modes (light, dark), and confirm the
touched screen in all four combinations. Most of the visual bugs in W3 exist
precisely because that check was skipped.

**Ordering rule:** W1 is the headline request and ships first. W2 is pure deletion
and is safe to interleave any time. W3 must land before any large markup edit,
or the edit will be rewritten twice. W4/W5 are refactors — do them only when the
workstream ahead of them is clean, because they touch a lot of lines.

**Scope rule:** business rules in `AGENTS.md` ("Business rules — do not change
without user approval") are off limits. Nothing in this plan changes AD write
behaviour, the reconcile decision table, or the import defaults. If a task looks
like it does, stop and ask.

**Enforcement rule — added 2026-08-09, and the most important line in this
section.** Every de-duplication task must answer *"what stops this coming back?"*
before its box is ticked. The evidence is in this plan's own record: the W4/W5
fixes that stayed fixed all shipped with a check — `build_themes.py --check` for
the palettes, the `?v=` literal test for cache-busting, `COMMIT_BUTTON_IDS`
versus the `-dry-btn` naming convention, the arbitrary-Tailwind-class test. The
ones that shipped on discipline alone came back: W4 closed on 2026-07-31 and
`ui.js` had a fourth copy of the gate-paint body within a month (W4-9), written
by copying a neighbour, which is the correct instinct and still leaves a fourth
copy.

A cleanup workstream is a snapshot. New features re-introduce duplication in
exactly the shape you just cleaned, because the neighbour is the best available
example of how this codebase does things. So an acceptable answer is a test, a
generator, or a naming convention a test can read. "We'll remember" is not one,
and a task whose only answer is "we'll remember" should say so out loud rather
than be ticked silently.

---

## Workstream W1 — Persistent operator controls (the headline)

**The complaint:** *Restart server* and *Refresh snapshot* are used constantly but
each is buried inside a different workspace.

**The evidence, and why it's worse than it looks:**

- `Restart server` lives at `app/static/index.html:1191`, inside the **Settings**
  workspace, inside a `<fieldset>`, below the Appearance block. Reaching it costs
  a workspace switch and a scroll — and it throws away whatever workspace you were in.
- `Refresh snapshot` lives at `app/static/index.html:576`, inside the **Users**
  workspace, inside the *Duplicate campus IDs* panel — a panel that is `hidden` by
  default (`index.html:571`). So the control for a **global** resource is behind
  a sub-view of a sub-view.
- The snapshot is explicitly app-wide. `app/services/snapshot_service.py:1-15`
  calls it "one dated view of both directories" that "screens read and show its
  age", and `ad_audit_service.py`, `directory_service.py` and the duplicates view
  all read the same singleton. A global resource with a control in one leaf view
  is a layout bug, not a preference.
- Worse, **three different controls silently do the same expensive global refetch
  under three different labels**, and a fourth and fifth reuse the word "Refresh"
  for something cheap and local:

  | Control | id | Actual effect |
  |---|---|---|
  | "Refresh snapshot" button | `ue-dup-refresh-btn` (`index.html:576`) | Global AD+M365 refetch |
  | "Refresh" button (Users → Directory) | `ue-dir-refresh-btn` (`index.html:477`) | **Global AD+M365 refetch** |
  | "Refresh cache" checkbox (AD Audit) | `audit-refresh-cache` (`index.html:342`) | **Global AD+M365 refetch** |
  | "Refresh" button (Jobs) | `jobs-refresh-btn` (`index.html:997`) | Reloads the job list — cheap, local |
  | "Refresh" link (sidebar history) | `refresh-history` (`index.html:128`) | Reloads history — cheap, local |

  Only one of the three expensive ones tells you it is expensive, and only one
  (`renderSnapshotAge`, `user-editor.js:1202`) shows the resulting age.

- The plumbing for the fix already exists and is **unused**: `GET /api/snapshot`
  (`routes.py:503`) returns age + contents, and `fetchSnapshotStatus()`
  (`api.js:670`) is defined with zero callers. Someone built the pieces for a
  global readout and never mounted it.

**The design — a persistent System rail.**

Put both controls in a sticky footer block at the bottom of `#app-sidebar`,
outside the scroll region, present in every workspace:

```
┌─ sidebar ────────────────┐
│ Workspace   …            │
│ Directory   …            │
│ Azure AD Connect  …      │
│ Report history  (scrolls)│
├──────────────────────────┤  ← sticky, never scrolls away
│ ◷ Snapshot  14m · AD+M365│
│                [Refresh] │
│ ⏻ Server    up 2h · #1234│
│                [Restart] │
└──────────────────────────┘
```

Not the header: it already carries three theme buttons, three pills and Sign out
(`index.html:47-63`) and has to survive narrow widths. The sidebar has vertical
room, is on screen in every workspace, and cannot be collapsed below 160px
(`resize.js:134`, `minPx: 160`) — so the rail is always visible by construction.

**Tasks**

- [x] **W1-1** Add the sticky System rail container to `#app-sidebar`
      (`index.html:69-140`). Restructure so the nav groups + Report history sit in
      the scrolling region and the rail is a `shrink-0` sibling below it. Keep the
      existing Activity-bar footnote (`index.html:137`) — move it above the rail.
- [x] **W1-2** Snapshot chip. Poll `GET /api/snapshot` via the already-written
      `fetchSnapshotStatus()` on load, after any refresh, and on workspace switch.
      Render age + whether M365 is present, reusing the vocabulary already in
      `renderSnapshotAge` (`user-editor.js:1202-1215`). Amber when M365 is missing
      (that rule already exists at `user-editor.js:1215`); amber when older than
      the staleness threshold.
- [x] **W1-3** Move the Refresh action into the rail. Extract one
      `refreshGlobalSnapshot()` that shows the Activity pane, calls
      `refreshSnapshot()`, updates the chip, and re-renders whichever workspace is
      open. `ue-dup-refresh-btn` becomes a thin caller of it, not the owner.
- [x] **W1-4** Server chip + Restart in the rail. Reuse `refreshServerStatus()`
      (`app.js:261`) and `handleServerRestart()` (`app.js:272`) verbatim — the
      confirm-phrase flow at `app.js:273-278` is good and must not be weakened.
      Keep the Settings copy too (it explains *why* restart exists); the rail is
      the shortcut, Settings stays the documentation.
- [x] **W1-5** Unify the refresh vocabulary. **Done, but not as planned — the
      plan was wrong about `audit-refresh-cache`.** It does not only refresh the
      snapshot: it also sets `ttl=0` on the Graph audit cache (cloud audit, cloud
      alias audit) and on the AD scan cache (source-vs-AD compare). The rail owns
      none of those, so dropping it would have removed the only way to force a
      fresh Graph pull. Outcome:
      - `ue-dup-refresh-btn` — **removed**; the rail owns it.
      - `ue-dir-refresh-btn` — **removed**; it did exactly one global snapshot
        refresh behind a label that implied a local one.
      - `audit-refresh-cache` — **kept, relabelled** "Fresh pull (bypass all
        caches)" with a title naming all three caches and saying it is slow.
      - `jobs-refresh-btn`, `refresh-history` — untouched; genuinely cheap.
- [x] **W1-6** Keyboard access — **decided: no shortcut.** `Ctrl/Cmd+Shift+R`
      is the browser's hard-reload and cannot be taken. The complaint was
      navigation cost, and the rail removes that entirely: both controls are one
      click from anywhere. A shortcut would save a click on Refresh and add a
      misfire path to Restart, which signs out every operator. Not worth it.
- [x] **W1-7** Update `AGENTS.md` UI section and `docs/UI-ACTIVITY-PANE.md` to
      describe the rail as the home of global state.

**Acceptance:** from any workspace, with no scrolling and no workspace switch, an
operator can see how old the shared directory snapshot is and refresh it, and can
see whether the server is up and restart it. No control anywhere else triggers a
global refetch without saying so.

---

## Workstream W2 — Dead code (pure deletion, zero risk)

Each item below was confirmed to have **no callers anywhere** in `app/`, `tests/`,
`scripts/` or `docs/`.

- [x] **W2-1** Delete three `@deprecated` no-op shims in `app/static/js/ui.js:507-521`:
      `resetImportProgress`, `setImportPhase`, `hideImportProgress`. They forward to
      the Activity-pane functions and nothing imports them — the old import-progress
      system is fully gone.
- [x] **W2-2** Delete `clearUserUrl()` (`app/static/js/user-editor.js:188`) — exported,
      never imported.
- [x] **W2-3** Delete `getAuditUiMode()` (`app/static/js/ui.js:1309`) — exported,
      never imported.
- [ ] **W2-4** *Do not delete* `fetchSnapshotStatus()` (`api.js:670`) even though it
      is also uncalled — **W1-2 consumes it**. Listed here so a future sweep doesn't
      remove it out from under W1.
- [x] **W2-5** Delete `scripts/_patch_html.py`. It is a one-off migration that
      string-matches a `<head>` block containing `cdn.tailwindcss.com` and
      `styles.css?v=17`. The current head (`index.html:3-26`) has neither, so the
      script cannot match anything and can only ever no-op or crash.
- [x] **W2-6** Python helpers with no callers — delete each after one final
      `grep -rn` to confirm nothing new references them:
      - `cached_scan_age_seconds` — `app/services/ad_audit_service.py:45`
      - `clear_cloud_alias_cache` — `app/services/cloud_alias_service.py:29`
      - `lookup_checker` — `app/ad/client.py:1040`
      - `records_to_dicts` — `app/ad/audit_analyze.py:256`
      - `suffix_email` — `app/transform/names.py:91`

      Judgement call on the last one: `suffix_email` sits beside the live
      `suffix_sam` logic. If it reads as a deliberately-kept sibling of a business
      rule, leave it and add a one-line comment saying it is unused-on-purpose.
      Silence is the problem, not the function.
- [x] **W2-8** Six imports in `app.js` that were never called — `waitForAdSyncCycle`,
      `getRowsForImport`, `getSelectedAuditRows`, `updateAuditSelectionCount`,
      `updateAssignLicensesButton` (plus `readBootId`, orphaned by W1-4). **Removed
      with W1.** Their *exports* in `ui.js`/`api.js` may now be dead too — check
      before deleting, `getRowsForImport` especially.
- [ ] **W2-7** CSS with no users in `app/static/styles.css`: `panel-warn`,
      `shimmer` (+ the whole "Loading shimmer (optional, for skeletons)" block at
      `styles.css:790`), `feedback-success-surface`, `feedback-danger-surface`.
      **Verify each by hand first** — several classes in this file are built
      dynamically (`` `status-${key}` `` at `ui.js:594`, `` `status-pill-${state}` ``
      at `ui.js:561`), so a naive grep reports false positives. `status-*` and
      `status-pill-*` are live; do not touch them.

---

## Workstream W3 — The palette compatibility layer (the biggest visual liability)

**What it is:** `app/static/styles.css:1081-1186` is a ~100-line block that
remaps Tailwind's literal colour utilities onto semantic theme tokens using
substring attribute selectors and `!important`:

```css
.theme-text-dim, [class*="text-slate-400"] { color: var(--text-dim) !important; }
.theme-accent,   [class*="text-sky-"]      { color: var(--accent)   !important; }
```

**Why it exists:** the markup carries **489 hardcoded palette utilities**
(356 in `index.html`, 80 across the JS, plus the rest) written against the
original slate/sky design, and the theme system arrived later. The layer is a
retrofit that lets two palettes work without rewriting the markup.

**Why it has to go:**

1. **It is already visibly broken.** `violet-*` is not in the map — grep
   `violet` in `styles.css` returns nothing. So `#ue-auth-phone-panel`
   (`index.html:915`) and `#ue-pilot-panel` (`index.html:955`) render **purple**
   under the MVSU Valley green-and-gold palette. Two panels that ignore the theme.
   This is the class of bug the layer guarantees: any utility someone adds that
   isn't in the map silently escapes theming.
2. **`[class*=...]` is a substring match.** `[class*="text-slate-300"]` also
   matches `hover:text-slate-300`, `group-hover:text-slate-300`, and
   `md:text-slate-300` — so hover and responsive variants get flattened to the
   base colour. `#refresh-history` (`index.html:128`) declares
   `text-sky-400 hover:text-sky-300`; both arms collapse to `var(--accent)` and
   the hover state does nothing.
3. **Every rule is `!important`**, so nothing downstream can override it without
   escalating, which is how you get a third layer.

**Strategy — incremental, one region at a time. Never a big-bang rewrite.**

- [x] **W3-1** Fix the violet leak immediately as a standalone change. Add
      `--accent-alt` / `--accent-alt-soft` tokens to both palette JSONs and
      `boot.js` `TOKEN_KEYS`, and convert the two violet panels to semantic
      classes. Smallest possible fix for the most visible bug. Ship this first.
- [ ] **W3-2** Write down the target vocabulary in a comment block at the top of
      `styles.css`: which semantic class replaces which utility family
      (`text-slate-400` → `.theme-text-dim`, etc.). The map already exists implicitly
      in the compat layer — make it the spec instead of the workaround.
- [ ] **W3-3** Migrate the **header + sidebar** markup (`index.html:33-145`) to
      semantic classes. Smallest region, and W1 is already editing it — do W3-3
      immediately after W1 lands so the new rail is born clean.
- [ ] **W3-4** Migrate the **Settings** workspace (`index.html:1150-1490`).
- [ ] **W3-5** Migrate the **Users** workspace (`index.html:471-990`) — the largest
      region, expect it to be its own session.
- [ ] **W3-6** Migrate **Import**, **AD Audit**, **Jobs**.
- [ ] **W3-7** Migrate the JS-generated markup (80 utility hits across
      `ui.js`, `jobs.js`, `user-editor.js`, `directory.js`).
- [ ] **W3-8** Delete the compatibility layer. Then re-run `npm run build:css` —
      Tailwind's content scan will drop the now-unreferenced colour utilities and
      `vendor/tailwind.css` should shrink noticeably. That size drop is the proof
      the migration is complete.

**Per-step acceptance:** the migrated region looks identical under Warden Midnight
dark (the palette it was designed in) and now also correct under MVSU Valley and
under light mode. Check all four before ticking.

---

## Workstream W4 — Duplicated logic

**Frontend**

- [x] **W4-1** `escapeHtml` is defined twice: exported at `ui.js:1068`, and a
      private copy at `user-editor.js:46`. Import the shared one. Two independent
      HTML-escaping implementations in an app that renders directory data into
      `innerHTML` is a correctness risk, not just tidiness — confirm the two bodies
      are actually equivalent before collapsing them, and if they differ, the
      stricter one wins.
- [x] **W4-2** `debounce` defined twice — `app.js:110` and `name-lookup.js:29`,
      both `ms = 180`. Move to a shared module.
- [x] **W4-3** Relative-age formatting is reimplemented at least four times with
      four different vocabularies:
      - `directory.js:93` `formatCacheAge` → `"14 min ago"` / `"2 h ago"`
      - `user-editor.js:1210` → `"14m ago"` / `"2h ago"` / `"just now"`
      - `ui.js:297` → `"3d ago"`
      - `user-editor.js:1196` → `"today"` / `"3d ago"`

      One `formatRelativeAge()`, one vocabulary. W1-2 needs this anyway — the rail
      chip must not invent a fifth dialect.
- [x] **W4-4** Checked — **not a duplicate, left alone.** `formatWhen` renders a
      full `toLocaleString()` for the Jobs grid where the exact time matters;
      `formatJobWhen` renders a compact `"Jul 31, 1:07 PM"` for the narrow sidebar
      history. Same input, deliberately different output. Merging them would have
      broken one of the two layouts.

**Backend**

- [x] **W4-5** `_ad_client()` is copy-pasted into **six** services —
      `ad_audit_service.py`, `import_service.py`, `remediation_service.py`,
      `snapshot_service.py`, `student_pilot_migration_service.py`,
      `user_editor_service.py`. Five are byte-identical; `snapshot_service.py`
      differs only in string wrapping. Extract one `build_ad_client(config, settings)`.
      Six copies of the credential check means a fix to the error message reaches
      one screen and not the other five.
- [x] **W4-6** `_graph_client()` duplicated across five services in two signatures
      (`-> GraphDirectoryClient` and `-> GraphDirectoryClient | None`). Unify —
      the nullable/non-nullable split is the interesting part; resolve it explicitly
      rather than keeping both.
- [x] **W4-7** `reload_config()` — ten identical implementations, each doing
      `load_yaml_config(project_root() / "config.yaml")`. Ten separate disk reads
      of the same file, and they can observe **different** contents if config is
      saved mid-request. A shared `ConfigBackedService` base (or a cached loader
      invalidated on save) fixes both the duplication and the consistency hole.
- [x] **W4-8** Theme palette data is stored **three** times: `warden-midnight.json`
      + `mvsu-valley.json`, again inline in `themes/boot.js:3`, and the mode/legacy-key
      resolution logic is written a third time inline in `index.html:8-21` while
      also living in `theme-manager.js:4-7`. `tests/test_themes.py:51` asserts
      boot.js matches the JSON — so today a test is the only thing keeping three
      hand-synced copies aligned. Add `scripts/build_themes.py` that generates
      `boot.js` from the JSON, and have the test assert the generated file is
      up to date instead of asserting hand-sync.

**Found after W4 closed** *(added 2026-08-09 — see the Enforcement rule above;
these are the workstream's own best evidence for it)*

- [x] **W4-9** **Done 2026-08-13.** **The gate-paint body was written four times in
      `ui.js`**, plus a fifth variant inline. `applySsoSendGate` (:126), `applyCommitGate` (:261),
      `applyPermissionGate` (:295) and `applyAccountDeleteGate` (:320) all end in
      the identical four lines — `disabled`, `opacity-50`, `cursor-not-allowed`,
      `title` — and `applyCommitGates` (:205, plural) repeats the same idea in its
      loop. **Only the computation of `reason` differs; the painting is
      copy-paste.** Extract `paintGate(button, reason, enabledTitle)` and have all
      five call it.

      Low risk and quick, but note *when* it appeared: `applySsoSendGate` arrived
      with the SSO dispatch feature, after W4 was closed, written by copying a
      neighbour. Ticking this without a guard buys a month. The guard is cheap —
      a test asserting that `cursor-not-allowed` appears exactly once in `ui.js`
      says "there is one painter" in a form that CI can read.

      **Done as described.** `paintGate(button, reason, enabledTitle)` in `ui.js`;
      all five call it, and `applyCommitGate` is now two lines. **What stops it
      coming back:** `test_there_is_exactly_one_gate_painter` in
      `tests/test_frontend_wiring.py`, which counts `cursor-not-allowed` across
      every module under `app/static/js/` and requires exactly one, in `ui.js`.
      It reads the whole tree rather than that one file, because the next copy is
      as likely to be written in a new module as in this one.
- [x] **W4-10** Checked — **not collapsing, and the reasoning is the point.**
      Fifteen handlers across `user-editor.js` and `app.js` share one
      choreography: build the payload → `confirmAction` → recurse on `DRY_RUN` →
      `withLoading` → `runJobActivity` → open the job report. `directory.js` and
      `jobs.js` carry their own variants. It is the largest repeated shape in the
      frontend and it should stay repeated.

      What varies between the fifteen is not boilerplate — it is the typed
      phrase, the tier, the notes, and the `after` behaviour, which are precisely
      the safety-relevant parts. A generic `runConfirmedAction()` taking a dozen
      options would move that variation into a config object where it reads
      worse, and the comments explaining *why* delete warns about the AD Recycle
      Bin while enable warns about the DISABLED OU would have nowhere to live.
      The duplication buys locality on the paths where a mistake disables 400
      accounts or mails 400 students.

      The test for whether a shape *should* collapse is `sso-dispatch.js`: it
      earned its extraction because three screens were doing the **identical**
      thing, down to the confirmation text. Where the thing genuinely differs,
      three readable copies beat one parameterised one. Same judgement as W4-4.

---

## Workstream W5 — Structural / maintainability

- [x] **W5-1** **Cache-bust versions are hand-maintained in 14 places.**
      `index.html` versions `boot.js?v=2`, `styles.css?v=27`, `tailwind.css?v=1`,
      `app.js?v=77`; `app.js:36-98` then versions each of its nine imports
      separately (`api.js?v=37`, `ui.js?v=51`, `user-editor.js?v=23`, …). Static
      assets are served `max-age=31536000, immutable` (`main.py:112-116`). So
      **forgetting one bump pins that module in every operator's browser
      permanently**, against freshly-restarted server code — a silent, confusing
      failure mode. Someone has bumped `app.js` 77 times by hand.
      Fix: compute the token from file mtime or content hash at startup and inject
      it, or serve `index.html` through Jinja2 (already a dependency) with a
      generated asset map. Delete all 14 literals.
- [ ] **W5-2** `app/static/index.html` is 1498 lines holding five workspaces. Split
      into Jinja2 partials (`templates/workspaces/*.html`) served by the existing
      `index()` handler at `main.py:129`. Pairs naturally with W5-1, since both
      change how index.html is served. Do it *after* W3, not before — migrating
      colours across a split file is harder than across one.
- [ ] **W5-3** `app/api/routes.py` is 1531 lines / 59 handlers, with
      `except ValueError → 400` / `except Exception → 502` copy-pasted 26 and 36
      times. Replace with FastAPI exception handlers registered once in `main.py`,
      then split the router by domain (`routes/import.py`, `routes/audit.py`,
      `routes/users.py`, `routes/jobs.py`, `routes/system.py`). Mechanical but wide
      — its own session, and the 711-test suite is the safety net.
- [ ] **W5-4** `app/static/js/app.js` is 1655 lines and mixes app bootstrap,
      workspace routing, import, remediation, cloud audit and AD sync. Extract at
      minimum `import.js` and `remediation.js`. Lower priority than the above.
- [ ] **W5-5** Three inline `style=` attributes survive in `index.html` (lines 260,
      471, 571) setting panel heights. Move to CSS classes so the resizer
      (`resize.js`) and the stylesheet stop competing for the same property.

---

## Workstream W6 — Tests and CI

- [x] **W6-1** `tests/test_export_agent_transcripts.py::test_workspace_slug_windows_path`
      **fails on Linux.** It builds `Path(r"C:\Users\admin\Projects\warden")`, which
      on POSIX is one filename, not a path, so the slug comes out as
      `home-user-warden-C:\Users\admin\Projects\warden`. Everything else passes
      (711 passed, 1 skipped). Fix by testing `workspace_slug` against a
      `PureWindowsPath`, or mark the test `@pytest.mark.skipif(os.name != "nt")`.
      Prefer the former — it actually tests the Windows behaviour on every platform.
- [x] **W6-2** **There is no CI.** `.github/` has issue templates, a PR template,
      a labels file and a backlog file, but no `workflows/` directory at all. 74
      test files and 712 tests run only when someone remembers. Add
      `.github/workflows/tests.yml`: checkout, Python 3.11, `pip install -r
      requirements.txt`, `pytest -q`. This is the single highest-leverage item in
      this document — it protects every other workstream.
- [x] **W6-3** *(partial)* CI now runs `pyflakes app/ scripts/` and
      `build_themes.py --check`. Both directories are clean. **Still open:**
      `tests/` has 8 unused imports (`test_adsync.py`, `test_proxy.py`,
      `test_restart_endpoint.py`, `test_seed_test_data.py`,
      `test_non_person_service.py`, `conftest_security.py`) — clear them and widen
      the lint scope to `tests/`. `conftest_security.py`'s unused `app` import may
      be load-bearing for an import side effect; check before removing. Making
      the workflow a required check is a GitHub setting, not a code change.
- [x] **W6-4** There is no frontend test of any kind. Not proposing a framework —
      but a smoke check that every `id="…"` referenced by `$("…")` in the JS
      actually exists in `index.html` would be ~30 lines of Python in the existing
      pytest suite, and would have caught the class of bug W1 and W3 are about to
      risk. Worth it.
- [x] **W6-5** **Done 2026-08-13 — the browser tests now run in CI.** `tests.yml`
      installed `requirements.txt pytest pyflakes` — no Playwright — so all
      `importorskip("playwright.sync_api")` modules skipped. Because the skip is at
      module level it costs *one* line of output each, which is why this has gone
      unnoticed: the run looks like "1217 passed, 7 skipped" rather than
      "132 checks did not run".

      What is dark: `test_consent_dialog_browser.py` (the consent layer, whose
      docstring is explicitly about catching a dialog that resolves as **consent**
      when the operator pressed Escape), plus the preferences, quick-search,
      shell, theme and theme-editor suites. These are the only tests in the repo
      that evaluate the module graph in a real browser — W6-4's static check
      catches a bad import or a dead element id, and cannot catch an undefined
      local, a promise that never settles, or a dialog that resolves wrongly.

      Fix: add Playwright to the workflow. Chromium is the only browser needed.

      ```yaml
      - name: Install Playwright
        run: pip install playwright && python -m playwright install --with-deps chromium
      ```

      Keep `importorskip` so a local run without Playwright still works — the
      point is that CI stops being the place where it silently doesn't.

      **What stops it coming back** (per the enforcement rule above):
      `tests/test_browser_suites_run.py`. Installing Playwright in the workflow
      fixes the symptom once; a later dependency cleanup could drop it again and
      the run would go quiet in exactly the same way. That test fails — rather
      than skips — when `playwright.sync_api` cannot be imported *and* `CI` is
      set, and it names the suites that went dark. It also asserts the
      `*_browser.py` glob is non-empty, because a guard watching nothing reads
      as coverage.

      Two corrections to the finding as written, both found while fixing it:
      there are **seven** browser suites now, not six (`test_sync_health_browser.py`
      arrived after this was recorded), and the glob is what the guard counts so
      the number stays right on its own.
- [x] **W6-6** **Done 2026-08-13.** **There was no JavaScript linter.** CI ran
      `pyflakes` over `app/` and `scripts/`, which is Python only, leaving what is
      now ~17,700 lines of browser code with no static checking beyond W6-4's
      hand-rolled checks.

      ESLint 9, flat config in `eslint.config.mjs`, `npm run lint:js`, wired into
      `tests.yml` after the pyflakes step. Deliberately the **JavaScript analogue
      of pyflakes: correctness only, no style** — undefined names, unused
      variables, duplicate keys, unsafe `finally`, `==` across types. Nothing
      about quotes, semicolons or indentation, because this codebase has a house
      style that reads well and a linter arguing with it is noise, and noise is
      how a lint step stops being read.

      It found 13 problems on first run, all fixed rather than suppressed:
      four `setTimeout` promise executors returning a timer id, five pieces of
      genuinely dead code (`isAuditRowRecentlyActive`, the write-only
      `createTemplate` module state, an `emptiedNote` superseded when the confirm
      dialog took a `notes` array, an unused `stopActivityPhaseTimer` import, an
      unused event argument) — and **one real bug**: `dryCount` was computed in
      both cloud-remediation handlers and never read, so a dry run of *more than
      fifty* accounts rendered a rowless grid and reported nothing at all. That is
      the same shape as the licensing `message` that no screen displayed. Both now
      log the count.

      One rule was tried and rejected, and the config says so: 
      `no-unmodified-loop-condition` fires on `while (!maxAttempts || attempt < maxAttempts)`,
      the retry shape used by the sync and licensing loops, where `attempt` is what
      moves. A rule that fires on correct code is a rule people learn to skip past.

      **What stops it coming back:** CI fails on a lint error, which is the guard.
      The thing to watch instead is rules being added that argue about style —
      the config carries the bar in a comment: a rule should fail on code that is
      *wrong*, not on code written differently from how the rule's author writes.

      This is not hypothetical. `user-editor.js:1356` read
      `removeDeletedObject({… confirm: typed})` where `typed` was a local left
      behind by the `window.prompt` → consent-dialog migration. Every Entra purge
      threw `ReferenceError` before the request was sent. It survived the full
      suite, `pyflakes`, and W6-4's id check, and `eslint --rule no-undef` would
      have found it in milliseconds. (Fixed 2026-08-09; the bug is the argument
      for the tool, not the other way round.)

      Add ESLint with a deliberately small rule set — `no-undef`,
      `no-unused-vars`, `no-unreachable`, `no-dupe-keys` — as a CI step beside
      `pyflakes`. `no-unused-vars` also mechanises the dead-symbol hunt W2 is
      doing by hand.

      **This does not violate the "no build step" rule.** ESLint is a dev and CI
      dependency; nothing is compiled, bundled or emitted, and the app still
      serves hand-written ES modules with no Node at runtime. The existing
      `package.json` already carries a dev-only Tailwind dependency on exactly
      that basis.

---

## Workstream W8 — Found while implementing

Not in the original sweep. Recorded because each was verified, not guessed.

- [x] **W8-1** **The test suite deleted a running server's pid file.** Five
      modules build `TestClient(app)` as a context manager, so the real lifespan
      runs: startup writes `data/server.pid` with the *test process's* pid,
      shutdown removes it. Run the suite while Warden is serving — which is
      exactly what a developer does — and `server_status` then reports the live
      server as down and `stop_server` has nothing to stop. Fixed with an autouse
      session fixture in a new `tests/conftest.py` that redirects the path to a
      temp dir, plus a regression test that fails if it drifts back.
- [x] **W8-2** Two annotation-only undefined names: `datetime` in
      `ad_audit_service.py` and `Iterable` in `export_agent_transcripts.py` (which
      imported `Iterator` and never used it). `from __future__ import annotations`
      kept both from raising, so they were wrong for a type checker rather than
      broken at runtime. Both imports added.
- [x] **W8-3** `exclude_machine_accounts` was read from config in
      `AdAuditService.run_audit` and never used. Checked before deleting: the
      snapshot service reads the same `ad_audit.exclude_machine_accounts` key and
      applies it in `_fetch_ad`, so the filter *is* honoured and the local was
      leftover — not a dropped filter. Removed, with the same check applied to a
      dead `adsync` local.
- [x] **W8-5** **A flaky test, found by running the suite repeatedly after wiring
      CI.** `test_boot_id_reveals_nothing_about_the_host` asserted
      `str(os.getpid()) not in boot_id` against 32 random hex characters — a
      4-digit pid lands inside one roughly once in 3,000 runs (measured), so it
      would have reddened CI for nothing. It was also too weak for its own stated
      purpose: a boot id of `md5(str(pid))` passed it. Now builds a second app in
      the same process — same pid, same host, same uptime — and requires the two
      boot ids to differ, which is the property actually being claimed. Verified
      to fail against a deliberately pid-derived boot id.
- [ ] **W8-4** `EMAIL_SUFFIXED` (`transform/planner.py:26`) is now demonstrably
      unreachable — `suffix_email` was its only producer and had no callers.
      `.status-EMAIL_SUFFIXED` in `styles.css` is dead with it. **Not touched:**
      `planner.py` holds approval-gated business rules. Raise it with the user
      before removing either.
- [ ] **W8-6** **`config.yaml` is tracked, and every install edits it, so any
      commit that touches it collides on every host.** Hit for real on 2026-08-09:
      a commit added a four-line `confirmations:` block, and pulling it on the
      MVSU host aborted with *"Your local changes to the following files would be
      overwritten by merge"* — that host carries live values (`adsync.host`,
      `server.host: 10.0.0.10`, the nginx-era `server:` edits) that must not be
      committed and must not be lost. Resolving it took a stash, a merge, a
      `checkout stash@{0} -- config.yaml`, and an unstage.

      The file is the live per-install configuration *and* a tracked artifact,
      which are incompatible jobs. `config.example.yaml` is the documentation
      surface and already carries the full commentary; nothing new needs to reach
      `config.yaml` at all, because absent keys resolve through `_PATH_DEFAULTS`
      (verified: with no `confirmations:` block the setting reads `False` and the
      Settings toggle renders unchecked).

      Two options, in preference order:

      1. **Stop committing changes to it.** Cheapest, no migration: treat
         `config.yaml` as append-only-by-operators, put every new key in
         `config.example.yaml` only, and rely on `_PATH_DEFAULTS`. Guard it with
         a test that fails if a commit's diff touches `config.yaml` — or simply
         a line in `AGENTS.md` under the approval-gated rules.
      2. **Untrack it** (`git rm --cached`, add to `.gitignore`, ship
         `config.example.yaml` as the template the installer copies). Correct, but
         it is a deployment-process change for every existing host, so it needs
         the user's sign-off rather than a cleanup session's.

      Related, and the reason the repo root is noisy on that host: `git status`
      there shows `config.yaml.mojibake-backup`, two `pre-git-backup-*/`
      directories, `deploy/winsw/WinSW-x64.exe`, and `data/*.txt` probes, all
      untracked and all permanently in the way of reading a real diff. A
      `.gitignore` pass belongs with whichever option is chosen.
- [ ] **W8-7** **Saving from the Settings UI strips every comment in
      `config.yaml`.** `save_yaml_config` (`config_store.py`) round-trips the
      whole document through `yaml.safe_dump`, which does not preserve comments —
      so one save from Settings silently deletes the commentary that explains the
      binding acknowledgement, the three-places-must-match note on `server.port`,
      the OU scope rules, and everything else a future operator would read before
      touching that file.

      Pre-existing, not caused by any recent change, and it interacts with W8-6:
      the more an install hand-comments `config.yaml`, the more a single UI save
      costs. Fix by writing with `ruamel.yaml` in round-trip mode (preserves
      comments and key order), or — if the dependency is unwelcome — by narrowing
      the write to the changed keys instead of re-emitting the document. Until
      then it is worth a line in `docs/` telling operators that hand-comments in
      `config.yaml` do not survive Settings → Save.

---

## Workstream W7 — Docs and repo tidiness

- [x] **W7-1** All ten `docs/FUTURE-*.md` files are marked **Implemented** in their
      own first lines (CLOUD-ALIAS-AUDIT, FILL-EXISTING, JOBS-DASHBOARD, MIXED-BATCH,
      NAME-LOOKUP, NON-PERSON-FILTER, SERVER-RESTART, STUDENTS-DOMAIN-PILOT,
      USER-CREATE, USERS-DIRECTORY). They are shipped-design records wearing a
      "future" prefix. Move to `docs/design/` and drop the prefix; leave stub
      redirects if anything links them. `docs/ROADMAP.md` is the actual future.
- [ ] **W7-2** `docs/` is mounted at `/docs` (`main.py:105-107`). This is *correctly*
      gated — `permissions.py:218` requires `AUTHENTICATED`. No action; noted so a
      future reviewer doesn't re-raise it.
- [x] **W7-3** `AGENTS.md` records the repo path as `C:\Users\admin\Projects\warden`
      and the Commands block assumes `.venv/Scripts/activate`. Sessions run on Linux
      too (this plan was written on one). Add the POSIX equivalents so a fresh
      session doesn't guess.
- [x] **W7-4** `SOW-MVSU-UPN-Standardization.md` and
      `UPN-Standardization-Internal-Discussion.md` sit in the repo root next to
      `README.md`. They are project/contract documents, not code docs. Move to
      `docs/` (or `docs/project/`) so the root shows the codebase.
- [x] **W7-5** `scripts/__pycache__` is committed or untracked-and-noisy — confirm
      `.gitignore` covers it.

---

## Suggested session sequence

| Session | Content | Why here |
|---|---|---|
| 1 | **W6-2**, W6-1 | CI first. Everything after this is protected. Small, self-contained. |
| 2 | **W1-1 → W1-4** | The headline. Rail visible, both controls working. |
| 3 | W1-5 → W1-7, W3-1 | Finish the rail's semantics; kill the violet leak while in the CSS. |
| 4 | **W2 entire** | Pure deletion, no dependencies, satisfying. Good short session. |
| 5 | W4-1 → W4-4, W3-2, W3-3 | Frontend dedup + first colour migration region. |
| 6 | W4-5 → W4-8 | Backend dedup. Test suite carries it. |
| 7 | W5-1 | Kill the 14 hand-maintained version literals. |
| 8+ | W3-4 → W3-8 | Colour migration, region per session, ending in deleting the compat layer. |
| later | W5-2, W5-3, W5-4, W7 | Big structural splits and tidiness, once the above is stable. |

---

## Explicitly *not* doing

- No changes to the reconcile decision table, import defaults, password
  derivation, or any AD write path. `AGENTS.md` marks these as approval-gated.
- No new frontend framework, build step, or dependency. The app's "no Node at
  runtime" property (`package.json` description) is a feature; keep it.
- No change to the snapshot's read-only contract
  (`snapshot_service.py:11-15`: snapshots are for reading, writes re-read live).
  W1 changes where the refresh button lives, never what a refresh means.

---

## Changelog

Append one entry per session. **Newest at the top** — this line used to say
"bottom", but every entry since the plan was written has gone on top, so the
instruction was corrected to match the file rather than the other way round.

- `2026-08-09` — **Plan updated from a feature session, no cleanup items closed.**
  Work done was the SSO dispatch state-clearing fix and the admin
  confirmation-suppression toggle (`dcf8096`); these findings came out of it and
  are recorded rather than acted on, except where noted.

  New: **W4-9** (the gate-paint body written four times in `ui.js`, plus a fifth
  inline — post-W4 drift, and the evidence behind the new Enforcement rule),
  **W4-10** (the fifteen-site confirm choreography — checked and *deliberately
  left duplicated*, reasoning recorded, same call as W4-4), **W6-5** (Playwright
  absent from CI, so six browser modules and 132 checks never run there),
  **W6-6** (no JS linter; a real `ReferenceError` on the Entra purge path
  survived the full suite and `pyflakes`, and `no-undef` would have caught it),
  **W8-6** (`config.yaml` is tracked *and* per-install, so any commit touching it
  collides on every host — hit for real pulling `dcf8096` onto MVSU), **W8-7**
  (Settings → Save strips every comment in `config.yaml` via `yaml.safe_dump`).

  Also new, in *How to use this plan*: the **Enforcement rule** — a
  de-duplication task must say what stops the duplication returning before its
  box is ticked. Drawn from this plan's own record: every W4/W5 fix that stayed
  fixed shipped with a check, and the one that shipped on discipline was
  duplicated again within the month.

  The gate command was corrected to **1349 passed, 1 skipped**, with the caveat
  that the number only holds when Playwright is installed. Fixed in passing while
  in the code: the `confirm: typed` ReferenceError above, and `applyConfigSummary`
  dropping the reloaded summary so a just-saved setting did not take effect for
  the person who saved it.

- `2026-07-31` — **W8-5.** Running the suite repeatedly after wiring CI exposed a
  flake in `test_boot_id_reveals_nothing_about_the_host` (~1 in 3,000).
  Reassertion is both stable and stronger. Final state: **718 passed**, three
  consecutive clean runs, pyflakes clean, themes generated, zero `?v=` literals,
  zero hardcoded `violet-` utilities, 18/18 browser checks passing.
- `2026-07-31` — **W7 and W1-7 done.** Ten `FUTURE-*.md` files (all of which
  declared themselves implemented) moved to `docs/design/` without the prefix,
  and every inbound link in README, AGENTS and the other docs was rewritten and
  then verified to resolve — a link checker over the whole tree now reports only
  one dangling target, `BANNER-STUDENT-EMAIL-API.md`, which is a deliberate
  pre-existing reference to another branch. The two UPN project documents moved
  out of the repo root into `docs/`. `AGENTS.md` gained POSIX commands beside the
  Windows ones, the new modules, and a note that the System rail owns the only
  global refresh and that static assets are no longer hand-versioned.
  `docs/UI-ACTIVITY-PANE.md` documents the rail's use of the pane.
- `2026-07-31` — **W4 complete, plus W6-4.** New `app/services/base.py`:
  `ConfigBackedService` owns `reload_config`, `_ad_client`, and one Graph factory
  with an explicit `required=` flag replacing the two same-named methods that
  returned different types. Ten services rebased; subclasses override
  `configure()` for derived state. **−326 lines** across `app/services/`, and 56
  imports fell away with the duplication. Frontend: `escapeHtml` and `debounce`
  moved to `format.js` — the two `escapeHtml` copies disagreed (`String(value)`
  rendered a null attribute as the literal word "null"), so the stricter one won
  and `'` escaping was added to both. W4-4 turned out not to be a duplicate.
  W6-4 landed as `tests/test_frontend_wiring.py`, which **caught a real break
  during this very refactor** — `restore-ou.js` still importing `escapeHtml` from
  `ui.js` after it moved — and was then verified to fail on a deliberately
  introduced typo. Suite: 718 passed.
- `2026-07-31` — **W2 done (bar W2-7), plus W6-3 partial and a new W8.** Deleted
  6 dead JS exports, 5 dead Python helpers and `scripts/_patch_html.py`; removed
  6 never-called imports from `app.js`. Then ran pyflakes over the tree, which
  found more: two annotation-only undefined names, two dead locals, and nine
  unused imports. `app/` and `scripts/` are now pyflakes-clean and CI enforces it.
  Chasing one of those locals turned up **W8-1** — the suite was deleting a live
  server's pid file — now fixed and regression-tested. Suite: 715 passed.
- `2026-07-31` — **W3-1 and W4-8 done.** Confirmed the violet leak in a browser
  before fixing it: both panels computed `rgb(139,92,246)` under *both* palettes
  while `--accent` swung from `#38bdf8` to `#EFB211`. Added an `accent-alt` token
  (violet beside sky, MVSU green beside gold) and `.accent-alt-panel` /
  `-heading` / `-text` classes; the two panels and the two violet status colours
  in `ui.js` now follow the palette. W4-8 came first so the fix could not create
  a fourth hand-synced copy: `scripts/build_themes.py` generates `boot.js` from
  the palette JSON (`--check` for CI), and the test suite now asserts the file is
  generated rather than merely matching.
- `2026-07-31` — **W1 complete (W1-1 → W1-6), plus W5-1 and W4-3.** New
  `system-rail.js` + `format.js`; sidebar split into a scrolling region and a
  sticky System rail. Snapshot chip reads `GET /api/snapshot` (the endpoint that
  had no callers), warns on missing M365 or age > 1h; server chip shows the
  listener pid. `refreshGlobalSnapshot()` is now the only global re-fetch and
  reports through the Activity pane; screens subscribe via `onSnapshotRefreshed`.
  W1-5 deviated — see the task. W5-1 pulled forward because it bit immediately:
  `system-rail.js` importing `api.js?v=38` while `app.js` imported `api.js?v=37`
  would have loaded two copies of the module. Fixed at the root — all 14 `?v=`
  literals deleted, and `main.py` now serves editable JS/CSS `no-cache`
  (ETag revalidation, verified 304) while keeping `immutable` for vendor and
  fonts. Verified in a real browser: 18/18 functional checks, all four
  palette × mode combinations, rail unclipped at 900/560/420px viewport heights.
- `2026-07-31` — **W6-1, W6-2 done.** CI added (`.github/workflows/tests.yml`:
  push + PR + manual, Python 3.11, pip cache, concurrency cancel). `workspace_slug`
  now takes a `PurePath` and only resolves concrete `Path`s, so the Windows branch
  is exercised on Linux runners; added a POSIX case beside it. Suite is
  **713 passed, 1 skipped, 0 failed** on Linux.
- `2026-07-31` — Plan written. Full-tree sweep at `7e60c93`. Baseline: 712 tests
  (711 pass, 1 platform-dependent failure), no CI, 489 hardcoded palette
  utilities, 6 confirmed-dead JS/Python symbols, 1 dead script.
