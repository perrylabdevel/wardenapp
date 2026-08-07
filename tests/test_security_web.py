"""PR C — proxy safety, CSRF, security headers, limits, and rate limiting."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.security.middleware import SecurityMiddleware, _ip_in
from app.security.permissions import ROLE_ADMIN, ROLE_OPERATOR
from app.security.ratelimit import RateLimiter
from app.security.settings import RateLimitRule, load_security_config
from tests.conftest_security import configure_auth, disable_auth, sign_in


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


# ---------------------------------------------------------------------------
# security headers and caching
# ---------------------------------------------------------------------------


def test_security_headers_are_present_on_every_response(client: TestClient) -> None:
    headers = client.get("/api/livez").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-correlation-id"]


def test_sensitive_api_responses_are_not_stored(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    assert client.get("/api/config").headers["cache-control"] == "no-store"


def test_downloads_are_not_stored(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    response = client.get("/api/jobs/export")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_hsts_only_on_https(client: TestClient) -> None:
    assert "strict-transport-security" not in client.get("/api/livez").headers
    secure = TestClient(app, base_url="https://warden.example.ts.net")
    assert "strict-transport-security" in secure.get("/api/livez").headers


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------


def test_state_changing_request_without_csrf_token_is_refused(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    response = client.put("/api/config/settings", json={"updates": {}})
    assert response.status_code == 403
    assert "CSRF" in response.json()["detail"]


def test_state_changing_request_with_a_foreign_csrf_token_is_refused(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    response = client.put(
        "/api/config/settings",
        json={"updates": {}},
        headers={"X-CSRF-Token": "borrowed-from-another-session"},
    )
    assert response.status_code == 403


def test_reads_never_require_a_csrf_token(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    assert client.get("/api/jobs").status_code == 200


def test_valid_csrf_token_passes(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_ADMIN)
    response = client.put(
        "/api/config/settings", json={"updates": {}}, headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code != 403


# ---------------------------------------------------------------------------
# forwarded headers
# ---------------------------------------------------------------------------


def _security(**web):
    return load_security_config({"security": {"web": web}})


class _FakeRequest:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


def test_forwarded_for_is_honored_from_a_trusted_proxy() -> None:
    security = _security(trusted_proxies=["127.0.0.1"])
    ip = SecurityMiddleware._effective_client_ip(
        _FakeRequest({"x-forwarded-for": "100.64.1.5, 127.0.0.1"}),
        security,
        "127.0.0.1",
        True,
    )
    assert ip == "100.64.1.5"


def test_spoofed_forwarded_for_from_an_untrusted_peer_is_ignored() -> None:
    """Attribution must not be rewritable by whoever sends the header."""
    security = _security(trusted_proxies=["127.0.0.1"])
    ip = SecurityMiddleware._effective_client_ip(
        _FakeRequest({"x-forwarded-for": "10.9.9.9"}),
        security,
        "192.0.2.44",
        False,
    )
    assert ip == "192.0.2.44"


def test_forwarded_scheme_is_ignored_from_an_untrusted_peer() -> None:
    security = _security(trusted_proxies=["127.0.0.1"])
    scope = {"scheme": "http"}
    SecurityMiddleware._apply_forwarded_scheme(
        scope, _FakeRequest({"x-forwarded-proto": "https"}), security, False
    )
    assert scope["scheme"] == "http"

    SecurityMiddleware._apply_forwarded_scheme(
        scope, _FakeRequest({"x-forwarded-proto": "https"}), security, True
    )
    assert scope["scheme"] == "https"


def test_spoofed_tailscale_identity_header_does_not_reach_attribution(client: TestClient) -> None:
    sign_in(client, ROLE_OPERATOR)
    # TestClient has no client address, so it is never a trusted proxy peer.
    payload = client.get(
        "/api/auth/me", headers={"Tailscale-User-Login": "attacker@example.com"}
    ).json()
    assert payload["user_principal_name"] == "operator@mvsu.edu"


def test_trusted_proxy_matching_accepts_cidr_ranges() -> None:
    assert _ip_in("100.64.3.9", ("100.64.0.0/10",))
    assert not _ip_in("10.0.0.6", ("100.64.0.0/10",))
    assert not _ip_in("", ("127.0.0.1",))


# ---------------------------------------------------------------------------
# trusted hosts, body limits, rate limits
# ---------------------------------------------------------------------------


def test_untrusted_host_header_is_rejected(client: TestClient) -> None:
    configure_auth(web={"trusted_hosts": ["warden.example.ts.net"]})
    assert client.get("/api/livez", headers={"host": "evil.example.com"}).status_code == 400
    assert client.get("/api/livez", headers={"host": "warden.example.ts.net"}).status_code == 200


def test_oversized_request_body_is_refused(client: TestClient) -> None:
    configure_auth(web={"max_body_bytes": 512})
    csrf = sign_in(client, ROLE_ADMIN)
    response = client.post(
        "/api/preview/paste-list",
        json={"names_text": "x" * 4096},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 413


def test_rate_limiter_blocks_after_the_limit_and_recovers() -> None:
    limiter = RateLimiter()
    rule = RateLimitRule(limit=2, window_seconds=60)
    assert limiter.check("k", rule) == (True, 0)
    assert limiter.check("k", rule) == (True, 0)
    allowed, retry_after = limiter.check("k", rule)
    assert allowed is False and retry_after >= 1
    limiter.reset("k")
    assert limiter.check("k", rule) == (True, 0)


def test_login_attempts_are_rate_limited(client: TestClient) -> None:
    configure_auth(web={"rate_limits": {"login": {"limit": 3, "window_seconds": 60}}})
    statuses = [client.get("/auth/login", follow_redirects=False).status_code for _ in range(5)]
    assert 429 in statuses


def test_destructive_operations_are_rate_limited(client: TestClient) -> None:
    configure_auth(web={"rate_limits": {"destructive": {"limit": 2, "window_seconds": 60}}})
    csrf = sign_in(client, ROLE_ADMIN)
    headers = {"X-CSRF-Token": csrf, "X-Warden-Confirm": "DELETE"}
    statuses = [
        client.delete("/api/jobs/missing-job", headers=headers).status_code for _ in range(4)
    ]
    assert statuses[-1] == 429


# ---------------------------------------------------------------------------
# typed confirmation
# ---------------------------------------------------------------------------


def test_destructive_route_requires_typed_confirmation(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_ADMIN)
    response = client.delete("/api/jobs/missing-job", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 428
    assert "DELETE" in response.json()["detail"]


def test_wrong_confirmation_phrase_is_refused(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_ADMIN)
    response = client.delete(
        "/api/jobs/missing-job",
        headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "yes please"},
    )
    assert response.status_code == 428


# ---------------------------------------------------------------------------
# device identity after the tailnet
# ---------------------------------------------------------------------------


def _device_for(headers: dict[str, str], *, trusted: bool = True) -> str:
    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    return SecurityMiddleware._device_identity(Request(scope), trusted)


def test_device_identity_prefers_the_proxy_neutral_header() -> None:
    """`device` used to come from a Tailscale header alone.

    Off the tailnet that is empty forever, and every audit record silently
    loses the column — which reads as "we don't know" rather than "we stopped
    collecting it". nginx sets the neutral name instead.
    """
    assert _device_for({"x-warden-device": "WKSTN-14"}) == "WKSTN-14"


def test_device_identity_still_reads_the_tailscale_header() -> None:
    """The tailnet posture is still supported and must keep working unchanged."""
    assert _device_for({"tailscale-user-login": "tech@mvsu.edu"}) == "tech@mvsu.edu"


def test_the_neutral_header_wins_when_both_are_present() -> None:
    headers = {"x-warden-device": "WKSTN-14", "tailscale-user-login": "tech@mvsu.edu"}
    assert _device_for(headers) == "WKSTN-14"


def test_device_identity_is_ignored_from_an_untrusted_peer() -> None:
    """Otherwise any client could write whatever it liked into the audit trail."""
    assert _device_for({"x-warden-device": "spoofed"}, trusted=False) == ""
    assert _device_for({"tailscale-user-login": "spoofed"}, trusted=False) == ""


def test_device_identity_is_empty_when_no_proxy_sets_it() -> None:
    assert _device_for({}) == ""
