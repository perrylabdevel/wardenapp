from __future__ import annotations

import gzip
import json
import uuid

from app.audit.logger import INDEX_FILENAME, AuditLogger


def _make_job(audit: AuditLogger, *, rows=None, created_at=None):
    job = audit.create_job(dry_run=False, source_files=[], run_type="ad_audit", target_ou="OU=x")
    job.rows = rows if rows is not None else [{"status": "STALE", "display_name": "A"}]
    job.summary = {"STALE": len(job.rows)}
    if created_at:
        job.created_at = created_at
    return job


def test_rows_stored_in_sidecar_not_json(tmp_path):
    audit = AuditLogger(tmp_path)
    job = _make_job(audit, rows=[{"status": "STALE"}, {"status": "DUPLICATE_MAIL"}])
    audit.save_job(job)

    meta = json.loads((tmp_path / f"{job.job_id}.json").read_text(encoding="utf-8"))
    assert not meta.get("rows")  # rows are not inlined anymore
    assert meta["row_count"] == 2
    assert meta["rows_external"] is True

    sidecar = tmp_path / f"{job.job_id}-rows.json.gz"
    assert sidecar.exists()
    with gzip.open(sidecar, "rt", encoding="utf-8") as handle:
        assert len(json.load(handle)) == 2


def test_load_job_rehydrates_rows(tmp_path):
    audit = AuditLogger(tmp_path)
    job = _make_job(audit, rows=[{"status": "STALE", "display_name": "Z"}])
    audit.save_job(job)

    loaded = audit.load_job(job.job_id)
    assert loaded is not None
    assert len(loaded.rows) == 1
    assert loaded.rows[0]["display_name"] == "Z"


def test_list_jobs_uses_index_and_sorts_newest_first(tmp_path):
    audit = AuditLogger(tmp_path)
    old = _make_job(audit, created_at="2026-01-01T00:00:00+00:00")
    audit.save_job(old)
    new = _make_job(audit, created_at="2026-02-01T00:00:00+00:00")
    audit.save_job(new)

    assert (tmp_path / INDEX_FILENAME).exists()
    jobs = audit.list_jobs()
    assert [j["job_id"] for j in jobs] == [new.job_id, old.job_id]
    assert jobs[0]["row_count"] == 1


def test_rebuild_index_from_legacy_inline_rows(tmp_path):
    job_id = str(uuid.uuid4())
    legacy = {
        "job_id": job_id,
        "created_at": "2026-01-01T00:00:00+00:00",
        "run_type": "ad_audit",
        "dry_run": False,
        "summary": {"STALE": 3},
        "rows": [{"status": "STALE"}] * 3,
        "issues": [],
    }
    (tmp_path / f"{job_id}.json").write_text(json.dumps(legacy), encoding="utf-8")

    audit = AuditLogger(tmp_path)
    jobs = audit.list_jobs()  # triggers a rebuild since no index exists
    assert len(jobs) == 1
    assert jobs[0]["job_id"] == job_id
    assert jobs[0]["row_count"] == 3


def test_retention_prunes_oldest(tmp_path):
    audit = AuditLogger(tmp_path, retention_max_jobs=2)
    ids = []
    for i in range(4):
        job = _make_job(audit, rows=[{"status": "STALE"}], created_at=f"2026-0{i + 1}-01T00:00:00+00:00")
        audit.save_job(job)
        ids.append(job.job_id)

    jobs = audit.list_jobs()
    assert len(jobs) == 2
    assert {j["job_id"] for j in jobs} == {ids[2], ids[3]}
    # The oldest job's files are gone.
    assert not (tmp_path / f"{ids[0]}.json").exists()
    assert not (tmp_path / f"{ids[0]}-rows.json.gz").exists()


def test_report_file_path_without_loading_job(tmp_path):
    audit = AuditLogger(tmp_path)
    job = _make_job(audit, rows=[{"status": "STALE"}])
    audit.save_job(job)
    assert audit.report_file_path(job.job_id, "results_csv") is not None
    assert audit.report_file_path(job.job_id, "summary_csv") is not None
    assert audit.report_file_path(job.job_id, "bogus") is None
