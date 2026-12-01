"""Domain controller certificate verification (ad.tls).

The handshake tests run a real TLS endpoint on localhost with a throwaway CA, so
what is checked is ldap3 and OpenSSL refusing a certificate — not a mock of
them. The endpoint speaks no LDAP: a connection that gets *past* TLS fails at
the LDAP layer instead, and that difference is what the assertions read.
"""

from __future__ import annotations

import datetime
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from ldap3.core.exceptions import LDAPException

from app.ad.client import ADClient, ADConfig, ADServerConfig, build_ad_config, tls_posture

# ---------- a throwaway PKI ----------


def _key():
    return ec.generate_private_key(ec.SECP256R1())


def _cert(subject_cn, issuer_cn, key, issuer_key, *, ca=False, dns=()):
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    # The identifiers a real AD CS certificate carries. Python 3.13 verifies
    # strictly (VERIFY_X509_STRICT) and refuses a chain without them.
    builder = builder.add_extension(
        x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
    ).add_extension(
        x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
    if dns:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in dns]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pki")
    ca_key, other_key, dc_key = _key(), _key(), _key()
    ca = _cert("MVSU Test Root", "MVSU Test Root", ca_key, ca_key, ca=True)
    other_ca = _cert("Somebody Else", "Somebody Else", other_key, other_key, ca=True)
    dc = _cert("dc-test.mvsu.test", "MVSU Test Root", dc_key, ca_key, dns=("dc-test.mvsu.test",))

    paths = {
        "ca_pem": folder / "root.pem",
        "ca_der": folder / "root.cer",
        "other_pem": folder / "other.pem",
        "dc_cert": folder / "dc.pem",
        "dc_key": folder / "dc.key",
    }
    paths["ca_pem"].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths["ca_der"].write_bytes(ca.public_bytes(serialization.Encoding.DER))
    paths["other_pem"].write_bytes(other_ca.public_bytes(serialization.Encoding.PEM))
    paths["dc_cert"].write_bytes(dc.public_bytes(serialization.Encoding.PEM))
    paths["dc_key"].write_bytes(
        dc_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return paths


@pytest.fixture(scope="module")
def tls_endpoint(pki):
    """A TLS listener presenting the DC certificate; it handshakes, then hangs up."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pki["dc_cert"], pki["dc_key"])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    stop = threading.Event()

    def serve():
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _addr = listener.accept()
            except OSError:
                continue
            try:
                with context.wrap_socket(conn, server_side=True) as tls:
                    tls.recv(1)  # wait for the client's first LDAP bytes, then close
            except (OSError, ssl.SSLError):
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield listener.getsockname()[1]
    stop.set()
    thread.join(2)
    listener.close()


def _client(*, verify: bool, ca_file: str = "", host: str = "dc-test.mvsu.test") -> ADClient:
    config = ADConfig(
        domain="mvsu.test",
        base_dn="DC=mvsu,DC=test",
        servers=[ADServerConfig(host=host, ip="127.0.0.1")],
        connect_timeout=3,
        tls_verify=verify,
        tls_ca_file=ca_file,
    )
    return ADClient(config, "svc@mvsu.test", "secret")


def _handshake(client: ADClient, port: int, *, expected_name: str) -> str:
    """'tls-ok' when TLS was accepted (the LDAP bind then fails), else the TLS error."""
    try:
        client._open_connection("127.0.0.1", port, True, expected_name=expected_name)
    except LDAPException as exc:
        text = str(exc).lower()
        if "certificate" in text or "verify" in text or "doesn't match" in text:
            return f"refused: {exc}"
        return "tls-ok"
    return "tls-ok"


# ---------- the handshake itself ----------


def test_unverified_mode_accepts_any_certificate(tls_endpoint) -> None:
    # Today's behaviour, kept while the CA is put in place.
    assert _handshake(_client(verify=False), tls_endpoint, expected_name="dc-test.mvsu.test") == "tls-ok"


@pytest.mark.parametrize("ca_key", ["ca_pem", "ca_der"])
def test_the_right_ca_and_hostname_are_accepted(pki, tls_endpoint, ca_key) -> None:
    client = _client(verify=True, ca_file=str(pki[ca_key]))
    assert _handshake(client, tls_endpoint, expected_name="dc-test.mvsu.test") == "tls-ok"


def test_a_certificate_from_another_ca_is_refused(pki, tls_endpoint) -> None:
    client = _client(verify=True, ca_file=str(pki["other_pem"]))
    assert _handshake(client, tls_endpoint, expected_name="dc-test.mvsu.test").startswith("refused")


def test_a_certificate_for_another_name_is_refused(pki, tls_endpoint) -> None:
    client = _client(verify=True, ca_file=str(pki["ca_pem"]))
    assert _handshake(client, tls_endpoint, expected_name="mvsu-dc9.mvsu.test").startswith("refused")


def test_the_ip_fallback_is_checked_against_the_configured_hostname(pki, tls_endpoint) -> None:
    # Connected to 127.0.0.1, which the certificate does not name — accepted
    # only because the configured host it stands in for is on the certificate.
    client = _client(verify=True, ca_file=str(pki["ca_pem"]))
    assert _handshake(client, tls_endpoint, expected_name="dc-test.mvsu.test") == "tls-ok"
    assert _handshake(client, tls_endpoint, expected_name="").startswith("refused")


# ---------- configuration and reporting ----------


def test_config_defaults_to_unverified_and_reads_the_tls_block() -> None:
    base = {"ad": {"domain": "d", "base_dn": "DC=d", "servers": [{"host": "dc.d"}]}}
    assert build_ad_config(base).tls_verify is False
    on = {"ad": {**base["ad"], "tls": {"verify": True, "ca_file": "C:/Warden/root.cer"}}}
    config = build_ad_config(on)
    assert config.tls_verify is True and config.tls_ca_file == "C:/Warden/root.cer"


def test_a_missing_ca_file_is_a_clear_error_not_a_silent_fallback(tmp_path) -> None:
    client = _client(verify=True, ca_file=str(tmp_path / "nope.cer"))
    with pytest.raises(ConnectionError, match="does not exist"):
        client._tls("dc-test.mvsu.test")


def test_connect_passes_the_configured_hostname_for_the_ip_attempt(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []

    def fake_open(self, host, port, use_ssl, start_tls=False, expected_name=""):
        seen.append((host, expected_name))
        raise LDAPException("socket closed")

    monkeypatch.setattr(ADClient, "_open_connection", fake_open)
    with pytest.raises(ConnectionError):
        _client(verify=True).connect()
    assert {host for host, _ in seen} == {"dc-test.mvsu.test", "127.0.0.1"}
    assert {name for _, name in seen} == {"dc-test.mvsu.test"}


def test_a_certificate_failure_names_the_setting(monkeypatch) -> None:
    def fake_open(self, host, port, use_ssl, start_tls=False, expected_name=""):
        raise LDAPException("socket ssl wrapping error: [SSL: CERTIFICATE_VERIFY_FAILED]")

    monkeypatch.setattr(ADClient, "_open_connection", fake_open)
    with pytest.raises(ConnectionError, match="ad.tls.verify"):
        _client(verify=True).connect()


def test_posture_reports_unverified_and_ip_hosts(tmp_path) -> None:
    off = tls_posture(_client(verify=False).config)
    assert off["verified"] is False and "NOT verified" in off["detail"]

    ip_host = _client(verify=True, host="10.0.0.6").config
    problems = tls_posture(ip_host)["problems"]
    assert any("10.0.0.6 is an IP address" in p for p in problems)

    missing = _client(verify=True, ca_file=str(tmp_path / "nope.cer")).config
    assert any("does not exist" in p for p in tls_posture(missing)["problems"])
