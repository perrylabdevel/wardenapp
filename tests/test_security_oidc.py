"""PR D — Entra OIDC sign-in with a mocked provider."""

from __future__ import annotations

import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.main import app
from app.security import runtime
from app.security.oidc import EntraOidcClient, OidcError, build_pkce_pair
from app.security.permissions import ROLE_ADMIN, ROLE_OPERATOR
from app.security.sessions import LoginStateStore, SessionStore, session_store
from app.security.settings import SessionConfig, load_security_config
from tests.conftest_security import AUTH_CONFIG, configure_auth, disable_auth

TENANT = "tenant-1"
CLIENT_ID = "client-1"
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KID = "test-key-1"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks() -> dict:
    numbers = _PRIVATE_KEY.public_key().public_numbers()

    def b64(value: int) -> str:
        import base64

        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return {
        "keys": [
            {"kty": "RSA", "kid": KID, "use": "sig", "alg": "RS256", "n": b64(numbers.n), "e": b64(numbers.e)}
        ]
    }


def _id_token(**overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "subject-1",
        "oid": "operator-oid",
        "tid": TENANT,
        "iat": now,
        "exp": now + 600,
        "nonce": "nonce-1",
        "preferred_username": "operator@mvsu.edu",
        "name": "Test Operator",
        "roles": ["ArgosImporter.Operator"],
    }
    claims.update(overrides)
    for key in [key for key, value in claims.items() if value is None]:
        del claims[key]
    return jwt.encode(claims, _PRIVATE_KEY, algorithm="RS256", headers={"kid": KID})


def _provider(handler=None) -> httpx.Client:
    """An httpx client wired to an in-process fake Entra tenant."""

    def default(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/keys",
                    "end_session_endpoint": f"{ISSUER}/logout",
                },
            )
        if path.endswith("/keys"):
            return httpx.Response(200, json=_jwks())
        if path.endswith("/token"):
            return httpx.Response(200, json={"id_token": _id_token(), "refresh_token": "refresh-1"})
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler or default))


def _client(**auth_overrides) -> EntraOidcClient:
    raw = {"security": {"auth": {**AUTH_CONFIG, **auth_overrides}}}
    return EntraOidcClient(load_security_config(raw).auth, http_client=_provider())


# ---------------------------------------------------------------------------
# token validation
# ---------------------------------------------------------------------------


def test_valid_id_token_yields_the_operator_identity() -> None:
    identity = _client().validate_id_token(_id_token(), nonce="nonce-1")
    assert identity.object_id == "operator-oid"
    assert identity.user_principal_name == "operator@mvsu.edu"
    assert identity.tenant_id == TENANT
    assert identity.roles == ("ArgosImporter.Operator",)


def test_signature_must_verify() -> None:
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(
        {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "s",
            "oid": "attacker",
            "tid": TENANT,
            "iat": int(time.time()),
            "exp": int(time.time()) + 600,
            "nonce": "nonce-1",
            "roles": ["ArgosImporter.Admin"],
        },
        other_key,
        algorithm="RS256",
        headers={"kid": KID},
    )
    with pytest.raises(OidcError, match="rejected"):
        _client().validate_id_token(forged, nonce="nonce-1")


def test_unsigned_token_is_rejected() -> None:
    unsigned = jwt.encode({"iss": ISSUER, "aud": CLIENT_ID}, key="", algorithm="none")
    with pytest.raises(OidcError):
        _client().validate_id_token(unsigned, nonce="nonce-1")


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"iss": "https://login.microsoftonline.com/other/v2.0"}, "rejected"),
        ({"aud": "some-other-app"}, "rejected"),
        ({"exp": int(time.time()) - 60}, "rejected"),
    ],
)
def test_issuer_audience_and_expiry_are_enforced(overrides, match) -> None:
    with pytest.raises(OidcError, match=match):
        _client().validate_id_token(_id_token(**overrides), nonce="nonce-1")


def test_nonce_mismatch_is_rejected() -> None:
    with pytest.raises(OidcError, match="nonce"):
        _client().validate_id_token(_id_token(nonce="nonce-1"), nonce="a-different-nonce")


def test_foreign_tenant_is_rejected() -> None:
    """A token from another tenant carries a different tid even when signed."""
    client = _client()
    with pytest.raises(OidcError, match="Tenant"):
        client._identity_from_claims({"tid": "other-tenant", "oid": "x"}, nonce="")


def test_guest_identities_are_rejected_by_default() -> None:
    client = _client()
    with pytest.raises(OidcError, match="Guest"):
        client._identity_from_claims(
            {"tid": TENANT, "oid": "x", "preferred_username": "guest_example.com#EXT#@mvsu.edu"},
            nonce="",
        )


def test_guests_can_be_allowed_explicitly() -> None:
    client = _client(allow_guests=True)
    identity = client._identity_from_claims(
        {"tid": TENANT, "oid": "x", "preferred_username": "guest_example.com#EXT#@mvsu.edu"},
        nonce="",
    )
    assert identity.object_id == "x"


# ---------------------------------------------------------------------------
# authorization request
# ---------------------------------------------------------------------------


