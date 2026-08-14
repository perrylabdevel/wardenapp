"""Drive the AD Audit findings grid in a real browser.

Written as a safety net, deliberately, and before the change it is protecting.
The licensing screen renders through `displayAuditJobResult` like every other
audit mode, so moving Licenses to its own workspace means parameterising this
grid by panel — and the grid is wired to `audit-*` element ids in about twenty
places, several of them inside generated HTML strings. That is a refactor of
the most-used screen in the app, and the coverage over it today is indirect:
`test_shell_browser.py` proves the panes lay out and the inspector opens, and
`test_frontend_wiring.py` proves the ids exist in the markup. Neither can tell
you that ticking select-all skips the rows a remediation must not touch.

So this file pins the behaviour the parameterisation could plausibly break:
which rows are *selectable*, what the filters do to the grid and to the
selection, and whether switching mode leaves a stale selection behind. If the
grid is later split in two, these tests should pass unchanged against whichever
panel the audit workspace ends up owning.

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

#: Five on-prem findings chosen to cover every selectability rule at once.
#:
#: Two ordinary accounts; one OU_SUMMARY, which is a roll-up line rather than a
#: person and must never be tickable; one row the server marked
#: `actionable: false`; and one with no `distinguished_name`, which an on-prem
#: remediation has nothing to act on. A grid that ticks all five on select-all
#: would be staging a move of a summary row.
AD_FINDINGS = """[
  {
    audit_row_key: 'k-stale', category: 'STALE',
    display_name: 'Maria Elliott', sam_account_name: 'melliott3',
    user_principal_name: 'melliott3@mvsu.edu', extension_attribute3: 'V00195688',
    distinguished_name: 'CN=Maria Elliott,OU=Students,DC=mvsu,DC=edu',
    details: 'No logon in 411 days'
  },
  {
    audit_row_key: 'k-disabled', category: 'DISABLED',
    display_name: 'Theo Ward', sam_account_name: 'tward',
    user_principal_name: 'tward@mvsu.edu', extension_attribute3: 'V00243241',
    distinguished_name: 'CN=Theo Ward,OU=Disabled,DC=mvsu,DC=edu',
    details: 'Disabled 2024-08-02'
  },
  {
    audit_row_key: 'k-summary', category: 'OU_SUMMARY',
    display_name: 'OU=Students', details: '1841 accounts'
  },
  {
    audit_row_key: 'k-inactive', category: 'STALE', actionable: false,
    display_name: 'Priya Raman', sam_account_name: 'praman',
    distinguished_name: 'CN=Priya Raman,OU=Staff,DC=mvsu,DC=edu',
    details: 'Already queued elsewhere'
  },
  {
    audit_row_key: 'k-nodn', category: 'STALE',
    display_name: 'Cloud Only Person', user_principal_name: 'cloudonly@mvsu.edu',
    details: 'No on-prem object'
  }
]"""

#: Cloud findings. SOFT_DELETED is selectable for restore but not for delete,
#: and a row with no `cloud_id` has nothing for Graph to act on.
CLOUD_FINDINGS = """[
  {
    audit_row_key: 'c-stale', category: 'STALE', cloud_id: '11111111-1111-1111-1111-111111111111',
    display_name: 'Alba Reyes', user_principal_name: 'areyes@mvsu.edu',
    details: 'No sign-in in 300 days'
  },
  {
    audit_row_key: 'c-deleted', category: 'SOFT_DELETED', cloud_id: '22222222-2222-2222-2222-222222222222',
    display_name: 'Deleted Person', user_principal_name: 'gone@mvsu.edu',
    details: 'In the Entra recycle bin'
  },
  {
    audit_row_key: 'c-nocloud', category: 'STALE',
    display_name: 'No Cloud Id', user_principal_name: 'nocloud@mvsu.edu',
    details: 'Never synced'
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
    """A fresh page per test — the grid persists column layout per run type."""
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


def _render(page, *, mode: str, rows: str, run_type: str) -> None:
    page.evaluate(
        f"""
        import('/static/js/ui.js').then((m) => {{
            m.setWorkspace('audit');
            m.setAuditUiMode('{mode}');
            m.renderAuditResults({{rows: {rows}, run_type: '{run_type}'}});
        }});
        void 0;
        """
    )
    page.wait_for_selector("#audit-table tr[data-audit-key]", timeout=5000)


def _visible_keys(page) -> list[str]:
    return page.eval_on_selector_all(
        "#audit-table tr[data-audit-key]",
        "rows => rows.filter(r => r.offsetParent !== null).map(r => r.dataset.auditKey)",
    )


def _selected_count(page) -> int:
    text = page.locator("#audit-selection-count").inner_text()
    return int(text.split()[0])


# ---------- selectability ----------


def test_a_roll_up_row_cannot_be_ticked(page):
    """OU_SUMMARY is a count, not a person. Staging it would move an OU.

    Disabled rather than absent, and carrying the reason — the same rule the
    gated buttons follow, because a missing control is a mystery.
    """
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    summary = page.locator("tr[data-audit-key='k-summary'] input.audit-row-select")
    assert summary.is_disabled()
    assert "roll-up" in (summary.get_attribute("title") or "")
    assert not page.locator("tr[data-audit-key='k-stale'] input.audit-row-select").is_disabled()


def test_select_all_skips_every_row_a_remediation_cannot_act_on(page):
    """The rule the grid exists to enforce, and the one a refactor would lose.

    Of five findings only two are actionable on-prem: the roll-up is not a
    person, one is flagged `actionable: false` by the server, and one has no
    distinguished name for an on-prem move to target.
    """
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    page.locator("#audit-select-all").check()
    page.wait_for_timeout(200)

    assert _selected_count(page) == 2
    keys = page.evaluate(
        """
        import('/static/js/ui.js').then((m) =>
            m.getSelectedAuditRowsForAdRemediation().map((r) => r.audit_row_key).sort()
        )
        """
    )
    assert keys == ["k-disabled", "k-stale"]


def test_a_cloud_row_with_no_cloud_id_is_not_selectable(page):
    """Graph has nothing to act on, so ticking it would only produce a failure."""
    _render(page, mode="cloud", rows=CLOUD_FINDINGS, run_type="cloud_audit")
    page.locator("#audit-select-all").check()
    page.wait_for_timeout(200)

    assert page.locator("tr[data-audit-key='c-nocloud'] input.audit-row-select").is_disabled()
    assert _selected_count(page) == 2


def test_a_soft_deleted_row_is_offered_to_restore_and_not_to_delete(page):
    """Two remediations read the same selection and must not read it the same.

    Deleting something Entra has already deleted is the failure being kept out.
    """
    _render(page, mode="cloud", rows=CLOUD_FINDINGS, run_type="cloud_audit")
    page.locator("#audit-select-all").check()
    page.wait_for_timeout(200)

    delete_keys = page.evaluate(
        """
        import('/static/js/ui.js').then((m) =>
            m.getSelectedAuditRowsForCloudRemediation().map((r) => r.audit_row_key).sort()
        )
        """
    )
    restore_keys = page.evaluate(
        """
        import('/static/js/ui.js').then((m) =>
            m.getSelectedAuditRowsForCloudRestore().map((r) => r.audit_row_key).sort()
        )
        """
    )
    assert "c-deleted" not in delete_keys
    assert "c-deleted" in restore_keys


# ---------- filters ----------


def test_the_category_filter_narrows_the_grid(page):
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    page.select_option("#audit-category-filter", "DISABLED")
    page.wait_for_timeout(200)
    assert _visible_keys(page) == ["k-disabled"]


def test_the_search_filter_matches_across_the_row(page):
    """Not just the display name — an operator pastes whatever they were given."""
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    page.fill("#audit-search-filter", "V00243241")
    page.wait_for_timeout(300)
    assert _visible_keys(page) == ["k-disabled"]


def test_filtering_does_not_silently_drop_a_selection(page):
    """A hidden row is still staged, and the count has to keep saying so.

    Whichever way this behaves, it must be deliberate: an operator who ticks
    twelve rows, filters, and runs a remediation is entitled to know whether
    they just acted on twelve or on one.
    """
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    page.locator("tr[data-audit-key='k-stale'] input.audit-row-select").check()
    page.wait_for_timeout(150)
    assert _selected_count(page) == 1

    page.select_option("#audit-category-filter", "DISABLED")
    page.wait_for_timeout(200)
    assert _visible_keys(page) == ["k-disabled"]
    assert _selected_count(page) == 1, "filtering a staged row out of view unstaged it"


# ---------- mode switching ----------


def test_switching_mode_swaps_the_source_controls(page):
    """The toolbar table's job, in a browser rather than by reading the table."""
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    assert page.locator("#audit-controls-scan").is_visible()
    assert not page.locator("#audit-controls-compare").is_visible()

    page.evaluate("import('/static/js/ui.js').then((m) => m.setAuditUiMode('compare')); void 0;")
    page.wait_for_timeout(200)
    assert not page.locator("#audit-controls-scan").is_visible()
    assert page.locator("#audit-controls-compare").is_visible()


def test_only_the_hygiene_scans_offer_the_stale_day_threshold(page):
    """Writing the toolbar down as data surfaced this; here it is on screen."""
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    assert page.locator("#audit-stale-wrap").is_visible()

    page.evaluate("import('/static/js/ui.js').then((m) => m.setAuditUiMode('sync')); void 0;")
    page.wait_for_timeout(200)
    assert not page.locator("#audit-stale-wrap").is_visible()


def test_each_mode_shows_only_its_own_run_button(page):
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    assert page.locator("#audit-run-btn").is_visible()
    assert not page.locator("#cloud-audit-btn").is_visible()

    page.evaluate("import('/static/js/ui.js').then((m) => m.setAuditUiMode('cloud')); void 0;")
    page.wait_for_timeout(200)
    assert not page.locator("#audit-run-btn").is_visible()
    assert page.locator("#cloud-audit-btn").is_visible()


def test_an_ad_selection_is_not_offered_to_a_cloud_remediation(page):
    """The mode guards, from the grid's side.

    Rows staged in one mode must not reach another mode's action — the same
    tick means different things to a move and to a soft-delete.
    """
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    page.locator("#audit-select-all").check()
    page.wait_for_timeout(200)

    cloud_keys = page.evaluate(
        """
        import('/static/js/ui.js').then((m) =>
            m.getSelectedAuditRowsForCloudRemediation().map((r) => r.audit_row_key)
        )
        """
    )
    assert cloud_keys == []


# ---------- summary ----------


def test_the_summary_strip_counts_what_the_scan_found(page):
    _render(page, mode="ad", rows=AD_FINDINGS, run_type="ad_audit")
    summary = page.locator("#audit-summary").inner_text()
    assert "STALE" in summary
    assert "DISABLED" in summary
