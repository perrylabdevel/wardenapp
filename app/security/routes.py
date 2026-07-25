"""Authentication endpoints and the operator/role administration API."""

from __future__ import annotations

import logging
import secrets
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.security import runtime
from app.security.identity import current_operator
from app.security.middleware import CSRF_COOKIE
from app.security.oidc import OidcError, build_pkce_pair
from app.security.permissions import (
    ALL_PERMISSIONS,
    DEFAULT_ROLE_PERMISSIONS,
    ROUTE_PERMISSIONS,
    normalize_role,
    permissions_for_roles,
)
from app.security.sessions import login_state_store, session_store

logger = logging.getLogger("argos.security")

auth_router = APIRouter(prefix="/auth", tags=["auth"])
auth_api_router = APIRouter(prefix="/api/auth", tags=["auth"])

_LOGIN_DISABLED_PAGE = """<!doctype html>
<title>Argos AD Importer</title>
<p>Entra ID sign-in is not enabled on this server. Requests run as the local
development operator. Enable <code>security.auth</code> in <code>config.yaml</code>
before allowing off-site access.</p>
<p><a href="/">Continue to Argos</a></p>
"""


def _safe_return_to(value: str) -> str:
    """Only same-site relative paths may be used as post-login destinations."""
    candidate = (value or "/").strip()
    parsed = urlparse(candidate)
    if parsed.scheme or parsed.netloc or not candidate.startswith("/") or candidate.startswith("//"):
        return "/"
    return candidate


def _set_session_cookies(response, session, security) -> None:
    cookie = security.auth.session
    response.set_cookie(
        cookie.cookie_name,
        session.session_id,
        httponly=True,
        secure=cookie.cookie_secure,
        samesite="lax",
        path="/",
    )
    # Readable by the app's own JavaScript for the double-submit CSRF header.
    # It is not a credential: it is worthless without the HTTP-only session id.
    response.set_cookie(
        CSRF_COOKIE,
        session.csrf_token,
        httponly=False,
        secure=cookie.cookie_secure,
        samesite="lax",
        path="/",
    )


