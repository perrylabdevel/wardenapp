"""Static checks on the browser code the Python suite otherwise never sees.

Warden's UI is thirteen ES modules and a 1,500-line HTML file, with no frontend
test framework and no build step to catch a mistake. Two failure modes are both
silent until a human opens the page and reads the console:

* importing a name a module does not export — the whole module graph fails to
  evaluate, so the app renders as a dead page;
* wiring a handler to an element id that is not in the markup — that one control
  quietly does nothing.

Neither needs a browser to detect. These are cheap, and they run in CI.
"""

from __future__ import annotations

import re
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"
JS_DIR = STATIC_DIR / "js"

EXPORT_RE = re.compile(
    r"^export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([\w$]+)", re.M
)
#: `export { a, b as c } from "./x.js"` and `export { a, b }`. A module that
#: only re-exports looked like a module that exported nothing until this — and
#: the seam in front of quick-search is exactly that shape.
REEXPORT_RE = re.compile(r"^export\s*\{([^}]*)\}", re.M)
IMPORT_RE = re.compile(r"import\s*\{([^}]*)\}\s*from\s*[\"']([./\w-]+\.js)[\"']", re.S)
DEFAULT_IMPORT_RE = re.compile(r"import\s+[\w$]+\s+from\s*[\"']([./\w-]+\.js)[\"']")
#: `import "./side-effect.js"` — no names, but the file still has to exist.
BARE_IMPORT_RE = re.compile(r"^import\s*[\"']([./\w-]+\.js)[\"']", re.M)
DOLLAR_RE = re.compile(r"""\$\(\s*["']([\w-]+)["']\s*\)""")


def _modules() -> list[Path]:
    """Every module, including the ones in subdirectories.

    `quick-search/` is a directory of them, and a check that only globbed the
    top level would have declared the whole feature import-clean without
    reading a line of it.
    """
    return sorted(JS_DIR.rglob("*.js"))


def _key(path: Path) -> str:
    return path.relative_to(JS_DIR).as_posix()


def _resolve(importer: Path, target: str) -> Path:
    return (importer.parent / target).resolve()


def _exported_names(source: str) -> set[str]:
    names = set(EXPORT_RE.findall(source))
    for block in REEXPORT_RE.findall(source):
        for raw in block.split(","):
            name = raw.strip()
            if not name:
                continue
            # `a as b` exports b, not a.
            names.add(name.split(" as ")[-1].strip())
    return names


def _module_exports() -> dict[str, set[str]]:
    """Exported names per module, keyed by path relative to the js directory."""
    return {_key(path): _exported_names(path.read_text(encoding="utf-8")) for path in _modules()}


def test_every_import_resolves_to_a_real_export() -> None:
    exports = _module_exports()
    problems: list[str] = []

    for path in _modules():
        source = path.read_text(encoding="utf-8")
        for match in IMPORT_RE.finditer(source):
            target = _resolve(path, match.group(2))
            key = target.relative_to(JS_DIR.resolve()).as_posix() if target.is_relative_to(JS_DIR.resolve()) else ""
            if key not in exports:
                problems.append(f"{_key(path)} imports from missing module {match.group(2)}")
                continue
            for raw in match.group(1).split(","):
                name = raw.strip().split(" as ")[0].strip()
                if name and name not in exports[key]:
                    problems.append(
                        f"{_key(path)} imports {name!r} from {match.group(2)}, which does not export it"
                    )

    assert not problems, "broken module imports:\n  " + "\n  ".join(problems)


def test_every_module_referenced_by_an_import_exists() -> None:
    missing = []
    for path in _modules():
        source = path.read_text(encoding="utf-8")
        targets = (
            [match[1] for match in IMPORT_RE.findall(source)]
            + DEFAULT_IMPORT_RE.findall(source)
            + BARE_IMPORT_RE.findall(source)
        )
        for target in set(targets):
            if not _resolve(path, target).exists():
                missing.append(f"{_key(path)} -> {target}")
    assert not missing, "imports pointing at files that do not exist:\n  " + "\n  ".join(missing)


