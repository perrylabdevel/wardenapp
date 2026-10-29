"""Read one account's Entra sign-in attempts via Graph — read-only lockout triage.

When an account keeps locking, the question is *what* keeps trying it. Entra
records every attempt with the application, client, IP address and device, so
the source is in the sign-in log even when no domain controller logged a 4740
(a cloud account, or Entra smart lockout, never reaches AD at all).

Background (non-interactive) attempts are included by default: a device or app
renewing a session with a stale password is the usual culprit, and those never
appear in the interactive log.

    PYTHONPATH=. python scripts/read_entra_signins.py --user alex.morgan@mvsu.edu
    PYTHONPATH=. python scripts/read_entra_signins.py --user UPN --hours 72 --all

Needs the Warden app registration to hold AuditLog.Read.All (application).
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx

from scripts.read_entra_audit import access_token

# Non-interactive sign-ins are only filterable on beta.
GRAPH_BETA = "https://graph.microsoft.com/beta"

#: The codes worth naming in the summary. Anything else prints its own reason.
KNOWN_CODES = {
    50126: "wrong password",
    50053: "account locked (smart lockout or blocked IP)",
    50055: "password expired",
    50057: "account disabled",
    50074: "MFA required (not a failure of the password)",
    50076: "MFA required (not a failure of the password)",
    50140: "'Stay signed in' interrupt (not a failure)",
    53003: "blocked by Conditional Access",
    70043: "session expired by sign-in frequency policy",
    700082: "refresh token expired from inactivity",
    50173: "refresh token revoked (password changed since it was issued)",
    50089: "flow token expired",
    80012: "on-prem password check refused (pass-through authentication: outside logon hours)",
    81010: "Seamless SSO Kerberos ticket rejected",
}


def _fetch(url: str, headers: dict, limit: int) -> list[dict]:
    rows: list[dict] = []
    with httpx.Client(timeout=60) as client:
        while url and len(rows) < limit:
            response = client.get(url, headers=headers)
            if response.status_code == 403:
                raise SystemExit(
                    "Graph refused the sign-in log (403). The app registration needs the "
                    "AuditLog.Read.All application permission with admin consent, and the "
                    "tenant needs Entra ID P1 or higher for sign-in logs."
                )
            response.raise_for_status()
            payload = response.json()
            rows.extend(payload.get("value", []))
            url = payload.get("@odata.nextLink", "")
    return rows[:limit]


def _row(event: dict) -> dict:
    status = event.get("status") or {}
    device = event.get("deviceDetail") or {}
    location = event.get("location") or {}
    code = int(status.get("errorCode") or 0)
    event_types = event.get("signInEventTypes") or []
    return {
        "time": event.get("createdDateTime", ""),
        "code": code,
        "reason": KNOWN_CODES.get(code) or status.get("failureReason") or ("success" if code == 0 else ""),
        "app": event.get("appDisplayName") or event.get("appId") or "",
        "resource": event.get("resourceDisplayName") or "",
        "client": event.get("clientAppUsed") or "",
        "ip": event.get("ipAddress") or "",
        "where": ", ".join(p for p in (location.get("city"), location.get("countryOrRegion")) if p),
        "device": device.get("displayName") or "(no device name)",
        "os": device.get("operatingSystem") or "",
        "browser": device.get("browser") or "",
        "kind": "background" if "nonInteractiveUser" in event_types else "interactive",
        "auth": event.get("authenticationRequirement") or "",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", required=True, help="The account's UPN, e.g. alex.morgan@mvsu.edu")
    parser.add_argument("--hours", type=int, default=48, help="How far back to look (default 48)")
    parser.add_argument("--all", action="store_true", help="Include successful sign-ins too")
    parser.add_argument("--interactive-only", action="store_true", help="Skip background sign-ins")
    parser.add_argument("--limit", type=int, default=500, help="Max events to read (default 500)")
    args = parser.parse_args()

    since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    upn = args.user.strip().replace("'", "''")
    clauses = [f"userPrincipalName eq '{upn}'", f"createdDateTime ge {since}"]
    if not args.all:
        clauses.append("status/errorCode ne 0")
    kinds = ["interactiveUser"] if args.interactive_only else ["interactiveUser", "nonInteractiveUser"]
    clauses.append("(" + " or ".join(f"signInEventTypes/any(t: t eq '{k}')" for k in kinds) + ")")
    url = f"{GRAPH_BETA}/auditLogs/signIns?$filter={' and '.join(clauses)}&$top=200"

    headers = {"Authorization": f"Bearer {access_token()}"}
    events = [_row(event) for event in _fetch(url, headers, args.limit)]
    if not events:
        print(f"No {'sign-ins' if args.all else 'failed sign-ins'} for {args.user} in the last {args.hours} hours.")
        return 0

    print(f"{len(events)} {'sign-in(s)' if args.all else 'failed sign-in(s)'} for {args.user}, "
          f"last {args.hours} hours, newest first\n")

    # The summary is the answer: the same source failing over and over.
    groups = Counter(
        (e["code"], e["reason"], e["app"], e["client"], e["ip"], e["device"], e["kind"]) for e in events
    )
    print("By source (most frequent first):")
    for (code, reason, app, client, ip, device, kind), count in groups.most_common(15):
        print(f"  {count:>4} x  {code} {reason}")
        print(f"         app={app!r} client={client!r} {kind}")
        print(f"         ip={ip} device={device!r}")
    print()

    print("Events:")
    for e in events:
        print(
            f"  {e['time']}  {e['code']:>6} {e['reason'][:45]:<45} {e['kind']:<11} "
            f"{e['app'][:28]:<28} {e['client'][:22]:<22} {e['ip']:<15} {e['where']:<20} "
            f"{e['device']} {e['os']} {e['browser']}".rstrip()
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
