from __future__ import annotations

from typing import Any

from app.transform.exo_script import plan_cloud_alias_fix
from app.transform.proxy import _email_local_part, _identity_local_parts


def classify_stale_alias(alias_local: str, identity_locals: set[str], *, mail: str) -> str:
    """Categorize a stale onmicrosoft local part (SANITIZED rows are excluded upstream)."""
    alias = alias_local.casefold()
    domain_flat = ""
    domain_text = ""
    if mail and "@" in mail:
        domain_text = mail.rpartition("@")[2].casefold()
        domain_flat = domain_text.replace(".", "")
    for ident in identity_locals:
        if domain_text and alias == f"{ident}{domain_text}":
            return "DOMAIN_GLUED"
        if domain_flat and alias == f"{ident}{domain_flat}":
            return "DOMAIN_GLUED"
    alias_tokens = {part for part in alias.split(".") if part}
    for ident in identity_locals:
        ident_tokens = {part for part in ident.split(".") if part}
        if alias_tokens == ident_tokens and alias != ident:
            return "NAME_ORDER"
    return "MISSPELLING"


def analyze_cloud_user_for_stale_alias(
    user: dict[str, Any],
    *,
    onmicrosoft_domain: str,
    include_disabled: bool = True,
) -> dict[str, Any] | None:
    """Return one audit finding row when cloud onmicrosoft alias drifts from identity."""
    mail = str(user.get("mail") or user.get("userPrincipalName") or user.get("user_principal_name") or "").strip()
    upn = str(user.get("userPrincipalName") or user.get("user_principal_name") or mail).strip()
    if not mail or "@" not in mail:
        return None

    enabled = bool(user.get("accountEnabled", user.get("account_enabled", True)))
    if not include_disabled and not enabled:
        return None

    proxies_raw = user.get("proxyAddresses") or user.get("proxy_addresses") or []
    if isinstance(proxies_raw, str):
        proxies_raw = [proxies_raw]
    proxies = [str(item) for item in proxies_raw if item]

    plan = plan_cloud_alias_fix(
        proxies,
        mail=mail,
        upn=upn,
        sam="",
        onmicrosoft_domain=onmicrosoft_domain,
    )
    if not plan.has_changes:
        return None

    identity_locals = _identity_local_parts(mail, upn, "")
    categories = sorted(
        {
            classify_stale_alias(_email_local_part(item.partition(":")[2]), identity_locals, mail=mail)
            for item in plan.remove
            if ":" in item
        }
    )
    if not categories:
        # Nothing to remove, only an alias to add — a pilot-migrated student
        # whose old onmicrosoft alias is kept, or a mailbox that never had one.
        category = "MISSING_ONMICROSOFT"
    else:
        category = categories[0] if len(categories) == 1 else "MIXED"
    correct = plan.add[0] if plan.add else ""
    stale_text = ", ".join(plan.remove)
    correct_text = correct or "—"
    details = (
        f"Stale: {stale_text}; expected: {correct_text}"
        if plan.remove
        else f"Missing: {correct_text} (add only — nothing is removed)"
    )
    synced = user.get("onPremisesSyncEnabled", user.get("on_premises_sync_enabled"))
    cloud_id = str(user.get("id") or user.get("cloud_id") or "").strip()

    return {
        "category": category,
        "status": "STALE_ONMICROSOFT",
        "display_name": user.get("displayName") or user.get("display_name") or "",
        "mail": mail,
        "user_principal_name": upn,
        "cloud_id": cloud_id,
        "account_enabled": enabled,
        "on_premises_sync_enabled": synced,
        "cloud_only": synced is not True,
        "stale_alias": stale_text,
        "correct_alias": correct_text,
        "plan": plan.to_dict(),
        "audit_row_key": cloud_id or upn,
        "details": details,
        "sam_account_name": "",
        "extension_attribute3": "",
        "target_ou": "Entra ID",
        "actionable": True,
    }


def scan_users_for_stale_onmicrosoft(
    users: list[dict[str, Any]],
    *,
    onmicrosoft_domain: str,
    include_disabled: bool = True,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for user in users:
        finding = analyze_cloud_user_for_stale_alias(
            user,
            onmicrosoft_domain=onmicrosoft_domain,
            include_disabled=include_disabled,
        )
        if finding:
            findings.append(finding)
    return findings


def summarize_cloud_alias_findings(findings: list[dict[str, Any]], *, users_scanned: int) -> dict[str, int]:
    summary: dict[str, int] = {"USERS_SCANNED": users_scanned, "STALE_ONMICROSOFT": len(findings)}
    actionable = 0
    for row in findings:
        category = str(row.get("category") or "UNKNOWN")
        summary[category] = summary.get(category, 0) + 1
        if row.get("actionable", True) and category != "GRAPH_LAG":
            actionable += 1
    summary["ACTIONABLE"] = actionable
    summary["GRAPH_LAG"] = summary.get("GRAPH_LAG", 0)
    enabled = sum(1 for row in findings if row.get("account_enabled"))
    summary["ENABLED"] = enabled
    summary["DISABLED"] = len(findings) - enabled
    return summary


def resolve_exo_proxies_for_finding(
    finding: dict[str, Any],
    exo_results: dict[str, list[str] | str],
) -> list[str] | str | None:
    """Return EXO proxy list, error string, or None when no mailbox data was returned."""
    upn = str(finding.get("user_principal_name") or "").strip()
    mail = str(finding.get("mail") or "").strip()
    for identity in (upn, mail):
        if not identity:
            continue
        hit = exo_results.get(identity)
        if hit is not None:
            return hit
    return None


def is_exo_alias_healthy(
    *,
    mail: str,
    upn: str,
    exo_proxies: list[str],
    onmicrosoft_domain: str,
) -> bool:
    plan = plan_cloud_alias_fix(
        exo_proxies,
        mail=mail,
        upn=upn,
        sam="",
        onmicrosoft_domain=onmicrosoft_domain,
    )
    return not plan.has_changes


def apply_exo_precheck_to_findings(
    findings: list[dict[str, Any]],
    exo_results: dict[str, list[str] | str],
    *,
    onmicrosoft_domain: str,
) -> list[dict[str, Any]]:
    """Reclassify Graph-only stale rows as GRAPH_LAG when EXO aliases are already correct."""
    updated: list[dict[str, Any]] = []
    for finding in findings:
        row = dict(finding)
        mail = str(row.get("mail") or "").strip()
        upn = str(row.get("user_principal_name") or mail).strip()
        exo_hit = resolve_exo_proxies_for_finding(row, exo_results)
        if isinstance(exo_hit, str):
            row["exo_precheck"] = "error"
            row["exo_error"] = exo_hit
            row["actionable"] = True
            updated.append(row)
            continue
        if not isinstance(exo_hit, list):
            row["exo_precheck"] = "missing"
            row["actionable"] = True
            updated.append(row)
            continue
        if is_exo_alias_healthy(mail=mail, upn=upn, exo_proxies=exo_hit, onmicrosoft_domain=onmicrosoft_domain):
            row["graph_category"] = row.get("category", "")
            row["category"] = "GRAPH_LAG"
            row["status"] = "GRAPH_LAG"
            row["actionable"] = False
            row["exo_precheck"] = "healthy"
            row["details"] = (
                "Exchange Online aliases are correct; Entra Graph proxyAddresses still show stale "
                "values (sync lag). No fix needed."
            )
        else:
            row["exo_precheck"] = "stale"
            row["actionable"] = True
        updated.append(row)
    return updated
