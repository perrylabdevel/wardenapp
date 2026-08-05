from __future__ import annotations

from typing import Any

from app.transform.proxy import diff_proxy_addresses, expected_proxy_addresses
from app.transform.sync_link import evaluate_sync_link


def build_cloud_proxy_diff(
    cloud_proxy_addresses: list[str],
    *,
    mail: str,
    upn: str,
    sam: str,
    onmicrosoft_domain: str,
) -> dict[str, Any]:
    try:
        expected = expected_proxy_addresses(mail, upn, onmicrosoft_domain=onmicrosoft_domain)
    except ValueError:
        return {"healthy": False, "current": cloud_proxy_addresses, "expected": [], "entries": []}
    return diff_proxy_addresses(
        cloud_proxy_addresses,
        expected,
        mail=mail,
        upn=upn,
        sam=sam,
    ).to_dict()


def summarize_cloud_drift(
    *,
    on_prem_diff: dict[str, Any] | None,
    cloud_diff: dict[str, Any] | None,
    graph_diff: dict[str, Any] | None,
    cloud_user_found: bool,
    deleted_conflicts: list[dict[str, Any]],
    exo_verified: bool = False,
) -> tuple[bool, list[str]]:
    """Return overall healthy flag and human-readable drift messages."""
    messages: list[str] = []
    on_prem_healthy = bool((on_prem_diff or {}).get("healthy"))
    cloud_healthy = bool((cloud_diff or {}).get("healthy")) if cloud_diff is not None else False
    graph_healthy = bool((graph_diff or {}).get("healthy")) if graph_diff is not None else cloud_healthy

    if not cloud_user_found:
        messages.append("No matching Entra ID user found by UPN or mail.")
    if deleted_conflicts:
        count = len(deleted_conflicts)
        messages.append(
            f"{count} deleted Entra object{'s' if count != 1 else ''} may hold conflicting address(es)."
        )

    if exo_verified and cloud_healthy and not graph_healthy:
        messages.append(
            "Exchange Online mailbox aliases are correct. Entra Graph proxyAddresses still shows "
            "stale values — this lags behind EXO and the M365 admin portal until the next sync cycle."
        )

    if cloud_user_found:
        if cloud_healthy and not on_prem_healthy:
            messages.append(
                "Cloud aliases look correct; on-prem proxyAddresses is out of sync "
                "(optional on-prem heal to align AD with Entra)."
            )
        elif on_prem_healthy and cloud_healthy:
            messages.append("On-prem and cloud email alias sets align.")
        elif on_prem_healthy and not cloud_healthy:
            messages.append("On-prem looks healthy but cloud aliases differ — investigate Entra / Exchange.")
        elif not on_prem_healthy and not cloud_healthy:
            messages.append("Both on-prem and cloud email alias sets need attention.")
        elif not on_prem_healthy and cloud_healthy:
            pass  # covered above

    overall_healthy = (
        cloud_user_found
        and cloud_healthy
        and on_prem_healthy
        and not deleted_conflicts
    )
    return overall_healthy, messages


