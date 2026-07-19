from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from datetime import datetime
from typing import Any, Callable

from app.ad.user_record import ADUserRecord, days_since, is_under_ou, lookup_cloud_sign_in, stale_reason


def _finding(
    *,
    category: str,
    user: ADUserRecord,
    duplicate_key: str = "",
    duplicate_count: int = 0,
    details: str = "",
    cloud_sign_in_by_identity: dict[str, datetime] | None = None,
) -> dict[str, Any]:
    cloud_sign_in = (
        lookup_cloud_sign_in(user, cloud_sign_in_by_identity)
        if cloud_sign_in_by_identity
        else None
    )
    return {
        "status": category,
        "category": category,
        "duplicate_key": duplicate_key,
        "duplicate_count": duplicate_count,
        "student_id": user.extension_attribute3,
        "given_name": user.given_name,
        "surname": user.surname,
        "display_name": user.display_name,
        "sam_account_name": user.sam_account_name,
        "user_principal_name": user.user_principal_name,
        "mail": user.mail,
        "extension_attribute3": user.extension_attribute3,
        "extension_attribute9": user.extension_attribute9,
        "target_ou": user.ou,
        "distinguished_name": user.dn,
        "enabled": user.enabled,
        "when_created": user.when_created.isoformat() if user.when_created else "",
        "days_since_created": user.days_since_created if user.days_since_created is not None else "",
        "last_logon": user.last_logon.isoformat() if user.last_logon else "",
        "days_since_logon": user.days_since_logon if user.days_since_logon is not None else "",
        "cloud_last_sign_in": cloud_sign_in.isoformat() if cloud_sign_in else "",
        "days_since_cloud_sign_in": days_since(cloud_sign_in) if cloud_sign_in is not None else "",
        "details": details,
        "messages": [details] if details else [],
        "flags": [f"group:{duplicate_key}"] if duplicate_key else [],
    }


def _duplicate_findings(
    users: list[ADUserRecord],
    *,
    category: str,
    value_getter: Callable[[ADUserRecord], str],
    label: str,
    cloud_sign_in_by_identity: dict[str, datetime] | None = None,
) -> list[dict[str, Any]]:
    groups: dict[str, list[ADUserRecord]] = defaultdict(list)
    for user in users:
        raw = value_getter(user).strip()
        if not raw:
            continue
        groups[raw.lower()].append(user)

    findings: list[dict[str, Any]] = []
    for key, members in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
        if len(members) < 2:
            continue
        display_key = value_getter(members[0]).strip()
        for user in members:
            findings.append(
                _finding(
                    category=category,
                    user=user,
                    duplicate_key=display_key,
                    duplicate_count=len(members),
                    details=f"Duplicate {label} '{display_key}' shared by {len(members)} accounts",
                    cloud_sign_in_by_identity=cloud_sign_in_by_identity,
                )
            )
    return findings


def should_flag_stale(
    user: ADUserRecord,
    *,
    disabled_ou: str = "",
    exclude_stale_for_disabled: bool = True,
) -> bool:
    """Disabled and archived accounts are not actionable stale candidates."""
    if exclude_stale_for_disabled and not user.enabled:
        return False
    if disabled_ou.strip() and is_under_ou(user.dn, disabled_ou):
        return False
    return True


