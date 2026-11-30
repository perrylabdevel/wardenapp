"""AD Recycle Bin PowerShell — status probe and Restore-ADObject via WinRM."""

from __future__ import annotations

import json
import platform
import re
from typing import Any

from app.ad.powershell import normalize_guid, ps_quote
from app.ad.sync import AdSyncError, _run_powershell, _winrm_invoke_script


class RecycleBinError(Exception):
    pass


def _ps_quote(value: str) -> str:
    # Kept as a name for the call sites; the rules live in app.ad.powershell.
    return ps_quote(value)


def _normalize_guid(guid: str) -> str:
    # Refuses anything that is not a GUID: the value is a request field and
    # goes into Restore-ADObject on a domain controller.
    return normalize_guid(guid)


def _default_dc_host(ad_config: dict[str, Any] | None) -> str:
    servers = (ad_config or {}).get("servers") or []
    if not servers:
        return ""
    return str(servers[0].get("host") or "").strip()


def _resolve_winrm_host(
    recycle_config: dict[str, Any],
    adsync_config: dict[str, Any] | None,
    ad_config: dict[str, Any] | None,
) -> str:
    remote = str(recycle_config.get("winrm_host") or "").strip()
    if not remote:
        remote = _default_dc_host(ad_config)
    if not remote:
        remote = str((adsync_config or {}).get("winrm_host") or "").strip()
    if not remote:
        remote = str(recycle_config.get("host") or "").strip()
    return remote


def _recycle_winrm_adsync(
    recycle_config: dict[str, Any],
    adsync_config: dict[str, Any] | None,
    winrm_host: str,
) -> dict[str, Any]:
    effective = dict(adsync_config or {})
    sync_host = str((adsync_config or {}).get("winrm_host") or "").strip()
    # Tombstone restore needs domain credentials with Reanimate Tombstones rights,
    # not the sync-host scheduled task that runs as LOCAL SYSTEM.
    if "winrm_scheduled_task" in recycle_config:
        effective["winrm_scheduled_task"] = bool(recycle_config["winrm_scheduled_task"])
    else:
        effective["winrm_scheduled_task"] = False
    # WardenSync is registered only on the AD Connect host.
    if "winrm_configuration_name" in recycle_config:
        effective["winrm_configuration_name"] = recycle_config.get("winrm_configuration_name") or ""
    elif winrm_host.casefold() != sync_host.casefold():
        effective["winrm_configuration_name"] = ""
    return effective


def _explain_recycle_failure(message: str) -> str:
    text = (message or "").strip()
    if not text:
        return "AD Recycle Bin PowerShell failed with no output."
    lower = text.casefold()
    if "directory object not found" in lower:
        return (
            "Restore-ADObject could not find that deleted object. Tombstone restore must run "
            "on a domain controller with domain credentials that can see deleted objects — "
            "set ad_audit.recycle_bin.winrm_host to a DC (for example MVSU-DC6.mvsu.edu) and "
            "keep winrm_scheduled_task false. The AD Connect server and its SYSTEM scheduled "
            "task cannot reanimate tombstones."
        )
    if "rejected the client credentials" in lower or "authenticationexception" in lower:
        return (
            "WinRM rejected the restore credentials. AD_BIND_USER (or AD_SYNC_USER when set) "
            "needs rights to reanimate tombstones on the target DC."
        )
    if "cannot find the wardensync session configuration" in lower:
        return (
            "WinRM could not open the WardenSync session on that host. Recycle-bin WinRM should "
            "target a domain controller, not the AD Connect server."
        )
    if "timed out" in lower:
        return (
            f"AD Recycle Bin PowerShell timed out. Increase ad_audit.recycle_bin.timeout_seconds "
            f"or run fewer accounts per batch. PowerShell: {text[:400]}"
        )
    return re.sub(r"\s+", " ", text)[:2000]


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
    guid_q = _ps_quote(_normalize_guid(object_guid))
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
    ad_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run a recycle-bin script locally or over WinRM."""
    if platform.system() != "Windows":
        raise RecycleBinError("AD Recycle Bin PowerShell can only run from Windows.")

    execution = str(recycle_config.get("execution", "winrm")).lower()
    powershell_path = str(recycle_config.get("powershell_path", "powershell.exe"))
    timeout_seconds = int(recycle_config.get("timeout_seconds", 120))

    if execution == "winrm":
        remote = _resolve_winrm_host(recycle_config, adsync_config, ad_config)
        if not remote:
            raise RecycleBinError(
                "ad_audit.recycle_bin.winrm_host is not configured "
                "(or ad.servers[0].host / adsync.winrm_host as fallback)."
            )
        winrm_adsync = _recycle_winrm_adsync(recycle_config, adsync_config, remote)
        try:
            completed = _winrm_invoke_script(
                remote,
                script,
                powershell_path=powershell_path,
                timeout_seconds=timeout_seconds,
                bind_user=bind_user,
                bind_password=bind_password,
                adsync=winrm_adsync,
            )
        except AdSyncError as exc:
            raise RecycleBinError(_explain_recycle_failure(str(exc))) from exc
        target = remote
    elif execution == "local":
        try:
            completed = _run_powershell(
                script,
                powershell_path=powershell_path,
                timeout_seconds=timeout_seconds,
            )
        except AdSyncError as exc:
            raise RecycleBinError(_explain_recycle_failure(str(exc))) from exc
        target = "local"
    else:
        raise RecycleBinError(
            f"ad_audit.recycle_bin.execution is '{execution}' — set to 'winrm' or 'local'."
        )

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        raise RecycleBinError(_explain_recycle_failure(stderr or stdout))
    return {"target": target, "execution": execution, "output": stdout}


def read_recycle_bin_status(
    *,
    recycle_config: dict[str, Any],
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
    ad_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = run_recycle_script(
        build_recycle_bin_status_script(),
        recycle_config=recycle_config,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
        ad_config=ad_config,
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
    ad_config: dict[str, Any] | None = None,
    server: str = "",
) -> dict[str, Any]:
    guid = _normalize_guid(object_guid)
    if not guid:
        raise RecycleBinError("object_guid is required to restore a deleted AD object.")
    result = run_recycle_script(
        build_restore_ad_object_script(guid, server=server),
        recycle_config=recycle_config,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
        ad_config=ad_config,
    )
    return result
