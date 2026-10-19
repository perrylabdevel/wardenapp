from __future__ import annotations

import pytest

from app.config_store import apply_editable_updates, get_editable_settings


def test_save_preserves_operator_comments_quotes_and_unmodified_lists(tmp_path):
    from app.config import load_yaml_config
    from app.config_store import save_yaml_config

    target = tmp_path / "config.yaml"
    target.write_text(
        '# Install notes\nserver:\n  host: "127.0.0.1"  # binding\n'
        '  port: 8081  # nginx port\n'
        'security:\n  web:\n    trusted_hosts:\n      - localhost  # local health\n',
        encoding="utf-8",
    )
    config = load_yaml_config(target)
    config["server"]["port"] = 8083
    config["new_setting"] = True
    save_yaml_config(config, target)

    assert load_yaml_config(target) == config
    saved = target.read_text(encoding="utf-8")
    for marker in ('# Install notes', '"127.0.0.1"', '# binding', '# nginx port', '# local health'):
        assert marker in saved


def test_save_creates_a_new_config_and_handles_an_empty_document(tmp_path):
    from app.config import load_yaml_config
    from app.config_store import save_yaml_config

    target = tmp_path / "config.yaml"
    save_yaml_config({"server": {"port": 8081}}, target)
    assert load_yaml_config(target) == {"server": {"port": 8081}}
    target.write_text("# empty install\n", encoding="utf-8")
    save_yaml_config({"server": {"port": 8082}}, target)
    assert load_yaml_config(target) == {"server": {"port": 8082}}


def test_get_editable_settings_includes_batch_flags() -> None:
    settings = get_editable_settings(
        {
            "import": {"allow_mixed_batch": True, "default_batch_mode": "mixed"},
            "ous": {"student": "OU=Students", "staff": "OU=Staff"},
        }
    )
    assert settings["import.allow_mixed_batch"] is True
    assert settings["import.default_batch_mode"] == "mixed"


def test_apply_editable_updates_merges_nested_paths() -> None:
    base = {"ous": {"student": "OU=Old", "staff": "OU=Staff"}, "domains": {"student": "mvsu.edu"}}
    merged, changed = apply_editable_updates(
        base,
        {
            "ous.student": "OU=New Students,DC=mvsu,DC=edu",
            "domains.staff": "staff.mvsu.edu",
        },
    )
    assert merged["ous"]["student"] == "OU=New Students,DC=mvsu,DC=edu"
    assert "ous.student" in changed
    assert merged["domains"]["staff"] == "staff.mvsu.edu"
    assert "domains.staff" in changed


def test_apply_editable_updates_cloud_alias_batch_cap() -> None:
    merged, changed = apply_editable_updates(
        {"ad_audit": {"cloud_alias": {"batch_max": 50, "stop_after_failures": 5}}},
        {"ad_audit.cloud_alias.batch_max": 25},
    )
    assert merged["ad_audit"]["cloud_alias"]["batch_max"] == 25
    assert "ad_audit.cloud_alias.batch_max" in changed


def test_apply_editable_updates_rejects_unknown_keys() -> None:
    with pytest.raises(ValueError, match="Unsupported settings"):
        apply_editable_updates({}, {"ad.port": 389})


def test_apply_editable_updates_skips_empty_optional_values() -> None:
    base = {"reports": {"retention_max_jobs": 200}}
    merged, changed = apply_editable_updates(base, {"reports.retention_max_age_days": ""})
    assert merged == base
    assert changed == []


def test_apply_editable_updates_non_person_list_from_text() -> None:
    merged, changed = apply_editable_updates(
        {"ad_audit": {"non_person": {"sam_denylist": ["AAD"]}}},
        {"ad_audit.non_person.sam_denylist": "AAD, ILS_ANONYMOUS_USER\nSQLService"},
    )
    assert merged["ad_audit"]["non_person"]["sam_denylist"] == [
        "AAD",
        "ILS_ANONYMOUS_USER",
        "SQLService",
    ]
    assert "ad_audit.non_person.sam_denylist" in changed


def test_apply_editable_updates_non_person_list_passthrough() -> None:
    merged, _changed = apply_editable_updates(
        {}, {"ad_audit.non_person.allowlist": ["erin.hartley", " guid-1 "]}
    )
    assert merged["ad_audit"]["non_person"]["allowlist"] == ["erin.hartley", "guid-1"]


def test_apply_editable_updates_rejects_bad_non_person_mode() -> None:
    with pytest.raises(ValueError, match="non_person.mode"):
        apply_editable_updates({}, {"ad_audit.non_person.mode": "drop"})


# ---------------------------------------------------------------------------
# notifications.password_reset_url
# ---------------------------------------------------------------------------


def test_password_reset_url_defaults_to_the_microsoft_portal():
    from app.config_store import DEFAULT_PASSWORD_RESET_URL, password_reset_url

    assert password_reset_url({}) == DEFAULT_PASSWORD_RESET_URL
    assert password_reset_url({"notifications": {}}) == DEFAULT_PASSWORD_RESET_URL


def test_an_explicitly_empty_password_reset_url_is_honoured():
    """Empty is a tenant saying SSPR is not enabled here. Falling back to the
    default would send people to a page they cannot complete."""
    from app.config_store import password_reset_url

    assert password_reset_url({"notifications": {"password_reset_url": ""}}) == ""
    assert password_reset_url({"notifications": {"password_reset_url": None}}) == ""


def test_a_configured_password_reset_url_is_trimmed():
    from app.config_store import password_reset_url

    config = {"notifications": {"password_reset_url": "  https://password.mvsu.edu  "}}
    assert password_reset_url(config) == "https://password.mvsu.edu"


# ---------------------------------------------------------------------------
# the admin confirmation-suppression toggle
# ---------------------------------------------------------------------------


def test_confirmation_suppression_is_off_when_the_config_says_nothing() -> None:
    """The default has to be the safe pole. An install that has never heard of
    this setting must keep its consent dialogs."""
    assert get_editable_settings({})["confirmations.suppress_for_admins"] is False


def test_confirmation_suppression_round_trips_through_the_settings_form() -> None:
    merged, changed = apply_editable_updates(
        {"confirmations": {"suppress_for_admins": False}},
        {"confirmations.suppress_for_admins": True},
    )
    assert merged["confirmations"]["suppress_for_admins"] is True
    assert "confirmations.suppress_for_admins" in changed


def test_confirmation_suppression_can_be_turned_back_off() -> None:
    """The direction that matters. `apply_editable_updates` skips empty values,
    and a False that read as empty would make this a one-way switch."""
    merged, changed = apply_editable_updates(
        {"confirmations": {"suppress_for_admins": True}},
        {"confirmations.suppress_for_admins": False},
    )
    assert merged["confirmations"]["suppress_for_admins"] is False
    assert "confirmations.suppress_for_admins" in changed


def test_confirmation_suppression_is_not_a_per_operator_preference() -> None:
    """It widens what an operator may do without stopping to read, and the
    preference store's whole rule is that a preference may only narrow. It
    belongs in config.yaml behind settings.manage, and nowhere else."""
    from app.preferences.store import PREFERENCE_PATHS

    assert "confirmations.suppress_for_admins" not in PREFERENCE_PATHS
