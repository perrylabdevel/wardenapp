"""Drive the account action rail in a real browser.

The rail is built from a registry at render time rather than written into
`index.html`, so the static wiring checks cannot see most of what matters: which
icons a given record gets, whether a disabled owner disables its icon, and —
the one that would actually hurt — whether firing an icon really goes through
the control that owns the action rather than around it.

Firing is tested with a capture-phase listener that stops the event before the
real handler runs. That is deliberate: what is under test is that the click
reaches the owning button, not that the consent dialog works, which
`test_consent_dialog_browser.py` already covers.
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

ON_PREM_ENABLED = "{distinguished_name: 'CN=A,DC=mvsu,DC=edu', enabled: true, cloud_only: false}"
ON_PREM_DISABLED = "{distinguished_name: 'CN=A,DC=mvsu,DC=edu', enabled: false, cloud_only: false}"
CLOUD_ONLY = "{cloud_id: '00-11', cloud_only: true}"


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

        page.evaluate(
            """
            window.__rail = null;
            import('/static/js/account-actions.js').then((m) => { window.__rail = m; });
            void 0;
            """
        )
        page.wait_for_function("window.__rail !== null", timeout=10000)
        yield page
        browser.close()


def _render(page, user: str) -> list[str]:
    """Render the rail for a record and return the action ids, in order."""
    page.evaluate(
        f"""
        document.querySelectorAll('#user-editor-detail button').forEach((b) => {{
            b.disabled = false;
            b.title = '';
        }});
        window.__rail.renderAccountRail({user});
        void 0;
        """
    )
    return page.evaluate(
        "Array.from(document.querySelectorAll('#ue-action-rail [data-rail-action]'))"
        ".map((b) => b.dataset.railAction)"
    )


def test_an_enabled_on_prem_account_gets_the_full_rail(page) -> None:
    assert _render(page, ON_PREM_ENABLED) == [
        "password", "sso", "disable", "heal", "cloudCheck", "authPhone", "rename", "delete",
    ]


def test_a_disabled_account_is_offered_enable_instead_of_disable(page) -> None:
    """One icon, showing the move that applies — never both."""
    ids = _render(page, ON_PREM_DISABLED)
    assert "enable" in ids
    assert "disable" not in ids


def test_a_cloud_only_record_gets_no_on_prem_verbs(page) -> None:
    """There is no AD object to reset, disable, heal or delete."""
    ids = _render(page, CLOUD_ONLY)
    assert ids == ["cloudCheck", "authPhone"]


def test_delete_is_last_and_marked_as_the_dangerous_one(page) -> None:
    _render(page, ON_PREM_ENABLED)
    last = page.evaluate(
        "document.querySelector('#ue-action-rail').lastElementChild.dataset.railAction"
    )
    assert last == "delete"
    assert page.evaluate(
        "document.querySelector('[data-rail-action=\"delete\"]')"
        ".classList.contains('action-rail-btn-danger')"
    )
    # A separator sets it apart from the seven benign icons before it.
    assert page.evaluate(
        "Boolean(document.querySelector('#ue-action-rail .action-rail-sep'))"
    )


#: Firing silently accepts every default in the owning panel, so an icon only
#: fires where the panel has no choice to make. Disable always disables and
#: moves to the DISABLED OU, delete takes no options, the cloud check reads.
FIRES = {"disable", "delete", "cloudCheck"}
#: The rest open their panel. Four of them because the choice *is* the action —
#: a reset is typed as often as generated, an SSO handout has to be told whether
#: the password just changed, an enable has to be told which OU — and two
#: because their handler refuses an empty form before any dialog opens.
JUMPS = {"password", "sso", "enable", "heal", "authPhone", "rename"}


def test_only_actions_without_a_choice_fire(page) -> None:
    """The rule the modes encode, asserted rather than left to the comments."""
    modes = page.evaluate(
        "Object.fromEntries(window.__rail.ACCOUNT_ACTIONS.map((a) => [a.id, a.mode]))"
    )
    assert {i for i, m in modes.items() if m == "fire"} == FIRES
    assert {i for i, m in modes.items() if m == "jump"} == JUMPS


def test_every_jump_names_a_control_to_land_on(page) -> None:
    """And never the live button, which would put a write one Enter away."""
    actions = page.evaluate(
        "window.__rail.ACCOUNT_ACTIONS.map((a) => ({id: a.id, mode: a.mode, "
        "focus: a.focus || '', owns: a.owns}))"
    )
    for action in actions:
        if action["mode"] != "jump":
            continue
        assert action["focus"], f"{action['id']} jumps but names no focus target"
        assert action["focus"] != action["owns"], action["id"]
        assert page.evaluate(f"Boolean(document.getElementById({action['focus']!r}))"), (
            f"{action['id']} focuses {action['focus']}, which is not in the markup"
        )


def test_firing_an_icon_clicks_the_control_that_owns_the_action(page) -> None:
    """The whole safety story: the rail has no path of its own."""
    _render(page, ON_PREM_ENABLED)
    fired = page.evaluate(
        """
        window.__fired = [];
        const owner = document.getElementById('ue-disable-btn');
        const spy = (e) => { e.stopImmediatePropagation(); window.__fired.push('ue-disable-btn'); };
        owner.addEventListener('click', spy, true);
        document.querySelector('[data-rail-action="disable"]').click();
        owner.removeEventListener('click', spy, true);
        window.__fired;
        """
    )
    assert fired == ["ue-disable-btn"]


@pytest.mark.parametrize("action", ["password", "sso", "rename", "heal"])
def test_a_jump_icon_never_fires_its_owner(page, action: str) -> None:
    """Including the two that could have fired and deliberately do not."""
    _render(page, ON_PREM_ENABLED)
    fired = page.evaluate(
        """
        (id) => {
            const entry = window.__rail.ACCOUNT_ACTIONS.find((a) => a.id === id);
            window.__fired = [];
            const owner = document.getElementById(entry.owns);
            const spy = (e) => { e.stopImmediatePropagation(); window.__fired.push('fired'); };
            owner.addEventListener('click', spy, true);
            document.querySelector(`[data-rail-action="${id}"]`).click();
            owner.removeEventListener('click', spy, true);
            return window.__fired;
        }
        """,
        action,
    )
    assert fired == []


def test_an_icon_mirrors_its_owner_gate_and_says_why(page) -> None:
    """The gate is read off the owning button, never derived a second time."""
    reason = "Deleting AD accounts needs the ad.delete permission (Warden.Admin)."
    state = page.evaluate(
        f"""
        const owner = document.getElementById('ue-delete-btn');
        owner.disabled = true;
        owner.title = {reason!r};
        window.__rail.renderAccountRail({ON_PREM_ENABLED});
        const icon = document.querySelector('[data-rail-action="delete"]');
        ({{disabled: icon.disabled, title: icon.title}});
        """
    )
    assert state["disabled"] is True
    assert state["title"] == reason


def test_a_gated_icon_does_nothing_when_clicked(page) -> None:
    """Belt and braces: a disabled owner is refused before the click, too."""
    fired = page.evaluate(
        f"""
        window.__fired = [];
        const owner = document.getElementById('ue-delete-btn');
        owner.disabled = true;
        window.__rail.renderAccountRail({ON_PREM_ENABLED});
        const spy = (e) => {{ e.stopImmediatePropagation(); window.__fired.push('fired'); }};
        owner.addEventListener('click', spy, true);
        document.querySelector('[data-rail-action="delete"]').click();
        owner.removeEventListener('click', spy, true);
        owner.disabled = false;
        window.__fired;
        """
    )
    assert fired == []


def test_every_rail_action_is_also_a_palette_command(page) -> None:
    """One registry, two surfaces — the palette list cannot drift from the rail."""
    _render(page, ON_PREM_ENABLED)
    labels = page.evaluate("window.__rail.accountRailCommands().map((c) => c.label)")
    assert "Reset password" in labels
    assert "Send SSO document" in labels
    assert len(labels) == len(page.evaluate("window.__rail.ACCOUNT_ACTIONS"))
