"""Full AD Recycle Bin audit scan."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.security.recycle_authz import apply_recycle_authz
from app.services.ad_recycle_service import AdRecycleService


@pytest.fixture()
def client():
    apply_recycle_authz()
    with TestClient(app) as test_client:
        yield test_client


def test_run_recycle_audit_uses_cached_scan() -> None:
    when = datetime.now(timezone.utc)
    raw_rows = [
        {
            "distinguishedName": "CN=Del\\0ADEL:User,CN=Deleted Objects,DC=mvsu,DC=edu",
            "object_guid": "11111111-2222-3333-4444-555555555555",
            "sAMAccountName": "user.del",
            "userPrincipalName": "user@mvsu.edu",
            "mail": "user@mvsu.edu",
            "extensionAttribute3": "201200001",
            "givenName": "Test",
            "sn": "User",
            "displayName": "Test User",
            "whenChanged": when,
            "lastKnownParent": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        }
    ]

    service = AdRecycleService()
    service.reload_config()

    with (
        patch.object(service, "_scan_deleted_cached", return_value=raw_rows) as scan,
        patch("app.audit.logger.AuditLogger.save_job"),
    ):
        job = service.run_recycle_audit(refresh=False)

    scan.assert_called_once()
    assert job.run_type == "ad_recycle_audit"
    assert job.summary["AD_DELETED"] == 1
    assert job.summary["USERS_SCANNED"] == 1
    assert job.rows[0]["category"] == "AD_DELETED"
    assert job.rows[0]["object_guid"] == "11111111-2222-3333-4444-555555555555"
    assert job.rows[0]["display_name"] == "Test User"
    assert job.rows[0]["extension_attribute3"] == "201200001"
    assert job.rows[0]["sam_account_name"] == "user.del"
    assert job.rows[0]["mail"] == "user@mvsu.edu"
    assert job.rows[0]["last_known_parent"].startswith("OU=process")


def test_run_recycle_audit_refresh_bypasses_cache_ttl() -> None:
    service = AdRecycleService()
    service.reload_config()

    with (
        patch.object(service, "_scan_deleted_cached", return_value=[]) as scan,
        patch("app.audit.logger.AuditLogger.save_job"),
    ):
        service.run_recycle_audit(refresh=True)

    ttl = scan.call_args[0][0]
    assert ttl == 0


def test_recycle_audit_route_returns_job(client: TestClient) -> None:
    from app.audit.logger import ImportJob

    job = ImportJob(
        job_id="audit-job-id",
        created_at="2026-08-11T00:00:00Z",
        dry_run=False,
        run_type="ad_recycle_audit",
        target_ou="AD Recycle Bin",
    )
    job.summary = {"AD_DELETED": 2, "USERS_SCANNED": 2}

    with patch.object(AdRecycleService, "run_recycle_audit", return_value=job):
        response = client.post("/api/ad/audit/recycle-bin")

    assert response.status_code == 200
    payload = response.json()
    assert payload["run_type"] == "ad_recycle_audit"
    assert payload["summary"]["AD_DELETED"] == 2
