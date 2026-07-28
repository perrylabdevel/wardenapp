"""Read recent Microsoft Entra directory audit events via Graph.

Read-only triage helper: shows what actually changed in the tenant and who did it,
so an operator can confirm or rule out an unintended write.

    PYTHONPATH=. python scripts/read_entra_audit.py [--hours N] [--target UPN] [--activity TEXT]
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

import httpx
import msal

from app.config import get_settings

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"


def access_token() -> str:
    settings = get_settings()
    tenant = settings.azure_tenant_id.strip()
    client_id = settings.azure_client_id.strip()
    secret = settings.azure_client_secret.strip()
    if not all([tenant, client_id, secret]):
        raise SystemExit("Graph credentials incomplete. Check AZURE_* values in .env.")
    app = msal.ConfidentialClientApplication(
        client_id,
        authority=f"https://login.microsoftonline.com/{tenant}",
        client_credential=secret,
    )
    result = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
    token = result.get("access_token")
    if not token:
        raise SystemExit(f"Token request failed: {result.get('error_description') or result.get('error')}")
    return token


def describe_initiator(initiated_by: dict) -> str:
    user = initiated_by.get("user") or {}
    app = initiated_by.get("app") or {}
    if user.get("userPrincipalName"):
        return f"user {user['userPrincipalName']}"
    if user.get("id"):
        return f"user {user['id']}"
    if app.get("displayName") or app.get("appId"):
        return f"app {app.get('displayName') or ''} ({app.get('appId') or ''})".strip()
    return "unknown"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, default=4, help="How far back to look (default 4)")
    parser.add_argument("--target", default="", help="Only events touching this UPN / display name")
    parser.add_argument("--activity", default="", help="Substring filter on activity name")
    parser.add_argument("--limit", type=int, default=100, help="Max events to print")
    parser.add_argument("--verbose", action="store_true", help="Show modified property values")
    args = parser.parse_args()

    since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    headers = {"Authorization": f"Bearer {access_token()}"}

    url = f"{GRAPH_ROOT}/auditLogs/directoryAudits"
    params = {"$filter": f"activityDateTime ge {since}", "$top": "999"}

    events = []
    with httpx.Client(timeout=60.0) as client:
        while url and len(events) < 2000:
            resp = client.get(url, headers=headers, params=params)
            if resp.status_code >= 400:
                body = resp.json() if resp.content else {}
                err = body.get("error", {})
                print(f"Graph error {resp.status_code}: {err.get('code')} - {err.get('message')}")
                return 1
            payload = resp.json()
            events.extend(payload.get("value", []))
            url = payload.get("@odata.nextLink")
            params = None

    print(f"Directory audit events since {since} (UTC): {len(events)} total\n")

    target = args.target.strip().lower()
    activity_filter = args.activity.strip().lower()
    shown = 0

    for event in events:
        activity = event.get("activityDisplayName", "")
        if activity_filter and activity_filter not in activity.lower():
            continue

        resources = event.get("targetResources", []) or []
        if target:
            names = " ".join(
                str(r.get("userPrincipalName") or "") + " " + str(r.get("displayName") or "")
                for r in resources
            ).lower()
            if target not in names:
                continue

        if shown >= args.limit:
            break
        shown += 1

        when = event.get("activityDateTime", "")
        result = event.get("result", "")
        category = event.get("category", "")
        print(f"[{when}] {result.upper():<9} {category}/{activity}")
        print(f"    by: {describe_initiator(event.get('initiatedBy', {}) or {})}")
        reason = event.get("resultReason")
        if reason:
            print(f"    reason: {reason}")

        for resource in resources:
            label = resource.get("userPrincipalName") or resource.get("displayName") or resource.get("id") or "?"
            print(f"    target: {resource.get('type', '?')} {label}")
            for prop in resource.get("modifiedProperties", []) or []:
                name = prop.get("displayName", "?")
                if args.verbose:
                    old = str(prop.get("oldValue") or "")[:160]
                    new = str(prop.get("newValue") or "")[:160]
                    print(f"      {name}: {old} -> {new}")
                else:
                    print(f"      changed: {name}")
        print()

    if not shown:
        print("No events matched the filters.")
    elif shown < len(events):
        print(f"(showing {shown} matching of {len(events)} events; widen with --hours or drop filters)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
