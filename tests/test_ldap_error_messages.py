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
    client.connection.entries = []  # nothing in the OU yet, so the CN is free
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


# ---------------------------------------------------------------------------
# the cause behind the reported failure: an ID carrying the account's own name
# ---------------------------------------------------------------------------


class TestPasswordIdentityConflict:
    """AD refuses a password containing the account's own name.

    Reported case: the operator created a vendor account with the ID
    `VENDOR:hailey.estrada`. Warden derives the first password from the ID, so
    the password became `VENDOR:hailey.estrada@HE` — which contains the
    sAMAccountName `hailey.estrada` in full. Complexity refuses that every time,
    with the same 0000052D it uses for a password that is merely too short. At
    23 characters, length was never the problem.
    """

    def test_the_reported_id_is_caught(self) -> None:
        from app.transform.names import build_password, password_identity_conflict

        password = build_password("VENDOR:hailey.estrada", "Holly", "Estrada")
        assert password_identity_conflict(
            password,
            sam_account_name="hailey.estrada",
            display_name_value="Hailey Estrada",
        ) == "hailey.estrada"

    def test_the_braced_variant_is_caught_too(self) -> None:
        """`{VENDOR:hailey.estrada}` was the operator's first attempt."""
        from app.transform.names import build_password, password_identity_conflict

        password = build_password("{VENDOR:hailey.estrada}", "Holly", "Estrada")
        assert password_identity_conflict(
            password, sam_account_name="hailey.estrada", display_name_value="Hailey Estrada"
        )

    def test_a_campus_id_never_collides(self) -> None:
        from app.transform.names import build_password, password_identity_conflict

        password = build_password("201247742", "Holly", "Estrada")
        assert password_identity_conflict(
            password, sam_account_name="hailey.estrada", display_name_value="Hailey Estrada"
        ) == ""

    def test_a_vendor_id_without_the_name_is_fine(self) -> None:
        """The fix the operator can apply today, with no code change."""
        from app.transform.names import build_password, password_identity_conflict

        password = build_password("VENDOR-4821", "Holly", "Estrada")
        assert password_identity_conflict(
            password, sam_account_name="hailey.estrada", display_name_value="Hailey Estrada"
        ) == ""

    def test_a_display_name_token_counts_even_without_the_sam(self) -> None:
        """AD splits the display name and checks every token of three or more."""
        from app.transform.names import password_identity_conflict

        assert password_identity_conflict(
            "estrada-2026@HE", sam_account_name="h.estrada99", display_name_value="Hailey Estrada"
        ) == "Estrada"

    def test_a_two_letter_name_is_below_the_rule(self) -> None:
        """AD ignores tokens shorter than three characters, and so does this."""
        from app.transform.names import password_identity_conflict

        assert password_identity_conflict(
            "vendor-jo-1@JW", sam_account_name="", display_name_value="Jo Wu"
        ) == ""

    def test_the_match_ignores_case(self) -> None:
        from app.transform.names import password_identity_conflict

        assert password_identity_conflict(
            "XX-HAILEY.ESTRADA@HE", sam_account_name="hailey.estrada", display_name_value=""
        ) == "hailey.estrada"

    def test_an_empty_password_conflicts_with_nothing(self) -> None:
        from app.transform.names import password_identity_conflict

        assert password_identity_conflict("", sam_account_name="hailey.estrada") == ""


def test_the_create_preview_warns_before_the_domain_controller_does(monkeypatch) -> None:
    """The point of the check: say it in the preview, not at the last LDAP step.

    Without this the operator gets a create that builds the object, fails at
    `set password`, rolls the object back, and reports a policy error that does
    not name which rule was broken.
    """
    import app.services.import_service as import_module
    from app.services import user_editor_service as module

    service = module.UserEditorService.__new__(module.UserEditorService)
    service.config = {}
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True, "allow_create": True}

    planned = {
        "action": "CREATE",
        "status": "CREATE",
        "sam_account_name": "hailey.estrada",
        "display_name": "Hailey Estrada",
        "messages": ["UCID missing in CSV — extensionAttribute9 will not be set"],
    }
    # `plan_manual_create` imports ImportService inside the function, so the
    # module it reaches for is the one to replace.
    import_service = MagicMock()
    import_service.preview_rows.return_value = ([planned], [])
    monkeypatch.setattr(import_module, "ImportService", lambda *a, **k: import_service)

    result = service.plan_manual_create(
        user_type="staff",
        given_name="Holly",
        surname="Estrada",
        student_id="VENDOR:hailey.estrada",
    )

    messages = " ".join(result["planned_row"]["messages"])
    assert "hailey.estrada" in messages
    assert "complexity" in messages
    # The pre-existing warning is kept, not replaced.
    assert "UCID missing" in messages


# ---------------------------------------------------------------------------
# Same-name people in one OU
# ---------------------------------------------------------------------------


def _create(client: ADClient, *, display_name: str = "John Smith", sam: str = "jsmith2") -> str:
    return client.create_user(
        target_ou=f"OU=process,{BASE_DN}",
        sam_account_name=sam,
        user_principal_name=f"{sam}@mvsu.edu",
        given_name="John",
        surname="Smith",
        display_name=display_name,
        mail=f"{sam}@mvsu.edu",
        password="Long-enough-1",
        extension_attribute1="Student",
        extension_attribute3="123",
        extension_attribute9="",
        usage_location="US",
        account_enabled=True,
        force_password_change=False,
    )


def _existing_dns(client: ADClient, existing: set[str]) -> None:
    """Make the connection answer a base search as if `existing` were in AD."""

    def search(*, search_base, **kwargs):
        client.connection.entries = [object()] if search_base in existing else []
        return True

    client.connection.search.side_effect = search
    client.connection.add.return_value = True
    client._set_password = MagicMock()  # type: ignore[method-assign]
    client._modify = MagicMock()  # type: ignore[method-assign]
    client._set_usage_location = MagicMock()  # type: ignore[method-assign]


def test_a_second_john_smith_in_the_ou_gets_a_distinct_cn() -> None:
    client = _client()
    _existing_dns(client, {f"CN=John Smith,OU=process,{BASE_DN}"})
    dn = _create(client)
    assert dn == f"CN=John Smith (jsmith2),OU=process,{BASE_DN}"
    added_dn, = client.connection.add.call_args.args
    assert added_dn == dn
    # displayName is the business rule and stays "First Last".
    assert client.connection.add.call_args.kwargs["attributes"]["displayName"] == "John Smith"


def test_a_free_cn_is_used_as_is() -> None:
    client = _client()
    _existing_dns(client, set())
    assert _create(client) == f"CN=John Smith,OU=process,{BASE_DN}"


def test_a_failed_rollback_names_the_object_left_behind() -> None:
    client = _client()
    _existing_dns(client, set())
    client._set_password = MagicMock(side_effect=RuntimeError("set password: refused"))  # type: ignore[method-assign]
    client.connection.delete.side_effect = RuntimeError("insufficient access")
    with pytest.raises(RuntimeError) as raised:
        _create(client)
    message = str(raised.value)
    assert "set password: refused" in message
    assert "could not be removed" in message
    assert f"CN=John Smith,OU=process,{BASE_DN}" in message
