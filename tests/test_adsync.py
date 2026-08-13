from unittest.mock import MagicMock, patch

import pytest

from app.ad.sync import AdSyncError, SyncPolicyType, _is_sync_already_running, _normalize_host, _parse_sync_result, _run_powershell


def test_sync_policy_powershell_value() -> None:
    assert SyncPolicyType.DELTA.powershell_value == "Delta"
    assert SyncPolicyType.INITIAL.powershell_value == "Initial"


def test_normalize_host() -> None:
    assert _normalize_host("MVSU-AZURE.mvsu.edu") == "MVSU-AZURE"
    assert _normalize_host("mvsu-azure") == "MVSU-AZURE"


def test_is_sync_already_running() -> None:
    assert _is_sync_already_running("A synchronization cycle is already in progress.")
    assert _is_sync_already_running("Sync cycle is already running.")
    assert not _is_sync_already_running("Access denied")


def test_parse_sync_result_busy_is_not_fatal() -> None:
    from app.ad.sync import SyncExecution

    completed = type("R", (), {"returncode": 1, "stdout": "", "stderr": "Sync cycle is already running."})()
    result = _parse_sync_result(
        completed,
        policy_type=SyncPolicyType.DELTA,
        target_host="MVSU-AZURE",
        execution=SyncExecution.WINRM,
    )
    assert result["status"] == "already_running"
    assert "already in progress" in result["message"].lower()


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


# --- WinRM refusals, explained ---------------------------------------------
#
# The transport's own advice is "add the server to TrustedHosts", which is the
# worst of the three fixes and is offered for a problem that is usually the
# account type. These pin the readings, because the raw text is what an operator
# would otherwise act on.

LOCAL_ACCOUNT_REFUSAL = (
    "Connecting to remote server MVSU-AZURE.mvsu.edu failed with the following error message : "
    "WinRM cannot process the request. The following error with error code 0x8009030e occurred "
    "while using Negotiate authentication: A specified logon session does not exist. It may "
    "already have been terminated."
)


def test_a_local_account_over_negotiate_is_named_as_the_cause() -> None:
    from app.ad.sync import explain_winrm_failure

    text = explain_winrm_failure(
        LOCAL_ACCOUNT_REFUSAL,
        host="MVSU-AZURE.mvsu.edu",
        account="MVSU-AZURE\\wardensync",
    )
    assert "Kerberos cannot name a local account" in text
    # The recommendation leads, and it is not TrustedHosts: a domain account in
    # local Administrators fixes the transport AND the filtered token, which
    # TrustedHosts does not.
    assert text.index("Preferred: use a DOMAIN account") < text.index("TrustedHosts")
    assert "LocalAccountTokenFilterPolicy" in text
    # The original is kept - it carries the error code the reading came from.
    assert "0x8009030e" in text


def test_an_unrecognized_error_is_passed_through_untouched() -> None:
    from app.ad.sync import explain_winrm_failure

    assert explain_winrm_failure("something else entirely") == "something else entirely"
    assert explain_winrm_failure("") == ""


def test_access_denied_names_the_filtered_token_rather_than_trusthosts() -> None:
    from app.ad.sync import explain_winrm_failure

    text = explain_winrm_failure("Access is denied.", host="MVSU-AZURE")
    assert "Remote Management Users" in text
    assert "filtered" in text


def test_a_runas_session_configuration_is_passed_to_invoke_command() -> None:
    """The third way past a network logon, and the only one that delegates nothing.

    CredSSP hands reusable credentials to the sync host; a RunAs session
    configuration stores them there once and runs commands under a full logon.
    Warden could not reach one before because Invoke-Command was never given a
    -ConfigurationName.
    """
    from app.ad.sync import _credential_env, _winrm_invoke_script

    env = _credential_env("MVSU\\svc", "pw", {"winrm_configuration_name": "WardenSync"})
    assert env["AD_SYNC_CONFIG"] == "WardenSync"
    # Absent by default: an empty name must not become a configuration called "".
    assert "AD_SYNC_CONFIG" not in _credential_env("MVSU\\svc", "pw", {})

    captured = {}

    def _fake_run(script, **kwargs):
        captured["script"] = script
        captured["env"] = kwargs.get("extra_env") or {}
        class _Done:
            returncode = 0
            stdout = ""
            stderr = ""
        return _Done()

    import app.ad.sync as sync_module

    original = sync_module._run_powershell
    sync_module._run_powershell = _fake_run
    try:
        _winrm_invoke_script(
            "MVSU-AZURE.mvsu.edu",
            "Get-ADSyncScheduler",
            powershell_path="powershell.exe",
            timeout_seconds=30,
            bind_user="MVSU\\svc",
            bind_password="pw",
            adsync={"winrm_configuration_name": "WardenSync"},
        )
    finally:
        sync_module._run_powershell = original

    assert "$params.ConfigurationName = $env:AD_SYNC_CONFIG" in captured["script"]
    assert captured["env"]["AD_SYNC_CONFIG"] == "WardenSync"


