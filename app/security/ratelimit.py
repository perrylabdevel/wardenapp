"""Fixed-window rate limiting for login and high-impact operations."""

from __future__ import annotations

import threading
import time
from collections import deque

from app.security.settings import RateLimitRule


class RateLimiter:
    """In-process sliding-window limiter keyed by caller + bucket name."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, rule: RateLimitRule) -> tuple[bool, int]:
        """Record a hit. Returns (allowed, retry_after_seconds)."""
        if rule.limit <= 0 or rule.window_seconds <= 0:
            return True, 0
        now = time.time()
        cutoff = now - rule.window_seconds
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= rule.limit:
                retry_after = int(hits[0] + rule.window_seconds - now) + 1
                return False, max(retry_after, 1)
            hits.append(now)
            return True, 0

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


rate_limiter = RateLimiter()
