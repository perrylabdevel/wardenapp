from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

RESULT_COLUMNS = [
    "timestamp",
    "status",
    # The whole point of exporting a preview is deciding what to run, so the
    # export has to say what would run. Without these the reviewer can infer the
    # plan only by re-reading the messages column.
    "action",
    "suggested_action",
    "attributes_written",
    "student_id",
    "given_name",
    "surname",
    "display_name",
    "sam_account_name",
    "user_principal_name",
    "mail",
    "extension_attribute1",
    "extension_attribute3",
    "extension_attribute9",
    "usage_location",
    "target_ou",
    "ms_np_allow_dialin",
    "distinguished_name",
    "flags",
    "messages",
    "source_file",
    "line_number",
    "PHONE_AREA_CODE1",
    "PHONE_NUMBER1",
    "FINAID",
    "WORK1",
    "notification_status",
    "notification_address",
]

ISSUE_COLUMNS = [
    "timestamp",
    "code",
    "student_id",
    "source_file",
    "line_number",
    "message",
]

STUDENT_EMAIL_COLUMNS = [
    "STUDENT_NUMBER",
    "CAMPUS EMAIL",
]

SUMMARY_COLUMNS = [
    "job_id",
    "created_at",
    "run_type",
    "dry_run",
    "source_files",
    "status",
    "count",
]

AD_AUDIT_COLUMNS = [
    "status",
    "action",
    "category",
    "duplicate_key",
    "duplicate_count",
    "extension_attribute3",
    "display_name",
    "sam_account_name",
    "mail",
    "user_principal_name",
    "target_ou",
    "distinguished_name",
    "enabled",
    "when_created",
    "days_since_created",
    "last_logon",
    "days_since_logon",
    "cloud_last_sign_in",
    "days_since_cloud_sign_in",
    "cloud_id",
    "cloud_only",
    "on_premises_sync_enabled",
    "details",
]


#: Sync findings, exported as what they are.
#:
#: The audit shape would drop the three fields the report exists for — why the
#: sync is failing, which repairs clear it, and the manual steps for the ones
#: Warden will not run — leaving a CSV of category names that answers nothing
#: away from the screen it came from.
SYNC_HEALTH_COLUMNS = [
    "status",
    "severity",
    "scope",
    "object_type",
    "category",
    "details",
    "reason",
    "heal_actions",
    "recommended_action",
    "manual_steps",
    "connector",
    "schema_attribute",
    "pending_exports",
    "run_profile",
    "run_result",
    "occurred_at",
    "display_name",
    "user_principal_name",
    "mail",
    "distinguished_name",
    "cloud_id",
    "property_causing_error",
    "conflicting_value",
    "error_category",
    "target_host",
    "action",
    "messages",
]


#: A licence report answers "who got what, and why not" - so it carries the
#: roster's line number and both names, which is how a mismatch is spotted after
#: the fact.
LICENSE_ROSTER_COLUMNS = [
    "line_number",
    "status",
    "license_status",
    "extension_attribute3",
    "display_name",
    "ad_display_name",
    "name_mismatch",
    "roster_type",
    "sam_account_name",
    "user_principal_name",
    "mail",
    "distinguished_name",
    "cloud_id",
    "usage_location",
    "license_name",
    "sku_id",
    "current_licenses",
    "group_assigned_licenses",
    "details",
]


#: A pilot migration report answers: who, from what to what, did the licence
#: come along, and has Entra caught up. It used to be written in the import
#: layout, which has none of those columns — the old address, the licence
#: summary and the Verify result were on screen and missing from the file.
PILOT_MIGRATION_COLUMNS = [
    "status",
    "display_name",
    "extension_attribute3",
    "previous_mail",
    "mail",
    "previous_sam_account_name",
    "sam_account_name",
    "user_principal_name",
    "license_summary",
    "license_note",
    "verify_status",
    "verify_details",
    "verified_at",
    "alias_status",
    "alias_add",
    "alias_fix_job_id",
    "banner_status",
    "banner_job_id",
    "noticed_in_job",
    "details",
    "distinguished_name",
    "timestamp",
]