def test_authorization_url_carries_state_nonce_and_pkce() -> None:
    verifier, challenge = build_pkce_pair()
    url = _client().authorization_url(state="state-1", nonce="nonce-1", code_challenge=challenge)
    assert url.startswith(f"{ISSUER}/authorize?")
    for fragment in ("state=state-1", "nonce=nonce-1", "code_challenge_method=S256", "response_type=code"):
        assert fragment in url
    assert verifier != challenge


def test_login_state_is_single_use() -> None:
    store = LoginStateStore()
    state = store.create(nonce="n", code_verifier="v", return_to="/")
    assert store.consume(state) is not None
    assert store.consume(state) is None


def test_expired_login_state_is_rejected() -> None:
    store = LoginStateStore(ttl_seconds=0)
    state = store.create(nonce="n", code_verifier="v", return_to="/")
    time.sleep(0.01)
    assert store.consume(state) is None


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------


def test_sessions_expire_on_idle_and_absolute_limits() -> None:
    store = SessionStore(SessionConfig(idle_minutes=0, absolute_hours=0))
    session = store.create(object_id="o", user_principal_name="u@mvsu.edu")
    assert store.get(session.session_id) is not None  # zero disables the limits

    store.configure(SessionConfig(idle_minutes=30, absolute_hours=8))
    session.last_seen_at = time.time() - 3600
    assert store.get(session.session_id) is None

    session = store.create(object_id="o", user_principal_name="u@mvsu.edu")
    session.created_at = time.time() - 9 * 3600
    assert store.get(session.session_id) is None


def test_revoking_all_sessions_signs_everyone_out() -> None:
    store = SessionStore()
    first = store.create(object_id="a", user_principal_name="a@mvsu.edu")
    store.create(object_id="b", user_principal_name="b@mvsu.edu")
    assert store.revoke_all() == 2
    assert store.get(first.session_id) is None


def test_each_session_gets_its_own_csrf_token() -> None:
    store = SessionStore()
    first = store.create(object_id="a", user_principal_name="a@mvsu.edu")
    second = store.create(object_id="b", user_principal_name="b@mvsu.edu")
    assert first.csrf_token != second.csrf_token


# ---------------------------------------------------------------------------
# end-to-end sign-in through the app
# ---------------------------------------------------------------------------


@pytest.fixture()
def oidc_app(monkeypatch):
    # Session cookies are Secure, so the test client must speak HTTPS.
    with TestClient(app, base_url="https://argos.example.ts.net") as client:
        configure_auth()
        fake = EntraOidcClient(runtime.security_config().auth, http_client=_provider())
        monkeypatch.setattr(runtime, "oidc_client", lambda: fake)
        yield client
    disable_auth()


def test_sign_in_flow_creates_a_session_and_authorizes_the_operator(oidc_app: TestClient) -> None:
    login = oidc_app.get("/auth/login?return_to=/", follow_redirects=False)
    assert login.status_code == 302
    location = login.headers["location"]
    state = location.split("state=")[1].split("&")[0]

    # The provider's nonce must match the one this server issued.
    from app.security.sessions import login_state_store

    record = login_state_store._states[state]
    token = _id_token(nonce=record["nonce"])
    fake = runtime.oidc_client()
    fake._client = _provider(
        lambda request: httpx.Response(200, json={"id_token": token, "refresh_token": "r"})
        if request.url.path.endswith("/token")
        else _provider()._transport.handler(request)
    )

    callback = oidc_app.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    assert callback.status_code == 302
    assert "argos_session" in callback.cookies

    identity = oidc_app.get("/api/auth/me").json()
    assert identity["user_principal_name"] == "operator@mvsu.edu"
    assert identity["roles"] == [ROLE_OPERATOR]


def test_callback_with_an_unknown_state_never_exchanges_the_code(oidc_app: TestClient) -> None:
    response = oidc_app.get("/auth/callback?code=abc&state=not-a-real-state", follow_redirects=False)
    assert response.status_code == 400


def test_tokens_are_never_exposed_to_the_browser(oidc_app: TestClient) -> None:
    login = oidc_app.get("/auth/login", follow_redirects=False)
    state = login.headers["location"].split("state=")[1].split("&")[0]
    from app.security.sessions import login_state_store

    record = login_state_store._states[state]
    token = _id_token(nonce=record["nonce"])
    fake = runtime.oidc_client()
    fake._client = _provider(
        lambda request: httpx.Response(200, json={"id_token": token, "refresh_token": "secret-refresh"})
        if request.url.path.endswith("/token")
        else _provider()._transport.handler(request)
    )
    callback = oidc_app.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)

    assert "secret-refresh" not in callback.text
    assert all("refresh" not in name for name in callback.cookies)
    body = oidc_app.get("/api/auth/me").text
    assert "secret-refresh" not in body and token not in body


def test_sign_out_revokes_the_session(oidc_app: TestClient) -> None:
    session = session_store.create(
        object_id="o", user_principal_name="admin@mvsu.edu", roles=(ROLE_ADMIN,)
    )
    oidc_app.cookies.set("argos_session", session.session_id)
    assert oidc_app.get("/api/auth/me").status_code == 200

    oidc_app.get("/auth/logout", follow_redirects=False)
    assert session_store.get(session.session_id) is None
