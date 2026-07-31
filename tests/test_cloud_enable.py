from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.security.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    ENTRA_DELETE,
    ENTRA_ENABLE,
    ENTRA_RESTORE,
    ROLE_ADMIN,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
)
from app.services.cloud_remediation_service import CloudRemediationAction

CLOUD_ID = "03f1f69b-8be8-4474-90db-6ed7e5084113"


class _StubAudit:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def create_job(self, **kwargs):
        self.job = MagicMock(rows=self.rows, summary={}, issues=[], **kwargs)
        return self.job

    def append_event(self, job, row):
        self.rows.append(row)

    def summarize(self, job):
        return {}

    def save_job(self, job):
        return None

    def save_job_meta(self, job):
        return None


def _service():
    from app.services import cloud_remediation_service as module

    service = module.CloudRemediationService.__new__(module.CloudRemediationService)
    service.config = {}
    service.reload_config = lambda: None
    service.audit = _StubAudit()
    client = MagicMock()
    service._graph_client = lambda **_: client
    return service, client


def test_enable_patches_account_enabled() -> None:
    service, client = _service()
    service.enable_accounts([{"cloud_id": CLOUD_ID, "category": "DISABLED"}], dry_run=False)

    client.set_account_enabled.assert_called_once_with(CLOUD_ID, enabled=True)
    row = service.audit.rows[0]
    assert row["status"] == "ENABLED"
    assert row["action"] == CloudRemediationAction.ENABLE.value


def test_dry_run_touches_nothing() -> None:
    service, client = _service()
    service.enable_accounts([{"cloud_id": CLOUD_ID, "category": "DISABLED"}], dry_run=True)

    client.set_account_enabled.assert_not_called()
    assert service.audit.rows[0]["status"] == "DRY_ENABLE"


def test_enable_refuses_a_synced_account() -> None:
    """Entra takes accountEnabled from AD Connect — this would revert on the next sync."""
    service, client = _service()
    service.enable_accounts(
        [{"cloud_id": CLOUD_ID, "category": "DISABLED", "on_premises_sync_enabled": True}],
        dry_run=False,
    )

    client.set_account_enabled.assert_not_called()
    row = service.audit.rows[0]
    assert row["status"] == "FAILED"
    assert "synced from on-premises" in row["details"]
    assert "Enable it on-premises" in row["details"]


def test_a_row_without_a_cloud_id_is_recorded_not_raised() -> None:
    service, client = _service()
    service.enable_accounts([{"cloud_id": ""}], dry_run=False)
    assert service.audit.rows[0]["status"] == "FAILED"
    client.set_account_enabled.assert_not_called()


def test_one_failure_does_not_abort_the_rest() -> None:
    service, client = _service()
    client.set_account_enabled.side_effect = [RuntimeError("Authorization_RequestDenied"), None]

    service.enable_accounts(
        [{"cloud_id": CLOUD_ID}, {"cloud_id": "22222222-2222-2222-2222-222222222222"}],
        dry_run=False,
    )
    assert [row["status"] for row in service.audit.rows] == ["FAILED", "ENABLED"]


def test_empty_selection_is_refused() -> None:
    service, _ = _service()
    with pytest.raises(ValueError, match="at least one"):
        service.enable_accounts([], dry_run=True)


def test_enable_is_separate_from_restore_and_delete() -> None:
    """Switching an account back on is lighter than pulling one out of the recycle bin."""
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/users/enable-cloud")] == ENTRA_ENABLE
    assert ENTRA_ENABLE not in {ENTRA_RESTORE, ENTRA_DELETE}
    assert ENTRA_ENABLE not in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
    assert ENTRA_ENABLE in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert ENTRA_ENABLE in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]
    # Restore stays admin-tier; enable must not have quietly widened it.
    assert ENTRA_RESTORE not in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]


def test_a_role_holder_refusal_names_the_role() -> None:
    """One failed row out of a batch is almost always a protected admin, not a missing grant."""
    service, client = _service()
    client.set_account_enabled.side_effect = RuntimeError(
        "Authorization_RequestDenied: Insufficient privileges to complete the operation."
    )
    client.directory_roles_for.return_value = ["Exchange Administrator"]

    service.enable_accounts([{"cloud_id": CLOUD_ID}], dry_run=False)

    details = service.audit.rows[0]["details"]
    client.directory_roles_for.assert_called_once_with(CLOUD_ID)
    assert "Exchange Administrator" in details
    assert "will not let an application" in details


def test_a_refusal_with_no_roles_offers_both_causes() -> None:
    service, client = _service()
    client.set_account_enabled.side_effect = RuntimeError(
        "Authorization_RequestDenied: Insufficient privileges to complete the operation."
    )
    client.directory_roles_for.return_value = []

    service.enable_accounts([{"cloud_id": CLOUD_ID}], dry_run=False)

    details = service.audit.rows[0]["details"]
    assert "User.ReadWrite.All" in details
    assert "check_graph_permissions" in details


def test_a_failed_role_lookup_does_not_mask_the_original_error() -> None:
    service, client = _service()
    client.set_account_enabled.side_effect = RuntimeError("Authorization_RequestDenied: nope")
    client.directory_roles_for.side_effect = RuntimeError("Graph unavailable")

    service.enable_accounts([{"cloud_id": CLOUD_ID}], dry_run=False)

    details = service.audit.rows[0]["details"]
    assert "Authorization_RequestDenied" in details
    assert "Graph unavailable" not in details


def test_unrelated_errors_are_passed_through_untouched() -> None:
    service, client = _service()
    client.set_account_enabled.side_effect = RuntimeError("Request_ResourceNotFound: no such user")

    service.enable_accounts([{"cloud_id": CLOUD_ID}], dry_run=False)

    assert service.audit.rows[0]["details"] == "Request_ResourceNotFound: no such user"
    client.directory_roles_for.assert_not_called()


def test_directory_roles_reads_only_role_memberships() -> None:
    """transitiveMemberOf returns groups too; only directory roles explain a refusal."""
    from app.azure.graph_client import GraphDirectoryClient

    client = GraphDirectoryClient.__new__(GraphDirectoryClient)
    client._request = MagicMock(  # type: ignore[method-assign]
        return_value={
            "value": [
                {"@odata.type": "#microsoft.graph.group", "displayName": "All Staff"},
                {"@odata.type": "#microsoft.graph.directoryRole", "displayName": "Exchange Administrator"},
                {"@odata.type": "#microsoft.graph.directoryRole", "displayName": "User Administrator"},
                {"@odata.type": "#microsoft.graph.directoryRole", "displayName": ""},
            ]
        }
    )
    assert client.directory_roles_for(CLOUD_ID) == ["Exchange Administrator", "User Administrator"]
