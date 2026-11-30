from __future__ import annotations

import base64
import os
import platform
import socket
import subprocess
import tempfile
import uuid
from enum import Enum
from typing import Any

from app.ad.powershell import ps_escape_single_quoted, safe_executable_path


class SyncPolicyType(str, Enum):
    DELTA = "delta"
    INITIAL = "initial"

    @property
    def powershell_value(self) -> str:
        return "Delta" if self == SyncPolicyType.DELTA else "Initial"


class SyncExecution(str, Enum):
    LOCAL = "local"
    WINRM = "winrm"


class AdSyncError(Exception):
    pass


# Windows CreateProcess command-line limit (~32K). Large EXO batch scripts exceed this
# when passed via -Command; subprocess then fails with a misleading FileNotFoundError.
_CMD_LINE_SAFE_CHARS = 28_000


def _normalize_host(name: str) -> str:
    return name.strip().upper().removesuffix(".MVSU.EDU").removesuffix(".LOCAL")


def current_host() -> str:
    return _normalize_host(socket.gethostname())


def host_matches(expected: str) -> bool:
    return _normalize_host(expected) == current_host()


def _adsync_script(policy: str) -> str:
    # Unquoted in the script, so only the two values the cmdlet accepts.
    if policy not in {"Delta", "Initial"}:
        raise AdSyncError(f"Unknown sync policy {policy!r}.")
    return f"""
Import-Module ADSync
Start-ADSyncSyncCycle -PolicyType {policy}
Write-Output "Started {policy} sync cycle."
"""


def _status_script() -> str:
    return """
Import-Module ADSync
$scheduler = Get-ADSyncScheduler
[PSCustomObject]@{
    SyncCycleEnabled = [bool]$scheduler.SyncCycleEnabled
    StagingModeEnabled = [bool]$scheduler.StagingModeEnabled
    SyncCycleInProgress = [bool]$scheduler.SyncCycleInProgress
    NextSyncCycleStartTimeInUTC = "$($scheduler.NextSyncCycleStartTimeInUTC)"
    LastSuccessfulSyncCycleStartTime = if ($scheduler.PSObject.Properties.Name -contains 'LastSuccessfulSyncCycleStartTime') {
        "$($scheduler.LastSuccessfulSyncCycleStartTime)"
    } else { "" }
} | ConvertTo-Json -Compress
"""


