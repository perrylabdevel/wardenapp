from __future__ import annotations

import unicodedata
from enum import Enum

from app.ad.client import ADClient, ADUserSummary
from app.transform.source_parser import SourceRow
from app.transform.names import (
    build_email,
    build_password,
    build_sam_account_base,
    compound_name_flags,
    display_name,
    institutional_email,
    normalize_school_email,
    sam_from_email,
    truncate_for_suffix,
)
from app.transform.planner import (
    PlannedUser,
    RowStatus,
    SuffixStrategy,
    _sam_suffixes,
    planned_user_from_source,
)
from app.transform.student_pilot import StudentPilotConfig


class RowAction(str, Enum):
    CREATE = "CREATE"
    SKIP = "SKIP"
    UPDATE = "UPDATE"
    #: Write only the attributes that are empty in AD. Never overwrites.
    FILL = "FILL"
    LINK = "LINK"
    MIGRATE = "MIGRATE"


def default_action(suggested: RowAction) -> RowAction:
    """Mutable AD writes require an explicit operator choice — never default to UPDATE/LINK/FILL."""
    if suggested in {RowAction.UPDATE, RowAction.LINK, RowAction.FILL}:
        return RowAction.SKIP
    return suggested


#: Source field -> (AD summary attribute, human label). These are the attributes
#: ADClient.update_user maps; sAMAccountName is deliberately absent, since
#: changing it on a live account breaks sign-in.
COMPARABLE_ATTRS: tuple[tuple[str, str, str], ...] = (
    ("given_name", "given_name", "given name"),
    ("surname", "surname", "surname"),
    ("display_name", "display_name", "display name"),
    ("mail", "mail", "mail"),
    ("user_principal_name", "user_principal_name", "UPN"),
    ("extension_attribute1", "extension_attribute1", "extensionAttribute1"),
    ("extension_attribute9", "extension_attribute9", "UCID (extensionAttribute9)"),
)


#: Generational suffixes ignored when comparing names.
_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})

#: Name fields compared as names rather than as exact strings. Mail, UPN and the
#: extension attributes stay exact — there, punctuation is part of the value.
NAME_FIELDS = frozenset({"given_name", "surname", "display_name"})


def _fold_name(value: str) -> str:
    """Reduce a name to its comparable letters.

    Source exports and Active Directory routinely disagree on punctuation for
    the same person — a roster carrying ``A’Layna`` (U+2019) against an account
    reading ``A'Layna`` (U+0027) is the same name typed through two systems, not
    a discrepancy worth an operator's attention. Accents, hyphens and internal
    punctuation get the same treatment.
    """
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    kept = [ch if (ch.isalnum() or ch.isspace()) else " " if ch in "-–—/" else "" for ch in text]
    return " ".join("".join(kept).split()).casefold()


def _name_tokens(value: str) -> list[str]:
    """Split a name into comparable tokens, dropping punctuation and suffixes."""
    tokens = _fold_name(str(value or "").replace(",", " ")).split()
    while tokens and tokens[-1] in _NAME_SUFFIXES:
        tokens.pop()
    return tokens


def names_equivalent(ad_value: str, source_value: str) -> bool:
    """True when two names differ only in punctuation, accents, or case."""
    return _name_tokens(ad_value) == _name_tokens(source_value)


def given_names_compatible(ad_value: str, source_value: str) -> bool:
    """True when one given name is the other plus trailing detail.

    Accounts made by hand routinely carry the middle initial inside ``givenName``
    — ``Adriana J`` against a roster's ``Adriana``. That is the same person with
    more detail recorded, exactly like the display-name case, and on a real
    roster it was 46 of 67 given-name findings.

    Only a prefix relationship counts. ``Philip`` against ``Callie`` is not a
    variant, and neither is ``Chrisina`` against ``Christina`` — a typo is
    something an operator should see.
    """
    ad_tokens = _name_tokens(ad_value)
    source_tokens = _name_tokens(source_value)
    if not ad_tokens or not source_tokens:
        return False
    shorter, longer = sorted((ad_tokens, source_tokens), key=len)
    return longer[: len(shorter)] == shorter


