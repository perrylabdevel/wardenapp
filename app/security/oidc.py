"""Microsoft Entra ID OpenID Connect authorization-code flow.

The confidential-client code flow keeps tokens off the browser entirely: the
browser only ever sees an opaque session cookie. ID tokens are validated against
the tenant's published JWKS — issuer, audience, tenant, nonce, timestamps, and
signature are all checked before a session is created.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from app.security.settings import AuthConfig


class OidcError(RuntimeError):
    """Authentication failed. The message is for server logs, not the browser."""


@dataclass(frozen=True)
class OidcIdentity:
    object_id: str
    user_principal_name: str
    display_name: str
    tenant_id: str
    roles: tuple[str, ...]
    groups: tuple[str, ...]
    claims: dict[str, Any]


def build_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


class _JwksCache:
    """Signing keys change rarely; refetch on an unknown key id, not per login."""

    def __init__(self, ttl_seconds: int = 3600) -> None:
        self._ttl = ttl_seconds
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._lock = threading.Lock()

    def get(self, jwks_uri: str, kid: str, *, client: httpx.Client) -> Any:
        with self._lock:
            fresh = time.time() - self._fetched_at < self._ttl
            if fresh and kid in self._keys:
                return self._keys[kid]
        keys = self._fetch(jwks_uri, client=client)
        with self._lock:
            self._keys = keys
            self._fetched_at = time.time()
            key = self._keys.get(kid)
        if key is None:
            raise OidcError(f"ID token signed with unknown key id {kid!r}")
        return key

    @staticmethod
    def _fetch(jwks_uri: str, *, client: httpx.Client) -> dict[str, Any]:
        from jwt import PyJWK  # local import: only needed when auth is enabled

        response = client.get(jwks_uri)
        response.raise_for_status()
        keys = {}
        for entry in response.json().get("keys", []):
            kid = entry.get("kid")
            if kid:
                keys[kid] = PyJWK(entry).key
        return keys


class EntraOidcClient:
    def __init__(self, config: AuthConfig, *, http_client: httpx.Client | None = None) -> None:
        self._config = config
        self._client = http_client
        self._metadata: dict[str, Any] | None = None
        self._jwks = _JwksCache()
        self._lock = threading.Lock()

    # ---------- discovery ----------

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=15.0)
        return self._client

    def metadata(self) -> dict[str, Any]:
        with self._lock:
            if self._metadata is not None:
                return self._metadata
        url = f"{self._config.authority}/.well-known/openid-configuration"
        response = self._http().get(url)
        response.raise_for_status()
        payload = response.json()
        with self._lock:
            self._metadata = payload
        return payload

    # ---------- authorization request ----------

    def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        params = {
            "client_id": self._config.client_id,
            "response_type": "code",
            "redirect_uri": self._config.redirect_url,
            "response_mode": "query",
            "scope": "openid profile email offline_access",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{self.metadata()['authorization_endpoint']}?{urlencode(params)}"

    def logout_url(self, *, post_logout_redirect: str = "") -> str:
        endpoint = self.metadata().get("end_session_endpoint", "")
        if not endpoint:
            return ""
        if post_logout_redirect:
            return f"{endpoint}?{urlencode({'post_logout_redirect_uri': post_logout_redirect})}"
        return endpoint

    # ---------- code exchange ----------

    def exchange_code(self, *, code: str, code_verifier: str) -> dict[str, Any]:
        data = {
            "client_id": self._config.client_id,
            "client_secret": self._config.client_secret,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._config.redirect_url,
            "code_verifier": code_verifier,
            "scope": "openid profile email offline_access",
        }
        response = self._http().post(self.metadata()["token_endpoint"], data=data)
        if response.status_code >= 400:
            # Provider error text can contain the code and client id — log-only.
            raise OidcError(f"Token exchange failed ({response.status_code}): {response.text}")
        return response.json()

    # ---------- token validation ----------

    def validate_id_token(self, id_token: str, *, nonce: str) -> OidcIdentity:
        import jwt  # local import: only needed when auth is enabled

        try:
            header = jwt.get_unverified_header(id_token)
        except Exception as exc:  # pragma: no cover - malformed token
            raise OidcError(f"Malformed ID token: {exc}") from exc

        kid = header.get("kid")
        if not kid:
            raise OidcError("ID token header has no key id")
        if header.get("alg") not in {"RS256", "RS384", "RS512", "PS256"}:
            raise OidcError(f"Unsupported ID token algorithm {header.get('alg')!r}")

        jwks_uri = self.metadata()["jwks_uri"]
        key = self._jwks.get(jwks_uri, kid, client=self._http())

        issuers = self._config.issuers
        last_error: Exception | None = None
        claims: dict[str, Any] | None = None
        for issuer in issuers or (self.metadata().get("issuer", ""),):
            try:
                claims = jwt.decode(
                    id_token,
                    key=key,
                    algorithms=[header["alg"]],
                    audience=self._config.client_id,
                    issuer=issuer,
                    options={
                        "require": ["exp", "iat", "iss", "aud", "sub"],
                        "verify_signature": True,
                        "verify_exp": True,
                        "verify_iat": True,
                        "verify_aud": True,
                        "verify_iss": True,
                    },
                    leeway=60,
                )
                break
            except Exception as exc:  # try the next accepted issuer
                last_error = exc
        if claims is None:
            raise OidcError(f"ID token rejected: {last_error}")

        return self._identity_from_claims(claims, nonce=nonce)

    def _identity_from_claims(self, claims: dict[str, Any], *, nonce: str) -> OidcIdentity:
        if nonce and claims.get("nonce") != nonce:
            raise OidcError("ID token nonce does not match the login request")

        tenant_id = str(claims.get("tid") or "")
        allowed = self._config.allowed_tenants or ((self._config.tenant_id,) if self._config.tenant_id else ())
        if allowed and tenant_id not in allowed:
            raise OidcError(f"Tenant {tenant_id!r} is not permitted")

        if not self._config.allow_guests:
            # Entra marks external identities either by acct/idp or a #EXT# UPN.
            upn = str(claims.get("preferred_username") or claims.get("upn") or "")
            is_guest = (
                "#EXT#" in upn.upper()
                or str(claims.get("acct") or "0") == "1"
                or bool(claims.get("idp"))
            )
            if is_guest:
                raise OidcError("Guest and external identities are not permitted")

        role_claim = self._config.role_claim
        raw_roles = claims.get(role_claim) or []
        if isinstance(raw_roles, str):
            raw_roles = [raw_roles]
        raw_groups = claims.get("groups") or []
        if isinstance(raw_groups, str):
            raw_groups = [raw_groups]

        return OidcIdentity(
            object_id=str(claims.get("oid") or claims.get("sub") or ""),
            user_principal_name=str(
                claims.get("preferred_username") or claims.get("upn") or claims.get("email") or ""
            ),
            display_name=str(claims.get("name") or ""),
            tenant_id=tenant_id,
            roles=tuple(str(role) for role in raw_roles),
            groups=tuple(str(group) for group in raw_groups),
            claims=claims,
        )
