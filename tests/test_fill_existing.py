"""Repairing accounts created outside Warden: ID-match drift, FILL vs UPDATE."""

from __future__ import annotations

import pytest

from app.ad.client import ADClient, ADUserSummary
from app.transform.planner import RowStatus
from app.transform.reconcile import (
    RowAction,
    given_names_compatible,
    names_equivalent,
    _suggest_action_and_status,
    default_action,
    diff_against_ad,
)
from app.transform.source_parser import SourceRow


def _row(**kwargs) -> SourceRow:
    defaults = dict(
        term="202610",
        student_id="201247742",
        fname="Teresa",
        lname="Jones",
        ucid="U0012345",
        source_file="roster.csv",
        line_number=2,
    )
    defaults.update(kwargs)
    return SourceRow(**{k: v for k, v in defaults.items() if k in SourceRow.__dataclass_fields__})


def _ad(**kwargs) -> ADUserSummary:
    defaults = dict(
        dn="CN=Teresa Jones,OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        sam_account_name="tjones",
        user_principal_name="teresa.jones@mvsu.edu",
        mail="teresa.jones@mvsu.edu",
        extension_attribute3="201247742",
        given_name="Teresa",
        surname="Jones",
        display_name="Teresa Jones",
        extension_attribute9="U0012345",
        extension_attribute1="Student",
    )
    defaults.update(kwargs)
    return ADUserSummary(**{k: v for k, v in defaults.items() if k in ADUserSummary.__dataclass_fields__})


PLANNED = {
    "given_name": "Teresa",
    "surname": "Jones",
    "display_name": "Teresa Jones",
    "mail": "teresa.jones@mvsu.edu",
    "user_principal_name": "teresa.jones@mvsu.edu",
    "extension_attribute1": "Student",
    "extension_attribute9": "U0012345",
}


def _suggest(ad, planned=None):
    return _suggest_action_and_status(
        row=_row(),
        ad_by_id=ad,
        ad_by_mail=None,
        ad_by_sam=None,
        target_email="teresa.jones@mvsu.edu",
        sam_account_name="tjones",
        planned_attrs=planned if planned is not None else PLANNED,
    )


# ---------------------------------------------------------------------------
# diffing
# ---------------------------------------------------------------------------


def test_missing_ucid_is_a_gap() -> None:
    """The reported case: created by hand in ADUC, UCID left blank."""
    gaps, conflicts = diff_against_ad(_ad(extension_attribute9=""), PLANNED)
    assert gaps == ["UCID (extensionAttribute9)"]
    assert conflicts == []


def test_differing_value_is_a_conflict_not_a_gap() -> None:
    gaps, conflicts = diff_against_ad(_ad(surname="Jonesy"), PLANNED)
    assert gaps == []
    assert conflicts == ['surname (AD: "Jonesy")']


def test_conflict_message_shows_the_ad_value() -> None:
    """"differs" is not reviewable; the operator needs to see what it differs from."""
    _gaps, conflicts = diff_against_ad(_ad(mail="old.address@mvsu.edu"), PLANNED)
    assert conflicts == ['mail (AD: "old.address@mvsu.edu")']


def test_empty_source_value_is_never_a_difference() -> None:
    """An import must not be able to blank an attribute."""
    planned = {**PLANNED, "extension_attribute9": ""}
    gaps, conflicts = diff_against_ad(_ad(extension_attribute9="U999"), planned)
    assert gaps == []
    assert conflicts == []


def test_comparison_ignores_case() -> None:
    gaps, conflicts = diff_against_ad(_ad(mail="Teresa.Jones@MVSU.edu"), PLANNED)
    assert conflicts == []
    assert gaps == []


def test_identical_account_has_no_drift() -> None:
    assert diff_against_ad(_ad(), PLANNED) == ([], [])


# ---------------------------------------------------------------------------
# suggestion
# ---------------------------------------------------------------------------


def test_complete_match_still_reports_duplicate_id() -> None:
    action, status, _flags, _messages = _suggest(_ad())
    assert action == RowAction.SKIP
    assert status == RowStatus.DUPLICATE_ID


