from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.ad.audit_analyze import analyze_users
from app.ad.user_record import ADUserRecord, stale_reason


def _user(
    *,
    dn: str = "CN=A,DC=mvsu,DC=edu",
    ext3: str = "V001",
    mail: str = "a@mvsu.edu",
    upn: str = "",
    sam: str = "a.user",
    ou: str = "Students / process",
    enabled: bool = True,
    last_logon: datetime | None = None,
    when_created: datetime | None = None,
) -> ADUserRecord:
    return ADUserRecord(
        dn=dn,
        ou=ou,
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


def test_duplicate_ext3_detection() -> None:
    users = [
        _user(dn="CN=A,DC=mvsu,DC=edu", ext3="202443911", mail="a@mvsu.edu", sam="a.user"),
        _user(dn="CN=B,DC=mvsu,DC=edu", ext3="202443911", mail="b@mvsu.edu", sam="b.user"),
    ]
    findings, summary = analyze_users(users, stale_days=365)
    dupes = [row for row in findings if row["category"] == "DUPLICATE_EXT3"]
    assert len(dupes) == 2
    assert summary["DUPLICATE_EXT3"] == 2


def test_stale_never_logged_on_old_account() -> None:
    created = datetime.now(timezone.utc) - timedelta(days=100)
    users = [_user(last_logon=None, when_created=created)]
    findings, summary = analyze_users(users, stale_days=90)
    stale = [row for row in findings if row["category"] == "STALE"]
    assert summary["STALE"] == 1
    assert "account created 100 days ago" in stale[0]["details"]


def test_not_stale_new_account_without_logon() -> None:
    created = datetime.now(timezone.utc) - timedelta(days=30)
    users = [_user(last_logon=None, when_created=created)]
    findings, summary = analyze_users(users, stale_days=365)
    assert summary.get("STALE", 0) == 0
    assert stale_reason(users[0], stale_days=365) is None


def test_stale_old_logon() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=400)
    users = [_user(last_logon=old, when_created=old)]
    findings, summary = analyze_users(users, stale_days=365)
    stale = [row for row in findings if row["category"] == "STALE"]
    assert summary["STALE"] == 1
    assert "400 days ago" in stale[0]["details"]


def test_stale_skipped_for_disabled_account() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=400)
    users = [
        _user(
            dn="CN=Disabled,OU=DISABLED,DC=mvsu,DC=edu",
            enabled=False,
            last_logon=None,
            when_created=old,
        )
    ]
    findings, summary = analyze_users(
        users,
        stale_days=365,
        disabled_ou="OU=DISABLED,DC=mvsu,DC=edu",
    )
    assert summary.get("STALE", 0) == 0
    assert summary["DISABLED"] == 1


def test_stale_skipped_for_disabled_ou_even_if_enabled_flag_wrong() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=400)
    users = [
        _user(
            dn="CN=Archived,OU=DISABLED,DC=mvsu,DC=edu",
            enabled=True,
            last_logon=old,
            when_created=old,
        )
    ]
    findings, summary = analyze_users(
        users,
        stale_days=365,
        disabled_ou="OU=DISABLED,DC=mvsu,DC=edu",
        exclude_stale_for_disabled=False,
    )
    assert summary.get("STALE", 0) == 0


def test_missing_ext3() -> None:
    users = [_user(ext3="")]
    findings, summary = analyze_users(users, stale_days=365)
    assert summary["MISSING_EXT3"] == 1


def test_cloud_sign_in_on_all_findings() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=10)
    cloud = datetime.now(timezone.utc) - timedelta(days=5)
    users = [_user(mail="a@mvsu.edu", upn="a@mvsu.edu", enabled=False, last_logon=old)]
    cloud_map = {"a@mvsu.edu": cloud}
    findings, _summary = analyze_users(users, stale_days=365, cloud_sign_in_by_identity=cloud_map)
    disabled = [row for row in findings if row["category"] == "DISABLED"]
    assert len(disabled) == 1
    assert disabled[0]["cloud_last_sign_in"] == cloud.isoformat()
    assert disabled[0]["days_since_cloud_sign_in"] == 5
    assert disabled[0]["last_logon"] == old.isoformat()


def test_ou_summary() -> None:
    users = [
        _user(dn="CN=A,OU=process,DC=mvsu,DC=edu", ext3="1", mail="a@mvsu.edu", sam="a.user", ou="mvsu / process"),
        _user(dn="CN=B,OU=process,DC=mvsu,DC=edu", ext3="2", mail="b@mvsu.edu", sam="b.user", ou="mvsu / process"),
    ]
    findings, summary = analyze_users(users, stale_days=365)
    ou_rows = [row for row in findings if row["category"] == "OU_SUMMARY"]
    assert len(ou_rows) == 1
    assert ou_rows[0]["duplicate_count"] == 2
    assert summary["USERS_SCANNED"] == 2