def _object_diagnostic_script(distinguished_name: str) -> str:
    """Ask AD Connect what it knows about one on-prem object.

    A sync cycle that "succeeds" says nothing about a single user: the object can
    be outside the connector's OU filter, `cloudFiltered` by a sync rule, imported
    but never joined to a metaverse object, or blocked behind a connector-wide
    export error. Each of those looks identical from the outside - a delta that
    changes nothing.
    """
    dn = _escape_ps_single_quoted(distinguished_name)
    return f"""
Import-Module ADSync
$dn = '{dn}'
$scheduler = Get-ADSyncScheduler
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$service = Get-Service -Name ADSync -ErrorAction SilentlyContinue
$result = [ordered]@{{
    SyncCycleEnabled = [bool]$scheduler.SyncCycleEnabled
    StagingModeEnabled = [bool]$scheduler.StagingModeEnabled
    SyncCycleInProgress = [bool]$scheduler.SyncCycleInProgress
    # Collected so a failed connector-space query can be explained precisely:
    # the ADSyncManagement endpoint is a local named pipe, so who and where the
    # session runs decides whether it answers at all.
    RunHost = "$env:COMPUTERNAME"
    RunAs = "$($identity.Name)"
    Elevated = [bool]((New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))
    AdSyncServiceStatus = if ($service) {{ "$($service.Status)" }} else {{ 'NotInstalled' }}
    Connectors = @()
    Object = $null
    ObjectError = ''
    ObjectErrors = @()
    SourceAnchorAttribute = ''
    AdObjectGuidAnchor = ''
    AdConsistencyAnchor = ''
    AdReadError = ''
    AdminDescription = ''
    IsCriticalSystemObject = $false
    SamAccountName = ''
    RunErrors = @()
}}
# Which AD attribute AD Connect exports as the source anchor. Reads from the
# sync database, so it survives a dead management endpoint.
try {{
    foreach ($parameter in (Get-ADSyncGlobalSettings).Parameters) {{
        if ($parameter.Name -eq 'Microsoft.SourceAnchorAttribute') {{
            $result.SourceAnchorAttribute = "$($parameter.Value)"
        }}
    }}
}} catch {{ }}
# Both candidate anchors, base64'd on the sync host exactly as AD Connect would
# encode them. Read here rather than trusted from Warden's own LDAP lookup, so a
# missed or unreadable attribute shows up as a disagreement instead of silence.
try {{
    Import-Module ActiveDirectory -ErrorAction Stop
    $adUser = Get-ADUser -Identity $dn -Properties objectGUID,'mS-DS-ConsistencyGuid',adminDescription,isCriticalSystemObject,sAMAccountName -ErrorAction Stop
    $result.AdObjectGuidAnchor = [Convert]::ToBase64String($adUser.ObjectGUID.ToByteArray())
    $result.AdminDescription = "$($adUser.adminDescription)"
    $result.IsCriticalSystemObject = [bool]$adUser.isCriticalSystemObject
    $result.SamAccountName = "$($adUser.sAMAccountName)"
    $consistency = $adUser.'mS-DS-ConsistencyGuid'
    if ($consistency) {{
        $result.AdConsistencyAnchor = [Convert]::ToBase64String([byte[]]$consistency)
    }}
}} catch {{
    $result.AdReadError = "$($_.Exception.Message)"
}}
foreach ($connector in Get-ADSyncConnector) {{
    $entry = [ordered]@{{
        Name = "$($connector.Name)"
        Type = "$($connector.Type)"
        LastRunProfile = ''
        LastRunResult = ''
        LastRunTime = ''
        Partitions = @()
        PendingExports = -1
        PendingImports = -1
    }}
    # Unconfirmed staged changes block provisioning to this connector entirely:
    # the sync step fails with "the target object contains an unconfirmed change"
    # until an import confirms them, and nothing about the object itself looks
    # wrong while that is true.
    try {{
        # Both naming schemes: 2.x reports ExportAdds/ExportUpdates/ExportDeletes
        # and older builds PendingExportAdd/Update/Delete. Reading only the
        # Pending* names cast a real backlog to [int]$null = 0, so this finding
        # never fired on a 2.x host - the state it exists to catch.
        $stats = Get-ADSyncConnectorStatistics -ConnectorName $connector.Name -ErrorAction Stop
        $names = @($stats.PSObject.Properties | ForEach-Object {{ $_.Name }})
        $exports = 0
        $imports = 0
        foreach ($field in @('ExportAdds','ExportUpdates','ExportDeletes','PendingExportAdd','PendingExportUpdate','PendingExportDelete')) {{
            if ($names -contains $field) {{ $exports += [int]$stats.$field }}
        }}
        foreach ($field in @('ImportAdds','ImportUpdates','ImportDeletes','PendingImportAdd','PendingImportUpdate','PendingImportDelete')) {{
            if ($names -contains $field) {{ $imports += [int]$stats.$field }}
        }}
        $entry.PendingExports = $exports
        $entry.PendingImports = $imports
    }} catch {{ }}
    # The OU filter lives on the connector object, which reads from the sync
    # database - so scope is answerable even when the management endpoint is not.
    try {{
        foreach ($partition in $connector.Partitions) {{
            $scope = $partition.ConnectorPartitionScope
            $include = @()
            $exclude = @()
            if ($scope) {{
                foreach ($container in $scope.ContainerInclusionList) {{ $include += ,"$container" }}
                foreach ($container in $scope.ContainerExclusionList) {{ $exclude += ,"$container" }}
            }}
            $entry.Partitions += ,[ordered]@{{
                DN = "$($partition.DN)"
                Selected = [bool]$partition.Selected
                Included = $include
                Excluded = $exclude
            }}
        }}
    }} catch {{ }}
    try {{
        # More than the last run: a clean delta import after a failed export
        # hides the export, which is the run that matters here.
        $runs = @(Get-ADSyncRunProfileResult -ConnectorId $connector.Identifier -NumberRequested 10 -ErrorAction Stop)
        if ($runs.Count -gt 0) {{
            $entry.LastRunProfile = "$($runs[0].RunProfileName)"
            $entry.LastRunResult = "$($runs[0].Result)"
            $entry.LastRunTime = "$($runs[0].StartDate)"
        }}
        foreach ($run in $runs) {{
            if ("$($run.Result)" -and "$($run.Result)" -ne 'success') {{
                $result.RunErrors += ,[ordered]@{{
                    Connector = "$($connector.Name)"
                    RunProfile = "$($run.RunProfileName)"
                    Result = "$($run.Result)"
                    StartDate = "$($run.StartDate)"
                }}
            }}
        }}
    }} catch {{ }}
    $result.Connectors += ,$entry
    # Only ask connectors whose partition actually contains this DN. The Entra
    # connector's connector space is not keyed by AD distinguished name, so
    # querying it produced a guaranteed error that then masked the AD
    # connector's real answer.
    $ownsDn = $false
    foreach ($partition in $entry.Partitions) {{
        if ($partition.DN -and $dn.ToLower().EndsWith($partition.DN.ToLower())) {{ $ownsDn = $true }}
    }}
    if (-not $result.Object -and $ownsDn) {{
        try {{
            $cs = @(Get-ADSyncCSObject -ConnectorName $connector.Name -DistinguishedName $dn -ErrorAction Stop)
            if ($cs.Count -gt 0) {{
                $found = $cs[0]
                $cloudFiltered = ''
                foreach ($attribute in $found.Attributes) {{
                    if ($attribute.Name -eq 'cloudFiltered') {{
                        $cloudFiltered = "$($attribute.Values -join ',')"
                    }}
                }}
                $result.Object = [ordered]@{{
                    ConnectorName = "$($connector.Name)"
                    DistinguishedName = "$($found.DistinguishedName)"
                    IsConnector = [bool]$found.IsConnector
                    IsPlaceHolder = [bool]$found.IsPlaceHolder
                    CloudFiltered = $cloudFiltered
                    ConnectedMVObjectId = "$($found.ConnectedMVObjectId)"
                }}
            }}
        }} catch {{
            $message = "$($_.Exception.Message)"
            $result.ObjectErrors += ,[ordered]@{{
                Connector = "$($connector.Name)"
                Type = "$($connector.Type)"
                Error = $message
            }}
            if (-not $result.ObjectError) {{ $result.ObjectError = $message }}
        }}
    }}
}}
[PSCustomObject]$result | ConvertTo-Json -Depth 5 -Compress
"""


