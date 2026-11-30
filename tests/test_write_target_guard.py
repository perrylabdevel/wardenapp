from __future__ import annotations

from dataclasses import dataclass, field

from app.ad.client import ADUserSummary
from app.services.import_service import ImportService

LIVE_DN = "CN=Ashley Easton,OU=DirsyncTesting OU,DC=mvsu,DC=edu"
DISABLED_DN = "CN=Ashley Kingsbury,OU=DISABLED,DC=mvsu,DC=edu"


@dataclass
class _User:
    """The subset of PlannedUser the guard reads."""

    ad_existing: dict[str, str] | None
    student_id: str = "200845026"
    extension_attribute3: str = "200845026"
    mail: str = "ashley.kingsbury@mvsu.edu"
    user_principal_name: str = "ashley.kingsbury@mvsu.edu"
    sam_account_name: str = "ashley.kingsbury"


@dataclass
class _Client:
    by_id: list[ADUserSummary] = field(default_factory=list)
    by_mail: list[ADUserSummary] = field(default_factory=list)
    by_sam: ADUserSummary | None = None

    def find_users_by_student_id(self, student_id: str) -> list[ADUserSummary]:
        return list(self.by_id)

    def find_users_by_mail(self, mail: str) -> list[ADUserSummary]:
        return list(self.by_mail)

    def find_address_holders(self, address):
        return [u.dn for u in self.find_users_by_mail(address)]

    def find_user_by_sam(self, sam: str) -> ADUserSummary | None:
        return self.by_sam


def _summary(dn: str) -> ADUserSummary:
    return ADUserSummary(
        dn=dn,
        sam_account_name="x",
        user_principal_name="x@mvsu.edu",
        mail="x@mvsu.edu",
        extension_attribute3="200845026",
    )


def test_the_account_warden_chose_is_accepted() -> None:
    client = _Client(by_id=[_summary(LIVE_DN), _summary(DISABLED_DN)])
    user = _User(ad_existing={"distinguished_name": LIVE_DN})
    assert ImportService._verify_write_target(client, user) == ""


def test_an_operator_can_pin_the_runner_up() -> None:
    """The whole point of the picker — the second candidate is a legitimate target."""
    client = _Client(by_id=[_summary(LIVE_DN), _summary(DISABLED_DN)])
    user = _User(ad_existing={"distinguished_name": DISABLED_DN})
    assert ImportService._verify_write_target(client, user) == ""


def test_an_unrelated_dn_is_refused() -> None:
    client = _Client(by_id=[_summary(LIVE_DN)])
    user = _User(ad_existing={"distinguished_name": "CN=Someone Else,OU=Staff,DC=mvsu,DC=edu"})
    error = ImportService._verify_write_target(client, user)
    assert "not one of the accounts matching this row" in error


def test_a_mail_match_is_a_legitimate_target() -> None:
    """LINK/UPDATE on a mail match has no ID match to authorize it."""
    client = _Client(by_id=[], by_mail=[_summary(DISABLED_DN)])
    user = _User(ad_existing={"distinguished_name": DISABLED_DN})
    assert ImportService._verify_write_target(client, user) == ""


def test_a_sam_match_alone_is_not_a_target() -> None:
    # A row flagged SAM_EXISTS_IN_AD carries an unrelated account that merely
    # holds the derived username. Writing this row's ID and mail onto it would
    # give one person's identity to another, so a username match never makes
    # an account a write target — only a campus-ID or address match does.
    client = _Client(by_sam=_summary(LIVE_DN))
    user = _User(ad_existing={"distinguished_name": LIVE_DN})
    assert "not one of the accounts" in ImportService._verify_write_target(client, user)


def test_a_missing_dn_is_refused() -> None:
    assert "requires ad_existing" in ImportService._verify_write_target(_Client(), _User(ad_existing=None))


def test_dn_comparison_ignores_case_and_padding() -> None:
    client = _Client(by_id=[_summary(LIVE_DN)])
    user = _User(ad_existing={"distinguished_name": f"  {LIVE_DN.upper()}  "})
    assert ImportService._verify_write_target(client, user) == ""
