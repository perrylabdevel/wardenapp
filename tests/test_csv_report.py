from pathlib import Path

from app.audit.csv_report import write_issues_csv, write_results_csv, write_summary_csv


def test_write_results_csv(tmp_path: Path) -> None:
    path = tmp_path / "results.csv"
    write_results_csv(
        path,
        [
            {
                "status": "READY",
                "student_id": "201247742",
                "given_name": "Lakeisha",
                "surname": "Hale",
                "flags": ["SAM_SUFFIXED"],
                "messages": ["example"],
            }
        ],
    )
    text = path.read_text(encoding="utf-8-sig")
    assert "student_id" in text
    assert "201247742" in text
    assert "SAM_SUFFIXED" in text


def test_write_summary_and_issues_csv(tmp_path: Path) -> None:
    summary_path = tmp_path / "summary.csv"
    issues_path = tmp_path / "issues.csv"
    write_summary_csv(
        summary_path,
        {
            "job_id": "abc",
            "created_at": "2026-01-01",
            "run_type": "preview",
            "dry_run": False,
            "source_files": ["fall.csv"],
            "summary": {"READY": 2, "FAILED": 1},
        },
    )
    write_issues_csv(
        issues_path,
        [{"code": "MISSING_ID", "message": "Row missing ID", "source_file": "fall.csv", "line_number": 5}],
    )
    assert "READY" in summary_path.read_text(encoding="utf-8-sig")
    assert "MISSING_ID" in issues_path.read_text(encoding="utf-8-sig")
