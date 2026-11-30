from __future__ import annotations

from dataclasses import dataclass, field

from app.ad.client import ADUserSummary, excluded_ous_from_config
from app.transform.planner import RowStatus, SuffixStrategy
from app.transform.reconcile import RowAction, plan_user_reconcile
from app.transform.source_parser import SourceRow

DISABLED_OU = "OU=DISABLED,DC=mvsu,DC=edu"
LIVE_OU = "OU=DirsyncTesting OU,DC=mvsu,DC=edu"

CHRISTINA = ADUserSummary(
    dn=f"CN=Christina Mcnally,{LIVE_OU}",
    sam_account_name="christina.mcnally",
    user_principal_name="christina.mcnally@mvsu.edu",
    mail="christina.mcnally@mvsu.edu",
    extension_attribute3="202445641",
    given_name="Christina",
    surname="Mcnally",
    display_name="Christina Mcnally",
    extension_attribute1="Student",
    enabled=True,
)
CHRISINA = ADUserSummary(
    dn=f"CN=Chrisina Mcnally,{DISABLED_OU}",
    sam_account_name="chrisina.mcnally",
    user_principal_name="chrisina.mcnally@mvsu.edu",
    mail="chrisina.mcnally@mvsu.edu",
    extension_attribute3="202445641",
    given_name="Chrisina",
    surname="Mcnally",
    display_name="Chrisina Mcnally",
    extension_attribute1="Student",
    enabled=False,
)


@dataclass
class FakeADClient:
    """Returns a fixed, already-ranked candidate list for the ID lookup."""

    candidates: list[ADUserSummary] = field(default_factory=list)
    sams: set[str] = field(default_factory=set)
    #: address -> the accounts that already hold it
    mail_holders: dict[str, list[ADUserSummary]] = field(default_factory=dict)

    def find_users_by_student_id(self, student_id: str) -> list[ADUserSummary]:
        return list(self.candidates)

    def find_user_by_student_id(self, student_id: str) -> ADUserSummary | None:
        return self.candidates[0] if self.candidates else None

    def find_users_by_mail(self, mail: str) -> list[ADUserSummary]:
        return list(self.mail_holders.get(mail.lower(), []))

    def find_address_holders(self, address):
        return [u.dn for u in self.find_users_by_mail(address)]

    def find_user_by_mail(self, mail: str) -> ADUserSummary | None:
        matches = self.find_users_by_mail(mail)
        return matches[0] if matches else None

    def find_user_by_sam(self, sam_account_name: str) -> ADUserSummary | None:
        if sam_account_name in self.sams:
            return ADUserSummary(
                dn="CN=x",
                sam_account_name=sam_account_name,
                user_principal_name=f"{sam_account_name}@mvsu.edu",
                mail=f"{sam_account_name}@mvsu.edu",
                extension_attribute3="",
            )
        return None


def _row(**kwargs: str) -> SourceRow:
    defaults = {
        "source_file": "paste",
        "line_number": 1,
        "term": "",
        "student_id": "202445641",
        "fname": "Christina",
        "lname": "Mcnally",
        "ucid": "",
        "school_email": "",
    }
    defaults.update(kwargs)
    return SourceRow(**defaults)


def _plan(client: FakeADClient, *, exclude_ous: list[str] | None = None, **row_kwargs: str):
    return plan_user_reconcile(
        _row(**row_kwargs),
        client,
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        exclude_ous=exclude_ous if exclude_ous is not None else [DISABLED_OU],
    )


def test_duplicate_is_reported_on_the_row() -> None:
    planned = _plan(FakeADClient(candidates=[CHRISTINA, CHRISINA]))
    assert "DUPLICATE_ID_IN_AD" in planned.flags
    joined = " ".join(planned.messages)
    assert "2 accounts share ID 202445641" in joined
    assert CHRISTINA.dn in joined
    assert CHRISINA.dn in joined


def test_every_candidate_reaches_the_planned_row() -> None:
    planned = _plan(FakeADClient(candidates=[CHRISTINA, CHRISINA]))
    assert [c["distinguished_name"] for c in planned.ad_candidates] == [CHRISTINA.dn, CHRISINA.dn]
    # ad_existing stays the one the plan actually used.
    assert planned.ad_existing["distinguished_name"] == CHRISTINA.dn
    assert planned.to_dict()["ad_candidates"][1]["distinguished_name"] == CHRISINA.dn