def analyze_users(
    users: list[ADUserRecord],
    *,
    stale_days: int = 365,
    disabled_ou: str = "",
    exclude_stale_for_disabled: bool = True,
    cloud_sign_in_by_identity: dict[str, datetime] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    findings: list[dict[str, Any]] = []

    findings.extend(
        _duplicate_findings(
            users,
            category="DUPLICATE_EXT3",
            value_getter=lambda user: user.extension_attribute3,
            label="extensionAttribute3",
            cloud_sign_in_by_identity=cloud_sign_in_by_identity,
        )
    )
    findings.extend(
        _duplicate_findings(
            users,
            category="DUPLICATE_MAIL",
            value_getter=lambda user: user.mail,
            label="mail",
            cloud_sign_in_by_identity=cloud_sign_in_by_identity,
        )
    )
    findings.extend(
        _duplicate_findings(
            users,
            category="DUPLICATE_UPN",
            value_getter=lambda user: user.user_principal_name,
            label="userPrincipalName",
            cloud_sign_in_by_identity=cloud_sign_in_by_identity,
        )
    )
    findings.extend(
        _duplicate_findings(
            users,
            category="DUPLICATE_SAM",
            value_getter=lambda user: user.sam_account_name,
            label="sAMAccountName",
            cloud_sign_in_by_identity=cloud_sign_in_by_identity,
        )
    )

    ou_counts: dict[str, int] = defaultdict(int)
    for user in users:
        ou_counts[user.ou or "(unknown)"] += 1

    for ou, count in sorted(ou_counts.items(), key=lambda item: (-item[1], item[0])):
        findings.append(
            {
                "status": "OU_SUMMARY",
                "category": "OU_SUMMARY",
                "duplicate_key": ou,
                "duplicate_count": count,
                "student_id": "",
                "given_name": "",
                "surname": "",
                "display_name": "",
                "sam_account_name": "",
                "user_principal_name": "",
                "mail": "",
                "extension_attribute3": "",
                "extension_attribute9": "",
                "target_ou": ou,
                "distinguished_name": "",
                "enabled": "",
                "when_created": "",
                "days_since_created": "",
                "last_logon": "",
                "days_since_logon": "",
                "cloud_last_sign_in": "",
                "days_since_cloud_sign_in": "",
                "details": f"{count} user accounts in this OU",
                "messages": [f"{count} user accounts in this OU"],
                "flags": [],
            }
        )

    for user in users:
        if not user.extension_attribute3.strip():
            findings.append(
                _finding(
                    category="MISSING_EXT3",
                    user=user,
                    details="Account has no extensionAttribute3 (student ID)",
                    cloud_sign_in_by_identity=cloud_sign_in_by_identity,
                )
            )

        if not user.enabled:
            findings.append(
                _finding(
                    category="DISABLED",
                    user=user,
                    details="Account is disabled in Active Directory",
                    cloud_sign_in_by_identity=cloud_sign_in_by_identity,
                )
            )

        if should_flag_stale(
            user,
            disabled_ou=disabled_ou,
            exclude_stale_for_disabled=exclude_stale_for_disabled,
        ):
            cloud_sign_in = (
                lookup_cloud_sign_in(user, cloud_sign_in_by_identity)
                if cloud_sign_in_by_identity
                else None
            )
            stale_detail = stale_reason(user, stale_days=stale_days, cloud_sign_in=cloud_sign_in)
            if stale_detail:
                findings.append(
                    _finding(
                        category="STALE",
                        user=user,
                        details=stale_detail,
                        cloud_sign_in_by_identity=cloud_sign_in_by_identity,
                    )
                )

    summary: dict[str, int] = {"USERS_SCANNED": len(users)}
    for row in findings:
        category = row.get("category", row.get("status", "UNKNOWN"))
        if category == "OU_SUMMARY":
            continue
        summary[category] = summary.get(category, 0) + 1

    return findings, summary


def non_person_finding(
    user: ADUserRecord,
    *,
    reason: str,
    likelihood: str,
    cloud_sign_in_by_identity: dict[str, datetime] | None = None,
) -> dict[str, Any]:
    """Report-mode row for an account excluded by the non-person filter (issue #3)."""
    row = _finding(
        category="NON_PERSON",
        user=user,
        details=f"Excluded from person hygiene findings: {reason}",
        cloud_sign_in_by_identity=cloud_sign_in_by_identity,
    )
    row["actionable"] = False
    row["person_classification"] = likelihood
    row["flags"] = [f"person:{likelihood}"]
    return row


def records_to_dicts(users: list[ADUserRecord]) -> list[dict[str, Any]]:
    return [asdict(user) for user in users]
