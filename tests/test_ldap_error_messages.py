"""Turning an LDAP refusal into something an operator can act on.

Reported from the live install: a manual create failed with

    set password: LDAPUnwillingToPerformResult - 53 - unwillingToPerform - None
    - 0000052D: SvcErr: DSID-031A126C, problem 5003 (WILL_NOT_PERFORM), data 0

which says nothing about what to do. `0000052D` is AD's code for "the password
was refused by the policy", and the reading of it should not be something every
operator has to go and look up.

There *was* a friendlier message for exactly this case, and it had never once
been seen: it lived in `_format_ldap_error`, which only runs when
`connection.modify()` returns False — and the connection is built with
`raise_exceptions=True`, so a server-side refusal throws instead. The branch was
unreachable for the failure it was written for.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from ldap3.core.exceptions import LDAPOperationResult

from app.ad.client import ADClient, ADConfig, ADServerConfig, explain_ldap_failure

BASE_DN = "DC=mvsu,DC=edu"
USER_DN = f"CN=Test User,OU=process,{BASE_DN}"

#: Exactly what the install reported, message and all.
PASSWORD_POLICY_MESSAGE = (
    "0000052D: SvcErr: DSID-031A126C, problem 5003 (WILL_NOT_PERFORM), data 0"
)


def _client() -> ADClient:
    client = ADClient(
        ADConfig(domain="mvsu.edu", base_dn=BASE_DN, servers=[ADServerConfig(host="dc.example.com")]),
        "user@example.com",
        "secret",
    )
    client._connection = MagicMock()
    return client


def test_the_reported_failure_now_names_the_password_policy() -> None:
    explained = explain_ldap_failure("set password", PASSWORD_POLICY_MESSAGE)
    assert "domain password policy" in explained
    # The reading is a reading. The original still travels with it, because it is
    # what gets pasted into a search when the reading is wrong.
    assert PASSWORD_POLICY_MESSAGE in explained


def test_it_says_where_a_short_password_comes_from() -> None:
    """The formula is the actionable part: a short ID makes a short password."""
    explained = explain_ldap_failure("set password", PASSWORD_POLICY_MESSAGE)
    assert "{ID}@{FirstInitial}{LastInitial}" in explained
    assert "fine-grained" in explained


#: How a refused *bind* reports itself — the code is at the end, after `data`,
#: and the leading number is a Windows status rather than the reason.
BIND_MESSAGE = "80090308: LdapErr: DSID-0C09042A, comment: AcceptSecurityContext error, data {}, v1db1"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("525", "does not exist"),
        ("52e", "bind credentials are wrong"),
        ("533", "disabled"),
        ("775", "locked out"),
        ("532", "password has expired"),
    ],
)
def test_the_codes_a_failed_bind_reports_are_decoded(code: str, expected: str) -> None:
    assert expected in explain_ldap_failure("bind", BIND_MESSAGE.format(code))


def test_the_trailing_data_0_of_a_modify_does_not_mask_the_real_code() -> None:
    """`0000052D: ... data 0` carries both; the leading one is the reason."""
    explained = explain_ldap_failure("set password", PASSWORD_POLICY_MESSAGE)
    assert "domain password policy" in explained


def test_a_rights_problem_is_named_even_without_a_code() -> None:
    explained = explain_ldap_failure("set password", "insufficientAccessRights")
    assert "Reset Password" in explained


def test_an_unmapped_error_is_passed_through_unchanged() -> None:
    """No invented reading for something we do not recognise."""
    assert explain_ldap_failure("move user", "some novel thing") == "move user: some novel thing"


def test_an_empty_message_still_names_the_step() -> None:
    assert explain_ldap_failure("set password", "") == "set password: unknown error"


def test_the_explanation_reaches_the_operator_through_the_raising_path() -> None:
    """The regression that mattered: `raise_exceptions=True` means ldap3 throws.

    A test on `explain_ldap_failure` alone would have passed for as long as the
    old code was broken, because the old code had the right sentence in the
    wrong branch. This drives `_modify` the way the server actually fails it.
    """
    client = _client()
    client.connection.modify.side_effect = LDAPOperationResult(
        result=53,
        description="unwillingToPerform",
        dn=None,
        message=PASSWORD_POLICY_MESSAGE,
    )

    with pytest.raises(RuntimeError, match="domain password policy"):
        client._modify(USER_DN, {"unicodePwd": []}, step="set password")


def test_a_create_that_fails_at_the_password_removes_the_half_made_object() -> None:
    """No orphan disabled account left behind by the reported failure."""
    client = _client()
    client.connection.add.return_value = True
    client._set_password = MagicMock(  # type: ignore[method-assign]
        side_effect=RuntimeError("set password: refused")
    )

    with pytest.raises(RuntimeError):
        client.create_user(
            target_ou=f"OU=process,{BASE_DN}",
            sam_account_name="test.user",
            user_principal_name="test.user@mvsu.edu",
            given_name="Test",
            surname="User",
            display_name="Test User",
            mail="test.user@mvsu.edu",
            password="short",
            extension_attribute1="Student",
            extension_attribute3="123",
            extension_attribute9="",
            usage_location="US",
            account_enabled=True,
            force_password_change=False,
        )

    assert client.connection.delete.called, "the disabled object was left in AD"
