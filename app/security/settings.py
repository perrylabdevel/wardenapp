"""Security configuration: parsing, defaults, and startup validation."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from typing import Any

from app.security.permissions import ROLE_ADMIN, normalize_role, permissions_for_roles

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

# Tailwind is vendored, so no external origin appears here at all, and after the
# theme bootstrap moved into boot.js no script loosener either. style-src keeps
# 'unsafe-inline' for the style attributes the UI sets from JS.
DEFAULT_CSP = (
    "default-src 'self'; "
    # Tailwind is vendored (app/static/vendor/tailwind.css), so the CDN origin and
    # the 'unsafe-eval' its runtime compiler needed are both gone. The theme
    # bootstrap is now part of the generated boot.js rather than an inline block,
    # so 'unsafe-inline' is gone as well: index.html carries no inline script.
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


class SecurityConfigError(ValueError):
    """Raised when the security configuration is unsafe or incomplete."""


@dataclass(frozen=True)
class SessionConfig:
    cookie_name: str = "warden_session"
    cookie_secure: bool = True
    idle_minutes: int = 30
    absolute_hours: int = 8


@dataclass(frozen=True)
class AuthConfig:
    enabled: bool = False
    tenant_id: str = ""
    client_id: str = ""
    client_secret: str = ""
    redirect_url: str = ""
    allowed_tenants: tuple[str, ...] = ()
    allow_guests: bool = False
    role_claim: str = "roles"
    group_role_map: dict[str, str] = field(default_factory=dict)
    role_permissions: dict[str, Any] = field(default_factory=dict)
    session: SessionConfig = field(default_factory=SessionConfig)
    #: Role assumed for the local operator while auth is disabled.
    dev_role: str = ROLE_ADMIN

    @property
    def authority(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"

    @property
    def issuers(self) -> tuple[str, ...]:
        tenants = self.allowed_tenants or ((self.tenant_id,) if self.tenant_id else ())
        return tuple(f"https://login.microsoftonline.com/{tid}/v2.0" for tid in tenants)


@dataclass(frozen=True)
class RateLimitRule:
    limit: int
    window_seconds: int


@dataclass(frozen=True)
class WebConfig:
    trusted_hosts: tuple[str, ...] = ("*",)
    trusted_proxies: tuple[str, ...] = ("127.0.0.1", "::1")
    trust_forwarded_headers: bool = True
    max_body_bytes: int = 100 * 1024 * 1024
    hsts: bool = True
    hsts_max_age: int = 31536000
    csp: str = DEFAULT_CSP
    csrf_enabled: bool = True
    login_rate_limit: RateLimitRule = field(
        default_factory=lambda: RateLimitRule(limit=10, window_seconds=300)
    )
    destructive_rate_limit: RateLimitRule = field(
        default_factory=lambda: RateLimitRule(limit=30, window_seconds=60)
    )


@dataclass(frozen=True)
class BindingConfig:
    allow_non_loopback: bool = False
    acknowledge_insecure_binding: bool = False


@dataclass(frozen=True)
class SecurityConfig:
    auth: AuthConfig = field(default_factory=AuthConfig)
    web: WebConfig = field(default_factory=WebConfig)
    binding: BindingConfig = field(default_factory=BindingConfig)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    return tuple(str(item).strip() for item in value if str(item).strip())


def _rate_rule(raw: Any, default: RateLimitRule) -> RateLimitRule:
    if not isinstance(raw, dict):
        return default
    return RateLimitRule(
        limit=int(raw.get("limit", default.limit)),
        window_seconds=int(raw.get("window_seconds", default.window_seconds)),
    )


def _secret_from_env(raw: dict[str, Any], key: str, env_key_field: str) -> str:
    """Read a secret from the environment. Secrets never live in config.yaml."""
    direct = str(raw.get(key) or "").strip()
    if direct:
        # Tolerated for local experimentation, but call it out loudly.
        return direct
    env_name = str(raw.get(env_key_field) or "").strip()
    if env_name:
        return os.environ.get(env_name, "").strip()
    return ""


def load_security_config(config: dict[str, Any]) -> SecurityConfig:
    raw = (config.get("security") or {}) if isinstance(config, dict) else {}

    auth_raw = raw.get("auth") or {}
    session_raw = auth_raw.get("session") or {}
    session = SessionConfig(
        cookie_name=str(session_raw.get("cookie_name") or "warden_session"),
        cookie_secure=_as_bool(session_raw.get("cookie_secure"), True),
        idle_minutes=int(session_raw.get("idle_minutes", 30)),
        absolute_hours=int(session_raw.get("absolute_hours", 8)),
    )

    tenant_id = str(auth_raw.get("tenant_id") or os.environ.get("AZURE_TENANT_ID", "")).strip()
    # ARGOS_* are the pre-rename variable names, read as a fallback so a host that
    # already has the machine-scoped secret set keeps signing in after an upgrade.
    client_id = str(
        auth_raw.get("client_id")
        or os.environ.get("WARDEN_OIDC_CLIENT_ID", "")
        or os.environ.get("ARGOS_OIDC_CLIENT_ID", "")
    ).strip()
    client_secret = _secret_from_env(auth_raw, "client_secret", "client_secret_env")
    if not client_secret:
        client_secret = (
            os.environ.get("WARDEN_OIDC_CLIENT_SECRET", "").strip()
            or os.environ.get("ARGOS_OIDC_CLIENT_SECRET", "").strip()
        )

    auth = AuthConfig(
        enabled=_as_bool(auth_raw.get("enabled"), False),
        tenant_id=tenant_id,
        client_id=client_id,
        client_secret=client_secret,
        redirect_url=str(auth_raw.get("redirect_url") or "").strip(),
        allowed_tenants=_as_tuple(auth_raw.get("allowed_tenants")) or ((tenant_id,) if tenant_id else ()),
        allow_guests=_as_bool(auth_raw.get("allow_guests"), False),
        role_claim=str(auth_raw.get("role_claim") or "roles"),
        group_role_map={
            str(key): str(value) for key, value in (auth_raw.get("group_role_map") or {}).items()
        },
        role_permissions=dict(auth_raw.get("role_permissions") or {}),
        session=session,
        dev_role=normalize_role(str(auth_raw.get("dev_role") or "")) or ROLE_ADMIN,
    )

    web_raw = raw.get("web") or {}
    rate_raw = web_raw.get("rate_limits") or {}
    web = WebConfig(
        trusted_hosts=_as_tuple(web_raw.get("trusted_hosts")) or ("*",),
        trusted_proxies=_as_tuple(web_raw.get("trusted_proxies")) or ("127.0.0.1", "::1"),
        trust_forwarded_headers=_as_bool(web_raw.get("trust_forwarded_headers"), True),
        max_body_bytes=int(web_raw.get("max_body_bytes", 100 * 1024 * 1024)),
        hsts=_as_bool(web_raw.get("hsts"), True),
        hsts_max_age=int(web_raw.get("hsts_max_age", 31536000)),
        csp=str(web_raw.get("csp") or DEFAULT_CSP),
        csrf_enabled=_as_bool(web_raw.get("csrf_enabled"), True),
        login_rate_limit=_rate_rule(rate_raw.get("login"), RateLimitRule(10, 300)),
        destructive_rate_limit=_rate_rule(rate_raw.get("destructive"), RateLimitRule(30, 60)),
    )

    binding_raw = raw.get("binding") or {}
    binding = BindingConfig(
        allow_non_loopback=_as_bool(binding_raw.get("allow_non_loopback"), False),
        acknowledge_insecure_binding=_as_bool(
            binding_raw.get("acknowledge_insecure_binding"), False
        ),
    )

    # Fail fast on a role override naming a permission that does not exist.
    permissions_for_roles([], overrides=auth.role_permissions)

    return SecurityConfig(auth=auth, web=web, binding=binding)


def is_loopback_host(host: str) -> bool:
    host = str(host or "").strip()
    if host.lower() in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_server_binding(config: dict[str, Any]) -> list[str]:
    """Reject unsafe production binding unless it is explicitly acknowledged.

    Returns a list of warnings. Raises SecurityConfigError when the listener is
    exposed beyond loopback without a documented, acknowledged exception.
    """
    security = load_security_config(config)
    server = config.get("server", {}) or {}
    host = str(server.get("host", "127.0.0.1"))
    warnings: list[str] = []

    if is_loopback_host(host):
        return warnings

    if not security.binding.allow_non_loopback:
        raise SecurityConfigError(
            f"server.host is {host!r}, which exposes the backend beyond loopback.\n"
            "That is correct when a reverse proxy on another machine publishes this "
            "app, and wrong when TLS terminates here (Tailscale Serve), where "
            "127.0.0.1 is the right value. Either set server.host: 127.0.0.1, or "
            "declare the exposure deliberately with "
            "security.binding.allow_non_loopback: true and "
            "security.binding.acknowledge_insecure_binding: true in config.yaml — "
            "and scope the port to the proxy with a host firewall rule."
        )

    if not security.binding.acknowledge_insecure_binding:
        raise SecurityConfigError(
            f"server.host is {host!r} and security.binding.allow_non_loopback is true, "
            "but security.binding.acknowledge_insecure_binding is not set. "
            "Acknowledge the exposure explicitly before starting."
        )

    warnings.append(
        f"server.host is {host!r}: the backend is reachable beyond loopback. "
        "Nothing in this file contains that — ensure a host firewall restricts "
        "TCP access on this port to the reverse proxy's address alone, and "
        "confirm it by curling the port from a third machine and getting nothing."
    )
    if not security.auth.enabled:
        warnings.append(
            "security.auth.enabled is false while binding beyond loopback — "
            "anyone who can reach the port has full administrative access."
        )
    return warnings


def validate_proxy_trust(config: dict[str, Any], security: SecurityConfig) -> list[str]:
    """Warn when the app is behind a proxy it has not been told about.

    ``trusted_proxies`` defaults to loopback, which is right under Tailscale
    Serve: it terminates TLS on the same host and reaches the backend over
    127.0.0.1. It is wrong the moment nginx runs on a different machine — the
    peer address becomes the proxy's LAN address, the peer is not trusted, and
    three things change without any error being raised:

    * ``X-Forwarded-For`` is ignored, so every operator's requests are
      attributed to the proxy's IP. The login rate limit is keyed on client IP,
      so several pilot users signing in at once share one bucket and lock each
      other out — an app bug from the outside, and an afternoon to diagnose.
    * ``X-Forwarded-Proto`` is ignored, so the scheme stays http and the HSTS
      header is never sent even though the browser is on HTTPS.
    * Security events and audit records carry the proxy's address instead of the
      operator's, which is the field most worth having when reviewing a pilot.

    The signature of the mistake is narrow enough to name: forwarded headers
    trusted, no usable non-loopback proxy declared, and the listener bound off
    loopback — meaning something in front is reaching it over the network.

    "Usable" is doing real work in that sentence. ``trusted_proxies`` is matched
    against the peer's **socket address**, so an entry that is not an IP address
    or a CIDR network can never match anything — a hostname does not resolve here
    and a URL is not even the right kind of value. Such an entry is not merely
    useless: before this checked for it, it satisfied the "something
    non-loopback is declared" test and silenced this warning, so a typo in the
    field bought exactly the misconfiguration the warning exists to report.
    """
    if not security.web.trust_forwarded_headers:
        return []

    warnings: list[str] = []
    unusable = [
        entry for entry in security.web.trusted_proxies if not _is_usable_proxy_entry(entry)
    ]
    if unusable:
        warnings.append(
            "security.web.trusted_proxies contains entries that are not IP "
            f"addresses or CIDR networks and can never match a client: "
            f"{', '.join(repr(entry) for entry in unusable)}. This field is compared "
            "against the connecting peer's socket address — a hostname is not "
            "resolved and a URL is not an address. Use the proxy host's IP "
            "(for example 10.1.2.9, or 10.1.2.0/24)."
        )

    usable_non_loopback = [
        entry
        for entry in security.web.trusted_proxies
        if _is_usable_proxy_entry(entry) and not is_loopback_host(entry)
    ]
    if usable_non_loopback:
        return warnings

    server = (config.get("server") or {}) if isinstance(config, dict) else {}
    host = str(server.get("host", "127.0.0.1"))
    if is_loopback_host(host):
        return warnings

    warnings.append(
        f"server.host is {host!r} but security.web.trusted_proxies declares no "
        f"usable non-loopback address ({', '.join(security.web.trusted_proxies)}). "
        "If a reverse proxy on another machine is publishing this app, add its IP: "
        "until then X-Forwarded-For is ignored, so every operator shares one login "
        "rate-limit bucket keyed on the proxy's IP and audit records are "
        "attributed to the proxy rather than the person."
    )
    return warnings


def _is_usable_proxy_entry(entry: str) -> bool:
    """Whether an entry can ever match a peer address.

    ``_ip_in`` compares the peer's socket address to each entry literally and
    then as a network. Anything that is neither an address nor a network falls
    through both and is dead weight in the list.
    """
    text = str(entry or "").strip()
    if not text:
        return False
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        pass
    try:
        ipaddress.ip_network(text, strict=False)
        return True
    except ValueError:
        return False


def validate_auth_config(security: SecurityConfig) -> list[str]:
    """Validate the OIDC configuration. Returns warnings; raises on hard errors."""
    warnings: list[str] = []
    auth = security.auth
    if not auth.enabled:
        return [
            "security.auth.enabled is false — every request runs as a local "
            f"development operator with the {auth.dev_role} role. Do not run "
            "off-site access this way."
        ]

    missing = [
        name
        for name, value in (
            ("tenant_id", auth.tenant_id),
            ("client_id", auth.client_id),
            ("client_secret", auth.client_secret),
            ("redirect_url", auth.redirect_url),
        )
        if not value
    ]
    if missing:
        raise SecurityConfigError(
            "security.auth is enabled but incomplete. Missing: " + ", ".join(missing)
        )

    if not auth.redirect_url.lower().startswith("https://"):
        if not is_loopback_host(auth.redirect_url.split("//")[-1].split(":")[0].split("/")[0]):
            raise SecurityConfigError(
                "security.auth.redirect_url must be HTTPS — the published URL "
                "operators reach, whether that is the Tailscale Serve name or the "
                "public name in front of nginx."
            )
        warnings.append("security.auth.redirect_url is not HTTPS — acceptable only for local testing.")

    if security.web.trusted_hosts == ("*",):
        warnings.append(
            "security.web.trusted_hosts is '*' — set it to the published hostname "
            "so Host-header attacks cannot forge login redirects."
        )

    # The two are welded together: the redirect URI Entra sends the browser back
    # to and the Host header the app will accept it on. A cutover that changes
    # one and not the other fails at the callback, after sign-in has apparently
    # succeeded, which is the confusing end of the failure.
    host = auth.redirect_url.split("//")[-1].split("/")[0].split(":")[0].lower()
    hosts = {entry.lower() for entry in security.web.trusted_hosts}
    if host and hosts and "*" not in hosts and host not in hosts:
        warnings.append(
            f"security.auth.redirect_url points at {host!r}, which is not in "
            "security.web.trusted_hosts — the OIDC callback will be rejected with "
            "'Invalid host header'. These two change together at cutover."
        )
    return warnings
