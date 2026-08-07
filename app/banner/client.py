from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class BannerEmailApiConfig:
    endpoint_url: str
    token_url: str
    client_id: str
    client_secret: str
    email_type_code: str
    timeout_seconds: float = 30.0
    verify_tls: bool = True


class BannerEmailApiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_body: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


class BannerEmailApiClient:
    """Small ORDS client using the OAuth 2.0 client-credentials flow."""

    def __init__(
        self,
        config: BannerEmailApiConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.transport = transport
        self._token = ""
        self._token_expires_at = 0.0

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.config.timeout_seconds,
            verify=self.config.verify_tls,
            transport=self.transport,
        )

    @staticmethod
    def _response_detail(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return response.text.strip()
        if isinstance(payload, dict):
            for key in ("detail", "message", "error_description", "error"):
                value = payload.get(key)
                if value:
                    return str(value)
        return str(payload)

    def _access_token(self) -> str:
        now = time.monotonic()
        if self._token and now < self._token_expires_at:
            return self._token

        try:
            with self._client() as client:
                response = client.post(
                    self.config.token_url,
                    data={"grant_type": "client_credentials"},
                    auth=(self.config.client_id, self.config.client_secret),
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise BannerEmailApiError(f"Could not obtain Banner API token: {exc}") from exc

        if response.status_code >= 400:
            detail = self._response_detail(response)
            raise BannerEmailApiError(
                f"Banner API token request failed ({response.status_code}): {detail}",
                status_code=response.status_code,
                response_body=response.text,
            )

        try:
            payload = response.json()
            token = str(payload["access_token"]).strip()
            if not token:
                raise ValueError("empty access token")
            expires_in = max(60, int(payload.get("expires_in", 3600)))
        except (ValueError, KeyError, TypeError) as exc:
            raise BannerEmailApiError("Banner token response did not contain a valid access_token.") from exc

        self._token = token
        self._token_expires_at = now + max(30, expires_in - 60)
        return token

    def update_student_email(
        self,
        *,
        student_id: str,
        email_address: str,
        dry_run: bool,
        requested_by: str,
        request_id: str,
    ) -> dict[str, Any]:
        payload = {
            "student_id": student_id,
            "email_address": email_address,
            "email_type": self.config.email_type_code,
            "dry_run": dry_run,
            "requested_by": requested_by,
            "request_id": request_id,
            "source": "argos-ad-importer",
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._access_token()}",
            "Idempotency-Key": request_id,
        }

        try:
            with self._client() as client:
                response = client.post(self.config.endpoint_url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise BannerEmailApiError(f"Banner email API request failed: {exc}") from exc

        if response.status_code >= 400:
            detail = self._response_detail(response)
            raise BannerEmailApiError(
                f"Banner email API returned {response.status_code}: {detail}",
                status_code=response.status_code,
                response_body=response.text,
            )

        try:
            result = response.json()
        except ValueError as exc:
            raise BannerEmailApiError("Banner email API returned invalid JSON.") from exc
        if not isinstance(result, dict):
            raise BannerEmailApiError("Banner email API returned a non-object JSON response.")
        return result
