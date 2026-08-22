"""Resetting one account's password — the write, the two modes, and the gates.

The property worth pinning hardest is the one that is invisible when it holds
and unrecoverable when it does not: no password reaches a job row, a report or
a response. Everything else here is ordinary wiring.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.ad.client import ADClient, ADConfig, ADServerConfig
from app.security.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    DESTRUCTIVE_ROUTES,
    ROLE_ADMIN,
    ROLE_OBSERVER,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    USER_PASSWORD_RESET,
)

BASE_DN = "DC=mvsu,DC=edu"
USER_DN = f"CN=Ashley Kingsbury,OU=process,OU=MVSU Students,{BASE_DN}"


# ---------------------------------------------------------------------------
# The LDAP write
# ---------------------------------------------------------------------------


def _client(*, found: bool = True) -> ADClient:
    client = ADClient(
        ADConfig(domain="mvsu.edu", base_dn=BASE_DN, servers=[ADServerConfig(host="dc.example.com")]),
        "user@example.com",
        "secret",
    )
    client._connection = MagicMock()
    client.search_one = MagicMock(  # type: ignore[method-assign]
        return_value={"userAccountControl": 512} if found else None
    )
    client._set_password = MagicMock()  # type: ignore[method-assign]
    client._modify = MagicMock()  # type: ignore[method-assign]
    return client


def test_reset_sets_the_password_and_marks_it_freshly_set() -> None:
    """-1 is what clears a must-change flag an earlier reset left behind."""
    client = _client()
    client.reset_user_password(USER_DN, "s3cret-value")

    client._set_password.assert_called_once_with(USER_DN, "s3cret-value")
    assert client._modify.call_args.args[1]["pwdLastSet"][0][1] == [-1]


def test_forcing_a_change_writes_zero() -> None:
    client = _client()
    client.reset_user_password(USER_DN, "s3cret-value", force_change=True)
    assert client._modify.call_args.args[1]["pwdLastSet"][0][1] == [0]


def test_reset_refuses_a_dn_that_is_not_a_user() -> None:
    client = _client(found=False)
    with pytest.raises(ValueError, match="not a user object"):
        client.reset_user_password(USER_DN, "s3cret-value")
    client._set_password.assert_not_called()


@pytest.mark.parametrize(
    ("dn", "password", "message"),
    [(USER_DN, "", "password is required"), ("", "s3cret-value", "distinguished_name is required")],
)
def test_reset_refuses_an_empty_argument(dn: str, password: str, message: str) -> None:
    client = _client()
    with pytest.raises(ValueError, match=message):
        client.reset_user_password(dn, password)
    client._set_password.assert_not_called()


def test_the_password_write_still_demands_ldaps() -> None:
    """The one guard that must not be reachable around: it lives in _set_password."""
    client = ADClient(
        ADConfig(domain="mvsu.edu", base_dn=BASE_DN, servers=[ADServerConfig(host="dc.example.com")]),
        "user@example.com",
        "secret",
    )
    client._connection = MagicMock()
    client._connection.server.ssl = False
    client.search_one = MagicMock(return_value={"userAccountControl": 512})  # type: ignore[method-assign]
    client._modify = MagicMock()  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="LDAPS"):
        client.reset_user_password(USER_DN, "s3cret-value")


# ---------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------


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


DETAIL = {
    "distinguished_name": USER_DN,
    "display_name": "Ashley Kingsbury",
    "sam_account_name": "ashley.kingsbury",
    "user_principal_name": "ashley.kingsbury@mvsu.edu",
    "mail": "ashley.kingsbury@mvsu.edu",
    "extension_attribute3": "201247742",
    "given_name": "Ashley",
    "surname": "Kingsbury",
}


def _service(*, detail: dict | None = None, editor_cfg: dict | None = None, ssl: bool = True):
    from app.services import user_editor_service as module

    service = module.UserEditorService.__new__(module.UserEditorService)
    service.config = {}
    service.reload_config = lambda: None
    service.audit = _StubAudit()
    service.editor_cfg = {"enabled": True, **(editor_cfg or {})}

    client = MagicMock()
    client.get_user_detail.return_value = dict(detail if detail is not None else DETAIL)
    client.connection.server.ssl = ssl
    client.__enter__ = lambda self_: client
    client.__exit__ = lambda *a: None
    service._ad_client = lambda: client
    return service, client


def test_formula_mode_builds_the_password_from_the_account() -> None:
    service, client = _service()
    service.reset_password(USER_DN, dry_run=False)

    client.reset_user_password.assert_called_once_with(
        USER_DN, "201247742@AK", force_change=False
    )
    assert service.audit.rows[0]["status"] == "PASSWORD_RESET"


def test_a_typed_password_is_the_one_that_is_written() -> None:
    service, client = _service()
    service.reset_password(USER_DN, dry_run=False, mode="custom", new_password="Correct-Horse-9")

    assert client.reset_user_password.call_args.args[1] == "Correct-Horse-9"
    assert service.audit.rows[0]["password_source"] == "custom"


def test_no_password_reaches_the_job_row() -> None:
    """Neither the typed one nor the derived one, under any key."""
    service, _ = _service()
    service.reset_password(USER_DN, dry_run=False, mode="custom", new_password="Correct-Horse-9")

    row = service.audit.rows[0]
    serialized = repr(row)
    assert "Correct-Horse-9" not in serialized
    assert "201247742@AK" not in serialized
    assert not [key for key in row if "password" in key and key != "password_source"]


def test_the_force_change_choice_reaches_the_client() -> None:
    service, client = _service()
    service.reset_password(USER_DN, dry_run=False, force_change=True)
    assert client.reset_user_password.call_args.kwargs["force_change"] is True
    assert service.audit.rows[0]["force_change"] is True


def test_a_dry_run_writes_nothing() -> None:
    service, client = _service()
    service.reset_password(USER_DN, dry_run=True, mode="custom", new_password="Correct-Horse-9")

    client.reset_user_password.assert_not_called()
    assert service.audit.rows[0]["status"] == "DRY_PASSWORD_RESET"


def test_a_dry_run_says_when_the_connection_could_not_carry_the_write() -> None:
    """Finding out about a plaintext bind on the rehearsal, not at the desk."""
    service, _ = _service(ssl=False)
    service.reset_password(USER_DN, dry_run=True)
    assert any("LDAPS" in message for message in service.audit.rows[0]["messages"])


def test_formula_mode_refuses_an_account_it_cannot_build_one_for() -> None:
    service, client = _service(detail={**DETAIL, "extension_attribute3": ""})
    with pytest.raises(ValueError, match="campus ID"):
        service.reset_password(USER_DN, dry_run=False)
    client.reset_user_password.assert_not_called()


def test_a_typed_password_below_the_floor_is_refused() -> None:
    service, client = _service(editor_cfg={"password_min_length": 12})
    with pytest.raises(ValueError, match="at least 12"):
        service.reset_password(USER_DN, dry_run=False, mode="custom", new_password="short")
    client.reset_user_password.assert_not_called()


def test_the_feature_can_be_switched_off_in_config() -> None:
    service, client = _service(editor_cfg={"allow_password_reset": False})
    with pytest.raises(ValueError, match="allow_password_reset"):
        service.reset_password(USER_DN, dry_run=False)
    client.reset_user_password.assert_not_called()


def test_an_ldap_failure_is_recorded_rather_than_raised() -> None:
    service, client = _service()
    client.reset_user_password.side_effect = RuntimeError(
        "set password: password rejected by domain policy"
    )
    service.reset_password(USER_DN, dry_run=False)

    row = service.audit.rows[0]
    assert row["status"] == "FAILED"
    assert "domain policy" in row["messages"][0]


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


def test_the_route_carries_the_permission_that_was_waiting_for_it() -> None:
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/users/reset-password")] == USER_PASSWORD_RESET
    assert USER_PASSWORD_RESET not in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
    assert USER_PASSWORD_RESET not in DEFAULT_ROLE_PERMISSIONS[ROLE_OBSERVER]
    assert USER_PASSWORD_RESET in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert USER_PASSWORD_RESET in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]


def test_the_reset_needs_a_typed_confirmation() -> None:
    assert DESTRUCTIVE_ROUTES[("POST", "/api/ad/users/reset-password")] == "RESET"


def test_the_request_model_is_a_dry_runnable() -> None:
    """Live mode is a real write, so it goes through the same commit gate."""
    from app.api.routes import UserPasswordResetRequest
    from app.security.dry_run import DryRunnable

    assert issubclass(UserPasswordResetRequest, DryRunnable)
    assert UserPasswordResetRequest(distinguished_name=USER_DN).dry_run is True
