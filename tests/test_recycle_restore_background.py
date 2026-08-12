"""Background restore job for AD recycle bin."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.audit.logger import ImportJob
from app.main import app
from app.security.recycle_authz import apply_recycle_authz
from app.services.ad_recycle_service import AdRecycleService


@pytest.fixture()
def client():
    apply_recycle_authz()
    with TestClient(app) as test_client:
        yield test_client


def test_live_restore_returns_running_job_immediately(client: TestClient) -> None:
    job = ImportJob(
        job_id="test-job-id",
        created_at="2026-08-11T00:00:00Z",
        dry_run=False,
        run_type="ad_recycle_restore",
        target_ou="AD Recycle Bin",
    )
    job.summary = {"PROGRESS_STATUS": "running", "PROGRESS_DONE": 0, "PROGRESS_TOTAL": 1}

    with patch.object(AdRecycleService, "start_background_restore", return_value=job):
        response = client.post(
            "/api/ad/recycle-bin/restore",
            json={
                "accounts": [{"object_guid": "11111111-2222-3333-4444-555555555555"}],
                "dry_run": False,
            },
            headers={"X-Warden-Confirm": "RESTORE"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["job_id"] == "test-job-id"
    assert payload["summary"]["PROGRESS_STATUS"] == "running"