def test_dead_runner_up_does_not_hold_the_row() -> None:
    """A disabled duplicate in an excluded OU is clearly worse — no human needed."""
    planned = _plan(FakeADClient(candidates=[CHRISTINA, CHRISINA]))
    assert "AMBIGUOUS_ID_MATCH" not in planned.flags
    assert planned.status == RowStatus.DUPLICATE_ID


def test_two_live_accounts_hold_the_row() -> None:
    other = ADUserSummary(
        dn=f"CN=Christina M Mcnally,{LIVE_OU}",
        sam_account_name="christina.m.mcnally",
        user_principal_name="christina.m.mcnally@mvsu.edu",
        mail="christina.m.mcnally@mvsu.edu",
        extension_attribute3="202445641",
        given_name="Christina",
        surname="Mcnally",
        enabled=True,
    )
    planned = _plan(FakeADClient(candidates=[CHRISTINA, other]))
    assert "AMBIGUOUS_ID_MATCH" in planned.flags
    assert planned.status == RowStatus.NEEDS_REVIEW
    assert planned.action == RowAction.SKIP.value


def test_ambiguity_is_not_cleared_by_sam_suffixing() -> None:
    """A free suffix makes a CREATE possible; it does not resolve which ID is right."""
    live_a = ADUserSummary(
        dn=f"CN=A,{LIVE_OU}",
        sam_account_name="a",
        user_principal_name="a@mvsu.edu",
        mail="a@mvsu.edu",
        extension_attribute3="202445641",
        enabled=True,
    )
    live_b = ADUserSummary(
        dn=f"CN=B,{LIVE_OU}",
        sam_account_name="b",
        user_principal_name="b@mvsu.edu",
        mail="b@mvsu.edu",
        extension_attribute3="202445641",
        enabled=True,
    )
    client = FakeADClient(candidates=[live_a, live_b], sams={"christina.mcnally"})
    planned = _plan(client)
    assert planned.status == RowStatus.NEEDS_REVIEW
    assert planned.action == RowAction.SKIP.value


def test_only_match_in_excluded_ou_is_held_not_hidden() -> None:
    planned = _plan(FakeADClient(candidates=[CHRISINA]))
    assert "ONLY_MATCH_IN_EXCLUDED_OU" in planned.flags
    assert planned.status == RowStatus.NEEDS_REVIEW
    assert planned.action == RowAction.SKIP.value
    # Still reconciled against it — treating it as no match would plan a create
    # that collides at write time.
    assert planned.ad_existing["distinguished_name"] == CHRISINA.dn


def test_excluded_ou_match_is_ordinary_when_nothing_is_excluded() -> None:
    planned = _plan(FakeADClient(candidates=[CHRISINA]), exclude_ous=[])
    assert "ONLY_MATCH_IN_EXCLUDED_OU" not in planned.flags


def test_single_match_stays_quiet() -> None:
    planned = _plan(FakeADClient(candidates=[CHRISTINA]))
    assert "DUPLICATE_ID_IN_AD" not in planned.flags
    assert "AMBIGUOUS_ID_MATCH" not in planned.flags
    assert planned.status == RowStatus.DUPLICATE_ID


def test_no_match_plans_a_create() -> None:
    planned = _plan(FakeADClient())
    assert planned.ad_candidates == []
    assert planned.status == RowStatus.READY
    assert planned.action == RowAction.CREATE.value


def test_import_exclude_ous_overrides_the_audit_list() -> None:
    config = {
        "ad_audit": {"exclude_ous": [DISABLED_OU]},
        "import": {"exclude_ous": ["OU=Other,DC=mvsu,DC=edu"]},
    }
    assert excluded_ous_from_config(config) == ["OU=Other,DC=mvsu,DC=edu"]


def test_import_exclude_ous_can_be_emptied_without_inheriting() -> None:
    config = {"ad_audit": {"exclude_ous": [DISABLED_OU]}, "import": {"exclude_ous": []}}
    assert excluded_ous_from_config(config) == []


