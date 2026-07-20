from unittest.mock import MagicMock, patch

import pytest

from app.ad.sync import AdSyncError, SyncPolicyType, _normalize_host, _run_powershell


def test_sync_policy_powershell_value() -> None:
    assert SyncPolicyType.DELTA.powershell_value == "Delta"
    assert SyncPolicyType.INITIAL.powershell_value == "Initial"


def test_normalize_host() -> None:
    assert _normalize_host("MVSU-AZURE.mvsu.edu") == "MVSU-AZURE"
    assert _normalize_host("mvsu-azure") == "MVSU-AZURE"


@patch("app.ad.sync.subprocess.run")
def test_run_powershell_uses_file_for_large_scripts(mock_run: MagicMock) -> None:
    mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
    large_script = "Write-Output 'x'" + (" " * 30_000)
    _run_powershell(large_script, powershell_path="powershell.exe", timeout_seconds=30)
    args = mock_run.call_args.args[0]
    assert "-File" in args
    assert "-ExecutionPolicy" in args
    assert "-Command" not in args


@patch("app.ad.sync.subprocess.run")
def test_winrm_wrapper_builds_credential_without_convert_to_secure_string(mock_run: MagicMock) -> None:
    mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
    from app.ad.sync import _winrm_invoke_script

    _winrm_invoke_script(
        "MVSU-AZURE",
        "Write-Output OK",
        powershell_path="powershell.exe",
        timeout_seconds=30,
        bind_user="mvsu\\svc",
        bind_password="secret",
        adsync={},
    )
    args = mock_run.call_args.args[0]
    cmd_idx = args.index("-Command")
    script = args[cmd_idx + 1]
    assert "ConvertTo-SecureString" not in script
    assert "NetworkCredential" in script
