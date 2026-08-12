"""Dry-run gate for AD recycle restore endpoint."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.security import permissions as perm
from app.security.dry_run import COMMIT_DENIED_DETAIL
from app.security.recycle_authz import apply_recycle_authz
from tests.conftest_security import configure_auth, disable_auth, sign_in


def _headers(csrf: str, confirm: str) -> dict[str, str]:
    headers = {"X-CSRF-Token": csrf}
    if confirm:
        headers["X-Warden-Confirm"] = confirm
    return headers


@pytest.fixture()
def preview_client():
    apply_recycle_authz()
    preview = sorted(set(perm.ALL_PERMISSIONS) - {perm.WRITE_EXECUTE})
    with TestClient(app) as client:
        configure_auth(auth={"role_permissions": {"admin": preview}})
        yield client
    disable_auth()


def test_live_restore_refused_without_write_execute(preview_client: TestClient) -> None:
    csrf = sign_in(preview_client, perm.ROLE_ADMIN)
    response = preview_client.post(
        "/api/ad/recycle-bin/restore",
        json={
            "accounts": [{"object_guid": "11111111-2222-3333-4444-555555555555"}],
            "dry_run": False,
        },
        headers=_headers(csrf, "RESTORE"),
    )
    assert response.status_code == 403
    assert response.json()["detail"] == COMMIT_DENIED_DETAIL


def test_dry_restore_not_blocked_by_commit_gate(preview_client: TestClient) -> None:
    csrf = sign_in(preview_client, perm.ROLE_ADMIN)
    response = preview_client.post(
        "/api/ad/recycle-bin/restore",
        json={
            "accounts": [{"object_guid": "11111111-2222-3333-4444-555555555555"}],
            "dry_run": True,
        },
        headers=_headers(csrf, "RESTORE"),
    )
    assert response.status_code != 403 or response.json().get("detail") != COMMIT_DENIED_DETAIL


def test_live_restore_requires_typed_confirmation(preview_client: TestClient) -> None:
    csrf = sign_in(preview_client, perm.ROLE_ADMIN)
    response = preview_client.post(
        "/api/ad/recycle-bin/restore",
        json={
            "accounts": [{"object_guid": "11111111-2222-3333-4444-555555555555"}],
            "dry_run": False,
        },
        headers=_headers(csrf, ""),
    )
    assert response.status_code == 428
    assert "RESTORE" in response.json()["detail"]
