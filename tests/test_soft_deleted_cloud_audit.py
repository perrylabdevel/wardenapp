from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.transform.cloud_audit_analyze import (
    analyze_soft_deleted_users,
    graph_deleted_user_to_record,
)


def test_graph_deleted_user_to_record_normalizes_mangled_upn() -> None:
    record = graph_deleted_user_to_record(
        {
            "id": "b96393a6-7e46-43c3-85f5-5079fb4baa31",
            "displayName": "Williams, Andre",
            "mail": "Andre.Williams@mvsu.edu",
            "userPrincipalName": "b96393a67e4643c385f55079fb4baa31Andre.Williams@mvsu.edu",
            "deletedDateTime": "2026-07-09T20:50:33Z",
        }
    )
    assert record is not None
    assert record.soft_deleted is True
    assert record.user_principal_name == "Andre.Williams@mvsu.edu"
    assert record.mail == "Andre.Williams@mvsu.edu"
    assert record.ou == "Entra ID (deleted)"


def test_analyze_soft_deleted_users_emits_findings() -> None:
    deleted_at = datetime.now(timezone.utc) - timedelta(days=12)
    record = graph_deleted_user_to_record(
        {
            "id": "abc-123",
            "displayName": "Test User",
            "mail": "test@mvsu.edu",
            "userPrincipalName": "test@mvsu.edu",
            "deletedDateTime": deleted_at.isoformat().replace("+00:00", "Z"),
        }
    )
    assert record is not None
    findings, summary = analyze_soft_deleted_users([record])
    assert len(findings) == 1
    assert findings[0]["category"] == "SOFT_DELETED"
    assert findings[0]["cloud_id"] == "abc-123"
    assert summary["SOFT_DELETED"] == 1
    assert "12 day" in findings[0]["details"]
