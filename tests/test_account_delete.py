from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.ad.client import ADClient, ADConfig, ADServerConfig
from app.security.permissions import (
    AD_DELETE,
    DEFAULT_ROLE_PERMISSIONS,
    DESTRUCTIVE_ROUTES,
    ROLE_ADMIN,
    ROLE_OPERATOR,
    ROUTE_PERMISSIONS,
)
from app.services.remediation_service import account_delete_enabled

BASE_DN = "DC=mvsu,DC=edu"
USER_DN = f"CN=Ashley Kingsbury,OU=DISABLED,{BASE_DN}"


def _client(*, found: bool = True) -> ADClient:
    client = ADClient(
        ADConfig(domain="mvsu.edu", base_dn=BASE_DN, servers=[ADServerConfig(host="dc.example.com")]),
        "user@example.com",
        "secret",
    )
    connection = MagicMock()
    if found:
        entry = MagicMock()
        entry.configure_mock(**{"distinguishedName": MagicMock(value=USER_DN)})
        entry.mock_add_spec(["distinguishedName"])
        connection.entries = [entry]
    else:
        connection.entries = []
    connection.delete.return_value = True
    client._connection = connection
    return client


def test_delete_removes_the_object() -> None:
    client = _client()
    client.delete_user_account(USER_DN)
    client._connection.delete.assert_called_once_with(USER_DN)


def test_delete_refuses_a_dn_outside_the_base() -> None:
    client = _client()
    with pytest.raises(ValueError, match="outside"):
        client.delete_user_account("CN=Someone,DC=elsewhere,DC=edu")
    client._connection.delete.assert_not_called()


def test_delete_refuses_a_target_that_is_not_a_user() -> None:
    """A stale or mistyped DN landing on an OU would take its subtree with it."""
    client = _client(found=False)
    with pytest.raises(ValueError, match="not a user object"):
        client.delete_user_account(USER_DN)
    client._connection.delete.assert_not_called()


def test_delete_refuses_an_empty_dn() -> None:
    client = _client()
    with pytest.raises(ValueError, match="required"):
        client.delete_user_account("")
    client._connection.delete.assert_not_called()


def test_delete_surfaces_an_ldap_refusal() -> None:
    client = _client()
    client._connection.delete.return_value = False
    client._connection.result = {"description": "insufficientAccessRights", "message": ""}
    with pytest.raises(RuntimeError, match="insufficientAccessRights"):
        client.delete_user_account(USER_DN)


def test_config_gate_is_off_by_default() -> None:
    assert account_delete_enabled({}) is False
    assert account_delete_enabled({"remediation": {}}) is False
    assert account_delete_enabled({"remediation": {"allow_account_delete": False}}) is False
    assert account_delete_enabled({"remediation": {"allow_account_delete": True}}) is True


def test_delete_is_admin_only() -> None:
    """Disable-and-move is reversible and operator-tier; deletion is neither."""
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/users/delete")] == AD_DELETE
    assert AD_DELETE not in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert AD_DELETE in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]


def test_delete_requires_a_typed_confirmation() -> None:
    assert DESTRUCTIVE_ROUTES[("POST", "/api/ad/users/delete")] == "DELETE"


def test_service_refuses_when_the_config_gate_is_off(monkeypatch, tmp_path) -> None:
    """The gate is checked before any AD connection is opened."""
    from app.services import remediation_service as module

    service = module.RemediationService.__new__(module.RemediationService)
    service.config = {"remediation": {"allow_account_delete": False}}
    service.reload_config = lambda: None
    opened = []
    service._ad_client = lambda: opened.append(1)

    with pytest.raises(ValueError, match="Account deletion is disabled"):
        service.delete_accounts([{"distinguished_name": USER_DN}], dry_run=True)
    assert opened == []


def test_service_refuses_even_a_dry_run_when_gated() -> None:
    """A rehearsal of a forbidden action is still a forbidden action."""
    from app.services import remediation_service as module

    service = module.RemediationService.__new__(module.RemediationService)
    service.config = {}
    service.reload_config = lambda: None
    with pytest.raises(ValueError, match="Account deletion is disabled"):
        service.delete_accounts([], dry_run=True)


