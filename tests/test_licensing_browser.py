"""Drive the Licensing workspace in a real browser.

It was the seventh mode of AD Audit until it moved out, and the move is the
kind static checks cannot confirm: `test_frontend_wiring.py` proves the tab, the
panel and the module all exist, and none of that proves the tab reveals a
working grid or that ticking a resolved row arms the assign button.

The rules pinned here are the ones the move could plausibly have dropped on the
floor — a roster row that resolved to nothing must not be stageable, and the
two writes (assign a licence, move a licence group) read the same selection and
must not read it the same way.

Opt-in like the other browser suites: without Playwright it skips.
"""

from __future__ import annotations

import functools
import http.server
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

#: One roster preview covering every verdict that decides selectability.
#:
#: READY and ALREADY_ASSIGNED can be licensed; NEEDS_GROUP_MOVE is a different
#: write entirely; NOT_FOUND, AMBIGUOUS and NO_CLOUD_USER resolved to nothing a
#: licence can be put on, and staging one would only produce a failure with the
#: operator's name on it.
ROSTER_ROWS = """[
  {
    line_number: 2, campus_id: 'V00195688', status: 'READY',
    display_name: 'Maria Elliott', ad_display_name: 'Maria Elliott',
    sam_account_name: 'melliott3', user_principal_name: 'melliott3@mvsu.edu',
    cloud_id: '11111111-1111-1111-1111-111111111111',
    details: 'Ready to license'
  },
  {
    line_number: 3, campus_id: 'V00243241', status: 'ALREADY_ASSIGNED',
    display_name: 'Theo Ward', ad_display_name: 'Theo Ward',
    sam_account_name: 'tward', user_principal_name: 'tward@mvsu.edu',
    cloud_id: '22222222-2222-2222-2222-222222222222',
    details: 'Already holds Office 365 A1 for students'
  },
  {
    line_number: 4, campus_id: 'V00342134', status: 'NEEDS_GROUP_MOVE',
    display_name: 'Ada Quinn', sam_account_name: 'aquinn',
    user_principal_name: 'aquinn@mvsu.edu',
    group_move: {attribute: 'extensionAttribute4', value: 'A3', target_group: 'A3 students'},
    details: 'Licence comes from a dynamic group'
  },
  {
    line_number: 5, campus_id: 'V00999999', status: 'NOT_FOUND',
    display_name: 'Nobody Here', details: 'No AD account carries campus ID V00999999.'
  },
  {
    line_number: 6, campus_id: 'V00123123', status: 'AMBIGUOUS',
    display_name: 'Twice Over', details: '2 AD accounts carry campus ID V00123123.'
  },
  {
    line_number: 7, campus_id: 'V00456456', status: 'NO_CLOUD_USER',
    display_name: 'Not Synced', sam_account_name: 'nsynced',
    user_principal_name: 'nsynced@mvsu.edu',
    details: 'nsynced@mvsu.edu has not reached Entra yet.'
  }
]"""


def _chromium_path() -> str | None:
    for candidate in CHROMIUM_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - silence the request log
        pass

    def do_GET(self):  # noqa: N802 - stdlib naming
        if self.path == "/":
            self.path = "/static/index.html"
        return super().do_GET()


@pytest.fixture(scope="module")
def base_url():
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
    executable = _chromium_path()
    if not executable:
        pytest.skip("No Chromium build found for Playwright.")

    with playwright_api.sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"], executable_path=executable)
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.goto(base_url, wait_until="commit", timeout=20000)
        page.wait_for_timeout(1500)
        assert not errors, "the page raised JavaScript errors on load:\n  " + "\n  ".join(errors)

        yield page
        browser.close()


def _open_licensing(page) -> None:
    """Open the workspace through its tab, so the lazy wire-up runs for real."""
    page.click("#tab-licensing")
    page.wait_for_timeout(400)


