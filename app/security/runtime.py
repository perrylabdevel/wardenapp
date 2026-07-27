"""Process-wide security state: the active config and the OIDC client."""

from __future__ import annotations

import threading
from typing import Any

from app.config import load_yaml_config, project_root
from app.security.oidc import EntraOidcClient
from app.security.settings import SecurityConfig, load_security_config
from app.security.sessions import session_store

_lock = threading.Lock()
_config: SecurityConfig | None = None
_oidc_client: EntraOidcClient | None = None


def configure(config: dict[str, Any]) -> SecurityConfig:
    """Install the security configuration parsed from a loaded config.yaml."""
    global _config, _oidc_client
    security = load_security_config(config)
    with _lock:
        _config = security
        _oidc_client = None
    session_store.configure(security.auth.session)
    return security


def security_config() -> SecurityConfig:
    """The active security configuration, loading config.yaml on first use."""
    global _config
    with _lock:
        if _config is not None:
            return _config
    return configure(load_yaml_config(project_root() / "config.yaml"))


def oidc_client() -> EntraOidcClient:
    global _oidc_client
    security = security_config()
    with _lock:
        if _oidc_client is None:
            _oidc_client = EntraOidcClient(security.auth)
        return _oidc_client


def reset() -> None:
    """Drop cached state. Used by tests and after a settings change."""
    global _config, _oidc_client
    with _lock:
        _config = None
        _oidc_client = None
