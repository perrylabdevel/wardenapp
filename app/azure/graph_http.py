"""One way to send a request to Microsoft Graph: retried when that is safe, and never guessed.

Every Graph call in Warden used to be a single attempt on a fresh connection.
Graph throttles — `signInActivity` and directory scans especially — and answers
429 with a `Retry-After`; it also returns the odd 502/503/504 under load. One
such answer on page 30 of a 30,000-user scan threw the whole scan away, and one
during a licensing pass failed the row it landed on.

What is retried, and why only that:

* **429** for any method. Throttling means the request was not processed, so
  sending it again cannot do anything twice. `Retry-After` is honoured.
* **502 / 503 / 504, and a timeout or dropped connection after sending**, only
  for a request that is safe to repeat: GET, PUT, PATCH, DELETE — and a POST
  the caller declares idempotent. A `sendMail` or a deleted-item restore that
  timed out may already have happened; repeating it is how a student gets two
  emails or an error about an object that was restored the first time.
* **A connection that never opened** for any method — nothing was sent.

Everything else (400, 401, 403, 404, 409…) is an answer, not a transient, and
is returned at once for the caller to report.
"""

from __future__ import annotations

import random
import time
from email.utils import parsedate_to_datetime
from typing import Any, Callable

import httpx

#: Status codes worth another attempt (subject to the method rules above).
TRANSIENT_STATUSES = frozenset({502, 503, 504})
THROTTLED = 429
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"})


class GraphRequestError(RuntimeError):
    """A Graph request that ended in an error answer. Carries the status code."""

    def __init__(self, message: str, *, status_code: int | None = None, code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class GraphNotFound(GraphRequestError):
    """404 on a request where "not found" is not an acceptable answer — a write."""


def graph_error_detail(response: httpx.Response) -> tuple[str, str]:
    """(code, "code: message") from a Graph error body, falling back to the raw text."""
    try:
        error = response.json().get("error", {}) or {}
        message = error.get("message") or response.text
        code = str(error.get("code") or "")
        return code, (f"{code}: {message}" if code else str(message))
    except Exception:
        return "", (response.text or f"HTTP {response.status_code}")


def raise_for_graph_error(response: httpx.Response, *, method: str, url: str) -> None:
    if response.status_code < 400:
        return
    code, detail = graph_error_detail(response)
    if response.status_code == 404:
        raise GraphNotFound(
            f"{detail} (Graph answered 404 for {method} {_path_of(url)} — the object is not there)",
            status_code=404,
            code=code,
        )
    raise GraphRequestError(detail, status_code=response.status_code, code=code)


def _path_of(url: str) -> str:
    return url.split("graph.microsoft.com", 1)[-1].split("?", 1)[0]


def retry_after_seconds(response: httpx.Response) -> float | None:
    raw = (response.headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


class GraphHttp:
    """A long-lived HTTP client plus the retry rules above.

    One per Graph client object, so a scan or a licensing pass reuses its
    connection instead of a TLS handshake per call. `httpx.Client` is safe to
    share between threads. `transport` and `sleep` exist for tests.
    """

    def __init__(
        self,
        token: Callable[[], str],
        *,
        timeout: float = 60.0,
        max_attempts: int = 5,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token
        self.max_attempts = max(1, int(max_attempts))
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def close(self) -> None:
        self._client.close()

    def _backoff(self, attempt: int, response: httpx.Response | None) -> float:
        hinted = retry_after_seconds(response) if response is not None else None
        if hinted is not None:
            return min(hinted, self.max_delay)
        delay = self.base_delay * (2 ** (attempt - 1))
        return min(delay, self.max_delay) * random.uniform(0.75, 1.25)

    def send(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        idempotent: bool | None = None,
        content_type_json: bool = True,
    ) -> httpx.Response:
        """Send, retrying per the module rules; return the final response.

        The final response may be an error — the caller decides what a 404
        means for its request. A transport error on the last attempt raises
        GraphRequestError naming the request.
        """
        method = method.upper()
        repeatable = method in IDEMPOTENT_METHODS if idempotent is None else idempotent
        attempt = 0
        while True:
            attempt += 1
            headers = {"Authorization": f"Bearer {self._token()}"}
            if json_body is not None and content_type_json:
                headers["Content-Type"] = "application/json"
            try:
                response = self._client.request(method, url, headers=headers, json=json_body, params=params)
            except httpx.ConnectError as exc:
                # Never connected: nothing was sent, so any method may go again.
                if attempt < self.max_attempts:
                    self._sleep(self._backoff(attempt, None))
                    continue
                raise GraphRequestError(f"Could not reach Microsoft Graph for {method} {_path_of(url)}: {exc}") from exc
            except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError) as exc:
                if repeatable and attempt < self.max_attempts:
                    self._sleep(self._backoff(attempt, None))
                    continue
                outcome = "" if repeatable else (
                    " It may have been carried out before the connection was lost — check before repeating it."
                )
                raise GraphRequestError(
                    f"No answer from Microsoft Graph for {method} {_path_of(url)} ({type(exc).__name__}).{outcome}"
                ) from exc

            status = response.status_code
            retry = status == THROTTLED or (status in TRANSIENT_STATUSES and repeatable)
            if retry and attempt < self.max_attempts:
                self._sleep(self._backoff(attempt, response))
                continue
            return response
