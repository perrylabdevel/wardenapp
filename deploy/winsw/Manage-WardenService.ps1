<#
.SYNOPSIS
    Start, stop, restart, upgrade, roll back, or uninstall the Warden service.

.DESCRIPTION
    Upgrade and Rollback deploy from a pinned git ref so a production host is
    never running an untagged working tree. Both stop the service, change the
    checkout, reinstall dependencies, and start the service again.

.EXAMPLE
    .\Manage-WardenService.ps1 -Action Upgrade -Ref v1.4.0
.EXAMPLE
    .\Manage-WardenService.ps1 -Action Rollback -Ref v1.3.2
.EXAMPLE
    # Act on a side-by-side test instance instead of production
    .\Manage-WardenService.ps1 -Action Status -ServiceId WardenNext -AppRoot C:\Warden-next
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Start', 'Stop', 'Restart', 'Status', 'Upgrade', 'Rollback', 'Uninstall')]
    [string]$Action,
    [string]$Ref = '',
    [string]$ServiceRoot = '',
    [string]$AppRoot = 'C:\Warden',
    [string]$ServiceId = 'Warden'
)

$ErrorActionPreference = 'Stop'
if (-not $ServiceRoot) { $ServiceRoot = "C:\Services\$ServiceId" }
$exe = Join-Path $ServiceRoot "$ServiceId.exe"

# Uninstall must be idempotent: tearing down an instance that was never fully
# installed, or re-running teardown after a partial one, has to succeed rather
# than block the cleanup it is part of. Every other action genuinely needs the
# wrapper.
if (-not (Test-Path $exe) -and $Action -ne 'Uninstall') {
    throw "Service wrapper not found: $exe. Run Install-WardenService.ps1 first."
}

function Invoke-Winsw([string]$verb) {
    & $exe $verb
    if ($LASTEXITCODE -ne 0) { throw "WinSW $verb failed with exit code $LASTEXITCODE" }
}

function Wait-ForStopped {
    for ($i = 0; $i -lt 30; $i++) {
        $svc = Get-Service -Name $ServiceId -ErrorAction SilentlyContinue
        if (-not $svc -or $svc.Status -eq 'Stopped') { return }
        Start-Sleep -Seconds 1
    }
    throw "Service $ServiceId did not stop within 30 seconds."
}

function Deploy-Ref([string]$gitRef) {
    if (-not $gitRef) { throw 'Upgrade and Rollback require -Ref (a tag or commit).' }
    Push-Location $AppRoot
    try {
        Write-Host "Fetching and checking out $gitRef…"
        git fetch --all --tags
        git checkout --detach $gitRef
        & (Join-Path $AppRoot '.venv\Scripts\python.exe') -m pip install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw "Dependency install failed with exit code $LASTEXITCODE" }
        Write-Host "Deployed $gitRef ($(git rev-parse --short HEAD))."
    }
    finally {
        Pop-Location
    }
}

switch ($Action) {
    'Start' { Invoke-Winsw 'start' }
    'Stop' { Invoke-Winsw 'stop'; Wait-ForStopped }
    'Restart' { Invoke-Winsw 'restart' }
    'Status' {
        Get-Service -Name $ServiceId | Format-List Name, Status, StartType
        & $exe status
    }
    'Uninstall' {
        if ($PSCmdlet.ShouldProcess($ServiceId, 'stop and uninstall')) {
            $registered = Get-Service -Name $ServiceId -ErrorAction SilentlyContinue
            if (Test-Path $exe) {
                Invoke-Winsw 'stop'; Wait-ForStopped; Invoke-Winsw 'uninstall'
            }
            elseif ($registered) {
                # Wrapper deleted but the service still registered — clean up
                # with the service controller directly.
                Write-Host "Wrapper missing; removing registered service $ServiceId with sc.exe."
                & sc.exe stop $ServiceId | Out-Null
                Wait-ForStopped
                & sc.exe delete $ServiceId | Out-Null
            }
            else {
                Write-Host "Service $ServiceId is not installed — nothing to uninstall."
            }
        }

        # A foreground smoke test (Phase 1 step 5) leaves a python.exe holding
        # every .pyd in the venv, which silently blocks the directory removal
        # that follows teardown.
        $stray = Get-CimInstance Win32_Process -Filter "Name LIKE '%python%'" |
            Where-Object { $_.ExecutablePath -like (Join-Path $AppRoot '*') }
        foreach ($proc in $stray) {
            Write-Host "Stopping stray instance PID $($proc.ProcessId) running from $AppRoot."
            Stop-Process -Id $proc.ProcessId -Force
        }
    }
    { $_ -in 'Upgrade', 'Rollback' } {
        if ($PSCmdlet.ShouldProcess($ServiceId, "$Action to $Ref")) {
            Invoke-Winsw 'stop'
            Wait-ForStopped
            Deploy-Ref $Ref
            Invoke-Winsw 'start'
            Start-Sleep -Seconds 5
            # Verify the port this instance actually listens on, not the default.
            $backendPort = 8080
            $configText = Get-Content (Join-Path $AppRoot 'config.yaml') -Raw -Encoding UTF8
            if ($configText -match '(?m)^\s*port:\s*(\d+)') { $backendPort = [int]$Matches[1] }
            & (Join-Path $PSScriptRoot '..\tailscale\Test-WardenDeployment.ps1') -BackendPort $backendPort
        }
    }
}