NAME_LOOKUP_COLUMNS = [
    "line_number",
    "raw_line",
    "status",
    "match_tier",
    "parse_flags",
    "parse_confidence",
    "given_name",
    "surname",
    "display_name",
    "ad_display_name",
    "extension_attribute3",
    "sam_account_name",
    "mail",
    "user_principal_name",
    "target_ou",
    "enabled",
    "distinguished_name",
    "candidate_count",
    "candidates",
    "details",
]


def _join_list(value: Any) -> str:
    if not value:
        return ""
    if isinstance(value, list):
        return "; ".join(str(item) for item in value)
    return str(value)


def _row_to_csv_dict(row: dict[str, Any]) -> dict[str, str]:
    return {
        "timestamp": str(row.get("timestamp", "")),
        "status": str(row.get("status", "")),
        "action": str(row.get("action", "")),
        "suggested_action": str(row.get("suggested_action", "")),
        "attributes_written": str(row.get("attributes_written", "")),
        "student_id": str(row.get("student_id", "")),
        "given_name": str(row.get("given_name", "")),
        "surname": str(row.get("surname", "")),
        "display_name": str(row.get("display_name", "")),
        "sam_account_name": str(row.get("sam_account_name", "")),
        "user_principal_name": str(row.get("user_principal_name", "")),
        "mail": str(row.get("mail", "")),
        "extension_attribute1": str(row.get("extension_attribute1", "")),
        "extension_attribute3": str(row.get("extension_attribute3", "")),
        "extension_attribute9": str(row.get("extension_attribute9", "")),
        "usage_location": str(row.get("usage_location", "")),
        "target_ou": str(row.get("target_ou", "")),
        "ms_np_allow_dialin": str(row.get("ms_np_allow_dialin", "")),
        "distinguished_name": str(row.get("distinguished_name", "")),
        "flags": _join_list(row.get("flags")),
        "messages": _join_list(row.get("messages")),
        "source_file": str(row.get("source_file", "")),
        "line_number": str(row.get("line_number", "")),
        "PHONE_AREA_CODE1": str(row.get("phone_area_code1", "")),
        "PHONE_NUMBER1": str(row.get("phone_number1", "")),
        "FINAID": str(row.get("finaid", "")),
        "WORK1": str(row.get("work1", "")),
        "notification_status": str(row.get("notification_status", "")),
        "notification_address": str(row.get("notification_address", "")),
    }


def write_ad_audit_results_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=AD_AUDIT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "status": str(row.get("status", "")),
                    "action": str(row.get("action", "")),
                    "category": str(row.get("category", row.get("status", ""))),
                    "duplicate_key": str(row.get("duplicate_key", "")),
                    "duplicate_count": str(row.get("duplicate_count", "")),
                    "extension_attribute3": str(row.get("extension_attribute3", "")),
                    "display_name": str(row.get("display_name", "")),
                    "sam_account_name": str(row.get("sam_account_name", "")),
                    "mail": str(row.get("mail", "")),
                    "user_principal_name": str(row.get("user_principal_name", "")),
                    "target_ou": str(row.get("target_ou", "")),
                    "distinguished_name": str(row.get("distinguished_name", "")),
                    "enabled": str(row.get("enabled", "")),
                    "when_created": str(row.get("when_created", "")),
                    "days_since_created": str(row.get("days_since_created", "")),
                    "last_logon": str(row.get("last_logon", "")),
                    "days_since_logon": str(row.get("days_since_logon", "")),
                    "cloud_last_sign_in": str(row.get("cloud_last_sign_in", "")),
                    "days_since_cloud_sign_in": str(row.get("days_since_cloud_sign_in", "")),
                    "cloud_id": str(row.get("cloud_id", "")),
                    "cloud_only": str(row.get("cloud_only", "")),
                    "on_premises_sync_enabled": str(row.get("on_premises_sync_enabled", "")),
                    "details": str(row.get("details", "")),
                }
            )


def _csv_safe(value: Any) -> str:
    return "" if value is None else str(value)


