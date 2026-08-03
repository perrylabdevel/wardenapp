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

    def __bool__(self) -> bool:
        return bool(self.address)


NO_ADDRESS = ResolvedAddress(address="", source="")


def is_deliverable(value: str, *, campus_domains: tuple[str, ...]) -> bool:
    """Well-formed, and not an address on a domain we are provisioning."""
    candidate = (value or "").strip()
    if not _EMAIL.match(candidate):
        return False
    domain = candidate.rsplit("@", 1)[-1].casefold()
    return domain not in {d.casefold() for d in campus_domains if d}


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
    """
    campus = campus_domains_from_config(config)

    finaid = first_value(row, (FINAID,))
    if is_deliverable(finaid, campus_domains=campus):
        return ResolvedAddress(address=finaid.strip(), source=FINAID)

    if allow_work1:
        work1 = first_value(row, (WORK1,))
        if is_deliverable(work1, campus_domains=campus):
            return ResolvedAddress(address=work1.strip(), source=WORK1)

    return NO_ADDRESS
