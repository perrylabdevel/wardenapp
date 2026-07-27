"""The authenticated operator and the request-scoped attribution context.

Services build audit jobs deep in the call stack and have no access to the
request. A context variable carries operator identity down to them so every job
is attributed without threading a parameter through every service signature.
"""

from __future__ import annotations

import contextvars
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.security.permissions import ROLE_ADMIN, ALL_PERMISSIONS


@dataclass(frozen=True)
class Operator:
    """An authenticated human operator (or the local development stand-in)."""

    object_id: str
    user_principal_name: str
    display_name: str = ""
    roles: tuple[str, ...] = ()
    permissions: frozenset[str] = field(default_factory=frozenset)
    session_id: str = ""
    source_ip: str = ""
    device: str = ""
    authenticated: bool = True

    def has(self, permission: str) -> bool:
        return permission in self.permissions

    def attribution(self) -> dict[str, Any]:
        """The identity fields recorded with every security-sensitive action."""
        return {
            "object_id": self.object_id,
            "user_principal_name": self.user_principal_name,
            "display_name": self.display_name,
            "roles": list(self.roles),
            "permissions": sorted(self.permissions),
            "session_id": self.session_id,
            "source_ip": self.source_ip,
            "device": self.device,
            "authenticated": self.authenticated,
        }


def development_operator(role: str = ROLE_ADMIN) -> Operator:
    """Stand-in operator used only while security.auth.enabled is false."""
    return Operator(
        object_id="local-development",
        user_principal_name="local-development",
        display_name="Local development operator",
        roles=(role,),
        permissions=ALL_PERMISSIONS,
        session_id="local",
        authenticated=False,
    )


_current_operator: contextvars.ContextVar[Operator | None] = contextvars.ContextVar(
    "warden_current_operator", default=None
)
_current_correlation_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "warden_correlation_id", default=""
)


def set_operator(operator: Operator | None) -> contextvars.Token:
    return _current_operator.set(operator)


def reset_operator(token: contextvars.Token) -> None:
    _current_operator.reset(token)


def current_operator() -> Operator | None:
    return _current_operator.get()


def set_correlation_id(value: str) -> contextvars.Token:
    return _current_correlation_id.set(value)


def reset_correlation_id(token: contextvars.Token) -> None:
    _current_correlation_id.reset(token)


def current_correlation_id() -> str:
    return _current_correlation_id.get()


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def attribution_snapshot() -> dict[str, Any]:
    """Operator + correlation attribution for the in-flight request, if any."""
    operator = current_operator()
    snapshot: dict[str, Any] = {"correlation_id": current_correlation_id()}
    if operator is not None:
        snapshot["operator"] = operator.attribution()
    return snapshot
