from __future__ import annotations

from typing import Any

from app.audit.student_identity import campus_email, is_student_identity, student_number

# Jobs that create or change a student's campus identity (mail / campus ID).
STUDENT_EMAIL_RUN_TYPES: frozenset[str] = frozenset(
    {
        "import",
        "preview",
        "user_create",
        "user_edit",
        "user_rename",
        "user_pilot_migration",
    }
)

_IMPORT_SUCCESS_STATUSES: frozenset[str] = frozenset(
    {
        "CREATED",
        "UPDATED",
        "LINKED",
        "MIGRATED",
        "READY",
        "DRY_CREATE",
        "DRY_UPDATE",
        "DRY_LINK",
        "DRY_MIGRATE",
    }
)

_EDITOR_SUCCESS_STATUSES: frozenset[str] = frozenset(
    {
        "CREATED",
        "UPDATED",
        "LINKED",
        "MIGRATED",
        "RENAMED",
        "DRY_CREATE",
        "DRY_EDIT",
        "DRY_RENAME",
        "DRY_MIGRATE",
    }
)


def _import_row_included(row: dict[str, Any]) -> bool:
    status = str(row.get("status", "")).upper()
    if status not in _IMPORT_SUCCESS_STATUSES:
        return False
    if status == "READY":
        action = str(row.get("action") or row.get("suggested_action") or "").upper()
        return action in {"CREATE", "UPDATE", "LINK", "MIGRATE"}
    return True


def _editor_row_included(row: dict[str, Any]) -> bool:
    status = str(row.get("status", "")).upper()
    return status in _EDITOR_SUCCESS_STATUSES


def student_email_entries(rows: list[dict[str, Any]], *, run_type: str) -> list[tuple[str, str]]:
    """Return deduplicated (student_number, campus_email) pairs for roster export."""
    if run_type not in STUDENT_EMAIL_RUN_TYPES:
        return []

    include_row = _import_row_included if run_type in {"import", "preview", "user_create"} else _editor_row_included
    seen: set[tuple[str, str]] = set()
    entries: list[tuple[str, str]] = []
    for row in rows:
        if not is_student_identity(row, student_only_run=run_type == "user_pilot_migration") or not include_row(row):
            continue
        number = student_number(row)
        email = campus_email(row)
        if not number or not email:
            continue
        key = (number.upper(), email.lower())
        if key in seen:
            continue
        seen.add(key)
        entries.append((number, email))
    return entries
