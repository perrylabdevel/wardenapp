from __future__ import annotations

import json
from pathlib import Path

from app.audit.logger import AuditLogger


def test_list_jobs_returns_newest_first(tmp_path: Path) -> None:
    audit = AuditLogger(tmp_path)

    older = {
        "job_id": "11111111-1111-1111-1111-111111111111",
        "created_at": "2026-06-24T10:00:00+00:00",
        "run_type": "preview",
        "dry_run": True,
        "source_files": ["old.csv"],
        "summary": {"READY": 2},
        "rows": [{}, {}],
        "issues": [],
    }
    newer = {
        "job_id": "22222222-2222-2222-2222-222222222222",
        "created_at": "2026-06-24T12:00:00+00:00",
        "run_type": "import",
        "dry_run": False,
        "source_files": ["new.csv"],
        "summary": {"CREATED": 4},
        "rows": [{}, {}, {}, {}],
        "issues": [],
    }

    (tmp_path / f"{older['job_id']}.json").write_text(json.dumps(older), encoding="utf-8")
    import os
    import time
    time.sleep(0.05)
    (tmp_path / f"{newer['job_id']}.json").write_text(json.dumps(newer), encoding="utf-8")
    os.utime(tmp_path / f"{newer['job_id']}.json", None)

    jobs = audit.list_jobs(limit=10)
    assert len(jobs) == 2
    assert jobs[0]["job_id"] == newer["job_id"]
    assert jobs[0]["row_count"] == 4
    assert jobs[1]["job_id"] == older["job_id"]
    assert jobs[0]["report_urls"]["results_csv"].endswith("/report/results")
