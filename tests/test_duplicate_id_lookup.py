from __future__ import annotations

from unittest.mock import MagicMock

from app.ad.client import (
    ADClient,
    ADConfig,
    ADServerConfig,
    ADUserSummary,
    excluded_ous_from_config,
    rank_ad_candidates,
)

DISABLED_OU = "OU=DISABLED,DC=mvsu,DC=edu"

# The pair that started this: one campus ID on two accounts, the dead one
# misspelled and parked in an OU the Directory grid hides.
CHRISINA = ADUserSummary(
    dn="CN=Chrisina Mcnally,OU=DISABLED,DC=mvsu,DC=edu",
    sam_account_name="chrisina.mcnally",
    user_principal_name="chrisina.mcnally@mvsu.edu",
    mail="chrisina.mcnally@mvsu.edu",
    extension_attribute3="202445641",
    given_name="Chrisina",
    surname="Mcnally",
    display_name="Chrisina Mcnally",
    enabled=False,
    when_changed="20240101000000.0Z",
)
CHRISTINA = ADUserSummary(
    dn="CN=Christina Mcnally,OU=DirsyncTesting OU,DC=mvsu,DC=edu",
    sam_account_name="christina.mcnally",
    user_principal_name="christina.mcnally@mvsu.edu",
    mail="christina.mcnally@mvsu.edu",
    extension_attribute3="202445641",
    given_name="Christina",
    surname="Mcnally",
    display_name="Christina Mcnally",
    enabled=True,
    when_changed="20260101000000.0Z",
)


def _summary(dn: str, *, enabled: bool = True, when_changed: str = "") -> ADUserSummary:
    return ADUserSummary(
        dn=dn,
        sam_account_name="x",
        user_principal_name="x@mvsu.edu",
        mail="x@mvsu.edu",
        extension_attribute3="202445641",
        enabled=enabled,
        when_changed=when_changed,
    )


def test_excluded_ou_account_loses_to_live_account() -> None:
    ranked = rank_ad_candidates([CHRISINA, CHRISTINA], deprioritize_ous=[DISABLED_OU])
    assert [c.given_name for c in ranked] == ["Christina", "Chrisina"]


def test_excluded_ou_account_is_still_returned() -> None:
    ranked = rank_ad_candidates([CHRISINA], deprioritize_ous=[DISABLED_OU])
    assert [c.dn for c in ranked] == [CHRISINA.dn]


def test_ranking_does_not_depend_on_dc_answer_order() -> None:
    forward = rank_ad_candidates([CHRISINA, CHRISTINA], deprioritize_ous=[DISABLED_OU])
    reverse = rank_ad_candidates([CHRISTINA, CHRISINA], deprioritize_ous=[DISABLED_OU])
    assert [c.dn for c in forward] == [c.dn for c in reverse]


def test_disabled_account_loses_without_any_excluded_ous() -> None:
    ranked = rank_ad_candidates([CHRISINA, CHRISTINA])
    assert ranked[0].dn == CHRISTINA.dn


def test_most_recently_changed_wins_among_equals() -> None:
    old = _summary("CN=A,OU=Staff,DC=mvsu,DC=edu", when_changed="20200101000000.0Z")
    new = _summary("CN=B,OU=Staff,DC=mvsu,DC=edu", when_changed="20260101000000.0Z")
    assert rank_ad_candidates([old, new])[0].dn == new.dn


def test_identical_candidates_tie_break_on_dn() -> None:
    b = _summary("CN=B,OU=Staff,DC=mvsu,DC=edu")
    a = _summary("CN=A,OU=Staff,DC=mvsu,DC=edu")
    assert [c.dn for c in rank_ad_candidates([b, a])] == [a.dn, b.dn]


def test_excluded_ous_from_config_reads_ad_audit() -> None:
    assert excluded_ous_from_config({"ad_audit": {"exclude_ous": [DISABLED_OU]}}) == [DISABLED_OU]
    assert excluded_ous_from_config({}) == []
    assert excluded_ous_from_config({"ad_audit": {"exclude_ous": None}}) == []


def _client_returning(entries: list[dict[str, str]]) -> ADClient:
    client = ADClient(
        ADConfig(
            domain="mvsu.edu",
            base_dn="DC=mvsu,DC=edu",
            servers=[ADServerConfig(host="dc.example.com")],
        ),
        "user@example.com",
        "secret",
        deprioritize_ous=[DISABLED_OU],
    )
    connection = MagicMock()
    connection.entries = [_fake_entry(entry) for entry in entries]
    client._connection = connection
    return client


def _fake_entry(values: dict[str, str]) -> MagicMock:
    entry = MagicMock()
    entry.configure_mock(**{name: MagicMock(value=value) for name, value in values.items()})
    # hasattr() must be False for attributes this object does not carry.
    entry.mock_add_spec(list(values))
    return entry


def test_find_user_by_student_id_skips_the_excluded_duplicate() -> None:
    client = _client_returning(
        [
            {
                "distinguishedName": CHRISINA.dn,
                "sAMAccountName": "chrisina.mcnally",
                "givenName": "Chrisina",
                "extensionAttribute3": "202445641",
                "userAccountControl": "514",
                "whenChanged": "20240101000000.0Z",
            },
            {
                "distinguishedName": CHRISTINA.dn,
                "sAMAccountName": "christina.mcnally",
                "givenName": "Christina",
                "extensionAttribute3": "202445641",
                "userAccountControl": "512",
                "whenChanged": "20260101000000.0Z",
            },
        ]
    )
    found = client.find_user_by_student_id("202445641")
    assert found is not None
    assert found.dn == CHRISTINA.dn
    assert found.enabled is True
    assert [c.dn for c in client.find_users_by_student_id("202445641")] == [CHRISTINA.dn, CHRISINA.dn]


def test_find_user_by_student_id_returns_none_when_unmatched() -> None:
    assert _client_returning([]).find_user_by_student_id("202445641") is None