def display_names_compatible(ad_value: str, source_value: str) -> bool:
    """True when two display names differ only in the middle.

    Warden derives "First Last", but an account created by hand very often
    carries "First M. Last" or the full middle name. That is a *better* display
    name than the derived one, not a mistake, and flagging it as a conflict
    buried the real findings under hundreds of false positives.

    Compatible means the first and last name tokens agree; anything between them
    is treated as extra detail. A different first or last name is still a
    genuine conflict.
    """
    ad_tokens = _name_tokens(ad_value)
    source_tokens = _name_tokens(source_value)
    if not ad_tokens or not source_tokens:
        return False
    if ad_tokens == source_tokens:
        return True
    return ad_tokens[0] == source_tokens[0] and ad_tokens[-1] == source_tokens[-1]


def _on_domain(value: str, domain: str) -> bool:
    domain = domain.strip().lower().lstrip("@")
    return bool(domain) and value.strip().lower().endswith(f"@{domain}")


def diff_against_ad(
    existing: ADUserSummary,
    planned: dict[str, str],
    *,
    pilot_domain: str = "",
) -> tuple[list[str], list[str]]:
    """Compare a planned row with the account already in AD.

    Returns (gaps, conflicts) as human labels: gaps are attributes AD is missing
    that the source can supply, conflicts are attributes where both sides have a
    value and they disagree.
    """
    gaps: list[str] = []
    conflicts: list[str] = []
    for planned_key, ad_key, label in COMPARABLE_ATTRS:
        source_value = str(planned.get(planned_key) or "").strip()
        if not source_value:
            # An empty source value never writes, so it is never a difference.
            continue
        ad_value = str(getattr(existing, ad_key, "") or "").strip()
        if not ad_value:
            gaps.append(label)
            continue
        if ad_value.casefold() == source_value.casefold():
            continue
        if planned_key in NAME_FIELDS:
            # Punctuation, accents and case are typing differences between two
            # systems, not drift. Mail and UPN are excluded from this: there an
            # apostrophe genuinely changes the address.
            if names_equivalent(ad_value, source_value):
                continue
            # A display name that differs only in the middle is a variant too.
            # Still a gap when AD has none at all — that case is handled above.
            if planned_key == "display_name" and display_names_compatible(ad_value, source_value):
                continue
            # "Adriana J" against a roster's "Adriana" is the middle initial kept
            # inside givenName, not a different person.
            if planned_key == "given_name" and given_names_compatible(ad_value, source_value):
                continue
        if planned_key in {"mail", "user_principal_name"} and _on_domain(ad_value, pilot_domain):
            # The account already lives on the student identity pilot domain —
            # Warden put it there. The roster derives the legacy address, so the
            # two differ by design. Reporting it as drift invites an UPDATE that
            # would rewrite the UPN and break that student's sign-in.
            continue
        conflicts.append(f'{label} (AD: "{ad_value}")')
    return gaps, conflicts


def _user_summary_to_dict(user: ADUserSummary | None) -> dict[str, str] | None:
    if user is None:
        return None
    return {
        "distinguished_name": user.dn,
        "sam_account_name": user.sam_account_name,
        "user_principal_name": user.user_principal_name,
        "mail": user.mail,
        "extension_attribute3": user.extension_attribute3,
        "given_name": user.given_name,
        "surname": user.surname,
        "display_name": user.display_name,
        "extension_attribute9": user.extension_attribute9,
        "extension_attribute1": user.extension_attribute1,
        "extension_attribute2": user.extension_attribute2,
    }


def _normalize_id(value: str) -> str:
    return (value or "").strip().upper()


def _assigned_email_label(row: SourceRow) -> str:
    return "EMAIL_ADDRESS" if row.csv_format == "staff" else "SCHOOL"


def _account_on_domain(user: ADUserSummary, domain: str) -> bool:
    domain_suffix = f"@{domain.strip().lower().lstrip('@')}"
    upn = (user.user_principal_name or "").strip().lower()
    mail = (user.mail or "").strip().lower()
    return upn.endswith(domain_suffix) or mail.endswith(domain_suffix)


def _is_staff_account(user: ADUserSummary) -> bool:
    ext1 = (user.extension_attribute1 or "").strip().lower()
    ext2 = (user.extension_attribute2 or "").strip().lower()
    if ext2 == "staff" or ext1 == "staff":
        return True
    dn = (user.dn or "").upper()
    return "MVSU EMPLOYEES" in dn or ",OU=EMPLOYEES," in dn