def test_gaps_suggest_fill_rather_than_dead_ending() -> None:
    """The regression this feature exists for — DUPLICATE_ID used to swallow it."""
    action, status, flags, messages = _suggest(_ad(extension_attribute9=""))
    assert action == RowAction.FILL
    assert status == RowStatus.NEEDS_REVIEW
    assert "FILLABLE_GAPS" in flags
    assert "UCID" in " ".join(messages)


def test_conflicts_say_what_would_be_overwritten() -> None:
    _action, status, flags, messages = _suggest(_ad(surname="Jonesy"))
    assert status == RowStatus.NEEDS_REVIEW
    assert "ATTRIBUTE_CONFLICT" in flags
    assert "overwrite" in " ".join(messages).lower()


def test_gaps_still_suggest_fill_when_something_else_conflicts() -> None:
    """Regression: a real conflict must not hide the FILL suggestion.

    FILL cannot overwrite, so a conflict is never a reason to steer away from
    it — an earlier cut let any conflict push the suggestion to UPDATE, which
    hid FILL on exactly the rows that needed it.
    """
    action, _status, flags, messages = _suggest(
        _ad(extension_attribute9="", surname="Jonesy")
    )
    assert action == RowAction.FILL
    assert {"FILLABLE_GAPS", "ATTRIBUTE_CONFLICT"} <= set(flags)
    blob = " ".join(messages)
    assert "UCID" in blob
    assert "FILL leaves these alone" in blob


def test_conflicts_alone_suggest_update() -> None:
    """With nothing to fill, overwriting is the only useful action."""
    action, _status, flags, _messages = _suggest(_ad(surname="Jonesy"))
    assert action == RowAction.UPDATE
    assert "FILLABLE_GAPS" not in flags


def test_mismatched_id_still_needs_review_without_a_write_suggestion() -> None:
    action, status, _flags, _messages = _suggest(_ad(extension_attribute3="999999"))
    assert action == RowAction.SKIP
    assert status == RowStatus.NEEDS_REVIEW


# ---------------------------------------------------------------------------
# the safety invariant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("suggested", [RowAction.FILL, RowAction.UPDATE, RowAction.LINK])
def test_write_actions_never_become_the_default(suggested) -> None:
    """A suggestion changes the recommendation, never what runs."""
    assert default_action(suggested) == RowAction.SKIP


@pytest.mark.parametrize("suggested", [RowAction.CREATE, RowAction.SKIP, RowAction.MIGRATE])
def test_other_actions_keep_their_default(suggested) -> None:
    assert default_action(suggested) == suggested


# ---------------------------------------------------------------------------
# fill_only write semantics
# ---------------------------------------------------------------------------


class _FakeClient(ADClient):
    """ADClient with LDAP replaced: records what update_user would modify."""

    def __init__(self, current: dict):
        self._current = current
        self.modified: dict = {}

    def get_user_detail(self, user_dn):
        return self._current

    def supports_usage_location(self):
        return True

    def _modify(self, user_dn, changes, step=""):
        self.modified = changes


AD_STATE = {
    "given_name": "Teresa",
    "surname": "Jones",
    "display_name": "",          # blank — set by hand without one
    "mail": "teresa.jones@mvsu.edu",
    "user_principal_name": "teresa.jones@mvsu.edu",
    "extension_attribute1": "",  # blank
    "extension_attribute3": "201247742",
    "extension_attribute9": "",  # blank — the reported UCID case
    "country": "US",
}

SOURCE = dict(
    given_name="Teresa",
    surname="Jones",
    display_name="Teresa Jones",
    mail="teresa.jones@mvsu.edu",
    user_principal_name="teresa.jones@mvsu.edu",
    extension_attribute1="Student",
    extension_attribute3="201247742",
    extension_attribute9="U0012345",
    usage_location="US",
)


def test_fill_writes_only_the_empty_attributes() -> None:
    client = _FakeClient(dict(AD_STATE))
    written = client.update_user("CN=x", **SOURCE, fill_only=True)
    assert set(written) == {"displayName", "extensionAttribute1", "extensionAttribute9"}


