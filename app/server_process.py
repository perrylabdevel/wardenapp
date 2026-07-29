from __future__ import annotations

import os
import platform
import signal
import subprocess
import time
from pathlib import Path


class PortInUseError(RuntimeError):
    def __init__(self, host: str, port: int, pid: int | None, command_line: str = "") -> None:
        self.host = host
        self.port = port
        self.pid = pid
        self.command_line = command_line
        hint = f"taskkill //F //PID {pid}" if pid and platform.system() == "Windows" else f"kill {pid}"
        message = (
            f"Port {host}:{port} is already in use"
            + (f" by PID {pid}" if pid else "")
            + (f" ({command_line})" if command_line else "")
            + f". Stop it with: {hint}\n"
            + "Or run: python -m app.main stop"
        )
        super().__init__(message)


def pid_file_path(config: dict) -> Path:
    rel = config.get("server", {}).get("pid_file", "data/server.pid")
    from app.config import project_root

    return project_root() / rel


def get_listener_pid(port: int, host: str = "127.0.0.1") -> int | None:
    system = platform.system()
    if system == "Windows":
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in result.stdout.splitlines():
            if "LISTENING" not in line:
                continue
            if f":{port}" not in line:
                continue
            if host not in line and "0.0.0.0" not in line and "[::]" not in line:
                continue
            parts = line.split()
            try:
                return int(parts[-1])
            except (ValueError, IndexError):
                continue
        return None

    result = subprocess.run(
        ["lsof", "-ti", f"tcp:{port}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    first = result.stdout.strip().splitlines()[0].strip()
    return int(first)


def get_process_command_line(pid: int) -> str:
    if pid <= 0:
        return ""
    system = platform.system()
    try:
        if system == "Windows":
            result = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            return (result.stdout or "").strip()
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            check=False,
        )
        return (result.stdout or "").strip()
    except OSError:
        return ""


def is_warden_process(pid: int) -> bool:
    if pid == os.getpid():
        return True
    command_line = get_process_command_line(pid).lower()
    if not command_line:
        return False
    markers = (
        "app.main",
        "warden",
        # Legacy checkout directory name — keep until the repo/folder is renamed
        # so upgrades still recognize an already-running instance.
        "argos-ad-importer",
        "uvicorn",
    )
    return any(marker in command_line for marker in markers)


def process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if platform.system() == "Windows":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in result.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def stop_process(pid: int, *, wait_seconds: float = 3.0, include_children: bool = True) -> bool:
    """Stop a process, optionally taking its children with it.

    `include_children` maps to taskkill's /T, which walks descendants. The
    restart supervisor must pass False: it is spawned *by* the server, so it is
    one of those descendants, and a tree kill would terminate the supervisor
    partway through the restart it is performing.
    """
    if not process_exists(pid):
        return False
    if platform.system() == "Windows":
        tree = ["/T"] if include_children else []
        subprocess.run(["taskkill", "/PID", str(pid), *tree], capture_output=True, check=False)
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if not process_exists(pid):
                return True
            time.sleep(0.2)
        subprocess.run(
            ["taskkill", "/PID", str(pid), *tree, "/F"], capture_output=True, check=False
        )
        return not process_exists(pid)
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if not process_exists(pid):
            return True
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return False
    return not process_exists(pid)


def read_pid_file(path: Path) -> int | None:
    if not path.exists():
        return None
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except ValueError:
        return None


def write_pid_file(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(pid), encoding="utf-8")


def remove_pid_file(path: Path) -> None:
    if path.exists():
        path.unlink()


def ensure_port_available(host: str, port: int, *, auto_stop_existing: bool) -> int | None:
    """Return PID of stopped process, if any."""
    pid = get_listener_pid(port, host)
    if pid is None:
        return None
    if not auto_stop_existing or not is_warden_process(pid):
        raise PortInUseError(host, port, pid, get_process_command_line(pid))
    stop_process(pid)
    time.sleep(0.5)
    if get_listener_pid(port, host) is not None:
        raise PortInUseError(host, port, pid, "port still in use after stopping previous instance")
    return pid


def stop_server(config: dict, *, include_children: bool = True) -> bool:
    server = config.get("server", {})
    host = server.get("host", "127.0.0.1")
    port = server.get("port", 8080)
    pid_path = pid_file_path(config)
    stopped = False

    file_pid = read_pid_file(pid_path)
    if file_pid is not None and process_exists(file_pid):
        stopped = stop_process(file_pid, include_children=include_children) or stopped
    remove_pid_file(pid_path)

    listener_pid = get_listener_pid(port, host)
    if listener_pid is not None and is_warden_process(listener_pid):
        stopped = stop_process(listener_pid, include_children=include_children) or stopped

    return stopped


def server_status(config: dict) -> dict[str, str | int | bool | None]:
    server = config.get("server", {})
    host = server.get("host", "127.0.0.1")
    port = server.get("port", 8080)
    pid_path = pid_file_path(config)
    file_pid = read_pid_file(pid_path)
    listener_pid = get_listener_pid(port, host)
    return {
        "host": host,
        "port": port,
        "pid_file": str(file_pid) if file_pid else None,
        "listener_pid": listener_pid,
        "listener_command": get_process_command_line(listener_pid) if listener_pid else "",
        "running": listener_pid is not None and is_warden_process(listener_pid),
    }


def schedule_server_restart(
    config: dict,
    *,
    delay_seconds: float = 1.5,
) -> dict[str, str | int | float]:
    """Spawn a detached supervisor that stops this instance and starts a new one."""
    import sys

    from app.config import project_root

    root = project_root()
    cmd = [
        sys.executable,
        "-m",
        "app.server_restart",
        "--delay",
        str(delay_seconds),
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **(
            {
                "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
            }
            if platform.system() == "Windows"
            else {"start_new_session": True}
        ),
    )
    server = config.get("server", {})
    return {
        "supervisor_pid": proc.pid,
        "delay_seconds": delay_seconds,
        "host": server.get("host", "127.0.0.1"),
        "port": int(server.get("port", 8080)),
        "current_pid": os.getpid(),
    }
