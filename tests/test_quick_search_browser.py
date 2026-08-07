"""Drive quick search in a real browser.

`test_frontend_wiring.py` proves the module graph resolves and the ids exist. It
cannot prove that Ctrl+Shift+P opens anything, that the arrow keys walk the rows
someone can see, or that choosing a person reaches the user editor — and a
palette that opens but never resolves is exactly the failure the consent-dialog
suite was written against.

The test that carries the most weight here is the last one. The whole point of
the provider registry is that a new kind of result is a file rather than an edit
to the palette, and that claim should be a test rather than a promise: this one
registers a provider from outside, at runtime, and expects it to appear.

Opt-in the same way the other browser checks are: without Playwright it skips.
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

PERSON = {
    "label": "Maria Elliott",
    "display_name": "Maria Elliott",
    "sam_account_name": "melliott3",
    "user_principal_name": "melliott3@mvsu.edu",
    "mail": "melliott3@mvsu.edu",
    "extension_attribute3": "202195688",
    "distinguished_name": "CN=Maria Elliott,OU=Active Students,DC=mvsu,DC=edu",
    "ou": "MVSU Students / Active Students",
    "cloud_id": "",
    "source": "ad",
    "matched_on": "name",
}


RETIRED = {
    **PERSON,
    "label": "Maria Elliott (retired)",
    "sam_account_name": "melliott-old",
    "ou": "DISABLED",
    "distinguished_name": "CN=Maria Elliott,OU=DISABLED,DC=mvsu,DC=edu",
}

JOBS = [
    {
        "job_id": "job-20260806-import-01",
        "created_at": "2026-08-06T14:02:00Z",
        "run_type": "import",
        "dry_run": False,
        "source_files": ["fall-roster.csv"],
        "target_ou": "OU=Active Students",
        "summary": {"created": 42, "skipped": 3},
    },
    {
        "job_id": "job-20260805-audit-07",
        "created_at": "2026-08-05T09:31:00Z",
        "run_type": "ad_audit",
        "dry_run": True,
        "source_files": [],
        "target_ou": "",
        "summary": {"stale": 118},
    },
]


def _chromium_path() -> str | None:
    for candidate in CHROMIUM_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    #: Set per test so one case can take the snapshot away.
    snapshot_available = True

    def log_message(self, *args):  # noqa: D102 - silence the request log
        pass

    def _json(self, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - stdlib naming
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.path = "/static/index.html"
        if path == "/api/directory/find":
            if not type(self).snapshot_available:
                return self._json(
                    {"matches": [], "count": 0, "total": 0, "excluded_count": 0,
                     "truncated": False, "snapshot": None}
                )
            widened = "include_excluded_ous=true" in self.path
            matches = [PERSON, RETIRED] if widened else [PERSON]
            return self._json(
                {"matches": matches, "count": len(matches), "total": len(matches),
                 "excluded_count": 0 if widened else 3,
                 "truncated": False, "snapshot": {"age_seconds": 900}}
            )
        if path == "/api/jobs":
            return self._json({"jobs": JOBS, "count": len(JOBS), "total": len(JOBS)})
        if path == "/api/ad/users/search":
            # The live fallback. A different name, so a test can tell which
            # path produced the row it is looking at.
            return self._json({"matches": [{**PERSON, "label": "Maria Elliott (live)"}]})
        if path == "/api/ad/users/detail":
            return self._json(PERSON)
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


@pytest.fixture(autouse=True)
def _snapshot_present():
    _QuietHandler.snapshot_available = True
    yield
    _QuietHandler.snapshot_available = True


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
        page.wait_for_timeout(1200)
        assert not errors, "the page raised JavaScript errors on load:\n  " + "\n  ".join(errors)
        yield page
        browser.close()


def _press(page, key: str) -> None:
    page.keyboard.press(key)
    page.wait_for_timeout(250)


def _labels(page) -> list[str]:
    return page.locator("#palette-results .palette-item .palette-label").all_text_contents()


def _kinds(page) -> list[str]:
    return [k.strip() for k in page.locator("#palette-results .palette-kind").all_text_contents()]


def _open(page, keys: str = "Control+k") -> None:
    _press(page, keys)
    page.wait_for_function("() => document.getElementById('palette')?.open", timeout=5000)


def _type(page, text: str, *, expect: str = "") -> None:
    """Type a query and wait for the results it should produce.

    The people and jobs providers answer over the network, so a fixed sleep is a
    guess about how long that takes — one that holds until the machine is busy
    running the rest of the browser suite. `expect` is a label that must appear.
    """
    page.keyboard.type(text)
    if expect:
        page.wait_for_function(
            """(needle) => [...document.querySelectorAll('#palette-results .palette-label')]
                 .some((el) => el.textContent.includes(needle))""",
            arg=expect,
            timeout=5000,
        )
    else:
        page.wait_for_timeout(400)


# ---------------------------------------------------------------------------
# the keybindings
# ---------------------------------------------------------------------------


def test_ctrl_k_opens_everything(page):
    _open(page)
    assert page.input_value("#palette-input") == ""
    assert page.locator("#palette-scope").text_content() == "Everything"
    # Both the local providers answer with an empty query.
    assert {"Go to", "Command"} <= set(_kinds(page))


def test_ctrl_shift_p_opens_straight_into_people(page):
    """The ask: two keystrokes to a person.

    Not VS Code's mapping — there this is the command palette. Here the frequent
    lookup is a person, so this is the one that gets the shortcut.
    """
    _open(page, "Control+Shift+p")
    assert page.input_value("#palette-input") == "@"
    assert page.locator("#palette-scope").text_content() == "Account"

    _type(page, "Maria", expect="Maria Elliott")
    assert "Maria Elliott" in _labels(page)
    # Narrowed to people: nothing else is offered.
    assert set(_kinds(page)) == {"Account"}


def test_ctrl_k_toggles_shut(page):
    _open(page)
    _press(page, "Control+k")
    assert page.evaluate("document.getElementById('palette').open") is False


def test_escape_closes(page):
    _open(page)
    _press(page, "Escape")
    assert page.evaluate("document.getElementById('palette').open") is False


def test_escape_closes_even_with_something_typed(page):
    """One press, not two.

    Left to the browser, Escape in a `type="search"` field empties it instead —
    so dismissing a palette someone had typed into took two presses.
    """
    _open(page)
    page.keyboard.type("audit")
    page.wait_for_timeout(300)
    _press(page, "Escape")
    assert page.evaluate("document.getElementById('palette').open") is False


# ---------------------------------------------------------------------------
# scopes
# ---------------------------------------------------------------------------


def test_a_sigil_narrows_and_backspacing_over_it_widens(page):
    _open(page)
    page.keyboard.type(">")
    page.wait_for_timeout(300)
    assert page.locator("#palette-scope").text_content() == "Command"
    assert set(_kinds(page)) == {"Command"}

    _press(page, "Backspace")
    assert page.locator("#palette-scope").text_content() == "Everything"
    assert {"Go to", "Command"} <= set(_kinds(page))


def test_tab_cycles_the_scopes(page):
    """Every scope, then back to Everything.

    The count is read from the registry rather than written here: a provider
    added later joins the cycle, and a test that hard-coded four would fail for
    the wrong reason the day it did.
    """
    _open(page)
    scopes = page.evaluate(
        "() => import('/static/js/quick-search/registry.js').then((r) => r.scopes().map((s) => s.kind))"
    )
    assert scopes[:3] == ["Go to", "Command", "Account"]

    seen = []
    for _ in range(len(scopes) + 1):
        _press(page, "Tab")
        seen.append(page.locator("#palette-scope").text_content())
    assert seen[: len(scopes)] == scopes
    assert seen[-1] == "Everything", "the cycle comes back round"


def test_the_footer_advertises_the_scopes_from_the_registry(page):
    _open(page)
    foot = page.locator("#palette-foot").text_content().lower()
    for sigil in ("/", ">", "@"):
        assert sigil in foot


# ---------------------------------------------------------------------------
# results and keys
# ---------------------------------------------------------------------------


def test_results_are_grouped_by_kind(page):
    _open(page)
    headings = page.locator("#palette-results .palette-group").all_text_contents()
    assert "Go to" in headings and "Command" in headings


def test_the_arrows_walk_the_rows_and_enter_runs_one(page):
    # Scoped to navigation so the row order is the tab order and the test is
    # not asserting on whichever commands happen to match a word.
    _open(page)
    page.keyboard.type("/")
    page.wait_for_timeout(300)
    assert _labels(page)[:2] == ["Import", "AD Audit"]

    _press(page, "ArrowDown")
    _press(page, "Enter")

    assert page.evaluate("document.getElementById('palette').open") is False
    assert page.locator("#tab-audit").get_attribute("class").find("workspace-tab-active") >= 0


def test_choosing_a_person_hands_off_to_the_user_editor(page):
    """The palette reaches the control that owns the account, never the record.

    Opening re-reads the account live — the snapshot found it, it does not get
    to be the basis for anything.
    """
    page.evaluate(
        "window.__opened = null;"
        "window.addEventListener('warden:open-user', (e) => { window.__opened = e.detail; })"
    )
    _open(page, "Control+Shift+p")
    page.keyboard.type("Maria")
    page.wait_for_timeout(700)
    page.click("#palette-results .palette-item >> nth=0")
    page.wait_for_timeout(400)

    assert page.evaluate("window.__opened?.dn") == PERSON["distinguished_name"]


def test_a_person_row_shows_where_they_are(page):
    """Two Smiths are told apart by the OU and nothing else."""
    _open(page, "Control+Shift+p")
    page.keyboard.type("Maria")
    page.wait_for_timeout(700)
    detail = page.locator("#palette-results .palette-detail").first.text_content()
    assert PERSON["user_principal_name"] in detail
    assert PERSON["ou"] in detail


def test_a_person_row_never_claims_the_account_is_enabled(page):
    """Identity and location only.

    Scoped to the person's own row on purpose: the row offering the accounts in
    excluded OUs does name DISABLED, because that is an OU rather than a claim
    about any account's state.
    """
    _open(page, "Control+Shift+p")
    page.keyboard.type("Maria")
    page.wait_for_timeout(700)
    row = page.locator("#palette-results .palette-item").first.text_content().lower()
    assert "enabled" not in row and "disabled" not in row


def test_people_are_not_asked_for_a_single_character(page):
    """`minQuery` on the provider — one letter is not a lookup worth making."""
    calls = []
    page.on("request", lambda request: calls.append(request.url))
    _open(page, "Control+Shift+p")
    page.keyboard.type("m")
    page.wait_for_timeout(600)
    assert not [url for url in calls if "/api/directory/find" in url]

    page.keyboard.type("a")
    page.wait_for_timeout(700)
    assert [url for url in calls if "/api/directory/find" in url]


def test_the_live_search_takes_over_when_there_is_no_snapshot(page):
    """A faster lookup that is unavailable means a slower search, never none."""
    _QuietHandler.snapshot_available = False
    _open(page, "Control+Shift+p")
    _type(page, "Maria", expect="Maria Elliott (live)")
    assert "Maria Elliott (live)" in _labels(page)


# ---------------------------------------------------------------------------
# the claim the registry exists to make
# ---------------------------------------------------------------------------


def test_a_provider_registered_from_outside_appears(page):
    """Adding a kind of result must not mean editing the palette.

    This registers one at runtime, from the test, touching nothing else — and
    then expects it to be searchable, grouped, and runnable. If this ever needs
    a change inside `quick-search/palette.js` to keep passing, the seam has
    stopped being a seam.
    """
    page.evaluate(
        """
        () => {
        window.__ran = null;
        return import('/static/js/quick-search/registry.js').then((registry) => {
          registry.registerProvider({
            id: 'test-widgets',
            kind: 'Widget',
            prefix: '~',
            order: 5,
            search: (query) => [{ label: `widget ${query}`, hint: 'W', data: { q: query } }],
            run: (item) => { window.__ran = item.data.q; },
          });
        });
        }
        """
    )
    _open(page)
    _type(page, "~sprocket", expect="widget sprocket")

    assert "widget sprocket" in _labels(page)
    assert page.locator("#palette-scope").text_content() == "Widget"
    assert "~" in page.locator("#palette-foot").text_content()

    _press(page, "Enter")
    assert page.evaluate("window.__ran") == "sprocket"


# ---------------------------------------------------------------------------
# per-result actions
# ---------------------------------------------------------------------------


def _find_person(page, expect: str = "Maria Elliott"):
    _open(page, "Control+Shift+p")
    _type(page, "Maria", expect=expect)


def test_the_right_arrow_opens_a_row_s_actions(page):
    _find_person(page)
    _press(page, "ArrowRight")
    labels = _labels(page)
    assert labels[0] == "Open in the user editor"
    assert any(PERSON["user_principal_name"] in label for label in labels)
    assert any(PERSON["extension_attribute3"] in label for label in labels)


def test_left_backs_out_of_the_actions_without_losing_the_query(page):
    _find_person(page)
    _press(page, "ArrowRight")
    _press(page, "ArrowLeft")
    assert page.input_value("#palette-input") == "@Maria"
    assert PERSON["label"] in _labels(page)


def test_escape_leaves_the_actions_before_it_closes_the_palette(page):
    _find_person(page)
    _press(page, "ArrowRight")
    _press(page, "Escape")
    assert page.evaluate("document.getElementById('palette').open") is True
    assert PERSON["label"] in _labels(page)

    _press(page, "Escape")
    assert page.evaluate("document.getElementById('palette').open") is False


def test_an_action_runs_on_the_row_it_was_opened_from(page):
    page.evaluate(
        "window.__opened = null;"
        "window.addEventListener('warden:open-user', (e) => { window.__opened = e.detail; })"
    )
    _find_person(page)
    _press(page, "ArrowRight")
    _press(page, "Enter")
    assert page.evaluate("window.__opened?.dn") == PERSON["distinguished_name"]


# ---------------------------------------------------------------------------
# what a result set says about itself
# ---------------------------------------------------------------------------


def test_the_footer_says_how_old_the_answer_is(page):
    """A person hired this morning is not in last night's snapshot.

    Without the age, that reads as "no such account" rather than "refresh".
    """
    _find_person(page)
    assert "15m old" in page.locator("#palette-note").text_content()


def test_the_footer_says_when_the_answer_came_from_the_live_directory(page):
    _QuietHandler.snapshot_available = False
    _find_person(page, expect="Maria Elliott (live)")
    assert "no snapshot" in page.locator("#palette-note").text_content()


def test_accounts_in_excluded_ous_are_offered_rather_than_hidden(page):
    """Finding someone in DISABLED is how re-enabling them starts."""
    _find_person(page)
    assert "Show 3 more in excluded OUs" in _labels(page)

    page.click("#palette-results .palette-item >> nth=1")
    page.wait_for_function(
        """() => [...document.querySelectorAll('#palette-results .palette-label')]
             .some((el) => el.textContent.includes('retired'))""",
        timeout=5000,
    )

    # Still open, query intact, and the held-back account is now listed.
    assert page.evaluate("document.getElementById('palette').open") is True
    assert page.input_value("#palette-input") == "@Maria"
    assert RETIRED["label"] in _labels(page)
    assert "including excluded OUs" in page.locator("#palette-note").text_content()


def test_widening_does_not_stick_across_openings(page):
    _find_person(page)
    page.click("#palette-results .palette-item >> nth=1")
    page.wait_for_function(
        """() => [...document.querySelectorAll('#palette-results .palette-label')]
             .some((el) => el.textContent.includes('retired'))""",
        timeout=5000,
    )
    assert RETIRED["label"] in _labels(page)

    _press(page, "Escape")
    _find_person(page)
    assert RETIRED["label"] not in _labels(page), "the widened scope leaked into a new search"


# ---------------------------------------------------------------------------
# the jobs provider — the test of whether the seam held
# ---------------------------------------------------------------------------


def test_jobs_are_searchable_on_their_own_sigil(page):
    _open(page)
    _type(page, "#roster", expect="import")
    assert page.locator("#palette-scope").text_content() == "Job"
    assert _labels(page) == ["import"]
    assert "fall-roster.csv" in page.locator("#palette-results .palette-detail").first.text_content()


def test_a_job_is_found_by_type_and_by_id(page):
    _open(page)
    _type(page, "#ad_audit", expect="ad audit")
    assert _labels(page) == ["ad audit (dry run)"]

    page.fill("#palette-input", "#job-20260806")
    page.wait_for_timeout(700)
    assert _labels(page) == ["import"]


def test_choosing_a_job_opens_the_jobs_workspace(page):
    _open(page)
    _type(page, "#roster", expect="import")
    _press(page, "Enter")
    page.wait_for_timeout(600)
    assert "workspace-tab-active" in page.locator("#tab-jobs").get_attribute("class")
