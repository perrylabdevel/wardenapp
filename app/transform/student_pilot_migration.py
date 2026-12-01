"""The one place a legacy student's identity change is planned.

The Directory batch, the single-account migration and an Import MIGRATE row all
call `build_migration_plan`, so the same account gets the same aliases whichever
screen moved it. Proxy rules are the heal rules (`merge_proxy_addresses`): the
new address becomes primary, every old @mvsu.edu address is kept as a secondary
alias so mail still arrives, system entries (x500, SIP, ...) are preserved, and
a stale cloud alias for the old name is dropped - Exchange makes the new one.
"""

from __future__ import annotations

from typing import Any

from app.transform.names import display_name as build_display_name
from app.transform.proxy import expected_proxy_addresses, merge_proxy_addresses


def build_migration_plan(
    user: dict[str, Any],
    *,
    new_local: str,
    pilot_domain: str,
) -> dict[str, Any]:
    """Dry-run/live plan: new UPN/mail/SAM plus legacy alias preservation."""
    old_upn = str(user.get("user_principal_name") or "").strip()
    old_mail = str(user.get("mail") or "").strip()
    old_sam = str(user.get("sam_account_name") or "").strip()

    new_mail = f"{new_local}@{pilot_domain}"
    new_upn = new_mail
    new_sam = new_local

    legacy_aliases: list[str] = []
    seen: set[str] = {new_mail.casefold()}
    for old_address in (old_mail, old_upn):
        key = old_address.casefold()
        if not old_address or "@" not in old_address or key in seen:
            continue
        legacy_aliases.append(f"smtp:{old_address.lower()}")
        seen.add(key)

    expected = expected_proxy_addresses(
        new_mail,
        new_upn,
        onmicrosoft_domain="",
        keep_aliases=legacy_aliases,
    )
    proxy_after = merge_proxy_addresses(
        list(user.get("proxy_addresses") or []),
        expected,
        mail=new_mail,
        upn=new_upn,
        sam=new_sam,
    )

    # An account with no displayName migrates with one: "First Last", the
    # mapping rule every import uses. Without it the SSO handout that follows
    # the migration refuses the account, and Entra and the address book show
    # it by username. Only ever filled, never changed.
    old_display = str(user.get("display_name") or "").strip()
    new_display = old_display or build_display_name(
        str(user.get("given_name") or ""), str(user.get("surname") or "")
    )

    return {
        "old": {
            "user_principal_name": old_upn,
            "mail": old_mail,
            "sam_account_name": old_sam,
            "display_name": old_display,
        },
        "new": {
            "user_principal_name": new_upn,
            "mail": new_mail,
            "sam_account_name": new_sam,
            "display_name": new_display,
        },
        "display_name_filled": bool(new_display and not old_display),
        "legacy_aliases": legacy_aliases,
        "proxy_addresses_after": proxy_after,
    }
