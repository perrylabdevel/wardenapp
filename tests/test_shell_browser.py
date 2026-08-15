"""Drive the three-pane workspace shell in a real browser.

The shell is layout, and layout is the one thing the Python suite is structurally
blind to. `test_frontend_wiring.py` can prove `#audit-inspector` exists in the
markup and that `initShell` is a real export; it cannot prove the pane ever
becomes visible, that Escape closes it, or that dragging the inspector's grip to
the left makes the inspector *wider* rather than sending it off the screen.

That last one is the reason this file exists. Every divider before this one sized
the pane in front of it, so the drag delta and the pane's width moved in the same
direction. The inspector sits behind its grip, and the sign has to flip — a
mistake with no symptom in any static check and an obvious one on screen.

Opt-in the same way the consent-dialog checks are: without Playwright it skips.
"""

from __future__ import annotations

import functools
import http.server
import json
import socket
import threading
from pathlib import Path

import pytest

playwright_api = pytest.importorskip(
    "playwright.sync_api",
    reason="Playwright is not installed; browser checks are opt-in.",
)

STATIC_ROOT = Path(__file__).resolve().parents[1] / "app"
CHROMIUM_CANDIDATES = (
    "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
    "/opt/pw-browsers/chromium/chrome-linux/chrome",
)

# Two findings, differing in every field the inspector renders — so a pane that
# shows the wrong row is a failure rather than a coincidence.
FINDINGS = """[
  {
    audit_row_key: 'k1',
    category: 'STALE',
    display_name: 'Maria Elliott',
    sam_account_name: 'melliott3',
    user_principal_name: 'melliott3@mvsu.edu',
    extension_attribute3: 'V00195688',
    distinguished_name: 'CN=Maria Elliott,OU=Students,DC=mvsu,DC=edu',
    target_ou: 'OU=Students',
    details: 'No logon in 411 days'
  },
  {
    audit_row_key: 'k2',
    category: 'DISABLED',
    display_name: 'Theo Ward',
    sam_account_name: 'tward',
    user_principal_name: 'tward@mvsu.edu',
    extension_attribute3: 'V00243241',
    distinguished_name: 'CN=Theo Ward,OU=Disabled,DC=mvsu,DC=edu',
    target_ou: 'OU=Disabled',
    details: 'Disabled 2024-08-02'
  }
]"""


# Two preview rows: one clean CREATE, one that needs review and has two AD
# accounts sharing its campus ID — the case the detail row existed for.
PREVIEW_ROWS = """[
  {
    source_file: 'roster.csv', line_number: 4, status: 'READY', action: 'CREATE',
    student_id: 'V00195688', given_name: 'Maria', surname: 'Elliott',
    sam_account_name: 'melliott3', mail: 'melliott3@mvsu.edu', messages: []
  },
  {
    source_file: 'roster.csv', line_number: 9, status: 'NEEDS_REVIEW', action: 'LINK',
    student_id: 'V00243241', given_name: 'Theo', surname: 'Ward',
    sam_account_name: 'tward2', mail: 'tward2@mvsu.edu',
    messages: ['Two accounts carry this ID.'],
    ad_existing: {distinguished_name: 'CN=Theo Ward,OU=Staff,DC=mvsu,DC=edu', sam_account_name: 'tward'},
    ad_candidates: [
      {distinguished_name: 'CN=Theo Ward,OU=Staff,DC=mvsu,DC=edu'},
      {distinguished_name: 'CN=Theo Ward,OU=Students,DC=mvsu,DC=edu'}
    ]
  }
]"""


def _chromium_path() -> str | None:
    for candidate in CHROMIUM_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