def write_pilot_migration_results_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=PILOT_MIGRATION_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            record = {column: _csv_safe(row.get(column, "")) for column in PILOT_MIGRATION_COLUMNS}
            if not record["details"]:
                messages = row.get("messages") or []
                record["details"] = _csv_safe("; ".join(str(m) for m in messages))
            writer.writerow(record)


def write_sync_health_results_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SYNC_HEALTH_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    column: (
                        _join_list(row.get(column))
                        if column in {"heal_actions", "manual_steps", "messages"}
                        else str(row.get(column, ""))
                    )
                    for column in SYNC_HEALTH_COLUMNS
                }
            )


def write_license_roster_results_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LICENSE_ROSTER_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: str(row.get(column, "")) for column in LICENSE_ROSTER_COLUMNS})


def _format_lookup_candidate(candidate: dict[str, Any]) -> str:
    display = str(candidate.get("display_name", "")).strip()
    sam = str(candidate.get("sam_account_name", "")).strip()
    mail = str(candidate.get("mail", "")).strip()
    ou = str(candidate.get("target_ou", "")).strip()
    parts = [part for part in (display, sam and f"[{sam}]", mail, ou and f"({ou})") if part]
    return " ".join(parts)


def write_name_lookup_results_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=NAME_LOOKUP_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            candidates = row.get("candidates") or []
            writer.writerow(
                {
                    "line_number": str(row.get("line_number", "")),
                    "raw_line": str(row.get("raw_line", "")),
                    "status": str(row.get("status", "")),
                    "match_tier": str(row.get("match_tier", "")),
                    "parse_flags": _join_list(row.get("parse_flags")),
                    "parse_confidence": str(row.get("parse_confidence", "")),
                    "given_name": str(row.get("given_name", "")),
                    "surname": str(row.get("surname", "")),
                    "display_name": str(row.get("display_name", "")),
                    "ad_display_name": str(row.get("ad_display_name", "")),
                    "extension_attribute3": str(row.get("extension_attribute3", "")),
                    "sam_account_name": str(row.get("sam_account_name", "")),
                    "mail": str(row.get("mail", "")),
                    "user_principal_name": str(row.get("user_principal_name", "")),
                    "target_ou": str(row.get("target_ou", "")),
                    "enabled": str(row.get("enabled", "")),
                    "distinguished_name": str(row.get("distinguished_name", "")),
                    "candidate_count": str(row.get("candidate_count", "")),
                    "candidates": "; ".join(
                        _format_lookup_candidate(candidate) for candidate in candidates
                    ),
                    "details": str(row.get("details", "")),
                }
            )


def write_student_emails_csv(path: Path, entries: list[tuple[str, str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=STUDENT_EMAIL_COLUMNS)
        writer.writeheader()
        for student_number, campus_email in entries:
            writer.writerow(
                {
                    "STUDENT_NUMBER": student_number,
                    "CAMPUS EMAIL": campus_email,
                }
            )


def write_results_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=RESULT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(_row_to_csv_dict(row))


def write_issues_csv(path: Path, issues: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ISSUE_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for issue in issues:
            writer.writerow(
                {
                    "timestamp": str(issue.get("timestamp", "")),
                    "code": str(issue.get("code", "")),
                    "student_id": str(issue.get("student_id", "")),
                    "source_file": str(issue.get("source_file", "")),
                    "line_number": str(issue.get("line_number", "")),
                    "message": str(issue.get("message", "")),
                }
            )


def write_summary_csv(path: Path, job: dict[str, Any]) -> None:
    source_files = ", ".join(job.get("source_files", []))
    run_type = job.get("run_type", "import")
    rows = [
        {
            "job_id": job.get("job_id", ""),
            "created_at": job.get("created_at", ""),
            "run_type": run_type,
            "dry_run": str(job.get("dry_run", "")),
            "source_files": source_files,
            "status": status,
            "count": str(count),
        }
        for status, count in sorted((job.get("summary") or {}).items())
    ]
    if not rows:
        rows = [
            {
                "job_id": job.get("job_id", ""),
                "created_at": job.get("created_at", ""),
                "run_type": run_type,
                "dry_run": str(job.get("dry_run", "")),
                "source_files": source_files,
                "status": "",
                "count": "0",
            }
        ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
