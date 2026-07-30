"""Directory browse — service composition, paging, cache reuse, and authorization."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.ad.user_record import ADUserRecord
from app.main import app
from app.security.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    USER_BROWSE,
)
from app.services.ad_audit_service import clear_caches
from app.services.directory_service import DirectoryService, build_filters
from app.services.snapshot_service import DirectorySnapshot, clear_snapshot_memory
from app.transform.directory_filter import DirectoryFilters
from tests.conftest_security import configure_auth, disable_auth, sign_in

STUDENT_OU = "OU=process,OU=MVSU Students,DC=mvsu,DC=edu"
DISABLED_OU = "OU=DISABLED,DC=mvsu,DC=edu"


def _user(
    sam: str,
    *,
    ou_dn: str = STUDENT_OU,
    display: str = "",
    enabled: bool = True,
    last_logon_days: int | None = 2,
) -> ADUserRecord:
    name = display or sam.title()
    last_logon = (
        datetime.now(timezone.utc) - timedelta(days=last_logon_days)
        if last_logon_days is not None
        else None
    )
    return ADUserRecord(
        dn=f"CN={name},{ou_dn}",
        ou="",
        sam_account_name=sam,
        user_principal_name=f"{sam}@mvsu.edu",
        mail=f"{sam}@mvsu.edu",
        extension_attribute3=f"9001{sam}",
        extension_attribute9="",
        given_name=name,
        # Not "Test" — the non-person classifier denylists that substring, and a
        # helper that quietly makes every fixture a service account is a trap.
        surname="Jones",
        display_name=name,
        enabled=enabled,
        last_logon=last_logon,
        when_created=datetime.now(timezone.utc) - timedelta(days=300),
        extension_attribute1="Student",
    )


def _pin_config(monkeypatch, service: DirectoryService) -> DirectoryService:
    """Stop list_users() re-reading config.yaml over a test's overrides.

    Reloading per call is deliberate in production (a Settings edit takes effect
    on the next browse), so tests pin it rather than removing it.
    """
    monkeypatch.setattr(service, "reload_config", lambda: None)
    monkeypatch.setattr(service.audit_service, "reload_config", lambda: None)
    return service


def _snapshot(users: list[ADUserRecord]) -> DirectorySnapshot:
    return DirectorySnapshot(
        captured_at=datetime.now(timezone.utc),
        search_base="DC=mvsu,DC=edu",
        ad_users=list(users),
        cloud_users=[],
        sources={"ad": {"ok": True, "count": len(users), "error": ""}},
    )


def _service(monkeypatch, users: list[ADUserRecord], counter: dict | None = None) -> DirectoryService:
    """A directory service reading a fixed snapshot instead of scanning AD."""
    service = _pin_config(monkeypatch, DirectoryService())
    snapshot = _snapshot(users)

    def fake_read(**kwargs):
        if counter is not None:
            counter["calls"] = counter.get("calls", 0) + 1
        return snapshot

    monkeypatch.setattr(service.snapshot_service, "reload_config", lambda: None)
    monkeypatch.setattr(service.snapshot_service, "current_or_refresh", fake_read)
    monkeypatch.setattr(service.snapshot_service, "refresh", fake_read)
    return service


# ---------------------------------------------------------------------------
# paging
# ---------------------------------------------------------------------------


def test_paging_reports_total_across_the_whole_match(monkeypatch) -> None:
    users = [_user(f"user{index:02d}") for index in range(25)]
    service = _service(monkeypatch, users)

    result = service.list_users(offset=0, limit=10)
    assert len(result["rows"]) == 10
    assert result["total"] == 25
    assert result["scanned_total"] == 25

    page3 = service.list_users(offset=20, limit=10)
    assert len(page3["rows"]) == 5
    assert page3["offset"] == 20


def test_limit_is_capped_and_floored(monkeypatch) -> None:
    service = _service(monkeypatch, [_user("a")])
    assert service.list_users(limit=100_000)["limit"] == 500
    assert service.list_users(limit=0)["limit"] == 100


def test_offset_past_the_end_returns_an_empty_page_not_an_error(monkeypatch) -> None:
    service = _service(monkeypatch, [_user("a")])
    result = service.list_users(offset=500, limit=25)
    assert result["rows"] == []
    assert result["total"] == 1


def test_filters_apply_before_paging(monkeypatch) -> None:
    users = [_user(f"user{index:02d}") for index in range(10)] + [_user("teresa")]
    service = _service(monkeypatch, users)
    result = service.list_users(filters=DirectoryFilters(q="teresa"), limit=5)
    assert result["total"] == 1
    assert result["rows"][0]["sam_account_name"] == "teresa"


# ---------------------------------------------------------------------------
# excluded OUs and non-person accounts
# ---------------------------------------------------------------------------


def test_excluded_ous_are_hidden_by_default(monkeypatch) -> None:
    """Browse must not disagree with audit about what is in scope."""
    service = _service(monkeypatch, [_user("active"), _user("gone", ou_dn=DISABLED_OU, enabled=False)])
    service.config.setdefault("ad_audit", {})["exclude_ous"] = [DISABLED_OU]

    result = service.list_users()
    assert [row["sam_account_name"] for row in result["rows"]] == ["active"]
    assert result["excluded_ou_count"] == 1
    assert result["scanned_total"] == 2


def test_excluded_ous_can_be_included_on_request(monkeypatch) -> None:
    """Without the override, disabled accounts are unreachable — DISABLED is an excluded OU."""
    service = _service(monkeypatch, [_user("active"), _user("gone", ou_dn=DISABLED_OU, enabled=False)])
    service.config.setdefault("ad_audit", {})["exclude_ous"] = [DISABLED_OU]

    result = service.list_users(include_excluded_ous=True)
    assert sorted(row["sam_account_name"] for row in result["rows"]) == ["active", "gone"]
    assert result["excluded_ou_count"] == 0


def test_service_accounts_are_excluded_by_default(monkeypatch) -> None:
    service = _service(monkeypatch, [_user("teresa"), _user("svc-backup", display="Service Backup")])
    service.config.setdefault("ad_audit", {})["non_person"] = {
        "enabled": True,
        "mode": "exclude",
        "sam_denylist": ["svc-backup"],
    }
    service.config["ad_audit"]["exclude_ous"] = []

    result = service.list_users()
    assert [row["sam_account_name"] for row in result["rows"]] == ["teresa"]
    assert result["non_person_excluded"] == 1


def test_service_accounts_can_be_included_on_request(monkeypatch) -> None:
    service = _service(monkeypatch, [_user("teresa"), _user("svc-backup", display="Service Backup")])
    service.config.setdefault("ad_audit", {})["non_person"] = {
        "enabled": True,
        "mode": "exclude",
        "sam_denylist": ["svc-backup"],
    }
    service.config["ad_audit"]["exclude_ous"] = []

    result = service.list_users(include_non_person=True)
    assert result["total"] == 2
    assert result["non_person_excluded"] == 0


# ---------------------------------------------------------------------------
# cache
# ---------------------------------------------------------------------------


def test_refresh_refetches_instead_of_reading_the_snapshot(monkeypatch) -> None:
    """refresh=True must re-fetch both directories, not serve the stored snapshot."""
    calls: list[str] = []
    service = _pin_config(monkeypatch, DirectoryService())
    snapshot = _snapshot([_user("a")])
    monkeypatch.setattr(service.snapshot_service, "reload_config", lambda: None)
    monkeypatch.setattr(
        service.snapshot_service,
        "current_or_refresh",
        lambda **kw: (calls.append("read"), snapshot)[1],
    )
    monkeypatch.setattr(
        service.snapshot_service,
        "refresh",
        lambda **kw: (calls.append("refresh"), snapshot)[1],
    )

    service.list_users()
    service.list_users(refresh=True)
    assert calls == ["read", "refresh"]


def test_directory_reuses_the_stored_snapshot(monkeypatch) -> None:
    """Two browses cost one sweep, and every screen sees the same moment."""
    clear_caches()
    clear_snapshot_memory()
    counter = {"calls": 0}

    def fake_fetch(search_base, exclude_machine_accounts):
        counter["calls"] += 1
        return [_user("a")]

    service = _pin_config(monkeypatch, DirectoryService())
    snap_service = service.snapshot_service
    monkeypatch.setattr(snap_service, "reload_config", lambda: None)
    monkeypatch.setattr(snap_service, "_fetch_ad", fake_fetch)
    monkeypatch.setattr(snap_service, "_fetch_cloud", lambda: [])
    monkeypatch.setattr(snap_service, "_write", lambda snapshot: None)
    monkeypatch.setattr(snap_service, "_read", lambda: None)

    first = service.list_users()
    second = service.list_users()

    assert counter["calls"] == 1  # the second browse read the stored snapshot
    assert first["snapshot"]["captured_at"] == second["snapshot"]["captured_at"]
    assert second["snapshot"]["age_seconds"] >= 0
    clear_snapshot_memory()
    clear_caches()


# ---------------------------------------------------------------------------
# route
# ---------------------------------------------------------------------------


def test_route_requires_the_browse_permission() -> None:
    assert ROUTE_PERMISSIONS[("GET", "/api/ad/users/directory")] == USER_BROWSE


def test_browse_is_reader_tier_but_separable() -> None:
    assert USER_BROWSE in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


def test_directory_is_denied_without_a_session(client: TestClient) -> None:
    assert client.get("/api/ad/users/directory").status_code == 401


def test_directory_is_denied_when_the_role_lacks_browse(client: TestClient) -> None:
    """A deployment can drop browse from Reader without breaking single-user lookup."""
    configure_auth(auth={"role_permissions": {"reader": ["user.view", "job.view"]}})
    sign_in(client, ROLE_READER)

    response = client.get("/api/ad/users/directory")
    assert response.status_code == 403
    assert USER_BROWSE in response.json()["detail"]
    # ...and search still works for that same role.
    assert client.get("/api/ad/users/search?q=a").status_code != 403


def test_build_filters_normalizes_route_input() -> None:
    filters = build_filters(q=" teresa ", status="nonsense", user_type="STAFF", stale_days=-1)
    assert filters.q == "teresa"
    assert filters.status == "all"
    assert filters.user_type == "staff"
    assert filters.stale_days is None


# ---------------------------------------------------------------------------
# last sign-in across both directories
# ---------------------------------------------------------------------------


def _cloud_user(dn: str, *, sign_in: datetime | None) -> dict:
    return {
        "userPrincipalName": "x@mvsu.edu",
        "mail": "x@mvsu.edu",
        "onPremisesDistinguishedName": dn,
        "signInActivity": (
            {"lastSignInDateTime": sign_in.isoformat().replace("+00:00", "Z")}
            if sign_in
            else None
        ),
    }


def _service_with_cloud(monkeypatch, users, cloud_users) -> DirectoryService:
    service = _pin_config(monkeypatch, DirectoryService())
    snapshot = DirectorySnapshot(
        captured_at=datetime.now(timezone.utc),
        search_base="DC=mvsu,DC=edu",
        ad_users=list(users),
        cloud_users=list(cloud_users),
        sources={
            "ad": {"ok": True, "count": len(users), "error": ""},
            "m365": {"ok": True, "count": len(cloud_users), "error": ""},
        },
    )
    monkeypatch.setattr(service.snapshot_service, "reload_config", lambda: None)
    monkeypatch.setattr(service.snapshot_service, "current_or_refresh", lambda **kw: snapshot)
    return service


def test_directory_reports_a_cloud_sign_in_the_ad_record_missed(monkeypatch) -> None:
    """Outlook Web and Teams never move lastLogonTimestamp."""
    user = _user("weblogin", last_logon_days=400)
    service = _service_with_cloud(
        monkeypatch,
        [user],
        [_cloud_user(user.dn, sign_in=datetime.now(timezone.utc) - timedelta(days=1))],
    )
    row = service.list_users()["rows"][0]
    assert row["last_sign_in_source"] == "m365"
    assert row["last_sign_in_days"] == 1
    # The AD-only value is still there for callers that specifically want it.
    assert row["last_logon_days"] == 400


def test_stale_filter_no_longer_catches_cloud_active_accounts(monkeypatch) -> None:
    """The bug this column exists to prevent: offering up an account in daily use."""
    user = _user("weblogin", last_logon_days=400)
    service = _service_with_cloud(
        monkeypatch,
        [user],
        [_cloud_user(user.dn, sign_in=datetime.now(timezone.utc) - timedelta(days=1))],
    )
    stale = service.list_users(filters=build_filters(stale_days=365))
    assert stale["total"] == 0


def test_stale_filter_still_catches_a_genuinely_idle_account(monkeypatch) -> None:
    user = _user("dormant", last_logon_days=400)
    service = _service_with_cloud(
        monkeypatch,
        [user],
        [_cloud_user(user.dn, sign_in=datetime.now(timezone.utc) - timedelta(days=500))],
    )
    stale = service.list_users(filters=build_filters(stale_days=365))
    assert stale["total"] == 1


def test_an_account_missing_from_m365_is_labelled_as_such(monkeypatch) -> None:
    user = _user("unsynced", last_logon_days=None)
    service = _service_with_cloud(monkeypatch, [user], [])
    row = service.list_users()["rows"][0]
    assert row["last_sign_in_state"] == "no_cloud_account"


def test_rows_fall_back_to_ad_when_the_snapshot_has_no_cloud_data(monkeypatch) -> None:
    """An AD-only snapshot must not claim accounts are missing from M365."""
    user = _user("someone", last_logon_days=5)
    service = _service(monkeypatch, [user])
    row = service.list_users()["rows"][0]
    assert row["last_sign_in_state"] == "seen"
    assert row["last_sign_in_source"] == "ad"
    assert row["last_sign_in_days"] == 5
