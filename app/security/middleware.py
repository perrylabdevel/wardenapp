"""Request-level security: proxy trust, authn/authz enforcement, and hardening.

One middleware owns the whole request-time security decision so there is exactly
one place to read when asking "who was this, and were they allowed?".

This is raw ASGI middleware rather than BaseHTTPMiddleware on purpose: the
endpoint and every service it calls must run inside the context where the
operator context variable is set, so audit records are attributed without
threading the request through every service signature.
"""

from __future__ import annotations

import ipaddress
import logging
from typing import Any, Callable

from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.security.events import log_security_event
from app.security.identity import (
    Operator,
    development_operator,
    new_correlation_id,
    reset_correlation_id,
    reset_operator,
    set_correlation_id,
    set_operator,
)
from app.security.permissions import (
    ANONYMOUS,
    AUTHENTICATED,
    confirmation_phrase,
    match_route_template,
    normalize_role,
    permissions_for_roles,
    route_permission,
)
from app.security.ratelimit import rate_limiter
from app.security.sessions import session_store
from app.security.settings import SecurityConfig

logger = logging.getLogger("warden.security")

CSRF_HEADER = "x-csrf-token"
CSRF_COOKIE = "warden_csrf"
CONFIRM_HEADER = "x-warden-confirm"
CORRELATION_HEADER = "x-correlation-id"

#: Where the `device` field on an audit record comes from, in order.
#:
#: It used to be `tailscale-user-login` alone, which is a Tailscale header:
#: off the tailnet it is empty forever, and every audit record silently loses
#: the column. An always-empty field is worse than no field, because it reads
#: as "we don't know" rather than "we stopped collecting it" — so the
#: proxy-neutral name comes first and nginx sets it (see
#: SETUP-GUIDE-WARDEN-MVSU-EDU.md), while the tailnet posture keeps working
#: unchanged through the fallback.
#:
#: Both are only read from a trusted peer. A client that can set its own
#: headers could otherwise write whatever it liked into the audit trail.
DEVICE_HEADERS: tuple[str, ...] = ("x-warden-device", "tailscale-user-login")

STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Responses on these paths must never be stored by a browser or proxy cache.
NO_STORE_PREFIXES = ("/api/",)


def _ip_in(value: str, allowed: tuple[str, ...]) -> bool:
    if not value:
        return False
    for entry in allowed:
        if entry == value:
            return True
        try:
            if ipaddress.ip_address(value) in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False




