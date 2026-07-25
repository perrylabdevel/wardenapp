<#
.SYNOPSIS
    Install (or reinstall) the Argos AD Importer as a WinSW Windows service.

.DESCRIPTION
    Copies the WinSW wrapper and service definition into the service directory,
    installs the service, and starts it. The application tree, virtualenv, and
    config.yaml must already exist at -AppRoot.

    Run from an elevated PowerShell session on the Argos host.

.EXAMPLE
    .\Install-ArgosService.ps1 -WinSwExe C:\Downloads\WinSW-x64.exe
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$ServiceRoot = 'C:\Services\ArgosImporter',
    [string]$AppRoot = 'C:\ArgosImporter',
    [Parameter(Mandatory = $true)][string]$WinSwExe,
    [string]$ServiceAccount = '',
    [string]$ServiceId = 'ArgosImporter'
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path $WinSwExe)) { throw "WinSW executable not found: $WinSwExe" }
if (-not (Test-Path $AppRoot)) { throw "Application root not found: $AppRoot" }
if (-not (Test-Path (Join-Path $AppRoot 'config.yaml'))) {
    throw "config.yaml not found in $AppRoot. Copy config.example.yaml and edit it first."
}

# The service must never publish the backend beyond loopback.
$configText = Get-Content (Join-Path $AppRoot 'config.yaml') -Raw
if ($configText -match '(?m)^\s*host:\s*0\.0\.0\.0') {
    Write-Warning 'config.yaml binds server.host to 0.0.0.0. Argos will refuse to start unless the exposure is explicitly acknowledged in security.binding.'
}

New-Item -ItemType Directory -Force -Path $ServiceRoot | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $ServiceRoot 'logs') | Out-Null

$targetExe = Join-Path $ServiceRoot "$ServiceId.exe"
$targetXml = Join-Path $ServiceRoot "$ServiceId.xml"

if (Get-Service -Name $ServiceId -ErrorAction SilentlyContinue) {
    Write-Host "Existing service found — stopping and uninstalling before reinstall."
    & $targetExe stop 2>$null
    & $targetExe uninstall 2>$null
    Start-Sleep -Seconds 3
}

if ($PSCmdlet.ShouldProcess($ServiceId, 'install WinSW service')) {
    Copy-Item -Path $WinSwExe -Destination $targetExe -Force
    Copy-Item -Path (Join-Path $PSScriptRoot 'ArgosImporter.xml') -Destination $targetXml -Force

    & $targetExe install
    if ($LASTEXITCODE -ne 0) { throw "WinSW install failed with exit code $LASTEXITCODE" }

    if ($ServiceAccount) {
        Write-Host "Set the service identity to $ServiceAccount with:"
        Write-Host "  sc.exe config $ServiceId obj= `"$ServiceAccount`" password= `"<from vault>`""
        Write-Host 'Passwords are never accepted as a parameter to this script.'
    }

    & $targetExe start
    if ($LASTEXITCODE -ne 0) { throw "WinSW start failed with exit code $LASTEXITCODE" }
}

Get-Service -Name $ServiceId | Format-List Name, Status, StartType
Write-Host "Logs: $(Join-Path $ServiceRoot 'logs')"
Write-Host 'Next: run Set-TailscaleServe.ps1 to publish the loopback listener over the tailnet.'