def test_import_inherits_the_audit_list_when_unset() -> None:
    config = {"ad_audit": {"exclude_ous": [DISABLED_OU]}, "import": {"account_enabled": True}}
    assert excluded_ous_from_config(config) == [DISABLED_OU]


# The Ashley row from a live preview: the CSV name matches the disabled
# duplicate, not the live account the ranking picked.
ASHLEY_EASTON = ADUserSummary(
    dn=f"CN=Ashley Easton,{LIVE_OU}",
    sam_account_name="ashley.easton",
    user_principal_name="ashley.easton@mvsu.edu",
    mail="ashley.easton@mvsu.edu",
    extension_attribute3="200845026",
    given_name="Ashley",
    surname="Easton",
    display_name="Ashley Easton",
    extension_attribute1="Student",
    enabled=True,
)
ASHLEY_KINGSBURY = ADUserSummary(
    dn=f"CN=Ashley Kingsbury,{DISABLED_OU}",
    sam_account_name="ashley.kingsbury",
    user_principal_name="ashley.kingsbury@mvsu.edu",
    mail="ashley.kingsbury@mvsu.edu",
    extension_attribute3="200845026",
    given_name="Ashley",
    surname="Kingsbury",
    display_name="Ashley Kingsbury",
    enabled=False,
)


def _ashley_row() -> dict[str, str]:
    return {"student_id": "200845026", "fname": "Ashley", "lname": "Kingsbury"}


def test_source_name_matching_the_loser_holds_the_row() -> None:
    planned = _plan(
        FakeADClient(candidates=[ASHLEY_EASTON, ASHLEY_KINGSBURY]), **_ashley_row()
    )
    assert "NAME_MATCHES_OTHER_ACCOUNT" in planned.flags
    assert planned.status == RowStatus.NEEDS_REVIEW
    assert planned.action == RowAction.SKIP.value
    # Nothing is recommended either — the grid shows suggested_action in amber.
    assert planned.suggested_action == RowAction.SKIP.value
    joined = " ".join(planned.messages)
    assert ASHLEY_KINGSBURY.dn in joined
    assert "may be a name change" in joined


def test_surname_change_on_a_single_account_still_suggests_update() -> None:
    """One account, one surname change — the ordinary case, not a duplicate."""
    planned = _plan(FakeADClient(candidates=[ASHLEY_EASTON]), **_ashley_row())
    assert "NAME_MATCHES_OTHER_ACCOUNT" not in planned.flags
    assert planned.suggested_action == RowAction.UPDATE.value


def test_name_evidence_stays_quiet_when_the_pick_matches_best() -> None:
    planned = _plan(
        FakeADClient(candidates=[ASHLEY_KINGSBURY, ASHLEY_EASTON]), **_ashley_row()
    )
    assert "NAME_MATCHES_OTHER_ACCOUNT" not in planned.flags


def test_mail_held_by_another_account_blocks_the_write() -> None:
    """The planned address is on a different object — the update would collide."""
    client = FakeADClient(
        candidates=[ASHLEY_EASTON],
        mail_holders={"ashley.kingsbury@mvsu.edu": [ASHLEY_KINGSBURY]},
    )
    planned = _plan(client, **_ashley_row())
    assert "MAIL_TAKEN_BY_OTHER_ACCOUNT" in planned.flags
    assert planned.status == RowStatus.NEEDS_REVIEW
    assert planned.action == RowAction.SKIP.value
    assert planned.suggested_action == RowAction.SKIP.value
    assert ASHLEY_KINGSBURY.dn in " ".join(planned.messages)


def test_no_collision_when_the_matched_account_already_holds_the_mail() -> None:
    client = FakeADClient(
        candidates=[CHRISTINA],
        mail_holders={"christina.mcnally@mvsu.edu": [CHRISTINA]},
    )
    planned = _plan(client)
    assert "MAIL_TAKEN_BY_OTHER_ACCOUNT" not in planned.flags


def test_no_collision_when_the_mail_is_free() -> None:
    planned = _plan(FakeADClient(candidates=[ASHLEY_EASTON]), **_ashley_row())
    assert "MAIL_TAKEN_BY_OTHER_ACCOUNT" not in planned.flags
