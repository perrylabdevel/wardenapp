"""Deleted AD user LDAP search helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from app.ad.deleted_search import DeletedUserSearch


def _row(guid: str, when: datetime) -> dict:
    return {
        "object_guid": guid,
        "whenChanged": when,
        "displayName": f"User {guid[:8]}",
    }


def test_blank_query_returns_capped_sorted_scan() -> None:
    older = datetime(2026, 1, 1, tzinfo=timezone.utc)
    newer = datetime(2026, 8, 1, tzinfo=timezone.utc)
    scanned = [
        _row("11111111-1111-1111-1111-111111111111", older),
        _row("22222222-2222-2222-2222-222222222222", newer),
    ]
    client = MagicMock()
    search = DeletedUserSearch(client)

    with patch.object(search, "scan_all_deleted_users", return_value=scanned) as scan:
        rows = search.search_deleted_users("", limit=2)

    scan.assert_called_once_with(limit=2)
    assert len(rows) == 2
    assert rows[0]["object_guid"] == "22222222-2222-2222-2222-222222222222"
    assert rows[1]["object_guid"] == "11111111-1111-1111-1111-111111111111"


def test_search_deleted_blank_list_all_uses_cache_and_reports_total() -> None:
    from app.services.ad_recycle_service import AdRecycleService

    older = datetime(2026, 1, 1, tzinfo=timezone.utc)
    newer = datetime(2026, 8, 1, tzinfo=timezone.utc)
    cached = [
        _row("11111111-1111-1111-1111-111111111111", older),
        _row("22222222-2222-2222-2222-222222222222", newer),
        _row("33333333-3333-3333-3333-333333333333", newer),
    ]

    service = AdRecycleService()
    service.reload_config()

    with (
        patch.object(service, "_search_max", return_value=2),
        patch.object(service, "_audit_max_rows", return_value=5000),
        patch.object(service, "_scan_deleted_cached", return_value=cached) as scan,
        patch("app.audit.logger.AuditLogger.save_job"),
    ):
        job = service.search_deleted("   ", mode="query")

    scan.assert_called_once()
    assert job.summary["LIST_ALL"] is True
    assert job.summary["TOTAL_DELETED"] == 3
    assert job.summary["LIST_CAPPED"] is True
    assert job.summary["RESULT_COUNT"] == 2
    assert job.rows[0]["object_guid"] == "22222222-2222-2222-2222-222222222222"
    assert job.rows[1]["object_guid"] == "33333333-3333-3333-3333-333333333333"
