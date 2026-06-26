from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.ad.audit_analyze import analyze_users
from app.ad.user_record import ADUserRecord, stale_reason
from app.azure.graph_client import parse_sign_in_activity


def _user(
    *,
    dn: str = "CN=A,DC=mvsu,DC=edu",
    ext3: str = "V001",
    mail: str = "a@mvsu.edu",
    upn: str = "",
    sam: str = "a.user",
    enabled: bool = True,
    last_logon: datetime | None = None,
    when_created: datetime | None = None,
) -> ADUserRecord:
    return ADUserRecord(
        dn=dn,
        ou="Students / process",
        sam_account_name=sam,
        user_principal_name=upn or mail,
        mail=mail,
        extension_attribute3=ext3,
        extension_attribute9="",
        given_name="Test",
        surname="User",
        display_name="Test User",
        enabled=enabled,
        last_logon=last_logon,
        when_created=when_created,
    )


def test_not_stale_when_m365_sign_in_is_recent() -> None:
    old_ad = datetime.now(timezone.utc) - timedelta(days=800)
    recent_cloud = datetime.now(timezone.utc) - timedelta(days=10)
    user = _user(last_logon=old_ad, when_created=old_ad)
    assert stale_reason(user, stale_days=365, cloud_sign_in=recent_cloud) is None


def test_stale_when_both_ad_and_m365_are_old() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=500)
    user = _user(last_logon=old, when_created=old)
    detail = stale_reason(user, stale_days=365, cloud_sign_in=old)
    assert detail is not None
    assert "AD last logon 500 days ago" in detail
    assert "M365 last sign-in 500 days ago" in detail


def test_not_stale_when_no_ad_logon_but_recent_m365_sign_in() -> None:
    created = datetime.now(timezone.utc) - timedelta(days=1000)
    recent_cloud = datetime.now(timezone.utc) - timedelta(days=20)
    user = _user(last_logon=None, when_created=created)
    assert stale_reason(user, stale_days=365, cloud_sign_in=recent_cloud) is None


def test_analyze_users_excludes_cloud_active_account() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=500)
    recent_cloud = datetime.now(timezone.utc) - timedelta(days=15)
    users = [_user(mail="active@mvsu.edu", last_logon=old, when_created=old)]
    cloud_map = {"active@mvsu.edu": recent_cloud}
    findings, summary = analyze_users(users, stale_days=365, cloud_sign_in_by_identity=cloud_map)
    assert summary.get("STALE", 0) == 0


def test_parse_sign_in_activity_uses_latest_timestamp() -> None:
    activity = {
        "lastSignInDateTime": "2024-01-01T00:00:00Z",
        "lastSuccessfulSignInDateTime": "2025-06-01T12:00:00Z",
    }
    parsed = parse_sign_in_activity(activity)
    assert parsed == datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
