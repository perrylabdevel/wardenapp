"""Drive the consent dialog in a real browser.

`test_frontend_wiring.py` catches a module that fails to import and a handler
wired to an id that is not there. It cannot catch the failure mode that matters
most here: a dialog that opens but never resolves, or — far worse — one that
resolves as consent when the operator pressed Escape.

So this one runs Chromium. It is opt-in: without Playwright installed it skips
rather than failing, and it is not part of the dependency set the app needs to
run. Install with `pip install playwright` to enable it locally and in CI.

The bug this was written against was real. Migrating the 38 `window.confirm`
call sites left a stray `);` in user-editor.js, which the Python suite passed
straight over — every test stayed green while the entire module graph failed to
evaluate and the app rendered as a dead page.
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


@pytest.fixture(scope="module")
def page(base_url):
    executable = _chromium_path()
    if not executable:
        pytest.skip("No Chromium build found for Playwright.")

    with playwright_api.sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"], executable_path=executable)
        page = browser.new_page()

        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.goto(base_url, wait_until="commit", timeout=20000)
        page.wait_for_timeout(2000)

        # A module-graph failure shows up here and nowhere else in the suite.
        assert not errors, "the page raised JavaScript errors on load:\n  " + "\n  ".join(errors)

        page.evaluate(
            """
            window.__mod = null;
            import('/static/js/confirm-dialog.js').then((m) => {
                m.wireConfirmDialog();
                window.__mod = m;
            });
            void 0;
            """
        )
        page.wait_for_timeout(500)
        page.errors = errors  # type: ignore[attr-defined]
        yield page
        browser.close()


def _open(page, options: str, var: str) -> None:
    """Open the dialog and stash its eventual answer on `window[var]`.

    The trailing `void 0` matters: Playwright awaits the completion value of the
    script, so leaving the pending promise there would deadlock the test against
    a dialog only this test can dismiss.
    """
    page.evaluate(
        f"""
        window.{var} = 'PENDING';
        window.__mod.confirmAction({options}).then((v) => {{ window.{var} = v; }});
        void 0;
        """
    )
    page.wait_for_timeout(400)


def test_dialog_shows_the_manifest_it_was_given(page):
    _open(
        page,
        """{
            title: 'Disable 3 accounts',
            tier: 'high',
            intent: 'Move to OU=DISABLED',
            phrase: 'DISABLE',
            rows: window.__mod.accountRows([
                {display_name: 'A One', user_principal_name: 'a1@mvsu.edu'},
                {display_name: 'B Two', user_principal_name: 'b2@mvsu.edu'},
                {display_name: 'C Three', user_principal_name: 'c3@mvsu.edu'},
            ], {tone: 'warn'}),
        }""",
        "__r",
    )

    assert page.evaluate("document.getElementById('consent-dialog').open") is True
    assert page.evaluate("document.querySelectorAll('#consent-manifest-rows tr').length") == 3
    # The thing a native dialog could never do: name the accounts.
    assert "a1@mvsu.edu" in page.inner_text("#consent-manifest-rows")

    page.evaluate("document.getElementById('consent-cancel').click()")
    page.wait_for_timeout(200)


def test_typed_phrase_gates_the_confirm_button(page):
    _open(page, "{title: 'T', tier: 'high', phrase: 'DISABLE'}", "__r")

    disabled = "document.getElementById('consent-confirm').disabled"
    assert page.evaluate(disabled) is True, "confirm was live before the phrase was typed"

    page.fill("#consent-phrase-input", "wrong")
    assert page.evaluate(disabled) is True, "a wrong phrase unlocked confirm"

    # Case-insensitive and trimmed, matching what the old helper accepted.
    page.fill("#consent-phrase-input", "  disable  ")
    assert page.evaluate(disabled) is False, "the correct phrase did not unlock confirm"

    page.evaluate("document.getElementById('consent-confirm').click()")
    page.wait_for_timeout(300)
    assert page.evaluate("window.__r") == "confirm"
    assert page.evaluate("document.getElementById('consent-dialog').open") is False


def test_cancel_resolves_as_cancelled(page):
    _open(page, "{title: 'T'}", "__r")
    page.evaluate("document.getElementById('consent-cancel').click()")
    page.wait_for_timeout(300)
    assert page.evaluate("window.__r") == ""


def test_escape_never_resolves_as_consent(page):
    """The safety property. Esc closes a <dialog> natively, with no click.

    If the close handler did not settle the promise as cancelled, a dismissed
    dialog would either hang the action forever or — depending on how the call
    site checked it — read as approval.
    """
    _open(page, "{title: 'T'}", "__r")
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    assert page.evaluate("window.__r") == "", "Escape did not resolve as cancelled"
    assert page.evaluate("document.getElementById('consent-dialog').open") is False


def test_dry_run_is_distinct_from_confirm(page):
    """The escape hatch has to be tellable apart from consent.

    Call sites branch on it to re-run themselves in dry-run mode; if it came back
    as CONFIRMED the safe button would perform the live action.
    """
    _open(page, "{title: 'T', dryRunLabel: 'Dry-run instead'}", "__r")
    page.evaluate("document.getElementById('consent-dry-run').click()")
    page.wait_for_timeout(300)
    assert page.evaluate("window.__r") == "dry-run"


# ---------------------------------------------------------------------------
# who a mailing is actually going to
# ---------------------------------------------------------------------------


def _recipients(page, accounts, mode="personal", to_address=""):
    return page.evaluate(
        """
        ([accounts, mode, toAddress]) =>
          import('/static/js/sso-dispatch.js').then((m) =>
            m.recipientRows(accounts, mode, toAddress).map((r) => r.detail))
        """,
        [accounts, mode, to_address],
    )


def test_the_recipient_list_shows_where_the_mail_will_land(page):
    """It used to show each person's campus UPN — the one address personal mode
    does not use. Before mailing four hundred students, the list has to name the
    destination."""
    rows = _recipients(page, [{"display_name": "Maria", "user_principal_name": "m@mvsu.edu",
                               "finaid": "maria@gmail.com"}])
    assert rows == ["maria@gmail.com"]


def test_every_address_on_the_row_is_shown_not_just_the_first(page):
    """A source export can carry more than one, and the operator may want the
    other one."""
    rows = _recipients(page, [{"display_name": "Maria", "finaid": "maria@gmail.com",
                               "work1": "maria@work.example"}])
    assert rows == ["maria@gmail.com — also maria@work.example (work)"]


def test_several_addresses_in_one_cell_are_split_apart(page):
    """`a@x.com, b@y.com` in a single FINAID cell is two addresses, and showing
    it whole hides that there is a second one."""
    rows = _recipients(page, [{"display_name": "Maria",
                               "finaid": "maria@gmail.com; parent@example.org"}])
    assert rows == ["maria@gmail.com — also parent@example.org (personal)"]


def test_a_row_with_no_address_says_so_before_the_send(page):
    """Custom mode has nothing to fall back on, so it says so plainly."""
    rows = _recipients(page, [{"display_name": "Maria", "user_principal_name": "m@mvsu.edu"}],
                       mode="custom", to_address="")
    assert rows == ["no address on this row — will be reported, not sent"]


def test_personal_mode_says_the_address_is_looked_up_rather_than_claiming_none(page):
    """The account card reads AD, which has no personal address.

    The server recovers one from the job that created the account, so a row with
    no `finaid` in front of it is not a row with no address — and telling the
    operator "no address" before a send that will in fact find one is the wrong
    thing to say.
    """
    rows = _recipients(page, [{"display_name": "Maria", "user_principal_name": "m@mvsu.edu"}])
    assert rows == ["personal address looked up from job history at send time"]


def test_campus_mode_still_shows_the_campus_mailbox(page):
    rows = _recipients(page, [{"display_name": "Maria", "user_principal_name": "m@mvsu.edu",
                               "finaid": "maria@gmail.com"}], mode="campus")
    assert rows == ["m@mvsu.edu"]


def test_a_custom_address_is_shown_as_the_destination(page):
    rows = _recipients(page, [{"display_name": "Maria", "finaid": "maria@gmail.com"}],
                       mode="custom", to_address="dean@mvsu.edu")
    assert rows == ["dean@mvsu.edu"]
