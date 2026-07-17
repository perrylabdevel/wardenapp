from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.transform.cloud_audit_analyze import (
    CloudUserRecord,
    analyze_cloud_users,
    cloud_stale_reason,
    graph_user_to_record,
)


def _user(
    *,
    cloud_id: str = "aaa-bbb",
    mail: str = "test@mvsu.edu",
    upn: str = "",
    enabled: bool = True,
    last_sign_in: datetime | None = None,
    when_created: datetime | None = None,
    synced: bool | None = True,
    on_prem_dn: str = "CN=Test,OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
) -> CloudUserRecord:
    return CloudUserRecord(
        cloud_id=cloud_id,
        display_name="Test User",
        mail=mail,
        user_principal_name=upn or mail,
        enabled=enabled,
        when_created=when_created,
        last_sign_in=last_sign_in,
        on_premises_sync_enabled=synced,
        on_premises_dn=on_prem_dn if synced is not False else "",
        on_premises_sam="test.user",
        proxy_addresses=("SMTP:test@mvsu.edu", "smtp:test@mvsu.onmicrosoft.com"),
    )


def test_cloud_stale_old_sign_in() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=400)
    user = _user(last_sign_in=old, when_created=old)
    detail = cloud_stale_reason(user, stale_days=365)
    assert detail is not None
    assert "400 days ago" in detail


def test_cloud_duplicate_mail_detection() -> None:
    users = [
        _user(cloud_id="1", mail="dup@mvsu.edu"),
        _user(cloud_id="2", mail="dup@mvsu.edu", on_prem_dn="CN=B,DC=mvsu,DC=edu"),
    ]
    findings, summary = analyze_cloud_users(users, stale_days=365, include_stale_onmicrosoft=False)
    dupes = [row for row in findings if row["category"] == "DUPLICATE_MAIL"]
    assert len(dupes) == 2
    assert summary["DUPLICATE_MAIL"] == 2


def test_cloud_stale_skipped_for_disabled() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=400)
    users = [_user(enabled=False, last_sign_in=old, when_created=old, synced=False, on_prem_dn="")]
    findings, summary = analyze_cloud_users(
        users,
        stale_days=365,
        exclude_stale_for_disabled=True,
        include_stale_onmicrosoft=False,
    )
    assert summary.get("STALE", 0) == 0
    assert summary["DISABLED"] == 1


def test_cloud_only_null_sync_means_cloud_native() -> None:
    user = _user(synced=None, on_prem_dn="")
    assert user.cloud_only is True
    assert user.ou == "Entra ID (cloud-only)"

    record = graph_user_to_record(
        {
            "id": "guid-1",
            "displayName": "Cloud Native",
            "mail": "native@mvsu.edu",
            "userPrincipalName": "native@mvsu.edu",
            "accountEnabled": True,
            "onPremisesSyncEnabled": None,
        }
    )
    assert record is not None
    assert record.cloud_only is True

    findings, _ = analyze_cloud_users([record], stale_days=365, include_stale_onmicrosoft=False)
    assert all(row.get("cloud_only") is True for row in findings if row.get("category") != "OU_SUMMARY")
    assert all(row.get("target_ou") == "Entra ID (cloud-only)" for row in findings if row.get("category") != "OU_SUMMARY")


def test_cloud_only_null_with_onprem_dn_is_hybrid_metadata() -> None:
    user = _user(
        synced=None,
        on_prem_dn="CN=Student,OU=Academic Year 2019-2020,OU=Student Accounts,DC=mvsu,DC=edu",
    )
    assert user.cloud_only is False
    assert "Student Accounts" in user.ou


def test_cloud_only_disconnected_hybrid_keeps_entra_scope() -> None:
    user = CloudUserRecord(
        cloud_id="guid-j",
        display_name="Jasmine Wade",
        mail="jasmine.wade@mvsu.edu",
        user_principal_name="jasmine.wade@mvsu.edu",
        enabled=True,
        when_created=None,
        last_sign_in=None,
        on_premises_sync_enabled=False,
        on_premises_dn="CN=Jasmine Wade,OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        on_premises_sam="jasmine.wade",
        proxy_addresses=(),
    )
    assert user.cloud_only is True
    assert user.ou == "Entra ID (cloud-only)"
    assert user.on_premises_ou == "MVSU Students / process"


def test_cloud_only_false_when_hybrid_synced() -> None:
    user = _user(synced=True)
    assert user.cloud_only is False
