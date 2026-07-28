"""Server-side sessions.

The cookie carries an opaque identifier only. Tokens, claims, and role grants
stay in the server process and are never exposed to browser JavaScript.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.security.settings import SessionConfig


@dataclass
class Session:
    session_id: str
    created_at: float
    last_seen_at: float
    object_id: str
    user_principal_name: str
    display_name: str = ""
    roles: tuple[str, ...] = ()
    tenant_id: str = ""
    csrf_token: str = ""
    #: Server-side only. Never serialized to the client.
    tokens: dict[str, Any] = field(default_factory=dict)


class SessionStore:
    """In-memory session store.

    Warden runs as a single Windows service process, so process memory is the
    correct scope: a service restart deliberately invalidates every session.
    """

    def __init__(self, config: SessionConfig | None = None) -> None:
        self._config = config or SessionConfig()
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def configure(self, config: SessionConfig) -> None:
        self._config = config

    @property
    def config(self) -> SessionConfig:
        return self._config

    def create(
        self,
        *,
        object_id: str,
        user_principal_name: str,
        display_name: str = "",
        roles: tuple[str, ...] = (),
        tenant_id: str = "",
        tokens: dict[str, Any] | None = None,
    ) -> Session:
        now = time.time()
        session = Session(
            session_id=secrets.token_urlsafe(32),
            created_at=now,
            last_seen_at=now,
            object_id=object_id,
            user_principal_name=user_principal_name,
            display_name=display_name,
            roles=tuple(roles),
            tenant_id=tenant_id,
            csrf_token=secrets.token_urlsafe(32),
            tokens=dict(tokens or {}),
        )
        with self._lock:
            self._sessions[session.session_id] = session
        return session

    def get(self, session_id: str, *, touch: bool = True) -> Session | None:
        """Return a live session, expiring it on idle or absolute timeout."""
        if not session_id:
            return None
        now = time.time()
        idle_limit = max(self._config.idle_minutes, 0) * 60
        absolute_limit = max(self._config.absolute_hours, 0) * 3600
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if idle_limit and now - session.last_seen_at > idle_limit:
                self._sessions.pop(session_id, None)
                return None
            if absolute_limit and now - session.created_at > absolute_limit:
                self._sessions.pop(session_id, None)
                return None
            if touch:
                session.last_seen_at = now
            return session

    def revoke(self, session_id: str) -> bool:
        with self._lock:
            return self._sessions.pop(session_id, None) is not None

    def revoke_all(self) -> int:
        with self._lock:
            count = len(self._sessions)
            self._sessions.clear()
            return count

    def purge_expired(self) -> int:
        now = time.time()
        idle_limit = max(self._config.idle_minutes, 0) * 60
        absolute_limit = max(self._config.absolute_hours, 0) * 3600
        removed = 0
        with self._lock:
            for session_id, session in list(self._sessions.items()):
                expired_idle = idle_limit and now - session.last_seen_at > idle_limit
                expired_absolute = absolute_limit and now - session.created_at > absolute_limit
                if expired_idle or expired_absolute:
                    del self._sessions[session_id]
                    removed += 1
        return removed

    def active_count(self) -> int:
        with self._lock:
            return len(self._sessions)


#: One store per process, shared by the middleware and the auth routes.
session_store = SessionStore()


class LoginStateStore:
    """Short-lived state/nonce/PKCE records for in-flight authorization codes."""

    def __init__(self, ttl_seconds: int = 600) -> None:
        self._ttl = ttl_seconds
        self._states: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def create(self, **payload: Any) -> str:
        state = secrets.token_urlsafe(32)
        with self._lock:
            self._purge_locked()
            self._states[state] = {"created_at": time.time(), **payload}
        return state

    def consume(self, state: str) -> dict[str, Any] | None:
        """States are single-use: a replayed callback finds nothing."""
        if not state:
            return None
        with self._lock:
            self._purge_locked()
            record = self._states.pop(state, None)
        if record is None:
            return None
        if time.time() - record["created_at"] > self._ttl:
            return None
        return record

    def _purge_locked(self) -> None:
        cutoff = time.time() - self._ttl
        for state, record in list(self._states.items()):
            if record["created_at"] < cutoff:
                del self._states[state]


login_state_store = LoginStateStore()
