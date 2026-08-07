"""PR A — configuration and host-binding safety."""

from __future__ import annotations

import pytest

from app.security.settings import (
    SecurityConfigError,
    _is_usable_proxy_entry,
    is_loopback_host,
    load_security_config,
    validate_auth_config,
    validate_proxy_trust,
    validate_server_binding,
)


def _config(**server: object) -> dict:
    return {"server": {"host": "127.0.0.1", "port": 8080, **server}}


def test_loopback_binding_is_accepted_without_warnings() -> None:
    assert validate_server_binding(_config()) == []
    assert validate_server_binding(_config(host="::1")) == []
    assert validate_server_binding(_config(host="localhost")) == []


def test_non_loopback_binding_is_rejected_by_default() -> None:
    with pytest.raises(SecurityConfigError) as exc:
        validate_server_binding(_config(host="0.0.0.0"))
    assert "127.0.0.1" in str(exc.value)


def test_non_loopback_binding_requires_explicit_acknowledgement() -> None:
    config = _config(host="10.0.0.50")
    config["security"] = {"binding": {"allow_non_loopback": True}}
    with pytest.raises(SecurityConfigError) as exc:
        validate_server_binding(config)
    assert "acknowledge_insecure_binding" in str(exc.value)


def test_acknowledged_non_loopback_binding_warns_but_starts() -> None:
    config = _config(host="10.0.0.50")
    config["security"] = {
        "binding": {"allow_non_loopback": True, "acknowledge_insecure_binding": True}
    }
    warnings = validate_server_binding(config)
    assert any("beyond loopback" in warning for warning in warnings)
    assert any("auth.enabled is false" in warning for warning in warnings)


def test_is_loopback_host() -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("127.5.5.5")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("10.0.0.6")


def test_defaults_are_safe_when_no_security_block_exists() -> None:
    security = load_security_config({})
    assert security.auth.enabled is False
    assert security.binding.allow_non_loopback is False
    assert security.web.csrf_enabled is True
    assert security.web.trusted_proxies == ("127.0.0.1", "::1")


def test_disabled_auth_warns_loudly() -> None:
    warnings = validate_auth_config(load_security_config({}))
    assert any("auth.enabled is false" in warning for warning in warnings)


def test_enabled_auth_requires_complete_configuration() -> None:
    security = load_security_config(
        {"security": {"auth": {"enabled": True, "tenant_id": "tenant-1"}}}
    )
    with pytest.raises(SecurityConfigError) as exc:
        validate_auth_config(security)
    message = str(exc.value)
    assert "client_id" in message and "redirect_url" in message


def test_enabled_auth_rejects_non_https_redirect() -> None:
    security = load_security_config(
        {
            "security": {
                "auth": {
                    "enabled": True,
                    "tenant_id": "tenant-1",
                    "client_id": "client-1",
                    "client_secret": "secret",
                    "redirect_url": "http://warden.example.edu/auth/callback",
                }
            }
        }
    )
    with pytest.raises(SecurityConfigError) as exc:
        validate_auth_config(security)
    assert "HTTPS" in str(exc.value)


def test_client_secret_is_read_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("WARDEN_TEST_SECRET", "from-env")
    security = load_security_config(
        {"security": {"auth": {"client_secret_env": "WARDEN_TEST_SECRET"}}}
    )
    assert security.auth.client_secret == "from-env"


def test_shipped_config_starts_and_declares_its_exposure() -> None:
    """The shipped binding is coherent, whichever posture it is in.

    This used to assert loopback outright, which was right while Tailscale Serve
    terminated TLS on the same host. Behind nginx on another machine the backend
    has to listen on the LAN, so "loopback" is no longer the invariant — what
    still is, is that the file must *start*: off loopback is allowed only with
    both acknowledgements, and startup raises without them.

    The check that matters is the pairing. A host edited to a LAN address without
    the acknowledgement is a service that will not come back after a restart, and
    the restart is usually hours later and unattended.
    """
    from app.config import load_yaml_config, project_root

    config = load_yaml_config(project_root() / "config.yaml")
    warnings = validate_server_binding(config)  # raises if the pairing is wrong

    if is_loopback_host(config["server"]["host"]):
        assert warnings == []
    else:
        # Exposed on purpose. Say so, and expect the reminder that the firewall
        # rule — not this file — is what contains it.
        binding = config["security"]["binding"]
        assert binding["allow_non_loopback"] is True
        assert binding["acknowledge_insecure_binding"] is True
        assert warnings


