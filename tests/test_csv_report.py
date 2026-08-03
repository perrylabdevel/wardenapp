import csv
from pathlib import Path

from app.audit.csv_report import (
    write_issues_csv,
    write_name_lookup_results_csv,
    write_results_csv,
    write_summary_csv,
)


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
                "phone_area_code1": "066",
                "phone_number1": "0123456",
                "finaid": "adelynkirkland13@example.com",
                "work1": "angela.martin@mvsu.edu",
            }
        ],
    )
    text = path.read_text(encoding="utf-8-sig")
    assert "student_id" in text
    assert "201247742" in text
    assert "SAM_SUFFIXED" in text
    with path.open(encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["PHONE_AREA_CODE1"] == "066"
    assert row["PHONE_NUMBER1"] == "0123456"
    assert row["FINAID"] == "adelynkirkland13@example.com"
    assert row["WORK1"] == "angela.martin@mvsu.edu"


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


def test_write_name_lookup_results_csv(tmp_path: Path) -> None:
    path = tmp_path / "results.csv"
    write_name_lookup_results_csv(
        path,
        [
            {
                "line_number": 3,
                "raw_line": "John Smith",
                "status": "AMBIGUOUS",
                "match_tier": "candidate_scan",
                "parse_flags": ["MULTI_ON_LINE"],
                "parse_confidence": "high",
                "given_name": "John",
                "surname": "Smith",
                "display_name": "John Smith",
                "candidate_count": 2,
                "candidates": [
                    {
                        "display_name": "John Smith",
                        "sam_account_name": "john.smith",
                        "mail": "john.smith@mvsu.edu",
                        "target_ou": "MVSU Students",
                    },
                    {
                        "display_name": "John A Smith",
                        "sam_account_name": "john.smith2",
                        "mail": "john.smith2@mvsu.edu",
                        "target_ou": "MVSU Employees",
                    },
                ],
                "details": "2 candidate accounts by first/last token",
            }
        ],
    )
    text = path.read_text(encoding="utf-8-sig")
    assert "match_tier" in text
    assert "AMBIGUOUS" in text
    assert "MULTI_ON_LINE" in text
    assert "john.smith2@mvsu.edu" in text


def test_result_export_records_the_planned_action(tmp_path) -> None:
    """A preview export exists to be reviewed, so it must say what would run."""
    from app.audit.csv_report import write_results_csv
    import csv as _csv

    out = tmp_path / "results.csv"
    write_results_csv(out, [{
        "status": "NEEDS_REVIEW",
        "action": "FILL",
        "suggested_action": "FILL",
        "student_id": "201745670",
        "messages": ["Account exists; empty in AD: display name"],
    }])
    row = next(iter(_csv.DictReader(out.open(encoding="utf-8-sig"))))
    assert row["action"] == "FILL"
    assert row["suggested_action"] == "FILL"
    assert "attributes_written" in row