def _sync_health_script(*, event_hours: int, runs_per_connector: int) -> str:
    """Read the whole sync engine's state, not one object's.

    `_object_diagnostic_script` answers "why is this account not syncing". This
    answers "what is wrong with the sync", which is the question the tenant's
    sync-error alert raises: the alert counts failed objects, but the cause is
    usually connector-wide and no per-account query can see it.

    Everything here is a read. The Application event log is included because the
    run result names the failure *class* ("stopped-extension-dll-exception")
    while only the event names the *cause* - the attribute the connector schema
    is missing, which is what makes the repair runnable without a human reading
    the log.
    """
    return f"""
Import-Module ADSync
$scheduler = Get-ADSyncScheduler
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$service = Get-Service -Name ADSync -ErrorAction SilentlyContinue
$next = $null
try {{ $next = [datetime]$scheduler.NextSyncCycleStartTimeInUTC }} catch {{ }}
$result = [ordered]@{{
    RunHost = "$env:COMPUTERNAME"
    RunAs = "$($identity.Name)"
    # Whether this session holds an elevated token. Several ADSync cmdlets -
    # run history among them - go through a local WCF named pipe that refuses an
    # unelevated caller, and over WinRM the session is elevated only when the
    # connecting account is a local administrator on the sync host. Without this
    # the failure is indistinguishable from a permissions problem, and the
    # advice for the two is different.
    Elevated = [bool]((New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))
    AdSyncServiceStatus = if ($service) {{ "$($service.Status)" }} else {{ 'NotInstalled' }}
    SyncCycleEnabled = [bool]$scheduler.SyncCycleEnabled
    StagingModeEnabled = [bool]$scheduler.StagingModeEnabled
    SyncCycleInProgress = [bool]$scheduler.SyncCycleInProgress
    NextSyncCycleStartTimeInUTC = "$($scheduler.NextSyncCycleStartTimeInUTC)"
    # Computed here rather than in Python: the comparison has to be made against
    # the sync host's own clock, and a scheduler whose next run is in the past is
    # a stopped timer rather than a slow cycle.
    SchedulerOverdue = [bool]($next -ne $null -and $next -lt (Get-Date).ToUniversalTime() -and -not $scheduler.SyncCycleInProgress)
    Connectors = @()
    Events = @()
    # Every section below records why it could not answer instead of returning
    # an empty list. A swallowed error here reads on screen as "nothing is
    # wrong", which is the one thing it never means: this scan reported a clean
    # engine at an install whose every export was ending completed-export-errors,
    # because the run-history call failed and the catch said nothing.
    ReadErrors = @()
}}
foreach ($connector in Get-ADSyncConnector) {{
    $entry = [ordered]@{{
        Name = "$($connector.Name)"
        Type = "$($connector.Type)"
        PendingExports = -1
        PendingImports = -1
        StatisticsFields = ''
        Runs = @()
        RunSteps = @()
    }}
    try {{
        $stats = Get-ADSyncConnectorStatistics -ConnectorName $connector.Name -ErrorAction Stop
        # Property names differ by AD Connect version: 2.x reports the staged
        # counts as ExportAdds/ExportUpdates/ExportDeletes, older builds as
        # PendingExportAdd/Update/Delete. Reading only the Pending* names cast
        # four staged deletes to [int]$null = 0 and reported a clean connector -
        # so both are read, and which ones existed is recorded.
        $names = @($stats.PSObject.Properties | ForEach-Object {{ $_.Name }})
        $entry.StatisticsFields = ($names -join ',')
        $exportFields = @('ExportAdds','ExportUpdates','ExportDeletes','PendingExportAdd','PendingExportUpdate','PendingExportDelete')
        $importFields = @('ImportAdds','ImportUpdates','ImportDeletes','PendingImportAdd','PendingImportUpdate','PendingImportDelete')
        $exports = 0
        $imports = 0
        foreach ($field in $exportFields) {{ if ($names -contains $field) {{ $exports += [int]$stats.$field }} }}
        foreach ($field in $importFields) {{ if ($names -contains $field) {{ $imports += [int]$stats.$field }} }}
        $entry.PendingExports = $exports
        $entry.PendingImports = $imports
    }} catch {{
        $result.ReadErrors += ,[ordered]@{{
            Section = 'ConnectorStatistics'
            Connector = "$($connector.Name)"
            Error = "$($_.Exception.Message)"
        }}
    }}
    try {{
        foreach ($run in @(Get-ADSyncRunProfileResult -ConnectorId $connector.Identifier -NumberRequested {runs_per_connector} -ErrorAction Stop)) {{
            $entry.Runs += ,[ordered]@{{
                RunProfile = "$($run.RunProfileName)"
                Result = "$($run.Result)"
                StartDate = "$($run.StartDate)"
            }}
            # For the runs that did not finish clean, whatever the step results
            # expose about *how many* objects failed. Read by property name
            # pattern rather than a fixed list, because the counter names vary
            # by version and a wrong guess would silently report zero.
            if ("$($run.Result)" -and "$($run.Result)" -ne 'success' -and $entry.RunSteps.Count -lt 3) {{
                foreach ($step in @($run.RunStepResults)) {{
                    $counters = @{{}}
                    foreach ($property in $step.PSObject.Properties) {{
                        if ($property.Name -like '*Error*' -and "$($property.Value)" -and "$($property.Value)" -ne '0') {{
                            $counters[$property.Name] = "$($property.Value)"
                        }}
                    }}
                    $entry.RunSteps += ,[ordered]@{{
                        RunProfile = "$($run.RunProfileName)"
                        StartDate = "$($run.StartDate)"
                        StepResult = "$($step.StepResult)"
                        Counters = $counters
                    }}
                }}
            }}
        }}
    }} catch {{
        $result.ReadErrors += ,[ordered]@{{
            Section = 'RunHistory'
            Connector = "$($connector.Name)"
            Error = "$($_.Exception.Message)"
        }}
    }}
    $result.Connectors += ,$entry
}}
# Provider names have varied across AD Connect versions, so filter on the log and
# level and match the provider loosely - an empty event list would silently turn
# "the schema is missing reasonFiltered" back into "the import failed, unknown why".
try {{
    $since = (Get-Date).AddHours(-{event_hours})
    foreach ($event in @(Get-WinEvent -FilterHashtable @{{ LogName = 'Application'; Level = 1,2; StartTime = $since }} -ErrorAction Stop |
        Where-Object {{ "$($_.ProviderName)" -like '*ADSync*' -or "$($_.ProviderName)" -like '*Directory Synchronization*' }} |
        Select-Object -First 25)) {{
        $result.Events += ,[ordered]@{{
            Id = [int]$event.Id
            Provider = "$($event.ProviderName)"
            TimeCreated = "$($event.TimeCreated)"
            Message = "$($event.Message)"
        }}
    }}
}} catch {{
    # 'No events were found' is an answer, not a failure - anything else means
    # the log could not be read, and a schema crash would go unnamed.
    if ("$($_.Exception.Message)" -notmatch 'No events were found') {{
        $result.ReadErrors += ,[ordered]@{{
            Section = 'EventLog'
            Connector = ''
            Error = "$($_.Exception.Message)"
        }}
    }}
}}
[PSCustomObject]$result | ConvertTo-Json -Depth 7 -Compress
"""


#: The repairs Warden will run on the sync engine, and nothing else.
#:
#: A free-text command parameter reaching PowerShell on a domain-joined sync host
#: is a remote-execution endpoint, so the action is an id from this table and the
#: only operator-supplied values are a connector name and an attribute name, both
#: quoted into single-quoted PowerShell strings.
#:
#: Staging mode is deliberately absent: on a pair of sync servers exactly one is
#: meant to be staged, and clearing it on the wrong one exports a second copy of
#: the directory. `sync_errors.HEAL_ACTIONS` reports it with manual steps instead.
HEAL_ACTION_SCRIPTS = frozenset(
    {
        "refresh_connector_schema",
        "restart_sync_service",
        "enable_sync_scheduler",
        "confirm_pending_exports",
        "full_sync_cycle",
    }
)


