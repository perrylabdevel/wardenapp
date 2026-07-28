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
from app.transform.directory_filter import DirectoryFilters
from tests.conftest_security import configure_auth, disable_auth, sign_in

STUDENT_OU = "OU=process,OU=MVSU Students,DC=mvsu,DC=edu"
DISABLED_OU = "OU=DISABLED,DC=mvsu,DC=edu"


def _user(sam: str, *, ou_dn: str = STUDENT_OU, display: str = "", enabled: bool = True) -> ADUserRecord:
    name = display or sam.title()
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
        last_logon=datetime.now(timezone.utc) - timedelta(days=2),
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


def _service(monkeypatch, users: list[ADUserRecord], counter: dict | None = None) -> DirectoryService:
    service = _pin_config(monkeypatch, DirectoryService())

    def fake_scan(search_base, exclude_machine_accounts, ttl):
        if counter is not None:
            counter["calls"] = counter.get("calls", 0) + 1
        return users

    monkeypatch.setattr(service.audit_service, "cached_user_scan", fake_scan)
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


def test_refresh_bypasses_the_cache_ttl(monkeypatch) -> None:
    """refresh=True must reach the scan with ttl 0, not serve a stale sweep."""
    seen: list[int] = []
    service = _pin_config(monkeypatch, DirectoryService())
    monkeypatch.setattr(
        service.audit_service,
        "cached_user_scan",
        lambda base, exclude, ttl: (seen.append(ttl), [_user("a")])[1],
    )
    service.config.setdefault("ad_audit", {})["scan_cache_seconds"] = 600

    service.list_users()
    service.list_users(refresh=True)
    assert seen == [600, 0]


def test_directory_reuses_the_shared_scan_cache(monkeypatch) -> None:
    """Two browses inside the TTL cost one LDAP sweep, shared with audit."""
    clear_caches()
    counter = {"calls": 0}

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def scan_users(self, search_base, *, exclude_machine_accounts=True):
            counter["calls"] += 1
            return [_user("a")]

    service = _pin_config(monkeypatch, DirectoryService())
    monkeypatch.setattr(service.audit_service, "_ad_client", lambda: FakeClient())
    service.config.setdefault("ad_audit", {})["scan_cache_seconds"] = 600

    first = service.list_users()
    second = service.list_users()

    assert counter["calls"] == 1
    assert first["cached"] is False  # first browse performed the scan
    assert second["cached"] is True  # second was served from the shared cache
    assert second["cache_age_seconds"] >= 0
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
