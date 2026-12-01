"""Banner after a pilot migration: verified students only, and every answer recorded.

Mail to the new address only arrives once AD Connect has carried the aliases to
Exchange Online, so Banner (which sends to whatever GOREMAL holds) is only
offered students Verify has read as VERIFIED. Each Banner answer is stamped on
the migration row it was for, and the report counts what is still pending.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.audit.logger import AuditLogger
from app.services.student_pilot_migration_service import (
    migration_banner_candidates,
    stamp_banner_results,
)
from tests.pilot_graph_fakes import FakePilotGraph
from tests.test_pilot_license_guard import JOHN_A, JOHN_B, _migrator, _two_johns


def _migrated(tmp_path, *, verified=(0, 1), config=None):
    graph = FakePilotGraph()
    service = _migrator(tmp_path, _two_johns(), graph, config)
    job = service.migrate_batch([JOHN_A, JOHN_B], dry_run=False)
    for index in verified:
        row = job.rows[index]
        graph.cloud_upns[row["cloud_id"]] = row["user_principal_name"]
    return service, service.verify_job(job.job_id)


class FakeBanner:
    """Stands in for BannerEmailService: records what was posted, answers UPDATED."""

    posted: list[list[dict]] = []

    def __init__(self, audit: AuditLogger) -> None:
        self.audit = audit

    def backend(self) -> str:
        return "oracle"

    def update_student_emails(self, rows, *, dry_run=True):
        rows = list(rows)
        FakeBanner.posted.append(rows)
        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type="banner_email_update", target_ou="Banner")
        for row in rows:
            job.rows.append({**row, "status": "DRY_RUN" if dry_run else "UPDATED"})
        self.audit.save_job(job)
        return job


# ---------- which students are offered ----------


def test_only_verified_students_are_offered(tmp_path) -> None:
    _service, job = _migrated(tmp_path, verified=(1,))
    candidates, held = migration_banner_candidates(job)
    assert candidates == [{"student_id": "V002", "email_address": job.rows[1]["mail"]}]
    assert held["not_verified"] == 1
    assert "Verify again" in held["message"]


def test_a_posted_student_is_not_offered_again_and_the_report_counts_it(tmp_path) -> None:
    service, job = _migrated(tmp_path)
    banner_job = FakeBanner(service.audit).update_student_emails(
        [{"student_id": "V001", "email_address": job.rows[0]["mail"]}], dry_run=False
    )
    assert stamp_banner_results(job, banner_job) == 1
    assert job.rows[0]["banner_status"] == "UPDATED"
    assert job.summary["BANNER_POSTED"] == 1 and job.summary["BANNER_PENDING"] == 1
    candidates, held = migration_banner_candidates(job)
    assert [c["student_id"] for c in candidates] == ["V002"]
    assert held["already_posted"] == 1


# ---------- the routes ----------


@pytest.fixture
def api(tmp_path, monkeypatch):
    from app.api import banner_routes, routes

    service, job = _migrated(tmp_path, verified=(1,))
    monkeypatch.setattr(routes, "_get_audit", lambda: service.audit)
    FakeBanner.posted = []
    monkeypatch.setattr(banner_routes, "get_banner_email_service", lambda: FakeBanner(service.audit))
    test_app = FastAPI()
    test_app.include_router(routes.router)
    test_app.include_router(banner_routes.router)
    return TestClient(test_app), service, job


def test_the_jobs_report_is_offered_verified_rows_only(api) -> None:
    client, _service, job = api
    answer = client.get(f"/api/jobs/{job.job_id}/banner-candidates").json()
    assert [c["student_id"] for c in answer["candidates"]] == ["V002"]
    assert answer["held_back"]["not_verified"] == 1


def test_a_live_post_from_the_report_is_stamped_on_the_migration_job(api) -> None:
    client, service, job = api
    rows = [{"student_id": "V002", "email_address": job.rows[1]["mail"]}]
    rehearsal = client.post(
        "/api/banner/student-email/batch",
        json={"rows": rows, "dry_run": True, "source_job_id": job.job_id},
    )
    assert rehearsal.status_code == 200
    assert "banner_status" not in service.audit.load_job(job.job_id).rows[1], "a dry run stamped the report"

    live = client.post(
        "/api/banner/student-email/batch",
        json={"rows": rows, "dry_run": False, "source_job_id": job.job_id},
    )
    assert live.status_code == 200
    reloaded = service.audit.load_job(job.job_id)
    assert reloaded.rows[1]["banner_status"] == "UPDATED"
    assert reloaded.rows[1]["banner_job_id"] == live.json()["job_id"]
    assert reloaded.summary["BANNER_POSTED"] == 1
    assert reloaded.summary["BANNER_PENDING"] == 1  # the unverified one


# ---------- posting as part of Verify (opt-in) ----------


def _with_auto_post(monkeypatch, tmp_path):
    from app.services import banner_email_service
    from tests.test_pilot_migration_batch import _config

    config = _config()
    config["student_identity_pilot"]["banner_post_after_verify"] = True
    FakeBanner.posted = []
    audit = AuditLogger(tmp_path / "audit")
    monkeypatch.setattr(banner_email_service, "BannerEmailService", lambda: FakeBanner(audit))
    return config


def test_verify_posts_newly_verified_students_when_switched_on(tmp_path, monkeypatch) -> None:
    config = _with_auto_post(monkeypatch, tmp_path)
    graph = FakePilotGraph()
    service = _migrator(tmp_path, _two_johns(), graph, config)
    job = service.migrate_batch([JOHN_A, JOHN_B], dry_run=False)

    first = job.rows[0]
    graph.cloud_upns[first["cloud_id"]] = first["user_principal_name"]
    verified = service.verify_job(job.job_id)
    assert [r["student_id"] for r in FakeBanner.posted[0]] == ["V001"]
    assert verified.banner["status"] == "completed" and verified.banner["posted"] == 1
    assert verified.summary["BANNER_PENDING"] == 1

    second = job.rows[1]
    graph.cloud_upns[second["cloud_id"]] = second["user_principal_name"]
    again = service.verify_job(job.job_id)
    # Only the newly verified student — the first is already in Banner.
    assert [r["student_id"] for r in FakeBanner.posted[1]] == ["V002"]
    assert "BANNER_PENDING" not in again.summary and again.summary["BANNER_POSTED"] == 2


def test_verify_does_not_post_when_switched_off(tmp_path, monkeypatch) -> None:
    from app.services import banner_email_service

    FakeBanner.posted = []
    audit = AuditLogger(tmp_path / "audit")
    monkeypatch.setattr(banner_email_service, "BannerEmailService", lambda: FakeBanner(audit))
    _service, job = _migrated(tmp_path)
    assert FakeBanner.posted == []
    assert job.banner is None
    assert job.summary["BANNER_PENDING"] == 2


def test_verify_never_posts_without_the_write_permissions(tmp_path, monkeypatch) -> None:
    import app.security.identity as identity

    config = _with_auto_post(monkeypatch, tmp_path)

    class ReadOnlyOperator:
        def has(self, permission):
            return permission == "user.update"  # no write.execute

        def attribution(self):
            return {"user_principal_name": "observer@mvsu.edu"}

    monkeypatch.setattr(identity, "current_operator", lambda: ReadOnlyOperator())
    _service, job = _migrated(tmp_path, config=config)
    assert FakeBanner.posted == []
    assert job.banner["status"] == "skipped"
    assert "write.execute" in job.banner["reason"]
