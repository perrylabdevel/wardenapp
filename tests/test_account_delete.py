from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.ad.client import ADClient, ADConfig, ADServerConfig
from app.security.permissions import (
    AD_DELETE,
    DEFAULT_ROLE_PERMISSIONS,
    DESTRUCTIVE_ROUTES,
    ROLE_ADMIN,
    ROLE_OPERATOR,
    ROUTE_PERMISSIONS,
)
from app.services.remediation_service import account_delete_enabled

BASE_DN = "DC=mvsu,DC=edu"
USER_DN = f"CN=Ashley Kingsbury,OU=DISABLED,{BASE_DN}"


def _client(*, found: bool = True) -> ADClient:
    client = ADClient(
        ADConfig(domain="mvsu.edu", base_dn=BASE_DN, servers=[ADServerConfig(host="dc.example.com")]),
        "user@example.com",
        "secret",
    )
    connection = MagicMock()
    if found:
        entry = MagicMock()
        entry.configure_mock(**{"distinguishedName": MagicMock(value=USER_DN)})
        entry.mock_add_spec(["distinguishedName"])
        connection.entries = [entry]
    else:
        connection.entries = []
    connection.delete.return_value = True
    client._connection = connection
    return client


def test_delete_removes_the_object() -> None:
    client = _client()
    client.delete_user_account(USER_DN)
    client._connection.delete.assert_called_once_with(USER_DN)


def test_delete_refuses_a_dn_outside_the_base() -> None:
    client = _client()
    with pytest.raises(ValueError, match="outside"):
        client.delete_user_account("CN=Someone,DC=elsewhere,DC=edu")
    client._connection.delete.assert_not_called()


def test_delete_refuses_a_target_that_is_not_a_user() -> None:
    """A stale or mistyped DN landing on an OU would take its subtree with it."""
    client = _client(found=False)
    with pytest.raises(ValueError, match="not a user object"):
        client.delete_user_account(USER_DN)
    client._connection.delete.assert_not_called()


def test_delete_refuses_an_empty_dn() -> None:
    client = _client()
    with pytest.raises(ValueError, match="required"):
        client.delete_user_account("")
    client._connection.delete.assert_not_called()


def test_delete_surfaces_an_ldap_refusal() -> None:
    client = _client()
    client._connection.delete.return_value = False
    client._connection.result = {"description": "insufficientAccessRights", "message": ""}
    with pytest.raises(RuntimeError, match="insufficientAccessRights"):
        client.delete_user_account(USER_DN)


def test_config_gate_is_off_by_default() -> None:
    assert account_delete_enabled({}) is False
    assert account_delete_enabled({"remediation": {}}) is False
    assert account_delete_enabled({"remediation": {"allow_account_delete": False}}) is False
    assert account_delete_enabled({"remediation": {"allow_account_delete": True}}) is True


def test_delete_is_admin_only() -> None:
    """Disable-and-move is reversible and operator-tier; deletion is neither."""
    assert ROUTE_PERMISSIONS[("POST", "/api/ad/users/delete")] == AD_DELETE
    assert AD_DELETE not in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert AD_DELETE in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]


def test_delete_requires_a_typed_confirmation() -> None:
    assert DESTRUCTIVE_ROUTES[("POST", "/api/ad/users/delete")] == "DELETE"


def test_service_refuses_when_the_config_gate_is_off(monkeypatch, tmp_path) -> None:
    """The gate is checked before any AD connection is opened."""
    from app.services import remediation_service as module

    service = module.RemediationService.__new__(module.RemediationService)
    service.config = {"remediation": {"allow_account_delete": False}}
    service.reload_config = lambda: None
    opened = []
    service._ad_client = lambda: opened.append(1)

    with pytest.raises(ValueError, match="Account deletion is disabled"):
        service.delete_accounts([{"distinguished_name": USER_DN}], dry_run=True)
    assert opened == []


def test_service_refuses_even_a_dry_run_when_gated() -> None:
    """A rehearsal of a forbidden action is still a forbidden action."""
    from app.services import remediation_service as module

    service = module.RemediationService.__new__(module.RemediationService)
    service.config = {}
    service.reload_config = lambda: None
    with pytest.raises(ValueError, match="Account deletion is disabled"):
        service.delete_accounts([], dry_run=True)
