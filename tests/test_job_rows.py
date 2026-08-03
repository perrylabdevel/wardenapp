from __future__ import annotations

from app.audit.job_rows import (
    filter_job_index,
    filter_job_rows,
    job_index_to_csv,
    query_job_rows,
    rows_to_csv,
    sort_job_rows,
)


def test_filter_status_and_query() -> None:
    rows = [
        {"status": "DELETED", "display_name": "Jane Doe", "mail": "jane.doe@mvsu.edu"},
        {"status": "FAILED", "display_name": "John Smith", "mail": "john.smith@mvsu.edu"},
        {"category": "STALE", "display_name": "Sam", "mail": "sam@mvsu.edu"},
    ]
    assert len(filter_job_rows(rows, status="FAILED")) == 1
    assert len(filter_job_rows(rows, status="STALE")) == 1
    assert len(filter_job_rows(rows, q="jane")) == 1


def test_filter_by_named_field_is_exact() -> None:
    """`field:VALUE` matches that one key, and does not settle for a substring.

    This is what the Jobs summary badge for "3 LICENSE ASSIGNED" clicks
    through to. A bare `status=ASSIGNED` looks at the wrong key entirely, and
    `q=ASSIGNED` would sweep in ALREADY_ASSIGNED as a substring — so the count
    on the badge and the number of rows it opens would disagree.
    """
    rows = [
        {"status": "CREATED", "license_status": "ASSIGNED", "mail": "a@mvsu.edu"},
        {"status": "CREATED", "license_status": "ALREADY_ASSIGNED", "mail": "b@mvsu.edu"},
        {"status": "CREATED", "license_status": "FAILED", "mail": "c@mvsu.edu"},
        {"status": "CREATED", "mail": "d@mvsu.edu"},
    ]
    assert [row["mail"] for row in filter_job_rows(rows, status="license_status:ASSIGNED")] == [
        "a@mvsu.edu"
    ]
    assert len(filter_job_rows(rows, status="license_status:ALREADY_ASSIGNED")) == 1
    # The licence pass failing is not the import row failing.
    assert len(filter_job_rows(rows, status="license_status:FAILED")) == 1
    assert len(filter_job_rows(rows, status="FAILED")) == 0
    # A key no row carries filters to nothing rather than to everything.
    assert filter_job_rows(rows, status="license_status:NOPE") == []
    assert len(filter_job_rows(rows, status="CREATED")) == 4


def test_licence_outcome_is_searchable() -> None:
    rows = [
        {"status": "CREATED", "license_status": "ALREADY_ASSIGNED", "mail": "a@mvsu.edu"},
        {"status": "CREATED", "license_status": "ASSIGNED", "mail": "b@mvsu.edu"},
    ]
    assert len(filter_job_rows(rows, q="already_assigned")) == 1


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


def _index_items() -> list[dict]:
    return [
        {
            "job_id": "aaa",
            "created_at": "2026-07-01T00:00:00+00:00",
            "run_type": "import",
            "dry_run": False,
            "row_count": 2,
            "issue_count": 0,
            "source_files": ["students.csv"],
            "target_ou": "OU=process",
            "summary": {"CREATED": 2, "PROGRESS_STATUS": "completed"},
        },
        {
            "job_id": "bbb",
            "created_at": "2026-07-02T00:00:00+00:00",
            "run_type": "cloud_audit",
            "dry_run": True,
            "row_count": 5,
            "issue_count": 1,
            "source_files": [],
            "target_ou": "",
            "summary": {"STALE": 5},
        },
    ]


def test_filter_job_index_by_type_mode_and_query() -> None:
    items = _index_items()
    assert [item["job_id"] for item in filter_job_index(items, run_type="import")] == ["aaa"]
    assert [item["job_id"] for item in filter_job_index(items, mode="dry")] == ["bbb"]
    assert [item["job_id"] for item in filter_job_index(items, mode="live")] == ["aaa"]
    assert [item["job_id"] for item in filter_job_index(items, q="students.csv")] == ["aaa"]
    assert [item["job_id"] for item in filter_job_index(items, q="stale")] == ["bbb"]
    assert filter_job_index(items, q="no-such-thing") == []


def test_job_index_to_csv_compact_summary_skips_progress_keys() -> None:
    csv_text = job_index_to_csv(_index_items())
    lines = csv_text.splitlines()
    assert lines[0] == (
        "job_id,created_at,run_type,mode,row_count,issue_count,source_files,target_ou,"
        "summary,operator,correlation_id"
    )
    assert "aaa,2026-07-01T00:00:00+00:00,import,live,2,0,students.csv,OU=process,2 CREATED" in csv_text
    assert "PROGRESS_STATUS" not in csv_text
    assert "bbb" in lines[2]
    assert ",dry-run," in lines[2]
