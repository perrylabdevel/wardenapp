from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from app.ad.user_record import days_since, is_under_ou, ou_from_dn
from app.azure.graph_client import parse_sign_in_activity
from app.transform.cloud_alias_scan import analyze_cloud_user_for_stale_alias


@dataclass(frozen=True)
class CloudUserRecord:
    cloud_id: str
    display_name: str
    mail: str
    user_principal_name: str
    enabled: bool
    when_created: datetime | None
    last_sign_in: datetime | None
    on_premises_sync_enabled: bool | None
    on_premises_dn: str
    on_premises_sam: str
    proxy_addresses: tuple[str, ...]
    given_name: str = ""
    surname: str = ""
    soft_deleted: bool = False
    deleted_date_time: datetime | None = None

    @property
    def cloud_only(self) -> bool:
        # Graph: true = hybrid-synced; false = unlinked (Entra authority); null = never synced.
        if self.on_premises_sync_enabled is True:
            return False
        if self.on_premises_sync_enabled is False:
            return True
        # null sync with on-prem DN is stale hybrid metadata — use AD audit, not cloud-only.
        return not self.on_premises_dn.strip()

    @property
    def ou(self) -> str:
        if self.soft_deleted:
            return "Entra ID (deleted)"
        if self.cloud_only:
            return "Entra ID (cloud-only)"
        if self.on_premises_dn.strip():
            return ou_from_dn(self.on_premises_dn)
        return "Entra ID"

    @property
    def on_premises_ou(self) -> str:
        if self.on_premises_dn.strip():
            return ou_from_dn(self.on_premises_dn)
        return ""

    @property
    def days_since_created(self) -> int | None:
        return days_since(self.when_created)

    @property
    def days_since_sign_in(self) -> int | None:
        return days_since(self.last_sign_in)


def _parse_graph_datetime(value: object) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _normalize_deleted_upn(upn: str, mail: str) -> str:
    """Entra sometimes prefixes the object id to UPN when soft-deleting."""
    upn = upn.strip()
    mail = mail.strip()
    if mail and upn.lower().endswith(mail.lower()) and len(upn) > len(mail):
        prefix = upn[: -len(mail)]
        if prefix and all(char in "0123456789abcdef" for char in prefix.lower()):
            return mail
    return upn or mail


def graph_user_to_record(user: dict[str, Any]) -> CloudUserRecord | None:
    mail = str(user.get("mail") or user.get("userPrincipalName") or "").strip()
    upn = str(user.get("userPrincipalName") or mail).strip()
    cloud_id = str(user.get("id") or "").strip()
    if not cloud_id or "@" not in (mail or upn):
        return None

    proxies_raw = user.get("proxyAddresses") or []
    if isinstance(proxies_raw, str):
        proxies = (proxies_raw,)
    else:
        proxies = tuple(str(item) for item in proxies_raw if item)

    synced = user.get("onPremisesSyncEnabled")
    if synced is not None:
        synced = bool(synced)

    return CloudUserRecord(
        cloud_id=cloud_id,
        display_name=str(user.get("displayName") or "").strip(),
        mail=mail,
        user_principal_name=upn,
        enabled=bool(user.get("accountEnabled", True)),
        when_created=_parse_graph_datetime(user.get("createdDateTime")),
        last_sign_in=parse_sign_in_activity(user.get("signInActivity")),
        on_premises_sync_enabled=synced,
        on_premises_dn=str(user.get("onPremisesDistinguishedName") or "").strip(),
        on_premises_sam=str(user.get("onPremisesSamAccountName") or "").strip(),
        proxy_addresses=proxies,
        given_name=str(user.get("givenName") or "").strip(),
        surname=str(user.get("surname") or "").strip(),
    )


def graph_deleted_user_to_record(user: dict[str, Any]) -> CloudUserRecord | None:
    mail = str(user.get("mail") or "").strip()
    upn = _normalize_deleted_upn(str(user.get("userPrincipalName") or "").strip(), mail)
    cloud_id = str(user.get("id") or "").strip()
    if not cloud_id or "@" not in (mail or upn):
        return None

    proxies_raw = user.get("proxyAddresses") or []
    if isinstance(proxies_raw, str):
        proxies = (proxies_raw,)
    else:
        proxies = tuple(str(item) for item in proxies_raw if item)

    synced = user.get("onPremisesSyncEnabled")
    if synced is not None:
        synced = bool(synced)

    return CloudUserRecord(
        cloud_id=cloud_id,
        display_name=str(user.get("displayName") or "").strip(),
        mail=mail or upn,
        user_principal_name=upn or mail,
        enabled=False,
        when_created=None,
        last_sign_in=None,
        on_premises_sync_enabled=synced,
        on_premises_dn=str(user.get("onPremisesDistinguishedName") or "").strip(),
        on_premises_sam=str(user.get("onPremisesSamAccountName") or "").strip(),
        proxy_addresses=proxies,
        given_name=str(user.get("givenName") or "").strip(),
        surname=str(user.get("surname") or "").strip(),
        soft_deleted=True,
        deleted_date_time=_parse_graph_datetime(user.get("deletedDateTime")),
    )


