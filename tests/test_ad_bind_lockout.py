"""A refused bind password must cost the account one bad attempt, not twelve.

Three DCs, each by name and by IP, over LDAPS and then 389, used to mean twelve
binds with the same wrong password per request — enough to lock the bind
account on one page load, and an open browser tab re-polling kept it locked.
"""

from __future__ import annotations

import pytest
from ldap3.core.exceptions import LDAPBindError, LDAPSocketOpenError

from app.ad import client as client_module
from app.ad.client import ADClient, ADConfig, ADCredentialsRejected, ADServerConfig, clear_refused_binds

BAD_PASSWORD = (
    "automatic bind not successful - invalidCredentials: 80090308: LdapErr: DSID-0C09042A, "
    "comment: AcceptSecurityContext error, data 52e, v1db1"
)


def _config() -> ADConfig:
    return ADConfig(
        domain="mvsu.edu",
        base_dn="DC=mvsu,DC=edu",
        servers=[
            ADServerConfig(host="dc6.mvsu.edu", ip="10.0.0.6"),
            ADServerConfig(host="dc9.mvsu.edu", ip="10.0.0.9"),
            ADServerConfig(host="dc3.mvsu.edu", ip="10.0.1.3"),
        ],
    )


@pytest.fixture(autouse=True)
def _fresh():
    clear_refused_binds()
    yield
    clear_refused_binds()


def _client(monkeypatch, behaviour, password="wrong"):
    attempts: list[tuple[str, int]] = []

    def fake_open(self, host, port, use_ssl, start_tls=False, expected_name=""):
        attempts.append((host, port))
        return behaviour(host, port)

    monkeypatch.setattr(ADClient, "_open_connection", fake_open)
    return ADClient(_config(), "MVSU\\svc-warden", password), attempts


def _refuse(host, port):
    raise LDAPBindError(BAD_PASSWORD)


def test_a_wrong_password_is_tried_once_not_on_every_dc(monkeypatch):
    client, attempts = _client(monkeypatch, _refuse)
    with pytest.raises(ADCredentialsRejected, match="bind credentials are wrong"):
        client.connect()
    assert len(attempts) == 1


def test_the_same_password_is_not_retried_during_the_cooldown(monkeypatch):
    client, attempts = _client(monkeypatch, _refuse)
    with pytest.raises(ADCredentialsRejected):
        client.connect()
    with pytest.raises(ADCredentialsRejected, match="will not retry"):
        client.connect()
    with pytest.raises(ADCredentialsRejected):
        ADClient(_config(), "MVSU\\svc-warden", "wrong").connect()
    assert len(attempts) == 1


def test_a_corrected_password_is_tried_at_once(monkeypatch):
    client, attempts = _client(monkeypatch, _refuse)
    with pytest.raises(ADCredentialsRejected):
        client.connect()
    monkeypatch.setattr(ADClient, "_open_connection", lambda self, host, port, use_ssl, start_tls=False, expected_name="": object())
    assert ADClient(_config(), "MVSU\\svc-warden", "right").connect() == "dc6.mvsu.edu"


def test_the_cooldown_expires(monkeypatch):
    client, attempts = _client(monkeypatch, _refuse)
    with pytest.raises(ADCredentialsRejected):
        client.connect()
    now = client_module.time.time()
    monkeypatch.setattr(
        client_module.time, "time", lambda: now + client_module.BIND_REFUSED_COOLDOWN_SECONDS + 1
    )
    with pytest.raises(ADCredentialsRejected):
        client.connect()
    assert len(attempts) == 2


def test_a_locked_account_also_stops_at_once(monkeypatch):
    def locked(host, port):
        raise LDAPBindError(BAD_PASSWORD.replace("data 52e", "data 775"))

    client, attempts = _client(monkeypatch, locked)
    with pytest.raises(ADCredentialsRejected, match="locked out"):
        client.connect()
    assert len(attempts) == 1


def test_an_unreachable_dc_still_falls_through_to_the_next(monkeypatch):
    def first_down(host, port):
        if host.startswith("dc6") or host == "10.0.0.6":
            raise LDAPSocketOpenError("unable to open socket")
        return object()

    client, attempts = _client(monkeypatch, first_down, password="right")
    assert client.connect() == "dc9.mvsu.edu"
    assert len(attempts) == 5


def test_every_connection_mode_encrypts_before_binding():
    modes = ADClient(_config(), "u", "p")._connection_modes()
    # LDAPS first, then StartTLS on 389; never a plain simple bind by default.
    assert modes == [(True, 636, False), (False, 389, True)]
    assert all(use_ssl or start_tls for use_ssl, _port, start_tls in modes)


def test_plaintext_bind_only_when_the_install_asks_for_it():
    config = _config()
    config.allow_plaintext_bind = True
    modes = ADClient(config, "u", "p")._connection_modes()
    assert modes[-1] == (False, 389, False)


def test_the_setting_is_read_from_config_yaml():
    from app.ad.client import build_ad_config

    raw = {"ad": {"domain": "mvsu.edu", "base_dn": "DC=mvsu,DC=edu", "servers": []}}
    assert build_ad_config(raw).allow_plaintext_bind is False
    raw["ad"]["allow_plaintext_bind"] = True
    assert build_ad_config(raw).allow_plaintext_bind is True


def test_a_password_can_be_set_over_starttls_but_never_plain_ldap():
    from types import SimpleNamespace

    client = ADClient(_config(), "u", "p")
    written = []
    client._modify = lambda dn, changes, step="": written.append(step)
    client._connection = SimpleNamespace(server=SimpleNamespace(ssl=False), tls_started=True)
    client._set_password("CN=x", "Secret1!")
    assert written == ["set password"]

    client._connection = SimpleNamespace(server=SimpleNamespace(ssl=False), tls_started=False)
    with pytest.raises(RuntimeError, match="encrypted connection"):
        client._set_password("CN=x", "Secret1!")