def test_the_shipped_config_declares_the_proxy_in_front_of_it() -> None:
    """A LAN-bound listener with no declared proxy is the day-one pilot failure.

    Not folded into the test above: that one is about whether the app starts,
    and this is about whether it attributes anyone correctly once it has. They
    fail separately and for different reasons.
    """
    from app.config import load_yaml_config, project_root

    config = load_yaml_config(project_root() / "config.yaml")
    security = load_security_config(config)
    if is_loopback_host(config["server"]["host"]):
        return
    assert validate_proxy_trust(config, security) == [], (
        "config.yaml binds off loopback without a usable proxy declaration"
    )


def test_example_config_matches_the_live_config_shape() -> None:
    from app.config import load_yaml_config, project_root

    live = load_yaml_config(project_root() / "config.yaml")
    example = load_yaml_config(project_root() / "config.example.yaml")
    assert set(example) == set(live)
    assert is_loopback_host(example["server"]["host"])
    assert example["security"]["auth"]["enabled"] is False


# ---------------------------------------------------------------------------
# the move off the tailnet
# ---------------------------------------------------------------------------


def _auth_config(**overrides: object) -> dict:
    auth = {
        "enabled": True,
        "tenant_id": "tenant-1",
        "client_id": "client-1",
        "client_secret": "secret",
        "redirect_url": "https://warden.mvsu.edu/auth/callback",
        **overrides,
    }
    return {"security": {"auth": auth}}


def test_undeclared_off_host_proxy_is_warned_about() -> None:
    """The single most likely way a pilot falls over on day one.

    Loopback in `trusted_proxies` is right under Tailscale Serve and wrong the
    moment nginx runs on another machine. Nothing errors — X-Forwarded-For is
    just quietly ignored, so every operator shares one login rate-limit bucket
    keyed on the proxy's IP and locks the others out. That reads as an app bug
    from the outside, which is why it is worth naming at startup.
    """
    config = {
        "server": {"host": "10.1.2.3"},
        "security": {"web": {"trusted_proxies": ["127.0.0.1", "::1"]}},
    }
    security = load_security_config(config)
    warnings = validate_proxy_trust(config, security)
    assert len(warnings) == 1
    assert "trusted_proxies" in warnings[0]
    assert "rate-limit" in warnings[0]


def test_a_declared_proxy_address_is_not_warned_about() -> None:
    config = {
        "server": {"host": "10.1.2.3"},
        "security": {"web": {"trusted_proxies": ["10.1.2.9"]}},
    }
    assert validate_proxy_trust(config, load_security_config(config)) == []


def test_loopback_binding_is_not_warned_about() -> None:
    """Serve on the same host is the configuration loopback-only is correct for."""
    config = {"server": {"host": "127.0.0.1"}, "security": {"web": {}}}
    assert validate_proxy_trust(config, load_security_config(config)) == []


def test_not_trusting_forwarded_headers_at_all_is_not_warned_about() -> None:
    """Nothing to get wrong when the headers are ignored by policy."""
    config = {
        "server": {"host": "10.1.2.3"},
        "security": {"web": {"trust_forwarded_headers": False}},
    }
    assert validate_proxy_trust(config, load_security_config(config)) == []


def test_a_redirect_host_outside_trusted_hosts_is_warned_about() -> None:
    """Half a cutover fails at the callback, after sign-in appears to succeed.

    Entra sends the browser back to `redirect_url`; the app rejects it with
    'Invalid host header' if that name is not in `trusted_hosts`. Changing one
    without the other is the mistake, and the symptom points nowhere near it.
    """
    config = _auth_config()
    config["security"]["web"] = {"trusted_hosts": ["an1-it-tech.tailnet-name.ts.net"]}
    warnings = validate_auth_config(load_security_config(config))
    assert any("trusted_hosts" in warning and "warden.mvsu.edu" in warning for warning in warnings)


