from __future__ import annotations

from unittest.mock import patch

import pytest

from app.server_process import (
    PortInUseError,
    ensure_port_available,
    is_warden_process,
)


def test_is_warden_process_matches_command_line() -> None:
    with patch("app.server_process.get_process_command_line", return_value="python -m app.main"):
        assert is_warden_process(1234) is True


def test_is_warden_process_rejects_other_apps() -> None:
    with patch("app.server_process.get_process_command_line", return_value="python other.py"):
        assert is_warden_process(1234) is False


def test_ensure_port_available_raises_for_foreign_process() -> None:
    with (
        patch("app.server_process.get_listener_pid", return_value=999),
        patch("app.server_process.is_warden_process", return_value=False),
        patch("app.server_process.get_process_command_line", return_value="other.exe"),
    ):
        with pytest.raises(PortInUseError) as exc:
            ensure_port_available("127.0.0.1", 8080, auto_stop_existing=True)
        assert exc.value.pid == 999


def test_ensure_port_available_stops_previous_instance() -> None:
    with (
        patch("app.server_process.get_listener_pid", side_effect=[1234, None]),
        patch("app.server_process.is_warden_process", return_value=True),
        patch("app.server_process.stop_process", return_value=True) as stop_mock,
    ):
        stopped = ensure_port_available("127.0.0.1", 8080, auto_stop_existing=True)
        assert stopped == 1234
        stop_mock.assert_called_once_with(1234)


def test_the_suite_never_touches_a_live_instance_pid_file() -> None:
    """Running the tests must not disturb a Warden that is actually serving.

    Five modules build `TestClient(app)` as a context manager, which runs the
    real lifespan: startup writes the pid file, shutdown removes it. Pointed at
    the configured `data/server.pid`, that overwrites a running instance's pid
    with the test runner's and then deletes it — leaving `server_status`
    reporting the live server as down. `tests/conftest.py` redirects the path;
    this asserts the redirection is actually in force.
    """
    import app.main as main
    from app.config import project_root

    resolved = main.pid_file_path({"server": {"pid_file": "data/server.pid"}}).resolve()
    assert not resolved.is_relative_to(project_root() / "data"), (
        f"tests would write a pid file into the repo's data directory: {resolved}"
    )
