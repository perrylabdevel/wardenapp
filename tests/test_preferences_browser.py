"""Drive the preference sync layer in a real browser.

`test_preferences.py` proves the server side: what may be stored, what may not,
and which value wins. None of that touches the half that decides whether an
operator's setup actually follows them, which is a `localStorage` question and
cannot be answered without a browser:

* does a server value overwrite the local cache on load,
* does a browser-only value get pushed *up* rather than wiped — the failure that
  would delete months of someone's setup the first time they signed in after
  this shipped,
* does a write by one of the seven modules that own these keys reach the server
  at all, given that none of them were changed to know about it,
* does sign-out clear the cache, which is the whole point on a shared profile.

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


def _chromium_path() -> str | None:
    for candidate in CHROMIUM_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


#: A blank document on the app's origin.
#:
#: The obvious host page is `static/index.html`, and it is the wrong one: the
#: real console imports this module too, so its instance patches `localStorage`
#: and keeps syncing alongside the one under test — which showed up as the
#: console's own writes appearing in assertions about what the test had done.
#: A blank page gives the module the origin it needs and no second instance.
_BLANK = b"<!doctype html><html><head><title>blank</title></head><body></body></html>"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - silence the request log
        pass

    def do_GET(self):  # noqa: N802 - stdlib naming
        if self.path.split("?")[0] == "/__blank__":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(_BLANK)))
            self.end_headers()
            self.wfile.write(_BLANK)
            return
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
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
    page.goto(base_url + "__blank__", wait_until="commit", timeout=20000)
    page.wait_for_timeout(300)
    yield page
    assert not errors, "the page raised JavaScript errors:\n  " + "\n  ".join(errors)
    page.close()


def _install(page, *, stored: dict, local: dict | None = None) -> None:
    """Stub the endpoint, seed localStorage, and import the module fresh."""
    page.evaluate(
        """([stored, local]) => {
            localStorage.clear();
            for (const [key, value] of Object.entries(local || {})) {
                localStorage.setItem(key, value);
            }
            window.__puts = [];
            window.fetch = async (url, init = {}) => {
                const method = String(init.method || 'GET').toUpperCase();
                if (method === 'PUT') {
                    window.__puts.push(JSON.parse(init.body).updates);
                    return { ok: true, status: 200, json: async () => ({ preferences: stored }) };
                }
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ preferences: stored, effective: {}, global_defaults: {} }),
                };
            };
        }""",
        [stored, local or {}],
    )


def _run(page, script: str):
    """Import the module (cache-busted so each test gets fresh module state)."""
    return page.evaluate(
        """async (script) => {
            const mod = await import('/static/js/preferences.js?v=' + Math.random());
            return await (new Function('mod', 'return (async () => {' + script + '})()'))(mod);
        }""",
        script,
    )


def _item(page, key: str):
    return page.evaluate("(k) => localStorage.getItem(k)", key)


# ---------------------------------------------------------------------------
# reconciliation
# ---------------------------------------------------------------------------


def test_a_server_value_overwrites_the_local_cache(page) -> None:
    """What makes a preference follow you to a second machine."""
    _install(
        page,
        stored={"ui.density": "compact"},
        local={"warden.density": "comfortable"},
    )
    _run(page, "await mod.initPreferences();")
    assert _item(page, "warden.density") == "compact"


def test_a_browser_only_value_is_pushed_up_not_wiped(page) -> None:
    """The failure that would have made this feature's first impression a data loss.

    Someone signing in for the first time after this ships has months of local
    setup and an empty server record. "Server wins" would delete all of it — for
    a feature whose entire pitch is that your setup follows you.
    """
    _install(page, stored={}, local={"warden.density": "compact"})
    _run(page, "await mod.initPreferences();")

    assert _item(page, "warden.density") == "compact"
    puts = page.evaluate("window.__puts")
    assert puts, "the browser-only value was never sent to the server"
    assert puts[0]["ui.density"] == "compact"


def test_an_empty_browser_and_an_empty_server_write_nothing(page) -> None:
    """Otherwise every load is a write, and the file churns for no reason."""
    _install(page, stored={}, local={})
    _run(page, "await mod.initPreferences();")
    assert page.evaluate("window.__puts") == []


def test_json_preferences_survive_the_round_trip(page) -> None:
    """The theme is an object, not a string, and gets stored parsed."""
    _install(page, stored={}, local={"warden-theme-v1": '{"paletteId":"slate","mode":"dark"}'})
    _run(page, "await mod.initPreferences();")
    puts = page.evaluate("window.__puts")
    assert puts[0]["ui.theme"] == {"paletteId": "slate", "mode": "dark"}


def test_a_server_json_value_is_written_back_as_json_text(page) -> None:
    """boot.js reads this key with JSON.parse before anything else runs."""
    _install(page, stored={"ui.theme": {"paletteId": "slate", "mode": "light"}}, local={})
    _run(page, "await mod.initPreferences();")
    assert json.loads(_item(page, "warden-theme-v1")) == {"paletteId": "slate", "mode": "light"}


def test_per_grid_keys_collapse_into_one_preference(page) -> None:
    """Forty column widths are one thing an operator has, not forty."""
    _install(
        page,
        stored={},
        local={
            "jobs.cols.v1.import": '{"display_name":220}',
            "ue.dir.cols.v1.users": '{"mail":180}',
        },
    )
    _run(page, "await mod.initPreferences();")
    puts = page.evaluate("window.__puts")
    assert set(puts[0]["ui.grid_columns"]) == {"jobs.cols.v1.import", "ue.dir.cols.v1.users"}


def test_pane_sizes_are_restored_per_key(page) -> None:
    _install(
        page,
        stored={"ui.pane_sizes": {"warden.shell.jobs.inspector": "420", "warden.sidebarWidth.x": "260"}},
        local={},
    )
    _run(page, "await mod.initPreferences();")
    assert _item(page, "warden.shell.jobs.inspector") == "420"
    assert _item(page, "warden.sidebarWidth.x") == "260"


def test_a_stored_family_cannot_write_an_unrelated_key(page) -> None:
    """The stored object is data from a file, so the key is guarded too."""
    _install(page, stored={"ui.pane_sizes": {"warden.evil": "1", "warden.shell.a.inspector": "9"}}, local={})
    _run(page, "await mod.initPreferences();")
    assert _item(page, "warden.evil") is None
    assert _item(page, "warden.shell.a.inspector") == "9"


# ---------------------------------------------------------------------------
# write-through
# ---------------------------------------------------------------------------


def test_a_write_by_an_existing_module_reaches_the_server(page) -> None:
    """The seven modules that own these keys were not changed.

    density.js still calls localStorage.setItem and knows nothing about the
    network; the patch is what makes that enough.
    """
    _install(page, stored={}, local={})
    _run(
        page,
        """
        await mod.initPreferences();
        window.__puts = [];
        localStorage.setItem('warden.density', 'compact');
        await new Promise((r) => setTimeout(r, 900));
        """,
    )
    puts = page.evaluate("window.__puts")
    assert puts and puts[-1]["ui.density"] == "compact"


def test_rapid_writes_are_coalesced(page) -> None:
    """A column drag fires a write per pointer move; one PUT per pixel is absurd."""
    _install(page, stored={}, local={})
    _run(
        page,
        """
        await mod.initPreferences();
        window.__puts = [];
        for (let i = 0; i < 25; i += 1) {
            localStorage.setItem('jobs.cols.v1.import', JSON.stringify({ w: i }));
        }
        await new Promise((r) => setTimeout(r, 900));
        """,
    )
    assert len(page.evaluate("window.__puts")) == 1


def test_an_unmanaged_key_is_never_sent(page) -> None:
    """Not everything in localStorage is a preference."""
    _install(page, stored={}, local={})
    _run(
        page,
        """
        await mod.initPreferences();
        window.__puts = [];
        localStorage.setItem('some.unrelated.thing', 'x');
        await new Promise((r) => setTimeout(r, 900));
        """,
    )
    assert page.evaluate("window.__puts") == []


def test_a_failed_sync_does_not_break_the_page(page) -> None:
    """Preferences are chrome. A theme that did not reach the server is not a toast."""
    _install(page, stored={}, local={})
    _run(
        page,
        """
        await mod.initPreferences();
        window.fetch = async () => { throw new Error('offline'); };
        localStorage.setItem('warden.density', 'compact');
        await new Promise((r) => setTimeout(r, 900));
        """,
    )
    assert _item(page, "warden.density") == "compact"


def test_a_signed_out_browser_keeps_using_its_local_cache(page) -> None:
    """The load fetch failing must not clear anything."""
    page.evaluate(
        """() => {
            localStorage.clear();
            localStorage.setItem('warden.density', 'compact');
            window.fetch = async () => { throw new Error('signed out'); };
        }"""
    )
    _run(page, "await mod.initPreferences();")
    assert _item(page, "warden.density") == "compact"


# ---------------------------------------------------------------------------
# sign-out
# ---------------------------------------------------------------------------


def test_sign_out_clears_the_cache_but_not_unrelated_keys(page) -> None:
    """Two people sharing a profile is the reason this feature exists.

    Syncing to the server without clearing on the way out would make that
    *worse*: the next person would see the previous one's setup applied before
    their own arrived.
    """
    _install(
        page,
        stored={},
        local={
            "warden.density": "compact",
            "warden-theme-v1": '{"paletteId":"slate"}',
            "jobs.cols.v1.import": "{}",
            "warden.shell.jobs.inspector": "400",
            "some.unrelated.thing": "keep me",
        },
    )
    _run(page, "await mod.initPreferences(); mod.clearLocalPreferences();")

    for key in (
        "warden.density",
        "warden-theme-v1",
        "jobs.cols.v1.import",
        "warden.shell.jobs.inspector",
    ):
        assert _item(page, key) is None, f"{key} survived sign-out"
    assert _item(page, "some.unrelated.thing") == "keep me"


def test_sign_out_clears_the_legacy_theme_key(page) -> None:
    """boot.js still reads it as a fallback, so leaving it repaints the last person."""
    _install(page, stored={}, local={"argos-theme-v1": '{"paletteId":"slate"}'})
    _run(page, "await mod.initPreferences(); mod.clearLocalPreferences();")
    assert _item(page, "argos-theme-v1") is None


def test_writes_after_sign_out_are_not_sent(page) -> None:
    """The session is gone; a queued PUT would 401 and bounce to sign-in."""
    _install(page, stored={}, local={})
    _run(
        page,
        """
        await mod.initPreferences();
        mod.clearLocalPreferences();
        window.__puts = [];
        localStorage.setItem('warden.density', 'compact');
        await new Promise((r) => setTimeout(r, 900));
        """,
    )
    assert page.evaluate("window.__puts") == []
