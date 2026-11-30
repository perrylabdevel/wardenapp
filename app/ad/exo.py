"""Exchange Online script execution — reuses the AD sync PowerShell/WinRM plumbing."""

from __future__ import annotations

import platform
from typing import Any

from app.ad.powershell import ps_quote
from app.ad.sync import AdSyncError, _run_powershell, _winrm_invoke_script


class ExoExecutionError(Exception):
    pass


def run_exo_script(
    script: str,
    *,
    exo_config: dict[str, Any],
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run an EXO script locally or over WinRM per user_editor.exo config."""
    if platform.system() != "Windows":
        raise ExoExecutionError("Exchange Online scripts can only be executed from Windows.")

    execution = str(exo_config.get("execution", "manual")).lower()
    powershell_path = str(exo_config.get("powershell_path", "powershell.exe"))
    timeout_seconds = int(exo_config.get("timeout_seconds", 300))

    if execution == "winrm":
        remote = exo_config.get("winrm_host") or exo_config.get("host")
        if not remote:
            raise ExoExecutionError("user_editor.exo.winrm_host is not configured.")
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
            raise ExoExecutionError(str(exc)) from exc
        target = str(remote)
    elif execution == "local":
        try:
            completed = _run_powershell(
                script,
                powershell_path=powershell_path,
                timeout_seconds=timeout_seconds,
            )
        except AdSyncError as exc:
            raise ExoExecutionError(str(exc)) from exc
        target = "local"
    else:
        raise ExoExecutionError(
            "user_editor.exo.execution is 'manual' — run the generated script by hand "
            "or set execution to 'winrm'/'local' with certificate auth configured."
        )

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        raise ExoExecutionError(stderr or stdout or f"EXO script failed with exit code {completed.returncode}.")
    return {"target": target, "execution": execution, "output": stdout}


def _ps_quote(value: str) -> str:
    # Kept as a name for the call sites; the rules live in app.ad.powershell.
    return ps_quote(value)


def build_fetch_mailbox_script(
    identity: str,
    *,
    app_id: str = "",
    certificate_thumbprint: str = "",
    organization: str = "",
) -> str:
    identity_q = _ps_quote(identity)
    if app_id and certificate_thumbprint and organization:
        connect = (
            "Connect-ExchangeOnline -AppId "
            + _ps_quote(app_id)
            + " -CertificateThumbprint "
            + _ps_quote(certificate_thumbprint)
            + " -Organization "
            + _ps_quote(organization)
            + " -ShowBanner:$false"
        )
    else:
        connect = "Connect-ExchangeOnline  # interactive sign-in"
    return f"""$ErrorActionPreference = 'Stop'
Import-Module ExchangeOnlineManagement
{connect}
$mbx = Get-Mailbox -Identity {identity_q}
$mbx.EmailAddresses | ForEach-Object {{ Write-Output $_ }}
Disconnect-ExchangeOnline -Confirm:$false
"""


def fetch_mailbox_email_addresses(
    identity: str,
    *,
    exo_config: dict[str, Any],
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> list[str]:
    """Read live mailbox EmailAddresses from Exchange Online (authoritative for routing)."""
    script = build_fetch_mailbox_script(
        identity,
        app_id=str(exo_config.get("app_id", "")),
        certificate_thumbprint=str(exo_config.get("certificate_thumbprint", "")),
        organization=str(exo_config.get("organization", "")),
    )
    result = run_exo_script(
        script,
        exo_config=exo_config,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
    )
    return [line.strip() for line in (result.get("output") or "").splitlines() if line.strip()]


def fetch_mailboxes_email_addresses(
    identities: list[str],
    *,
    exo_config: dict[str, Any],
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, list[str] | str]:
    """Read live mailbox EmailAddresses for multiple identities in one EXO session."""
    from app.transform.exo_script import build_batch_fetch_mailbox_script, parse_batch_fetch_output

    if not identities:
        return {}
    script = build_batch_fetch_mailbox_script(
        identities,
        app_id=str(exo_config.get("app_id", "")),
        certificate_thumbprint=str(exo_config.get("certificate_thumbprint", "")),
        organization=str(exo_config.get("organization", "")),
    )
    result = run_exo_script(
        script,
        exo_config=exo_config,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
    )
    return parse_batch_fetch_output(result.get("output") or "")
