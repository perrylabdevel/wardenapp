from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
import msal

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPES = ["https://graph.microsoft.com/.default"]
SIGN_IN_FIELDS = (
    "lastSuccessfulSignInDateTime",
    "lastSignInDateTime",
    "lastNonInteractiveSignInDateTime",
)


def parse_sign_in_activity(activity: dict[str, Any] | None) -> datetime | None:
    if not activity:
        return None
    parsed: list[datetime] = []
    for field in SIGN_IN_FIELDS:
        raw = activity.get(field)
        if not raw:
            continue
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        parsed.append(dt.astimezone(timezone.utc))
    return max(parsed) if parsed else None


@dataclass(frozen=True)
class GraphSignInSnapshot:
    by_identity: dict[str, datetime]
    users_seen: int


class GraphSignInClient:
    def __init__(self, tenant_id: str, client_id: str, client_secret: str) -> None:
        self.tenant_id = tenant_id.strip()
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        if not all([self.tenant_id, self.client_id, self.client_secret]):
            raise ValueError("Azure Graph credentials are incomplete")

    def _access_token(self) -> str:
        app = msal.ConfidentialClientApplication(
            self.client_id,
            authority=f"https://login.microsoftonline.com/{self.tenant_id}",
            client_credential=self.client_secret,
        )
        result = app.acquire_token_for_client(scopes=GRAPH_SCOPES)
        token = result.get("access_token")
        if not token:
            error = result.get("error_description") or result.get("error") or "unknown error"
            raise RuntimeError(f"Microsoft Graph authentication failed: {error}")
        return token

    def fetch_sign_in_by_identity(self) -> GraphSignInSnapshot:
        """Map lowercased UPN/mail to the most recent Entra ID sign-in timestamp."""
        token = self._access_token()
        headers = {"Authorization": f"Bearer {token}"}
        lookup: dict[str, datetime] = {}
        url = (
            f"{GRAPH_ROOT}/users?$select=userPrincipalName,mail,signInActivity"
            "&$top=999"
        )
        users_seen = 0

        with httpx.Client(timeout=60.0) as client:
            while url:
                response = client.get(url, headers=headers)
                response.raise_for_status()
                payload = response.json()
                for user in payload.get("value", []):
                    users_seen += 1
                    sign_in = parse_sign_in_activity(user.get("signInActivity"))
                    if sign_in is None:
                        continue
                    for key in (user.get("userPrincipalName"), user.get("mail")):
                        if not key:
                            continue
                        normalized = str(key).strip().lower()
                        existing = lookup.get(normalized)
                        if existing is None or sign_in > existing:
                            lookup[normalized] = sign_in
                url = payload.get("@odata.nextLink")

        return GraphSignInSnapshot(by_identity=lookup, users_seen=users_seen)
