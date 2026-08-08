"""PR E — permission-based RBAC and the endpoint authorization matrix."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.main import app, registered_api_routes
from app.security.permissions import (
    ALL_PERMISSIONS,
    ANONYMOUS,
    AUTHENTICATED,
    DEFAULT_ROLE_PERMISSIONS,
    ROLE_ADMIN,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    match_route_template,
    permissions_for_roles,
    unclassified_routes,
)
from tests.conftest_security import configure_auth, disable_auth, sign_in


@pytest.fixture()
def client():
    # Startup reloads config.yaml, so sign-in is enabled after lifespan runs.
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


# ---------------------------------------------------------------------------
# catalog integrity
# ---------------------------------------------------------------------------


def test_every_registered_route_is_classified() -> None:
    """A new endpoint must be classified or it is denied by default."""
    assert unclassified_routes(registered_api_routes(app)) == []


def test_every_classification_names_a_real_permission() -> None:
    sentinels = {ANONYMOUS, AUTHENTICATED}
    for (method, path), requirement in ROUTE_PERMISSIONS.items():
        assert requirement in sentinels or requirement in ALL_PERMISSIONS, (
            f"{method} {path} requires unknown permission {requirement}"
        )


def test_anonymous_surface_stays_minimal() -> None:
    anonymous = {path for (_, path), req in ROUTE_PERMISSIONS.items() if req == ANONYMOUS}
    assert anonymous == {"/api/livez", "/favicon.ico", "/static", "/auth/login", "/auth/callback", "/auth/logout"}


def test_role_permissions_are_strictly_nested() -> None:
    reader = DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
    operator = DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    admin = DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]
    assert reader < operator < admin
    assert admin == ALL_PERMISSIONS


def test_role_overrides_reject_unknown_permissions() -> None:
    with pytest.raises(ValueError, match="Unknown permissions"):
        permissions_for_roles([ROLE_READER], overrides={"reader": ["not.a.permission"]})


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/api/jobs/export", "/api/jobs/export"),
        ("/api/jobs/abc-123", "/api/jobs/{job_id}"),
        ("/api/jobs/abc-123/rows", "/api/jobs/{job_id}/rows"),
        ("/static/js/app.js", "/static"),
        ("/docs/OFFSITE-DEPLOYMENT.md", "/docs"),
        ("/not/a/route", None),
    ],
)
def test_request_paths_map_to_their_template(path: str, expected: str | None) -> None:
    """A literal path never gets swallowed by a same-shape parameterized route."""
    assert match_route_template(path) == expected


# ---------------------------------------------------------------------------
# enforcement
# ---------------------------------------------------------------------------


def test_unauthenticated_requests_get_no_application_data(client: TestClient) -> None:
    for path in ("/api/jobs", "/api/config", "/api/ad/users/search?q=a", "/api/auth/me"):
        response = client.get(path)
        assert response.status_code == 401, path
        assert "jobs" not in response.text


def test_liveness_stays_anonymous(client: TestClient) -> None:
    response = client.get("/api/livez")
    assert response.status_code == 200
    body = response.json()
    # The restart poller needs this endpoint unauthenticated, because a restart
    # invalidates the session it would otherwise poll with. Keep the payload to
    # exactly these two keys so it never grows into an unauthenticated leak.
    assert set(body) == {"status", "boot_id"}
    assert body["status"] == "ok"


def test_boot_id_reveals_nothing_about_the_host(client: TestClient) -> None:
    """It only has to differ across processes — never encode uptime, PID or host.

    This used to assert `str(os.getpid()) not in boot_id`, which is a test of
    luck rather than of construction: the boot id is 32 random hex characters,
    so a 4-digit pid lands inside one about once every 3,000 runs and reds the
    build for nothing. It was also too weak to catch what it aimed at — a boot
    id of `md5(str(pid))` would have passed it.

    Two apps built in one process share a pid, a host and an uptime, so a boot
    id derived from any of them would collide. Different ids prove it is derived
    from none.
    """
    from app.main import create_app

    boot_id = client.get("/api/livez").json()["boot_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", boot_id)

    with TestClient(create_app()) as sibling:
        assert sibling.get("/api/livez").json()["boot_id"] != boot_id

    # Stable within a process, so a poller can compare it to a later reading.
    assert client.get("/api/livez").json()["boot_id"] == boot_id


def test_browser_navigation_redirects_to_sign_in(client: TestClient) -> None:
    response = client.get("/", headers={"accept": "text/html"}, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"].startswith("/auth/login")


def test_reader_can_view_but_not_mutate(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_READER)
    assert client.get("/api/jobs").status_code == 200

    denied = client.put(
        "/api/config/settings",
        json={"updates": {}},
        headers={"X-CSRF-Token": csrf},
    )
    assert denied.status_code == 403
    assert "settings.manage" in denied.json()["detail"]

    denied = client.put(
        "/api/ad/users/edit",
        json={"distinguished_name": "CN=x", "updates": {}, "dry_run": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert denied.status_code == 403


def test_operator_cannot_perform_administrator_actions(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_OPERATOR)

    denied = client.put(
        "/api/config/settings", json={"updates": {}}, headers={"X-CSRF-Token": csrf}
    )
    assert denied.status_code == 403

    denied = client.post(
        "/api/ad/remediate/cloud",
        json={"actions": [], "dry_run": True},
        headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "CONFIRM"},
    )
    assert denied.status_code == 403
    assert "entra.delete" in denied.json()["detail"]

    denied = client.get("/api/auth/roles")
    assert denied.status_code == 403


def test_admin_reaches_administrator_routes(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    response = client.get("/api/auth/roles")
    assert response.status_code == 200
    assert response.json()["roles"][ROLE_ADMIN] == sorted(ALL_PERMISSIONS)


def test_ui_hiding_does_not_substitute_for_api_enforcement(client: TestClient) -> None:
    """A reader calling the API directly is refused, UI controls notwithstanding."""
    csrf = sign_in(client, ROLE_READER)
    response = client.delete("/api/jobs/some-job", headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "DELETE"})
    assert response.status_code == 403


def test_operator_identity_is_reported(client: TestClient) -> None:
    sign_in(client, ROLE_OPERATOR)
    payload = client.get("/api/auth/me").json()
    assert payload["user_principal_name"] == "operator@mvsu.edu"
    assert payload["roles"] == [ROLE_OPERATOR]
    assert "import.execute" in payload["permissions"]
    assert "settings.manage" not in payload["permissions"]


def test_session_without_a_known_role_grants_nothing(client: TestClient) -> None:
    sign_in(client, "SomeOther.Role")
    assert client.get("/api/jobs").status_code == 403
    assert client.get("/api/auth/me").json()["permissions"] == []


def test_unknown_paths_are_denied_not_dispatched(client: TestClient) -> None:
    assert client.get("/api/definitely-not-a-route").status_code == 404


def test_wrong_method_on_a_known_path_is_refused(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    assert client.post("/api/jobs/stats").status_code == 405


def test_every_classified_route_actually_exists() -> None:
    """The mirror of test_every_registered_route_is_classified, and it was missing.

    That test catches an endpoint nobody classified. Nothing caught the reverse:
    a classification for a route that does not exist. It is not a security hole
    — an absent route is a 404 — but it is a silent one. A `server.update` entry
    sat in the table, granted to Admin, described in the docs and gated in the UI
    for an endpoint that had never been registered, and every existing test
    passed.

    Mounts and the non-schema routes are excluded because they are classified by
    hand rather than appearing in the OpenAPI schema.
    """
    registered = set(registered_api_routes(app))
    hand_classified = {
        ("GET", "/favicon.ico"),
        ("GET", "/static"),
        ("GET", "/docs"),
        ("GET", "/"),
        ("GET", "/auth/login"),
        ("GET", "/auth/callback"),
        ("GET", "/auth/logout"),
        ("POST", "/auth/logout"),
    }
    phantom = sorted(
        route for route in ROUTE_PERMISSIONS if route not in registered and route not in hand_classified
    )
    assert phantom == [], (
        "These routes are classified in ROUTE_PERMISSIONS but no handler is "
        f"registered for them, so they 404: {phantom}"
    )
