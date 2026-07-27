<#
.SYNOPSIS
    Verify that Warden is local-only and that the tailnet HTTPS endpoint is healthy.

.DESCRIPTION
    Checks, in order:
      1. The backend answers on 127.0.0.1:8080.
      2. The backend does NOT answer on any non-loopback address of this host.
      3. Tailscale Funnel is not enabled.
      4. Tailscale Serve proxies to the backend and the tailnet URL is live.
      5. Unauthenticated API calls are refused when sign-in is enabled.

    Exits non-zero if any check fails, so it can gate an upgrade.

.EXAMPLE
    .\Test-WardenDeployment.ps1 -TailnetUrl https://mvsu-azure.tailnet-name.ts.net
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

# 3. Funnel must be off.
# 'funnel status' echoes the whole Serve config once Serve is configured, so its
# text cannot distinguish "no Funnel" from "Funnel on". AllowFunnel in the JSON
# config is the only reliable signal.
if (Test-Path $TailscaleExe) {
    $funnelOn = $false
    $funnelDetail = 'No Funnel entries in the serve config.'
    $serveJson = & $TailscaleExe serve status --json 2>&1 | Out-String
    $parsed = $null
    try { $parsed = $serveJson | ConvertFrom-Json } catch { $parsed = $null }
    if ($null -ne $parsed -and $parsed.PSObject.Properties.Name -contains 'AllowFunnel') {
        $exposed = @($parsed.AllowFunnel.PSObject.Properties | Where-Object { $_.Value })
        if ($exposed.Count -gt 0) {
            $funnelOn = $true
            $funnelDetail = "Funnel is ENABLED for: $($exposed.Name -join ', ') — Warden must never be public."
        }
    }
    elseif ($null -eq $parsed) {
        # Older CLI without --json: fall back to the text form.
        $funnelText = & $TailscaleExe funnel status 2>&1 | Out-String
        $funnelOn = $funnelText -match 'Funnel on'
        $funnelDetail = $funnelText.Trim()
    }
    Add-Result 'funnel-disabled' (-not $funnelOn) $funnelDetail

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

    # A refusal is the expected outcome here, and Windows PowerShell 5.1 raises it
    # as a terminating error (it has no -SkipHttpErrorCheck), so read the status
    # from either the response or the exception.
    $status = 0
    $failureDetail = ''
    $jobsArgs = @{ Uri = "$TailnetUrl/api/jobs"; UseBasicParsing = $true; TimeoutSec = 15 }
    if ($PSVersionTable.PSVersion.Major -ge 6) { $jobsArgs['SkipHttpErrorCheck'] = $true }
    try {
        $jobs = Invoke-WebRequest @jobsArgs
        $status = [int]$jobs.StatusCode
    }
    catch {
        if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
        else { $failureDetail = $_.Exception.Message }
    }
    if ($status -eq 0) {
        Add-Result 'unauthenticated-refused' $false "no response from $TailnetUrl/api/jobs — $failureDetail"
    }
    else {
        Add-Result 'unauthenticated-refused' ($status -in 401, 403) "GET /api/jobs returned HTTP $status without a session"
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
