"""Drive the generated-password button in a real browser.

The generator is the one piece of this feature the Python suite cannot reach at
all: it is browser code, it produces a credential, and its output is random, so
"it ran without throwing" says nothing useful about it. What matters is the
shape of every value it can produce — a password that is ambiguous read aloud,
or that Active Directory rejects for missing a character class, fails at the
help desk rather than in a test.

So this one runs Chromium and asserts over a large sample. Opt-in like the other
browser suites: without Playwright installed it skips.
"""

from __future__ import annotations

import functools
import http.server
import re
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

#: Capital, nine lower-case letters, two digits. The capital comes from the
#: first syllable's consonant, so it is never `I` or `O`.
SHAPE = re.compile(r"^[A-Z][a-z]{9}[2-9]{2}$")

SAMPLE = 300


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
        assert not errors, "the page raised JavaScript errors on load:\n  " + "\n  ".join(errors)
        yield page
        browser.close()


@pytest.fixture(scope="module")
def sample(page) -> list[str]:
    """A large batch straight from the module, for the shape assertions."""
    page.evaluate(
        f"""
        window.__pw = null;
        import('/static/js/user-editor.js').then((m) => {{
            window.__pw = Array.from({{length: {SAMPLE}}}, () => m.generateFriendlyPassword());
        }});
        void 0;
        """
    )
    page.wait_for_function("window.__pw !== null", timeout=10000)
    values = page.evaluate("window.__pw")
    assert len(values) == SAMPLE
    return values


def test_every_password_is_twelve_characters(sample) -> None:
    assert {len(value) for value in sample} == {12}


def test_every_password_has_the_same_readable_shape(sample) -> None:
    wrong = [value for value in sample if not SHAPE.match(value)]
    assert wrong == [], f"these do not match the documented shape: {wrong[:5]}"


def test_no_password_carries_a_character_that_is_ambiguous_read_aloud(sample) -> None:
    """`0`/`O` and `1`/`l` are the pairs that get transcribed wrong."""
    for forbidden in "01":
        carrying = [value for value in sample if forbidden in value]
        assert carrying == [], f"{forbidden!r} appears in: {carrying[:5]}"
    # `q` needs a `u` after it to be pronounceable and the generator cannot know
    # that, so it is out of the consonant set entirely.
    assert [value for value in sample if "q" in value.lower()] == []


def test_every_password_satisfies_ad_default_complexity(sample) -> None:
    """Three of AD's four classes. Upper, lower and digit is three."""
    for value in sample:
        assert any(c.isupper() for c in value), value
        assert any(c.islower() for c in value), value
        assert any(c.isdigit() for c in value), value


def test_passwords_do_not_repeat(sample) -> None:
    """A generator seeded per call, or one reusing a value, shows up here."""
    assert len(set(sample)) == SAMPLE


def test_the_button_fills_the_field_and_reveals_what_it_generated(page) -> None:
    """A generated password nobody can read is one nobody can pass on.

    Clicked through `element.click()` rather than Playwright's own click: the
    control lives inside the hidden custom-password wrapper, and what is under
    test is the handler, not whether the panel is on screen.
    """
    page.evaluate("document.getElementById('ue-password-input').value = ''")
    page.evaluate("document.getElementById('ue-password-generate-btn').click()")
    page.wait_for_timeout(200)

    value = page.evaluate("document.getElementById('ue-password-input').value")
    assert SHAPE.match(value), f"the button produced {value!r}"
    assert page.evaluate("document.getElementById('ue-password-input').type") == "text"


def test_clicking_again_generates_a_different_password(page) -> None:
    page.evaluate("document.getElementById('ue-password-generate-btn').click()")
    page.wait_for_timeout(100)
    first = page.evaluate("document.getElementById('ue-password-input').value")
    page.evaluate("document.getElementById('ue-password-generate-btn').click()")
    page.wait_for_timeout(100)
    assert page.evaluate("document.getElementById('ue-password-input').value") != first
