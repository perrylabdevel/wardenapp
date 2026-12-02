from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

ProxyEntryStatus = Literal["ok", "stale", "missing", "duplicate_primary", "kept"]

# Named for the wording only. The rule is broader — see is_preserved_proxy_address:
# anything that is not an smtp address is system-owned, whatever the prefix.
PRESERVED_PROXY_PREFIXES = frozenset({"x500", "sip", "eum", "ccmail", "merge", "spo"})

# Entra ID's proxy calculation discards on-prem addresses with these suffixes;
# the onmicrosoft (MOERA) alias is cloud-owned and cannot be managed from local AD.
RESERVED_CLOUD_SUFFIXES = (".onmicrosoft.com", ".microsoftonline.com")

# Student identity pilot: secondary smtp:*@mvsu.edu aliases are kept when mail/UPN moved to students domain.
PILOT_STUDENT_DOMAIN = "students.mvsu.edu"
PILOT_LEGACY_ALIAS_DOMAIN = "mvsu.edu"


@dataclass
class ProxyEntry:
    address: str
    status: ProxyEntryStatus
    detail: str = ""


@dataclass
class ProxyDiff:
    current: list[str] = field(default_factory=list)
    expected: list[str] = field(default_factory=list)
    entries: list[ProxyEntry] = field(default_factory=list)
    healthy: bool = True

    def to_dict(self) -> dict:
        return {
            "current": self.current,
            "expected": self.expected,
            "healthy": self.healthy,
            "entries": [
                {"address": entry.address, "status": entry.status, "detail": entry.detail}
                for entry in self.entries
            ],
        }


def _normalize_address(address: str) -> str:
    return address.strip()


def _address_key(address: str) -> tuple[str, str]:
    """Case-insensitive key for smtp addresses (prefix + email)."""
    text = _normalize_address(address)
    if ":" not in text:
        return ("", text.casefold())
    prefix, _, email = text.partition(":")
    return (prefix.casefold(), email.casefold())


def _email_local_part(email: str) -> str:
    local, _, _ = email.partition("@")
    return local.casefold()


def _email_domain(email: str) -> str:
    return email.casefold().rpartition("@")[2]


def _primary_identity_domain(mail: str, upn: str) -> str:
    for value in (mail, upn):
        text = value.strip()
        if text and "@" in text:
            return _email_domain(text)
    return ""


def is_pilot_legacy_smtp_alias(address: str, *, mail: str, upn: str) -> bool:
    """Secondary smtp:*@mvsu.edu alias kept after @students.mvsu.edu pilot migration."""
    text = _normalize_address(address)
    if not text.startswith("smtp:"):
        return False
    _, _, email = text.partition(":")
    if not email or "@" not in email:
        return False
    if _email_domain(email) != PILOT_LEGACY_ALIAS_DOMAIN:
        return False
    return _primary_identity_domain(mail, upn) == PILOT_STUDENT_DOMAIN


def is_pilot_legacy_cloud_alias(address: str, *, mail: str, upn: str) -> bool:
    """An *.onmicrosoft.com alias left from before an @students.mvsu.edu migration.

    Exchange Online creates the onmicrosoft address from the mailbox alias when
    the mailbox is made and does not regenerate it on a rename, so every
    migrated student carries the old one (`Nora.Pruitt@mvsu.onmicrosoft.com`).
    It is history, not drift: kept, and never removed by the alias fix — the
    new one is *added* beside it. Callers apply this only after the alias has
    failed to match the current identity.
    """
    text = _normalize_address(address)
    if not text.startswith("smtp:"):
        return False
    _, _, email = text.partition(":")
    if not email or not _has_reserved_cloud_suffix(email):
        return False
    return _primary_identity_domain(mail, upn) == PILOT_STUDENT_DOMAIN


