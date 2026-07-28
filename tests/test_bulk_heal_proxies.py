"""Bulk proxy heal from the Users directory selection, and the batch-lookup permission."""

from __future__ import annotations

import pytest

from app.security.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    USER_LOOKUP_BATCH,
    USER_UPDATE,
)
from app.services.user_editor_service import UserEditorService

HEALTHY = ["SMTP:ok@mvsu.edu"]


class FakeClient:
    """Minimal AD client: one entry per DN, recording writes."""

    def __init__(self, users: dict[str, dict], fail_on: set[str] | None = None):
        self.users = users
        self.fail_on = fail_on or set()
        self.written: dict[str, list[str]] = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_user_detail(self, dn):
        if dn in self.fail_on:
            raise RuntimeError(f"LDAP read failed for {dn}")
        if dn not in self.users:
            raise ValueError(f"no such user {dn}")
        return self.users[dn]

    def set_proxy_addresses(self, dn, addresses):
        self.written[dn] = list(addresses)


def _user(dn, *, mail="teresa.jones@mvsu.edu", proxies=None, name="Teresa Jones"):
    return {
        "distinguished_name": dn,
        "display_name": name,
        "mail": mail,
        "user_principal_name": mail,
        "sam_account_name": "tjones",
        "extension_attribute3": "201247742",
        "proxy_addresses": list(proxies if proxies is not None else []),
    }


def _service(monkeypatch, client, *, bulk_max=50):
    service = UserEditorService()
    monkeypatch.setattr(service, "reload_config", lambda: None)
    monkeypatch.setattr(service, "_ad_client", lambda: client)
    service.editor_cfg = {"enabled": True, "allow_proxy_heal": True, "bulk_max": bulk_max}
    return service


def test_bulk_heal_writes_one_job_with_a_row_per_account(monkeypatch, tmp_path) -> None:
    dns = [f"CN=User{i},OU=x,DC=mvsu,DC=edu" for i in range(3)]
    client = FakeClient({dn: _user(dn, mail=f"user{i}@mvsu.edu") for i, dn in enumerate(dns)})
    service = _service(monkeypatch, client)

    job = service.bulk_heal_proxies(dns, dry_run=True)

    assert job.run_type == "user_heal"
    assert len(job.rows) == 3
    assert {row["distinguished_name"] for row in job.rows} == set(dns)


def test_dry_run_writes_nothing_to_ad(monkeypatch) -> None:
    dn = "CN=A,OU=x,DC=mvsu,DC=edu"
    client = FakeClient({dn: _user(dn, mail="a@mvsu.edu")})
    service = _service(monkeypatch, client)

    service.bulk_heal_proxies([dn], dry_run=True)
    assert client.written == {}

    service.bulk_heal_proxies([dn], dry_run=False)
    assert dn in client.written


def test_one_bad_account_does_not_abandon_the_batch(monkeypatch) -> None:
    good_a = "CN=A,OU=x,DC=mvsu,DC=edu"
    bad = "CN=B,OU=x,DC=mvsu,DC=edu"
    good_b = "CN=C,OU=x,DC=mvsu,DC=edu"
    client = FakeClient(
        {good_a: _user(good_a, mail="a@mvsu.edu"), good_b: _user(good_b, mail="c@mvsu.edu")},
        fail_on={bad},
    )
    service = _service(monkeypatch, client)

    job = service.bulk_heal_proxies([good_a, bad, good_b], dry_run=False)

    statuses = {row["distinguished_name"]: row["status"] for row in job.rows}
    assert statuses[bad] == "FAILED"
    assert statuses[good_a] != "FAILED"
    assert statuses[good_b] != "FAILED"
    # The accounts after the failure were still processed.
    assert good_b in client.written


def test_account_without_mail_is_reported_not_raised(monkeypatch) -> None:
    dn = "CN=NoMail,OU=x,DC=mvsu,DC=edu"
    client = FakeClient({dn: _user(dn, mail="")})
    service = _service(monkeypatch, client)

    job = service.bulk_heal_proxies([dn], dry_run=False)
    assert job.rows[0]["status"] == "FAILED"
    assert "mail is required" in job.rows[0]["messages"][0]


def test_batch_cap_is_enforced(monkeypatch) -> None:
    dns = [f"CN=User{i},OU=x,DC=mvsu,DC=edu" for i in range(6)]
    client = FakeClient({dn: _user(dn) for dn in dns})
    service = _service(monkeypatch, client, bulk_max=5)

    with pytest.raises(ValueError, match="batch cap is 5"):
        service.bulk_heal_proxies(dns, dry_run=True)


def test_empty_selection_is_rejected(monkeypatch) -> None:
    service = _service(monkeypatch, FakeClient({}))
    with pytest.raises(ValueError, match="at least one account"):
        service.bulk_heal_proxies(["", "   "], dry_run=True)


def test_bulk_respects_the_proxy_heal_kill_switch(monkeypatch) -> None:
    service = _service(monkeypatch, FakeClient({}))
    service.editor_cfg = {"enabled": True, "allow_proxy_heal": False}
    with pytest.raises(ValueError, match="allow_proxy_heal"):
        service.bulk_heal_proxies(["CN=A,DC=x"], dry_run=True)


def test_bulk_never_keeps_stale_aliases(monkeypatch) -> None:
    """Keeping stale aliases is a per-account judgement, not a batch default."""
    dn = "CN=A,OU=x,DC=mvsu,DC=edu"
    client = FakeClient({dn: _user(dn, mail="a@mvsu.edu", proxies=["SMTP:a@mvsu.edu", "smtp:old@mvsu.edu"])})
    service = _service(monkeypatch, client)

    seen = {}
    original = service._heal_one
    monkeypatch.setattr(
        service,
        "_heal_one",
        lambda client, dn, **kw: seen.update(kw) or original(client, dn, **kw),
    )
    service.bulk_heal_proxies([dn], dry_run=True)
    assert seen["keep_aliases"] == []


def test_single_and_bulk_share_one_implementation(monkeypatch) -> None:
    """Both paths must go through _heal_one so they cannot drift apart."""
    dn = "CN=A,OU=x,DC=mvsu,DC=edu"
    client = FakeClient({dn: _user(dn, mail="a@mvsu.edu")})
    service = _service(monkeypatch, client)

    calls = []
    original = service._heal_one
    monkeypatch.setattr(
        service,
        "_heal_one",
        lambda client, dn, **kw: calls.append(dn) or original(client, dn, **kw),
    )
    service.heal_proxies(dn, dry_run=True)
    service.bulk_heal_proxies([dn], dry_run=True)
    assert calls == [dn, dn]


# ---------------------------------------------------------------------------
# authorization
# ---------------------------------------------------------------------------


def test_bulk_heal_needs_the_same_permission_as_a_single_heal() -> None:
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/users/bulk-heal-proxies")] == USER_UPDATE
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/users/heal-proxies")] == USER_UPDATE


def test_name_lookup_moved_off_audit_run() -> None:
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/name-lookup")] == USER_LOOKUP_BATCH


def test_batch_lookup_is_reader_tier() -> None:
    assert USER_LOOKUP_BATCH in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
