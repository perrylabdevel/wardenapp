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
    status_key = status.strip().upper()
    query = q.strip().lower()
    filtered = rows
    if status_key:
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
