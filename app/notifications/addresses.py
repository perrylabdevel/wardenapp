"""Resolve the personal address a new-account notice should go to.

`FINAID` and `WORK1` reach here from the source export via
`app.transform.source_parser.communication_fields`. They are *not*
interchangeable, and the precedence below is the whole point of this module —
see `docs/design/ACCOUNT-CREATED-EMAIL.md` for the measurements behind it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.audit.student_identity import first_value

# Deliberately permissive: every value in the sampled export parses, and a
# stricter grammar would reject real addresses to catch problems that the data
# does not actually contain.
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$")

FINAID = "finaid"
WORK1 = "work1"


@dataclass(frozen=True)
class ResolvedAddress:
    address: str
    source: str
    #: Other deliverable addresses on the same row, in the order found. Nothing
    #: is sent to these — they exist so an operator can see that the row offered
    #: a choice and which one was taken.
    alternates: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.address)


NO_ADDRESS = ResolvedAddress(address="", source="")

# A cell can hold more than one address. The source export separates them with a
# comma, a semicolon, or whitespace, and none of those can appear inside an
# address, so splitting on them cannot break a single valid one apart.
_SEPARATORS = re.compile(r"[,;\s]+")


def split_addresses(value: str) -> tuple[str, ...]:
    """Every candidate in one cell.

    `FINAID` is not reliably single-valued. Before this, a cell reading
    `a@x.com, b@y.com` failed the address grammar outright — commas are not
    legal in it — so `resolve_address` returned NO_ADDRESS and the row was
    counted as having no personal email. A student with two addresses on file
    got fewer messages than one with none had any right to expect: zero.
    """
    return tuple(part for part in _SEPARATORS.split((value or "").strip()) if part)


def is_deliverable(value: str, *, campus_domains: tuple[str, ...]) -> bool:
    """Well-formed, and not an address on a domain we are provisioning."""
    candidate = (value or "").strip()
    if not _EMAIL.match(candidate):
        return False
    domain = candidate.rsplit("@", 1)[-1].casefold()
    # A subdomain counts: students.mvsu.edu is as unreadable to someone who
    # cannot sign in yet as mvsu.edu is.
    for campus in campus_domains:
        campus = (campus or "").strip().casefold()
        if campus and (domain == campus or domain.endswith("." + campus)):
            return False
    return True


def campus_domains_from_config(config: dict[str, Any]) -> tuple[str, ...]:
    """Domains a notification must never be sent to.

    The recipient cannot read campus mail yet — that is the account being
    created — so a campus address is not a usable destination even when the
    source export offers one.
    """
    domains = config.get("domains", {}) or {}
    values = {
        str(domains.get("student") or "").strip(),
        str(domains.get("staff") or "").strip(),
    }
    return tuple(sorted(value for value in values if value))


def resolve_address(
    row: dict[str, Any],
    *,
    config: dict[str, Any],
    allow_work1: bool = False,
) -> ResolvedAddress:
    """Pick the destination for a row, or NO_ADDRESS when there is none.

    `FINAID` is the personal-email column: on a sampled 1,116-row export it is
    populated on 92.6% of rows and is the student's own address. `WORK1` is
    populated on 2.0%, and on those rows it is usually either the person's own
    campus mailbox or a parent/guardian — so it is opt-in, and campus values are
    filtered out of both columns regardless.

    A cell holding several addresses yields the first deliverable one; the rest
    come back in `alternates` so the row can show what else was on offer. See
    `split_addresses` for why a multi-value cell used to yield nothing at all.
    """
    campus = campus_domains_from_config(config)
    columns = (FINAID, WORK1) if allow_work1 else (FINAID,)

    chosen: ResolvedAddress | None = None
    others: list[str] = []
    seen: set[str] = set()

    for column in columns:
        for candidate in split_addresses(first_value(row, (column,))):
            value = candidate.strip()
            if not is_deliverable(value, campus_domains=campus):
                continue
            key = value.casefold()
            if key in seen:
                continue
            seen.add(key)
            if chosen is None:
                chosen = ResolvedAddress(address=value, source=column)
            else:
                others.append(value)

    if chosen is None:
        return NO_ADDRESS
    # One message, to one person. Which of several a row offers is the first
    # deliverable one in column order — FINAID before WORK1, and left to right
    # within a cell — because the alternative is deciding on a student's behalf
    # that a second address, which may be a parent's, should also receive their
    # credentials.
    return ResolvedAddress(address=chosen.address, source=chosen.source, alternates=tuple(others))
