from __future__ import annotations

from unittest.mock import patch

from app.audit.logger import AuditLogger
from app.services.import_service import ImportService


@patch.object(ImportService, "reload_config")
def test_log_adsync_job_completed(mock_reload, tmp_path) -> None:
    service = ImportService()
    service.audit = AuditLogger(tmp_path)

    result = {
        "status": "started",
        "policy_type": "initial",
        "execution": "winrm",
        "target_host": "MVSU-AZURE",
        "message": "Started Initial sync cycle on MVSU-AZURE.",
        "wait": {"status": "completed", "waited_seconds": 42, "progress": "sync cycle finished"},
    }
    job = service.log_adsync_job(result)

    assert job.run_type == "adsync"
    assert job.summary == {"COMPLETED": 1}
    assert job.rows[0]["policy_type"] == "initial"
    assert job.rows[0]["waited_seconds"] == 42
    assert job.adsync == result

    meta = service.audit.load_job_meta(job.job_id)
    assert meta["run_type"] == "adsync"
    assert meta["summary"]["COMPLETED"] == 1


@patch.object(ImportService, "reload_config")
def test_log_adsync_job_started_without_wait(mock_reload, tmp_path) -> None:
    service = ImportService()
    service.audit = AuditLogger(tmp_path)

    result = {
        "status": "started",
        "policy_type": "delta",
        "execution": "winrm",
        "target_host": "MVSU-AZURE",
        "message": "Started Delta sync cycle on MVSU-AZURE.",
    }
    job = service.log_adsync_job(result)

    assert job.summary == {"STARTED": 1}
    assert job.rows[0]["status"] == "STARTED"


@patch.object(ImportService, "reload_config")
def test_log_adsync_job_timeout(mock_reload, tmp_path) -> None:
    service = ImportService()
    service.audit = AuditLogger(tmp_path)

    result = {
        "status": "started",
        "policy_type": "initial",
        "wait": {"status": "timeout", "waited_seconds": 600, "message": "Timed out"},
    }
    job = service.log_adsync_job(result)

    assert job.summary == {"TIMEOUT": 1}
    assert job.rows[0]["wait_status"] == "TIMEOUT"