def test_element_ids_looked_up_by_the_js_exist_in_the_markup() -> None:
    """`$("some-id")` must find something.

    A typo here is invisible: the helper returns null, the optional-chained
    `addEventListener` is skipped, and the control silently does nothing.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    present = set(re.findall(r'id="([\w-]+)"', html))

    # Renderers build markup too — a table header that writes its own
    # `id="jobs-select-page-check"` is as real as one in index.html. Collect
    # those rather than keeping a hand-maintained allowlist that goes stale.
    for path in JS_DIR.rglob("*.js"):
        present |= set(re.findall(r'id="([\w-]+)"', path.read_text(encoding="utf-8")))

    # Built from a template literal, so the literal id never appears anywhere.
    runtime_ids = {f"activity-phase-{suffix}" for suffix in ("fetch", "run", "sync", "license")}

    missing: dict[str, set[str]] = {}
    for path in sorted(JS_DIR.glob("*.js")):
        source = path.read_text(encoding="utf-8")
        # DOLLAR_RE only matches quoted literals, so template-literal lookups
        # (`$(`activity-phase-${id}`)`) are already excluded.
        unknown = set(DOLLAR_RE.findall(source)) - present - runtime_ids
        if unknown:
            missing[path.name] = unknown

    assert not missing, (
        "JS looks up element ids that are not in index.html:\n  "
        + "\n  ".join(f"{name}: {sorted(ids)}" for name, ids in missing.items())
    )


def test_no_native_browser_dialogs_in_the_ui() -> None:
    """Destructive actions must go through the consent layer, not the browser.

    `window.confirm` and `window.prompt` were how Warden guarded live directory
    writes, across 38 call sites. They are gone, and this keeps them gone: a
    native dialog cannot show which accounts are about to change, ignores the
    theme, blocks job polling while it is open, and — after a few of them — the
    browser offers to suppress the rest, which quietly removes the guard rail.

    Use `confirmAction` from js/confirm-dialog.js instead. It takes a row
    manifest, an attribute diff, and the typed phrase inline.

    Comments and doc strings are allowed to name them; calls are not.
    """
    call_re = re.compile(r"(?<![\w.])window\.(confirm|prompt|alert)\s*\(")

    offenders: list[str] = []
    for path in sorted(JS_DIR.glob("*.js")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.lstrip()
            # Prose about the old design is fine — only real calls are not.
            if stripped.startswith(("*", "//", "/*")):
                continue
            if call_re.search(line):
                offenders.append(f"{path.name}:{lineno}: {stripped}")

    assert not offenders, (
        "native browser dialogs are back — route these through confirmAction():\n  "
        + "\n  ".join(offenders)
    )


def test_confirm_dialog_shell_is_in_the_markup() -> None:
    """The consent dialog is markup, not innerHTML, so its ids must be present.

    confirm-dialog.js refuses to confirm anything when the shell is missing —
    the safe failure — which would take every destructive action offline. Catch
    a deleted node here rather than in front of an operator.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    required = [
        "consent-dialog",
        "consent-tier",
        "consent-title",
        "consent-intent",
        "consent-diff",
        "consent-manifest",
        "consent-manifest-rows",
        "consent-manifest-note",
        "consent-notes",
        "consent-phrase-wrap",
        "consent-phrase",
        "consent-phrase-input",
        "consent-confirm",
        "consent-cancel",
        "consent-dry-run",
        "copy-dialog",
        "copy-dialog-text",
        "copy-dialog-close",
    ]
    missing = [name for name in required if f'id="{name}"' not in html]
    assert not missing, f"consent dialog shell is missing ids: {missing}"


