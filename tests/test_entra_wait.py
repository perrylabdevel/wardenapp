from __future__ import annotations

from unittest.mock import MagicMock, patch

from datetime import UTC, datetime

from app.audit.logger import ImportJob
from app.services.import_service import ImportService


@patch.object(ImportService, "_graph_client")
@patch.object(ImportService, "reload_config")
def test_wait_for_created_users_in_entra_completed(mock_reload: MagicMock, mock_graph: MagicMock) -> None:
    service = ImportService()
    service.config = {
        "licensing": {"cloud_user_timeout_seconds": 30, "cloud_user_poll_seconds": 0.01},
    }
    graph = MagicMock()
    mock_graph.return_value = graph
    graph.get_user_by_identity.side_effect = [None, {"id": "cloud-1"}]

    job = ImportJob(
        job_id="j1",
        created_at=datetime.now(UTC).isoformat(),
        dry_run=False,
        source_files=[],
        run_type="import",
        target_ou="",
    )
    job.rows = [
        {"status": "CREATED", "user_principal_name": "new.user@mvsu.edu", "mail": "new.user@mvsu.edu"},
    ]

    result = service.wait_for_created_users_in_entra(job)

    assert result["status"] == "completed"
    assert result["found"] == ["new.user@mvsu.edu"]


@patch.object(ImportService, "reload_config")
def test_assign_skipped_when_sync_not_completed(mock_reload: MagicMock) -> None:
    service = ImportService()
    service.config = {"licensing": {"enabled": True}}
    job = ImportJob(
        job_id="j1",
        created_at=datetime.now(UTC).isoformat(),
        dry_run=False,
        source_files=[],
        run_type="import",
        target_ou="",
    )
    job.rows = [{"status": "CREATED", "user_principal_name": "a@mvsu.edu"}]

    with patch.object(ImportService, "reload_config"), patch.object(
        ImportService, "_licensing_config", return_value={"enabled": True}
    ), patch.object(ImportService, "wait_for_created_users_in_entra") as mock_wait:
        result = service.assign_licenses_for_job(
            job,
            sync_wait={"status": "timeout"},
            require_sync_completed=True,
        )

    assert result["status"] == "failed"
    assert "sync did not complete" in result["message"].lower()
    mock_wait.assert_not_called()


def _import_job(*upns: str) -> ImportJob:
    job = ImportJob(
        job_id="j-license",
        created_at=datetime.now(UTC).isoformat(),
        dry_run=False,
        source_files=[],
        run_type="import",
        target_ou="",
    )
    job.rows = [
        {
            "status": "CREATED",
            "user_type": "staff",
            "user_principal_name": upn,
            "mail": upn,
        }
        for upn in upns
    ]
    return job


@patch.object(ImportService, "_graph_client")
@patch.object(ImportService, "wait_for_created_users_in_entra")
@patch.object(ImportService, "reload_config")
def test_assign_licenses_reports_why_nothing_was_licensed(
    mock_reload: MagicMock, mock_wait: MagicMock, mock_graph: MagicMock
) -> None:
    """The reason has to travel on the payload, not only inside `results`.

    A staff batch whose SKU does not resolve reached the UI as a bare
    "License assignment failed" — every row carried the reason and no screen
    read them.
    """
    service = ImportService()
    service.config = {"licensing": {"enabled": True, "staff": {"sku_name": "Office A1 Faculty"}}}
    mock_wait.return_value = {"status": "completed", "pending": [], "found": []}
    graph = MagicMock()
    mock_graph.return_value = graph
    graph.list_subscribed_skus.return_value = [
        {"skuId": "student-guid", "skuPartNumber": "STANDARDWOFFPACK_STUDENT"}
    ]

    result = service.assign_licenses_for_job(_import_job("jane.staff@mvsu.edu"))

    assert result["status"] == "failed"
    assert "not licensed" in result["message"]
    assert "Office A1 Faculty" in result["message"]


@patch.object(ImportService, "_graph_client")
@patch.object(ImportService, "wait_for_created_users_in_entra")
@patch.object(ImportService, "reload_config")
def test_assign_licenses_licenses_the_accounts_entra_can_see(
    mock_reload: MagicMock, mock_wait: MagicMock, mock_graph: MagicMock
) -> None:
    """One straggler used to cost the licence of everybody imported with them."""
    service = ImportService()
    service.config = {"licensing": {"enabled": True, "staff": {"sku_name": "Office A1 Faculty"}}}
    mock_wait.return_value = {
        "status": "timeout",
        "pending": ["late.staff@mvsu.edu"],
        "found": ["early.staff@mvsu.edu"],
        "message": "1 account(s) not found in Entra after 180s",
    }
    graph = MagicMock()
    mock_graph.return_value = graph
    graph.list_subscribed_skus.return_value = [
        {
            "skuId": "faculty-guid",
            "skuPartNumber": "STANDARDWOFFPACK_FACULTY",
            "prepaidUnits": {"enabled": 100},
            "consumedUnits": 0,
        }
    ]
    graph.wait_for_user_by_upn.return_value = {"id": "cloud-1", "usageLocation": "US"}
    graph.get_license_details.return_value = []

    job = _import_job("early.staff@mvsu.edu", "late.staff@mvsu.edu")
    result = service.assign_licenses_for_job(job)

    assert result["status"] == "partial"
    assert result["summary"] == {"ASSIGNED": 1, "ALREADY_ASSIGNED": 0, "FAILED": 1}
    # The absent one is never waited on again in this pass.
    graph.wait_for_user_by_upn.assert_called_once()
    assert job.rows[0]["license_status"] == "ASSIGNED"
    assert job.rows[1]["license_status"] == "FAILED"
