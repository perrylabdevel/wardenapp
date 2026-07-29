"""POST /api/server/restart routes to the supervisor, or refuses.

The behaviour under test is a decision, not a call: under a service manager
Warden must ask the manager and must *not* stop itself, because stopping itself
makes the manager's restart-on-failure fire alongside our own replacement and
the two race for the port.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.security.permissions import ROUTE_PERMISSIONS, SERVER_RESTART, SERVER_VIEW
from app.server_supervision import MODE_BARE, MODE_SYSTEMD, MODE_WINSW, Supervision
from tests.conftest_security import configure_auth, disable_auth, sign_in

WINSW = Supervision(
    mode=MODE_WINSW,
    service_id="Warden",
    wrapper_path=r"C:\Services\Warden\Warden.exe",
    detail="Managed by the Warden Windows service.",
)
UNMANAGEABLE = Supervision(
    mode=MODE_WINSW,
    service_id="Warden",
    detail="Managed by the Warden Windows service, but its wrapper executable could not "
    "be found. Restart it with: Manage-WardenService.ps1 -Action Restart -ServiceId Warden",
)
BARE = Supervision(mode=MODE_BARE, detail="Running directly, not under a service manager.")


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


def _restart(client: TestClient) -> object:
    csrf = sign_in(client, "Warden.Admin")
    return client.post(
        "/api/server/restart",
        headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "RESTART"},
    )


def test_service_mode_asks_the_wrapper_and_never_stops_itself(client: TestClient) -> None:
    with (
        patch("app.api.routes.detect_supervision", return_value=WINSW),
        patch("app.api.routes.request_supervisor_restart") as ask,
        patch("app.api.routes.schedule_server_restart") as self_restart,
    ):
        ask.return_value = {"strategy": "winsw-restart", "helper_pid": 7}
        response = _restart(client)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "restarting"
    assert body["supervision"]["mode"] == MODE_WINSW
    ask.assert_called_once()
    # The defect this whole change exists to fix.
    self_restart.assert_not_called()


def test_bare_mode_still_restarts_itself(client: TestClient) -> None:
    with (
        patch("app.api.routes.detect_supervision", return_value=BARE),
        patch("app.api.routes.request_supervisor_restart") as ask,
        patch("app.api.routes.schedule_server_restart") as self_restart,
    ):
        self_restart.return_value = {"supervisor_pid": 11}
        response = _restart(client)

    assert response.status_code == 200
    self_restart.assert_called_once()
    ask.assert_not_called()


def test_an_unmanageable_service_refuses_and_names_the_command(client: TestClient) -> None:
    with (
        patch("app.api.routes.detect_supervision", return_value=UNMANAGEABLE),
        patch("app.api.routes.schedule_server_restart") as self_restart,
        patch("app.api.routes.request_supervisor_restart") as ask,
    ):
        response = _restart(client)

    assert response.status_code == 409
    assert "Manage-WardenService.ps1" in response.json()["detail"]
    # Refusing means refusing — not falling back to the broken path.
    self_restart.assert_not_called()
    ask.assert_not_called()


def test_the_response_carries_a_boot_id_to_poll_against(client: TestClient) -> None:
    with (
        patch("app.api.routes.detect_supervision", return_value=BARE),
        patch("app.api.routes.schedule_server_restart", return_value={}),
    ):
        body = _restart(client).json()

    live = client.get("/api/livez").json()["boot_id"]
    assert body["previous_boot_id"] == live
    assert body["previous_boot_id"]


def test_a_failing_supervisor_is_reported_not_swallowed(client: TestClient) -> None:
    with (
        patch("app.api.routes.detect_supervision", return_value=WINSW),
        patch(
            "app.api.routes.request_supervisor_restart",
            side_effect=OSError("wrapper not executable"),
        ),
    ):
        response = _restart(client)

    assert response.status_code == 500
    assert "wrapper not executable" in response.json()["detail"]


def test_supervision_is_readable_without_restart_rights(client: TestClient) -> None:
    """The UI needs to know whether to offer the button at all."""
    sign_in(client, "Warden.Reader")
    with patch("app.api.routes.detect_supervision", return_value=WINSW):
        response = client.get("/api/server/supervision")
    assert response.status_code == 200
    assert response.json()["mode"] == MODE_WINSW
    assert response.json()["can_restart"] is True


def test_restart_and_supervision_keep_their_permissions() -> None:
    assert ROUTE_PERMISSIONS[("POST", "/api/server/restart")] == SERVER_RESTART
    assert ROUTE_PERMISSIONS[("GET", "/api/server/supervision")] == SERVER_VIEW
