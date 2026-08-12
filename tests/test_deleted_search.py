"""Deleted AD user LDAP search helpers."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from app.ad.deleted_search import DeletedUserSearch


def _row(guid: str, when: datetime) -> dict:
    return {
        "object_guid": guid,
        "whenChanged": when,
        "displayName": f"User {guid[:8]}",
    }


def test_build_deleted_row_from_paged_search_attributes() -> None:
    guid = uuid.UUID("11111111-2222-3333-4444-555555555555")
    raw_attrs = {
        "objectGUID": [guid.bytes_le],
        "sAMAccountName": ["user.del"],
        "userPrincipalName": ["user@mvsu.edu"],
        "mail": ["user@mvsu.edu"],
        "extensionAttribute3": ["201200001"],
        "givenName": ["Test"],
        "sn": ["User"],
        "displayName": ["Test User"],
        "whenChanged": ["20260810120000.0Z"],
        "lastKnownParent": ["OU=process,OU=MVSU Students,DC=mvsu,DC=edu"],
    }
    search = DeletedUserSearch(MagicMock())
    row = search._build_deleted_row(
        "CN=Del\\0ADEL:User,CN=Deleted Objects,DC=mvsu,DC=edu",
        raw_attrs,
    )
    assert row["object_guid"] == str(guid)
    assert row["sAMAccountName"] == "user.del"
    assert row["displayName"] == "Test User"
    assert row["extensionAttribute3"] == "201200001"
    assert row["mail"] == "user@mvsu.edu"
    assert row["lastKnownParent"] == "OU=process,OU=MVSU Students,DC=mvsu,DC=edu"


def test_scan_all_deleted_users_parses_paged_entries() -> None:
    guid = uuid.UUID("22222222-2222-3333-4444-555555555555")
    paged_entries = [
        {"type": "searchResRef", "uri": ["ldap://dc/"]},
        {
            "type": "searchResEntry",
            "dn": "CN=Del\\0ADEL:User,CN=Deleted Objects,DC=mvsu,DC=edu",
            "attributes": {
                "objectGUID": [guid.bytes_le],
                "sAMAccountName": ["user.del"],
                "displayName": ["Test User"],
                "extensionAttribute3": ["201200001"],
                "mail": ["user@mvsu.edu"],
                "whenChanged": ["20260810120000.0Z"],
                "lastKnownParent": ["OU=process,DC=mvsu,DC=edu"],
            },
        },
    ]
    client = MagicMock()
    client.config.base_dn = "DC=mvsu,DC=edu"
    client.connection.extend.standard.paged_search.return_value = iter(paged_entries)
    search = DeletedUserSearch(client)

    rows = search.scan_all_deleted_users(limit=10)

    assert len(rows) == 1
    assert rows[0]["object_guid"] == str(guid)
    assert rows[0]["displayName"] == "Test User"
    assert rows[0]["extensionAttribute3"] == "201200001"
    assert rows[0]["sAMAccountName"] == "user.del"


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
