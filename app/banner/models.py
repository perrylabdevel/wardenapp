from __future__ import annotations

import re
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Iterable

_STUDENT_ID_RE = re.compile(r"^[A-Z0-9-]{3,20}$")
_EMAIL_RE = re.compile(
    r"^[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+"
    r"[A-Z]{2,63}$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class BannerEmailUpdate:
    student_id: str
    email_address: str


def normalize_student_id(value: str) -> str:
    student_id = str(value or "").strip().upper()
    if not _STUDENT_ID_RE.fullmatch(student_id):
        raise ValueError(
            "Student ID must be 3-20 characters containing only letters, numbers, or hyphens."
        )
    return student_id


def normalize_email_address(value: str, *, allowed_domains: Iterable[str] = ()) -> str:
    raw = str(value or "").strip()
    display_name, address = parseaddr(raw)
    if display_name or address != raw:
        raise ValueError("Email address must be supplied without a display name.")
    address = address.lower()
    if len(address) > 254 or not _EMAIL_RE.fullmatch(address):
        raise ValueError("Email address is not valid.")

    domains = {str(item).strip().lstrip("@").lower() for item in allowed_domains if str(item).strip()}
    if domains:
        domain = address.rpartition("@")[2]
        if domain not in domains:
            allowed = ", ".join(sorted(f"@{item}" for item in domains))
            raise ValueError(f"Email domain must be one of: {allowed}.")
    return address


def normalize_update(
    student_id: str,
    email_address: str,
    *,
    allowed_domains: Iterable[str] = (),
) -> BannerEmailUpdate:
    return BannerEmailUpdate(
        student_id=normalize_student_id(student_id),
        email_address=normalize_email_address(email_address, allowed_domains=allowed_domains),
    )
