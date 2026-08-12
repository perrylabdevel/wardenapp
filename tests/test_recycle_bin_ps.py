from __future__ import annotations

from app.ad.recycle_bin import (
    _normalize_guid,
    _recycle_winrm_adsync,
    _resolve_winrm_host,
    build_recycle_bin_status_script,
    build_restore_ad_object_script,
)


def test_recycle_bin_scripts_are_ascii_only() -> None:
    scripts = {
        "status": build_recycle_bin_status_script(),
        "restore": build_restore_ad_object_script("11111111-2222-3333-4444-555555555555"),
    }
    offenders = {
        name: sorted({char for char in script if ord(char) > 127})
        for name, script in scripts.items()
    }
    assert not any(offenders.values()), offenders


def test_restore_script_contains_guid() -> None:
    script = build_restore_ad_object_script("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", server="dc1")
    assert "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee" in script
    assert "Restore-ADObject" in script
    assert "-Server" in script


def test_normalize_guid_strips_braces() -> None:
    assert _normalize_guid("{aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee}") == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def test_resolve_winrm_host_prefers_dc_before_sync_host() -> None:
    recycle = {}
    adsync = {"winrm_host": "MVSU-AZURE.mvsu.edu"}
    ad = {"servers": [{"host": "MVSU-DC6.mvsu.edu"}]}
    assert _resolve_winrm_host(recycle, adsync, ad) == "MVSU-DC6.mvsu.edu"


def test_recycle_winrm_adsync_disables_scheduled_task_by_default() -> None:
    effective = _recycle_winrm_adsync({}, {"winrm_scheduled_task": True, "winrm_configuration_name": "WardenSync"}, "MVSU-DC6.mvsu.edu")
    assert effective["winrm_scheduled_task"] is False
    assert effective["winrm_configuration_name"] == ""

