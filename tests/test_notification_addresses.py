"""Address resolution for the account-created notice.

The precedence here is a safety rule, not a preference: on the sampled export
WORK1 is a parent, guardian, or the person's own campus mailbox far more often
than it is their personal address.
"""

from __future__ import annotations

import pytest

from app.notifications.addresses import (
    FINAID,
    WORK1,
    campus_domains_from_config,
    is_deliverable,
    resolve_address,
)

CONFIG = {"domains": {"student": "mvsu.edu", "staff": "mvsu.edu"}}


def row(**kwargs):
    base = {"finaid": "", "work1": ""}
    base.update(kwargs)
    return base


def test_finaid_is_the_notification_address():
    resolved = resolve_address(row(finaid="adelynkirkland13@example.com"), config=CONFIG)
    assert resolved.address == "adelynkirkland13@example.com"
    assert resolved.source == FINAID


def test_finaid_wins_when_both_columns_are_present():
    resolved = resolve_address(
        row(finaid="jtownsend.personal@example.com", work1="Parentcontact22@example.net"),
        config=CONFIG,
        allow_work1=True,
    )
    assert resolved.address == "jtownsend.personal@example.com"
    assert resolved.source == FINAID


def test_work1_is_ignored_unless_explicitly_allowed():
    """The default must not mail a guardian's address."""
    resolved = resolve_address(row(work1="guardian72@example.com"), config=CONFIG)
    assert not resolved
    assert resolved.address == ""


def test_work1_used_only_when_opted_in():
    resolved = resolve_address(
        row(work1="guardian72@example.com"), config=CONFIG, allow_work1=True
    )
    assert resolved.address == "guardian72@example.com"
    assert resolved.source == WORK1


@pytest.mark.parametrize("column", ["finaid", "work1"])
def test_campus_addresses_are_never_a_destination(column):
    """13 of 22 sampled WORK1 values are the person's own @mvsu.edu mailbox."""
    resolved = resolve_address(
        row(**{column: "angela.martin@mvsu.edu"}), config=CONFIG, allow_work1=True
    )
    assert not resolved


def test_campus_address_in_finaid_falls_through_to_allowed_work1():
    resolved = resolve_address(
        row(finaid="glenda.frost@mvsu.edu", work1="personal@gmail.com"),
        config=CONFIG,
        allow_work1=True,
    )
    assert resolved.address == "personal@gmail.com"
    assert resolved.source == WORK1


def test_no_columns_means_no_address():
    """~7% of a real roster. Not an error — a work list."""
    assert not resolve_address(row(), config=CONFIG)


@pytest.mark.parametrize(
    "value",
    ["", "   ", "not-an-email", "missing@domain", "two@@at.com", "spaced out@gmail.com", "a@b.c,d@e.f"],
)
def test_malformed_values_are_not_deliverable(value):
    assert not is_deliverable(value, campus_domains=("mvsu.edu",))


@pytest.mark.parametrize(
    "value",
    [
        "nick.n4m3@example.com",
        "1000001@k12district.example",
        "001000002@hsdistrict.example",
        "SHARED38930@EXAMPLE.NET",
        "marcus.tjames@example.com",
    ],
)
def test_real_world_addresses_are_accepted(value):
    """18% of real FINAID values do not contain the student's name. They are
    still the student's address, so no name-matching guard may reject them."""
    assert is_deliverable(value, campus_domains=("mvsu.edu",))


def test_values_are_trimmed():
    resolved = resolve_address(row(finaid="  student@gmail.com  "), config=CONFIG)
    assert resolved.address == "student@gmail.com"


def test_campus_domains_deduplicate_student_and_staff():
    assert campus_domains_from_config(CONFIG) == ("mvsu.edu",)
    assert campus_domains_from_config(
        {"domains": {"student": "students.mvsu.edu", "staff": "mvsu.edu"}}
    ) == ("mvsu.edu", "students.mvsu.edu")


def test_pilot_student_domain_is_excluded_too():
    config = {"domains": {"student": "students.mvsu.edu", "staff": "mvsu.edu"}}
    assert not resolve_address(row(finaid="jsmith1@students.mvsu.edu"), config=config)


def test_allowing_work1_buys_nothing_on_a_realistic_roster():
    """Measured on the Fall 2026 export: enabling WORK1 reaches zero additional
    people, because the only row where it is the sole address is a campus
    mailbox. It carries the risk of mailing a guardian and no upside."""
    roster = [
        row(finaid="student@gmail.com", work1="parent@yahoo.com"),  # FINAID wins
        row(finaid="", work1="latoya.davis@mvsu.edu"),  # campus-only, excluded
        row(finaid="", work1=""),  # nothing on file
    ]
    without = [bool(resolve_address(r, config=CONFIG)) for r in roster]
    with_work1 = [bool(resolve_address(r, config=CONFIG, allow_work1=True)) for r in roster]
    assert without == with_work1 == [True, False, False]
