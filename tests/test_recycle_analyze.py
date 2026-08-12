from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.transform.recycle_analyze import (
    analyze_deleted_ad_users,
    days_since_deleted,
    infer_recycle_search_mode,
    last_known_parent,
    reconcile_recycle_hint,
)


def test_last_known_parent_scalar() -> None:
    assert last_known_parent("OU=process,DC=mvsu,DC=edu") == "OU=process,DC=mvsu,DC=edu"
    assert last_known_parent(["OU=x,DC=y"]) == "OU=x,DC=y"


def test_days_since_deleted_from_when_changed() -> None:
    when = datetime.now(timezone.utc) - timedelta(days=10)
    assert days_since_deleted(when) == 10


def test_infer_recycle_search_mode() -> None:
    assert infer_recycle_search_mode("teresa.jones") == "sam"
    assert infer_recycle_search_mode("201247742") == "ext3"
    assert infer_recycle_search_mode("user@mvsu.edu") == "mail"
    assert infer_recycle_search_mode("") == "query"


def test_reconcile_recycle_hint() -> None:
    assert reconcile_recycle_hint(["SAM_EXISTS_IN_AD"], {"sam_account_name": "jdoe"}) == {
        "query": "jdoe",
        "mode": "sam",
    }
    assert reconcile_recycle_hint(["MAIL_EXISTS_IN_AD"], {"mail": "a@mvsu.edu"}) == {
        "query": "a@mvsu.edu",
        "mode": "mail",
    }
    assert reconcile_recycle_hint(["DUPLICATE_ID"], {"sam_account_name": "x"}) is None


def test_analyze_deleted_ad_users_shape() -> None:
    when = datetime.now(timezone.utc) - timedelta(days=3)
    raw = [
        {
            "distinguishedName": "CN=Del\\0ADEL:User,CN=Deleted Objects,DC=mvsu,DC=edu",
            "object_guid": "11111111-2222-3333-4444-555555555555",
            "sAMAccountName": "user.del",
            "userPrincipalName": "user@mvsu.edu",
            "mail": "user@mvsu.edu",
            "extensionAttribute3": "201200001",
            "givenName": "Test",
            "sn": "User",
            "displayName": "Test User",
            "whenChanged": when,
            "lastKnownParent": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        }
    ]
    findings, summary = analyze_deleted_ad_users(raw)
    assert summary == {"AD_DELETED": 1}
    row = findings[0]
    assert row["status"] == "AD_DELETED"
    assert row["category"] == "AD_DELETED"
    assert row["student_id"] == "201200001"
    assert row["extension_attribute3"] == "201200001"
    assert row["display_name"] == "Test User"
    assert row["sam_account_name"] == "user.del"
    assert row["mail"] == "user@mvsu.edu"
    assert row["days_since_deleted"] == 3
    assert row["object_guid"] == "11111111-2222-3333-4444-555555555555"
    assert "Deleted from AD" in row["details"]
    assert "last known parent" in row["details"]
    assert row["last_known_parent"].startswith("OU=process")