def _heal_script(action: str, *, connector: str = "", attribute: str = "") -> str:
    """One whitelisted repair, reporting each step it took as JSON."""
    connector_literal = _escape_ps_single_quoted(connector)
    attribute_literal = _escape_ps_single_quoted(attribute)
    header = """
Import-Module ADSync
$steps = @()
$status = 'APPLIED'
$message = ''
"""
    footer = """
[PSCustomObject]@{ Status = $status; Message = $message; Steps = $steps } | ConvertTo-Json -Depth 4 -Compress
"""

    if action == "refresh_connector_schema":
        body = f"""
$connectorName = '{connector_literal}'
$attribute = '{attribute_literal}'
if ($attribute) {{
    try {{
        Add-ADSyncConnectorAttributeInclusion -ConnectorName $connectorName -AttributeName $attribute -ErrorAction Stop | Out-Null
        $steps += "Added '$attribute' to the attribute inclusion list on '$connectorName'."
    }} catch {{
        # Already included is the normal outcome on a re-run, and it must not
        # abort the schema refresh that follows it.
        $steps += "Attribute inclusion for '$attribute' on '$connectorName': $($_.Exception.Message)"
    }}
}}
Update-ADSyncConnectorSchema -ConnectorName $connectorName -ErrorAction Stop | Out-Null
$steps += "Refreshed the schema on '$connectorName'."
$message = "Schema refreshed on '$connectorName'. Run a full (Initial) sync to re-import."
"""
    elif action == "restart_sync_service":
        body = """
Restart-Service ADSync -Force -ErrorAction Stop
$steps += 'Restarted the ADSync service.'
$service = Get-Service -Name ADSync -ErrorAction SilentlyContinue
$message = "ADSync service is now '$($service.Status)'. The scheduler timer is reset."
"""
    elif action == "enable_sync_scheduler":
        body = """
Set-ADSyncScheduler -SyncCycleEnabled $true -ErrorAction Stop
$steps += 'Enabled the sync scheduler.'
$scheduler = Get-ADSyncScheduler
$message = "Scheduled cycles are on; next run $($scheduler.NextSyncCycleStartTimeInUTC) UTC."
"""
    elif action == "confirm_pending_exports":
        # Export applies what is already staged and stages nothing new; the delta
        # import is what confirms it, and without the import the backlog stays.
        body = f"""
$connectorName = '{connector_literal}'
$connector = Get-ADSyncConnector -Name $connectorName -ErrorAction Stop
$profiles = @($connector.RunProfiles | ForEach-Object {{ "$($_.Name)" }})
$exportProfile = $profiles | Where-Object {{ $_ -eq 'Export' }} | Select-Object -First 1
$importProfile = $profiles | Where-Object {{ $_ -eq 'Delta Import' }} | Select-Object -First 1
if (-not $exportProfile) {{ $exportProfile = $profiles | Where-Object {{ $_ -like '*Export*' }} | Select-Object -First 1 }}
if (-not $importProfile) {{ $importProfile = $profiles | Where-Object {{ $_ -like 'Delta Import*' }} | Select-Object -First 1 }}
if (-not $exportProfile -or -not $importProfile) {{
    throw "Connector '$connectorName' has no Export/Delta Import run profile pair (found: $($profiles -join ', '))."
}}
Invoke-ADSyncRunProfile -ConnectorName $connectorName -RunProfileName $exportProfile -ErrorAction Stop | Out-Null
$steps += "Ran '$exportProfile' on '$connectorName'."
Invoke-ADSyncRunProfile -ConnectorName $connectorName -RunProfileName $importProfile -ErrorAction Stop | Out-Null
$steps += "Ran '$importProfile' on '$connectorName'."
$stats = Get-ADSyncConnectorStatistics -ConnectorName $connectorName -ErrorAction SilentlyContinue
$remaining = if ($stats) {{ [int]$stats.PendingExportAdd + [int]$stats.PendingExportUpdate + [int]$stats.PendingExportDelete }} else {{ -1 }}
$message = "Export and delta import finished on '$connectorName'; $remaining change(s) still unconfirmed."
"""
    elif action == "full_sync_cycle":
        body = """
Start-ADSyncSyncCycle -PolicyType Initial -ErrorAction Stop | Out-Null
$steps += 'Started a full (Initial) sync cycle.'
$message = 'Full sync cycle started. It re-evaluates every object, so expect it to run for a while.'
"""
    else:
        raise AdSyncError(f"'{action}' is not a sync heal Warden knows how to run.")

    return header + body + footer


def _escape_ps_single_quoted(value: str) -> str:
    # Kept as a name for the call sites; the rules live in app.ad.powershell.
    return ps_escape_single_quoted(value)


def _credential_env(bind_user: str, bind_password: str, adsync: dict[str, Any]) -> dict[str, str]:
    env = {
        "AD_BIND_USER": bind_user,
        "AD_BIND_PASSWORD": bind_password,
        "AD_SYNC_USE_SSL": "true" if adsync.get("winrm_use_ssl", False) else "false",
        "AD_SYNC_AUTH": str(adsync.get("winrm_authentication", "Negotiate")),
    }
    if adsync.get("winrm_port"):
        env["AD_SYNC_PORT"] = str(adsync["winrm_port"])
    # A custom PowerShell session configuration registered on the sync host with
    # -RunAsCredential. Commands then execute under *that* account with a full
    # logon, which is what the ADSyncManagement pipe wants and what a plain WinRM
    # network logon cannot give it - without delegating a credential from here
    # the way CredSSP does. See docs/SYNC-HEALTH.md.
    if adsync.get("winrm_configuration_name"):
        env["AD_SYNC_CONFIG"] = str(adsync["winrm_configuration_name"])
    return env


