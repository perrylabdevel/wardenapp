from __future__ import annotations

from unittest.mock import patch

import pytest

from app.server_process import (
    PortInUseError,
    ensure_port_available,
    is_argos_importer_process,
)


def test_is_argos_importer_process_matches_command_line() -> None:
    with patch("app.server_process.get_process_command_line", return_value="python -m app.main"):
        assert is_argos_importer_process(1234) is True


def test_is_argos_importer_process_rejects_other_apps() -> None:
    with patch("app.server_process.get_process_command_line", return_value="python other.py"):
        assert is_argos_importer_process(1234) is False


def test_ensure_port_available_raises_for_foreign_process() -> None:
    with (
        patch("app.server_process.get_listener_pid", return_value=999),
        patch("app.server_process.is_argos_importer_process", return_value=False),
        patch("app.server_process.get_process_command_line", return_value="other.exe"),
    ):
        with pytest.raises(PortInUseError) as exc:
            ensure_port_available("127.0.0.1", 8080, auto_stop_existing=True)
        assert exc.value.pid == 999


def test_ensure_port_available_stops_previous_instance() -> None:
    with (
        patch("app.server_process.get_listener_pid", side_effect=[1234, None]),
        patch("app.server_process.is_argos_importer_process", return_value=True),
        patch("app.server_process.stop_process", return_value=True) as stop_mock,
    ):
        stopped = ensure_port_available("127.0.0.1", 8080, auto_stop_existing=True)
        assert stopped == 1234
        stop_mock.assert_called_once_with(1234)
