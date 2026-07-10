from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.services.import_service import ImportService


def _sched(
    *,
    in_progress: bool = False,
    next_sync: str = "",
    last_success: str = "",
) -> dict[str, str]:
    return {
        "scheduler": (
            f'{{"SyncCycleInProgress":{str(in_progress).lower()},'
            f'"NextSyncCycleStartTimeInUTC":"{next_sync}",'
            f'"LastSuccessfulSyncCycleStartTime":"{last_success}"}}'
        )
    }


@patch.object(ImportService, "reload_config")
@patch.object(ImportService, "get_adsync_status")
def test_wait_detects_in_progress_cycle(mock_status: MagicMock, _reload: MagicMock) -> None:
    service = ImportService()
    service.config = {
        "adsync": {"wait_for_completion_seconds": 30, "wait_poll_seconds": 0.01},
        "licensing": {},
    }
    mock_status.side_effect = [
        _sched(in_progress=True, next_sync="07/10/2026 19:00:00"),
        _sched(in_progress=False, next_sync="07/10/2026 19:30:00"),
    ]

    result = service.wait_for_adsync_cycle_complete(
        baseline_snapshot={
            "in_progress": False,
            "next_sync_utc": "07/10/2026 19:00:00",
            "last_success": "",
        },
    )

    assert result["status"] == "completed"
    assert result["waited_seconds"] >= 0


@patch.object(ImportService, "reload_config")
@patch.object(ImportService, "get_adsync_status")
def test_wait_detects_next_cycle_reschedule(mock_status: MagicMock, _reload: MagicMock) -> None:
    service = ImportService()
    service.config = {
        "adsync": {"wait_for_completion_seconds": 30, "wait_poll_seconds": 0.01},
        "licensing": {},
    }
    mock_status.side_effect = [
        _sched(in_progress=False, next_sync="07/10/2026 19:30:00"),
    ]

    result = service.wait_for_adsync_cycle_complete(
        baseline_snapshot={
            "in_progress": False,
            "next_sync_utc": "07/10/2026 19:00:00",
            "last_success": "",
        },
    )

    assert result["status"] == "completed"
    assert "19:30:00" in result["last_successful_sync"]


@patch.object(ImportService, "reload_config")
@patch.object(ImportService, "get_adsync_status")
def test_wait_for_adsync_cycle_complete_detects_new_success(mock_status: MagicMock, _reload: MagicMock) -> None:
    service = ImportService()
    service.config = {
        "adsync": {"wait_for_completion_seconds": 30, "wait_poll_seconds": 0.01},
        "licensing": {},
    }
    mock_status.side_effect = [
        _sched(last_success="1/1/2024 10:00:00 AM"),
        _sched(last_success="1/1/2024 10:05:00 AM"),
    ]

    result = service.wait_for_adsync_cycle_complete(baseline_success_time="1/1/2024 10:00:00 AM")

    assert result["status"] == "completed"
    assert "10:05:00" in result["last_successful_sync"]


@patch.object(ImportService, "reload_config")
@patch.object(ImportService, "get_adsync_status")
def test_wait_for_adsync_cycle_complete_times_out(mock_status: MagicMock, _reload: MagicMock) -> None:
    service = ImportService()
    service.config = {
        "adsync": {"wait_for_completion_seconds": 0.05, "wait_poll_seconds": 0.02},
        "licensing": {},
    }
    mock_status.return_value = _sched(in_progress=False, next_sync="07/10/2026 19:00:00")

    result = service.wait_for_adsync_cycle_complete(
        baseline_snapshot={
            "in_progress": False,
            "next_sync_utc": "07/10/2026 19:00:00",
            "last_success": "",
        },
    )

    assert result["status"] == "timeout"
    assert "19:00:00" in result["message"]
