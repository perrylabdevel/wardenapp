"""Diagnose which Microsoft Graph application permissions the configured app actually has.

Decodes the `roles` claim from a real client-credentials token and probes the
endpoints Warden depends on, so a 403 can be traced to a missing grant rather
than to code.

    PYTHONPATH=. python scripts/check_graph_permissions.py [user-upn]
"""

from __future__ import annotations

import base64
import json
import sys

import httpx
import msal

from app.config import get_settings

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"

REQUIRED = {
    "User.Read.All": "user lookup / cloud check",
    "Directory.Read.All": "cloud audit, licensing lookups",
    "Organization.Read.All": "license SKU discovery",
    "LicenseAssignment.ReadWrite.All": "M365 license assignment",
    "User.ReadWrite.All": "usage location, soft-delete remediation",
    "UserAuthenticationMethod.ReadWrite.All": "authentication phone (MFA mobile)",
}


def decode_roles(token: str) -> list[str]:
    payload_b64 = token.split(".")[1]
    padding = "=" * (-len(payload_b64) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload_b64 + padding))
    return sorted(claims.get("roles", []))


def main() -> int:
    settings = get_settings()
    tenant = settings.azure_tenant_id.strip()
    client_id = settings.azure_client_id.strip()
    secret = settings.azure_client_secret.strip()

    if not all([tenant, client_id, secret]):
        print("Graph credentials incomplete. Set AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET in .env.")
        return 2

    print(f"Tenant:    {tenant}")
    print(f"Client ID: {client_id}\n")

    app = msal.ConfidentialClientApplication(
        client_id,
        authority=f"https://login.microsoftonline.com/{tenant}",
        client_credential=secret,
    )
    result = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
    token = result.get("access_token")
    if not token:
        print("Token request FAILED:", result.get("error_description") or result.get("error"))
        return 2

    granted = decode_roles(token)
    print("Granted application permissions (roles claim in the issued token):")
    for role in granted:
        print(f"  + {role}")
    if not granted:
        print("  (none — no application permissions have been admin-consented)")

    print("\nWarden feature requirements:")
    missing = []
    for role, why in REQUIRED.items():
        if role in granted:
            print(f"  OK      {role:<42} {why}")
        else:
            missing.append(role)
            print(f"  MISSING {role:<42} {why}")

    upn = sys.argv[1] if len(sys.argv) > 1 else ""
    if upn:
        print(f"\nLive probe against {upn}:")
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(
                f"{GRAPH_ROOT}/users/{upn}",
                headers=headers,
                params={"$select": "id,displayName,userPrincipalName"},
            )
            print(f"  GET /users/{upn} -> {resp.status_code}")
            if resp.status_code != 200:
                print("   ", resp.text[:400])
                return 1
            user_id = resp.json()["id"]

            # Directory roles decide whether a write against this account can
            # succeed at all: Entra refuses application-permission writes on a
            # role holder no matter what the app is consented for, so a granted
            # User.ReadWrite.All is not the whole answer to "why 403 on delete".
            resp = client.get(
                f"{GRAPH_ROOT}/users/{user_id}/transitiveMemberOf",
                headers=headers,
                params={"$select": "id,displayName"},
            )
            print(f"  GET /users/{user_id}/transitiveMemberOf -> {resp.status_code}")
            if resp.status_code == 200:
                roles = sorted(
                    {
                        (entry.get("displayName") or "").strip()
                        for entry in resp.json().get("value", [])
                        if str(entry.get("@odata.type", "")).endswith("directoryRole")
                        and (entry.get("displayName") or "").strip()
                    }
                )
                if roles:
                    print(f"    PROTECTED — holds directory role(s): {', '.join(roles)}")
                    print("    No application permission can delete, disable, or enable this")
                    print("    account. Remove the role assignment, or act as a Global Admin.")
                else:
                    print("    (no directory roles — not protected from application writes)")

            resp = client.get(
                f"{GRAPH_ROOT}/users/{user_id}/authentication/phoneMethods",
                headers=headers,
            )
            print(f"  GET /users/{user_id}/authentication/phoneMethods -> {resp.status_code}")
            body = resp.json() if resp.content else {}
            if resp.status_code == 200:
                methods = body.get("value", [])
                if not methods:
                    print("    (no phone methods registered)")
                for method in methods:
                    print(f"    {method.get('phoneType')}: {method.get('phoneNumber')}")
            else:
                error = body.get("error", {})
                print(f"    code:    {error.get('code')}")
                print(f"    message: {error.get('message')}")

    if missing:
        print("\nResult: missing grants above. Add them as APPLICATION permissions on the")
        print(f"        app registration with client ID {client_id}, then Grant admin consent.")
        return 1

    print("\nResult: all required permissions granted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