def _resolve_identity(
    row: SourceRow,
    *,
    domain: str,
    sam_max_length: int,
) -> tuple[str, str, list[str], list[str]]:
    flags: list[str] = []
    messages: list[str] = []
    email_column = _assigned_email_label(row)
    raw_assigned = (row.raw.get("EMAIL_ADDRESS") or row.raw.get("SCHOOL") or "").strip()

    if row.school_email:
        email = normalize_school_email(row.school_email, domain)
        flags.append("USES_SCHOOL_EMAIL")
        messages.append(f"Using assigned email from CSV ({email_column}): {email}")
        base_sam = sam_from_email(email, max_length=sam_max_length)
    else:
        if raw_assigned and not institutional_email(raw_assigned, domain):
            messages.append(f"Ignoring non-institutional {email_column}: {raw_assigned}")
        compound = compound_name_flags(row.fname, row.lname)
        flags.extend(compound)
        base_sam = build_sam_account_base(row.fname, row.lname)
        email = build_email(row.fname, row.lname, domain)
        if compound:
            messages.append(f"Compound name: account uses '{base_sam}' (first given + last surname)")

    return email, base_sam, flags, messages


def _resolve_pilot_identity(
    row: SourceRow,
    client: ADClient,
    *,
    pilot_domain: str,
    number_start: int,
    sam_max_length: int,
) -> tuple[str, str, list[str], list[str]]:
    flags = ["STUDENT_IDENTITY_PILOT"]
    messages: list[str] = []
    if row.school_email:
        flags.append("IGNORES_SCHOOL_FOR_PILOT")
        messages.append("Pilot naming active — ignoring assigned school email for new identity")
    local, email, number = client.find_free_pilot_identity(
        row.fname,
        row.lname,
        domain=pilot_domain,
        number_start=number_start,
        max_length=sam_max_length,
    )
    messages.append(f"Pilot identity allocated: {email} (n={number})")
    return email, local, flags, messages


def _pick_ad_match(
    ad_by_id: ADUserSummary | None,
    ad_by_mail: ADUserSummary | None,
    ad_by_sam: ADUserSummary | None,
) -> ADUserSummary | None:
    return ad_by_id or ad_by_mail or ad_by_sam


