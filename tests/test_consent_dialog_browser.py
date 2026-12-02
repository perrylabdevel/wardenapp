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
    assert rows == ["Banner HOM1 / HOM2, else maria@gmail.com"]


def test_every_address_on_the_row_is_shown_not_just_the_first(page):
    """A source export can carry more than one, and the operator may want the
    other one."""
    rows = _recipients(page, [{"display_name": "Maria", "finaid": "maria@gmail.com",
                               "work1": "maria@work.example"}])
    assert rows == ["Banner HOM1 / HOM2, else maria@gmail.com — also maria@work.example (work)"]


def test_several_addresses_in_one_cell_are_split_apart(page):
    """`a@x.com, b@y.com` in a single FINAID cell is two addresses, and showing
    it whole hides that there is a second one."""
    rows = _recipients(page, [{"display_name": "Maria",
                               "finaid": "maria@gmail.com; parent@example.org"}])
    assert rows == ["Banner HOM1 / HOM2, else maria@gmail.com — also parent@example.org (personal)"]


def test_a_row_with_no_address_says_so_before_the_send(page):
    """Custom mode has nothing to fall back on, so it says so plainly."""
    rows = _recipients(page, [{"display_name": "Maria", "user_principal_name": "m@mvsu.edu"}],
                       mode="custom", to_address="")
    assert rows == ["no address on this row — will be reported, not sent"]


def test_personal_mode_says_the_address_is_looked_up_rather_than_claiming_none(page):
    """The account card reads AD, which has no personal address.

    The server reads Banner and then the job that created the account, so a row
    with no `finaid` in front of it is not a row with no address — and telling
    the operator "no address" before a send that will in fact find one is the
    wrong thing to say.
    """
    rows = _recipients(page, [{"display_name": "Maria", "user_principal_name": "m@mvsu.edu"}])
    assert rows == ["Banner HOM1 / HOM2, else the address recorded at import"]


def test_campus_mode_still_shows_the_campus_mailbox(page):
    rows = _recipients(page, [{"display_name": "Maria", "user_principal_name": "m@mvsu.edu",
                               "finaid": "maria@gmail.com"}], mode="campus")
    assert rows == ["m@mvsu.edu"]


def test_a_custom_address_is_shown_as_the_destination(page):
    rows = _recipients(page, [{"display_name": "Maria", "finaid": "maria@gmail.com"}],
                       mode="custom", to_address="dean@mvsu.edu")
    assert rows == ["dean@mvsu.edu"]


# ---------------------------------------------------------------------------
# the admin suppression toggle
# ---------------------------------------------------------------------------
#
# The toggle answers CONFIRMED without rendering anything, which makes its
# failure modes the same shape as Escape's: getting it wrong either takes the
# dialog away from someone it was never meant to leave, or leaves an action
# hanging on a dialog that never opened. Both are invisible to the static
# checks, so they are checked here against the real module.


def _configure(page, *, suppress: bool, permissions) -> None:
    """Set the two gates the way `/api/config` and `/api/auth/me` would.

    `permissions=None` is the case that matters most: it is what the browser
    holds when the identity call has not answered, and it must never be the
    thing that turns the dialogs off.
    """
    page.evaluate(
        """
        ([suppress, permissions]) =>
          import('/static/js/ui.js').then((ui) => {
            ui.configureConfirmations({confirmations: {suppress_for_admins: suppress}});
            ui.configureIdentity(permissions === null ? {} : {permissions});
          })
        """,
        [suppress, permissions],
    )
    page.wait_for_timeout(200)


def test_the_dialog_still_opens_for_an_admin_when_the_install_has_not_asked(page):
    _configure(page, suppress=False, permissions=["settings.manage", "write.execute"])
    _open(page, "{title: 'T', tier: 'high', phrase: 'DELETE'}", "__s")
    assert page.evaluate("document.getElementById('consent-dialog').open") is True
    page.evaluate("document.getElementById('consent-cancel').click()")
    page.wait_for_timeout(200)


def test_the_dialog_still_opens_for_an_operator_when_the_install_has(page):
    """The switch is an install decision; who it applies to is not."""
    _configure(page, suppress=True, permissions=["write.execute", "user.disable"])
    _open(page, "{title: 'T', tier: 'high', phrase: 'DELETE'}", "__s")
    assert page.evaluate("document.getElementById('consent-dialog').open") is True
    page.evaluate("document.getElementById('consent-cancel').click()")
    page.wait_for_timeout(200)


def test_an_unanswered_identity_call_never_suppresses(page):
    """`hasPermission` treats "we never got an answer" as allowed, which is right
    for a gate that would otherwise grey out a button an operator holds. Here it
    would be wrong: a failed lookup must not be what removes the guard rail."""
    _configure(page, suppress=True, permissions=None)
    _open(page, "{title: 'T', tier: 'high', phrase: 'DELETE'}", "__s")
    assert page.evaluate("document.getElementById('consent-dialog').open") is True
    page.evaluate("document.getElementById('consent-cancel').click()")
    page.wait_for_timeout(200)


