"""Quick search: ranking, formats, and the promise that it never phones out.

The ranking here is not a matter of taste. Every threshold came from measuring a
production snapshot, and most are the opposite of the obvious choice — a campus
ID matches on its *last* digits because the first ones are a year, and a bare
number is as likely to be an ID as a `V`-prefixed one because 81% of them are.
These tests pin the measurements, so a later "simplification" has to argue with
a failing test rather than with a comment.

The one that matters most is `test_a_search_never_touches_the_directory`. The
whole point of this path is that it costs no network call; a regression there
would be invisible in every other test and obvious only to whoever is typing.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.ad.user_record import ADUserRecord
from app.services.directory_service import DirectoryService
from app.services.snapshot_service import DirectorySnapshot
from app.transform.people_search import (
    TIER_NAMES,
    EXACT_ID,
    EXACT_IDENTITY,
    ID_PREFIX,
    ID_SUFFIX,
    NAME_PREFIX,
    SUBSTRING,
    TWO_TOKEN_NAME,
    build_index,
    fold,
    id_digits,
    parse_query,
    score,
)
from app.transform.people_search import search as search_people

BASE_DN = "DC=mvsu,DC=edu"
STUDENTS = f"OU=Active Students,OU=MVSU Students,{BASE_DN}"
DISABLED = f"OU=DISABLED,{BASE_DN}"


def account(
    sam: str,
    *,
    given: str = "",
    surname: str = "",
    display: str = "",
    mail: str = "",
    upn: str = "",
    campus_id: str = "",
    ou_dn: str = STUDENTS,
    enabled: bool = True,
) -> ADUserRecord:
    return ADUserRecord(
        dn=f"CN={display or sam},{ou_dn}",
        ou=ou_dn,
        sam_account_name=sam,
        user_principal_name=upn or f"{sam}@mvsu.edu",
        mail=mail or f"{sam}@mvsu.edu",
        extension_attribute3=campus_id,
        extension_attribute9="",
        given_name=given,
        surname=surname,
        display_name=display,
        enabled=enabled,
        last_logon=None,
        when_created=None,
    )


PEOPLE = [
    account("melliott3", given="Maria", surname="Elliott", display="Maria Elliott", campus_id="202195688"),
    account("tward", given="Theo", surname="Ward", display="Theo Ward", campus_id="V00243241"),
    account("jsmith", given="John", surname="Smith", display="John Smith", campus_id="202100042"),
    account("asmith", given="Ana", surname="Smith", display="Ana Smith", campus_id="202195689"),
    # No display name — 30% of the real directory looks like this.
    account("bmunoz", given="Beatriz", surname="Muñoz", campus_id="202188877"),
    # Parked in the excluded OU.
    account("oldward", given="Theo", surname="Ward", display="Theo Ward (old)", campus_id="201900001", ou_dn=DISABLED),
]

CLOUD = [
    {
        "id": "cloud-1",
        "displayName": "Ruth Cloudonly",
        "givenName": "Ruth",
        "surname": "Cloudonly",
        "userPrincipalName": "rcloud@mvsu.edu",
        "mail": "rcloud@mvsu.edu",
        "onPremisesDistinguishedName": "",
    },
    # Already in AD — must not appear twice.
    {
        "id": "cloud-2",
        "displayName": "Maria Elliott",
        "userPrincipalName": "melliott3@mvsu.edu",
        "mail": "melliott3@mvsu.edu",
        "onPremisesDistinguishedName": f"CN=Maria Elliott,{STUDENTS}",
    },
]


@pytest.fixture
def index():
    return build_index(PEOPLE, CLOUD)


def find(index, query, **kwargs):
    accounts, tiers, total, withheld = search_people(index, query, **kwargs)
    return [a.sam_account_name or a.cloud_id for a in accounts], tiers, total, withheld


# ---------------------------------------------------------------------------
# folding and ID formats
# ---------------------------------------------------------------------------


def test_folding_ignores_case_and_accents() -> None:
    assert fold("Muñoz") == fold("munoz") == "munoz"
    assert fold("  Elliott ") == "elliott"
    assert fold(None) == ""


def test_both_campus_id_formats_reduce_to_the_same_space() -> None:
    """81% of IDs are bare digits, 18% carry a V. One comparison has to cover both."""
    assert id_digits("V00243241") == "00243241"
    assert id_digits("v00243241") == "00243241"
    assert id_digits("202195688") == "202195688"
    # Neither format: matched literally instead, never as digits.
    assert id_digits("VENDOR:ACME") == ""
    assert id_digits("123456789@XX") == ""
    assert id_digits("") == ""


def test_an_id_is_found_by_either_spelling(index) -> None:
    for query in ("V00243241", "v00243241", "00243241"):
        names, tiers, _, _ = find(index, query)
        assert names == ["tward"], query
        assert tiers[0] == EXACT_ID


def test_a_literal_id_that_is_neither_format_still_matches() -> None:
    index = build_index([account("vendorsvc", campus_id="VENDOR:ACME")], [])
    names, tiers, _, _ = find(index, "vendor:acme")
    assert names == ["vendorsvc"]
    assert tiers[0] == EXACT_ID


# ---------------------------------------------------------------------------
# ranking
# ---------------------------------------------------------------------------


def test_the_last_digits_of_an_id_match_and_the_first_ones_do_not() -> None:
    """The measurement that shapes the whole ID rule.

    Production IDs are year-stamped, so four leading digits average 205 accounts
    and at worst 2,007, while four trailing digits average 1.9. Matching the
    start of a short numeric query would drown every result it belongs in.
    """
    index = build_index(
        [
            account("a", surname="Anders", campus_id="202100001"),
            account("b", surname="Barnes", campus_id="202100002"),
            account("c", surname="Chen", campus_id="202195688"),
        ],
        [],
    )
    names, tiers, _, _ = find(index, "5688")
    assert names == ["c"]
    assert tiers[0] == ID_SUFFIX

    # `2021` is a year prefix: it must not pull in the whole cohort.
    names, _, total, _ = find(index, "2021")
    assert names == [] and total == 0

    # Seven digits is where a prefix finally means something.
    names, tiers, _, _ = find(index, "2021000")
    assert set(names) == {"a", "b"}
    assert tiers[0] == ID_PREFIX


def test_a_short_number_is_not_an_id_lookup(index) -> None:
    assert find(index, "202")[2] == 0
    assert find(index, "20")[2] == 0


def test_exact_account_name_outranks_a_name_prefix() -> None:
    index = build_index(
        [
            account("ward", given="Wanda", surname="Ainsley", display="Wanda Ainsley"),
            account("wardlow", given="Kim", surname="Wardlow", display="Kim Wardlow"),
        ],
        [],
    )
    names, tiers, _, _ = find(index, "ward")
    assert names[0] == "ward"
    assert tiers[0] == EXACT_IDENTITY
    assert tiers[1] == NAME_PREFIX


def test_a_full_name_matches_in_either_order(index) -> None:
    for query in ("john smith", "smith john", "Smith, John"):
        names, tiers, _, _ = find(index, query)
        assert names == ["jsmith"], query
        assert tiers[0] == TWO_TOKEN_NAME


def test_a_surname_finds_everyone_who_has_it(index) -> None:
    """The most common surname in production is shared by 247 accounts.

    So a surname is a starting point, not an answer — the row's other fields are
    what disambiguate, and both people have to be in the list for that to work.
    """
    names, _, total, _ = find(index, "smith")
    assert set(names) == {"jsmith", "asmith"}
    assert total == 2


def test_a_mid_word_match_ranks_last(index) -> None:
    names, tiers, _, _ = find(index, "lliot")
    assert names == ["melliott3"]
    assert tiers[0] == SUBSTRING


def test_results_are_stable_between_identical_searches(index) -> None:
    assert find(index, "smith")[0] == find(index, "smith")[0]


def test_every_tier_has_a_name_for_the_interface() -> None:
    for tier in (EXACT_ID, EXACT_IDENTITY, ID_SUFFIX, TWO_TOKEN_NAME, NAME_PREFIX, ID_PREFIX, SUBSTRING):
        assert TIER_NAMES[tier]


# ---------------------------------------------------------------------------
# what a row says, and what it deliberately does not
# ---------------------------------------------------------------------------


def test_a_result_falls_back_to_a_real_name_when_display_name_is_empty(index) -> None:
    accounts, _, _, _ = search_people(index, "munoz")
    assert accounts[0].label == "Beatriz Muñoz"
    assert accounts[0].as_row()["display_name"] == ""


def test_a_row_carries_its_ou_because_that_is_what_disambiguates(index) -> None:
    """97% of live accounts sit in two staging OUs, so where one is matters."""
    accounts, _, _, _ = search_people(index, "jsmith")
    assert accounts[0].as_row()["ou"] == STUDENTS


def test_a_row_never_reports_whether_the_account_is_enabled(index) -> None:
    """A snapshot is a dated observation, not evidence of current state."""
    accounts, _, _, _ = search_people(index, "jsmith")
    row = accounts[0].as_row()
    assert "enabled" not in row
    assert "last_logon" not in row


# ---------------------------------------------------------------------------
# scoping
# ---------------------------------------------------------------------------


def test_excluded_ous_are_held_back_and_counted(index) -> None:
    names, _, total, withheld = find(index, "ward", exclude_ous=[DISABLED])
    assert names == ["tward"]
    assert total == 1
    assert withheld == 1, "the caller needs the number to offer 'N more in excluded OUs'"


def test_excluded_ous_can_be_asked_for(index) -> None:
    names, _, _, withheld = find(index, "ward", exclude_ous=[DISABLED], include_excluded_ous=True)
    assert set(names) == {"tward", "oldward"}
    assert withheld == 0


def test_a_cloud_only_account_is_findable_and_marked(index) -> None:
    """2,328 of 7,042 Entra objects have no AD account. They are the surprise."""
    accounts, _, _, _ = search_people(index, "cloudonly")
    assert len(accounts) == 1
    assert accounts[0].source == "cloud"
    assert accounts[0].as_row()["cloud_id"] == "cloud-1"


def test_an_account_in_both_directories_is_listed_once(index) -> None:
    names, _, total, _ = find(index, "elliott")
    assert names == ["melliott3"]
    assert total == 1


def test_an_empty_query_matches_nothing(index) -> None:
    for query in ("", "   ", ","):
        assert find(index, query)[2] == 0


def test_the_page_is_capped_but_the_total_is_not(index) -> None:
    names, _, total, _ = find(index, "smith", limit=1)
    assert len(names) == 1
    assert total == 2


# ---------------------------------------------------------------------------
# the service
# ---------------------------------------------------------------------------


class _ExplodingClient:
    def __enter__(self):  # pragma: no cover - the point is that it never runs
        raise AssertionError("quick search opened an LDAP connection")

    def __exit__(self, *exc):  # pragma: no cover
        return False


def _service(monkeypatch, snapshot, *, exclude_ous=(DISABLED,)) -> DirectoryService:
    service = DirectoryService()
    monkeypatch.setattr(service, "reload_config", lambda: None)
    monkeypatch.setattr(service.snapshot_service, "reload_config", lambda: None)
    monkeypatch.setattr(service.snapshot_service, "current", lambda: snapshot)
    monkeypatch.setattr(
        service.snapshot_service,
        "refresh",
        lambda **kw: pytest.fail("quick search refreshed the snapshot"),
    )
    monkeypatch.setattr(service, "_ad_client", lambda *a, **kw: _ExplodingClient())
    service.config = {
        "ad": {"base_dn": BASE_DN},
        "ad_audit": {"exclude_ous": list(exclude_ous)},
    }
    return service


@pytest.fixture
def snapshot():
    return DirectorySnapshot(
        captured_at=datetime.now(timezone.utc),
        search_base=BASE_DN,
        ad_users=list(PEOPLE),
        cloud_users=list(CLOUD),
        sources={"ad": {"ok": True, "count": len(PEOPLE)}, "m365": {"ok": True, "count": len(CLOUD)}},
    )


def test_a_search_never_touches_the_directory(monkeypatch, snapshot) -> None:
    """The reason this path exists. An LDAP bind here is the regression."""
    service = _service(monkeypatch, snapshot)
    result = service.find_users("smith")
    assert result["count"] == 2
    assert result["snapshot"] is not None


def test_the_service_applies_the_configured_exclusions(monkeypatch, snapshot) -> None:
    service = _service(monkeypatch, snapshot)
    result = service.find_users("ward")
    assert [m["sam_account_name"] for m in result["matches"]] == ["tward"]
    assert result["excluded_count"] == 1

    opened = service.find_users("ward", include_excluded_ous=True)
    assert len(opened["matches"]) == 2


def test_the_service_says_why_a_row_matched(monkeypatch, snapshot) -> None:
    service = _service(monkeypatch, snapshot)
    result = service.find_users("5688")
    assert result["matches"][0]["matched_on"] == TIER_NAMES[ID_SUFFIX]


def test_no_snapshot_is_an_answer_not_an_error(monkeypatch) -> None:
    """Empty and honest about it, so the caller can offer a live search.

    Refreshing here would let a keystroke trigger a two-directory fetch.
    """
    service = _service(monkeypatch, None)
    result = service.find_users("smith")
    assert result == {
        "matches": [],
        "count": 0,
        "total": 0,
        "excluded_count": 0,
        "truncated": False,
        "snapshot": None,
    }


def test_truncation_is_reported(monkeypatch, snapshot) -> None:
    service = _service(monkeypatch, snapshot)
    result = service.find_users("smith", limit=1)
    assert result["truncated"] is True
    assert result["total"] == 2


# ---------------------------------------------------------------------------
# the index cache
# ---------------------------------------------------------------------------


def test_the_index_is_built_once_and_dropped_when_the_snapshot_changes(snapshot) -> None:
    first = snapshot.search_index()
    assert snapshot.search_index() is first, "the fold must not run per query"

    snapshot.drop_accounts([PEOPLE[0].dn])
    assert snapshot.search_index() is not first, "a corrected snapshot must not serve a stale index"
    assert all(a.sam_account_name != "melliott3" for a in snapshot.search_index())


def test_scoring_is_reachable_directly_for_one_account() -> None:
    """`score` is the unit the ranking tests are really about; keep it public."""
    one = build_index([PEOPLE[0]], [])[0]
    assert score(one, parse_query("elliott")) == NAME_PREFIX
    assert score(one, parse_query("nothing-like-it")) is None
