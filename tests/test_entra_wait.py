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
