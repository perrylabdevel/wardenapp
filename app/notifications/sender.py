"""Transports for the account-created notice.

Graph `sendMail` is the shipped backend: it reuses the app-only MSAL credentials
Warden already holds, so there is no relay to run and no second secret to
rotate. The `NotificationSender` protocol exists so an SMTP relay can be added
without touching the service — see the design doc's transport section.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Protocol
from urllib.parse import quote

import httpx
import msal

from app.azure.graph_client import GRAPH_ROOT, GRAPH_SCOPES
from app.azure.graph_http import GraphHttp, GraphRequestError
from app.notifications.message import NotificationMessage


@dataclass(frozen=True)
class SendResult:
    sent: bool
    detail: str = ""
    #: The request got no answer after it was sent, so the message may have
    #: been delivered. Reported as a failure, worded so nobody re-sends blind.
    uncertain: bool = False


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

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        *,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.tenant_id = tenant_id.strip()
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.timeout = timeout
        self._transport = transport
        self._sleep = sleep
        self._http: GraphHttp | None = None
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
        """Send one message. Throttling is waited out; nothing else is repeated.

        `sendMail` is not idempotent — a second POST is a second email — so a
        502/503 or a timeout is reported, never retried. A 429 is retried
        (Graph did not accept the message) honouring Retry-After, which is
        also what keeps a 250-message dispatch from tripping the circuit
        breaker on the mailbox's send rate.
        """
        if self._http is None:
            self._http = GraphHttp(
                self._access_token, timeout=self.timeout, transport=self._transport, sleep=self._sleep
            )
        url = f"{GRAPH_ROOT}/users/{quote(message.from_address.strip(), safe='@')}/sendMail"
        try:
            response = self._http.send("POST", url, json_body=message.to_graph_payload(), idempotent=False)
        except GraphRequestError as exc:
            uncertain = "may have been carried out" in str(exc)
            detail = (
                f"No answer from Microsoft Graph after sending to {message.to_address} — the message "
                f"may have been delivered. Check Sent Items in {message.from_address} before sending again."
                if uncertain
                else str(exc)
            )
            return SendResult(sent=False, detail=detail, uncertain=uncertain)
        if response.status_code >= 400:
            return SendResult(sent=False, detail=self._error_detail(response))
        return SendResult(sent=True)