def test_every_arbitrary_tailwind_class_exists_in_the_vendored_build() -> None:
    """Arbitrary Tailwind values only exist if the build saw them.

    Tailwind generates `text-[11.5px]` by scanning the source; the app serves a
    committed `vendor/tailwind.css` and has no build step at runtime. So writing
    a bracket class that was never in the source at build time produces a class
    name that matches no rule — the element silently keeps whatever it inherited.
    Nothing errors, nothing logs, and the only symptom is text that is the wrong
    size in a pane nobody measured.

    This caught `text-[11.5px]` and `text-[12px]` in the shell inspectors, both
    written by hand and both no-ops. Two ways out when this fails: use a value
    the build already has, or put the rule in styles.css — which is where the
    shell's own typography lives by the project's Tailwind-vs-tokens split.
    Re-running `npm run build:css` is the third, and it needs Node.
    """
    vendored = (STATIC_DIR / "vendor" / "tailwind.css").read_text(encoding="utf-8")
    # Minified Tailwind escapes the brackets: `.text-\[11px\]{font-size:11px}`.
    built = set(re.findall(r"\.((?:[\w-]+:)*[\w-]+)\\\[([^\]\\]+)\\\]", vendored))

    arbitrary = re.compile(r"(?<![\w-])((?:[a-z-]+:)*[a-z][\w-]*)-\[([^\]\s\"'`]+)\]")
    sources = [STATIC_DIR / "index.html", *sorted(JS_DIR.glob("*.js"))]

    missing: list[str] = []
    for path in sources:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for prefix, value in arbitrary.findall(line):
                if (f"{prefix}-", value) in built or (prefix, value) in built:
                    continue
                # Tailwind writes the whole `prefix-[value]` as one escaped name.
                if (prefix, value) not in built and f"{prefix}\\[{value}\\]" not in vendored:
                    missing.append(f"{path.name}:{lineno}: {prefix}-[{value}]")

    assert not missing, (
        "these Tailwind classes are not in vendor/tailwind.css, so they do nothing:\n  "
        + "\n  ".join(missing)
    )