def test_parse_sync_result_refuses_a_silent_success() -> None:
    """A hop that returns nothing has not confirmed a cycle started.

    The scheduled-task path used to `exit` inside the remote scriptblock, which
    ends the runspace without raising anything locally — so a refused sync came
    back as returncode 0 with no output and was reported as "started".
    """
    from app.ad.sync import SyncExecution

    completed = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    with pytest.raises(AdSyncError) as excinfo:
        _parse_sync_result(
            completed,
            policy_type=SyncPolicyType.DELTA,
            target_host="MVSU-AZURE",
            execution=SyncExecution.WINRM,
        )
    assert "no output" in str(excinfo.value)


def test_parse_sync_result_busy_reported_on_stdout() -> None:
    """"Already running" is the same answer whether it arrives as output or error."""
    from app.ad.sync import SyncExecution

    completed = type(
        "R", (), {"returncode": 0, "stdout": "A sync cycle is already in progress.", "stderr": ""}
    )()
    result = _parse_sync_result(
        completed,
        policy_type=SyncPolicyType.DELTA,
        target_host="MVSU-AZURE",
        execution=SyncExecution.WINRM,
    )
    assert result["status"] == "already_running"


@patch("app.ad.sync.subprocess.run")
def test_scheduled_task_script_returns_output_on_failure(mock_run: MagicMock) -> None:
    """The remote run's own words have to reach the caller.

    On a nonzero exit the generated script used to `exit $exitCode` before ever
    emitting `$stdout`, so the reason a sync was refused was written to a temp
    file on the sync host and then deleted by the `finally`.
    """
    mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
    from app.ad.sync import _winrm_invoke_script_via_scheduled_task

    _winrm_invoke_script_via_scheduled_task(
        "MVSU-AZURE",
        "Write-Output OK",
        powershell_path="powershell.exe",
        timeout_seconds=60,
        bind_user="mvsu\\svc",
        bind_password="secret",
        adsync={"winrm_scheduled_task": True},
    )
    script = mock_run.call_args.args[0][-1]
    assert "exit $exitCode" not in script
    assert 'throw ("Remote script exited with code $exitCode.`n$stdout`n$stderr").Trim()' in script
    # Completion is the exit-code file, not the task's State: State reads Ready
    # before the task starts and Queued when the scheduler is busy.
    assert "while (-not (Test-Path $exitPath)" in script


#: The refusal seen at MVSU on 13 August 2026, verbatim from the Activity pane.
CLOCK_SKEW_REFUSAL = (
    "[MVSU-AZURE.mvsu.edu] Connecting to remote server MVSU-AZURE.mvsu.edu failed with the "
    "following error message : WinRM cannot process the request. The following error with error "
    "code 0x80090324 occurred while using Negotiate authentication: There is a time and/or date "
    "difference between the client and server. This can occur if the provided credentials are not "
    "valid on the target server, or if the server identity could not be verified. If you trust the "
    "server identity, add the server name to the TrustedHosts list, and then retry the request."
)


def test_clock_skew_is_named_as_a_clock_and_not_as_trustedhosts() -> None:
    """0x80090324 is a Kerberos time refusal, and WinRM's own advice is wrong for it.

    This one presents as intermittent — a drifting clock crosses the five-minute
    tolerance and comes back — which is how it reads as "sync is less reliable
    than it used to be" rather than as a broken configuration.
    """
    from app.ad.sync import explain_winrm_failure

    text = explain_winrm_failure(CLOCK_SKEW_REFUSAL, host="MVSU-AZURE.mvsu.edu")
    assert "clock" in text.lower()
    assert "five minutes" in text
    # The measurement leads: the offset is the whole diagnosis.
    assert text.index("w32tm /stripchart") < text.index("Original error:")
    # And the transport's own suggestion is contradicted rather than repeated.
    assert "does not address it" in text
    assert "0x80090324" in text
