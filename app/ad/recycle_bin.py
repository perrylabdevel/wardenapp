"""AD Recycle Bin PowerShell — status probe and Restore-ADObject via WinRM."""

from __future__ import annotations

import json
import platform
from typing import Any

from app.ad.sync import AdSyncError, _run_powershell, _winrm_invoke_script


class RecycleBinError(Exception):
    pass


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_recycle_bin_status_script() -> str:
    return """
$ErrorActionPreference = 'Stop'
Import-Module ActiveDirectory -ErrorAction Stop
$feature = Get-ADOptionalFeature -Filter 'Name -like "Recycle Bin Feature"' -ErrorAction SilentlyContinue
if (-not $feature) {
    [PSCustomObject]@{
        enabled = $false
        scopes = @()
        message = 'Recycle Bin Feature optional feature was not found on this forest.'
    } | ConvertTo-Json -Compress
    exit 0
}
[PSCustomObject]@{
    enabled = [bool]($feature.EnabledScopes)
    scopes = @($feature.EnabledScopes)
    message = if ($feature.EnabledScopes) { 'AD Recycle Bin is enabled for the forest.' } else { 'AD Recycle Bin is not enabled.' }
} | ConvertTo-Json -Compress
"""


def build_restore_ad_object_script(object_guid: str, *, server: str = "") -> str:
    guid_q = _ps_quote(object_guid.strip())
    server_arg = ""
    if server.strip():
        server_arg = f" -Server {_ps_quote(server.strip())}"
    return f"""
$ErrorActionPreference = 'Stop'
Import-Module ActiveDirectory -ErrorAction Stop
Restore-ADObject -Identity {guid_q}{server_arg} -ErrorAction Stop
Write-Output 'RESTORED'
"""


def run_recycle_script(
    script: str,
    *,
    recycle_config: dict[str, Any],
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run a recycle-bin script locally or over WinRM."""
    if platform.system() != "Windows":
        raise RecycleBinError("AD Recycle Bin PowerShell can only run from Windows.")

    execution = str(recycle_config.get("execution", "winrm")).lower()
    powershell_path = str(recycle_config.get("powershell_path", "powershell.exe"))
    timeout_seconds = int(recycle_config.get("timeout_seconds", 120))

    if execution == "winrm":
        remote = (
            recycle_config.get("winrm_host")
            or (adsync_config or {}).get("winrm_host")
            or recycle_config.get("host")
        )
        if not remote:
            raise RecycleBinError(
                "ad_audit.recycle_bin.winrm_host is not configured (or adsync.winrm_host as fallback)."
            )
        try:
            completed = _winrm_invoke_script(
                str(remote),
                script,
                powershell_path=powershell_path,
                timeout_seconds=timeout_seconds,
                bind_user=bind_user,
                bind_password=bind_password,
                adsync=adsync_config or {},
            )
        except AdSyncError as exc:
            raise RecycleBinError(str(exc)) from exc
        target = str(remote)
    elif execution == "local":
        try:
            completed = _run_powershell(
                script,
                powershell_path=powershell_path,
                timeout_seconds=timeout_seconds,
            )
        except AdSyncError as exc:
            raise RecycleBinError(str(exc)) from exc
        target = "local"
    else:
        raise RecycleBinError(
            f"ad_audit.recycle_bin.execution is '{execution}' — set to 'winrm' or 'local'."
        )

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        raise RecycleBinError(stderr or stdout or f"Script failed with exit code {completed.returncode}.")
    return {"target": target, "execution": execution, "output": stdout}


def read_recycle_bin_status(
    *,
    recycle_config: dict[str, Any],
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = run_recycle_script(
        build_recycle_bin_status_script(),
        recycle_config=recycle_config,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
    )
    try:
        payload = json.loads(result.get("output") or "{}")
    except json.JSONDecodeError as exc:
        raise RecycleBinError(f"Recycle bin status reply was not JSON: {result.get('output')}") from exc
    if not isinstance(payload, dict):
        raise RecycleBinError("Recycle bin status reply was not an object.")
    return {
        **payload,
        "target": result.get("target"),
        "execution": result.get("execution"),
    }


def restore_ad_object(
    object_guid: str,
    *,
    recycle_config: dict[str, Any],
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
    server: str = "",
) -> dict[str, Any]:
    guid = (object_guid or "").strip()
    if not guid:
        raise RecycleBinError("object_guid is required to restore a deleted AD object.")
    result = run_recycle_script(
        build_restore_ad_object_script(guid, server=server),
        recycle_config=recycle_config,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
    )
    return result
