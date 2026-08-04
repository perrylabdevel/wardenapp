"""Transports for the account-created notice.

Graph `sendMail` is the shipped backend: it reuses the app-only MSAL credentials
Warden already holds, so there is no relay to run and no second secret to
rotate. The `NotificationSender` protocol exists so an SMTP relay can be added
without touching the service — see the design doc's transport section.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx
import msal

from app.azure.graph_client import GRAPH_ROOT, GRAPH_SCOPES
from app.notifications.message import NotificationMessage


@dataclass(frozen=True)
class SendResult:
    sent: bool
    detail: str = ""


#: Why a sender could not be built, in the words the operator needs.
CREDENTIALS_INCOMPLETE = (
    "Microsoft Graph credentials are incomplete, so no mail can be sent. "
    "Set AZURE_TENANT_ID, AZURE_CLIENT_ID and AZURE_CLIENT_SECRET in .env."
)


def graph_sender_from_settings() -> "GraphMailSender | None":
    """Build the shipped transport from the process settings, or None.

    Both mail paths — the automatic account-created notice and the operator's
    on-demand SSO dispatch — need the same credentials, and both have to say the
    same thing when they are missing.
    """
    from app.config import get_settings

    settings = get_settings()
    try:
        return GraphMailSender(
            settings.azure_tenant_id,
            settings.azure_client_id,
            settings.azure_client_secret,
        )
    except ValueError:
        return None


class NotificationSender(Protocol):
    def send(self, message: NotificationMessage) -> SendResult: ...


class GraphMailSender:
    """Send as a specific mailbox via `POST /users/{mailbox}/sendMail`.

    Requires the `Mail.Send` application permission. That permission is
    tenant-wide by default, so deployment must also scope it to the Help Desk
    mailbox with an ApplicationAccessPolicy — without one, these credentials can
    send as any mailbox in the tenant.
    """

    def __init__(self, tenant_id: str, client_id: str, client_secret: str, *, timeout: float = 60.0) -> None:
        self.tenant_id = tenant_id.strip()
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.timeout = timeout
        self._msal_app: msal.ConfidentialClientApplication | None = None
        if not all([self.tenant_id, self.client_id, self.client_secret]):
            raise ValueError("Azure Graph credentials are incomplete")

    def _msal_application(self) -> msal.ConfidentialClientApplication:
        if self._msal_app is None:
            self._msal_app = msal.ConfidentialClientApplication(
                self.client_id,
                authority=f"https://login.microsoftonline.com/{self.tenant_id}",
                client_credential=self.client_secret,
            )
        return self._msal_app

    def _access_token(self) -> str:
        result = self._msal_application().acquire_token_for_client(scopes=GRAPH_SCOPES)
        token = result.get("access_token")
        if not token:
            error = result.get("error_description") or result.get("error") or "unknown error"
            raise RuntimeError(f"Microsoft Graph authentication failed: {error}")
        return token

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        try:
            error = response.json().get("error", {})
            message = error.get("message") or response.text
            code = error.get("code")
            return f"{code}: {message}" if code else str(message)
        except Exception:
            return response.text or f"HTTP {response.status_code}"

    def send(self, message: NotificationMessage) -> SendResult:
        token = self._access_token()
        url = f"{GRAPH_ROOT}/users/{message.from_address}/sendMail"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(url, headers=headers, json=message.to_graph_payload())
            if response.status_code >= 400:
                return SendResult(sent=False, detail=self._error_detail(response))
        return SendResult(sent=True)
