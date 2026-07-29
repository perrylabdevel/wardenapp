from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.transform.source_parser import SourceRow, communication_fields
from app.transform.names import (
    build_email,
    build_password,
    build_sam_account_base,
    compound_name_flags,
    display_name,
    normalize_school_email,
    sam_from_email,
    truncate_for_suffix,
)


class RowStatus(str, Enum):
    READY = "READY"
    DUPLICATE_ID = "DUPLICATE_ID"
    DUPLICATE_MAIL = "DUPLICATE_MAIL"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    SAM_SUFFIXED = "SAM_SUFFIXED"
    EMAIL_SUFFIXED = "EMAIL_SUFFIXED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"
    CREATED = "CREATED"
    UPDATED = "UPDATED"
    FILLED = "FILLED"
    LINKED = "LINKED"
    MIGRATED = "MIGRATED"


class SuffixStrategy(str, Enum):
    NUMERIC = "numeric"
    ID_SUFFIX = "id_suffix"


@dataclass
class PlannedUser:
    source_file: str
    line_number: int
    student_id: str
    user_type: str
    given_name: str
    surname: str
    display_name: str
    sam_account_name: str
    user_principal_name: str
    mail: str
    password: str
    extension_attribute1: str
    extension_attribute3: str
    extension_attribute9: str
    usage_location: str
    target_ou: str
    extension_attribute2: str = ""
    phone_area_code1: str = ""
    phone_number1: str = ""
    finaid: str = ""
    work1: str = ""
    ms_np_allow_dialin: bool = True
    status: RowStatus = RowStatus.READY
    flags: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    action: str = "CREATE"
    suggested_action: str = "CREATE"
    ad_existing: dict[str, str] | None = None
    #: Every AD account carrying this row's campus ID, best match first.
    #: `ad_existing` is the one the plan uses; the rest are shown so an operator
    #: can see when the choice was close.
    ad_candidates: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        # Intentionally excludes `password`: planned-row dicts flow into API
        # responses and audit sidecars. Live import regenerates the password
        # server-side in dicts_to_planned_users().
        return {
            "source_file": self.source_file,
            "line_number": self.line_number,
            "student_id": self.student_id,
            "user_type": self.user_type,
            "given_name": self.given_name,
            "surname": self.surname,
            "display_name": self.display_name,
            "sam_account_name": self.sam_account_name,
            "user_principal_name": self.user_principal_name,
            "mail": self.mail,
            "extension_attribute1": self.extension_attribute1,
            "extension_attribute2": self.extension_attribute2,
            "extension_attribute3": self.extension_attribute3,
            "extension_attribute9": self.extension_attribute9,
            "usage_location": self.usage_location,
            "target_ou": self.target_ou,
            "phone_area_code1": self.phone_area_code1,
            "phone_number1": self.phone_number1,
            "finaid": self.finaid,
            "work1": self.work1,
            "ms_np_allow_dialin": self.ms_np_allow_dialin,
            "status": self.status.value,
            "flags": self.flags,
            "messages": self.messages,
            "action": self.action,
            "suggested_action": self.suggested_action,
            "ad_existing": self.ad_existing,
            "ad_candidates": self.ad_candidates,
        }


def planned_user_from_source(row: SourceRow, **kwargs: Any) -> PlannedUser:
    """Build a planned user while preserving only approved source communication fields."""
    return PlannedUser(**kwargs, **communication_fields(row))


def _sam_suffixes(strategy: SuffixStrategy, student_id: str) -> list[str]:
    if strategy == SuffixStrategy.ID_SUFFIX and student_id:
        tail = student_id[-3:]
        return [tail, *[str(i) for i in range(1, 100)]]
    return [str(i) for i in range(1, 100)]


def _duplicate_mail_user(
    row: SourceRow,
    *,
    user_type: str,
    display: str,
    password: str,
    extension_attribute1: str,
    usage_location: str,
    target_ou: str,
    ms_np_allow_dialin: bool,
    email: str,
) -> PlannedUser:
    return planned_user_from_source(
        row,
        source_file=row.source_file,
        line_number=row.line_number,
        student_id=row.student_id,
        user_type=user_type,
        given_name=row.fname,
        surname=row.lname,
        display_name=display,
        sam_account_name="",
        user_principal_name="",
        mail="",
        password=password,
        extension_attribute1=extension_attribute1,
        extension_attribute3=row.student_id,
        extension_attribute9=row.ucid,
        usage_location=usage_location,
        target_ou=target_ou,
        ms_np_allow_dialin=ms_np_allow_dialin,
        status=RowStatus.DUPLICATE_MAIL,
        flags=["DUPLICATE_MAIL"],
        messages=[f"Mail or UPN already exists in Active Directory: {email}"],
    )


