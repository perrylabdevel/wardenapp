"""Find campus IDs carried by more than one Active Directory account.

Two accounts sharing an extensionAttribute3 is broken data in AD, not an import
problem. The importer can only report it a row at a time, every time a roster
lands, and it cannot fix it — so the same duplicates greet an operator on the
next load and the one after that. This produces the whole list at once, so the
cleanup can be worked down instead of rediscovered.
"""

from __future__ import annotations

from collections import defaultdict

from typing import TYPE_CHECKING

from app.ad.user_record import ADUserRecord, is_under_ou

if TYPE_CHECKING:  # avoids a cycle: the snapshot builds on AD records, not on this
    from app.services.snapshot_service import DirectorySnapshot

#: Order clusters by how much they matter: ones where several accounts are live
#: are real conflicts, while an ID whose duplicates are all disabled is usually
#: just history nobody cleaned up.
SEVERITY_ORDER = ("conflict", "stale", "hidden")


def _severity(accounts: list[dict]) -> str:
    live = [account for account in accounts if account["enabled"] and not account["excluded_ou"]]
    if len(live) > 1:
        return "conflict"
    if live:
        return "stale"
    # Nothing live at all — the ID exists only on disabled or hidden accounts, so
    # an import that matches it reconciles against something invisible.
    return "hidden"


def _sign_in_fields(user: ADUserRecord, snapshot: "DirectorySnapshot | None") -> dict:
    """Last sign-in across AD and M365, or AD alone when there is no snapshot.

    lastLogonTimestamp only moves on an on-prem authentication and replicates
    lazily — 9-14 days by default. Someone who lives in Outlook Web and Teams
    looks dead in AD while signing in daily, and in a duplicate cluster that is
    exactly the wrong way to be wrong: it is the signal that makes one account
    look like the abandoned one.
    """
    if snapshot is None:
        return {
            "last_sign_in_state": "seen" if user.last_logon else "never",
            "last_sign_in_days": user.days_since_logon,
            "last_sign_in_source": "ad" if user.last_logon else "",
        }
    fact = snapshot.sign_in_for(user)
    return {
        "last_sign_in_state": fact.state,
        "last_sign_in_days": fact.days,
        "last_sign_in_source": fact.source,
    }


def find_duplicate_ids(
    users: list[ADUserRecord],
    *,
    exclude_ous: list[str] | None = None,
    snapshot: "DirectorySnapshot | None" = None,
) -> list[dict]:
    """Group accounts by campus ID, keeping only the IDs held by more than one.

    Excluded OUs are annotated rather than filtered: an ID duplicated across a
    live account and a hidden one is exactly the case that confuses an import,
    so hiding half of it would defeat the purpose.
    """
    ous = [ou.strip() for ou in (exclude_ous or []) if ou.strip()]

    by_id: dict[str, list[ADUserRecord]] = defaultdict(list)
    for user in users:
        campus_id = (user.extension_attribute3 or "").strip()
        if campus_id:
            by_id[campus_id.upper()].append(user)

    clusters: list[dict] = []
    for campus_id, members in by_id.items():
        if len(members) < 2:
            continue
        accounts = [
            {
                "dn": member.dn,
                "ou": member.ou,
                "sam_account_name": member.sam_account_name,
                "user_principal_name": member.user_principal_name,
                "mail": member.mail,
                "display_name": member.display_name,
                "given_name": member.given_name,
                "surname": member.surname,
                "enabled": bool(member.enabled),
                "excluded_ou": any(is_under_ou(member.dn, ou) for ou in ous),
                # AD-only, kept so a caller without a snapshot still gets a number.
                "days_since_logon": member.days_since_logon,
                **_sign_in_fields(member, snapshot),
            }
            for member in sorted(members, key=lambda item: item.dn.lower())
        ]
        clusters.append(
            {
                "student_id": campus_id,
                "account_count": len(accounts),
                "enabled_count": sum(1 for account in accounts if account["enabled"]),
                "severity": _severity(accounts),
                "names": sorted(
                    {
                        f"{account['given_name']} {account['surname']}".strip()
                        for account in accounts
                        if (account["given_name"] or account["surname"])
                    }
                ),
                "accounts": accounts,
            }
        )

    clusters.sort(
        key=lambda cluster: (
            SEVERITY_ORDER.index(cluster["severity"]),
            -cluster["account_count"],
            cluster["student_id"],
        )
    )
    return clusters


def summarize_duplicate_clusters(clusters: list[dict]) -> dict:
    counts = {severity: 0 for severity in SEVERITY_ORDER}
    for cluster in clusters:
        counts[cluster["severity"]] += 1
    return {
        "id_count": len(clusters),
        "account_count": sum(cluster["account_count"] for cluster in clusters),
        "by_severity": counts,
    }