class _StubAudit:
    """Minimal audit logger — records rows instead of writing report files."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def create_job(self, **kwargs):
        self.job = MagicMock(rows=self.rows, **kwargs)
        return self.job

    def append_event(self, job, row):
        self.rows.append(row)

    def summarize(self, job):
        return None

    def save_job(self, job):
        return None


def _service(*, deletes_ok=True, error: Exception | None = None):
    from app.services import remediation_service as module

    service = module.RemediationService.__new__(module.RemediationService)
    service.config = {"remediation": {"allow_account_delete": True}}
    service.reload_config = lambda: None
    service.audit = _StubAudit()

    client = MagicMock()
    if error is not None:
        client.delete_user_account.side_effect = error
    client.find_user_by_dn.return_value = MagicMock(enabled=False) if deletes_ok else None
    client.__enter__ = lambda self_: client
    client.__exit__ = lambda *a: None
    service._ad_client = lambda: client
    return service, client


def test_bulk_delete_processes_every_account() -> None:
    service, client = _service()
    service.delete_accounts(
        [{"distinguished_name": USER_DN}, {"distinguished_name": f"CN=Other,{BASE_DN}"}],
        dry_run=False,
    )
    assert client.delete_user_account.call_count == 2
    assert [row["status"] for row in service.audit.rows] == ["DELETED", "DELETED"]


def test_one_failure_does_not_abort_the_rest() -> None:
    """A locked or protected object should not strand the remaining selection."""
    service, client = _service(error=RuntimeError("insufficientAccessRights"))
    service.delete_accounts(
        [{"distinguished_name": USER_DN}, {"distinguished_name": f"CN=Other,{BASE_DN}"}],
        dry_run=False,
    )
    assert [row["status"] for row in service.audit.rows] == ["FAILED", "FAILED"]
    assert "insufficientAccessRights" in service.audit.rows[0]["details"]


def test_a_row_without_a_dn_is_recorded_not_raised() -> None:
    service, client = _service()
    service.delete_accounts([{"distinguished_name": ""}], dry_run=False)
    assert service.audit.rows[0]["status"] == "FAILED"
    client.delete_user_account.assert_not_called()


def test_dry_run_validates_without_deleting() -> None:
    service, client = _service()
    service.delete_accounts([{"distinguished_name": USER_DN}], dry_run=True)
    client.delete_user_account.assert_not_called()
    assert service.audit.rows[0]["status"] == "DRY_DELETE"
    assert "not reversible" in service.audit.rows[0]["details"]


def test_dry_run_reports_a_target_that_no_longer_exists() -> None:
    service, client = _service(deletes_ok=False)
    service.delete_accounts([{"distinguished_name": USER_DN}], dry_run=True)
    assert service.audit.rows[0]["status"] == "FAILED"
    assert "no longer exists" in service.audit.rows[0]["details"]


def test_delete_job_export_keeps_the_dn_and_the_details(tmp_path) -> None:
    """A delete report is remediation-shaped; the import writer drops `details`."""
    from app.audit.logger import AuditLogger

    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=True, source_files=[], run_type="ad_delete", target_ou="")
    job.rows = [
        {
            "action": "DELETE",
            "status": "DRY_DELETE",
            "display_name": "Ashley Kingsbury",
            "sam_account_name": "ashley.kingsbury",
            "distinguished_name": USER_DN,
            "details": f"Would delete {USER_DN} (disabled) — not reversible from Warden",
        }
    ]
    job.summary = {"DRY_DELETE": 1}
    audit.save_job(job)

    exported = (tmp_path / f"{job.job_id}-results.csv").read_text(encoding="utf-8-sig")
    header, row = exported.splitlines()[:2]
    assert "details" in header.split(",")
    assert USER_DN in row
    assert "not reversible" in row
