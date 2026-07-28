"""PR A — configuration and host-binding safety."""

from __future__ import annotations

import pytest

from app.security.settings import (
    SecurityConfigError,
    is_loopback_host,
    load_security_config,
    validate_auth_config,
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


def test_shipped_config_binds_to_loopback() -> None:
    from app.config import load_yaml_config, project_root

    config = load_yaml_config(project_root() / "config.yaml")
    assert is_loopback_host(config["server"]["host"])
    assert validate_server_binding(config) == []


def test_example_config_matches_the_live_config_shape() -> None:
    from app.config import load_yaml_config, project_root

    live = load_yaml_config(project_root() / "config.yaml")
    example = load_yaml_config(project_root() / "config.example.yaml")
    assert set(example) == set(live)
    assert is_loopback_host(example["server"]["host"])
    assert example["security"]["auth"]["enabled"] is False