def test_fill_never_overwrites_a_hand_set_value() -> None:
    """The property that makes FILL safe to run across an uninspected batch."""
    state = {**AD_STATE, "display_name": "T. Jones (do not touch)"}
    client = _FakeClient(state)
    written = client.update_user("CN=x", **SOURCE, fill_only=True)
    assert "displayName" not in written


def test_update_without_fill_only_overwrites_everything_mapped() -> None:
    client = _FakeClient(dict(AD_STATE))
    written = client.update_user("CN=x", **SOURCE, fill_only=False)
    assert "displayName" in written
    assert "mail" in written  # already correct, but UPDATE is an overwrite


def test_fill_with_nothing_to_do_writes_nothing() -> None:
    complete = {**AD_STATE, "display_name": "Teresa Jones",
                "extension_attribute1": "Student", "extension_attribute9": "U0012345"}
    client = _FakeClient(complete)
    assert client.update_user("CN=x", **SOURCE, fill_only=True) == []
    assert client.modified == {}


def test_fill_does_not_reach_ldap_when_there_is_nothing_to_write() -> None:
    complete = {**AD_STATE, "display_name": "Teresa Jones",
                "extension_attribute1": "Student", "extension_attribute9": "U0012345"}
    client = _FakeClient(complete)
    client.update_user("CN=x", **SOURCE, fill_only=True)
    assert client.modified == {}


# ---------------------------------------------------------------------------
# search_one normalization (regression)
# ---------------------------------------------------------------------------


def _mock_client():
    """ADClient over ldap3's mock server, holding one hand-made account."""
    from ldap3 import Connection, MOCK_SYNC, Server

    server = Server("fake")  # no schema, so extensionAttribute* are accepted
    conn = Connection(server, user="cn=a,dc=mvsu,dc=edu", password="p",
                      client_strategy=MOCK_SYNC)
    conn.bind()
    conn.strategy.add_entry(
        "CN=Marcus T. Davis,OU=DirsyncTesting OU,DC=mvsu,DC=edu",
        {
            "objectClass": ["user"],
            "sAMAccountName": "marcus.davis",
            "userPrincipalName": "marcus.davis@mvsu.edu",
            "extensionAttribute3": "V00196678",
            "extensionAttribute1": "Student",
            "givenName": "Marcus",
            "sn": "Davis",
            "displayName": "Marcus T. Davis",
            # mail and extensionAttribute9 deliberately absent
        },
    )
    client = ADClient.__new__(ADClient)
    client._connection = conn
    client.config = type("Cfg", (), {"base_dn": "DC=mvsu,DC=edu"})()
    return client


def test_absent_attributes_read_as_empty_not_the_string_none() -> None:
    """str(None) is "None", which reads as a value and hides the gap."""
    summary = ADClient._entry_to_summary(
        _mock_client().search_one("(extensionAttribute3=V00196678)")
    )
    assert summary.mail == ""
    assert summary.extension_attribute9 == ""


def test_absent_attributes_classify_as_gaps_end_to_end() -> None:
    """The reported account: empty mail + UCID must be fillable, not conflicts."""
    summary = ADClient._entry_to_summary(
        _mock_client().search_one("(extensionAttribute3=V00196678)")
    )
    gaps, conflicts = diff_against_ad(
        summary,
        {
            "mail": "marcus.davis@mvsu.edu",
            "extension_attribute9": "U0099887",
            "display_name": "Marcus Davis",
        },
    )
    assert gaps == ["mail", "UCID (extensionAttribute9)"]
    # "Marcus T. Davis" vs the derived "Marcus Davis" is a variant, not
    # a conflict — the account has a better display name than the source does.
    assert conflicts == []


# ---------------------------------------------------------------------------
# dry run must report the real plan
# ---------------------------------------------------------------------------


def test_plan_only_returns_the_attribute_set_without_writing() -> None:
    """A dry run that only echoes the action name is not a rehearsal."""
    client = _FakeClient(dict(AD_STATE))
    planned = client.update_user("CN=x", **SOURCE, fill_only=True, plan_only=True)
    assert set(planned) == {"displayName", "extensionAttribute1", "extensionAttribute9"}
    assert client.modified == {}, "plan_only must not reach LDAP"


