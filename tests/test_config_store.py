from __future__ import annotations

import pytest

from app.config_store import apply_editable_updates, get_editable_settings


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
