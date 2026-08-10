"""Drive the Sync health mode in a real browser.

The Python suite proves the classification: which finding a payload produces and
which repairs it offers. What it cannot prove is the claim the screen makes —
that the tray offers **only** the repairs every ticked row supports. That rule
lives in a selection listener, a set intersection and a tray re-render, none of
which exist in Python, and getting it wrong means a button that writes to some
of the selected rows and refuses the rest.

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

# The catalog the server serves, so the tray's labels are the real ones rather
# than action ids — a fallback that would hide a broken fetch.
HEAL_ACTIONS = {
    "actions": [
        {
            "id": "restart_sync_service",
            "label": "Restart the ADSync service",
            "scope": "connector",
            "risk": "medium",
            "summary": "Restart 'Microsoft Azure AD Sync' on the sync host.",
            "detail": "Clears a scheduler whose next run time has drifted into the past.",
        },
        {
            "id": "heal_proxies",
            "label": "Heal proxy addresses on-prem",
            "scope": "account",
            "risk": "medium",
            "summary": "Rewrite proxyAddresses on the on-prem account.",
            "detail": "Preserves x500, SIP and every other non-SMTP entry.",
        },
        {
            "id": "full_sync_cycle",
            "label": "Run a full (Initial) sync cycle",
            "scope": "connector",
            "risk": "medium",
            "summary": "Start-ADSyncSyncCycle -PolicyType Initial.",
            "detail": "Re-evaluates every object rather than only the changed ones.",
        },
    ]
}

# One connector finding and one account finding: they share no repair, which is
# what makes the mixed-selection assertion meaningful.
SCAN = {
    "job_id": "job-1",
    "run_type": "sync_health",
    "dry_run": False,
    "created_at": "2026-08-10T05:00:00Z",
    "summary": {"BLOCKERS": 2, "CONNECTOR_FINDINGS": 1, "ACCOUNT_ERRORS": 1, "USERS_SCANNED": 6600},
    "issues": [],
    "report_urls": {},
    "report_details": {},
    "rows": [
        {
            "audit_row_key": "SERVICE_STOPPED:svc",
            "category": "SERVICE_STOPPED",
            "scope": "connector",
            "severity": "blocker",
            "status": "BLOCKER",
            "display_name": "ADSync service on MVSU-AZURE",
            "details": "ADSync service reports 'Stopped'",
            "reason": "Nothing imports, synchronizes or exports while it is down.",
            "heal_actions": ["restart_sync_service"],
            "manual_steps": [],
            "actionable": True,
        },
        {
            "audit_row_key": "c1:0",
            "category": "DUPLICATE_PROXY_ADDRESS",
            "scope": "account",
            "severity": "blocker",
            "status": "BLOCKER",
            "display_name": "Mikayla Carter",
            "mail": "m.carter@mvsu.edu",
            "distinguished_name": "CN=Mikayla Carter,OU=process,DC=mvsu,DC=edu",
            "details": "Duplicate proxy address ('smtp:m.carter@mvsu.edu')",
            "reason": "Another object already holds it, so the export fails on the attribute.",
            "heal_actions": ["heal_proxies", "full_sync_cycle"],
            "manual_steps": ["Find the other holder of the address."],
            "actionable": True,
        },
    ],
}


def _chromium_path() -> str | None:
    for candidate in CHROMIUM_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


class _SyncHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - silence the request log
        pass

    def _json(self, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - stdlib naming
        path = self.path.split("?")[0]
        if path == "/api/ad/sync/heal-actions":
            return self._json(HEAL_ACTIONS)
        if path == "/api/auth/me":
            return self._json(
                {
                    "authenticated": True,
                    "auth_enabled": False,
                    "permissions": ["sync.view", "sync.heal", "write.execute"],
                }
            )
        if path == "/":
            self.path = "/static/index.html"
        return super().do_GET()

    def do_POST(self):  # noqa: N802 - stdlib naming
        if self.path.split("?")[0] == "/api/ad/sync/health":
            return self._json(SCAN)
        return self._json({})

    def do_PUT(self):  # noqa: N802 - stdlib naming
        # Preference saves fire on load; a 501 from the stdlib handler would
        # land in the page-error list and fail every test in this file.
        return self._json({})


@pytest.fixture(scope="module")
def base_url():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    handler = functools.partial(_SyncHandler, directory=str(STATIC_ROOT))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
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


def _scan(page) -> None:
    page.click("#tab-audit")
    page.click('[data-audit-mode="sync"]')
    page.click("#sync-health-btn")
    # Wait for *both* rows, not for any cell. The grid renders in chunks, so a
    # bare "a td exists" check races the second chunk — and the empty-state
    # placeholder is a td too, which is how this passed alone and failed in a
    # suite.
    page.wait_for_function(
        f"document.querySelectorAll('#audit-table tbody tr[data-audit-key]').length === {len(SCAN['rows'])}"
    )


def _tray_labels(page) -> list[str]:
    return [button.inner_text() for button in page.query_selector_all("#audit-tray-actions button")]


def test_sync_mode_shows_its_own_control_and_hides_the_stale_threshold(page) -> None:
    page.click("#tab-audit")
    page.click('[data-audit-mode="sync"]')
    assert page.is_visible("#sync-health-btn")
    # The stale-days input belongs to the account audits; a sync scan has no
    # threshold, and leaving it on screen implies one.
    assert not page.is_visible("#audit-stale-days")


def test_the_scan_renders_both_halves_of_the_findings(page) -> None:
    _scan(page)
    body = page.inner_text("#audit-table tbody")
    assert "SERVICE STOPPED" in body
    assert "DUPLICATE PROXY ADDRESS" in body
    assert "Mikayla Carter" in body


def test_the_inspector_carries_the_reason_and_what_each_repair_runs(page) -> None:
    _scan(page)
    page.click("#audit-table tbody tr:nth-child(2) td:nth-child(2)")
    page.wait_for_selector("#audit-inspector", state="visible")
    inspector = page.inner_text("#audit-inspector")
    assert "the export fails on the attribute" in inspector
    # The label and the explanation both come from the served catalog, so a
    # broken fetch shows up here rather than as a button labelled `heal_proxies`.
    assert "Heal proxy addresses on-prem" in inspector
    assert "Preserves x500" in inspector
    assert "Find the other holder of the address." in inspector


def test_the_tray_offers_only_repairs_every_selected_row_supports(page) -> None:
    _scan(page)
    page.check("#audit-table tbody tr:nth-child(2) input.audit-row-select")
    page.wait_for_selector("#audit-tray-actions button")
    labels = _tray_labels(page)
    assert any("Heal proxy addresses on-prem" in label for label in labels)
    assert not any("Restart the ADSync service" in label for label in labels)

    # Adding the connector finding leaves no repair in common. Offering either
    # one here is the failure this test exists for: it would run against half
    # the selection and refuse the rest.
    page.check("#audit-table tbody tr:nth-child(1) input.audit-row-select")
    page.wait_for_timeout(250)
    assert _tray_labels(page) == []
