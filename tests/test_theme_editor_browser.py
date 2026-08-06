"""Drive the swatch editor in a real browser.

A theme that half-applies is exactly the failure a Python test walks straight
past: the files can all be correct while the fork never reaches the page, the
override never survives a reload, or the reset clears the wrong thing. So this
one measures computed styles on a live page, the way the consent-dialog checks
measure a dialog that opens but never resolves.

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
THEMES_DIR = STATIC_ROOT / "static" / "themes"
CHROMIUM_CANDIDATES = (
    "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
    "/opt/pw-browsers/chromium/chrome-linux/chrome",
)
CUSTOM_KEY = "warden-theme-custom-v1"
THEME_KEY = "warden-theme-v1"


def _chromium_path() -> str | None:
    for candidate in CHROMIUM_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


def _palette(palette_id: str) -> dict:
    return json.loads((THEMES_DIR / f"{palette_id}.json").read_text(encoding="utf-8"))


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - silence the request log
        pass

    def do_GET(self):  # noqa: N802 - stdlib naming
        # Split the query off before routing: `?theme=reset` is the escape
        # hatch under test, and the stdlib handler would otherwise treat
        # "/?theme=reset" as a path that is not "/".
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.path = "/static/index.html" + self.path[1:]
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
def browser():
    executable = _chromium_path()
    if not executable:
        pytest.skip("No Chromium build found for Playwright.")
    with playwright_api.sync_playwright() as pw:
        instance = pw.chromium.launch(args=["--no-sandbox"], executable_path=executable)
        yield instance
        instance.close()


@pytest.fixture
def page(browser, base_url):
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
    page.goto(base_url, wait_until="commit", timeout=20000)
    page.wait_for_timeout(900)
    # A saved palette pins the mode, so the editor opens on a known variant.
    page.evaluate(
        "([key]) => localStorage.setItem(key, JSON.stringify({paletteId: 'warden-midnight', mode: 'dark'}))",
        [THEME_KEY],
    )
    page.reload(wait_until="commit")
    page.wait_for_timeout(900)
    assert not errors, "the page raised JavaScript errors on load:\n  " + "\n  ".join(errors)
    page.errors = errors
    yield page
    page.close()


def _token(page, name: str) -> str:
    return page.evaluate(
        f"getComputedStyle(document.documentElement).getPropertyValue('--{name}').trim()"
    )


def _open_editor(page, palette_id: str = "warden-midnight") -> None:
    page.evaluate(
        "(id) => window.dispatchEvent(new CustomEvent('warden:edit-palette', {detail: {paletteId: id}}))",
        palette_id,
    )
    page.wait_for_function("() => document.getElementById('theme-editor')?.open", timeout=5000)


def _set_field(page, token: str, value: str) -> None:
    page.fill(f"[data-token='{token}'] .theme-token-field", value)
    page.wait_for_timeout(120)


def _custom_store(page) -> dict:
    raw = page.evaluate("(key) => localStorage.getItem(key)", CUSTOM_KEY)
    return json.loads(raw) if raw else {}


def test_editing_a_built_in_forks_it_and_leaves_the_original_alone(page):
    """The original is a file in the repo; nothing here may write to it."""
    _open_editor(page)
    _set_field(page, "accent", "#ff0000")

    assert _token(page, "accent") == "#ff0000", "the edit must reach the page as it is typed"
    palette_id = page.evaluate("document.documentElement.dataset.palette")
    assert palette_id.startswith("custom:"), f"editing forked into {palette_id!r}"

    page.click("#theme-editor-save")
    page.wait_for_timeout(200)

    store = _custom_store(page)
    entry = store["palettes"][palette_id]
    assert entry["basePalette"] == "warden-midnight"
    # Only the override is stored — that is what lets a base palette gain a
    # token later and have it reach every fork.
    assert entry["variants"]["dark"] == {"accent": "#ff0000"}
    assert entry["variants"]["light"] == {}


def test_an_edit_survives_a_reload_and_arrives_before_paint(page):
    _open_editor(page)
    _set_field(page, "accent", "#ff0000")
    page.click("#theme-editor-save")
    page.wait_for_timeout(200)
    palette_id = page.evaluate("document.documentElement.dataset.palette")

    # Blocking the module bundle proves boot.js alone resolved the fork.
    page.route("**/static/js/app.js", lambda route: route.abort())
    page.reload(wait_until="commit")
    page.wait_for_timeout(500)

    assert page.evaluate("document.documentElement.dataset.palette") == palette_id
    assert _token(page, "accent") == "#ff0000"
    # Everything not overridden still comes from the base.
    assert _token(page, "bg-0") == _palette("warden-midnight")["variants"]["dark"]["bg-0"]


def test_cancel_restores_the_palette_that_was_showing(page):
    before = _token(page, "accent")
    _open_editor(page)
    _set_field(page, "accent", "#00ff00")
    assert _token(page, "accent") == "#00ff00"

    page.click("#theme-editor-cancel")
    page.wait_for_timeout(200)

    assert _token(page, "accent") == before
    assert page.evaluate("document.documentElement.dataset.palette") == "warden-midnight"
    assert _custom_store(page).get("palettes", {}) == {}


def test_resetting_a_token_returns_it_to_the_base(page):
    base_accent = _palette("warden-midnight")["variants"]["dark"]["accent"]
    _open_editor(page)
    _set_field(page, "accent", "#ff0000")
    assert _token(page, "accent") == "#ff0000"

    page.click("[data-token='accent'] .theme-token-reset")
    page.wait_for_timeout(150)
    assert _token(page, "accent") == base_accent

    page.click("#theme-editor-save")
    page.wait_for_timeout(200)
    palette_id = page.evaluate("document.documentElement.dataset.palette")
    assert _custom_store(page)["palettes"][palette_id]["variants"]["dark"] == {}


def test_a_value_that_is_not_a_colour_never_reaches_the_page(page):
    """The field is authoritative, so it is also the gate."""
    before = _token(page, "accent")
    _open_editor(page)
    _set_field(page, "accent", "url(javascript:alert(1))")

    assert _token(page, "accent") == before
    assert page.locator("[data-token='accent'] .theme-token-field").evaluate(
        "el => el.classList.contains('theme-token-field-invalid')"
    )
    page.click("#theme-editor-cancel")


def test_the_readability_meter_reports_what_the_build_would_refuse(page):
    _open_editor(page)
    summary = page.locator("#theme-editor-report-summary")
    assert "clears" in summary.text_content()

    # Body text the same colour as the page behind it.
    _set_field(page, "text", _palette("warden-midnight")["variants"]["dark"]["bg-0"])
    assert "below the readable minimum" in summary.text_content()
    assert page.locator(".theme-report-row-bad").count() > 0

    # It warns; it does not block.
    page.click("#theme-editor-save")
    page.wait_for_timeout(200)
    assert page.locator(".theme-palette-warn").count() > 0
    page.click("#theme-editor-cancel") if page.locator("#theme-editor").evaluate(
        "el => el.open"
    ) else None


def test_theme_reset_clears_a_palette_nobody_can_read(browser, base_url):
    """The way back when the button that would undo it is invisible."""
    page = browser.new_page()
    page.goto(base_url, wait_until="commit", timeout=20000)
    page.wait_for_timeout(900)
    page.evaluate(
        """([customKey, themeKey]) => {
          localStorage.setItem(customKey, JSON.stringify({version: 1, palettes: {
            'custom:broken': {
              id: 'custom:broken', name: 'Broken', basePalette: 'warden-midnight',
              variants: {dark: {text: '#070b14'}, light: {}}
            }
          }}));
          localStorage.setItem(themeKey, JSON.stringify({paletteId: 'custom:broken', mode: 'dark'}));
        }""",
        [CUSTOM_KEY, THEME_KEY],
    )
    page.reload(wait_until="commit")
    page.wait_for_timeout(500)
    assert _token(page, "text") == "#070b14"

    page.goto(base_url + "?theme=reset", wait_until="commit", timeout=20000)
    page.wait_for_timeout(500)
    assert page.evaluate("document.documentElement.dataset.palette") == "warden-midnight"
    # The saved mode goes with it, so the page comes back on the system
    # preference rather than the one the broken palette was saved under.
    resolved = page.evaluate("document.documentElement.dataset.resolvedMode")
    assert _token(page, "text") == _palette("warden-midnight")["variants"][resolved]["text"]
    assert page.evaluate("(key) => localStorage.getItem(key)", CUSTOM_KEY) is None
    assert page.evaluate("(key) => localStorage.getItem(key)", THEME_KEY) is None
    page.close()


def test_an_imported_palette_is_data_not_markup(page):
    """A palette file arrives from outside the browser. Treat it that way."""
    hostile = {
        "warden": "palette",
        "version": 1,
        "palette": {
            "id": "custom:whatever",
            "name": "<img src=x onerror=\"window.__pwned = true\">",
            "basePalette": "warden-midnight",
            "variants": {
                "dark": {
                    "accent": "#123456",
                    "text": "url(javascript:alert(1))",
                    "not-a-token": "#000000",
                },
                "light": {},
            },
        },
    }
    page.evaluate(
        "(text) => window.dispatchEvent(new CustomEvent('warden:import-palette', {detail: {text}}))",
        json.dumps(hostile),
    )
    page.wait_for_timeout(300)

    assert page.evaluate("window.__pwned === true") is False
    assert page.evaluate("document.querySelectorAll('#theme-palette-gallery img').length") == 0

    stored = _custom_store(page)["palettes"]
    entry = next(iter(stored.values()))
    assert entry["name"] == hostile["palette"]["name"], "the name is kept, as text"
    # The good value survives; the unparseable one and the unknown key do not.
    assert entry["variants"]["dark"] == {"accent": "#123456"}
    assert _token(page, "accent") == "#123456"
    assert _token(page, "text") == _palette("warden-midnight")["variants"]["dark"]["text"]

    names = page.locator("#theme-palette-gallery .theme-palette-name").all_text_contents()
    assert hostile["palette"]["name"] in names


def test_a_fork_whose_base_vanished_falls_back(page):
    page.evaluate(
        """([customKey, themeKey]) => {
          localStorage.setItem(customKey, JSON.stringify({version: 1, palettes: {
            'custom:orphan': {
              id: 'custom:orphan', name: 'Orphan', basePalette: 'a-palette-that-was-removed',
              variants: {dark: {accent: '#abcdef'}, light: {}}
            }
          }}));
          localStorage.setItem(themeKey, JSON.stringify({paletteId: 'custom:orphan', mode: 'dark'}));
        }""",
        [CUSTOM_KEY, THEME_KEY],
    )
    page.reload(wait_until="commit")
    page.wait_for_timeout(600)

    assert page.evaluate("document.documentElement.dataset.palette") == "custom:orphan"
    assert _token(page, "accent") == "#abcdef"
    # Everything it did not override comes from the default, not from nowhere.
    assert _token(page, "bg-0") == _palette("warden-midnight")["variants"]["dark"]["bg-0"]


def test_deleting_a_custom_palette_returns_to_the_default(page):
    _open_editor(page)
    _set_field(page, "accent", "#ff0000")
    page.click("#theme-editor-save")
    page.wait_for_timeout(200)
    palette_id = page.evaluate("document.documentElement.dataset.palette")

    page.evaluate(
        "(id) => window.dispatchEvent(new CustomEvent('warden:delete-palette', {detail: {paletteId: id}}))",
        palette_id,
    )
    page.wait_for_timeout(250)

    assert page.evaluate("document.documentElement.dataset.palette") == "warden-midnight"
    assert _token(page, "accent") == _palette("warden-midnight")["variants"]["dark"]["accent"]
    assert _custom_store(page)["palettes"] == {}
