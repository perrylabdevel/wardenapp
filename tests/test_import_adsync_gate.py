"""POST /import must not block on AD sync during staged create-only step."""

from app.api.routes import should_run_adsync_on_import


def test_staged_create_only_skips_server_sync_even_when_auto_sync_enabled():
    assert not should_run_adsync_on_import(
        dry_run=False,
        run_adsync=False,
        assign_license=False,
        auto_sync_after_import=True,
    )


def test_explicit_run_adsync_runs_sync():
    assert should_run_adsync_on_import(
        dry_run=False,
        run_adsync=True,
        assign_license=False,
        auto_sync_after_import=False,
    )


def test_combined_import_with_license_and_auto_sync():
    assert should_run_adsync_on_import(
        dry_run=False,
        run_adsync=False,
        assign_license=True,
        auto_sync_after_import=True,
    )


def test_dry_run_never_syncs():
    assert not should_run_adsync_on_import(
        dry_run=True,
        run_adsync=True,
        assign_license=True,
        auto_sync_after_import=True,
    )
