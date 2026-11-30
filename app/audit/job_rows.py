"""Filter, sort, and page job row payloads for the Jobs dashboard."""

from __future__ import annotations

import csv
import io
from typing import Any

_SEARCH_FIELDS = (
    "status",
    "category",
    "action",
    "display_name",
    "mail",
    "user_principal_name",
    "sam_account_name",
    "extension_attribute3",
    "cloud_id",
    "distinguished_name",
    "details",
    "target_ou",
    "suggested_action",
    # Searchable so the Help Desk can pull the "no personal address on file"
    # work list straight out of a finished import.
    "notification_status",
    "notification_address",
    # Set by the post-import M365 license pass. Searchable so "which of these
    # already had a licence" is answerable from the report rather than only
    # from the summary count above it.
    "license_status",
)


def row_search_blob(row: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in _SEARCH_FIELDS:
        value = row.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            parts.append(" ".join(str(item) for item in value))
        else:
            parts.append(str(value))
    messages = row.get("messages")
    if isinstance(messages, list):
        parts.append(" ".join(str(item) for item in messages))
    flags = row.get("flags")
    if isinstance(flags, list):
        parts.append(" ".join(str(item) for item in flags))
    return " ".join(parts).lower()


def filter_job_rows(
    rows: list[dict[str, Any]],
    *,
    status: str = "",
    q: str = "",
) -> list[dict[str, Any]]:
    """Narrow job rows by an exact status and a free-text query.

    A bare `status` matches either `status` or `category`, because the two are
    the same idea under different names — audit run types emit one, write run
    types the other, and an operator filtering a report should not have to know
    which kind of job they are looking at.

    `status` also accepts `field:VALUE`, which matches that one key exactly.
    The M365 licence pass is why: it records its outcome on `license_status`,
    so "3 LICENSE ASSIGNED" in the summary named a set of rows that neither
    filter could reach — `status=` looked at the wrong key, and `q=ASSIGNED`
    substring-matched ALREADY_ASSIGNED and every message mentioning the word.
    The prefixed form is exact, and it stays legible in the filter box the UI
    puts it in, so an operator can see and edit what is applied.
    """
    field, _, raw_status = status.strip().rpartition(":")
    field = field.strip()
    status_key = raw_status.strip().upper()
    query = q.strip().lower()
    filtered = rows
    if status_key and field:
        filtered = [row for row in filtered if str(row.get(field, "")).upper() == status_key]
    elif status_key:
        filtered = [
            row
            for row in filtered
            if str(row.get("status", "")).upper() == status_key
            or str(row.get("category", "")).upper() == status_key
        ]
    if query:
        filtered = [row for row in filtered if query in row_search_blob(row)]
    return filtered


def sort_job_rows(
    rows: list[dict[str, Any]],
    *,
    sort: str = "",
    order: str = "asc",
) -> list[dict[str, Any]]:
    key = sort.strip()
    if not key:
        return rows
    reverse = order.strip().lower() == "desc"

    def sort_value(row: dict[str, Any]) -> tuple[int, str]:
        value = row.get(key)
        if value is None:
            return (1, "")
        if isinstance(value, (int, float)):
            return (0, f"{value:020}")
        return (0, str(value).lower())

    return sorted(rows, key=sort_value, reverse=reverse)


def page_job_rows(
    rows: list[dict[str, Any]],
    *,
    offset: int = 0,
    limit: int = 100,
) -> tuple[list[dict[str, Any]], int]:
    total = len(rows)
    start = max(0, offset)
    end = start + max(1, limit)
    return rows[start:end], total


def query_job_rows(
    rows: list[dict[str, Any]],
    *,
    offset: int = 0,
    limit: int = 100,
    status: str = "",
    q: str = "",
    sort: str = "",
    order: str = "asc",
) -> dict[str, Any]:
    filtered = filter_job_rows(rows, status=status, q=q)
    sorted_rows = sort_job_rows(filtered, sort=sort, order=order)
    page, total = page_job_rows(sorted_rows, offset=offset, limit=limit)
    return {
        "total": total,
        "offset": max(0, offset),
        "limit": max(1, limit),
        "rows": page,
    }


_JOB_INDEX_COLUMNS = [
    "job_id",
    "created_at",
    "run_type",
    "mode",
    "row_count",
    "issue_count",
    "source_files",
    "target_ou",
    "summary",
    "operator",
    "correlation_id",
]


def _compact_index_summary(summary: dict[str, Any] | None) -> str:
    parts: list[str] = []
    for key, value in (summary or {}).items():
        if str(key).startswith("PROGRESS_"):
            continue
        parts.append(f"{value} {key}")
    return "; ".join(parts)


def _job_index_search_blob(item: dict[str, Any]) -> str:
    parts = [
        str(item.get("job_id") or ""),
        str(item.get("run_type") or ""),
        str(item.get("target_ou") or ""),
        " ".join(str(name) for name in item.get("source_files") or []),
        _compact_index_summary(item.get("summary")),
    ]
    return " ".join(parts).lower()


def filter_job_index(
    items: list[dict[str, Any]],
    *,
    run_type: str = "",
    mode: str = "",
    q: str = "",
    exclude_run_types: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Filter job index items with the same semantics as the Jobs workspace list.

    `exclude_run_types` is the list's "hide previews / hide AD sync jobs"
    checkboxes. An explicit `run_type` wins over it: picking "Preview" from the
    type filter while previews are hidden should show previews, not nothing.
    """
    run_type_key = run_type.strip()
    mode_key = mode.strip().lower()
    query = q.strip().lower()
    filtered = items
    excluded = {name for name in exclude_run_types if name} - {run_type_key}
    if excluded:
        filtered = [item for item in filtered if str(item.get("run_type") or "") not in excluded]
    if run_type_key:
        filtered = [item for item in filtered if str(item.get("run_type") or "") == run_type_key]
    if mode_key == "live":
        filtered = [item for item in filtered if not item.get("dry_run")]
    elif mode_key == "dry":
        filtered = [item for item in filtered if item.get("dry_run")]
    if query:
        filtered = [item for item in filtered if query in _job_index_search_blob(item)]
    return filtered


def job_index_to_csv(items: list[dict[str, Any]]) -> str:
    """Render job index items (one line per job) as CSV for the job-list export."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_JOB_INDEX_COLUMNS)
    for item in items:
        writer.writerow(
            [
                item.get("job_id", ""),
                item.get("created_at", ""),
                item.get("run_type", ""),
                "dry-run" if item.get("dry_run") else "live",
                item.get("row_count", 0),
                item.get("issue_count", 0),
                "; ".join(str(name) for name in item.get("source_files") or []),
                item.get("target_ou", ""),
                _compact_index_summary(item.get("summary")),
                item.get("operator", ""),
                item.get("correlation_id", ""),
            ]
        )
    return buffer.getvalue()


def rows_to_csv(rows: list[dict[str, Any]], columns: list[str] | None = None) -> str:
    if not rows:
        cols = columns or []
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        if cols:
            writer.writerow(cols)
        return buffer.getvalue()

    if columns:
        cols = columns
    else:
        keys: list[str] = []
        seen: set[str] = set()
        for row in rows:
            for key in row:
                if key in seen or key.startswith("_"):
                    continue
                seen.add(key)
                keys.append(key)
        cols = keys

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(cols)
    for row in rows:
        writer.writerow([_csv_cell(row.get(col)) for col in cols])
    return buffer.getvalue()


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(str(item) for item in value)
    if isinstance(value, dict):
        return json_dumps_compact(value)
    return str(value)


def json_dumps_compact(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
