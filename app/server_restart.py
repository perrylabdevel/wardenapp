"""Detached supervisor: stop Warden and start a fresh process."""

from __future__ import annotations

import argparse
import os
import platform
import subprocess
import sys
import time
from typing import Any

from app.config import load_yaml_config, project_root
from app.server_process import stop_server


def _detached_popen_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if platform.system() == "Windows":
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


def spawn_server_process() -> subprocess.Popen[Any]:
    root = project_root()
    return subprocess.Popen(
        [sys.executable, "-m", "app.main"],
        cwd=str(root),
        **_detached_popen_kwargs(),
    )


def run_restart(*, delay_seconds: float = 1.5) -> None:
    time.sleep(max(0.0, delay_seconds))
    config = load_yaml_config(project_root() / "config.yaml")
    # No tree kill: this supervisor was spawned by the server it is stopping, so
    # /T would include it and the replacement would never be started.
    stop_server(config, include_children=False)
    time.sleep(0.5)
    spawn_server_process()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Restart Warden in a new process")
    parser.add_argument(
        "--delay",
        type=float,
        default=1.5,
        help="Seconds to wait before stopping the current instance (default: 1.5)",
    )
    args = parser.parse_args(argv)
    run_restart(delay_seconds=args.delay)


if __name__ == "__main__":
    main()
