from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.server_supervision import (
    MODE_BARE,
    MODE_SYSTEMD,
    MODE_WINSW,
    Supervision,
    detect_supervision,
    request_supervisor_restart,
)


def _env(**values: str) -> dict[str, str]:
    return values


# --- detection -------------------------------------------------------------


def test_bare_process_when_nothing_supervises_us() -> None:
    result = detect_supervision(_env())
    assert result.mode == MODE_BARE
    assert result.can_restart is True


def test_winsw_detected_from_the_service_definition(tmp_path) -> None:
    wrapper = tmp_path / "Warden.exe"
    wrapper.write_text("", encoding="utf-8")
    result = detect_supervision(
        _env(WINSW_SERVICE_ID="Warden", WARDEN_SERVICE_ROOT=str(tmp_path))
    )
    assert result.mode == MODE_WINSW
    assert result.service_id == "Warden"
    assert result.wrapper_path == str(wrapper)
    assert result.can_restart is True


def test_winsw_side_by_side_instance_resolves_its_own_wrapper(tmp_path) -> None:
    """Install-WardenService.ps1 supports several instances; each has its own exe."""
    wrapper = tmp_path / "WardenNext.exe"
    wrapper.write_text("", encoding="utf-8")
    result = detect_supervision(
        _env(WINSW_SERVICE_ID="WardenNext", WARDEN_SERVICE_ROOT=str(tmp_path))
    )
    assert result.wrapper_path == str(wrapper)


def test_winsw_with_no_locatable_wrapper_refuses_and_names_the_command() -> None:
    """Better to send the operator to the script than to guess at a restart."""
    result = detect_supervision(_env(WINSW_SERVICE_ID="Warden"))
    assert result.mode == MODE_WINSW
    assert result.can_restart is False
    assert "Manage-WardenService.ps1" in result.detail
    assert "Warden" in result.detail


def test_winsw_executable_path_is_preferred_when_set(tmp_path) -> None:
    explicit = tmp_path / "custom.exe"
    explicit.write_text("", encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "Warden.exe").write_text("", encoding="utf-8")
    result = detect_supervision(
        _env(
            WINSW_SERVICE_ID="Warden",
            WINSW_EXECUTABLE_PATH=str(explicit),
            WARDEN_SERVICE_ROOT=str(other),
        )
    )
    assert result.wrapper_path == str(explicit)


def test_systemd_needs_both_the_unit_and_a_systemd_marker() -> None:
    assert detect_supervision(_env(WARDEN_SYSTEMD_UNIT="warden")).mode == MODE_BARE
    result = detect_supervision(_env(WARDEN_SYSTEMD_UNIT="warden", INVOCATION_ID="abc"))
    assert result.mode == MODE_SYSTEMD
    assert result.service_id == "warden"


def test_a_service_manager_wins_over_bare_detection(tmp_path) -> None:
    wrapper = tmp_path / "Warden.exe"
    wrapper.write_text("", encoding="utf-8")
    result = detect_supervision(
        _env(
            WINSW_SERVICE_ID="Warden",
            WARDEN_SERVICE_ROOT=str(tmp_path),
            WARDEN_SYSTEMD_UNIT="warden",
            INVOCATION_ID="abc",
        )
    )
    assert result.mode == MODE_WINSW


# --- restart routing -------------------------------------------------------


def test_winsw_restart_asks_the_wrapper_and_stops_nothing_itself() -> None:
    """The defect that broke this feature: never stop or respawn under a manager.

    Killing ourselves makes WinSW's <onfailure> restart fire at the same time as
    our own replacement, and the two race for the port.
    """
    supervision = Supervision(mode=MODE_WINSW, service_id="Warden", wrapper_path=r"C:\S\Warden.exe")
    with (
        patch("app.server_supervision.subprocess.Popen") as popen,
        patch("app.server_process.stop_server") as stop_server,
        patch("app.server_restart.spawn_server_process") as spawn,
    ):
        popen.return_value = MagicMock(pid=4321)
        info = request_supervisor_restart(supervision)

    assert popen.call_args.args[0] == [r"C:\S\Warden.exe", "restart!"]
    assert info == {"strategy": "winsw-restart", "helper_pid": 4321}
    stop_server.assert_not_called()
    spawn.assert_not_called()


def test_systemd_restart_delegates_to_systemctl() -> None:
    supervision = Supervision(mode=MODE_SYSTEMD, service_id="warden")
    with patch("app.server_supervision.subprocess.Popen") as popen:
        popen.return_value = MagicMock(pid=99)
        request_supervisor_restart(supervision)
    assert popen.call_args.args[0] == ["systemctl", "restart", "warden"]


def test_bare_mode_has_no_supervisor_to_ask() -> None:
    with pytest.raises(ValueError, match="no service manager"):
        request_supervisor_restart(Supervision(mode=MODE_BARE))


def test_the_restart_helper_is_detached() -> None:
    """It has to outlive the process it is restarting."""
    supervision = Supervision(mode=MODE_SYSTEMD, service_id="warden")
    with patch("app.server_supervision.subprocess.Popen") as popen:
        popen.return_value = MagicMock(pid=1)
        request_supervisor_restart(supervision)
    kwargs = popen.call_args.kwargs
    assert kwargs["close_fds"] is True
    assert "start_new_session" in kwargs or "creationflags" in kwargs