def _suggest_action_and_status(
    *,
    row: SourceRow,
    ad_by_id: ADUserSummary | None,
    ad_by_mail: ADUserSummary | None,
    ad_by_sam: ADUserSummary | None,
    target_email: str,
    sam_account_name: str,
    planned_attrs: dict[str, str] | None = None,
    pilot_domain: str = "",
) -> tuple[RowAction, RowStatus, list[str], list[str]]:
    flags: list[str] = []
    messages: list[str] = []
    source_id = _normalize_id(row.student_id)

    if ad_by_id:
        flags.append("ID_EXISTS_IN_AD")
        ad_id = _normalize_id(ad_by_id.extension_attribute3)
        if ad_id == source_id:
            # An ID match used to end here as DUPLICATE_ID, which reads as
            # "already handled" when it really meant "an account exists and I
            # will not tell you whether it is complete". Accounts created by hand
            # in ADUC routinely arrive missing UCID and other attributes, and this
            # was the only path that could repair them.
            gaps, conflicts = diff_against_ad(
                ad_by_id, planned_attrs or {}, pilot_domain=pilot_domain
            )
            if not gaps and not conflicts:
                messages.append("ID already exists in Active Directory")
                return RowAction.SKIP, RowStatus.DUPLICATE_ID, flags, messages

            # Both halves of the name disagreeing is not attribute drift — it
            # says this ID may be on the wrong account. Suggesting a write here
            # would offer to rename a real person into someone else's identity,
            # so the row is held for a human and no write is recommended.
            conflicting = {entry.split(" (AD:")[0] for entry in conflicts}
            if {"given name", "surname"} <= conflicting:
                flags.append("POSSIBLE_IDENTITY_MISMATCH")
                messages.append(
                    f"ID {row.student_id} is on an account named "
                    f'"{ad_by_id.given_name} {ad_by_id.surname}", but the source says '
                    f'"{row.fname} {row.lname}". Verify this is the same person before '
                    "writing anything — no action is suggested."
                )
                return RowAction.SKIP, RowStatus.NEEDS_REVIEW, flags, messages

            if gaps:
                flags.append("FILLABLE_GAPS")
                messages.append(
                    f"Account exists; empty in AD: {', '.join(gaps)} — "
                    "suggested FILL (default action is SKIP)"
                )
            if conflicts:
                flags.append("ATTRIBUTE_CONFLICT")
                messages.append(
                    f"Also differs from source: {', '.join(conflicts)}. "
                    "FILL leaves these alone; choose UPDATE to overwrite them."
                    if gaps
                    else f"Account exists with different values for: {', '.join(conflicts)} — "
                    "UPDATE would overwrite them (default action is SKIP)"
                )
            # Gaps win the recommendation even when something else conflicts.
            # FILL cannot overwrite, so a conflict is never a reason to steer away
            # from it — and hand-made accounts nearly always conflict on something
            # cosmetic (a display name with a middle initial), which would
            # otherwise hide the FILL suggestion on exactly the rows that need it.
            # UPDATE is suggested only when overwriting is the *only* useful action.
            suggested = RowAction.FILL if gaps else RowAction.UPDATE
            return suggested, RowStatus.NEEDS_REVIEW, flags, messages
        messages.append(
            f"ID exists in AD with different identifier ({ad_by_id.extension_attribute3})"
        )
        return RowAction.SKIP, RowStatus.NEEDS_REVIEW, flags, messages

    if ad_by_mail:
        ad_id = _normalize_id(ad_by_mail.extension_attribute3)
        flags.append("MAIL_EXISTS_IN_AD")
        if ad_id and ad_id != source_id:
            flags.append("ID_MISMATCH")
            messages.append(
                f"Mail/UPN {target_email} belongs to AD user with ID {ad_by_mail.extension_attribute3}; "
                f"source ID is {row.student_id} — suggested UPDATE (default action is SKIP)"
            )
            return RowAction.UPDATE, RowStatus.NEEDS_REVIEW, flags, messages
        if ad_id == source_id:
            messages.append("Mail/UPN already assigned to this ID in AD — suggested LINK (default action is SKIP)")
            return RowAction.LINK, RowStatus.NEEDS_REVIEW, flags, messages
        messages.append(
            f"Mail/UPN {target_email} exists in AD without a matching ID — suggested UPDATE (default action is SKIP)"
        )
        return RowAction.UPDATE, RowStatus.NEEDS_REVIEW, flags, messages

    if ad_by_sam:
        flags.append("SAM_EXISTS_IN_AD")
        if row.school_email:
            messages.append(
                f"sAMAccountName '{sam_account_name}' is in use and SCHOOL email is fixed at {target_email}"
            )
            return RowAction.SKIP, RowStatus.NEEDS_REVIEW, flags, messages
        messages.append(f"sAMAccountName '{sam_account_name}' is in use — suffix or edit before create")
        return RowAction.CREATE, RowStatus.NEEDS_REVIEW, flags, messages

    messages.append("No matching account in AD — safe to create")
    return RowAction.CREATE, RowStatus.READY, flags, messages


def _extension_attrs_for_create(
    *,
    user_type: str,
    extension_attribute1: str,
    extension_attribute2: str,
) -> tuple[str, str]:
    if user_type == "staff":
        return "", extension_attribute2 or extension_attribute1
    return extension_attribute1, ""