def plan_user(
    row: SourceRow,
    *,
    user_type: str,
    domain: str,
    target_ou: str,
    usage_location: str,
    extension_attribute1: str,
    sam_max_length: int,
    suffix_reserve: int,
    suffix_strategy: SuffixStrategy,
    ms_np_allow_dialin: bool,
    id_exists: bool,
    sam_exists,
    mail_exists,
) -> PlannedUser:
    display = display_name(row.fname, row.lname)
    password = build_password(row.student_id, row.fname, row.lname)
    flags: list[str] = []
    messages: list[str] = []
    status = RowStatus.READY

    if id_exists:
        return planned_user_from_source(
            row,
            source_file=row.source_file,
            line_number=row.line_number,
            student_id=row.student_id,
            user_type=user_type,
            given_name=row.fname,
            surname=row.lname,
            display_name=display,
            sam_account_name="",
            user_principal_name="",
            mail="",
            password=password,
            extension_attribute1=extension_attribute1,
            extension_attribute3=row.student_id,
            extension_attribute9=row.ucid,
            usage_location=usage_location,
            target_ou=target_ou,
            ms_np_allow_dialin=ms_np_allow_dialin,
            status=RowStatus.DUPLICATE_ID,
            flags=["DUPLICATE_ID"],
            messages=["Student ID already exists in Active Directory"],
        )

    if row.school_email:
        email = normalize_school_email(row.school_email, domain)
        flags.append("USES_SCHOOL_EMAIL")
        messages.append(f"Using assigned email from CSV (SCHOOL): {email}")
        try:
            base_sam = sam_from_email(email, max_length=sam_max_length)
        except ValueError as exc:
            return planned_user_from_source(
                row,
                source_file=row.source_file,
                line_number=row.line_number,
                student_id=row.student_id,
                user_type=user_type,
                given_name=row.fname,
                surname=row.lname,
                display_name=display,
                sam_account_name="",
                user_principal_name="",
                mail="",
                password=password,
                extension_attribute1=extension_attribute1,
                extension_attribute3=row.student_id,
                extension_attribute9=row.ucid,
                usage_location=usage_location,
                target_ou=target_ou,
                ms_np_allow_dialin=ms_np_allow_dialin,
                status=RowStatus.FAILED,
                flags=["INVALID_SCHOOL_EMAIL"],
                messages=[str(exc)],
            )
    else:
        compound_flags = compound_name_flags(row.fname, row.lname)
        if compound_flags:
            flags.extend(compound_flags)
        base_sam = build_sam_account_base(row.fname, row.lname)
        if compound_flags:
            messages.append(f"Compound name: account uses '{base_sam}' (first given + last surname)")
        email = build_email(row.fname, row.lname, domain)

    if mail_exists(email):
        return _duplicate_mail_user(
            row,
            user_type=user_type,
            display=display,
            password=password,
            extension_attribute1=extension_attribute1,
            usage_location=usage_location,
            target_ou=target_ou,
            ms_np_allow_dialin=ms_np_allow_dialin,
            email=email,
        )

    truncated_base = truncate_for_suffix(base_sam, sam_max_length, suffix_reserve)
    sam_account_name = truncated_base

    if sam_exists(sam_account_name):
        if row.school_email:
            return planned_user_from_source(
                row,
                source_file=row.source_file,
                line_number=row.line_number,
                student_id=row.student_id,
                user_type=user_type,
                given_name=row.fname,
                surname=row.lname,
                display_name=display,
                sam_account_name=sam_account_name,
                user_principal_name=email,
                mail=email,
                password=password,
                extension_attribute1=extension_attribute1,
                extension_attribute3=row.student_id,
                extension_attribute9=row.ucid,
                usage_location=usage_location,
                target_ou=target_ou,
                ms_np_allow_dialin=ms_np_allow_dialin,
                status=RowStatus.FAILED,
                flags=["SAM_IN_USE", "USES_SCHOOL_EMAIL"],
                messages=[
                    f"sAMAccountName '{sam_account_name}' is already in use; "
                    f"cannot suffix because SCHOOL email is fixed at {email}",
                ],
            )

        status = RowStatus.SAM_SUFFIXED
        flags.append("SAM_SUFFIXED")
        for suffix in _sam_suffixes(suffix_strategy, row.student_id):
            candidate_base = truncate_for_suffix(base_sam, sam_max_length, len(suffix))
            candidate = f"{candidate_base}{suffix}"[:sam_max_length]
            if not sam_exists(candidate):
                sam_account_name = candidate
                messages.append(f"sAMAccountName suffixed to '{candidate}'")
                break
        else:
            return planned_user_from_source(
                row,
                source_file=row.source_file,
                line_number=row.line_number,
                student_id=row.student_id,
                user_type=user_type,
                given_name=row.fname,
                surname=row.lname,
                display_name=display,
                sam_account_name=sam_account_name,
                user_principal_name="",
                mail="",
                password=password,
                extension_attribute1=extension_attribute1,
                extension_attribute3=row.student_id,
                extension_attribute9=row.ucid,
                usage_location=usage_location,
                target_ou=target_ou,
                ms_np_allow_dialin=ms_np_allow_dialin,
                status=RowStatus.FAILED,
                flags=["SAM_COLLISION_EXHAUSTED"],
                messages=["Unable to find an available sAMAccountName"],
            )

    return planned_user_from_source(
        row,
        source_file=row.source_file,
        line_number=row.line_number,
        student_id=row.student_id,
        user_type=user_type,
        given_name=row.fname,
        surname=row.lname,
        display_name=display,
        sam_account_name=sam_account_name,
        user_principal_name=email,
        mail=email,
        password=password,
        extension_attribute1=extension_attribute1,
        extension_attribute3=row.student_id,
        extension_attribute9=row.ucid,
        usage_location=usage_location,
        target_ou=target_ou,
        ms_np_allow_dialin=ms_np_allow_dialin,
        status=status,
        flags=flags,
        messages=messages,
    )
