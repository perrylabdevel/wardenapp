from __future__ import annotations

import csv
import json

from app.audit.logger import AuditLogger
from app.audit.student_emails import student_email_entries


def test_student_email_entries_for_import_created_rows() -> None:
    rows = [
        {
            "status": "CREATED",
            "action": "CREATE",
            "user_type": "student",
            "extension_attribute3": "V00195785",
            "mail": "acummings1@students.mvsu.edu",
        },
        {
            "status": "SKIPPED",
            "action": "SKIP",
            "user_type": "student",
            "extension_attribute3": "V00111111",
            "mail": "skip.me@mvsu.edu",
        },
    ]
    assert student_email_entries(rows, run_type="import") == [
        ("V00195785", "acummings1@students.mvsu.edu"),
    ]


def test_student_email_entries_for_preview_ready_create_only() -> None:
    rows = [
        {
            "status": "READY",
            "action": "CREATE",
            "user_type": "student",
            "student_id": "202356889",
            "mail": "kcobb1@students.mvsu.edu",
        },
        {
            "status": "READY",
            "action": "SKIP",
            "user_type": "student",
            "student_id": "V00195785",
            "mail": "amara.cummings@mvsu.edu",
        },
        {"status": "DUPLICATE_ID", "extension_attribute3": "201247742", "mail": "old@mvsu.edu"},
    ]
    assert student_email_entries(rows, run_type="preview") == [
        ("202356889", "kcobb1@students.mvsu.edu"),
    ]


def test_student_email_entries_uses_upn_fallback() -> None:
    rows = [
        {
            "status": "UPDATED",
            "user_type": "student",
            "extension_attribute3": "201247742",
            "user_principal_name": "user@mvsu.edu",
        }
    ]
    assert student_email_entries(rows, run_type="user_edit") == [("201247742", "user@mvsu.edu")]


def test_student_email_entries_excludes_staff_and_unrecognized_dry_statuses() -> None:
    rows = [
        {
            "status": "CREATED",
            "user_type": "staff",
            "extension_attribute3": "S001",
            "mail": "staff@mvsu.edu",
        },
        {
            "status": "DRY_SKIP",
            "user_type": "student",
            "extension_attribute3": "V001",
            "mail": "skip@mvsu.edu",
        },
        {
            "status": "DRY_UNKNOWN",
            "user_type": "student",
            "extension_attribute3": "V002",
            "mail": "unknown@mvsu.edu",
        },
    ]

    assert student_email_entries(rows, run_type="import") == []


def test_student_email_entries_supports_rename_and_pilot_migration_shapes() -> None:
    rename_rows = [
        {
            "status": "RENAMED",
            "extension_attribute1": "Student",
            "extension_attribute3": "V001",
            "plan": {"mail": "renamed@mvsu.edu"},
        }
    ]
    migration_rows = [
        {
            "status": "MIGRATED",
            "extension_attribute3": "V002",
            "plan": {"new": {"mail": "pilot@students.mvsu.edu"}},
        }
    ]

    assert student_email_entries(rename_rows, run_type="user_rename") == [
        ("V001", "renamed@mvsu.edu")
    ]
    assert student_email_entries(migration_rows, run_type="user_pilot_migration") == [
        ("V002", "pilot@students.mvsu.edu")
    ]


def test_save_job_writes_student_emails_roster_csv(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=False, source_files=["fall.csv"], run_type="import", target_ou="OU=x")
    job.rows = [
        {
            "status": "CREATED",
            "action": "CREATE",
            "user_type": "student",
            "extension_attribute3": "V00195785",
            "mail": "acummings1@students.mvsu.edu",
            "phone_area_code1": "662",
            "phone_number1": "5551212",
            "finaid": "Y",
            "work1": "Student Worker",
        }
    ]
    job.summary = {"CREATED": 1}
    audit.save_job(job)

    roster_path = tmp_path / f"{job.job_id}-student-emails-roster.csv"
    assert roster_path.exists()
    with roster_path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    assert reader.fieldnames == ["STUDENT_NUMBER", "CAMPUS EMAIL"]
    assert rows == [
        {
            "STUDENT_NUMBER": "V00195785",
            "CAMPUS EMAIL": "acummings1@students.mvsu.edu",
        }
    ]

    meta = json.loads((tmp_path / f"{job.job_id}.json").read_text(encoding="utf-8"))
    assert meta["reports"]["student_emails_csv"] == f"{job.job_id}-student-emails-roster.csv"

    listed = audit.list_jobs(limit=1)[0]
    assert "student_emails_csv" in listed["report_urls"]


def test_ad_audit_job_does_not_write_student_emails_csv(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=False, source_files=[], run_type="ad_audit", target_ou="")
    job.rows = [{"status": "STALE", "extension_attribute3": "201247742", "mail": "old@mvsu.edu"}]
    job.summary = {"STALE": 1}
    audit.save_job(job)

    assert not (tmp_path / f"{job.job_id}-student-emails-roster.csv").exists()
    meta = json.loads((tmp_path / f"{job.job_id}.json").read_text(encoding="utf-8"))
    assert "student_emails_csv" not in meta.get("reports", {})


def test_student_emails_csv_removed_when_job_re_saved_without_entries(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=False, source_files=["fall.csv"], run_type="import", target_ou="OU=x")
    job.rows = [
        {
            "status": "CREATED",
            "action": "CREATE",
            "user_type": "student",
            "extension_attribute3": "V00195785",
            "mail": "acummings1@students.mvsu.edu",
        }
    ]
    audit.save_job(job)
    roster_path = tmp_path / f"{job.job_id}-student-emails-roster.csv"
    assert roster_path.exists()

    job.rows = [{"status": "SKIPPED", "action": "SKIP", "extension_attribute3": "V00195785", "mail": "x@mvsu.edu"}]
    audit.save_job(job)
    assert not roster_path.exists()
