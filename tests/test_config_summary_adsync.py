"""The config summary contract the import UI depends on.

`adsync.enabled` decides whether the live-import activity pane offers an AD
Connect sync step at all. If it stops being published the UI silently treats
sync as unavailable everywhere, so it is pinned here rather than left to the
frontend to discover at runtime.
"""

from __future__ import annotations

from typing import Any

from app.services.import_service import ImportService


def summary_for(config: dict[str, Any]) -> dict[str, Any]:
    service = ImportService.__new__(ImportService)
    service.config = config

    class _Settings:
        azure_tenant_id = ""
        azure_client_id = ""
        azure_client_secret = ""

    service.settings = _Settings()
    return service.get_config_summary()


BASE: dict[str, Any] = {
    "ad": {"base_dn": "DC=mvsu,DC=edu"},
    "ad_audit": {},
    "licensing": {},
    "paths": {"audit": "data/audit"},
}


def test_summary_publishes_whether_ad_sync_is_enabled() -> None:
    summary = summary_for({**BASE, "adsync": {"enabled": True, "auto_sync_after_import": True}})
    assert summary["adsync"]["enabled"] is True
    assert summary["adsync"]["auto_sync_after_import"] is True


def test_summary_reports_ad_sync_disabled() -> None:
    summary = summary_for({**BASE, "adsync": {"enabled": False, "auto_sync_after_import": False}})
    assert summary["adsync"]["enabled"] is False


def test_ad_sync_defaults_to_disabled_when_unconfigured() -> None:
    """An install with no adsync block must not be offered a sync step."""
    summary = summary_for({**BASE, "adsync": {}})
    assert summary["adsync"]["enabled"] is False
    assert summary["adsync"]["auto_sync_after_import"] is False


def test_auto_sync_can_be_off_while_sync_is_available() -> None:
    """The two are independent: sync exists, it just does not start on its own.

    This is the case the operator drives with the checkbox, and the one where the
    pane should still be willing to show a sync phase.
    """
    summary = summary_for({**BASE, "adsync": {"enabled": True, "auto_sync_after_import": False}})
    assert summary["adsync"]["enabled"] is True
    assert summary["adsync"]["auto_sync_after_import"] is False


def test_summary_publishes_the_confirmation_suppression_switch() -> None:
    """The browser cannot read config.yaml, so this field is the only way it
    learns whether an admin's consent dialogs are turned off."""
    summary = summary_for({**BASE, "confirmations": {"suppress_for_admins": True}})
    assert summary["confirmations"]["suppress_for_admins"] is True


def test_summary_defaults_confirmation_suppression_to_off() -> None:
    """An install with no `confirmations` block keeps its dialogs. This is the
    field's safe pole and the one worth pinning: a missing key that published as
    truthy would silently disarm every consent dialog in the app."""
    assert summary_for(BASE)["confirmations"]["suppress_for_admins"] is False