def is_preserved_proxy_address(address: str) -> bool:
    """Exchange/system proxy entries that should be kept on heal (not email aliases).

    Any prefixed, non-smtp entry counts. This used to be an allowlist of the
    prefixes we had happened to see — x500, sip, eum, ccmail, merge — which made
    every unfamiliar system type a false positive: `SPO:` (SharePoint Online)
    was reported as a stale alias and would have been stripped by a heal, on an
    account the same panel called healthy.

    The allowlist was the wrong shape for the question. Warden owns the **smtp**
    routing set and computes it from mail and UPN; every other prefix belongs to
    Exchange, SharePoint, Skype, or a migration tool, and is neither ours to
    judge nor ours to delete. Naming them all is a race we cannot win, so the
    rule is now "not smtp, not ours".
    """
    text = _normalize_address(address)
    if ":" not in text:
        return False
    prefix = text.partition(":")[0].casefold()
    return bool(prefix) and prefix != "smtp"


def preserved_proxy_detail(address: str) -> str:
    """Why an entry is being kept, naming an unfamiliar prefix rather than hiding it."""
    prefix = _normalize_address(address).partition(":")[0]
    if prefix.casefold() in PRESERVED_PROXY_PREFIXES:
        return "Exchange/system address — preserved on heal"
    return f"{prefix.upper()} address — system-owned, preserved on heal"


def _has_reserved_cloud_suffix(email: str) -> bool:
    domain = email.casefold().rpartition("@")[2]
    return domain.endswith(RESERVED_CLOUD_SUFFIXES)  # tenant domains are always *.onmicrosoft.com


def sanitize_moera_local(local: str) -> str:
    """Approximate Entra MOERA sanitization for apostrophes and illegal local-part chars."""
    import re

    text = local.strip()
    text = re.sub(r"['`\s]", "_", text)
    text = re.sub(r"[^a-zA-Z0-9._-]", "_", text)
    return text.casefold()


def _identity_local_parts(mail: str, upn: str, sam: str) -> set[str]:
    parts: set[str] = set()
    for value in (mail, upn, sam):
        if not value:
            continue
        if "@" in value:
            parts.add(_email_local_part(value))
        else:
            parts.add(value.casefold())
    return parts


def _sanitized_identity_locals(mail: str, upn: str, sam: str) -> set[str]:
    return {sanitize_moera_local(part) for part in _identity_local_parts(mail, upn, sam)}


def merge_proxy_addresses(
    current: list[str],
    expected: list[str],
    *,
    mail: str = "",
    upn: str = "",
    sam: str = "",
) -> list[str]:
    """Build heal target: expected SMTP set plus addresses worth keeping from current.

    Keeps Exchange/system entries (x500, sip, ...) and any cloud-suffix smtp alias
    whose local part still matches the current identity — Entra ignores on-prem
    onmicrosoft values, so a correct one is harmless while a stale one is dropped.
    """
    identity_locals = _identity_local_parts(mail, upn, sam)
    sanitized_locals = _sanitized_identity_locals(mail, upn, sam)
    merged = list(expected)
    seen = {_address_key(item) for item in merged}
    for item in current:
        normalized = _normalize_address(item)
        key = _address_key(normalized)
        if key in seen:
            continue
        keep = is_preserved_proxy_address(normalized)
        if not keep:
            prefix, email = key
            local = _email_local_part(email) if email else ""
            keep = (
                is_pilot_legacy_smtp_alias(normalized, mail=mail, upn=upn)
                or is_pilot_legacy_cloud_alias(normalized, mail=mail, upn=upn)
            ) or (
                prefix == "smtp"
                and _has_reserved_cloud_suffix(email)
                and (local in identity_locals or local in sanitized_locals)
            )
        if keep:
            merged.append(normalized)
            seen.add(key)
    return merged


