"""Drive the theme boot path in a real browser.

`test_themes.py` proves the generated files match their sources and that the
stylesheet says what it should. It cannot prove the palette is actually on the
page before anything else runs, that a palette missing a token falls back to the
`:root` floor rather than to whatever was showing a moment ago, or that a
compatibility rule stopped painting a hover colour at rest — all three are
computed-style questions, and all three were live bugs.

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
    """A fresh page, loaded once so localStorage can be written for its origin."""
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
    page.goto(base_url, wait_until="commit", timeout=20000)
    page.wait_for_timeout(800)
    assert not errors, "the page raised JavaScript errors on load:\n  " + "\n  ".join(errors)
    yield page
    page.close()


def _token(page, name: str) -> str:
    return page.evaluate(
        f"getComputedStyle(document.documentElement).getPropertyValue('--{name}').trim()"
    )


def _saved(page, palette_id: str, mode: str = "dark") -> None:
    page.evaluate(
        "([id, mode]) => localStorage.setItem('warden-theme-v1',"
        " JSON.stringify({paletteId: id, mode}))",
        [palette_id, mode],
    )
    page.reload(wait_until="commit")
    page.wait_for_timeout(400)


def test_the_palette_is_on_the_page_without_any_module_running(browser, base_url):
    """boot.js alone must apply the theme — that is what makes it pre-paint.

    The module bundle is blocked outright here, so anything still themed was
    themed by the synchronous boot script and nothing else. When this logic
    lived in an inline block in index.html it also cost the CSP a
    `script-src 'unsafe-inline'`; the point of moving it was to keep this
    behaviour and drop that.
    """
    page = browser.new_page()
    page.route("**/static/js/app.js", lambda route: route.abort())
    page.goto(base_url, wait_until="commit", timeout=20000)
    page.wait_for_timeout(400)

    assert page.evaluate("document.documentElement.dataset.palette") == "warden-midnight"
    resolved = page.evaluate("document.documentElement.dataset.resolvedMode")
    assert resolved in ("dark", "light")
    assert _token(page, "accent") == _palette("warden-midnight")["variants"][resolved]["accent"]
    assert page.evaluate("document.querySelectorAll('script:not([src])').length") == 0
    page.close()


def test_a_saved_palette_and_mode_are_restored(page):
    _saved(page, "mvsu-valley", "dark")
    assert page.evaluate("document.documentElement.dataset.palette") == "mvsu-valley"
    assert page.evaluate("document.documentElement.dataset.resolvedMode") == "dark"
    assert _token(page, "accent") == _palette("mvsu-valley")["variants"]["dark"]["accent"]

    _saved(page, "mvsu-valley", "light")
    assert _token(page, "accent") == _palette("mvsu-valley")["variants"]["light"]["accent"]


def test_every_palette_in_the_manifest_applies(page):
    """Each palette the gallery offers has to actually paint when chosen.

    A palette is a file plus a manifest entry plus a payload inside boot.js, and
    the whole point of generating the last two is that they cannot disagree with
    the first. This is that promise, measured on a live page rather than in the
    files.
    """
    manifest = json.loads((THEMES_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["palettes"]) >= 8

    for entry in manifest["palettes"]:
        for mode in ("dark", "light"):
            _saved(page, entry["id"], mode)
            assert page.evaluate("document.documentElement.dataset.palette") == entry["id"]
            assert page.evaluate("document.documentElement.dataset.resolvedMode") == mode
            expected = _palette(entry["id"])["variants"][mode]
            for token in ("bg-0", "accent", "text", "danger"):
                assert _token(page, token) == expected[token], (
                    f"{entry['id']} {mode} --{token}"
                )


def test_a_renamed_or_removed_palette_still_resolves(page):
    """The pre-rename id must survive, and an id that no longer exists must not
    leave the app unthemed."""
    page.evaluate(
        "localStorage.setItem('argos-theme-v1',"
        " JSON.stringify({paletteId: 'argos-midnight', mode: 'dark'}))"
    )
    page.evaluate("localStorage.removeItem('warden-theme-v1')")
    page.reload(wait_until="commit")
    page.wait_for_timeout(400)
    assert page.evaluate("document.documentElement.dataset.palette") == "warden-midnight"

    _saved(page, "a-palette-that-was-deleted")
    assert page.evaluate("document.documentElement.dataset.palette") == "warden-midnight"
    assert _token(page, "accent") == _palette("warden-midnight")["variants"]["dark"]["accent"]


def test_a_partial_palette_falls_back_to_root_not_to_the_last_one(page):
    """The failure mode custom palettes would have shipped with.

    Custom properties set on documentElement persist across a switch, so an
    applyTheme that only ever sets leaves a token the incoming palette does not
    define showing the *previous* palette's value.
    """
    _saved(page, "mvsu-valley", "dark")
    valley_bg = _token(page, "bg-0")
    assert valley_bg == _palette("mvsu-valley")["variants"]["dark"]["bg-0"]

    page.evaluate(
        """
        const themes = window.__WARDEN_THEMES__;
        themes.palettes['test-partial'] = { dark: { accent: 'rgb(255, 0, 0)' } };
        themes.applyTheme('test-partial', 'dark');
        """
    )
    assert _token(page, "accent") == "rgb(255, 0, 0)"
    assert _token(page, "bg-0") != valley_bg, "bg-0 kept the previous palette's value"
    assert _token(page, "bg-0") == _palette("warden-midnight")["variants"]["dark"]["bg-0"], (
        "an undefined token must fall through to the :root floor"
    )


def test_the_gallery_renders_a_hostile_palette_name_as_text(browser, base_url):
    """Palette metadata is data, not markup.

    It is repo-authored today and user-authored the moment the swatch editor
    lands, so the gallery must not be able to execute what it is handed.
    """
    page = browser.new_page()
    payload = {
        "version": 1,
        "defaultPalette": "warden-midnight",
        "defaultMode": "system",
        "palettes": [
            {
                "id": "warden-midnight",
                "name": "<img src=x onerror=\"window.__pwned = true\">",
                "description": "<script>window.__pwned = true</script>",
                "source": "builtin",
                "swatches": ["#070b14", "url(javascript:alert(1))", "#0284c7", "#f1f5f9"],
            }
        ],
    }
    page.route(
        "**/static/themes/manifest.json",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(payload)
        ),
    )
    page.goto(base_url, wait_until="commit", timeout=20000)
    page.wait_for_selector("#theme-palette-gallery .theme-palette-card", state="attached", timeout=8000)

    assert page.evaluate("window.__pwned === true") is False
    assert page.evaluate("document.querySelectorAll('#theme-palette-gallery img').length") == 0
    # text_content, not inner_text: the gallery lives in the Settings workspace,
    # which is not the one on screen.
    assert page.locator("#theme-palette-gallery .theme-palette-name").text_content() == payload[
        "palettes"
    ][0]["name"]
    # A swatch value that is not plainly a colour is dropped rather than passed on.
    assert page.evaluate(
        "getComputedStyle(document.querySelectorAll('#theme-palette-gallery .theme-swatch')[1])"
        ".backgroundColor"
    ) in ("rgba(0, 0, 0, 0)", "transparent")
    page.close()


def test_choosing_a_palette_applies_and_persists_it(page):
    # The gallery lives in the Settings workspace, which is not the one on
    # screen; getting there is test_shell_browser's job, so click the card
    # directly rather than making this test depend on navigation too.
    page.wait_for_selector("[data-theme-palette='mvsu-valley']", state="attached", timeout=8000)
    page.eval_on_selector("[data-theme-palette='mvsu-valley']", "el => el.click()")
    page.wait_for_timeout(200)
    assert page.evaluate("document.documentElement.dataset.palette") == "mvsu-valley"

    page.reload(wait_until="commit")
    page.wait_for_timeout(400)
    assert page.evaluate("document.documentElement.dataset.palette") == "mvsu-valley"


def test_a_hover_utility_does_not_paint_at_rest(page):
    """The compatibility layer's substring selectors matched `hover:` variants.

    `[class*="text-sky-"]` matches `hover:text-sky-400`, fired at rest, and won
    on !important against the utility it was standing in for — so a link that
    should have been dim until hovered was accent-coloured permanently, and at
    ui.js:1219 both branches of a notable/ordinary choice painted the same.
    """
    colors = page.evaluate(
        """
        () => {
          const make = (className, style) => {
            const el = document.createElement('span');
            if (className) el.className = className;
            if (style) el.style.color = style;
            el.textContent = 'probe';
            document.body.appendChild(el);
            return getComputedStyle(el).color;
          };
          return {
            faint: make('', 'var(--text-faint)'),
            dim: make('', 'var(--text-dim)'),
            accent: make('', 'var(--accent)'),
            warning: make('', 'var(--warning)'),
            hoverSky: make('text-slate-500 hover:text-sky-400'),
            hoverSlate: make('text-slate-500 hover:text-slate-300'),
            notable: make('row-inspect text-amber-400/90 hover:text-sky-400'),
            ordinary: make('row-inspect text-slate-600 hover:text-sky-400'),
            plainSky: make('text-sky-400'),
          };
        }
        """
    )
    assert colors["hoverSky"] == colors["faint"]
    assert colors["hoverSlate"] == colors["faint"]
    assert colors["notable"] == colors["warning"]
    assert colors["ordinary"] == colors["faint"]
    assert colors["notable"] != colors["ordinary"], (
        "the notable/ordinary distinction must survive the compatibility layer"
    )
    # The rest-state mapping still has to work for a plain utility.
    assert colors["plainSky"] == colors["accent"]