def plan_user_reconcile(
    row: SourceRow,
    client: ADClient,
    *,
    user_type: str,
    domain: str,
    target_ou: str,
    usage_location: str,
    extension_attribute1: str,
    extension_attribute2: str = "",
    sam_max_length: int,
    suffix_reserve: int,
    suffix_strategy: SuffixStrategy,
    ms_np_allow_dialin: bool,
    student_identity_pilot: bool = False,
    pilot_config: StudentPilotConfig | None = None,
    legacy_domain: str | None = None,
) -> PlannedUser:
    display = display_name(row.fname, row.lname)
    password = build_password(row.student_id, row.fname, row.lname)
    flags: list[str] = []
    messages: list[str] = []
    pilot_cfg = pilot_config or StudentPilotConfig()
    legacy = (legacy_domain or domain).strip().lower().lstrip("@")
    use_pilot = user_type == "student" and pilot_cfg.should_use_pilot_for_id(
        row.student_id,
        pilot_enabled=student_identity_pilot,
    )

    if not row.ucid.strip():
        flags.append("MISSING_UCID")
        messages.append("UCID missing in CSV — extensionAttribute9 will not be set in AD")

    ext1_write, ext2_write = _extension_attrs_for_create(
        user_type=user_type,
        extension_attribute1=extension_attribute1,
        extension_attribute2=extension_attribute2,
    )

    ad_by_id_raw = client.find_user_by_student_id(row.student_id)
    ad_by_id = ad_by_id_raw
    pilot_migrate_target: ADUserSummary | None = None

    if student_identity_pilot and user_type == "student" and not use_pilot:
        flags.append("NOT_ON_ALLOWLIST")
        messages.append("Pilot toggle on but ID not on allowlist — using legacy naming")

    if use_pilot and ad_by_id_raw:
        if _is_staff_account(ad_by_id_raw):
            flags.append("DUAL_ROLE_ID")
            messages.append(
                "Same campus ID exists on a staff account — student pilot create allowed if identity is free"
            )
            ad_by_id = None
        elif _account_on_domain(ad_by_id_raw, pilot_cfg.domain):
            ad_by_id = ad_by_id_raw
        elif _account_on_domain(ad_by_id_raw, legacy):
            pilot_migrate_target = ad_by_id_raw
            ad_by_id = None
            flags.append("PILOT_MIGRATION")
            messages.append(
                f"Legacy @{legacy} student exists — will migrate to @{pilot_cfg.domain} pilot identity"
            )
        else:
            ad_by_id = ad_by_id_raw

    try:
        if use_pilot:
            target_email, sam_account_name, identity_flags, identity_messages = _resolve_pilot_identity(
                row,
                client,
                pilot_domain=pilot_cfg.domain,
                number_start=pilot_cfg.number_start,
                sam_max_length=sam_max_length,
            )
            base_sam = sam_account_name
        else:
            target_email, base_sam, identity_flags, identity_messages = _resolve_identity(
                row,
                domain=domain,
                sam_max_length=sam_max_length,
            )
            sam_account_name = truncate_for_suffix(base_sam, sam_max_length, suffix_reserve)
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
            extension_attribute1=ext1_write,
            extension_attribute2=ext2_write,
            extension_attribute3=row.student_id,
            extension_attribute9=row.ucid,
            usage_location=usage_location,
            target_ou=target_ou,
            ms_np_allow_dialin=ms_np_allow_dialin,
            status=RowStatus.FAILED,
            flags=["INVALID_SCHOOL_EMAIL"],
            messages=[str(exc)],
            action=RowAction.SKIP.value,
            suggested_action=RowAction.SKIP.value,
            ad_existing=None,
        )

    flags.extend(identity_flags)
    messages.extend(identity_messages)

    if pilot_migrate_target:
        old_primary = (pilot_migrate_target.mail or pilot_migrate_target.user_principal_name or "").strip()
        ad_by_mail = client.find_user_by_mail(target_email)
        ad_by_sam = client.find_user_by_sam(sam_account_name) if sam_account_name else None
        if ad_by_mail and ad_by_mail.dn != pilot_migrate_target.dn:
            flags.append("MAIL_EXISTS_IN_AD")
            messages.append(f"Pilot mail {target_email} is already assigned to another account")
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
                user_principal_name=target_email,
                mail=target_email,
                password=password,
                extension_attribute1=ext1_write,
                extension_attribute2=ext2_write,
                extension_attribute3=row.student_id,
                extension_attribute9=row.ucid,
                usage_location=usage_location,
                target_ou=target_ou,
                ms_np_allow_dialin=ms_np_allow_dialin,
                status=RowStatus.NEEDS_REVIEW,
                flags=flags,
                messages=messages,
                action=RowAction.SKIP.value,
                suggested_action=RowAction.MIGRATE.value,
                ad_existing=_user_summary_to_dict(pilot_migrate_target),
            )
        if ad_by_sam and ad_by_sam.dn != pilot_migrate_target.dn:
            flags.append("SAM_EXISTS_IN_AD")
            messages.append(f"Pilot sAMAccountName '{sam_account_name}' is already in use")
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
                user_principal_name=target_email,
                mail=target_email,
                password=password,
                extension_attribute1=ext1_write,
                extension_attribute2=ext2_write,
                extension_attribute3=row.student_id,
                extension_attribute9=row.ucid,
                usage_location=usage_location,
                target_ou=target_ou,
                ms_np_allow_dialin=ms_np_allow_dialin,
                status=RowStatus.NEEDS_REVIEW,
                flags=flags,
                messages=messages,
                action=RowAction.SKIP.value,
                suggested_action=RowAction.MIGRATE.value,
                ad_existing=_user_summary_to_dict(pilot_migrate_target),
            )
        if old_primary:
            messages.append(f"Will keep {old_primary} as secondary mail alias")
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
            user_principal_name=target_email,
            mail=target_email,
            password=password,
            extension_attribute1=ext1_write,
            extension_attribute2=ext2_write,
            extension_attribute3=row.student_id,
            extension_attribute9=row.ucid,
            usage_location=usage_location,
            target_ou=target_ou,
            ms_np_allow_dialin=ms_np_allow_dialin,
            status=RowStatus.READY,
            flags=flags,
            messages=messages,
            action=RowAction.MIGRATE.value,
            suggested_action=RowAction.MIGRATE.value,
            ad_existing=_user_summary_to_dict(pilot_migrate_target),
        )

    ad_by_mail = client.find_user_by_mail(target_email)
    if not use_pilot:
        sam_account_name = truncate_for_suffix(base_sam, sam_max_length, suffix_reserve)
    ad_by_sam = client.find_user_by_sam(sam_account_name) if sam_account_name else None

    suggested_action, status, reconcile_flags, reconcile_messages = _suggest_action_and_status(
        row=row,
        ad_by_id=ad_by_id,
        ad_by_mail=ad_by_mail,
        ad_by_sam=ad_by_sam,
        target_email=target_email,
        sam_account_name=sam_account_name,
        planned_attrs={
            "given_name": row.fname,
            "surname": row.lname,
            "display_name": display,
            "mail": target_email,
            "user_principal_name": target_email,
            "extension_attribute1": ext1_write,
            "extension_attribute9": row.ucid,
        },
        pilot_domain=pilot_cfg.domain,
    )
    flags.extend(reconcile_flags)
    messages.extend(reconcile_messages)
    action = default_action(suggested_action)

    ad_existing = _pick_ad_match(ad_by_id, ad_by_mail, ad_by_sam)

    if (
        not use_pilot
        and suggested_action == RowAction.CREATE
        and status == RowStatus.NEEDS_REVIEW
        and ad_by_sam
        and not row.school_email
    ):
        status = RowStatus.SAM_SUFFIXED
        flags.append("SAM_SUFFIXED")
        for suffix in _sam_suffixes(suffix_strategy, row.student_id):
            candidate_base = truncate_for_suffix(base_sam, sam_max_length, len(suffix))
            candidate = f"{candidate_base}{suffix}"[:sam_max_length]
            if not client.find_user_by_sam(candidate):
                sam_account_name = candidate
                messages.append(f"sAMAccountName suffixed to '{candidate}'")
                status = RowStatus.READY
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
                user_principal_name=target_email,
                mail=target_email,
                password=password,
                extension_attribute1=ext1_write,
                extension_attribute2=ext2_write,
                extension_attribute3=row.student_id,
                extension_attribute9=row.ucid,
                usage_location=usage_location,
                target_ou=target_ou,
                ms_np_allow_dialin=ms_np_allow_dialin,
                status=RowStatus.FAILED,
                flags=[*flags, "SAM_COLLISION_EXHAUSTED"],
                messages=[*messages, "Unable to find an available sAMAccountName"],
                action=RowAction.SKIP.value,
                suggested_action=RowAction.SKIP.value,
                ad_existing=_user_summary_to_dict(ad_existing),
            )

    mail = target_email
    sam = sam_account_name

    return planned_user_from_source(
        row,
        source_file=row.source_file,
        line_number=row.line_number,
        student_id=row.student_id,
        user_type=user_type,
        given_name=row.fname,
        surname=row.lname,
        display_name=display,
        sam_account_name=sam,
        user_principal_name=mail,
        mail=mail,
        password=password,
        extension_attribute1=ext1_write,
        extension_attribute2=ext2_write,
        extension_attribute3=row.student_id,
        extension_attribute9=row.ucid,
        usage_location=usage_location,
        target_ou=target_ou,
        ms_np_allow_dialin=ms_np_allow_dialin,
        status=status,
        flags=flags,
        messages=messages,
        action=action.value,
        suggested_action=suggested_action.value,
        ad_existing=_user_summary_to_dict(ad_existing),
    )