class SecurityMiddleware:
    def __init__(self, app: ASGIApp, *, config_provider: Callable[[], SecurityConfig]) -> None:
        self.app = app
        self._config_provider = config_provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        security = self._config_provider()
        correlation_id = new_correlation_id()
        correlation_token = set_correlation_id(correlation_id)
        operator_token = set_operator(None)
        try:
            await self._handle(scope, receive, send, security, correlation_id)
        finally:
            reset_operator(operator_token)
            reset_correlation_id(correlation_token)

    # ------------------------------------------------------------------
    # request pipeline
    # ------------------------------------------------------------------

    async def _handle(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        security: SecurityConfig,
        correlation_id: str,
    ) -> None:
        request = Request(scope, receive)
        status_holder: dict[str, int] = {}
        wrapped_send = self._instrument_send(request, send, security, correlation_id, status_holder)

        async def respond(response: Response) -> None:
            await response(scope, receive, wrapped_send)

        client = scope.get("client")
        peer_ip = client[0] if client else ""
        trusted_peer = _ip_in(peer_ip, security.web.trusted_proxies)
        client_ip = self._effective_client_ip(request, security, peer_ip, trusted_peer)
        self._apply_forwarded_scheme(scope, request, security, trusted_peer)
        scope.setdefault("state", {})
        request.state.client_ip = client_ip
        request.state.correlation_id = correlation_id

        host_error = self._check_trusted_host(request, security)
        if host_error is not None:
            await respond(host_error)
            return

        size_error = self._check_body_size(request, security)
        if size_error is not None:
            await respond(size_error)
            return

        method = "GET" if request.method == "HEAD" else request.method
        path_template = match_route_template(request.url.path)

        operator, session = self._resolve_operator(request, security, client_ip, trusted_peer)
        set_operator(operator)
        request.state.operator = operator

        if path_template is None:
            # Default deny: a path with no authorization classification never
            # reaches a handler. Answering 404 also avoids confirming to an
            # unauthenticated caller which endpoints exist.
            log_security_event(
                "route.unclassified",
                operator=operator,
                method=method,
                path=request.url.path,
                outcome="denied",
                source_ip=client_ip,
            )
            await respond(self._deny(404, "Not Found"))
            return

        classification = route_permission(method, path_template)
        if classification is None:
            # The path is classified but not for this method.
            await respond(self._deny(405, "Method Not Allowed"))
            return

        if classification == ANONYMOUS:
            limited = self._check_login_rate_limit(security, path_template, client_ip)
            if limited is not None:
                await respond(limited)
                return
            await self.app(scope, receive, wrapped_send)
            return

        if operator is None:
            log_security_event(
                "auth.required",
                operator=None,
                method=method,
                path=path_template,
                outcome="denied",
                source_ip=client_ip,
            )
            await respond(self._unauthenticated(request))
            return

        if classification != AUTHENTICATED and not operator.has(classification):
            log_security_event(
                "authz.denied",
                operator=operator,
                method=method,
                path=path_template,
                outcome="denied",
                detail=f"missing permission {classification}",
                source_ip=client_ip,
                required_permission=classification,
            )
            await respond(self._deny(403, f"Requires the {classification} permission."))
            return

        csrf_error = self._check_csrf(request, security, session, method)
        if csrf_error is not None:
            log_security_event(
                "csrf.rejected",
                operator=operator,
                method=method,
                path=path_template,
                outcome="denied",
                source_ip=client_ip,
            )
            await respond(csrf_error)
            return

        confirm_error = self._check_confirmation(request, method, path_template)
        if confirm_error is not None:
            log_security_event(
                "confirmation.missing",
                operator=operator,
                method=method,
                path=path_template,
                outcome="denied",
                source_ip=client_ip,
            )
            await respond(confirm_error)
            return

        rate_error = self._check_destructive_rate_limit(security, method, path_template, operator)
        if rate_error is not None:
            log_security_event(
                "ratelimit.destructive",
                operator=operator,
                method=method,
                path=path_template,
                outcome="denied",
                source_ip=client_ip,
            )
            await respond(rate_error)
            return

        await self.app(scope, receive, wrapped_send)

        status_code = status_holder.get("status", 0)
        # High-impact routes are always recorded; everything else only on failure.
        if confirmation_phrase(method, path_template) is not None or status_code >= 400:
            log_security_event(
                "request.completed",
                operator=operator,
                method=method,
                path=path_template,
                outcome="allowed" if status_code < 400 else "failed",
                source_ip=client_ip,
                status_code=status_code,
                required_permission=classification,
            )

    # ------------------------------------------------------------------
    # response headers
    # ------------------------------------------------------------------

    def _instrument_send(
        self,
        request: Request,
        send: Send,
        security: SecurityConfig,
        correlation_id: str,
        status_holder: dict[str, int],
    ) -> Send:
        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                headers = MutableHeaders(scope=message)
                headers.setdefault(CORRELATION_HEADER, correlation_id)
                self._apply_security_headers(request, headers, security)
            await send(message)

        return wrapped

    @staticmethod
    def _apply_security_headers(
        request: Request, headers: MutableHeaders, security: SecurityConfig
    ) -> None:
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        headers.setdefault("Content-Security-Policy", security.web.csp)
        headers.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
        if security.web.hsts and request.url.scheme == "https":
            headers.setdefault(
                "Strict-Transport-Security",
                f"max-age={security.web.hsts_max_age}; includeSubDomains",
            )
        if "attachment" in headers.get("content-disposition", ""):
            headers["Cache-Control"] = "no-store"
        elif request.url.path.startswith(NO_STORE_PREFIXES):
            # Routes that set their own policy (the ETag-revalidated job list)
            # keep it; everything else defaults to no-store.
            headers.setdefault("Cache-Control", "no-store")

    # ------------------------------------------------------------------
    # proxy handling
    # ------------------------------------------------------------------

    @staticmethod
    def _effective_client_ip(
        request: Request, security: SecurityConfig, peer_ip: str, trusted_peer: bool
    ) -> str:
        """Honor X-Forwarded-For only from a trusted local proxy path.

        A forwarded header arriving straight from an untrusted peer is a spoof
        attempt and is ignored — attribution falls back to the socket address.
        """
        if not (security.web.trust_forwarded_headers and trusted_peer):
            return peer_ip
        forwarded = request.headers.get("x-forwarded-for", "")
        if not forwarded:
            return peer_ip
        # Left-most entry is the original client as recorded by our own proxy.
        return forwarded.split(",")[0].strip() or peer_ip

    @staticmethod
    def _apply_forwarded_scheme(
        scope: Scope, request: Request, security: SecurityConfig, trusted_peer: bool
    ) -> None:
        if not (security.web.trust_forwarded_headers and trusted_peer):
            return
        proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        if proto in {"http", "https"}:
            scope["scheme"] = proto

    def _check_trusted_host(self, request: Request, security: SecurityConfig) -> Response | None:
        allowed = security.web.trusted_hosts
        if not allowed or "*" in allowed:
            return None
        host = request.headers.get("host", "").split(":")[0].lower()
        if host in {entry.lower() for entry in allowed}:
            return None
        logger.warning("Rejected request with untrusted Host header %r", host)
        return JSONResponse({"detail": "Invalid host header."}, status_code=400)

    @staticmethod
    def _check_body_size(request: Request, security: SecurityConfig) -> Response | None:
        limit = security.web.max_body_bytes
        if limit <= 0:
            return None
        raw_length = request.headers.get("content-length")
        if raw_length is None:
            return None
        try:
            length = int(raw_length)
        except ValueError:
            return JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)
        if length > limit:
            return JSONResponse(
                {"detail": f"Request body exceeds the {limit} byte limit."},
                status_code=413,
            )
        return None

    # ------------------------------------------------------------------
    # identity
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_operator(
        request: Request, security: SecurityConfig, client_ip: str, trusted_peer: bool
    ) -> tuple[Operator | None, Any]:
        if not security.auth.enabled:
            return development_operator(security.auth.dev_role), None

        cookie = request.cookies.get(security.auth.session.cookie_name, "")
        session = session_store.get(cookie)
        if session is None:
            return None, None

        roles = tuple(role for role in (normalize_role(r) for r in session.roles) if role)
        permissions = permissions_for_roles(roles, overrides=security.auth.role_permissions)
        operator = Operator(
            object_id=session.object_id,
            user_principal_name=session.user_principal_name,
            display_name=session.display_name,
            roles=roles,
            permissions=permissions,
            session_id=session.session_id,
            source_ip=client_ip,
            device=SecurityMiddleware._device_identity(request, trusted_peer),
            authenticated=True,
        )
        return operator, session

    @staticmethod
    def _device_identity(request: Request, trusted_peer: bool) -> str:
        """Which machine the operator is on, as the proxy in front reports it.

        Only ever read from a trusted peer: an arbitrary client setting its own
        header would be writing directly into the audit trail.
        """
        if not trusted_peer:
            return ""
        for header in DEVICE_HEADERS:
            value = request.headers.get(header, "").strip()
            if value:
                return value
        return ""

    # ------------------------------------------------------------------
    # request guards
    # ------------------------------------------------------------------

    def _check_csrf(
        self, request: Request, security: SecurityConfig, session, method: str
    ) -> Response | None:
        if not security.web.csrf_enabled or session is None:
            return None
        if method not in STATE_CHANGING_METHODS:
            return None
        supplied = request.headers.get(CSRF_HEADER, "")
        if supplied and supplied == session.csrf_token:
            return None
        logger.warning(
            "CSRF check failed for %s %s (session=%s)",
            method,
            request.url.path,
            session.session_id[:8],
        )
        return self._deny(403, "Missing or invalid CSRF token.")

    def _check_confirmation(self, request: Request, method: str, path_template: str) -> Response | None:
        expected = confirmation_phrase(method, path_template)
        if expected is None:
            return None
        supplied = request.headers.get(CONFIRM_HEADER, "").strip().upper()
        if supplied == expected:
            return None
        return self._deny(
            428,
            f"This action is destructive and requires typed confirmation ({expected}).",
        )

    @staticmethod
    def _check_login_rate_limit(
        security: SecurityConfig, path_template: str, client_ip: str
    ) -> Response | None:
        if not path_template.startswith("/auth/"):
            return None
        allowed, retry_after = rate_limiter.check(
            f"login:{client_ip}", security.web.login_rate_limit
        )
        if allowed:
            return None
        return JSONResponse(
            {"detail": "Too many login attempts. Try again shortly."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    @staticmethod
    def _check_destructive_rate_limit(
        security: SecurityConfig, method: str, path_template: str, operator: Operator
    ) -> Response | None:
        if confirmation_phrase(method, path_template) is None:
            return None
        allowed, retry_after = rate_limiter.check(
            f"destructive:{operator.object_id}", security.web.destructive_rate_limit
        )
        if allowed:
            return None
        return JSONResponse(
            {"detail": "Too many high-impact operations. Slow down and retry."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    # ------------------------------------------------------------------
    # responses
    # ------------------------------------------------------------------

    @staticmethod
    def _unauthenticated(request: Request) -> Response:
        wants_html = "text/html" in request.headers.get("accept", "")
        if wants_html and request.method in {"GET", "HEAD"}:
            target = request.url.path
            if request.url.query:
                target = f"{target}?{request.url.query}"
            return RedirectResponse(f"/auth/login?return_to={target}", status_code=302)
        return JSONResponse({"detail": "Authentication required."}, status_code=401)

    @staticmethod
    def _deny(status_code: int, message: str) -> Response:
        # Client-facing errors stay generic; specifics are in the server log.
        return JSONResponse({"detail": message}, status_code=status_code)