# The one API response the Users pane cannot be driven without. Everything else
# in this file works against the static bundle alone; opening an account is a
# real fetch, and stubbing it here is cheaper than exporting a seam for the test.
ACCOUNT_DETAIL = {
    "display_name": "Maria Elliott",
    "sam_account_name": "melliott3",
    "user_principal_name": "melliott3@mvsu.edu",
    "mail": "melliott3@mvsu.edu",
    "distinguished_name": "CN=Maria Elliott,OU=Students,DC=mvsu,DC=edu",
    "extension_attribute3": "V00195688",
    "given_name": "Maria",
    "surname": "Elliott",
    "enabled": True,
    "proxy_addresses": ["SMTP:melliott3@mvsu.edu"],
}


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - silence the request log
        pass

    def do_GET(self):  # noqa: N802 - stdlib naming
        if self.path == "/":
            self.path = "/static/index.html"
        if self.path.startswith("/api/directory/find"):
            # The palette looks here first now. Answering with a snapshot is
            # what makes these tests exercise the fast path; dropping this stub
            # would quietly move them onto the live-search fallback.
            body = json.dumps(
                {
                    "matches": [{**ACCOUNT_DETAIL, "label": ACCOUNT_DETAIL["display_name"], "ou": "OU=Students"}],
                    "count": 1,
                    "total": 1,
                    "excluded_count": 0,
                    "truncated": False,
                    "snapshot": {"captured_at": "2026-08-06T20:32:41Z", "age_seconds": 60},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/ad/users/search"):
            body = json.dumps({"matches": [ACCOUNT_DETAIL]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/ad/users/detail"):
            body = json.dumps(ACCOUNT_DETAIL).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()


@pytest.fixture(scope="module")
def base_url():
    """Serve app/ on a free port for the lifetime of the module."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    handler = functools.partial(_QuietHandler, directory=str(STATIC_ROOT))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def page(base_url):
    """A fresh page per test.

    The shell persists pane widths and the collapsed choice in localStorage, so
    tests that shared a page would inherit each other's layout — and the
    collapse test would decide whether the drag test starts from a visible pane.
    """
    executable = _chromium_path()
    if not executable:
        pytest.skip("No Chromium build found for Playwright.")

    with playwright_api.sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"], executable_path=executable)
        # Wide enough to be past the shell's 1024px split breakpoint; below it the
        # panes stack on purpose and the dividers stand down.
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.goto(base_url, wait_until="commit", timeout=20000)
        page.wait_for_timeout(1500)
        assert not errors, "the page raised JavaScript errors on load:\n  " + "\n  ".join(errors)

        yield page
        browser.close()


def _show_findings(page) -> None:
    """Put the audit workspace on screen with two findings in the grid."""
    page.evaluate(
        f"""
        import('/static/js/ui.js').then((m) => {{
            m.setWorkspace('audit');
            m.renderAuditResults({{rows: {FINDINGS}, run_type: 'ad_audit'}});
        }});
        void 0;
        """
    )
    # renderRowsChunked hands the rows over in batches across frames.
    page.wait_for_selector("#audit-table tr[data-audit-key='k1']", timeout=5000)


def _show_preview(page) -> None:
    """Put the Import workspace on screen with two preview rows in the grid."""
    page.evaluate(
        f"""
        import('/static/js/ui.js').then((m) => {{
            m.setWorkspace('import');
            m.renderRows({PREVIEW_ROWS});
        }});
        void 0;
        """
    )
    page.wait_for_selector("#results-table tr[data-row-key='roster.csv:9']", timeout=5000)


def _width(page, selector: str) -> float:
    box = page.locator(selector).bounding_box()
    return box["width"] if box else 0.0


def test_the_three_panes_share_one_row(page):
    """Source, results and inspector, side by side — not stacked."""
    _show_findings(page)
    source = page.locator("#audit-toolbar").bounding_box()
    results = page.locator("#audit-findings-panel").bounding_box()

    assert source["x"] + source["width"] <= results["x"] + 1, "the source pane is not left of the grid"
    # The grid gets the space the source pane is not using, rather than a share.
    assert results["width"] > source["width"] * 2


def test_the_audit_empty_state_offers_the_scan_it_is_waiting_for(page):
    """It used to read "Choose a mode above and run a scan" at someone who had
    already chosen the mode.

    The tab strip names the scan, so the only thing left to say is that it has
    not run, and the only thing left to offer is running it. The button
    forwards to the mode's own run control rather than carrying a second copy
    of the handler, so its label is read off that button and cannot drift.
    """
    page.evaluate(
        "import('/static/js/ui.js').then((m) => m.setWorkspace('audit')); void 0;"
    )
    page.wait_for_timeout(400)

    for mode, run_button in (
        ("ad", "audit-run-btn"),
        ("sync", "sync-health-btn"),
        ("cloud", "cloud-audit-btn"),
    ):
        page.click(f'.audit-mode-btn[data-audit-mode="{mode}"]')
        page.wait_for_timeout(200)
        empty = page.locator("#audit-empty-run")
        assert empty.is_visible(), mode
        assert empty.get_attribute("data-run-button") == run_button, mode
        assert empty.inner_text().strip() == page.locator(f"#{run_button}").inner_text().strip()
        assert "has not run yet" in page.locator("#audit-empty-text").inner_text()

    # Compare has no single run control — a file picker and a compare button in
    # their own group — so it says so instead of offering a button that lies.
    page.click('.audit-mode-btn[data-audit-mode="compare"]')
    page.wait_for_timeout(200)
    assert page.locator("#audit-empty-run").is_visible() is False


def test_the_inspector_stays_shut_until_a_row_is_picked(page):
    _show_findings(page)
    assert page.locator("#audit-inspector").is_visible() is False
    # The grip goes with the pane: a divider that resizes nothing is worse than none.
    assert page.locator("#audit-inspector-divider").is_visible() is False

    page.click("#audit-table tr[data-audit-key='k1'] td:nth-child(3)")
    page.wait_for_timeout(200)

    assert page.locator("#audit-inspector").is_visible() is True
    assert page.locator("#audit-inspector-divider").is_visible() is True
    body = page.inner_text("#audit-inspector-body")
    assert "Maria Elliott" in body
    assert "V00195688" in body
    assert "Theo Ward" not in body, "the inspector is showing a row that was not clicked"


def test_picking_a_second_row_replaces_the_first(page):
    _show_findings(page)
    page.click("#audit-table tr[data-audit-key='k1'] td:nth-child(3)")
    page.wait_for_timeout(150)
    page.click("#audit-table tr[data-audit-key='k2'] td:nth-child(3)")
    page.wait_for_timeout(150)

    assert "Theo Ward" in page.inner_text("#audit-inspector-body")
    selected = page.locator("#audit-table tr.shell-row-selected")
    assert selected.count() == 1, "two rows are marked as the inspected one"
    assert selected.first.get_attribute("data-audit-key") == "k2"


def test_reading_a_row_never_stages_it_for_remediation(page):
    """The safety property.

    Clicking a row opens the inspector. It must not also tick the row's
    checkbox: the checked rows are what the Live move and Live disable buttons
    act on, and reading a finding is not consent to act on it.
    """
    _show_findings(page)
    page.click("#audit-table tr[data-audit-key='k1'] td:nth-child(3)")
    page.wait_for_timeout(200)

    checkbox = page.locator("#audit-table tr[data-audit-key='k1'] .audit-row-select")
    assert checkbox.is_checked() is False, "inspecting a row selected it for remediation"
    assert "0 selected" in page.inner_text("#audit-selection-count")


def test_escape_closes_the_inspector(page):
    _show_findings(page)
    page.click("#audit-table tr[data-audit-key='k1'] td:nth-child(3)")
    page.wait_for_timeout(150)
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)

    assert page.locator("#audit-inspector").is_visible() is False
    assert page.locator("#audit-table tr.shell-row-selected").count() == 0, (
        "the pane closed but the row still reads as inspected"
    )


def test_the_close_button_deselects_too(page):
    _show_findings(page)
    page.click("#audit-table tr[data-audit-key='k1'] td:nth-child(3)")
    page.wait_for_timeout(150)
    page.click("#audit-inspector-close")
    page.wait_for_timeout(200)

    assert page.locator("#audit-inspector").is_visible() is False
    assert page.locator("#audit-table tr.shell-row-selected").count() == 0


def test_a_new_scan_drops_the_row_being_read(page):
    """Rows from the last scan are not rows from this one."""
    _show_findings(page)
    page.click("#audit-table tr[data-audit-key='k1'] td:nth-child(3)")
    page.wait_for_timeout(150)
    assert page.locator("#audit-inspector").is_visible() is True

    _show_findings(page)
    page.wait_for_timeout(200)
    assert page.locator("#audit-inspector").is_visible() is False


def test_collapsing_the_source_pane_gives_the_grid_the_width(page):
    _show_findings(page)
    before = _width(page, "#audit-findings-panel")

    page.click("#audit-source-toggle")
    page.wait_for_timeout(400)

    assert page.get_attribute("#audit-toolbar", "data-collapsed") == "true"
    assert page.locator("#audit-controls-scan").is_visible() is False
    assert _width(page, "#audit-toolbar") < 60, "the collapsed pane is still full width"
    assert _width(page, "#audit-findings-panel") > before + 150, (
        "collapsing the source pane did not hand the space to the grid"
    )

    page.click("#audit-source-toggle")
    page.wait_for_timeout(400)
    assert page.get_attribute("#audit-toolbar", "data-collapsed") == "false"
    assert page.locator("#audit-controls-scan").is_visible() is True


def test_the_collapsed_choice_survives_a_reload(page, base_url):
    _show_findings(page)
    page.click("#audit-source-toggle")
    page.wait_for_timeout(300)

    page.reload(wait_until="commit")
    page.wait_for_timeout(1500)
    assert page.get_attribute("#audit-toolbar", "data-collapsed") == "true", (
        "the collapsed source pane came back expanded"
    )
    # The bug this guards: makeSplitResizer's restore() clears the inline sizing
    # on the pane it owns, so a resizer that ran after the collapse silently
    # expanded it. The sidebar hit exactly this.
    assert _width(page, "#audit-toolbar") < 60


def test_dragging_the_inspector_grip_left_widens_the_inspector(page):
    """The sign flip. The inspector is behind its grip, not in front of it."""
    _show_findings(page)
    page.click("#audit-table tr[data-audit-key='k1'] td:nth-child(3)")
    page.wait_for_timeout(200)

    before = _width(page, "#audit-inspector")
    grip = page.locator("#audit-inspector-divider").bounding_box()
    page.mouse.move(grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2)
    page.mouse.down()
    page.mouse.move(grip["x"] - 120, grip["y"] + grip["height"] / 2, steps=8)
    page.mouse.up()
    page.wait_for_timeout(200)

    after = _width(page, "#audit-inspector")
    assert after > before + 60, f"dragging left shrank the inspector ({before} → {after})"


def test_dragging_the_source_grip_right_widens_the_source(page):
    """The other direction, to prove the flip is scoped to the inspector."""
    _show_findings(page)
    before = _width(page, "#audit-toolbar")
    grip = page.locator("#audit-source-divider").bounding_box()
    page.mouse.move(grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2)
    page.mouse.down()
    page.mouse.move(grip["x"] + 110, grip["y"] + grip["height"] / 2, steps=8)
    page.mouse.up()
    page.wait_for_timeout(200)

    assert _width(page, "#audit-toolbar") > before + 60


# --------------------------------------------------------------------------
# Import — the second workspace on the shell.
#
# Its grid is editable in place, so the inspector opens from the arrow column
# rather than from a row click: in Import a click almost always lands in a field
# the operator is trying to type in.
# --------------------------------------------------------------------------


def test_import_has_the_three_panes_and_no_height_resizer(page):
    _show_preview(page)
    source = page.locator("#import-config").bounding_box()
    results = page.locator("#results-panel").bounding_box()

    assert source["x"] + source["width"] <= results["x"] + 1
    # The old horizontal grip and the 55vh panel it dragged are both gone: the
    # results pane is sized by the shell now, like every other results pane.
    assert page.locator("#results-resizer").count() == 0
    assert results["height"] > 400, "the results pane is still pinned to a fraction of the viewport"


def test_the_arrow_opens_the_row_in_the_inspector(page):
    _show_preview(page)
    assert page.locator("#import-inspector").is_visible() is False

    page.click("#results-table tr[data-row-key='roster.csv:9'] .row-inspect")
    page.wait_for_timeout(250)

    body = page.inner_text("#import-inspector-body")
    assert page.locator("#import-inspector").is_visible() is True
    assert "Theo Ward" in body
    assert "Two accounts carry this ID." in body
    # The planned change, stated as a change — a grid cell can only show one side.
    assert "tward" in body and "tward2" in body


def test_the_detail_row_is_gone_from_the_grid(page):
    """Why the pane exists.

    The messages and candidate picker used to open as a full-width row wedged
    under the row they described — pushing every row below it down the screen,
    and thrown away again on the next filter pass. Nothing is inserted now: the
    grid holds the same rows before and after, and the detail is beside it.

    Pixel positions are deliberately not asserted here. The inspector takes
    width, so the columns re-wrap when it opens, and a row moving by a few
    pixels for that reason is the feature rather than the regression.
    """
    _show_preview(page)
    before = page.locator("#results-table tbody tr").count()

    page.click("#results-table tr[data-row-key='roster.csv:9'] .row-inspect")
    page.wait_for_timeout(250)

    assert page.locator("#results-table tr.row-detail").count() == 0
    assert page.locator("#results-table tbody tr").count() == before, (
        "opening the inspector inserted a row into the grid"
    )
    assert "Two accounts carry this ID." in page.inner_text("#import-inspector-body")


def test_every_row_can_be_inspected_not_only_flagged_ones(page):
    _show_preview(page)
    page.click("#results-table tr[data-row-key='roster.csv:4'] .row-inspect")
    page.wait_for_timeout(250)
    assert "Maria Elliott" in page.inner_text("#import-inspector-body")


def test_picking_a_candidate_updates_the_pane_it_was_picked_from(page):
    """The picker rewrites the row and re-runs the filters, rebuilding every
    `<tr>`. The pane has to follow, or it keeps showing the account the operator
    just replaced."""
    _show_preview(page)
    page.click("#results-table tr[data-row-key='roster.csv:9'] .row-inspect")
    page.wait_for_timeout(250)
    assert "OU=Students" in page.inner_text("#import-inspector-body")

    # "use this" only appears on the account the row is *not* currently using.
    page.click("#import-inspector-body .candidate-pick")
    page.wait_for_timeout(400)

    body = page.inner_text("#import-inspector-body")
    assert "Operator selected" in body, "the pane did not re-read the row it just changed"
    assert page.locator("#import-inspector").is_visible() is True


def test_a_new_preview_drops_the_row_being_read(page):
    _show_preview(page)
    page.click("#results-table tr[data-row-key='roster.csv:9'] .row-inspect")
    page.wait_for_timeout(250)
    assert page.locator("#import-inspector").is_visible() is True

    _show_preview(page)
    page.wait_for_timeout(300)
    assert page.locator("#import-inspector").is_visible() is False


def test_collapsing_the_import_source_pane_gives_the_grid_the_width(page):
    _show_preview(page)
    before = _width(page, "#results-panel")

    page.click("#import-source-toggle")
    page.wait_for_timeout(400)

    assert page.get_attribute("#import-config", "data-collapsed") == "true"
    assert page.locator("#import-form").is_visible() is False
    assert _width(page, "#results-panel") > before + 150


def test_the_two_shells_keep_their_own_sizes(page):
    """`warden.shell.<name>.*` — the width that suits a scan toolbar is not the
    width that suits an import form, and collapsing one must not collapse both."""
    _show_preview(page)
    page.click("#import-source-toggle")
    page.wait_for_timeout(300)

    page.evaluate("import('/static/js/ui.js').then((m) => m.setWorkspace('audit')); void 0;")
    page.wait_for_timeout(300)
    assert page.get_attribute("#audit-toolbar", "data-collapsed") == "false", (
        "collapsing Import's source pane collapsed Audit's too"
    )


# --------------------------------------------------------------------------
# Jobs — the third workspace, and the one that had the shell's geometry
# already. It kept the third separately-wired divider; now there is one.
# --------------------------------------------------------------------------


def _show_jobs(page) -> None:
    page.evaluate("import('/static/js/ui.js').then((m) => m.setWorkspace('jobs')); void 0;")
    page.wait_for_timeout(400)


def test_the_job_list_is_the_jobs_workspace(page):
    """Job history is a list, so the list gets the window.

    It used to be the source step: four filters stacked down a 240px pane with
    the history crammed underneath them, while the report sheet held the other
    two-thirds showing "Select a job" until something was clicked. The filters
    are a toolbar over a full-width table now, and the report is a drawer.
    """
    _show_jobs(page)
    toolbar = page.locator("#workspace-jobs .workspace-toolbar").bounding_box()
    listing = page.locator("#jobs-list-panel").bounding_box()

    assert page.locator("#jobs-filter-type").is_visible() is True
    assert page.locator("#jobs-table").is_visible() is True
    # Filters above the list, not beside it, and no source pane at all.
    assert toolbar["y"] + toolbar["height"] <= listing["y"] + 1
    assert page.locator("#jobs-source").count() == 0
    assert page.locator("#jobs-shell > .shell-source").count() == 0
    # The list has the width the report sheet used to reserve.
    assert listing["width"] > 900, "the job list is not full width"


def test_the_jobs_report_is_a_drawer_that_starts_closed(page):
    """"Select a job to open its report sheet" was two-thirds of the window
    saying nothing had been clicked yet. The drawer only exists once one has."""
    _show_jobs(page)
    assert page.locator("#jobs-report-panel").is_visible() is False
    # The grip goes with the pane, same rule as every other inspector.
    assert page.locator("#jobs-report-divider").is_visible() is False
    assert page.locator("#jobs-detail-empty").count() == 0


def test_the_old_jobs_divider_is_gone(page):
    """resize.js wired this one by hand; shell.js wires it now."""
    _show_jobs(page)
    assert page.locator("#jobs-divider").count() == 0
    assert page.locator("#jobs-split").count() == 0
    assert page.locator("#jobs-report-divider").count() == 1


def test_each_workspace_keeps_its_own_collapsed_choice(page):
    """`warden.shell.<name>.*` — three shells, three sets of state."""
    _show_findings(page)
    page.click("#audit-source-toggle")
    page.wait_for_timeout(300)
    assert page.get_attribute("#audit-toolbar", "data-collapsed") == "true"

    page.evaluate("import('/static/js/ui.js').then((m) => m.setWorkspace('import')); void 0;")
    page.wait_for_timeout(300)
    assert page.get_attribute("#import-config", "data-collapsed") == "false"

    page.evaluate("import('/static/js/ui.js').then((m) => m.setWorkspace('settings')); void 0;")
    page.wait_for_timeout(300)
    assert page.get_attribute("#settings-source", "data-collapsed") == "false"

    # …and the one that was collapsed still is.
    _show_findings(page)
    assert page.get_attribute("#audit-toolbar", "data-collapsed") == "true"
    page.click("#audit-source-toggle")
    page.wait_for_timeout(300)


# --------------------------------------------------------------------------
# Users — the fourth workspace, and the last one holding a hand-wired divider.
# --------------------------------------------------------------------------


def _show_users(page) -> None:
    page.evaluate("import('/static/js/ui.js').then((m) => m.setWorkspace('user-editor')); void 0;")
    page.wait_for_timeout(500)


def _open_account(page) -> None:
    page.evaluate(
        "import('/static/js/user-editor.js').then((m) => m.openUserFromUrl({dn: 'CN=Maria Elliott,OU=Students,DC=mvsu,DC=edu'})); void 0;"
    )
    page.wait_for_timeout(700)


def test_users_views_are_tabs_and_create_is_a_button(page):
    """The five views are a tab strip over the grid; creating an account is not.

    These six controls used to be one vertical stack in the source pane, styled
    identically, holding three different kinds of thing: views, reports, and an
    action that writes to AD. "+ Create user" sitting fourth in a list of places
    to look was the tell. The views are tabs now and Create is a primary button
    beside them, so the styling says which one leaves a mark on the directory.
    """
    _show_users(page)
    tabs = page.locator("#workspace-user-editor .workspace-tabs")
    assert tabs.count() == 1

    for mode in ("directory", "find", "lookup", "duplicates", "recycle"):
        assert tabs.locator(f"#user-editor-mode-{mode}").count() == 1, mode
    # The action is in the row, but outside the tab list.
    assert tabs.locator("#user-editor-mode-create").count() == 0
    create = page.locator("#user-editor-mode-create")
    assert "btn-primary" in (create.get_attribute("class") or "")

    # The strip sits above the grid rather than beside it, and stays one line.
    strip = tabs.bounding_box()
    master = page.locator("#user-editor-master").bounding_box()
    assert strip["y"] + strip["height"] <= master["y"] + 1
    assert tabs.evaluate("el => el.scrollHeight <= el.clientHeight + 2")


def test_users_has_no_source_pane(page):
    """Nothing is left to configure from a left-hand column.

    Every view here either fills the grid or is a form in the results area, so
    once the mode stack became a tab strip the pane held only a "Recent" list
    that is hidden until an account has been opened — an empty bordered column
    on first load. The grid takes that width instead.
    """
    _show_users(page)
    assert page.locator("#users-shell > .shell-source").count() == 0
    assert page.locator("#user-editor-recent").is_visible() is False


def test_the_detail_pane_is_absent_until_an_account_is_chosen(page):
    """It used to be a permanent second column with a placeholder in it.

    An empty pane holding the words "select an account" is a pane spending
    real estate to say it has nothing to show. Now it is simply not there, and
    the grid has that width until an account is picked.
    """
    _show_users(page)
    assert page.locator("#user-editor-detail-column").is_visible() is False
    assert page.locator("#user-editor-divider").is_visible() is False
    assert page.locator("#user-editor-detail-empty").count() == 0, (
        "the placeholder is still in the markup"
    )
    wide = _width(page, "#user-editor-master")

    _open_account(page)
    assert page.locator("#user-editor-detail-column").is_visible() is True
    assert page.locator("#user-editor-divider").is_visible() is True
    assert "Maria Elliott" in page.inner_text("#user-editor-detail-column")
    assert _width(page, "#user-editor-master") < wide - 200, (
        "the detail pane opened without taking width from the grid"
    )


def test_closing_the_detail_pane_gives_the_grid_its_width_back(page):
    _show_users(page)
    wide = _width(page, "#user-editor-master")
    _open_account(page)
    assert _width(page, "#user-editor-master") < wide - 200

    page.click("#user-editor-detail-close")
    page.wait_for_timeout(400)
    assert page.locator("#user-editor-detail-column").is_visible() is False
    assert abs(_width(page, "#user-editor-master") - wide) < 4


def test_no_hand_wired_dividers_are_left(page):
    """Plan 03's actual promise. initResizers() is down to the app sidebar."""
    _show_users(page)
    assert page.locator("#user-editor-split").count() == 0
    source = page.evaluate(
        "fetch('/static/js/resize.js').then((r) => r.text())"
    )
    for gone in ("user-editor-divider", "jobs-divider", "results-resizer", "makeResizer("):
        assert gone not in source, f"resize.js still wires {gone}"
    assert "app-sidebar-divider" in source


# --------------------------------------------------------------------------
# Settings — the fifth and last, and the one that had grown its own two-column
# console in plan 10. Its 900px breakpoint was a fourth answer to "when do
# panes stack", after the shell's 1024, Users' 1280 and Jobs' 1024.
# --------------------------------------------------------------------------


def _show_settings(page) -> None:
    page.evaluate("import('/static/js/ui.js').then((m) => m.setWorkspace('settings')); void 0;")
    page.wait_for_timeout(500)


def test_settings_nav_is_the_source_pane(page):
    _show_settings(page)
    source = page.locator("#settings-source").bounding_box()
    panel = page.locator("#settings-panel").bounding_box()

    assert page.locator("#settings-source #settings-search").count() == 1
    assert page.locator("#settings-source #settings-nav").count() == 1
    assert page.locator("#settings-nav button").count() >= 8, "the section nav did not build"
    assert source["x"] + source["width"] <= panel["x"] + 1


def test_save_no_longer_scrolls_away(page):
    """Sixty controls in ten fieldsets, and Save used to scroll with them.

    The whole workspace was one scroll region, so on any section past the first
    the Save button was somewhere above the viewport. Only the form scrolls now.
    """
    _show_settings(page)
    before = page.locator("#settings-save-btn").bounding_box()
    page.eval_on_selector("#settings-form", "el => el.scrollTop = el.scrollHeight")
    page.wait_for_timeout(300)
    after = page.locator("#settings-save-btn").bounding_box()

    assert page.locator("#settings-save-btn").is_visible() is True
    assert abs(after["y"] - before["y"]) < 2, "Save moved when the form scrolled"


def test_the_source_toggle_never_sits_on_the_pane_content(page):
    """The toggle floats over the pane's top-right corner.

    In Settings the first child is a screen-reader-only label, so a rule written
    for "the first child" reserved space on an invisible element and the chevron
    landed on the search box's border.
    """
    def overlaps(a, b):
        return (
            a["x"] < b["x"] + b["width"]
            and b["x"] < a["x"] + a["width"]
            and a["y"] < b["y"] + b["height"]
            and b["y"] < a["y"] + a["height"]
        )

    # Rectangles, not horizontal extent: a control that ends past the toggle's
    # left edge is fine as long as it sits below it, which most of them do.
    # Users is absent: its source pane is gone, so there is no toggle to clear.
    # Audit's first pane control is the stale-days field now that the mode
    # buttons are a tab strip above the shell rather than the pane's first row.
    for show, content_sel, toggle_sel in (
        (_show_settings, "#settings-search", "#settings-source-toggle"),
        (_show_findings, "#audit-stale-days", "#audit-source-toggle"),
        (_show_preview, "#import-mode-paste", "#import-source-toggle"),
    ):
        show(page)
        content = page.locator(content_sel).bounding_box()
        toggle = page.locator(toggle_sel).bounding_box()
        assert not overlaps(content, toggle), f"{content_sel} sits under {toggle_sel}"


def test_every_workspace_is_on_the_shell(page):
    """Plan 03, stated as one assertion."""
    _show_settings(page)
    for container in (
        "#import-shell",
        "#audit-shell",
        "#jobs-shell",
        "#users-shell",
        "#settings-shell",
    ):
        assert page.locator(container).count() == 1, f"{container} is missing"

    # A source pane where there is something to configure. Users and Jobs have
    # nothing — see test_users_has_no_source_pane and
    # test_the_job_list_is_the_jobs_workspace.
    for container in ("#import-shell", "#audit-shell", "#settings-shell"):
        assert page.locator(f"{container} > .shell-source").count() == 1, (
            f"{container} has no source pane"
        )


def test_activity_dock_is_always_visible(page):
    """The activity strip is in-flow at the bottom of main — idle, not hidden."""
    _show_settings(page)
    dock = page.locator("#activity-pane")
    assert dock.count() == 1
    assert dock.is_visible()
    assert "activity-pane-collapsed" in (dock.get_attribute("class") or "")


# --------------------------------------------------------------------------
# Plan 09 — the account record as tabs, in the pane plan 03 built for it.
# --------------------------------------------------------------------------


def test_the_account_record_is_tabbed(page):
    _show_users(page)
    _open_account(page)

    labels = page.locator("#ue-tabs .ue-tab").all_inner_texts()
    assert labels == ["Identity", "Mail & proxies", "Cloud", "Authentication", "Lifecycle"]
    # One tab's panels at a time — nine panels in one scrolling column is the
    # thing this replaced.
    assert page.locator("#ue-given-name").is_visible() is True
    assert page.locator("#ue-cloud-check-btn").is_visible() is False

    page.click("#ue-tabs .ue-tab >> nth=2")
    page.wait_for_timeout(200)
    assert page.locator("#ue-cloud-check-btn").is_visible() is True
    assert page.locator("#ue-given-name").is_visible() is False


def test_a_pending_edit_is_visible_from_every_tab(page):
    """Why the action bar is outside the tabs.

    Tabs create a new way to lose an edit: change a surname, switch to Cloud,
    and the pending change is off screen with nothing saying so. The count is
    visible from every tab, and the tab holding the edit is marked.
    """
    _show_users(page)
    _open_account(page)
    assert page.inner_text("#ue-dirty-count") == "No changes"

    page.fill("#ue-given-name", "Maria R")
    page.wait_for_timeout(250)
    assert page.inner_text("#ue-dirty-count") == "1 unsaved change"
    assert page.locator("#ue-tabs .ue-tab-dirty").count() == 1

    page.click("#ue-tabs .ue-tab >> nth=2")
    page.wait_for_timeout(250)
    assert page.locator("#ue-given-name").is_visible() is False
    assert page.inner_text("#ue-dirty-count") == "1 unsaved change", (
        "the pending edit vanished when its tab did"
    )
    assert page.locator("#ue-tabs .ue-tab-dirty").count() == 1
    assert page.locator("#ue-dirty-count").is_visible() is True


def test_reloading_a_record_clears_the_count(page):
    """A reload after a live save is saved changes, not unsaved ones."""
    _show_users(page)
    _open_account(page)
    page.fill("#ue-given-name", "Maria R")
    page.wait_for_timeout(250)
    assert page.inner_text("#ue-dirty-count") == "1 unsaved change"

    _open_account(page)
    page.wait_for_timeout(300)
    assert page.inner_text("#ue-dirty-count") == "No changes"


def test_the_tab_strip_survives_a_reload_while_another_tab_was_active(page):
    """Rebuilding tabs after Cloud check must not drop on-prem tabs from the strip."""
    _show_users(page)
    _open_account(page)
    page.click("#ue-tabs .ue-tab >> nth=2")
    page.wait_for_timeout(200)
    assert page.locator("#ue-cloud-check-btn").is_visible() is True

    _open_account(page)
    page.wait_for_timeout(300)
    labels = page.locator("#ue-tabs .ue-tab").all_inner_texts()
    assert labels == ["Identity", "Mail & proxies", "Cloud", "Authentication", "Lifecycle"]


def test_the_tab_strip_stays_one_row(page):
    """Two-row-sometimes is worse than scrolling: it moves the fields beneath it
    every time the pane is resized."""
    _show_users(page)
    _open_account(page)
    strip = page.locator("#ue-tabs").bounding_box()
    tab = page.locator("#ue-tabs .ue-tab").first.bounding_box()
    assert strip["height"] < tab["height"] * 1.8, "the tab strip wrapped to two rows"


# --------------------------------------------------------------------------
# Plan 05 — the action tray. Dry run as a mode, not a twin of every button.
# --------------------------------------------------------------------------


def _select_first_finding(page):
    _show_findings(page)
    page.check("#audit-table tr[data-audit-key='k1'] .audit-row-select")
    page.wait_for_timeout(350)


def test_the_tray_is_absent_until_rows_are_selected(page):
    """It was mounted whenever the grid had rows — eight controls, half of them
    writes to production, offering to act on an empty selection."""
    _show_findings(page)
    assert page.locator("#audit-action-bar").is_visible() is False

    _select_first_finding(page)
    assert page.locator("#audit-action-bar").is_visible() is True

    page.uncheck("#audit-table tr[data-audit-key='k1'] .audit-row-select")
    page.wait_for_timeout(350)
    assert page.locator("#audit-action-bar").is_visible() is False


def test_dry_run_is_a_mode_not_a_second_button(page):
    """Two buttons where there were four, and the same two either way."""
    _select_first_finding(page)
    dry = page.locator("#audit-tray-actions button").all_inner_texts()
    assert dry == ["Dry-run Move OU", "Dry-run Disable"]
    assert page.get_attribute("#audit-action-bar", "data-mode") == "dry"

    page.uncheck("#audit-dry-run")
    page.wait_for_timeout(250)
    live = page.locator("#audit-tray-actions button").all_inner_texts()
    assert live == ["Move OU", "Disable"]
    assert page.get_attribute("#audit-action-bar", "data-mode") == "live"
    # Same count: the mode replaced the twin, it did not hide it.
    assert len(dry) == len(live)


def test_dry_run_is_the_default_a_reload_comes_back_to(page):
    """An operator who last ran live should not return to an armed tray."""
    _select_first_finding(page)
    page.uncheck("#audit-dry-run")
    page.wait_for_timeout(250)
    assert page.get_attribute("#audit-action-bar", "data-mode") == "live"

    page.reload(wait_until="commit")
    page.wait_for_timeout(1500)
    _select_first_finding(page)
    assert page.get_attribute("#audit-action-bar", "data-mode") == "dry", (
        "the tray came back armed for live writes"
    )


def test_the_tray_offers_only_what_the_mode_supports(page):
    """Cloud rows are never offered AD disable."""
    _select_first_finding(page)
    assert page.locator("#audit-tray-actions [data-tray-action='disable']").count() == 1
    assert page.locator("#audit-tray-actions [data-tray-action='cloud-delete']").count() == 0
    # The move target OU belongs to one action and travels with it.
    assert page.locator("[data-tray-field-for='move']").is_visible() is True

    page.evaluate(
        "import('/static/js/ui.js').then((m) => m.renderAuditResults({rows: [], run_type: 'cloud_audit'})); void 0;"
    )
    page.wait_for_timeout(400)
    assert page.locator("#audit-tray-actions [data-tray-action='disable']").count() == 0
    assert page.locator("[data-tray-field-for='move']").is_visible() is False


# --------------------------------------------------------------------------
# Plan 07 — the command palette, on the registry plan 05 built.
# --------------------------------------------------------------------------


def _open_palette(page):
    """Open quick search and wait for rows, rather than for a fixed 350 ms.

    The local providers answer synchronously, but "synchronously" still means a
    turn of the event loop, and under a full suite of browser tests that turn
    can land after an arbitrary sleep. Waiting on the condition is the fix; the
    sleep was flaky exactly often enough to look like a real failure.
    """
    page.keyboard.press("Control+k")
    page.wait_for_function("() => document.getElementById('palette')?.open", timeout=5000)
    page.wait_for_function(
        "() => document.querySelectorAll('#palette-results .palette-item').length > 0",
        timeout=5000,
    )


def test_ctrl_k_opens_and_closes_the_palette(page):
    assert page.evaluate("document.getElementById('palette').open") is False
    _open_palette(page)
    assert page.evaluate("document.getElementById('palette').open") is True

    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert page.evaluate("document.getElementById('palette').open") is False


def test_navigation_is_read_from_the_tabs(page):
    """A workspace added to the markup is reachable without touching palette.js."""
    _open_palette(page)
    labels = page.locator("#palette-results .palette-item .palette-label").all_inner_texts()
    for workspace in ("Import", "AD Audit", "Users", "Jobs", "Settings"):
        assert workspace in labels


def test_every_command_shows_its_shortcut(page):
    """A shortcut nobody is told about is a shortcut nobody uses."""
    _open_palette(page)
    rows = page.locator("#palette-results .palette-item")
    hints = [
        rows.nth(i).locator(".palette-hint").inner_text()
        for i in range(rows.count())
        if rows.nth(i).locator(".palette-label").inner_text() in ("Import", "Collapse or expand the sidebar")
    ]
    assert "Alt+1" in hints
    assert "Ctrl+B" in hints


def test_typing_a_name_finds_the_person(page):
    """Four clicks to two keystrokes — the reason this plan exists."""
    _open_palette(page)
    page.fill("#palette-input", "Maria")
    page.wait_for_timeout(900)

    labels = page.locator("#palette-results .palette-item .palette-label").all_inner_texts()
    assert "Maria Elliott" in labels
    # inner_text renders the CSS, and the kind column is uppercased there.
    kinds = [k.lower() for k in page.locator("#palette-results .palette-item .palette-kind").all_inner_texts()]
    assert "account" in kinds


def test_choosing_a_person_opens_them_in_users(page):
    _open_palette(page)
    page.fill("#palette-input", "Maria")
    page.wait_for_timeout(900)
    page.click("#palette-results .palette-item >> nth=0")
    page.wait_for_timeout(800)

    assert page.evaluate("document.getElementById('palette').open") is False
    assert page.locator("#workspace-user-editor").is_visible() is True
    assert "Maria Elliott" in page.inner_text("#user-editor-detail-column")


def test_the_palette_never_runs_a_destructive_action_itself(page):
    """It reaches the control that owns the action; that control still raises
    the consent dialog. The palette is not a second path around the guard rail."""
    _open_palette(page)
    page.fill("#palette-input", "Restart")
    page.wait_for_timeout(400)
    page.click("#palette-results .palette-item >> nth=0")
    page.wait_for_timeout(700)

    assert page.evaluate("document.getElementById('consent-dialog').open") is True
    assert page.evaluate("document.getElementById('consent-confirm').disabled") is True, (
        "the restart was armed without the typed phrase"
    )
    page.evaluate("document.getElementById('consent-cancel').click()")


def test_grid_rows_do_not_touch_the_panel_frame(page):
    """Audit and Import inset their content by nothing but the panel border,
    so rows sat against the frame while Jobs, Settings and Users sat 12px
    inside it. Measured before the fix: 1px against 13px.

    The header bands above the grid keep the edge on purpose — their bottom
    rule is what separates chrome from data — so this checks the cells.
    """
    def gutter(selector):
        return page.eval_on_selector(
            selector,
            "el => [parseInt(getComputedStyle(el).paddingLeft, 10),"
            " parseInt(getComputedStyle(el).paddingRight, 10)]",
        )

    _show_findings(page)
    assert gutter("#audit-findings-panel .table-wrap") == [12, 12]
    _show_preview(page)
    assert gutter("#results-panel .table-wrap") == [12, 12]


def test_panel_content_clears_the_frame_at_every_density(page):
    """The test that would have caught this three attempts ago.

    Two earlier fixes asserted a specific padding on a specific element, and
    both passed while the operator was still looking at content on the frame —
    because they only ever ran at comfortable density, and
    `.panel.flex { padding: 0 }` applied at compact and dense. So this asserts
    the property that matters, not the mechanism: whatever a panel's first
    heading is, it does not sit on the panel's border, at any density.
    """
    _show_users(page)
    for density in ("comfortable", "compact", "dense"):
        page.evaluate(f"document.documentElement.setAttribute('data-density', '{density}')")
        page.wait_for_timeout(250)
        inset = page.evaluate(
            """(() => {
                const panel = document.querySelector('#user-editor-directory-panel');
                const heading = panel.querySelector('h2');
                return Math.round(heading.getBoundingClientRect().left
                                  - panel.getBoundingClientRect().left);
            })()"""
        )
        assert inset >= 5, f"at {density} the Directory heading sits {inset}px from the frame"
    page.evaluate("document.documentElement.setAttribute('data-density', 'comfortable')")


def test_the_grid_keeps_its_row_dividers(page):
    """An earlier attempt at the gutter set border-collapse: separate, which
    silently dropped every row rule the divide-y classes draw."""
    _show_findings(page)
    width = page.eval_on_selector(
        "#audit-table tbody tr:nth-child(2)",
        "el => parseFloat(getComputedStyle(el).borderTopWidth)",
    )
    assert width > 0, "the row dividers are gone"
