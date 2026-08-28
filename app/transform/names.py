from __future__ import annotations

import re
import unicodedata


def normalize_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.strip())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def name_tokens(value: str) -> list[str]:
    return [part for part in re.split(r"\s+", normalize_name(value)) if part]


def primary_first_name(value: str) -> str:
    tokens = name_tokens(value)
    return tokens[0] if tokens else ""


def primary_last_name(value: str) -> str:
    tokens = name_tokens(value)
    return tokens[-1] if tokens else ""


def compound_name_flags(first_name: str, last_name: str) -> list[str]:
    flags: list[str] = []
    if len(name_tokens(first_name)) > 1:
        flags.append("COMPOUND_FIRST_NAME")
    if len(name_tokens(last_name)) > 1:
        flags.append("COMPOUND_LAST_NAME")
    return flags


def sanitize_account_part(value: str) -> str:
    text = normalize_name(value).lower()
    text = re.sub(r"[^a-z0-9]+", "", text)
    return text


def build_sam_account_base(first_name: str, last_name: str) -> str:
    first = sanitize_account_part(primary_first_name(first_name))
    last = sanitize_account_part(primary_last_name(last_name))
    if not first or not last:
        raise ValueError("First and last name are required for sAMAccountName")
    return f"{first}.{last}"


def truncate_for_suffix(base: str, max_length: int, suffix_reserve: int) -> str:
    limit = max(1, max_length - suffix_reserve)
    if len(base) <= limit:
        return base
    if "." in base[:limit]:
        return base[:limit].rstrip(".")
    return base[:limit]


def build_email_local_part(first_name: str, last_name: str) -> str:
    return build_sam_account_base(first_name, last_name)


def build_email(first_name: str, last_name: str, domain: str) -> str:
    local = build_email_local_part(first_name, last_name)
    return f"{local}@{domain}"


def normalize_school_email(value: str, domain: str) -> str:
    email = value.strip().lower()
    if "@" not in email:
        email = f"{email}@{domain}"
    return email


def institutional_email(value: str, domain: str) -> str:
    """Return the email only when it belongs to the configured institutional domain."""
    email = normalize_school_email(value, domain) if value.strip() else ""
    if not email:
        return ""
    domain_suffix = f"@{domain.strip().lower().lstrip('@')}"
    return email if email.endswith(domain_suffix) else ""


def sam_from_email(email: str, *, max_length: int = 20) -> str:
    local, _, _ = email.partition("@")
    local = re.sub(r"[^a-z0-9.]", "", local.lower()).strip(".")
    if not local:
        raise ValueError(f"Cannot derive sAMAccountName from email: {email}")
    return local[:max_length].rstrip(".")


def build_pilot_student_base(first_name: str, last_name: str) -> str:
    first_initial = sanitize_account_part(primary_first_name(first_name))[:1]
    last = sanitize_account_part(primary_last_name(last_name))
    if not first_initial or not last:
        raise ValueError("First and last name are required for pilot student identity")
    return f"{first_initial}{last}"


def build_pilot_student_local(
    first_name: str,
    last_name: str,
    number: int,
    *,
    max_length: int = 20,
) -> str:
    base = build_pilot_student_base(first_name, last_name)
    suffix = str(number)
    limit = max(1, max_length - len(suffix))
    if len(base) > limit:
        base = base[:limit]
    return f"{base}{suffix}"[:max_length]


def build_pilot_student_email(
    first_name: str,
    last_name: str,
    number: int,
    domain: str,
    *,
    max_length: int = 20,
) -> str:
    local = build_pilot_student_local(first_name, last_name, number, max_length=max_length)
    return f"{local}@{domain.strip().lower().lstrip('@')}"


def build_password(student_id: str, first_name: str, last_name: str) -> str:
    first_initial = primary_first_name(first_name)[0].upper()
    last_initial = primary_last_name(last_name)[0].upper()
    return f"{student_id.strip()}@{first_initial}{last_initial}"


#: How AD splits a display name before checking it against a password: commas,
#: periods, dashes, underscores, `#`, spaces and tabs.
_IDENTITY_DELIMITERS = re.compile(r"[,.\-_#\t ]+")

#: Tokens shorter than this are ignored by the rule, so "Jo" never trips it.
_IDENTITY_MIN_TOKEN = 3


def password_identity_conflict(
    password: str,
    *,
    sam_account_name: str = "",
    display_name_value: str = "",
) -> str:
    """The part of the account's own name that AD will find in its password.

    Windows password complexity is not only about length and character classes.
    It also refuses any password containing the account's sAMAccountName, or a
    three-character-or-longer token of its display name — and it refuses it with
    the same `0000052D` it uses for a password that is merely too short, which
    is why this is worth detecting rather than guessing at afterwards.

    It bites here because Warden derives a first password from the campus ID.
    A numeric ID can never collide, but an ID like `VENDOR:hailey.estrada`
    contains the very name the account is about to be given, so the password is
    refused every time and the create dies at the last step.

    Returns the offending text, or "" when nothing collides. Empty when
    complexity is switched off at the domain too, of course — this predicts the
    default rule, it does not read the policy.
    """
    haystack = (password or "").casefold()
    if not haystack:
        return ""

    sam = (sam_account_name or "").strip()
    if len(sam) >= _IDENTITY_MIN_TOKEN and sam.casefold() in haystack:
        return sam

    for token in _IDENTITY_DELIMITERS.split(display_name_value or ""):
        if len(token) >= _IDENTITY_MIN_TOKEN and token.casefold() in haystack:
            return token
    return ""


def display_name(first_name: str, last_name: str) -> str:
    return f"{normalize_name(first_name)} {normalize_name(last_name)}".strip()
