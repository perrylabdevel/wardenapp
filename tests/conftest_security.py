"""Shared helpers for the security test suites."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.config import load_yaml_config, project_root
from app.main import app
from app.security import runtime
from app.security.middleware import CSRF_COOKIE
from app.security.ratelimit import rate_limiter
from app.security.sessions import session_store

AUTH_CONFIG: dict[str, Any] = {
    "enabled": True,
    "tenant_id": "tenant-1",
    "client_id": "client-1",
    "client_secret": "secret-1",
    "redirect_url": "https://warden.example.ts.net/auth/callback",
}


def base_config(**security_overrides: Any) -> dict[str, Any]:
    config = load_yaml_config(project_root() / "config.yaml")
    config["security"] = {
        "binding": {"allow_non_loopback": False},
        "auth": dict(AUTH_CONFIG),
        "web": {"trusted_proxies": ["127.0.0.1", "::1"]},
    }
    for key, value in security_overrides.items():
        config["security"].setdefault(key, {})
        config["security"][key].update(value)
    return config


def configure_auth(**security_overrides: Any):
    """Enable Entra sign-in for the process and reset per-process state."""
    session_store.revoke_all()
    rate_limiter.reset()
    return runtime.configure(base_config(**security_overrides))


def disable_auth():
    """Run as the local development operator.

    Sets `enabled: false` explicitly rather than inheriting it: config.yaml is a
    real install's file now and ships with sign-in *on*, so trusting it here
    silently turned this helper into a no-op.
    """
    session_store.revoke_all()
    rate_limiter.reset()
    config = load_yaml_config(project_root() / "config.yaml")
    config.setdefault("security", {}).setdefault("auth", {})["enabled"] = False
    return runtime.configure(config)


def sign_in(client: TestClient, *roles: str) -> str:
    """Attach a signed-in session with the given roles to the client."""
    security = runtime.security_config()
    session = session_store.create(
        object_id="operator-oid",
        user_principal_name="operator@mvsu.edu",
        display_name="Test Operator",
        roles=tuple(roles),
        tenant_id="tenant-1",
    )
    client.cookies.set(security.auth.session.cookie_name, session.session_id)
    client.cookies.set(CSRF_COOKIE, session.csrf_token)
    return session.csrf_token