def test_both_gates_together_confirm_without_a_dialog(page):
    _configure(page, suppress=True, permissions=["settings.manage", "write.execute"])
    _open(page, "{title: 'Delete 4 accounts', tier: 'high', phrase: 'DELETE'}", "__s")
    assert page.evaluate("document.getElementById('consent-dialog').open") is False
    assert page.evaluate("window.__s") == "confirm", "the caller was left waiting"


def test_a_skipped_confirmation_still_says_so_on_screen(page):
    """Suppression removes the only place the app named what was about to run.
    A mis-click has to be visible without opening the job report."""
    page.evaluate("document.getElementById('toast-container').innerHTML = ''")
    _configure(page, suppress=True, permissions=["settings.manage"])
    _open(page, "{title: 'Delete 4 accounts', tier: 'high'}", "__s")
    assert "Delete 4 accounts" in page.inner_text("#toast-container")


def test_the_discard_guard_is_never_skipped(page):
    """Not an action confirmation: confirming it destroys typed edits with no
    job, no report and no undo. `suppressible: false` is what keeps it."""
    _configure(page, suppress=True, permissions=["settings.manage", "write.execute"])
    _open(page, "{title: 'Discard unsaved changes', tier: 'low', suppressible: false}", "__s")
    assert page.evaluate("document.getElementById('consent-dialog').open") is True, (
        "the admin toggle skipped a data-loss guard"
    )
    page.evaluate("document.getElementById('consent-cancel').click()")
    page.wait_for_timeout(300)
    assert page.evaluate("window.__s") == ""
    # Leave the shared page as the other tests expect to find it.
    _configure(page, suppress=False, permissions=None)


def test_the_user_editor_marks_both_discard_guards_unsuppressible(page):
    """The property above only holds if the call sites actually pass the flag.

    Named rather than counted. This began as a count of `suppressible: false` in
    the module, which broke the moment the delete and purge confirmations earned
    the flag too — a test that fails when a *second* dangerous thing is made safe
    is a test measuring the wrong quantity. What matters is that these two
    specific guards still carry it; whether anything else does is
    `test_an_irreversible_confirmation_is_never_suppressible`'s question.
    """
    source = (STATIC_ROOT / "static" / "js" / "user-editor.js").read_text(encoding="utf-8")
    for title in ('title: "Discard unsaved changes"', 'title: "Discard the create form"'):
        start = source.find(title)
        assert start != -1, f"the discard guard {title} is gone"
        # The flag has to be inside this call, not merely somewhere after it.
        call_end = source.find("});", start)
        assert "suppressible: false" in source[start:call_end], (
            f"{title} lost its suppressible: false — confirming it destroys typed "
            "work with no job and no undo, so the admin toggle must not skip it"
        )


# ---------------------------------------------------------------------------
# the dispatch controls do not outlive the account they were typed against
# ---------------------------------------------------------------------------


def _dirty_the_lifecycle_sso_form(page) -> None:
    page.evaluate(
        """
        document.getElementById('ue-sso-mode').value = 'custom';
        document.getElementById('ue-sso-mode').dispatchEvent(new Event('change'));
        document.getElementById('ue-sso-address').value = 'previous.student@gmail.com';
        document.getElementById('ue-sso-new-account').checked = true;
        document.getElementById('ue-sso-attach-pdf').checked = false;
        """
    )


def test_reset_clears_an_address_typed_for_the_previous_account(page):
    """The reported bug. A handout addressed to the student before this one is
    not a stale form field, it is mail to the wrong person."""
    _dirty_the_lifecycle_sso_form(page)
    page.evaluate(
        """
        import('/static/js/sso-dispatch.js').then((m) => m.resetSsoControls({
            selectId: 'ue-sso-mode',
            addressId: 'ue-sso-address',
            addressWrapId: 'ue-sso-address-wrap',
            newAccountId: 'ue-sso-new-account',
            attachPdfId: 'ue-sso-attach-pdf',
        }));
        """
    )
    page.wait_for_timeout(300)
    assert page.evaluate("document.getElementById('ue-sso-address').value") == ""
    assert page.evaluate("document.getElementById('ue-sso-mode').value") == "campus"
    # "This account is new" states the temporary-password formula, so it is a
    # claim about a specific account and must not carry to the next one.
    assert page.evaluate("document.getElementById('ue-sso-new-account').checked") is False
    # The one default that is on: a second request for the handout usually wants
    # the printable copy.
    assert page.evaluate("document.getElementById('ue-sso-attach-pdf').checked") is True


def test_reset_hides_the_address_box_the_cleared_mode_no_longer_uses(page):
    """An empty box under a mode that does not read it reads as "no address
    needed", which is the opposite of what it would mean."""
    _dirty_the_lifecycle_sso_form(page)
    assert page.evaluate(
        "document.getElementById('ue-sso-address-wrap').classList.contains('hidden')"
    ) is False
    page.evaluate(
        """
        import('/static/js/sso-dispatch.js').then((m) => m.resetSsoControls({
            selectId: 'ue-sso-mode',
            addressId: 'ue-sso-address',
            addressWrapId: 'ue-sso-address-wrap',
        }));
        """
    )
    page.wait_for_timeout(300)
    assert page.evaluate(
        "document.getElementById('ue-sso-address-wrap').classList.contains('hidden')"
    ) is True
