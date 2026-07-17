from __future__ import annotations

from app.audit.job_rows import filter_job_rows, query_job_rows, rows_to_csv, sort_job_rows


def test_filter_status_and_query() -> None:
    rows = [
        {"status": "DELETED", "display_name": "Jane Doe", "mail": "jane.doe@mvsu.edu"},
        {"status": "FAILED", "display_name": "John Smith", "mail": "john.smith@mvsu.edu"},
        {"category": "STALE", "display_name": "Sam", "mail": "sam@mvsu.edu"},
    ]
    assert len(filter_job_rows(rows, status="FAILED")) == 1
    assert len(filter_job_rows(rows, status="STALE")) == 1
    assert len(filter_job_rows(rows, q="jane")) == 1


def test_sort_and_page() -> None:
    rows = [
        {"mail": "c@mvsu.edu", "status": "A"},
        {"mail": "a@mvsu.edu", "status": "B"},
        {"mail": "b@mvsu.edu", "status": "C"},
    ]
    sorted_rows = sort_job_rows(rows, sort="mail", order="asc")
    assert [row["mail"] for row in sorted_rows] == ["a@mvsu.edu", "b@mvsu.edu", "c@mvsu.edu"]
    page = query_job_rows(sorted_rows, offset=1, limit=1)
    assert page["total"] == 3
    assert page["rows"][0]["mail"] == "b@mvsu.edu"


def test_rows_to_csv() -> None:
    csv_text = rows_to_csv(
        [{"status": "DELETED", "mail": "a@mvsu.edu", "flags": ["X", "Y"]}],
        columns=["status", "mail", "flags"],
    )
    assert "status,mail,flags" in csv_text
    assert "DELETED,a@mvsu.edu,X; Y" in csv_text
