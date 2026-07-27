#!/usr/bin/env python3
"""Run preview + live import in a loop until all rows succeed."""

from __future__ import annotations

import io
import sys
import time
from pathlib import Path

from app.services.import_service import ImportService, dicts_to_planned_users
from app.transform.source_parser import parse_source_csv
from app.transform.planner import RowStatus, SuffixStrategy

CSV_PATH = Path(r"C:\Users\admin\Desktop\fall_2026_students.csv")
MAX_ATTEMPTS = 5
SLEEP_SECONDS = 2


def run_once(service: ImportService) -> dict:
    with CSV_PATH.open("rb") as handle:
        rows, issues = parse_source_csv(handle, CSV_PATH.name)
    if issues:
        print("Parse issues:", issues)

    planned, dedupe_issues = service.preview_rows(
        rows,
        user_type="student",
        suffix_strategy=SuffixStrategy.NUMERIC,
    )
    if dedupe_issues:
        print("Dedupe issues:", dedupe_issues)

    skip_statuses = {
        RowStatus.DUPLICATE_ID.value,
        RowStatus.DUPLICATE_MAIL.value,
        RowStatus.FAILED.value,
    }
    ready = [row for row in planned if row["status"] not in skip_statuses]
    job = service.execute_import(
        dicts_to_planned_users(ready),
        source_files=[CSV_PATH.name],
        dry_run=False,
    )
    return {
        "summary": job.summary,
        "rows": job.rows,
        "job_id": job.job_id,
        "reports": job.report_paths(),
    }


def main() -> int:
    if not CSV_PATH.exists():
        print(f"CSV not found: {CSV_PATH}", file=sys.stderr)
        return 1

    service = ImportService()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        print(f"Attempt {attempt}/{MAX_ATTEMPTS}...")
        result = run_once(service)
        summary = result["summary"]
        failed = summary.get(RowStatus.FAILED.value, 0)
        created = summary.get(RowStatus.CREATED.value, 0)
        duplicate = summary.get(RowStatus.DUPLICATE_ID.value, 0)
        print(f"  summary={summary} job_id={result['job_id']}")
    if result.get("reports"):
        print(f"  reports={result['reports']}")

        if failed:
            for row in result["rows"]:
                if row.get("status") == RowStatus.FAILED.value:
                    print(f"  FAILED {row.get('student_id')}: {row.get('messages')}")

        if failed == 0 and created + duplicate == len(result["rows"]):
            print("Import complete.")
            return 0

        if attempt < MAX_ATTEMPTS:
            time.sleep(SLEEP_SECONDS)

    print("Import still failing after retries.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