def _render_roster(page) -> None:
    _open_licensing(page)
    page.evaluate(
        f"""
        import('/static/js/licensing.js').then((m) => {{
            m.renderLicensingResults({{rows: {ROSTER_ROWS}, run_type: 'license_roster', summary: {{READY: 1}}}});
        }});
        void 0;
        """
    )
    page.wait_for_selector("#licensing-table tr[data-roster-key]", timeout=5000)


def _selected_count(page) -> int:
    return int(page.locator("#licensing-selection-count").inner_text().split()[0])


def test_the_tab_opens_a_workspace_that_is_not_ad_audit(page):
    """The whole point of the move: it is its own screen now."""
    _open_licensing(page)
    assert page.locator("#workspace-licensing").is_visible()
    assert not page.locator("#workspace-audit").is_visible()
    assert page.locator("#licensing-toolbar").is_visible()
    assert page.locator("#license-sku").is_visible()


def test_ad_audit_no_longer_offers_a_licenses_mode(page):
    """It left; the toolbar must not still advertise it."""
    page.click("#tab-audit")
    page.wait_for_timeout(300)
    assert page.locator('[data-audit-mode="license"]').count() == 0
    assert page.locator("#audit-controls-license").count() == 0


def test_a_row_that_resolved_to_nothing_cannot_be_staged(page):
    """Three verdicts have no account to license, and each says why on hover."""
    _render_roster(page)
    for key, fragment in (("5", "No AD account"), ("6", "More than one"), ("7", "not reached Entra")):
        box = page.locator(f"tr[data-roster-key='{key}'] input.licensing-row-select")
        assert box.is_disabled(), f"row {key} should not be stageable"
        assert fragment in (box.get_attribute("title") or "")


def test_select_all_stages_only_the_rows_a_write_can_use(page):
    _render_roster(page)
    page.locator("#licensing-select-all").check()
    page.wait_for_timeout(200)
    # READY, ALREADY_ASSIGNED and NEEDS_GROUP_MOVE — not the three that resolved
    # to nothing.
    assert _selected_count(page) == 3


def test_assign_and_group_move_read_the_same_selection_differently(page):
    """Two writes, one tick-box column. Mixing them would licence the wrong rows.

    A group-move row must never reach the assign call — its licence comes from
    a dynamic group, and assigning directly would hand it the licence twice.
    """
    _render_roster(page)
    page.locator("#licensing-select-all").check()
    page.wait_for_timeout(200)

    assign = page.evaluate(
        """
        import('/static/js/licensing.js').then((m) =>
            m.getSelectedForAssign().map((r) => r.status).sort()
        )
        """
    )
    group_move = page.evaluate(
        """
        import('/static/js/licensing.js').then((m) =>
            m.getSelectedForGroupMove().map((r) => r.status).sort()
        )
        """
    )
    assert assign == ["ALREADY_ASSIGNED", "READY"]
    assert group_move == ["NEEDS_GROUP_MOVE"]


def test_the_action_tray_appears_only_once_something_is_staged(page):
    """A bar of writes above an empty selection offers to do nothing."""
    _render_roster(page)
    assert not page.locator("#licensing-action-bar").is_visible()

    page.locator("tr[data-roster-key='2'] input.licensing-row-select").check()
    page.wait_for_timeout(200)
    assert page.locator("#licensing-action-bar").is_visible()
    assert _selected_count(page) == 1


def test_the_verdict_filter_narrows_the_roster(page):
    _render_roster(page)
    page.select_option("#licensing-status-filter", "NOT_FOUND")
    page.wait_for_timeout(200)
    visible = page.eval_on_selector_all(
        "#licensing-table tr[data-roster-key]",
        "rows => rows.filter(r => r.offsetParent !== null).map(r => r.dataset.rosterKey)",
    )
    assert visible == ["5"]


def test_the_search_filter_matches_a_campus_id(page):
    _render_roster(page)
    page.fill("#licensing-search-filter", "V00342134")
    page.wait_for_timeout(300)
    visible = page.eval_on_selector_all(
        "#licensing-table tr[data-roster-key]",
        "rows => rows.filter(r => r.offsetParent !== null).map(r => r.dataset.rosterKey)",
    )
    assert visible == ["4"]
