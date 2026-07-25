<#
.SYNOPSIS
    Verify that Argos is local-only and that the tailnet HTTPS endpoint is healthy.

.DESCRIPTION
    Checks, in order:
      1. The backend answers on 127.0.0.1:8080.
      2. The backend does NOT answer on any non-loopback address of this host.
      3. Tailscale Funnel is not enabled.
      4. Tailscale Serve proxies to the backend and the tailnet URL is live.
      5. Unauthenticated API calls are refused when sign-in is enabled.

    Exits non-zero if any check fails, so it can gate an upgrade.

.EXAMPLE
    .\Test-ArgosDeployment.ps1 -TailnetUrl https://mvsu-azure.tailnet-name.ts.net
#>
[CmdletBinding()]
param(
    [int]$BackendPort = 8080,
    [string]$TailnetUrl = '',
    [string]$TailscaleExe = 'C:\Program Files\Tailscale\tailscale.exe'
)

$ErrorActionPreference = 'Continue'
$failures = @()

function Add-Result([string]$name, [bool]$ok, [string]$detail) {
    $status = if ($ok) { 'PASS' } else { 'FAIL' }
    Write-Host ("{0,-5} {1} — {2}" -f $status, $name, $detail)
    if (-not $ok) { $script:failures += $name }
}

# 1. Loopback liveness
try {
    $response = Invoke-WebRequest -Uri "http://127.0.0.1:$BackendPort/api/livez" -UseBasicParsing -TimeoutSec 10
    Add-Result 'backend-loopback' ($response.StatusCode -eq 200) "HTTP $($response.StatusCode) on 127.0.0.1:$BackendPort"
}
catch {
    Add-Result 'backend-loopback' $false "no response on 127.0.0.1:$BackendPort — $($_.Exception.Message)"
}

# 2. The backend must not answer on a routable address
$addresses = Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
    Select-Object -ExpandProperty IPAddress -Unique
foreach ($address in $addresses) {
    $reachable = Test-NetConnection -ComputerName $address -Port $BackendPort -WarningAction SilentlyContinue
    Add-Result "backend-not-on-$address" (-not $reachable.TcpTestSucceeded) `
        $(if ($reachable.TcpTestSucceeded) { "TCP $BackendPort is OPEN on $address — bind to 127.0.0.1 only" } else { "TCP $BackendPort closed on $address" })
}

# 3. Funnel must be off
if (Test-Path $TailscaleExe) {
    $funnel = & $TailscaleExe funnel status 2>&1 | Out-String
    $funnelOff = $funnel -match 'No serve config|Funnel is not|not running'
    Add-Result 'funnel-disabled' $funnelOff $funnel.Trim()

    # 4. Serve must point at the loopback backend
    $serve = & $TailscaleExe serve status 2>&1 | Out-String
    Add-Result 'serve-configured' ($serve -match "127\.0\.0\.1:$BackendPort") $serve.Trim()
}
else {
    Add-Result 'tailscale-cli' $false "Tailscale CLI not found at $TailscaleExe"
}

# 5. Tailnet endpoint health and unauthenticated refusal
if ($TailnetUrl) {
    try {
        $live = Invoke-WebRequest -Uri "$TailnetUrl/api/livez" -UseBasicParsing -TimeoutSec 15
        Add-Result 'tailnet-livez' ($live.StatusCode -eq 200) "HTTP $($live.StatusCode) from $TailnetUrl"
    }
    catch {
        Add-Result 'tailnet-livez' $false $_.Exception.Message
    }

    try {
        $jobs = Invoke-WebRequest -Uri "$TailnetUrl/api/jobs" -UseBasicParsing -TimeoutSec 15 -SkipHttpErrorCheck
        $refused = $jobs.StatusCode -in 401, 403
        Add-Result 'unauthenticated-refused' $refused "GET /api/jobs returned HTTP $($jobs.StatusCode) without a session"
    }
    catch {
        Add-Result 'unauthenticated-refused' $false $_.Exception.Message
    }
}
else {
    Write-Host 'SKIP  tailnet checks — pass -TailnetUrl to include them.'
}

Write-Host ''
if ($failures.Count -gt 0) {
    Write-Error "Deployment verification failed: $($failures -join ', ')"
    exit 1
}
Write-Host 'All deployment checks passed.'