def test_no_module_uses_a_name_it_forgot_to_import() -> None:
    """The mirror of the import check above, and the half that was missing.

    `test_every_import_resolves_to_a_real_export` proves an import names a real
    export. It says nothing about a module that *calls* something it never
    imported — which throws `X is not defined` at the moment the operator clicks,
    not at load, so the page looks perfectly healthy until then.

    That is how `system-rail.js` shipped calling `confirmAction` and comparing
    against `CONFIRMED` with neither imported: the Restart server button threw on
    click and nothing else in the app noticed.

    Only names another module exports are reported. Browser globals, local
    helpers and anything defined in the file are all left alone, so this stays a
    check on the module graph rather than a half-built linter.
    """
    exports = _module_exports()
    owners: dict[str, list[str]] = {}
    for module, names in exports.items():
        for name in names:
            owners.setdefault(name, []).append(module)

    local_def = re.compile(r"(?:^|\n)\s*(?:export\s+)?(?:async\s+)?(?:function|const|let|var|class)\s+([\w$]+)")
    called = re.compile(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(")
    # Exported constants are compared, not called, so they need naming directly.
    constants = re.compile(r"(?<![\w.$])([A-Z][A-Z0-9_]{2,})\b")

    problems: list[str] = []
    for path in sorted(JS_DIR.glob("*.js")):
        source = path.read_text(encoding="utf-8")
        imported = {
            raw.strip().split(" as ")[-1].strip()
            for match in IMPORT_RE.finditer(source)
            for raw in match.group(1).split(",")
            if raw.strip()
        }
        known = imported | set(local_def.findall(source)) | exports[path.name]
        for name in sorted(set(called.findall(source)) | set(constants.findall(source))):
            if name in known:
                continue
            elsewhere = [mod for mod in owners.get(name, []) if mod != path.name]
            if elsewhere:
                problems.append(
                    f"{path.name} uses {name!r} without importing it "
                    f"(exported by {', '.join(sorted(elsewhere))})"
                )

    assert not problems, "missing imports:\n  " + "\n  ".join(problems)


def test_import_activity_pane_does_not_hardcode_the_ad_sync_phase() -> None:
    """The live-import pane must list only steps the run will take.

    `adsync.enabled: false` is a supported configuration — `ImportService.run_adsync`
    raises "AD sync is disabled in config.yaml." on those installs. The pane used to
    list "2. Azure AD Connect sync" unconditionally and then drive it anyway, because
    enabling licensing force-ticked the sync box without asking whether sync existed.
    Operators saw a phase sitting at pending for a step that could never run.
    """
    source = (JS_DIR / "app.js").read_text(encoding="utf-8")

    assert '{ id: "sync", label: "2. Azure AD Connect sync" }' not in source, (
        "the sync phase is hardcoded into the live-import pane again; it must be "
        "included only when the run will actually sync"
    )
    assert "appConfig?.adsync?.enabled" in source, (
        "the live import no longer consults adsync.enabled, so it will offer a sync "
        "step on installs where AD Connect sync is switched off"
    )


def test_activity_pane_is_docked_in_main_column() -> None:
    """The activity strip is always in the layout — not hidden until a job starts."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="app-main-workspaces"' in html
    assert 'id="activity-pane"' in html
    assert 'activity-pane activity-dock panel activity-pane-collapsed' in html
    assert 'activity-pane activity-dock panel hidden' not in html
    workspaces_pos = html.index('id="app-main-workspaces"')
    activity_pos = html.index('id="activity-pane"')
    main_close = html.index("</main>", activity_pos)
    assert workspaces_pos < activity_pos < main_close


def test_resize_exports_reset_shell_layout() -> None:
    exports = _module_exports()
    assert "resetShellLayout" in exports["resize.js"]
    assert "runJobActivity" in exports["ui.js"]


# ---------------------------------------------------------------------------
# the commit gate
# ---------------------------------------------------------------------------


def test_action_tray_cannot_leave_dry_mode_without_the_permission() -> None:
    """The tray owns the dry/live toggle for the audit workspace.

    The API is the enforcement and this is the courtesy — but the courtesy is
    what a pilot user actually experiences, and a tray that lets an Observer
    tick "live" and then collects a 403 teaches them nothing about why.

    `isDryRun()` is the assertion that matters: three places force the flag on,
    and this is the one every action goes through, so it is the one that must
    not be able to answer wrong even if the checkbox is somehow flipped.
    """
    source = (JS_DIR / "action-tray.js").read_text(encoding="utf-8")

    assert "canCommit" in source, "the tray never consults the commit permission"
    assert "isDryRun: () => dryRun || !canCommit()" in source, (
        "isDryRun() can report live mode for an account that may not commit"
    )
    assert "mode.disabled = Boolean(reason)" in source, (
        "the dry-run checkbox is not disabled for a preview-only account"
    )


def test_every_live_button_is_in_the_commit_gate_list() -> None:
    """A live control paired with a dry-run sibling must be gated.

    The naming convention is the only thing that makes this checkable: a control
    with a `-dry-btn` twin is by construction the live half of a pair, and the
    live half is exactly what an Observer must not be offered. A new pair added
    to index.html without a line in COMMIT_BUTTON_IDS is the failure this
    catches — the button would render enabled and collect a 403.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    ui = (JS_DIR / "ui.js").read_text(encoding="utf-8")

    ids = set(re.findall(r'id="([\w-]+-btn)"', html))
    listed = set(re.findall(r'^\s*"([\w-]+-btn)",', ui, re.M))

    # `ue-sso-dry-btn` pairs with `ue-sso-send-btn`, not `ue-sso-btn` — the live
    # half of a pair is not always the id with `-dry` deleted.
    def live_twin(dry_id: str) -> str | None:
        stem = dry_id.replace("-dry-btn", "")
        for candidate in (f"{stem}-btn", f"{stem}-send-btn", f"{stem}-live-btn"):
            if candidate in ids:
                return candidate
        return None

    missing = sorted(
        twin
        for dry_id in ids
        if dry_id.endswith("-dry-btn") and (twin := live_twin(dry_id)) and twin not in listed
    )
    assert missing == [], (
        "these live buttons have a dry-run sibling but no entry in "
        "COMMIT_BUTTON_IDS, so a preview-only account is offered them: "
        + ", ".join(missing)
    )


def test_commit_gate_list_names_real_buttons() -> None:
    """A typo would make the test above pass while gating nothing."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    ui = (JS_DIR / "ui.js").read_text(encoding="utf-8")
    listed = set(re.findall(r'^\s*"([\w-]+-btn)",', ui, re.M))
    assert listed, "COMMIT_BUTTON_IDS did not parse — the regex or the list moved"
    unknown = sorted(button for button in listed if f'id="{button}"' not in html)
    assert unknown == [], f"COMMIT_BUTTON_IDS names buttons not in index.html: {unknown}"


#: Typed phrases whose action cannot be undone from Warden. Recovery, where it
#: exists at all, means the AD Recycle Bin and somebody's afternoon.
IRREVERSIBLE_PHRASES = ("DELETE", "PURGE")


def _confirm_action_calls(source: str) -> list[str]:
    """Every `confirmAction({...})` argument object in a module, as text."""
    calls = []
    for match in re.finditer(r"confirmAction\(\{", source):
        start = match.end() - 1
        depth = 0
        for index in range(start, len(source)):
            if source[index] == "{":
                depth += 1
            elif source[index] == "}":
                depth -= 1
                if depth == 0:
                    calls.append(source[start:index + 1])
                    break
    return calls


def test_an_irreversible_confirmation_is_never_suppressible() -> None:
    """The admin opt-out must not reach a dialog for something undoable.

    `confirmations.suppress_for_admins` answers CONFIRMED without rendering, so
    an admin at an install that has it on gets no dialog at all. That is the
    point of the setting for a disable or a heal — both of which can simply be
    done again. It is the wrong answer for a delete: with the dialog skipped the
    client sends the typed phrase itself, and the only human gate on destroying
    an account is the click that started it.

    This became load-bearing when the account action rail put delete in the card
    header. A buried red button that deletes on one click is a bad affordance; a
    header icon that does is a different kind of thing entirely.
    """
    offenders: list[str] = []
    for path in _modules():
        source = path.read_text(encoding="utf-8")
        for call in _confirm_action_calls(source):
            if not any(f'phrase: "{p}"' in call for p in IRREVERSIBLE_PHRASES):
                continue
            if "suppressible: false" not in call:
                title = re.search(r"title: ([^\n]*)", call)
                offenders.append(f"{_key(path)}: {title.group(1) if title else call[:60]}")
    assert offenders == [], (
        "these confirmations gate an action that cannot be undone, but the "
        "admin opt-out can skip them: " + "; ".join(offenders)
    )


def test_the_directory_export_columns_match_the_grid() -> None:
    """A CSV that disagrees with the screen it was taken from is a bug report.

    The grid's columns live in `directory.js` and the export's in
    `directory_service.py`, and there is no way to derive one from the other at
    runtime — so the two lists are checked against each other here. The export
    additionally carries the distinguished name, because a CSV is for work
    outside Warden and the DN is what identifies an account to everything else.
    """
    from app.services.directory_service import EXPORT_COLUMNS

    source = (JS_DIR / "directory.js").read_text(encoding="utf-8")
    block = source[source.index("const COLUMNS = ["):]
    block = block[: block.index("];")]
    grid = re.findall(r'\["(\w+)",\s*"([^"]+)"\]', block)
    assert grid, "the grid column list did not parse — COLUMNS moved or changed shape"

    exported = [(key, label) for key, label in EXPORT_COLUMNS]
    assert exported[: len(grid)] == grid, (
        "the directory export columns have drifted from the grid's:\n"
        f"  grid:   {grid}\n  export: {exported[: len(grid)]}"
    )
    assert exported[len(grid):] == [("distinguished_name", "Distinguished name")], (
        "the export may add the DN on the end and nothing else without a decision"
    )


def test_every_account_rail_action_names_a_real_button() -> None:
    """The rail acts by clicking the control that owns the action.

    A typo in `owns:` would produce an icon that renders, gates itself against a
    button that is not there, and silently does nothing when clicked — the same
    class of failure `test_commit_gate_list_names_real_buttons` exists to catch.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    source = (JS_DIR / "account-actions.js").read_text(encoding="utf-8")

    owned = re.findall(r'^\s*owns:\s*"([\w-]+)"', source, re.M)
    assert owned, "the account action registry did not parse — `owns:` moved"
    missing = sorted(button for button in owned if f'id="{button}"' not in html)
    assert missing == [], f"account-actions.js names buttons not in index.html: {missing}"


def test_the_account_rail_cannot_reach_the_api_layer() -> None:
    """The rule the rail rests on, enforced rather than remembered.

    Every write in Warden has one path, and that path carries the permission
    gate, the dry-run sibling and the typed confirmation. The rail is safe
    because it clicks that path rather than calling past it — and the only thing
    keeping the next edit honest is that this module cannot reach `api.js` at
    all. If it ever imports one, an icon can become a second way to write and
    nothing else in the suite would notice.
    """
    source = (JS_DIR / "account-actions.js").read_text(encoding="utf-8")
    imports = [target for _, target in IMPORT_RE.findall(source)]
    imports += DEFAULT_IMPORT_RE.findall(source)
    imports += BARE_IMPORT_RE.findall(source)
    assert "./api.js" not in imports, (
        "account-actions.js imports api.js — a rail entry can now write to the "
        "directory without passing the control that owns the action"
    )


def test_every_screen_that_reads_the_sso_controls_also_clears_them() -> None:
    """A dispatch form that is read but never reset carries an address forward.

    The three screens that offer "Send SSO document" share one set of controls
    per screen, and each one names its ids twice: to `readSsoOptions` when it
    builds a send, and to `resetSsoControls` when its subject changes. Only the
    first was ever required, which is how an address typed against one student
    survived into the next account's send — the form was read from and never
    written back.

    Checked at the level of the individual id rather than the call, because the
    failure that actually happened was a *partial* reset: the mode cleared and
    the address box, the one carrying a person's inbox, did not.
    """
    ID_RE = re.compile(r"""^\s*(?:selectId|addressId|newAccountId|attachPdfId):\s*["']([\w-]+)["']""", re.M)

    def ids_in(source: str, call: str) -> set[str]:
        found: set[str] = set()
        for start in (m.end() for m in re.finditer(re.escape(call) + r"\(\{", source)):
            end = source.find("})", start)
            found.update(ID_RE.findall(source[start:end]))
        return found

    unreset: dict[str, list[str]] = {}
    for path in _modules():
        source = path.read_text(encoding="utf-8")
        if "readSsoOptions(" not in source:
            continue
        missing = sorted(ids_in(source, "readSsoOptions") - ids_in(source, "resetSsoControls"))
        if missing:
            unreset[_key(path)] = missing

    assert unreset == {}, (
        "these SSO dispatch controls are read when a send is built but never "
        "cleared, so their value outlives the account or job it was typed "
        f"against: {unreset}"
    )


def test_the_tag_tone_map_has_no_duplicate_keys() -> None:
    """A repeated key is not a duplicate — it is a silent override.

    `TAG_TONES` is one map shared by every grid, which is the point of it: a
    value reads the same everywhere. In an object literal the last key wins, so
    re-declaring READY while adding a licensing vocabulary would retone the
    import grid from across the file, with nothing to show for it in either
    place.
    """
    import re

    source = (Path(__file__).resolve().parents[1] / "app/static/js/tags.js").read_text(encoding="utf-8")
    body = source.split("const TAG_TONES", 1)[1].split("}));", 1)[0]
    keys = re.findall(r"^\s{2}([A-Z][A-Z0-9_]*):", body, flags=re.M)
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    assert not duplicates, f"TAG_TONES declares these keys twice: {duplicates}"


def test_there_is_exactly_one_gate_painter() -> None:
    """W4-9's guard: the disabled/dimmed/tooltip body lives in one place.

    Five gates in `ui.js` used to end in the identical four lines — `disabled`,
    `opacity-50`, `cursor-not-allowed`, `title` — and only the computation of
    `reason` differed, which is the half worth reading. The copies came back
    once already: a cleanup collapsed three of them, and `applySsoSendGate`
    arrived with the SSO feature a month later, written by copying a neighbour.
    That is the correct instinct and still leaves a fourth copy, so discipline
    is not the thing to rely on here.

    `cursor-not-allowed` is the marker because it appears nowhere else in the
    app and has no purpose except painting a blocked control.
    """
    js_dir = Path(__file__).resolve().parents[1] / "app/static/js"
    offenders = {}
    for path in sorted(js_dir.rglob("*.js")):
        count = path.read_text(encoding="utf-8").count("cursor-not-allowed")
        if count:
            offenders[path.name] = count

    assert offenders == {"ui.js": 1}, (
        "the gate-paint body should exist exactly once, in ui.js's paintGate(); "
        f"found {offenders}. Call paintGate(button, reason, enabledTitle) instead "
        "of re-writing the four lines — see W4-9 in docs/CLEANUP-PLAN.md."
    )


def test_every_audit_mode_names_markup_that_exists() -> None:
    """The AD Audit toolbar is a table, and the table has to match the page.

    Seven modes accreted one per feature, and the toolbar was ten
    `classList.toggle(id, mode !== x)` lines that had to be read together to
    work out what any one mode showed. It is one entry per mode now — which
    only helps if a mode naming a control group or a run button that no longer
    exists fails here rather than rendering an empty source pane.
    """
    import re

    root = Path(__file__).resolve().parents[1]
    ui = (root / "app/static/js/ui.js").read_text(encoding="utf-8")
    markup = (root / "app/static/index.html").read_text(encoding="utf-8")

    table = ui.split("const AUDIT_MODES = {", 1)[1].split("\n};", 1)[0]
    modes = re.findall(r"^  (\w+): \{(.*?)^  \},", table + "\n  },", flags=re.M | re.S)
    assert modes, "AUDIT_MODES parsed as empty — has the table been renamed?"

    # Every mode button on the page is a mode in the table, and vice versa.
    buttons = set(re.findall(r'data-audit-mode="([^"]+)"', markup))
    assert buttons == {name for name, _ in modes}, (
        f"toolbar buttons {sorted(buttons)} do not match AUDIT_MODES "
        f"{sorted(name for name, _ in modes)}"
    )

    groups = set(re.findall(r'id="audit-controls-([a-z]+)"', markup))
    for name, body in modes:
        control = re.search(r'controls: "([^"]*)"', body)
        assert control, f"mode {name} names no control group"
        assert control.group(1) in groups, (
            f"mode {name} shows #audit-controls-{control.group(1)}, "
            f"which is not in the markup (have: {sorted(groups)})"
        )

        run = re.search(r'runButton: "([^"]*)"', body)
        assert run, f"mode {name} has no runButton entry"
        if run.group(1):
            assert f'id="{run.group(1)}"' in markup, (
                f"mode {name} shows #{run.group(1)}, which is not in the markup"
            )


def test_every_workspace_tab_has_a_panel_and_an_entry() -> None:
    """A tab that highlights and reveals nothing is the failure being guarded.

    `setWorkspace` was five pairs of `classList.toggle`, a subtitle map that
    repeated the ids, and three `if (workspace === x)` tails — five places
    naming each other nowhere. It is one table now, and this keeps the table,
    the tab buttons and the panel divs agreeing.
    """
    import re

    root = Path(__file__).resolve().parents[1]
    ui = (root / "app/static/js/ui.js").read_text(encoding="utf-8")
    markup = (root / "app/static/index.html").read_text(encoding="utf-8")

    table = ui.split("const WORKSPACES = {", 1)[1].split("\n};", 1)[0]
    registered = set(re.findall(r'^  "?([\w-]+)"?: \{', table, flags=re.M))
    assert registered, "WORKSPACES parsed as empty — has the table been renamed?"

    tabs = set(re.findall(r'class="[^"]*workspace-tab[^"]*"[^>]*data-workspace="([^"]+)"', markup))
    assert tabs == registered, (
        f"workspace tabs {sorted(tabs)} do not match WORKSPACES {sorted(registered)}"
    )

    for name in sorted(registered):
        assert f'id="workspace-{name}"' in markup, (
            f"workspace '{name}' is registered but #workspace-{name} is not in the markup"
        )


def test_workspace_tabs_are_wired_from_the_markup_not_one_by_one() -> None:
    """A tab with a panel, a table entry and no click handler highlights nothing.

    That happened: the Licensing tab shipped with everything except its
    `addEventListener`, because the handlers were five hand-written lines that
    named each workspace a sixth time. Wiring them from `.workspace-tab` makes
    the markup the only list.
    """
    import re

    app_js = (Path(__file__).resolve().parents[1] / "app/static/js/app.js").read_text(encoding="utf-8")
    per_tab = re.findall(r'\$\("tab-[\w-]+"\)\?\.addEventListener\("click"', app_js)
    assert not per_tab, (
        f"{len(per_tab)} workspace tab(s) are wired by hand: {per_tab}. "
        "Wire them from document.querySelectorAll('.workspace-tab') so adding a "
        "workspace cannot forget one."
    )
    assert 'querySelectorAll(".workspace-tab")' in app_js, (
        "nothing wires the workspace tabs from the markup"
    )


def test_the_browser_and_the_server_find_the_same_campus_ids() -> None:
    """The paste box and the filter must agree on what an ID is.

    The browser extracts IDs to send, and the server filters on them. If the two
    patterns drifted, a paste would quietly select a different set of accounts
    than the operator read off their screen — the kind of disagreement that
    shows up as "why is this student missing" long after the paste.
    """
    from app.transform.paste_list import extract_campus_ids

    source = (JS_DIR / "directory.js").read_text(encoding="utf-8")
    match = re.search(r"const CAMPUS_ID_RE = /(?P<pattern>.+?)/gi;", source)
    assert match, "CAMPUS_ID_RE moved or changed shape"

    # The JS literal, as a Python pattern. Both are plain \b/\d constructs.
    js_pattern = re.compile(match.group("pattern"), re.IGNORECASE)

    pasted = "\n".join(
        [
            "Bryant\tTaurus\tRashad\tV00192594",
            "Buford\tDakira\tKeshunna\tV00192595",
            "Hernandez Maria Jose V00197345",
            "200293426",
            "Any assistance you can provide would be greatly appreciated.",
            "V00192594",
            "short 1234",
        ]
    )

    server_ids, server_unmatched = extract_campus_ids(pasted)

    browser_ids: list[str] = []
    browser_unmatched: list[str] = []
    for line in pasted.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        found = js_pattern.findall(stripped)
        if not found:
            browser_unmatched.append(stripped)
            continue
        for value in found:
            candidate = value.upper()
            if candidate not in browser_ids:
                browser_ids.append(candidate)

    assert browser_ids == server_ids
    assert browser_unmatched == server_unmatched
    assert server_ids == ["V00192594", "V00192595", "V00197345", "200293426"]
