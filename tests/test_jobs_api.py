from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.audit.logger import AuditLogger


@pytest.fixture
def audit(tmp_path) -> AuditLogger:
    return AuditLogger(tmp_path)


@pytest.fixture
def client(monkeypatch, audit) -> TestClient:
    from app.api import routes

    monkeypatch.setattr(routes, "_get_audit", lambda: audit)
    test_app = FastAPI()
    test_app.include_router(routes.router)
    return TestClient(test_app)


def _save_job(
    audit: AuditLogger,
    *,
    run_type: str = "import",
    dry_run: bool = False,
    rows=None,
    created_at: str | None = None,
    summary: dict | None = None,
    source_files: list[str] | None = None,
):
    job = audit.create_job(
        dry_run=dry_run,
        source_files=source_files if source_files is not None else ["students.csv"],
        run_type=run_type,
        target_ou="OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
    )
    job.rows = rows if rows is not None else [
        {"status": "CREATED", "display_name": "Jane Doe", "mail": "jane.doe@mvsu.edu"},
    ]
    audit.summarize(job)
    if summary:
        job.summary.update(summary)
    if created_at:
        job.created_at = created_at
    audit.save_job(job)
    return job


# ---------- GET /api/jobs/stats ----------


def test_stats_counts_types_failed_running_and_recent(client, audit) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    _save_job(audit, run_type="import", created_at=old)
    _save_job(audit, run_type="cloud_remediate", rows=[{"status": "FAILED"}])
    running = _save_job(
        audit,
        run_type="cloud_remediate",
        summary={"PROGRESS_STATUS": "running", "PROGRESS_DONE": 1, "PROGRESS_TOTAL": 5},
    )

    data = client.get("/api/jobs/stats").json()
    assert data["total"] == 3
    assert data["by_type"] == {"import": 1, "cloud_remediate": 2}
    assert data["with_failed"] == 1
    assert data["running"] == [running.job_id]
    assert data["last_24h"] == 2
    assert data["last_7d"] == 2


def test_stats_empty_history(client) -> None:
    data = client.get("/api/jobs/stats").json()
    assert data["total"] == 0
    assert data["running"] == []
    assert data["last_7d"] == 0