def test_matching_redirect_and_trusted_hosts_are_not_warned_about() -> None:
    config = _auth_config()
    config["security"]["web"] = {"trusted_hosts": ["warden.mvsu.edu", "127.0.0.1"]}
    warnings = validate_auth_config(load_security_config(config))
    assert not any("Invalid host header" in warning for warning in warnings)


def test_the_shipped_config_is_internally_consistent() -> None:
    """The cutover values in config.yaml agree with each other.

    This is the pair the plan calls welded together — it catches a future edit
    that moves one and forgets the other, on the real file rather than a fixture.
    """
    from app.config import load_yaml_config, project_root

    config = load_yaml_config(project_root() / "config.yaml")
    security = load_security_config(config)
    redirect_host = security.auth.redirect_url.split("//")[-1].split("/")[0].split(":")[0]
    assert redirect_host in security.web.trusted_hosts
    assert "*" not in security.web.trusted_hosts


def test_an_unusable_proxy_entry_is_named() -> None:
    """trusted_proxies is matched against a socket address, not a URL or a name.

    A URL in this field looks like a declaration and is not one — it can never
    match a peer, so the proxy stays untrusted and every symptom of an undeclared
    proxy remains. Worth saying out loud because nothing else in the system will:
    the entry is simply skipped at match time.
    """
    config = {
        "server": {"host": "10.1.2.3"},
        "security": {
            "web": {"trusted_proxies": ["127.0.0.1", "https://warden.mvsu.edu/auth/callback"]}
        },
    }
    warnings = validate_proxy_trust(config, load_security_config(config))
    assert any("never match" in warning for warning in warnings)
    assert any("warden.mvsu.edu" in warning for warning in warnings)


def test_a_hostname_is_not_a_usable_proxy_entry() -> None:
    """Nothing resolves this field, so a name is as inert as a URL."""
    config = {
        "server": {"host": "10.1.2.3"},
        "security": {"web": {"trusted_proxies": ["nginx.mvsu.edu"]}},
    }
    warnings = validate_proxy_trust(config, load_security_config(config))
    assert any("never match" in warning for warning in warnings)


def test_an_unusable_entry_does_not_silence_the_undeclared_proxy_warning() -> None:
    """The regression this check exists for.

    The undeclared-proxy warning used to ask only whether *something*
    non-loopback was listed. A URL satisfied that and switched the warning off —
    so a typo in the field bought exactly the misconfiguration the warning is
    there to report, and looked like it had fixed it.
    """
    config = {
        "server": {"host": "10.1.2.3"},
        "security": {"web": {"trusted_proxies": ["127.0.0.1", "https://warden.mvsu.edu/x"]}},
    }
    warnings = validate_proxy_trust(config, load_security_config(config))
    assert any("rate-limit" in warning for warning in warnings), (
        "an unusable entry silenced the undeclared-proxy warning"
    )


def test_a_cidr_network_is_a_usable_proxy_entry() -> None:
    config = {
        "server": {"host": "10.1.2.3"},
        "security": {"web": {"trusted_proxies": ["10.1.2.0/24"]}},
    }
    assert validate_proxy_trust(config, load_security_config(config)) == []


def test_an_unusable_entry_is_reported_even_on_a_loopback_binding() -> None:
    """It is dead weight in either posture, and silent in both."""
    config = {
        "server": {"host": "127.0.0.1"},
        "security": {"web": {"trusted_proxies": ["127.0.0.1", "warden.mvsu.edu"]}},
    }
    warnings = validate_proxy_trust(config, load_security_config(config))
    assert any("never match" in warning for warning in warnings)


def test_the_shipped_proxy_list_is_usable() -> None:
    """Catches a URL or a hostname being pasted into the real file."""
    from app.config import load_yaml_config, project_root

    security = load_security_config(load_yaml_config(project_root() / "config.yaml"))
    unusable = [
        entry for entry in security.web.trusted_proxies if not _is_usable_proxy_entry(entry)
    ]
    assert unusable == [], f"config.yaml trusted_proxies has unusable entries: {unusable}"
