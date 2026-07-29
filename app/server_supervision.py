"""How this process is supervised, and therefore how it may be restarted.

Warden used to restart itself: spawn a detached helper, kill the server, start a
replacement. That works when the process owns its own lifecycle and fails badly
when it does not. Under WinSW the wrapper restarts the process whenever it exits
unexpectedly, so killing ourselves starts a race between our replacement and the
service manager's, over a port whose loser kills the winner rather than backing
off — and if ours wins it is an orphan the service no longer manages.

So the rule is: **ask whoever supervises us**. This module works out who that is
and refuses to guess when it cannot tell, because a wrong guess restarts
production in a way nobody can observe.

See docs/FUTURE-SERVER-RESTART.md.
"""

from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: WinSW-managed Windows service. Set by the service definition.
MODE_WINSW = "winsw"
#: systemd unit. Not used at MVSU today; the seam exists so a Linux deployment
#: does not have to rediscover this whole problem.
MODE_SYSTEMD = "systemd"
#: Run directly from a terminal — the only mode where we own our own lifecycle.
MODE_BARE = "bare"


@dataclass(frozen=True)
class Supervision:
    mode: str
    #: Service/unit name, when the supervisor has one.
    service_id: str = ""
    #: Path to the WinSW wrapper executable, when it can be located.
    wrapper_path: str = ""
    #: Operator-facing explanation of why a restart is or is not possible.
    detail: str = ""

    @property
    def can_restart(self) -> bool:
        if self.mode == MODE_WINSW:
            return bool(self.wrapper_path)
        return self.mode in {MODE_SYSTEMD, MODE_BARE}

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "service_id": self.service_id,
            "can_restart": self.can_restart,
            "detail": self.detail,
        }


def _winsw_wrapper_path(service_id: str, environ: dict[str, str] | Any) -> str:
    """Locate <ServiceId>.exe, which WinSW leaves beside its own files.

    WINSW_EXECUTABLE_PATH is set by newer WinSW versions; the install script also
    sets WARDEN_SERVICE_ROOT so an older wrapper still resolves.
    """
    explicit = (environ.get("WINSW_EXECUTABLE_PATH") or "").strip()
    if explicit and Path(explicit).exists():
        return explicit
    root = (environ.get("WARDEN_SERVICE_ROOT") or "").strip()
    if root:
        candidate = Path(root) / f"{service_id}.exe"
        if candidate.exists():
            return str(candidate)
    return ""


def detect_supervision(env: dict[str, str] | None = None) -> Supervision:
    """Work out who is responsible for restarting this process."""
    environ = os.environ if env is None else env

    service_id = (environ.get("WINSW_SERVICE_ID") or "").strip()
    if service_id:
        wrapper = _winsw_wrapper_path(service_id, environ)
        if wrapper:
            return Supervision(
                mode=MODE_WINSW,
                service_id=service_id,
                wrapper_path=wrapper,
                detail=f"Managed by the {service_id} Windows service.",
            )
        return Supervision(
            mode=MODE_WINSW,
            service_id=service_id,
            detail=(
                f"Managed by the {service_id} Windows service, but its wrapper executable "
                "could not be found. Restart it with: "
                f"Manage-WardenService.ps1 -Action Restart -ServiceId {service_id}"
            ),
        )

    # systemd exports these to every unit it starts.
    unit = (environ.get("WARDEN_SYSTEMD_UNIT") or "").strip()
    if unit and (environ.get("INVOCATION_ID") or environ.get("JOURNAL_STREAM")):
        return Supervision(
            mode=MODE_SYSTEMD,
            service_id=unit,
            detail=f"Managed by systemd unit {unit}.",
        )

    return Supervision(
        mode=MODE_BARE,
        detail="Running directly, not under a service manager.",
    )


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


def request_supervisor_restart(supervision: Supervision) -> dict[str, Any]:
    """Hand the restart to the service manager. Never stops this process itself.

    WinSW's ``restart!`` verb exists precisely for this: it tells the wrapper to
    cycle the service from inside the managed process, so the stop is deliberate
    rather than a failure, ``onfailure`` never fires, nothing else races us for
    the port, and the replacement is a properly managed child.

    The distinction that matters: this function must not call ``stop_server`` or
    spawn a replacement. Doing either is what created the port fight.
    """
    if supervision.mode == MODE_WINSW:
        proc = subprocess.Popen(
            [supervision.wrapper_path, "restart!"],
            **_detached_popen_kwargs(),
        )
        return {"strategy": "winsw-restart", "helper_pid": proc.pid}

    if supervision.mode == MODE_SYSTEMD:
        proc = subprocess.Popen(
            ["systemctl", "restart", supervision.service_id],
            **_detached_popen_kwargs(),
        )
        return {"strategy": "systemctl-restart", "helper_pid": proc.pid}

    raise ValueError(f"{supervision.mode} has no service manager to ask")
