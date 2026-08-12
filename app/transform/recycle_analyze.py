"""Normalize deleted AD user LDAP rows into audit-style finding rows."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app.ad.user_record import days_since, parse_last_logon

RECYCLE_COLLISION_FLAGS = frozenset({"SAM_EXISTS_IN_AD", "MAIL_EXISTS_IN_AD"})


def infer_recycle_search_mode(query: str) -> str:
    """Guess the recycle-bin search mode for a Users Find query string."""
    text = (query or "").strip()
    if not text:
        return "query"
    if "@" in text:
        return "mail"
    if re.fullmatch(r"\d+", text):
        return "ext3"
    return "sam"


def reconcile_recycle_hint(flags: list[str] | None, row: dict[str, Any]) -> dict[str, str] | None:
    """When import reconcile flags a name collision, suggest a recycle-bin lookup."""
    flag_set = set(flags or [])
    if not flag_set & RECYCLE_COLLISION_FLAGS:
        return None
    if "SAM_EXISTS_IN_AD" in flag_set:
        query = str(row.get("sam_account_name") or "").strip()
        mode = "sam"
    else:
        query = str(row.get("mail") or row.get("user_principal_name") or "").strip()
        mode = "mail"
    if not query:
        return None
    return {"query": query, "mode": mode}


def parse_when_changed(value: object) -> datetime | None:
    """Parse AD whenChanged (same generalized-time shape as whenCreated)."""
    return parse_last_logon(value)


def days_since_deleted(when_changed: object) -> int | None:
    return days_since(parse_when_changed(when_changed))


def last_known_parent(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return str(value[0] or "").strip()
    return str(value).strip()


def _normalize_deleted_row(raw: dict[str, Any]) -> dict[str, Any]:
    dn = str(raw.get("distinguishedName") or raw.get("dn") or "").strip()
    when_changed = raw.get("whenChanged")
    parent = last_known_parent(raw.get("lastKnownParent"))
    deleted_days = days_since_deleted(when_changed)
    when_changed_dt = parse_when_changed(when_changed)

    return {
        "distinguished_name": dn,
        "object_guid": str(raw.get("object_guid") or raw.get("objectGUID") or "").strip(),
        "sam_account_name": str(raw.get("sAMAccountName") or "").strip(),
        "user_principal_name": str(raw.get("userPrincipalName") or "").strip(),
        "mail": str(raw.get("mail") or "").strip(),
        "extension_attribute3": str(raw.get("extensionAttribute3") or "").strip(),
        "extension_attribute9": str(raw.get("extensionAttribute9") or "").strip(),
        "extension_attribute1": str(raw.get("extensionAttribute1") or "").strip(),
        "given_name": str(raw.get("givenName") or "").strip(),
        "surname": str(raw.get("sn") or "").strip(),
        "display_name": str(raw.get("displayName") or "").strip(),
        "last_known_parent": parent,
        "when_changed": when_changed_dt.isoformat() if when_changed_dt else str(when_changed or ""),
        "days_since_deleted": deleted_days if deleted_days is not None else "",
        "is_deleted": True,
    }


def analyze_deleted_ad_users(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    findings: list[dict[str, Any]] = []
    for raw in rows:
        normalized = _normalize_deleted_row(raw)
        deleted_days = normalized.get("days_since_deleted")
        parent = normalized.get("last_known_parent") or ""
        if deleted_days != "" and deleted_days is not None:
            detail = f"Deleted from AD {deleted_days} day(s) ago"
            if normalized.get("when_changed"):
                detail += f" ({normalized['when_changed'][:10]})"
        else:
            detail = "Deleted from AD (recycle bin)"
        if parent:
            detail += f"; last known parent: {parent}"

        row = {
            "status": "AD_DELETED",
            "category": "AD_DELETED",
            "student_id": normalized.get("extension_attribute3") or "",
            "given_name": normalized.get("given_name") or "",
            "surname": normalized.get("surname") or "",
            "display_name": normalized.get("display_name") or "",
            "sam_account_name": normalized.get("sam_account_name") or "",
            "user_principal_name": normalized.get("user_principal_name") or "",
            "mail": normalized.get("mail") or "",
            "extension_attribute3": normalized.get("extension_attribute3") or "",
            "extension_attribute9": normalized.get("extension_attribute9") or "",
            "target_ou": parent,
            "distinguished_name": normalized.get("distinguished_name") or "",
            "object_guid": normalized.get("object_guid") or "",
            "last_known_parent": parent,
            "when_changed": normalized.get("when_changed") or "",
            "days_since_deleted": deleted_days if deleted_days != "" else "",
            "details": detail,
            "messages": [detail],
            "flags": [],
        }
        findings.append(row)
    return findings, {"AD_DELETED": len(findings)}
