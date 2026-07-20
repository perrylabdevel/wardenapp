from __future__ import annotations


def _smtp_alias(email: str) -> str:
    return f"smtp:{email.strip()}"


def _has_smtp_alias(proxies: list[str], email: str) -> bool:
    target = email.strip().casefold()
    for item in proxies:
        text = str(item).strip()
        prefix, _, addr = text.partition(":")
        if prefix != "smtp":
            continue
        if addr.casefold() == target:
            return True
    return False


def build_pilot_migration_proxies(
    *,
    new_email: str,
    old_primary: str,
    existing_proxies: list[str] | None = None,
) -> list[str]:
    """Primary SMTP = new pilot UPN/mail; preserve former address as smtp: alias."""
    proxies: list[str] = [f"SMTP:{new_email}"]
    old_primary = (old_primary or "").strip()
    if old_primary and not _has_smtp_alias(existing_proxies or [], old_primary):
        proxies.append(_smtp_alias(old_primary))

    for item in existing_proxies or []:
        text = str(item).strip()
        if not text:
            continue
        lowered = text.casefold()
        if old_primary and old_primary.casefold() in lowered and lowered.startswith("smtp:"):
            continue
        if lowered == f"smtp:{new_email}".casefold():
            continue
        if old_primary and text.casefold() == f"SMTP:{old_primary}".casefold():
            continue
        if text not in proxies:
            proxies.append(text)

    return proxies
