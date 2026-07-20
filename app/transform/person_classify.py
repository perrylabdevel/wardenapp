"""Non-person account classifier for AD and cloud audits (docs/FUTURE-NON-PERSON-FILTER.md, issue #3).

Pure logic — no LDAP or Graph calls. The audit services feed either on-prem
``ADUserRecord`` or cloud ``CloudUserRecord`` rows through thin adapters into
one shared core so both audits classify identically:

    EXPLICIT_SERVICE  → always exclude (config / attribute conventions)
    LIKELY_NON_PERSON → exclude when the filter is enabled
    LIKELY_PERSON     → include in hygiene findings
    UNKNOWN           → include by default (safe); excluded only in strict mode
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

from app.ad.user_record import ADUserRecord, is_under_ou
from app.transform.cloud_audit_analyze import CloudUserRecord
from app.transform.names import name_tokens, sanitize_account_part

EXPLICIT_SERVICE = "EXPLICIT_SERVICE"
LIKELY_NON_PERSON = "LIKELY_NON_PERSON"
LIKELY_PERSON = "LIKELY_PERSON"
UNKNOWN = "UNKNOWN"

# Tier 2 defaults — lowest-confidence substring patterns. Only decisive when the
# account has no real givenName/surname or strict mode is on (see _classify_core).
DEFAULT_NAME_DENYLIST = (
    "anonymous",
    "service",
    "svc",
    "scanner",
    "printer",
    "room",
    "calendar",
    "shared",
    "mailbox",
    "test",
    "sql",
    "exchange",
    "backup",
    "admin",
)

DEFAULT_VENDOR_EXT3_PREFIXES = ("VENDOR:", "SERVICE:")

_IDENTITY_SPLIT_RE = re.compile(r"[._\-\s]+")


@dataclass(frozen=True)
class NonPersonConfig:
    enabled: bool = False
    mode: str = "exclude"  # exclude | report
    strict: bool = False
    require_ext3_for_person: bool = False
    treat_vendor_as_person: bool = True
    sam_denylist: tuple[str, ...] = ()
    upn_denylist: tuple[str, ...] = ()
    allowlist: tuple[str, ...] = ()  # SAM / UPN / mail / cloud_id → force person
    name_denylist_substrings: tuple[str, ...] = DEFAULT_NAME_DENYLIST
    vendor_ext3_prefixes: tuple[str, ...] = DEFAULT_VENDOR_EXT3_PREFIXES
    service_ous: tuple[str, ...] = ()


def _as_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        parts = re.split(r"[,\n]", value)
    else:
        parts = list(value)
    return tuple(str(item).strip() for item in parts if str(item).strip())


def parse_non_person_config(audit_cfg: dict[str, Any]) -> NonPersonConfig:
    """Build a NonPersonConfig from the ``ad_audit`` config block."""
    raw = (audit_cfg or {}).get("non_person", {}) or {}
    mode = str(raw.get("mode", "exclude")).strip().lower()
    if mode not in {"exclude", "report"}:
        mode = "exclude"
    name_denylist = _as_str_tuple(raw.get("name_denylist_substrings"))
    vendor_prefixes = _as_str_tuple(raw.get("vendor_ext3_prefixes"))
    return NonPersonConfig(
        enabled=bool(raw.get("enabled", False)),
        mode=mode,
        strict=bool(raw.get("strict", False)),
        require_ext3_for_person=bool(raw.get("require_ext3_for_person", False)),
        treat_vendor_as_person=bool(raw.get("treat_vendor_as_person", True)),
        sam_denylist=_as_str_tuple(raw.get("sam_denylist")),
        upn_denylist=_as_str_tuple(raw.get("upn_denylist")),
        allowlist=_as_str_tuple(raw.get("allowlist")),
        name_denylist_substrings=name_denylist if name_denylist else DEFAULT_NAME_DENYLIST,
        vendor_ext3_prefixes=vendor_prefixes if vendor_prefixes else DEFAULT_VENDOR_EXT3_PREFIXES,
    )


@dataclass(frozen=True)
class PersonClassification:
    likelihood: str
    reason: str

    @property
    def is_person(self) -> bool:
        return self.likelihood in (LIKELY_PERSON, UNKNOWN)


def _norm_set(values: tuple[str, ...]) -> set[str]:
    return {value.strip().lower() for value in values if value.strip()}


def _alpha_tokens(*values: str) -> list[str]:
    """Sanitized alphabetic tokens of length >= 2 from the given name fields."""
    tokens: list[str] = []
    for value in values:
        for token in name_tokens(value or ""):
            clean = sanitize_account_part(token)
            if len(clean) >= 2 and clean.isalpha():
                tokens.append(clean)
    return tokens


def _local_part(address: str) -> str:
    return (address or "").partition("@")[0]


def _classify_core(
    cfg: NonPersonConfig,
    *,
    sam: str,
    upn: str,
    mail: str,
    given_name: str,
    surname: str,
    display_name: str,
    ext1: str = "",
    ext3: str = "",
    dn: str = "",
    cloud_id: str = "",
) -> PersonClassification:
    sam_norm = (sam or "").strip().lower()
    upn_norm = (upn or "").strip().lower()
    mail_norm = (mail or "").strip().lower()
    ext3_norm = (ext3 or "").strip()

    # Operator allowlist (SAM / UPN / mail / cloud_id) — force person.
    allow = _norm_set(cfg.allowlist)
    if allow and {sam_norm, upn_norm, mail_norm, (cloud_id or "").strip().lower()} & allow:
        return PersonClassification(LIKELY_PERSON, "allowlisted in config (non_person.allowlist)")

    # Tier 0 — explicit MVSU conventions and config denylists.
    if (ext1 or "").strip().lower() == "service":
        return PersonClassification(EXPLICIT_SERVICE, "extensionAttribute1 is 'Service'")
    if ext3_norm.upper().startswith("SERVICE:"):
        return PersonClassification(EXPLICIT_SERVICE, "extensionAttribute3 has SERVICE: prefix")
    if dn and any(is_under_ou(dn, ou) for ou in cfg.service_ous):
        return PersonClassification(EXPLICIT_SERVICE, "account is under a configured service OU")
    if sam_norm and sam_norm in _norm_set(cfg.sam_denylist):
        return PersonClassification(EXPLICIT_SERVICE, f"sAMAccountName '{sam}' is denylisted in config")
    if upn_norm and upn_norm in _norm_set(cfg.upn_denylist):
        return PersonClassification(EXPLICIT_SERVICE, f"userPrincipalName '{upn}' is denylisted in config")

    # Vendor-pattern synthetic IDs (VENDOR:first.last) — operator choice.
    vendor_prefix = next(
        (
            prefix
            for prefix in cfg.vendor_ext3_prefixes
            if prefix and ext3_norm.upper().startswith(prefix.upper())
        ),
        "",
    )
    if vendor_prefix and not cfg.treat_vendor_as_person:
        return PersonClassification(
            LIKELY_NON_PERSON, f"extensionAttribute3 has vendor prefix '{vendor_prefix}'"
        )

    # Tier 1 — name ↔ identity alignment.
    person_tokens = _alpha_tokens(given_name, surname)
    used_fallback = False
    if not person_tokens:
        person_tokens = _alpha_tokens(display_name)
        used_fallback = True

    if not person_tokens:
        return PersonClassification(
            LIKELY_NON_PERSON, "no person name tokens in givenName/surname/displayName"
        )

    identity_haystack = [
        sanitize_account_part(part)
        for source in (sam, _local_part(mail), _local_part(upn))
        for part in _IDENTITY_SPLIT_RE.split(source or "")
        if part
    ]
    identity_joined = [
        sanitize_account_part(sam or ""),
        sanitize_account_part(_local_part(mail)),
        sanitize_account_part(_local_part(upn)),
    ]

    # Tier 2 — substring denylist over displayName / SAM / mail local part.
    tier2_hit = next(
        (
            pattern
            for pattern in cfg.name_denylist_substrings
            if pattern.strip()
            and pattern.strip().lower()
            in f"{(display_name or '').lower()}|{sam_norm}|{_local_part(mail_norm)}"
        ),
        "",
    )

    if len(person_tokens) == 1:
        if used_fallback:
            return PersonClassification(
                LIKELY_NON_PERSON,
                f"single non-name token '{person_tokens[0]}' with no givenName/surname",
            )
        # Real (rare) mononym in givenName/surname — keep, but low confidence.
        return PersonClassification(UNKNOWN, "only one name token in givenName/surname")

    overlap = any(
        token in joined
        for token in person_tokens
        for joined in identity_joined
        if joined
    ) or any(token in identity_haystack for token in person_tokens)
    if not overlap:
        return PersonClassification(
            LIKELY_NON_PERSON, "name tokens do not align with sAMAccountName or mail/UPN"
        )

    if tier2_hit:
        if used_fallback:
            return PersonClassification(
                LIKELY_NON_PERSON,
                f"displayName/identity matches deny pattern '{tier2_hit}' with no givenName/surname",
            )
        if cfg.strict:
            return PersonClassification(
                LIKELY_NON_PERSON, f"matches deny pattern '{tier2_hit}' (strict mode)"
            )
        return PersonClassification(UNKNOWN, f"matches deny pattern '{tier2_hit}' (kept — not strict)")

    reason = "name tokens align with account identity"
    if vendor_prefix:
        reason += f" (vendor prefix '{vendor_prefix}' kept as person)"
    return PersonClassification(LIKELY_PERSON, reason)


def classify_ad_user(user: ADUserRecord, cfg: NonPersonConfig) -> PersonClassification:
    classification = _classify_core(
        cfg,
        sam=user.sam_account_name,
        upn=user.user_principal_name,
        mail=user.mail,
        given_name=user.given_name,
        surname=user.surname,
        display_name=user.display_name,
        ext1=user.extension_attribute1,
        ext3=user.extension_attribute3,
        dn=user.dn,
    )
    if (
        cfg.require_ext3_for_person
        and classification.is_person
        and "allowlisted" not in classification.reason  # explicit allowlist wins
        and not user.extension_attribute3.strip()
    ):
        return PersonClassification(
            LIKELY_NON_PERSON, "no extensionAttribute3 (require_ext3_for_person enabled)"
        )
    return classification


def classify_cloud_user(user: CloudUserRecord, cfg: NonPersonConfig) -> PersonClassification:
    # Cloud rows have no extensionAttribute1/3 — rely on Graph givenName/surname,
    # name alignment, denylists, and the allowlist (which also accepts the Entra id).
    return _classify_core(
        cfg,
        sam=user.on_premises_sam,
        upn=user.user_principal_name,
        mail=user.mail,
        given_name=user.given_name,
        surname=user.surname,
        display_name=user.display_name,
        dn=user.on_premises_dn,
        cloud_id=user.cloud_id,
    )


RecordT = TypeVar("RecordT")


def filter_to_person_accounts(
    records: list[RecordT],
    cfg: NonPersonConfig,
    classify: Callable[[RecordT, NonPersonConfig], PersonClassification],
) -> tuple[list[RecordT], list[tuple[RecordT, PersonClassification]]]:
    """Split records into (person-included, excluded-with-reason) per config.

    Returns everything as included when the filter is disabled.
    """
    if not cfg.enabled:
        return list(records), []
    included: list[RecordT] = []
    excluded: list[tuple[RecordT, PersonClassification]] = []
    for record in records:
        classification = classify(record, cfg)
        if classification.is_person:
            included.append(record)
        else:
            excluded.append((record, classification))
    return included, excluded


def partition_ad_users(
    users: list[ADUserRecord], cfg: NonPersonConfig
) -> tuple[list[ADUserRecord], list[tuple[ADUserRecord, PersonClassification]]]:
    return filter_to_person_accounts(users, cfg, classify_ad_user)


def partition_cloud_users(
    users: list[CloudUserRecord], cfg: NonPersonConfig
) -> tuple[list[CloudUserRecord], list[tuple[CloudUserRecord, PersonClassification]]]:
    return filter_to_person_accounts(users, cfg, classify_cloud_user)