def expected_proxy_addresses(
    mail: str,
    upn: str,
    *,
    onmicrosoft_domain: str,
    keep_aliases: list[str] | None = None,
) -> list[str]:
    """Build the canonical proxyAddresses set for a hybrid M365 user."""
    primary = mail.strip()
    if not primary or "@" not in primary:
        raise ValueError("mail is required to compute proxy addresses")

    local = _email_local_part(primary)
    onmicrosoft = onmicrosoft_domain.strip().lower().lstrip("@")
    addresses: list[str] = [f"SMTP:{primary}"]

    upn_norm = upn.strip().casefold()
    if upn_norm and upn_norm != primary.casefold():
        addresses.append(f"smtp:{upn_norm}")

    if onmicrosoft:
        addresses.append(f"smtp:{local}@{onmicrosoft}")

    kept = keep_aliases or []
    for alias in kept:
        normalized = _normalize_address(alias)
        if not normalized:
            continue
        if _address_key(normalized) not in {_address_key(item) for item in addresses}:
            addresses.append(normalized)

    return addresses


def diff_proxy_addresses(
    current: list[str],
    expected: list[str],
    *,
    mail: str = "",
    upn: str = "",
    sam: str = "",
) -> ProxyDiff:
    current_norm = [_normalize_address(item) for item in current if item and str(item).strip()]
    expected_norm = [_normalize_address(item) for item in expected if item and str(item).strip()]
    expected_keys = {_address_key(item) for item in expected_norm}
    current_keys = {_address_key(item) for item in current_norm}
    identity_locals = _identity_local_parts(mail, upn, sam)
    sanitized_locals = _sanitized_identity_locals(mail, upn, sam)

    entries: list[ProxyEntry] = []
    healthy = True

    smtp_primaries = [item for item in current_norm if item.startswith("SMTP:")]
    if len(smtp_primaries) > 1:
        healthy = False

    for address in current_norm:
        if is_preserved_proxy_address(address):
            entries.append(
                ProxyEntry(
                    address=address,
                    status="kept",
                    detail=preserved_proxy_detail(address),
                )
            )
            continue

        key = _address_key(address)
        if key in expected_keys:
            entries.append(ProxyEntry(address=address, status="ok", detail="expected"))
            continue

        prefix, email = key
        local = _email_local_part(email) if email else ""
        if prefix == "smtp" and _has_reserved_cloud_suffix(email) and (
            local in identity_locals or local in sanitized_locals
        ):
            detail = (
                "cloud-owned onmicrosoft alias — Entra manages this; not required on-prem"
                if local in identity_locals
                else "sanitized onmicrosoft alias matches Entra MOERA rules"
            )
            entries.append(
                ProxyEntry(
                    address=address,
                    status="kept",
                    detail=detail,
                )
            )
            continue

        if prefix == "smtp" and is_pilot_legacy_smtp_alias(address, mail=mail, upn=upn):
            entries.append(
                ProxyEntry(
                    address=address,
                    status="kept",
                    detail="legacy @mvsu.edu alias preserved from pilot migration",
                )
            )
            continue

        if prefix == "smtp" and is_pilot_legacy_cloud_alias(address, mail=mail, upn=upn):
            entries.append(
                ProxyEntry(
                    address=address,
                    status="kept",
                    detail="onmicrosoft alias from before the pilot migration — kept beside the new one",
                )
            )
            continue

        if prefix == "smtp" and local and local not in identity_locals and local not in sanitized_locals:
            healthy = False
            entries.append(
                ProxyEntry(
                    address=address,
                    status="stale",
                    detail="local part does not match current mail/UPN/SAM",
                )
            )
            continue

        if address.startswith("SMTP:"):
            healthy = False
            entries.append(ProxyEntry(address=address, status="duplicate_primary", detail="unexpected primary"))
            continue

        # Anything reaching here is an smtp entry we could not account for — a
        # malformed one, since every other shape is classified above. Flagging
        # it stale without failing the check let the panel show a ✗ while
        # reporting "Aligned", which is worse than either verdict alone.
        healthy = False
        entries.append(ProxyEntry(address=address, status="stale", detail="not in expected set"))

    for address in expected_norm:
        if _address_key(address) not in current_keys:
            healthy = False
            entries.append(ProxyEntry(address=address, status="missing", detail="should be present"))

    return ProxyDiff(
        current=current_norm,
        expected=expected_norm,
        entries=entries,
        healthy=healthy and not any(entry.status == "missing" for entry in entries),
    )