def _run_powershell(
    script: str,
    *,
    powershell_path: str,
    timeout_seconds: int,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    base_args = [powershell_path, "-NoProfile", "-NonInteractive"]
    use_file = len(script) > _CMD_LINE_SAFE_CHARS
    script_path = ""
    try:
        if use_file:
            # utf-8-sig, not utf-8: Windows PowerShell 5.1 reads a .ps1 as ANSI
            # unless it starts with a BOM, and a UTF-8 em-dash decoded as
            # Windows-1252 ends in byte 0x94 - a right curly quote, which
            # PowerShell accepts as a string delimiter and which therefore closes
            # any double-quoted string it sits in. That shipped once already in
            # deploy/windows (see tests/test_powershell_encoding.py); the same
            # trap applies to every script written here, and an EXO batch is the
            # one most likely to carry a name with an accent in it.
            with tempfile.NamedTemporaryFile(mode="w", suffix=".ps1", delete=False, encoding="utf-8-sig") as handle:
                handle.write(script)
                script_path = handle.name
            completed = subprocess.run(
                [*base_args, "-ExecutionPolicy", "Bypass", "-File", script_path],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                env=env,
            )
        else:
            completed = subprocess.run(
                [*base_args, "-Command", script],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                env=env,
            )
        return completed
    except subprocess.TimeoutExpired as exc:
        raise AdSyncError(f"AD sync command timed out after {timeout_seconds} seconds.") from exc
    except FileNotFoundError as exc:
        if len(script) > _CMD_LINE_SAFE_CHARS:
            raise AdSyncError(
                f"PowerShell launch failed — script is {len(script)} characters, which exceeds the "
                f"Windows command-line limit (~32KB) when using -Command. "
                f"Use a smaller batch or update the app to run large scripts via -File."
            ) from exc
        raise AdSyncError(f"PowerShell not found at '{powershell_path}'.") from exc
    finally:
        if script_path:
            try:
                os.unlink(script_path)
            except OSError:
                pass


def _winrm_invoke_script(
    remote_host: str,
    inner_script: str,
    *,
    powershell_path: str,
    timeout_seconds: int,
    bind_user: str,
    bind_password: str,
    adsync: dict[str, Any],
) -> subprocess.CompletedProcess[str]:
    if not bind_user or not bind_password:
        raise AdSyncError(
            "WinRM sync requires AD_BIND_USER and AD_BIND_PASSWORD in .env "
            "(especially on non-domain-joined machines)."
        )
    if adsync.get("winrm_scheduled_task"):
        return _winrm_invoke_script_via_scheduled_task(
            remote_host,
            inner_script,
            powershell_path=powershell_path,
            timeout_seconds=timeout_seconds,
            bind_user=bind_user,
            bind_password=bind_password,
            adsync=adsync,
        )

    escaped_host = _escape_ps_single_quoted(remote_host)
    wrapper = f"""
$ErrorActionPreference = 'Stop'
if (-not $env:AD_BIND_USER -or -not $env:AD_BIND_PASSWORD) {{
    throw 'AD_BIND_USER and AD_BIND_PASSWORD must be set in the environment.'
}}
# Build PSCredential without Microsoft.PowerShell.Security (module may fail to load).
$secure = [System.Net.NetworkCredential]::new('', $env:AD_BIND_PASSWORD).SecurePassword
$cred = New-Object System.Management.Automation.PSCredential($env:AD_BIND_USER, $secure)
$params = @{{
    ComputerName = '{escaped_host}'
    Credential = $cred
    ScriptBlock = {{
        $ErrorActionPreference = 'Stop'
{inner_script}
    }}
}}
if ($env:AD_SYNC_AUTH) {{ $params.Authentication = $env:AD_SYNC_AUTH }}
if ($env:AD_SYNC_CONFIG) {{ $params.ConfigurationName = $env:AD_SYNC_CONFIG }}
if ($env:AD_SYNC_USE_SSL -eq 'true') {{ $params.UseSSL = $true }}
if ($env:AD_SYNC_PORT) {{ $params.Port = [int]$env:AD_SYNC_PORT }}
Invoke-Command @params
"""
    return _run_powershell(
        wrapper,
        powershell_path=powershell_path,
        timeout_seconds=timeout_seconds,
        extra_env=_credential_env(bind_user, bind_password, adsync),
    )


def _winrm_invoke_script_via_scheduled_task(
    remote_host: str,
    inner_script: str,
    *,
    powershell_path: str,
    timeout_seconds: int,
    bind_user: str,
    bind_password: str,
    adsync: dict[str, Any],
) -> subprocess.CompletedProcess[str]:
    """Run a script on the sync host outside a WinRM runspace.

    Several ADSync cmdlets reach the engine through a local named pipe that
    refuses every WinRM session we have tried, including RunAs and CredSSP.
    A one-shot scheduled task running as SYSTEM on the sync host does answer,
    which is the only remote path that can read run history from here.
    """
    # The path is written into an expandable here-string on the sync host
    # below, where quoting would not help, so it must be a plain path.
    try:
        powershell_path = safe_executable_path(powershell_path)
    except ValueError as exc:
        raise AdSyncError(str(exc)) from exc
    escaped_host = _escape_ps_single_quoted(remote_host)
    task_id = uuid.uuid4().hex
    script_b64 = base64.b64encode(inner_script.encode("utf-8-sig")).decode("ascii")
    poll_seconds = max(1, min(5, timeout_seconds // 12 or 1))
    bootstrap = f"""
$ErrorActionPreference = 'Stop'
if (-not $env:AD_BIND_USER -or -not $env:AD_BIND_PASSWORD) {{
    throw 'AD_BIND_USER and AD_BIND_PASSWORD must be set in the environment.'
}}
$secure = [System.Net.NetworkCredential]::new('', $env:AD_BIND_PASSWORD).SecurePassword
$cred = New-Object System.Management.Automation.PSCredential($env:AD_BIND_USER, $secure)
$params = @{{
    ComputerName = '{escaped_host}'
    Credential = $cred
    ScriptBlock = {{
        $ErrorActionPreference = 'Stop'
        $taskName = 'WardenAdSync_{task_id}'
        $workDir = Join-Path $env:TEMP $taskName
        New-Item -ItemType Directory -Path $workDir -Force | Out-Null
        $scriptPath = Join-Path $workDir 'run.ps1'
        $stdoutPath = Join-Path $workDir 'stdout.txt'
        $stderrPath = Join-Path $workDir 'stderr.txt'
        $exitPath = Join-Path $workDir 'exitcode.txt'
        $launcherPath = Join-Path $workDir 'launch.ps1'
        try {{
            $bytes = [Convert]::FromBase64String('{script_b64}')
            [System.IO.File]::WriteAllBytes($scriptPath, $bytes)
            @"
`$ErrorActionPreference = 'Stop'
try {{
    & '{powershell_path}' -NoProfile -NonInteractive -ExecutionPolicy Bypass -File '$scriptPath' *>&1 |
        Out-File -FilePath '$stdoutPath' -Encoding utf8
    `$code = if (`$null -ne `$LASTEXITCODE -and `$LASTEXITCODE -ne 0) {{ `$LASTEXITCODE }} else {{ 0 }}
}} catch {{
    `$_ | Out-String | Out-File -FilePath '$stderrPath' -Encoding utf8 -Append
    `$code = 1
}}
`$code | Out-File -FilePath '$exitPath' -Encoding ascii
"@ | Set-Content -Path $launcherPath -Encoding UTF8
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
            $action = New-ScheduledTaskAction -Execute '{powershell_path}' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$launcherPath`""
            $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
            Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Force | Out-Null
            Start-ScheduledTask -TaskName $taskName
            $deadline = (Get-Date).AddSeconds({timeout_seconds})
            # The launcher writes exitcode.txt as its last act, so that file is
            # what "finished" means - not the task's State. State reads 'Ready'
            # for a moment after Start-ScheduledTask returns and 'Queued' when
            # the scheduler is busy, and treating either as finished reaped the
            # working directory out from under a run that had not started yet.
            do {{
                Start-Sleep -Seconds {poll_seconds}
                $state = (Get-ScheduledTask -TaskName $taskName).State
            }} while (-not (Test-Path $exitPath) -and (Get-Date) -lt $deadline)
            $stdout = if (Test-Path $stdoutPath) {{ Get-Content -Path $stdoutPath -Raw }} else {{ '' }}
            $stderr = if (Test-Path $stderrPath) {{ Get-Content -Path $stderrPath -Raw }} else {{ '' }}
            if (-not (Test-Path $exitPath)) {{
                Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
                throw ("Scheduled task did not finish within {timeout_seconds} seconds (last state: $state).`n$stdout`n$stderr").Trim()
            }}
            $exitCode = [int](Get-Content -Path $exitPath -Raw)
            if ($exitCode -ne 0) {{
                # Everything the run said is in stdout: the launcher merges the
                # error streams into it with '*>&1'. Throwing with that text
                # attached is the only way it reaches the caller - 'exit' here
                # ends the remote runspace without raising anything locally, so
                # the calling process read a refused sync as a started one.
                throw ("Remote script exited with code $exitCode.`n$stdout`n$stderr").Trim()
            }}
            if ($stderr) {{ Write-Error $stderr }}
            $stdout
        }} finally {{
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
            Remove-Item -Path $workDir -Recurse -Force -ErrorAction SilentlyContinue
        }}
    }}
}}
if ($env:AD_SYNC_AUTH) {{ $params.Authentication = $env:AD_SYNC_AUTH }}
if ($env:AD_SYNC_USE_SSL -eq 'true') {{ $params.UseSSL = $true }}
if ($env:AD_SYNC_PORT) {{ $params.Port = [int]$env:AD_SYNC_PORT }}
Invoke-Command @params
"""
    return _run_powershell(
        bootstrap,
        powershell_path=powershell_path,
        timeout_seconds=timeout_seconds + 60,
        extra_env=_credential_env(bind_user, bind_password, adsync),
    )


#: WinRM failures whose message names the wrong thing.
#:
#: The transport's own advice is "add the server to TrustedHosts", which is the
#: worst of the three available fixes and is offered for a problem that is
#: usually the *account type* rather than the trust. Each entry is (marker,
#: explanation, fixes).
_WINRM_FAILURES: tuple[tuple[tuple[str, ...], str, tuple[str, ...]], ...] = (
    (
        ("0x80090324", "time and/or date difference"),
        # Kerberos timestamps every ticket request and a KDC refuses one that is
        # more than five minutes out, so this is a clock, not a credential -
        # which is exactly what WinRM's own advice does not say. It presents as
        # intermittent because a drifting clock crosses the tolerance and comes
        # back, and because a service that resyncs on restart fixes it until it
        # drifts again.
        "The clock on this machine and the clock on {host} disagree by more than Kerberos "
        "tolerates (five minutes by default), so the KDC refuses the ticket. Nothing about the "
        "account or the trust is wrong, and adding {host} to TrustedHosts - which the message "
        "below suggests - does not address it.",
        (
            "Measure it first: w32tm /stripchart /computer:{host} /samples:3 /dataonly - the "
            "offset it prints is the whole problem.",
            "On a domain-joined machine, resync from the domain hierarchy: w32tm /resync /force. "
            "If that fails, the Windows Time service is not running or is not pointed at the "
            "domain (w32tm /query /source).",
            "On a machine that is not domain-joined, point it at a DC and resync: "
            "w32tm /config /manualpeerlist:\"mvsu-dc6.mvsu.edu\" /syncfromflags:manual /update "
            "followed by w32tm /resync.",
            "Check the time zone and DST as well as the time - an offset of exactly one hour "
            "reads at the KDC the same way sixty minutes of drift does.",
        ),
    ),
    (
        ("0x8009030e", "logon session does not exist"),
        # Negotiate tries Kerberos first, and a *local* account on the target has
        # no realm to be found in; the NTLM fallback then needs the client to
        # have decided the host is trustworthy, which is what TrustedHosts is.
        "Negotiate could not authenticate a local account to {host}. Kerberos cannot name a "
        "local account, so the request falls back to NTLM, which an unconfigured client "
        "refuses to send to a host it has not been told to trust. A domain account does not "
        "hit this at all.",
        (
            "Preferred: use a DOMAIN account that is a member of the local Administrators "
            "group on {host}. Kerberos then works, the server's identity is still verified, "
            "and the session is genuinely elevated - a local account's WinRM token is "
            "filtered to standard rights unless LocalAccountTokenFilterPolicy=1 is set on "
            "the target, so a local admin can authenticate and still be refused the "
            "ADSyncManagement pipe.",
            "Or keep the local account and trust the host explicitly on this machine: "
            "winrm set winrm/config/client '@{{TrustedHosts=\"{host}\"}}' - this turns off "
            "server-identity verification for that name, which is a real cost for a "
            "credential holding local administrator.",
            "Or move the hop to HTTPS: set adsync.winrm_use_ssl: true (port 5986) with a "
            "certificate on {host}, which verifies identity and accepts local accounts.",
        ),
    ),
    (
        ("0x80090311", "no authority could be contacted", "kerberos"),
        "Kerberos could not reach a domain controller to authenticate to {host}.",
        (
            "Confirm this machine can resolve and reach a DC, and that adsync.winrm_host is "
            "the host's FQDN rather than an IP - Kerberos cannot name a host by address.",
        ),
    ),
    (
        ("access is denied",),
        "{host} accepted the credential and refused the session.",
        (
            "Add the account to the Remote Management Users group (or the local "
            "Administrators group) on {host}.",
            "If it is already a member and this is a local account, its remote token is "
            "filtered: the sync-database cmdlets will answer while the ADSyncManagement pipe "
            "refuses. A domain account in local Administrators avoids that.",
        ),
    ),
    (
        ("cannot find the computer", "winrm cannot complete the operation"),
        "{host} could not be reached over WinRM.",
        (
            "Confirm the name resolves from this machine and that WinRM is listening "
            "(Test-WSMan {host}), then check the firewall between the two.",
        ),
    ),
)


def explain_winrm_failure(message: str, *, host: str = "", account: str = "") -> str:
    """Name what a WinRM refusal actually means, keeping the original text.

    Every sync entry point funnels its failures through here, so the explanation
    appears wherever the hop fails - the health scan, the per-account
    diagnostic, a sync cycle - rather than only where somebody remembered to
    add it. The raw message is kept: it is what a support case needs, and it
    carries the error code this reading is derived from.
    """
    text = (message or "").strip()
    if not text:
        return text
    lowered = text.lower()
    where = host or "the sync host"
    for markers, explanation, fixes in _WINRM_FAILURES:
        if not any(marker in lowered for marker in markers):
            continue
        who = f" as {account}" if account else ""
        lines = [
            f"WinRM could not connect to {where}{who}.",
            explanation.format(host=where),
            "",
            *(f"- {fix.format(host=where)}" for fix in fixes),
            "",
            f"Original error: {text}",
        ]
        return "\n".join(lines)
    return text


def _is_sync_already_running(output: str) -> bool:
    text = (output or "").lower()
    if not text:
        return False
    needles = (
        "already in progress",
        "sync cycle is already running",
        "synchronization cycle is already",
        "a sync cycle is already",
        "cannot start a new synchronization",
    )
    return any(needle in text for needle in needles)


def _parse_sync_result(
    completed: subprocess.CompletedProcess[str],
    *,
    policy_type: SyncPolicyType,
    target_host: str,
    execution: SyncExecution,
) -> dict[str, Any]:
    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    combined = "\n".join(part for part in (stdout, stderr) if part)

    # Checked before the exit code, not inside its failure branch: the sync host
    # reports "already running" as ordinary output on some paths and as an error
    # on others, and it is the same answer either way.
    if _is_sync_already_running(combined):
        return {
            "status": "already_running",
            "policy_type": policy_type.value,
            "execution": execution.value,
            "host": current_host(),
            "target_host": target_host,
            "message": "A synchronization cycle is already in progress. Waiting for it to finish.",
            "detail": combined,
        }

    if completed.returncode != 0:
        raise AdSyncError(
            explain_winrm_failure(
                combined or f"AD sync failed with exit code {completed.returncode}.",
                host=target_host,
            )
        )

    if not combined:
        # The script this parses always echoes "Started <policy> sync cycle.", so
        # an empty success is not one - it is a hop that lost the output and a
        # cycle nobody can say was triggered. Naming a start that may not have
        # happened is worse than refusing: the import then waits for a sync that
        # is not coming, and licenses accounts Entra has never seen.
        raise AdSyncError(
            f"{target_host} returned no output for the sync request, so the cycle cannot be "
            "confirmed as started. Check the sync host is reachable and the ADSync module loads "
            "there (AD Audit -> Sync health)."
        )

    return {
        "status": "started",
        "policy_type": policy_type.value,
        "execution": execution.value,
        "host": current_host(),
        "target_host": target_host,
        "message": stdout or f"Started {policy_type.powershell_value} sync cycle on {target_host}.",
    }


def trigger_adsync(
    *,
    policy_type: SyncPolicyType = SyncPolicyType.DELTA,
    powershell_path: str = "powershell.exe",
    timeout_seconds: int = 300,
    execution: SyncExecution = SyncExecution.LOCAL,
    expected_host: str = "MVSU-AZURE",
    winrm_host: str | None = None,
    require_local_host: bool = True,
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if platform.system() != "Windows":
        raise AdSyncError("Azure AD Connect sync can only be triggered from Windows.")

    adsync = adsync_config or {}
    policy = policy_type.powershell_value
    script = _adsync_script(policy)

    if execution == SyncExecution.WINRM:
        remote = winrm_host or expected_host
        if not remote:
            raise AdSyncError("winrm_host is not configured for remote AD sync.")
        completed = _winrm_invoke_script(
            remote,
            script,
            powershell_path=powershell_path,
            timeout_seconds=timeout_seconds,
            bind_user=bind_user,
            bind_password=bind_password,
            adsync=adsync,
        )
        return _parse_sync_result(
            completed,
            policy_type=policy_type,
            target_host=remote,
            execution=execution,
        )

    host = current_host()
    if require_local_host and not host_matches(expected_host):
        raise AdSyncError(
            f"AD sync must run on {expected_host}. This server is {host}. "
            f"Set adsync.execution to 'winrm' to trigger sync remotely."
        )

    completed = _run_powershell(script, powershell_path=powershell_path, timeout_seconds=timeout_seconds)
    return _parse_sync_result(
        completed,
        policy_type=policy_type,
        target_host=host,
        execution=execution,
    )


def get_adsync_status(
    *,
    powershell_path: str = "powershell.exe",
    timeout_seconds: int = 60,
    execution: SyncExecution = SyncExecution.LOCAL,
    expected_host: str = "MVSU-AZURE",
    winrm_host: str | None = None,
    require_local_host: bool = True,
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if platform.system() != "Windows":
        raise AdSyncError("Azure AD Connect status is only available on Windows.")

    adsync = adsync_config or {}
    script = _status_script()

    if execution == SyncExecution.WINRM:
        remote = winrm_host or expected_host
        if not remote:
            raise AdSyncError("winrm_host is not configured for remote AD sync.")
        completed = _winrm_invoke_script(
            remote,
            script,
            powershell_path=powershell_path,
            timeout_seconds=timeout_seconds,
            bind_user=bind_user,
            bind_password=bind_password,
            adsync=adsync,
        )
        target_host = remote
    else:
        host = current_host()
        if require_local_host and not host_matches(expected_host):
            raise AdSyncError(
                f"AD sync status must be read on {expected_host}. This server is {host}."
            )
        completed = _run_powershell(script, powershell_path=powershell_path, timeout_seconds=timeout_seconds)
        target_host = host

    if completed.returncode != 0:
        raise AdSyncError(
            explain_winrm_failure(
                (completed.stderr or completed.stdout or "Unable to read AD sync status.").strip(),
                host=target_host,
                account=bind_user,
            )
        )

    return {
        "host": current_host(),
        "target_host": target_host,
        "execution": execution.value,
        "scheduler": completed.stdout.strip(),
    }


def _run_on_sync_host(
    script: str,
    *,
    powershell_path: str,
    timeout_seconds: int,
    execution: SyncExecution,
    expected_host: str,
    winrm_host: str | None,
    require_local_host: bool,
    bind_user: str,
    bind_password: str,
    adsync_config: dict[str, Any] | None,
    purpose: str,
) -> tuple[str, str]:
    """Run one script where AD Connect lives, locally or over WinRM.

    Returns (stdout, target host). Every caller here needs the same six-line
    local/remote dance; `purpose` is only used to name the host in the refusal,
    so an operator reads "sync health must be read on MVSU-AZURE" rather than a
    message about whichever function happened to be first.
    """
    adsync = adsync_config or {}
    if execution == SyncExecution.WINRM:
        remote = winrm_host or expected_host
        if not remote:
            raise AdSyncError("winrm_host is not configured for remote AD sync.")
        completed = _winrm_invoke_script(
            remote,
            script,
            powershell_path=powershell_path,
            timeout_seconds=timeout_seconds,
            bind_user=bind_user,
            bind_password=bind_password,
            adsync=adsync,
        )
        target_host = remote
    else:
        host = current_host()
        if require_local_host and not host_matches(expected_host):
            raise AdSyncError(f"{purpose} must run on {expected_host}. This server is {host}.")
        completed = _run_powershell(
            script,
            powershell_path=powershell_path,
            timeout_seconds=timeout_seconds,
        )
        target_host = host

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        raise AdSyncError(
            explain_winrm_failure(
                (stderr or stdout or f"{purpose} failed.").strip(),
                host=target_host,
                account=bind_user,
            )
        )
    if not stdout and stderr:
        # Exit code 0 with nothing on stdout and something on stderr. The
        # scheduled-task path can land here: `exit` inside a remote scriptblock
        # ends the remote pipeline without failing the local process, so the
        # remote error arrives as an error record while the return code stays 0.
        # Treating that as success hands the caller an empty payload, which then
        # reads as "the reply was not readable JSON" instead of the real error.
        raise AdSyncError(
            explain_winrm_failure(stderr, host=target_host, account=bind_user)
        )
    return stdout, target_host


def collect_sync_health(
    *,
    powershell_path: str = "powershell.exe",
    timeout_seconds: int = 180,
    execution: SyncExecution = SyncExecution.LOCAL,
    expected_host: str = "MVSU-AZURE",
    winrm_host: str | None = None,
    require_local_host: bool = True,
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
    event_hours: int = 24,
    runs_per_connector: int = 10,
) -> dict[str, Any]:
    """Read the sync engine's own state. Read-only; runs no cycle and no repair."""
    if platform.system() != "Windows":
        raise AdSyncError("Azure AD Connect health can only be read from Windows.")

    raw, target_host = _run_on_sync_host(
        _sync_health_script(
            event_hours=max(1, int(event_hours)),
            runs_per_connector=max(1, int(runs_per_connector)),
        ),
        powershell_path=powershell_path,
        timeout_seconds=timeout_seconds,
        execution=execution,
        expected_host=expected_host,
        winrm_host=winrm_host,
        require_local_host=require_local_host,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
        purpose="AD Connect health",
    )
    return {
        "host": current_host(),
        "target_host": target_host,
        "execution": execution.value,
        "raw": raw,
    }


def run_sync_heal(
    action: str,
    *,
    connector: str = "",
    attribute: str = "",
    powershell_path: str = "powershell.exe",
    timeout_seconds: int = 600,
    execution: SyncExecution = SyncExecution.LOCAL,
    expected_host: str = "MVSU-AZURE",
    winrm_host: str | None = None,
    require_local_host: bool = True,
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply one whitelisted repair to the sync engine on the sync host."""
    if platform.system() != "Windows":
        raise AdSyncError("Azure AD Connect repairs can only be run from Windows.")
    if action not in HEAL_ACTION_SCRIPTS:
        raise AdSyncError(f"'{action}' is not a sync heal Warden knows how to run.")
    if action in {"refresh_connector_schema", "confirm_pending_exports"} and not connector.strip():
        raise AdSyncError(f"'{action}' needs the connector name it should be applied to.")

    raw, target_host = _run_on_sync_host(
        _heal_script(action, connector=connector.strip(), attribute=attribute.strip()),
        powershell_path=powershell_path,
        timeout_seconds=timeout_seconds,
        execution=execution,
        expected_host=expected_host,
        winrm_host=winrm_host,
        require_local_host=require_local_host,
        bind_user=bind_user,
        bind_password=bind_password,
        adsync_config=adsync_config,
        purpose="AD Connect repairs",
    )
    return {
        "host": current_host(),
        "target_host": target_host,
        "execution": execution.value,
        "action": action,
        "raw": raw,
    }


def diagnose_object_sync(
    distinguished_name: str,
    *,
    powershell_path: str = "powershell.exe",
    timeout_seconds: int = 120,
    execution: SyncExecution = SyncExecution.LOCAL,
    expected_host: str = "MVSU-AZURE",
    winrm_host: str | None = None,
    require_local_host: bool = True,
    bind_user: str = "",
    bind_password: str = "",
    adsync_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read AD Connect's own view of one object. Read-only; runs no sync cycle."""
    if platform.system() != "Windows":
        raise AdSyncError("Azure AD Connect diagnostics can only be read from Windows.")
    if not distinguished_name.strip():
        raise AdSyncError("A distinguished name is required to query the connector space.")

    adsync = adsync_config or {}
    script = _object_diagnostic_script(distinguished_name.strip())

    if execution == SyncExecution.WINRM:
        remote = winrm_host or expected_host
        if not remote:
            raise AdSyncError("winrm_host is not configured for remote AD sync.")
        completed = _winrm_invoke_script(
            remote,
            script,
            powershell_path=powershell_path,
            timeout_seconds=timeout_seconds,
            bind_user=bind_user,
            bind_password=bind_password,
            adsync=adsync,
        )
        target_host = remote
    else:
        host = current_host()
        if require_local_host and not host_matches(expected_host):
            raise AdSyncError(
                f"AD Connect diagnostics must run on {expected_host}. This server is {host}."
            )
        completed = _run_powershell(
            script,
            powershell_path=powershell_path,
            timeout_seconds=timeout_seconds,
        )
        target_host = host

    if completed.returncode != 0:
        raise AdSyncError(
            explain_winrm_failure(
                (completed.stderr or completed.stdout or "Unable to read AD Connect state.").strip(),
                host=target_host,
                account=bind_user,
            )
        )

    return {
        "host": current_host(),
        "target_host": target_host,
        "execution": execution.value,
        "raw": (completed.stdout or "").strip(),
    }
