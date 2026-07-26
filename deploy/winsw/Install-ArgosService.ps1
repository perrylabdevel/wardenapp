<#
.SYNOPSIS
    Install (or reinstall) the Argos AD Importer as a WinSW Windows service.

.DESCRIPTION
    Renders ArgosImporter.xml from its {{TOKENS}}, copies the WinSW wrapper and
    the rendered definition into the service directory, installs the service,
    and starts it. The application tree, virtualenv, and config.yaml must
    already exist at -AppRoot.

    Because every path and the service id come from parameters, this installs
    several independent instances side by side — useful for validating a new
    release against the running one before cutting over.

    Run from an elevated PowerShell session on the Argos host.

.EXAMPLE
    # Production instance
    .\Install-ArgosService.ps1 -WinSwExe C:\Downloads\WinSW-x64.exe

.EXAMPLE
    # Second instance for testing, alongside the first
    .\Install-ArgosService.ps1 -WinSwExe C:\Downloads\WinSW-x64.exe `
        -ServiceId ArgosImporterNext `
        -DisplayName 'Argos AD Importer (next)' `
        -AppRoot C:\ArgosImporter-next `
        -ServiceRoot C:\Services\ArgosImporterNext
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$ServiceId = 'ArgosImporter',
    [string]$DisplayName = 'Argos AD Importer',
    [string]$ServiceRoot = '',
    [string]$AppRoot = 'C:\ArgosImporter',
    [Parameter(Mandatory = $true)][string]$WinSwExe,
    [string]$ServiceAccount = ''
)

$ErrorActionPreference = 'Stop'

if (-not $ServiceRoot) { $ServiceRoot = "C:\Services\$ServiceId" }

if (-not (Test-Path $WinSwExe)) { throw "WinSW executable not found: $WinSwExe" }
if (-not (Test-Path $AppRoot)) { throw "Application root not found: $AppRoot" }

$configPath = Join-Path $AppRoot 'config.yaml'
if (-not (Test-Path $configPath)) {
    throw "config.yaml not found in $AppRoot. Copy config.example.yaml and edit it first."
}
if (-not (Test-Path (Join-Path $AppRoot '.venv\Scripts\python.exe'))) {
    throw "No virtualenv at $AppRoot\.venv. Create it and install requirements.txt first."
}

# The service must never publish the backend beyond loopback.
$configText = Get-Content $configPath -Raw
if ($configText -match '(?m)^\s*host:\s*0\.0\.0\.0') {
    Write-Warning 'config.yaml binds server.host to 0.0.0.0. Argos will refuse to start unless the exposure is explicitly acknowledged in security.binding.'
}

# Two instances on one host must not share a port or a pid file.
if ($configText -match '(?m)^\s*port:\s*(\d+)') {
    $port = [int]$Matches[1]
    $conflict = Get-CimInstance Win32_Service -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -ne $ServiceId -and $_.PathName -like '*ArgosImporter*' }
    if ($conflict) {
        Write-Host "Other Argos services on this host: $($conflict.Name -join ', ')"
        Write-Host "This instance will listen on port $port — confirm that is not already taken."
    }
}

New-Item -ItemType Directory -Force -Path $ServiceRoot | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $ServiceRoot 'logs') | Out-Null

$targetExe = Join-Path $ServiceRoot "$ServiceId.exe"
$targetXml = Join-Path $ServiceRoot "$ServiceId.xml"

if (Get-Service -Name $ServiceId -ErrorAction SilentlyContinue) {
    Write-Host "Existing service '$ServiceId' found — stopping and uninstalling before reinstall."
    if (Test-Path $targetExe) {
        & $targetExe stop 2>$null
        & $targetExe uninstall 2>$null
        Start-Sleep -Seconds 3
    }
}

if ($PSCmdlet.ShouldProcess($ServiceId, 'install WinSW service')) {
    Copy-Item -Path $WinSwExe -Destination $targetExe -Force

    # Render the template so the id, paths, and log directory match this instance.
    $template = Get-Content (Join-Path $PSScriptRoot 'ArgosImporter.xml') -Raw
    $rendered = $template.
        Replace('{{SERVICE_ID}}', $ServiceId).
        Replace('{{DISPLAY_NAME}}', $DisplayName).
        Replace('{{APP_ROOT}}', $AppRoot.TrimEnd('\')).
        Replace('{{SERVICE_ROOT}}', $ServiceRoot.TrimEnd('\'))
    if ($rendered -match '{{\w+}}') {
        throw "Unsubstituted token in the rendered service definition: $($Matches[0])"
    }
    Set-Content -Path $targetXml -Value $rendered -Encoding UTF8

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

Get-Service -Name $ServiceId | Format-List Name, DisplayName, Status, StartType
Write-Host "Definition: $targetXml"
Write-Host "Logs:       $(Join-Path $ServiceRoot 'logs')"
Write-Host 'Next: run Set-TailscaleServe.ps1 to publish the loopback listener over the tailnet.'