def _clear_session_cookies(response, security) -> None:
    response.delete_cookie(security.auth.session.cookie_name, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


@auth_router.get("/login")
def login(request: Request, return_to: str = Query(default="/")) -> Any:
    security = runtime.security_config()
    if not security.auth.enabled:
        return HTMLResponse(_LOGIN_DISABLED_PAGE)

    verifier, challenge = build_pkce_pair()
    nonce = secrets.token_urlsafe(32)
    state = login_state_store.create(
        nonce=nonce,
        code_verifier=verifier,
        return_to=_safe_return_to(return_to),
    )
    try:
        url = runtime.oidc_client().authorization_url(
            state=state, nonce=nonce, code_challenge=challenge
        )
    except Exception as exc:
        logger.error("OIDC discovery failed: %s", exc)
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable.") from exc
    return RedirectResponse(url, status_code=302)


@auth_router.get("/callback")
def callback(
    request: Request,
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
    error_description: str = Query(default=""),
) -> Any:
    security = runtime.security_config()
    if not security.auth.enabled:
        return RedirectResponse("/", status_code=302)

    if error:
        logger.warning("OIDC provider returned error %s: %s", error, error_description)
        raise HTTPException(status_code=401, detail="Sign-in failed.")

    record = login_state_store.consume(state)
    if record is None:
        # Unknown, expired, or replayed state — never exchange the code.
        logger.warning("OIDC callback with unknown or replayed state")
        raise HTTPException(status_code=400, detail="Sign-in request expired. Try again.")
    if not code:
        raise HTTPException(status_code=400, detail="Sign-in failed.")

    client = runtime.oidc_client()
    try:
        tokens = client.exchange_code(code=code, code_verifier=record["code_verifier"])
        id_token = tokens.get("id_token", "")
        if not id_token:
            raise OidcError("Token response contained no id_token")
        identity = client.validate_id_token(id_token, nonce=record["nonce"])
    except OidcError as exc:
        logger.warning("OIDC sign-in rejected: %s", exc)
        raise HTTPException(status_code=401, detail="Sign-in failed.") from exc
    except Exception as exc:
        logger.error("OIDC sign-in error: %s", exc)
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable.") from exc

    roles = _resolve_roles(identity, security)
    if not roles:
        logger.warning(
            "Sign-in denied for %s: no Argos application role assigned",
            identity.user_principal_name,
        )
        raise HTTPException(
            status_code=403,
            detail="Your account has no Argos application role. Contact an administrator.",
        )

    session = session_store.create(
        object_id=identity.object_id,
        user_principal_name=identity.user_principal_name,
        display_name=identity.display_name,
        roles=roles,
        tenant_id=identity.tenant_id,
        # Refresh token stays server-side; nothing token-shaped reaches the browser.
        tokens={"refresh_token": tokens.get("refresh_token", "")},
    )
    logger.info(
        "Sign-in succeeded for %s (roles=%s, session=%s)",
        identity.user_principal_name,
        ",".join(roles),
        session.session_id[:8],
    )
    response = RedirectResponse(record.get("return_to") or "/", status_code=302)
    _set_session_cookies(response, session, security)
    return response


def _resolve_roles(identity, security) -> tuple[str, ...]:
    roles = {normalize_role(role) for role in identity.roles}
    for group in identity.groups:
        mapped = security.auth.group_role_map.get(group)
        if mapped:
            roles.add(normalize_role(mapped))
    return tuple(sorted(role for role in roles if role))


@auth_router.get("/logout")
@auth_router.post("/logout")
def logout(request: Request) -> Any:
    security = runtime.security_config()
    cookie_name = security.auth.session.cookie_name
    session_id = request.cookies.get(cookie_name, "")
    if session_id:
        session_store.revoke(session_id)
    target = "/"
    if security.auth.enabled:
        try:
            target = runtime.oidc_client().logout_url() or "/"
        except Exception:  # provider unreachable — local sign-out still applies
            target = "/"
    response = RedirectResponse(target, status_code=302)
    _clear_session_cookies(response, security)
    return response


@auth_api_router.get("/me")
def whoami() -> dict[str, Any]:
    operator = current_operator()
    if operator is None:  # pragma: no cover - middleware denies first
        raise HTTPException(status_code=401, detail="Authentication required.")
    security = runtime.security_config()
    return {
        "user_principal_name": operator.user_principal_name,
        "display_name": operator.display_name,
        "object_id": operator.object_id,
        "roles": list(operator.roles),
        "permissions": sorted(operator.permissions),
        "authenticated": operator.authenticated,
        "auth_enabled": security.auth.enabled,
    }


@auth_api_router.get("/roles")
def role_administration() -> dict[str, Any]:
    """Role → permission mapping and the per-route authorization matrix."""
    security = runtime.security_config()
    overrides = security.auth.role_permissions
    roles = {
        role: sorted(permissions_for_roles([role], overrides=overrides))
        for role in DEFAULT_ROLE_PERMISSIONS
    }
    for role in overrides:
        normalized = normalize_role(role) or str(role)
        roles[normalized] = sorted(permissions_for_roles([normalized], overrides=overrides))
    return {
        "roles": roles,
        "permissions": sorted(ALL_PERMISSIONS),
        "routes": [
            {"method": method, "path": path, "requires": requirement}
            for (method, path), requirement in sorted(ROUTE_PERMISSIONS.items())
        ],
        "active_sessions": session_store.active_count(),
        "auth_enabled": security.auth.enabled,
    }


@auth_api_router.post("/sessions/revoke-all")
def revoke_all_sessions() -> JSONResponse:
    """Emergency session revocation. Every operator must sign in again."""
    count = session_store.revoke_all()
    logger.warning("All sessions revoked (%s active)", count)
    return JSONResponse({"revoked": count})
