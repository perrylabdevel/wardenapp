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


# ---------- GET /api/jobs/export (job index CSV) ----------


def test_jobs_index_export_all(client, audit) -> None:
    _save_job(audit, run_type="import")
    _save_job(audit, run_type="cloud_audit", dry_run=True, rows=[{"category": "STALE"}])

    response = client.get("/api/jobs/export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "jobs-index.csv" in response.headers["content-disposition"]
    lines = [line for line in response.text.splitlines() if line.strip()]
    assert lines[0].startswith("job_id,created_at,run_type,mode")
    assert len(lines) == 3


def test_jobs_index_export_filters_match_list_semantics(client, audit) -> None:
    live = _save_job(audit, run_type="import", dry_run=False)
    _save_job(audit, run_type="cloud_audit", dry_run=True, rows=[{"category": "STALE"}])

    by_type = client.get("/api/jobs/export", params={"run_type": "import"}).text
    assert live.job_id in by_type
    assert by_type.count("\n") == 2  # header + 1 job

    by_mode = client.get("/api/jobs/export", params={"mode": "dry"}).text
    assert live.job_id not in by_mode

    by_query = client.get("/api/jobs/export", params={"q": "students.csv"}).text
    assert live.job_id in by_query
    no_match = client.get("/api/jobs/export", params={"q": "zzz-no-such"}).text
    assert no_match.count("\n") == 1  # header only


def test_jobs_list_filters_and_pages_server_side(client, audit) -> None:
    imports = [_save_job(audit, run_type="import", dry_run=False) for _ in range(3)]
    preview = _save_job(audit, run_type="preview", dry_run=True)
    sync = _save_job(audit, run_type="adsync", dry_run=False)

    page = client.get(
        "/api/jobs", params={"limit": 2, "exclude_run_types": "preview,adsync"}
    ).json()
    assert page["total"] == 5
    assert page["matched"] == 3
    assert page["count"] == 2
    rest = client.get(
        "/api/jobs", params={"limit": 2, "offset": 2, "exclude_run_types": "preview,adsync"}
    ).json()
    paged = {item["job_id"] for item in page["jobs"] + rest["jobs"]}
    assert paged == {job.job_id for job in imports}

    # An explicit type wins over the hide-this-type checkbox.
    previews = client.get(
        "/api/jobs", params={"run_type": "preview", "exclude_run_types": "preview,adsync"}
    ).json()
    assert [item["job_id"] for item in previews["jobs"]] == [preview.job_id]

    dry = client.get("/api/jobs", params={"mode": "dry"}).json()
    assert dry["matched"] == 1
    live = client.get("/api/jobs", params={"mode": "live", "q": sync.job_id}).json()
    assert [item["job_id"] for item in live["jobs"]] == [sync.job_id]


def test_jobs_list_etag_varies_with_filters(client, audit) -> None:
    _save_job(audit, run_type="import")
    first = client.get("/api/jobs", params={"run_type": "import"})
    second = client.get("/api/jobs", params={"run_type": "cloud_audit"})
    assert first.headers["etag"] != second.headers["etag"]
    cached = client.get(
        "/api/jobs", params={"run_type": "import"}, headers={"If-None-Match": first.headers["etag"]}
    )
    assert cached.status_code == 304


# ---------- DELETE /api/jobs/{job_id} ----------


def test_delete_job_removes_files_and_index_entry(client, audit, tmp_path) -> None:
    job = _save_job(audit)
    keep = _save_job(audit, run_type="cloud_audit", rows=[{"category": "STALE"}])
    assert (tmp_path / f"{job.job_id}.json").exists()
    assert (tmp_path / f"{job.job_id}-rows.json.gz").exists()
    assert (tmp_path / f"{job.job_id}-results.csv").exists()

    response = client.delete(f"/api/jobs/{job.job_id}")
    assert response.status_code == 200
    assert response.json() == {"job_id": job.job_id, "deleted": True}
    for suffix in (".json", "-rows.json.gz", "-results.csv", "-summary.csv"):
        assert not (tmp_path / f"{job.job_id}{suffix}").exists()

    remaining = client.get("/api/jobs").json()
    assert [item["job_id"] for item in remaining["jobs"]] == [keep.job_id]


def test_delete_unknown_job_returns_404(client) -> None:
    response = client.delete("/api/jobs/no-such-job")
    assert response.status_code == 404


def test_delete_running_job_returns_409(client, audit, tmp_path) -> None:
    job = _save_job(audit, summary={"PROGRESS_STATUS": "running"})
    response = client.delete(f"/api/jobs/{job.job_id}")
    assert response.status_code == 409
    assert (tmp_path / f"{job.job_id}.json").exists()


def test_delete_job_rejects_path_traversal(audit, tmp_path) -> None:
    decoy = tmp_path.parent / "outside.json"
    decoy.write_text("{}", encoding="utf-8")
    assert audit.delete_job("../outside") is False
    assert audit.delete_job("..\\outside") is False
    assert audit.delete_job("") is False
    assert decoy.exists()


def test_pdf_artifact_and_zip_downloads_use_typed_secure_routes(client, audit) -> None:
    job = audit.create_job(dry_run=False, source_files=["students.csv"], run_type="import")
    artifact_id = "a" * 32
    artifact_dir = audit.artifact_dir(job.job_id)
    artifact_dir.mkdir()
    audit.artifact_path(job.job_id, artifact_id).write_bytes(b"%PDF-1.7\nmock")
    audit.student_sso_zip_path(job.job_id).write_bytes(b"PK\x03\x04mock")
    job.rows = [{"status": "CREATED", "user_type": "student"}]
    job.artifacts = [
        {
            "artifact_id": artifact_id,
            "kind": "student_sso_pdf",
            "student_id": "V001",
            "display_name": "Jane Doe",
            "media_type": "application/pdf",
            "size": 14,
            "download_filename": "MVSU-SSO-V001.pdf",
        }
    ]
    audit.summarize(job)
    audit.save_job(job)

    detail = client.get(f"/api/jobs/{job.job_id}").json()
    assert detail["report_details"]["student_sso_zip"]["media_type"] == "application/zip"
    assert detail["artifacts"][0]["artifact_id"] == artifact_id

    pdf = client.get(f"/api/jobs/{job.job_id}/artifacts/{artifact_id}")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["cache-control"] == "no-store"
    assert "MVSU-SSO-V001.pdf" in pdf.headers["content-disposition"]

    archive = client.get(f"/api/jobs/{job.job_id}/report/student_sso_zip")
    assert archive.status_code == 200
    assert archive.headers["content-type"] == "application/zip"
    assert archive.headers["cache-control"] == "no-store"

    assert client.get(f"/api/jobs/{job.job_id}/artifacts/no-such").status_code == 404
    assert client.get(f"/api/jobs/{job.job_id}/artifacts/..%5Coutside").status_code == 404


def test_delete_job_removes_student_sso_artifacts(client, audit) -> None:
    job = _save_job(audit)
    artifact_dir = audit.artifact_dir(job.job_id)
    artifact_dir.mkdir()
    (artifact_dir / "artifact.pdf").write_bytes(b"%PDF")
    audit.student_sso_zip_path(job.job_id).write_bytes(b"PK")

    response = client.delete(f"/api/jobs/{job.job_id}")

    assert response.status_code == 200
    assert not artifact_dir.exists()
    assert not audit.student_sso_zip_path(job.job_id).exists()


# ---------- POST /api/jobs/{job_id}/adsync ----------


def test_recording_a_sync_outcome_lands_on_the_import_job(client, audit) -> None:
    """A staged import drives the sync from the browser, so the server never saw it.

    `job.adsync` was null on every staged import, successful or not — which
    makes "did AD Connect run for this batch?" unanswerable from the report a
    week later, and that is exactly when it gets asked.
    """
    job = _save_job(audit)

    response = client.post(
        f"/api/jobs/{job.job_id}/adsync",
        json={
            "status": "started",
            "policy_type": "Delta",
            "target_host": "MVSU-AZURE.mvsu.edu",
            "message": "Started Delta sync cycle.",
            "attempts": 2,
            "total_waited_seconds": 74.5,
            "wait_status": "completed",
            "wait_message": "AD Connect sync cycle finished",
            "last_successful_sync": "2026-08-13T16:04:11Z",
        },
    )

    assert response.status_code == 200
    stored = audit.load_job(job.job_id)
    assert stored.adsync["status"] == "started"
    assert stored.adsync["attempts"] == 2
    assert stored.adsync["target_host"] == "MVSU-AZURE.mvsu.edu"
    # The wait is nested the way the server-side path writes it, so a report
    # reads one shape whichever half of the app ran the sync.
    assert stored.adsync["wait"]["status"] == "completed"
    assert stored.adsync["wait"]["last_successful_sync"] == "2026-08-13T16:04:11Z"
    # And it says where it came from, because a client-supplied field in a job
    # report should not be indistinguishable from one the server observed.
    assert stored.adsync["recorded_by"] == "client"


def test_a_failed_sync_is_recorded_too(client, audit) -> None:
    """The null case this fixes is a *failed* sync leaving no trace at all."""
    job = _save_job(audit)

    response = client.post(
        f"/api/jobs/{job.job_id}/adsync",
        json={
            "status": "failed",
            "message": "WinRM could not connect to MVSU-AZURE: 0x80090324",
            "wait_status": "",
        },
    )

    assert response.status_code == 200
    stored = audit.load_job(job.job_id)
    assert stored.adsync["status"] == "failed"
    assert "0x80090324" in stored.adsync["message"]


def test_a_dry_run_has_no_sync_outcome_to_record(client, audit) -> None:
    job = _save_job(audit, dry_run=True)
    response = client.post(f"/api/jobs/{job.job_id}/adsync", json={"status": "started"})
    assert response.status_code == 400


def test_only_import_jobs_carry_a_sync_outcome(client, audit) -> None:
    job = _save_job(audit, run_type="ad_audit")
    response = client.post(f"/api/jobs/{job.job_id}/adsync", json={"status": "started"})
    assert response.status_code == 400


def test_recording_a_sync_outcome_on_a_missing_job_is_404(client) -> None:
    response = client.post("/api/jobs/does-not-exist/adsync", json={"status": "started"})
    assert response.status_code == 404


# ---------- GET /api/jobs/{job_id}/banner-candidates ----------


def _student(status, number, mail, **extra):
    return {
        "status": status,
        "user_type": "student",
        "extension_attribute3": number,
        "mail": mail,
        **extra,
    }


def test_banner_candidates_are_not_limited_to_created_rows(client, audit) -> None:
    # The bug this endpoint replaced: a live import reports UPDATED and LINKED
    # rows beside its CREATED ones, and refusing those reads to an operator as
    # "Warden will not post accounts it just touched".
    job = _save_job(
        audit,
        run_type="import",
        rows=[
            _student("CREATED", "200293426", "celeste.brown@mvsu.edu"),
            _student("UPDATED", "200293427", "sam.green@mvsu.edu"),
            _student("LINKED", "200293428", "pat.doe@mvsu.edu"),
            _student("FAILED", "200293429", "no.one@mvsu.edu"),
        ],
    )

    data = client.get(f"/api/jobs/{job.job_id}/banner-candidates").json()

    assert data["eligible"] is True
    ids = [row["student_id"] for row in data["candidates"]]
    assert ids == ["200293426", "200293427", "200293428"]


def test_banner_candidates_come_from_a_rename_too(client, audit) -> None:
    # A rename changes the address Banner needs; the account was created long
    # before, so restricting this to imports would leave it unreachable.
    job = _save_job(
        audit,
        run_type="user_rename",
        rows=[_student("RENAMED", "200293426", "celeste.washington@mvsu.edu")],
    )

    data = client.get(f"/api/jobs/{job.job_id}/banner-candidates").json()

    assert data["eligible"] is True
    assert data["candidates"] == [
        {"student_id": "200293426", "email_address": "celeste.washington@mvsu.edu"}
    ]


def test_a_dry_run_offers_no_candidates(client, audit) -> None:
    job = _save_job(
        audit,
        run_type="import",
        dry_run=True,
        rows=[_student("DRY_CREATE", "200293426", "celeste.brown@mvsu.edu")],
    )

    data = client.get(f"/api/jobs/{job.job_id}/banner-candidates").json()

    assert data["eligible"] is False
    assert data["candidates"] == []


def test_a_run_type_that_sets_no_identity_offers_none(client, audit) -> None:
    job = _save_job(
        audit,
        run_type="ad_audit",
        rows=[_student("CREATED", "200293426", "celeste.brown@mvsu.edu")],
    )

    data = client.get(f"/api/jobs/{job.job_id}/banner-candidates").json()

    assert data["eligible"] is False


def test_a_missing_job_is_a_404(client) -> None:
    assert client.get("/api/jobs/does-not-exist/banner-candidates").status_code == 404
