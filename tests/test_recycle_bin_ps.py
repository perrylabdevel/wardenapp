from __future__ import annotations

from app.ad.recycle_bin import (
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