def analyze_soft_deleted_users(
    users: list[CloudUserRecord],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    findings: list[dict[str, Any]] = []
    for user in users:
        deleted_days = days_since(user.deleted_date_time)
        if deleted_days is not None:
            detail = f"Soft-deleted in Entra {deleted_days} day(s) ago"
            if user.deleted_date_time is not None:
                detail += f" ({user.deleted_date_time.date().isoformat()})"
        else:
            detail = "Soft-deleted in Entra (recycle bin ~30 days)"
        raw_upn = str(user.user_principal_name or "").strip()
        if user.mail and raw_upn and user.mail.lower() != raw_upn.lower():
            detail += f"; recycle-bin UPN: {raw_upn}"
        findings.append(
            _finding(
                category="SOFT_DELETED",
                user=user,
                details=detail,
                extra={
                    "soft_deleted": True,
                    "deleted_date_time": user.deleted_date_time.isoformat() if user.deleted_date_time else "",
                },
            )
        )
    return findings, {"SOFT_DELETED": len(findings)}


def cloud_stale_reason(user: CloudUserRecord, *, stale_days: int) -> str | None:
    if user.last_sign_in is not None:
        sign_in_days = user.days_since_sign_in
        if sign_in_days is not None and sign_in_days < stale_days:
            return None
        return f"M365 last sign-in {sign_in_days} days ago (threshold {stale_days} days)"

    created_days = user.days_since_created
    if created_days is not None and created_days < stale_days:
        return None
    if created_days is not None:
        return (
            f"No M365 sign-in on record; account created {created_days} days ago "
            f"(threshold {stale_days} days)"
        )
    return f"No M365 sign-in and created date unknown (threshold {stale_days} days)"


def should_flag_cloud_stale(
    user: CloudUserRecord,
    *,
    disabled_ou: str = "",
    exclude_stale_for_disabled: bool = True,
) -> bool:
    if exclude_stale_for_disabled and not user.enabled:
        return False
    if disabled_ou.strip() and user.on_premises_dn and is_under_ou(user.on_premises_dn, disabled_ou):
        return False
    return True


def _finding(
    *,
    category: str,
    user: CloudUserRecord,
    duplicate_key: str = "",
    duplicate_count: int = 0,
    details: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row = {
        "status": category,
        "category": category,
        "duplicate_key": duplicate_key,
        "duplicate_count": duplicate_count,
        "cloud_id": user.cloud_id,
        "audit_row_key": user.cloud_id,
        "display_name": user.display_name,
        "mail": user.mail,
        "user_principal_name": user.user_principal_name,
        "sam_account_name": user.on_premises_sam,
        "extension_attribute3": "",
        "extension_attribute9": "",
        "target_ou": user.ou,
        "on_premises_ou": user.on_premises_ou,
        "distinguished_name": user.on_premises_dn,
        "enabled": user.enabled,
        "on_premises_sync_enabled": user.on_premises_sync_enabled,
        "cloud_only": user.cloud_only,
        "when_created": user.when_created.isoformat() if user.when_created else "",
        "days_since_created": user.days_since_created if user.days_since_created is not None else "",
        "last_logon": "",
        "days_since_logon": "",
        "cloud_last_sign_in": user.last_sign_in.isoformat() if user.last_sign_in else "",
        "days_since_cloud_sign_in": user.days_since_sign_in if user.days_since_sign_in is not None else "",
        "details": details,
        "messages": [details] if details else [],
        "flags": [f"group:{duplicate_key}"] if duplicate_key else [],
        "actionable": True,
    }
    if extra:
        row.update(extra)
    return row


def _duplicate_findings(
    users: list[CloudUserRecord],
    *,
    category: str,
    value_getter: Callable[[CloudUserRecord], str],
    label: str,
) -> list[dict[str, Any]]:
    groups: dict[str, list[CloudUserRecord]] = defaultdict(list)
    for user in users:
        raw = value_getter(user).strip()
        if not raw:
            continue
        groups[raw.lower()].append(user)

    findings: list[dict[str, Any]] = []
    for _key, members in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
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
                    details=f"Duplicate {label} '{display_key}' shared by {len(members)} Entra accounts",
                )
            )
    return findings