def test_plan_only_matches_what_the_live_write_does() -> None:
    """The rehearsal and the performance have to agree, or it is worthless."""
    planned = _FakeClient(dict(AD_STATE)).update_user(
        "CN=x", **SOURCE, fill_only=True, plan_only=True
    )
    live = _FakeClient(dict(AD_STATE)).update_user("CN=x", **SOURCE, fill_only=True)
    assert planned == live


def test_plan_only_reports_nothing_when_there_is_nothing_to_do() -> None:
    complete = {**AD_STATE, "display_name": "Teresa Jones",
                "extension_attribute1": "Student", "extension_attribute9": "U0012345"}
    client = _FakeClient(complete)
    assert client.update_user("CN=x", **SOURCE, fill_only=True, plan_only=True) == []
    assert client.modified == {}


# ---------------------------------------------------------------------------
# display-name variants are not conflicts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ad_display",
    [
        "Teresa T. Jones",      # middle initial
        "Teresa T Jones",       # initial without a period
        "Teresa Tolbert Jones",  # full middle name
        "Teresa Jones Jr",      # generational suffix
        "TERESA JONES",         # case only
    ],
)
def test_display_name_variants_are_not_flagged(ad_display) -> None:
    """Warden derives "First Last"; a hand-made account often has more detail.

    That is a better display name, not a defect. Flagging it buried the real
    findings under hundreds of false positives.
    """
    gaps, conflicts = diff_against_ad(_ad(display_name=ad_display), PLANNED)
    assert gaps == []
    assert conflicts == []


@pytest.mark.parametrize("ad_display", ["Marty Jones", "Teresa Smith", "Jones, Teresa"])
def test_a_genuinely_different_display_name_still_conflicts(ad_display) -> None:
    _gaps, conflicts = diff_against_ad(_ad(display_name=ad_display), PLANNED)
    assert conflicts and conflicts[0].startswith("display name")


def test_missing_display_name_is_still_a_gap() -> None:
    """Tolerating variants must not stop an empty display name being filled."""
    gaps, conflicts = diff_against_ad(_ad(display_name=""), PLANNED)
    assert gaps == ["display name"]
    assert conflicts == []


# ---------------------------------------------------------------------------
# names differing only in punctuation are not conflicts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ad_value,source_value,why",
    [
        ("A'Layna", "A\u2019Layna", "straight vs curly apostrophe"),
        ("A'Layna", "Alayna", "apostrophe against none"),
        ("O'Neil", "ONeil", "surname apostrophe"),
        ("Jose", "Jos\u00e9", "accent"),
        ("Smith-Jones", "Smith Jones", "hyphen against space"),
        ("AmarE", "Amare", "case"),
    ],
)
def test_punctuation_differences_are_not_conflicts(ad_value, source_value, why) -> None:
    """A roster and AD routinely type the same name differently."""
    assert names_equivalent(ad_value, source_value), why


@pytest.mark.parametrize("ad_value", ["Alexis", "Alayna Marie", "Lexi"])
def test_a_genuinely_different_given_name_still_conflicts(ad_value) -> None:
    assert not names_equivalent(ad_value, "Alayna")


def test_reported_row_no_longer_flags_given_or_display_name() -> None:
    """The A\u2019Layna Hollis row: same person, two apostrophe glyphs."""
    ad = _ad(
        given_name="A'Layna",
        surname="Hollis",
        display_name="A'Layna Hollis",
        mail="alayna.hollis@mvsu.edu",
        user_principal_name="alayna.hollis@mvsu.edu",
    )
    planned = {
        **PLANNED,
        "given_name": "A\u2019Layna",
        "surname": "Hollis",
        "display_name": "A\u2019Layna Hollis",
        "mail": "alayna.hollis@mvsu.edu",
        "user_principal_name": "alayna.hollis@mvsu.edu",
    }
    gaps, conflicts = diff_against_ad(ad, planned)
    assert conflicts == []
    assert gaps == []


