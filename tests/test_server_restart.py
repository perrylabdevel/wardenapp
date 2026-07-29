from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.server_process import schedule_server_restart


def test_schedule_server_restart_spawns_detached_supervisor() -> None:
    config = {"server": {"host": "0.0.0.0", "port": 8080}}
    with (
        patch("app.server_process.subprocess.Popen") as popen_mock,
        patch("app.server_process.os.getpid", return_value=4242),
        patch("app.config.project_root", return_value=MagicMock(__str__=lambda self: "/proj")),
    ):
        popen_mock.return_value = MagicMock(pid=9999)
        info = schedule_server_restart(config, delay_seconds=2.0)

    popen_mock.assert_called_once()
    cmd = popen_mock.call_args.args[0]
    assert cmd[1:5] == ["-m", "app.server_restart", "--delay", "2.0"]
    assert info["current_pid"] == 4242
    assert info["supervisor_pid"] == 9999
    assert info["port"] == 8080


def test_run_restart_stops_then_starts() -> None:
    with (
        patch("app.server_restart.time.sleep") as sleep_mock,
        patch("app.server_restart.stop_server") as stop_mock,
        patch("app.server_restart.spawn_server_process") as start_mock,
        patch("app.server_restart.load_yaml_config", return_value={"server": {}}),
    ):
        from app.server_restart import run_restart

        run_restart(delay_seconds=1.5)

    stop_mock.assert_called_once()
    start_mock.assert_called_once()
    assert sleep_mock.call_count >= 2


def test_supervisor_does_not_tree_kill_itself() -> None:
    """The supervisor is a child of the server, so /T would include it.

    A tree kill terminated the supervisor partway through, before it could start
    the replacement — the restart stopped Warden and never brought it back.
    """
    with (
        patch("app.server_restart.time.sleep"),
        patch("app.server_restart.stop_server") as stop_mock,
        patch("app.server_restart.spawn_server_process"),
        patch("app.server_restart.load_yaml_config", return_value={"server": {}}),
    ):
        from app.server_restart import run_restart

        run_restart(delay_seconds=0)

    assert stop_mock.call_args.kwargs["include_children"] is False


def test_stop_process_omits_the_tree_flag_when_asked() -> None:
    from app.server_process import stop_process

    with (
        patch("app.server_process.platform.system", return_value="Windows"),
        patch("app.server_process.process_exists", side_effect=[True, False]),
        patch("app.server_process.subprocess.run") as run_mock,
    ):
        stop_process(4242, include_children=False)

    assert run_mock.call_args_list[0].args[0] == ["taskkill", "/PID", "4242"]


def test_stop_process_still_takes_children_by_default() -> None:
    from app.server_process import stop_process

    with (
        patch("app.server_process.platform.system", return_value="Windows"),
        patch("app.server_process.process_exists", side_effect=[True, False]),
        patch("app.server_process.subprocess.run") as run_mock,
    ):
        stop_process(4242)

    assert run_mock.call_args_list[0].args[0] == ["taskkill", "/PID", "4242", "/T"]