def non_person_finding(user: CloudUserRecord, *, reason: str, likelihood: str) -> dict[str, Any]:
    """Report-mode row for an account excluded by the non-person filter (issue #3)."""
    return _finding(
        category="NON_PERSON",
        user=user,
        details=f"Excluded from person hygiene findings: {reason}",
        extra={
            "actionable": False,
            "person_classification": likelihood,
            "flags": [f"person:{likelihood}"],
        },
    )


def analyze_cloud_users(
    users: list[CloudUserRecord],
    *,
    stale_days: int = 365,
    disabled_ou: str = "",
    exclude_stale_for_disabled: bool = True,
    include_stale_onmicrosoft: bool = True,
    onmicrosoft_domain: str = "mvsu.onmicrosoft.com",
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    findings: list[dict[str, Any]] = []

    findings.extend(
        _duplicate_findings(
            users,
            category="DUPLICATE_MAIL",
            value_getter=lambda user: user.mail,
            label="mail",
        )
    )
    findings.extend(
        _duplicate_findings(
            users,
            category="DUPLICATE_UPN",
            value_getter=lambda user: user.user_principal_name,
            label="userPrincipalName",
        )
    )
    findings.extend(
        _duplicate_findings(
            users,
            category="DUPLICATE_SAM",
            value_getter=lambda user: user.on_premises_sam,
            label="onPremisesSamAccountName",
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
                "cloud_id": "",
                "audit_row_key": f"ou:{ou}",
                "display_name": "",
                "mail": "",
                "user_principal_name": "",
                "sam_account_name": "",
                "extension_attribute3": "",
                "target_ou": ou,
                "distinguished_name": "",
                "enabled": "",
                "when_created": "",
                "days_since_created": "",
                "last_logon": "",
                "days_since_logon": "",
                "cloud_last_sign_in": "",
                "days_since_cloud_sign_in": "",
                "details": f"{count} Entra user account(s) in this scope",
                "messages": [f"{count} Entra user account(s) in this scope"],
                "flags": [],
                "actionable": False,
            }
        )

    for user in users:
        if not user.enabled:
            findings.append(
                _finding(
                    category="DISABLED",
                    user=user,
                    details="Account is disabled in Entra ID",
                )
            )

        if should_flag_cloud_stale(
            user,
            disabled_ou=disabled_ou,
            exclude_stale_for_disabled=exclude_stale_for_disabled,
        ):
            stale_detail = cloud_stale_reason(user, stale_days=stale_days)
            if stale_detail:
                findings.append(
                    _finding(
                        category="STALE",
                        user=user,
                        details=stale_detail,
                    )
                )

        if include_stale_onmicrosoft:
            alias_finding = analyze_cloud_user_for_stale_alias(
                {
                    "id": user.cloud_id,
                    "displayName": user.display_name,
                    "mail": user.mail,
                    "userPrincipalName": user.user_principal_name,
                    "accountEnabled": user.enabled,
                    "onPremisesSyncEnabled": user.on_premises_sync_enabled,
                    "proxyAddresses": list(user.proxy_addresses),
                },
                onmicrosoft_domain=onmicrosoft_domain,
                include_disabled=True,
            )
            if alias_finding:
                alias_finding["distinguished_name"] = user.on_premises_dn
                alias_finding["sam_account_name"] = user.on_premises_sam
                alias_finding["when_created"] = user.when_created.isoformat() if user.when_created else ""
                alias_finding["days_since_created"] = (
                    user.days_since_created if user.days_since_created is not None else ""
                )
                alias_finding["cloud_last_sign_in"] = (
                    user.last_sign_in.isoformat() if user.last_sign_in else ""
                )
                alias_finding["days_since_cloud_sign_in"] = (
                    user.days_since_sign_in if user.days_since_sign_in is not None else ""
                )
                alias_finding["last_logon"] = ""
                alias_finding["days_since_logon"] = ""
                alias_finding["target_ou"] = user.ou
                findings.append(alias_finding)

    summary: dict[str, int] = {"USERS_SCANNED": len(users)}
    for row in findings:
        category = row.get("category", row.get("status", "UNKNOWN"))
        if category == "OU_SUMMARY":
            continue
        summary[category] = summary.get(category, 0) + 1

    return findings, summary
