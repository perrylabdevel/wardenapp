from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.ad.client import ADClient, ADConfig, ADServerConfig
from app.security.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    ROLE_ADMIN,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    USER_DISABLE,
    USER_ENABLE,
)

BASE_DN = "DC=mvsu,DC=edu"
USER_DN = f"CN=Ashley Kingsbury,OU=DISABLED,{BASE_DN}"
PROCESS_OU = f"OU=process,OU=MVSU Students,{BASE_DN}"


def _client(uac: object = 514) -> ADClient:
    client = ADClient(
        ADConfig(domain="mvsu.edu", base_dn=BASE_DN, servers=[ADServerConfig(host="dc.example.com")]),
        "user@example.com",
        "secret",
    )
    client._connection = MagicMock()
    client.search_one = MagicMock(  # type: ignore[method-assign]
        return_value=None if uac is None else {"userAccountControl": uac}
    )
    client._modify = MagicMock()  # type: ignore[method-assign]
    return client


def test_enable_clears_only_the_disabled_bit() -> None:
    """65536 is "password never expires" — enabling must not silently drop it."""
    client = _client(uac=514 | 65536)
    assert client.enable_user_account(USER_DN) is True
    changes = client._modify.call_args.args[1]
    assert changes["userAccountControl"][0][1] == [512 | 65536]


def test_enable_is_a_no_op_on_an_enabled_account() -> None:
    client = _client(uac=512)
    assert client.enable_user_account(USER_DN) is False
    client._modify.assert_not_called()


def test_enable_refuses_a_dn_that_is_not_a_user() -> None:
    client = _client(uac=None)
    with pytest.raises(ValueError, match="not a user object"):
        client.enable_user_account(USER_DN)
    client._modify.assert_not_called()


def test_enable_refuses_an_empty_dn() -> None:
    client = _client()
    with pytest.raises(ValueError, match="required"):
        client.enable_user_account("")
    client._modify.assert_not_called()


def test_enable_is_its_own_permission() -> None:
    """Retiring an account and putting one back are different trusts."""
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/users/enable")] == USER_ENABLE
    assert USER_ENABLE != USER_DISABLE
    assert USER_ENABLE not in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
    assert USER_ENABLE in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert USER_ENABLE in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]


class _StubAudit:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def create_job(self, **kwargs):
        self.job = MagicMock(rows=self.rows, **kwargs)
        return self.job

    def append_event(self, job, row):
        self.rows.append(row)

    def summarize(self, job):
        return None

    def save_job(self, job):
        return None


def _service(*, enabled_already=False, moved_to: str | None = None, error: Exception | None = None):
    from app.services import remediation_service as module

    service = module.RemediationService.__new__(module.RemediationService)
    service.config = {}
    service.reload_config = lambda: None
    service.audit = _StubAudit()

    client = MagicMock()
    client.enable_user_account.return_value = not enabled_already
    if error is not None:
        client.enable_user_account.side_effect = error
    client.move_user_to_ou.return_value = moved_to or USER_DN
    client.find_user_by_dn.return_value = MagicMock(enabled=enabled_already)
    client.__enter__ = lambda self_: client
    client.__exit__ = lambda *a: None
    service._ad_client = lambda: client
    return service, client


def test_enable_moves_to_the_chosen_ou(monkeypatch) -> None:
    moved = f"CN=Ashley Kingsbury,{PROCESS_OU}"
    service, client = _service(moved_to=moved)
    monkeypatch.setattr("app.services.remediation_service.SnapshotService", MagicMock())

    service.enable_accounts([{"distinguished_name": USER_DN}], dry_run=False, target_ou=PROCESS_OU)

    client.enable_user_account.assert_called_once_with(USER_DN)
    assert client.move_user_to_ou.call_args.args == (USER_DN, PROCESS_OU)
    row = service.audit.rows[0]
    assert row["status"] == "ENABLED"
    assert row["distinguished_name"] == moved
    assert PROCESS_OU in row["details"]


def test_enable_without_an_ou_leaves_the_account_where_it_is(monkeypatch) -> None:
    """Empty target_ou is a choice — enable in place — not a missing value."""
    service, client = _service()
    monkeypatch.setattr("app.services.remediation_service.SnapshotService", MagicMock())

    service.enable_accounts([{"distinguished_name": USER_DN}], dry_run=False, target_ou="")

    client.move_user_to_ou.assert_not_called()
    assert service.audit.rows[0]["status"] == "ENABLED"


def test_dry_run_writes_nothing_and_names_the_destination() -> None:
    service, client = _service()
    service.enable_accounts([{"distinguished_name": USER_DN}], dry_run=True, target_ou=PROCESS_OU)

    client.enable_user_account.assert_not_called()
    client.move_user_to_ou.assert_not_called()
    row = service.audit.rows[0]
    assert row["status"] == "DRY_ENABLE"
    assert PROCESS_OU in row["details"]


def test_dry_run_says_when_the_account_is_already_enabled() -> None:
    service, _ = _service(enabled_already=True)
    service.enable_accounts([{"distinguished_name": USER_DN}], dry_run=True, target_ou="")
    assert "Already enabled" in service.audit.rows[0]["details"]


def test_a_row_without_a_dn_is_recorded_not_raised() -> None:
    service, client = _service()
    service.enable_accounts([{"distinguished_name": ""}], dry_run=False)
    assert service.audit.rows[0]["status"] == "FAILED"
    client.enable_user_account.assert_not_called()


def test_one_failure_does_not_abort_the_rest(monkeypatch) -> None:
    service, client = _service(error=RuntimeError("insufficientAccessRights"))
    monkeypatch.setattr("app.services.remediation_service.SnapshotService", MagicMock())

    service.enable_accounts(
        [{"distinguished_name": USER_DN}, {"distinguished_name": f"CN=Other,{BASE_DN}"}],
        dry_run=False,
    )
    assert [row["status"] for row in service.audit.rows] == ["FAILED", "FAILED"]
    assert "insufficientAccessRights" in service.audit.rows[0]["details"]


def test_snapshot_records_the_account_as_enabled_again() -> None:
    """The mirror of the retire correction — no re-scan to learn what we just did."""
    from datetime import datetime, timezone

    from app.services.snapshot_service import DirectorySnapshot
    from app.ad.user_record import ADUserRecord

    record = ADUserRecord(
        dn=USER_DN,
        ou=f"OU=DISABLED,{BASE_DN}",
        sam_account_name="ashley.kingsbury",
        user_principal_name="ashley.kingsbury@mvsu.edu",
        mail="ashley.kingsbury@mvsu.edu",
        extension_attribute3="201247742",
        extension_attribute9="",
        given_name="Ashley",
        surname="Kingsbury",
        display_name="Ashley Kingsbury",
        enabled=False,
        last_logon=None,
        when_created=None,
    )
    snapshot = DirectorySnapshot(
        captured_at=datetime.now(timezone.utc),
        search_base=BASE_DN,
        ad_users=[record],
        cloud_users=[],
    )
    moved = f"CN=Ashley Kingsbury,{PROCESS_OU}"
    assert snapshot.apply_enable(USER_DN, moved) is True
    assert snapshot.ad_users[0].enabled is True
    assert snapshot.ad_users[0].dn == moved