def test_mail_is_still_compared_exactly() -> None:
    """Punctuation tolerance is for names; in an address it changes the address."""
    ad = _ad(mail="a.layna.hollis@mvsu.edu")
    planned = {**PLANNED, "mail": "alayna.hollis@mvsu.edu"}
    _gaps, conflicts = diff_against_ad(ad, planned)
    assert conflicts == ['mail (AD: "a.layna.hollis@mvsu.edu")']


# ---------------------------------------------------------------------------
# given-name middle initials, pilot accounts, and identity mismatches
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ad_value", ["Adriana J", "Adriana Jane", "Adriana J."])
def test_given_name_carrying_a_middle_initial_is_not_a_conflict(ad_value) -> None:
    """AD often keeps the middle initial inside givenName; the roster does not."""
    assert given_names_compatible(ad_value, "Adriana")


@pytest.mark.parametrize("ad_value", ["Chrisina", "Isaaac", "Philip", "Aaliyha"])
def test_a_misspelled_or_different_given_name_still_conflicts(ad_value) -> None:
    """A typo is precisely what an operator should be shown."""
    assert not given_names_compatible(ad_value, "Christina" if ad_value == "Chrisina" else "Isaac"
                                      if ad_value == "Isaaac" else "Adriana")


def test_pilot_domain_account_is_not_reported_as_mail_drift() -> None:
    """Warden created these; the roster derives the legacy address by design.

    Reporting it invites an UPDATE that would rewrite the UPN and break the
    student's sign-in.
    """
    ad = _ad(
        mail="cbarrett1@students.mvsu.edu",
        user_principal_name="cbarrett1@students.mvsu.edu",
    )
    planned = {**PLANNED, "mail": "courtney.barrett@mvsu.edu",
               "user_principal_name": "courtney.barrett@mvsu.edu"}
    _gaps, conflicts = diff_against_ad(ad, planned, pilot_domain="students.mvsu.edu")
    assert conflicts == []


def test_a_real_address_change_is_still_reported() -> None:
    """Only the pilot domain is exempt, not any address difference."""
    ad = _ad(mail="ashley.easton@mvsu.edu", user_principal_name="ashley.easton@mvsu.edu")
    planned = {**PLANNED, "mail": "ashley.kingsbury@mvsu.edu",
               "user_principal_name": "ashley.kingsbury@mvsu.edu"}
    _gaps, conflicts = diff_against_ad(ad, planned, pilot_domain="students.mvsu.edu")
    assert any(c.startswith("mail") for c in conflicts)


def test_both_names_differing_is_held_as_a_possible_wrong_account() -> None:
    """An ID on someone else's account must never be offered a write.

    Found in a real roster: student ID V00190323 sat on an account named
    "Philip Georgiou" while the source said "Callie Jordan-Pierce". The old
    behaviour suggested UPDATE, which would have renamed a real person into
    someone else's identity.
    """
    ad = _ad(given_name="Philip", surname="Georgiou", display_name="Philip Georgiou")
    action, status, flags, messages = _suggest_action_and_status(
        row=_row(fname="Callie", lname="Jordan-Pierce"),
        ad_by_id=ad,
        ad_by_mail=None,
        ad_by_sam=None,
        target_email="callie.jordan-pierce@mvsu.edu",
        sam_account_name="cjordanphillips",
        planned_attrs={**PLANNED, "given_name": "Callie", "surname": "Jordan-Pierce",
                       "display_name": "Callie Jordan-Pierce"},
    )
    assert action == RowAction.SKIP, "a wrong-account row must not suggest a write"
    assert status == RowStatus.NEEDS_REVIEW
    assert "POSSIBLE_IDENTITY_MISMATCH" in flags
    assert "Philip Georgiou" in " ".join(messages)


def test_one_differing_name_is_not_an_identity_mismatch() -> None:
    """A surname change on marriage is drift, not a wrong account."""
    ad = _ad(surname="Easton", display_name="Teresa Easton")
    _action, _status, flags, _messages = _suggest(ad)
    assert "POSSIBLE_IDENTITY_MISMATCH" not in flags