def build_cloud_check_result(
    on_prem: dict[str, Any],
    *,
    graph_configured: bool,
    cloud_user: dict[str, Any] | None,
    deleted_conflicts: list[dict[str, Any]],
    graph_error: str | None = None,
    onmicrosoft_domain: str,
    exo_proxy_addresses: list[str] | None = None,
    exo_error: str | None = None,
    sync_scope_ous: list[str] | None = None,
) -> dict[str, Any]:
    mail = on_prem.get("mail", "")
    upn = on_prem.get("user_principal_name", "")
    sam = on_prem.get("sam_account_name", "")
    on_prem_diff = on_prem.get("proxy_diff")

    graph_proxy_addresses: list[str] = []
    graph_diff: dict[str, Any] | None = None
    if cloud_user:
        raw = cloud_user.get("proxyAddresses") or cloud_user.get("proxy_addresses") or []
        if isinstance(raw, str):
            graph_proxy_addresses = [raw]
        else:
            graph_proxy_addresses = [str(item) for item in raw if item]
        if mail:
            graph_diff = build_cloud_proxy_diff(
                graph_proxy_addresses,
                mail=mail,
                upn=upn,
                sam=sam,
                onmicrosoft_domain=onmicrosoft_domain,
            )

    cloud_diff = graph_diff
    exo_verified = False
    if exo_proxy_addresses is not None and mail:
        exo_diff = build_cloud_proxy_diff(
            exo_proxy_addresses,
            mail=mail,
            upn=upn,
            sam=sam,
            onmicrosoft_domain=onmicrosoft_domain,
        )
        if exo_diff.get("healthy"):
            cloud_diff = exo_diff
            exo_verified = True

    cloud_user_found = cloud_user is not None
    sync_link = evaluate_sync_link(
        on_prem=on_prem,
        cloud_user=cloud_user,
        deleted_conflicts=deleted_conflicts,
        sync_scope_ous=sync_scope_ous or [],
    )
    healthy, messages = summarize_cloud_drift(
        on_prem_diff=on_prem_diff,
        cloud_diff=cloud_diff,
        graph_diff=graph_diff,
        cloud_user_found=cloud_user_found,
        deleted_conflicts=deleted_conflicts,
        exo_verified=exo_verified,
    )

    # A broken hybrid link is an account-health problem in its own right: aliases
    # can be perfect while on-prem edits silently never reach Entra.
    link_broken = bool(sync_link["applicable"]) and not sync_link["linked"]
    if link_broken:
        healthy = False
        link_lines = [
            line
            for line in (sync_link["summary"], *sync_link["details"])
            if line and line not in messages
        ]
        messages = [*link_lines, *messages]

    return {
        "configured": graph_configured,
        "healthy": healthy,
        "messages": messages,
        "sync_link": sync_link,
        "error": graph_error,
        "exo_error": exo_error,
        "on_prem_proxy_diff": on_prem_diff,
        "cloud_user": _normalize_cloud_user(cloud_user) if cloud_user else None,
        "cloud_proxy_diff": cloud_diff,
        "cloud_proxy_source": "exo" if exo_verified else "graph",
        "graph_proxy_diff": graph_diff,
        "exo_proxy_addresses": exo_proxy_addresses or [],
        "deleted_conflicts": deleted_conflicts,
        "recommendations": [
            *(sync_link["actions"] if link_broken else []),
            *_recommendations(
                on_prem_healthy=bool((on_prem_diff or {}).get("healthy")),
                cloud_healthy=bool((cloud_diff or {}).get("healthy")) if cloud_diff else False,
                cloud_user_found=cloud_user_found,
                deleted_conflicts=deleted_conflicts,
                exo_verified=exo_verified,
                graph_healthy=bool((graph_diff or {}).get("healthy")) if graph_diff else False,
            ),
        ],
    }


def _recommendations(
    *,
    on_prem_healthy: bool,
    cloud_healthy: bool,
    cloud_user_found: bool,
    deleted_conflicts: list[dict[str, Any]],
    exo_verified: bool = False,
    graph_healthy: bool = False,
) -> list[str]:
    items: list[str] = []
    if deleted_conflicts:
        items.append("Review deleted Entra objects before changing aliases (Phase 3 cleanup).")
    if exo_verified and cloud_healthy and not graph_healthy:
        items.append("No further cloud action needed — mailbox routing is correct in Exchange Online.")
    elif cloud_user_found and cloud_healthy and not on_prem_healthy:
        items.append("On-prem heal is optional — cloud routing already looks correct.")
    elif cloud_user_found and not cloud_healthy:
        items.append(
            "Fix the cloud alias in Exchange Online — downstream services "
            "(e.g. Canvas) key on the onmicrosoft alias."
        )
    elif not cloud_user_found:
        items.append("Verify UPN/mail match between AD and Entra, or confirm the account is cloud-only.")
    return items


def _normalize_cloud_user(user: dict[str, Any]) -> dict[str, Any]:
    proxies = user.get("proxyAddresses") or user.get("proxy_addresses") or []
    if isinstance(proxies, str):
        proxies = [proxies]
    return {
        "id": user.get("id", ""),
        "display_name": user.get("displayName") or user.get("display_name", ""),
        "user_principal_name": user.get("userPrincipalName") or user.get("user_principal_name", ""),
        "mail": user.get("mail", ""),
        "proxy_addresses": [str(item) for item in proxies if item],
        "account_enabled": bool(user.get("accountEnabled", user.get("account_enabled", False))),
        "on_premises_sync_enabled": bool(
            user.get("onPremisesSyncEnabled", user.get("on_premises_sync_enabled", False))
        ),
        "on_premises_immutable_id": user.get("onPremisesImmutableId")
        or user.get("on_premises_immutable_id")
        or "",
    }


def _normalize_deleted_user(user: dict[str, Any]) -> dict[str, Any]:
    proxies = user.get("proxyAddresses") or []
    if isinstance(proxies, str):
        proxies = [proxies]
    return {
        "id": user.get("id", ""),
        "display_name": user.get("displayName", ""),
        "user_principal_name": user.get("userPrincipalName", ""),
        "mail": user.get("mail", ""),
        "proxy_addresses": [str(item) for item in proxies if item],
        "deleted_date_time": user.get("deletedDateTime", ""),
        # Carried so the sync-link check can tell "this recycle-bin object owns
        # the anchor" from "it merely shares an address".
        "on_premises_immutable_id": str(
            user.get("onPremisesImmutableId") or user.get("on_premises_immutable_id") or ""
        ),
    }


def normalize_deleted_users(users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_normalize_deleted_user(user) for user in users]
