from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.security.recycle_authz import apply_recycle_authz
from app.security.permissions import ROUTE_PERMISSIONS, DESTRUCTIVE_ROUTES
from tests.conftest_security import configure_auth, disable_auth, sign_in


@pytest.fixture()
def client():
    apply_recycle_authz()
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


def test_recycle_routes_are_classified() -> None:
    apply_recycle_authz()
    assert ROUTE_PERMISSIONS[("GET", "/api/ad/recycle-bin/status")] == "audit.run"
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/recycle-bin/search")] == "ad.recycle.view"
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/recycle-bin/restore")] == "ad.restore"
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/audit/recycle-bin")] == "audit.run"
    assert DESTRUCTIVE_ROUTES[("POST", "/api/ad/recycle-bin/restore")] == "RESTORE"


def test_reader_can_hit_status_but_not_restore(client: TestClient) -> None:
    sign_in(client, "Warden.Reader")
    ok = client.get("/api/ad/recycle-bin/status")
    assert ok.status_code in {200, 502}
    denied = client.post(
        "/api/ad/recycle-bin/restore",
        json={
            "accounts": [{"object_guid": "11111111-2222-3333-4444-555555555555"}],
            "dry_run": True,
        },
    )
    assert denied.status_code == 403
