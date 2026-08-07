<#
.SYNOPSIS
    Verify that Warden is local-only and that the published HTTPS endpoint is healthy.

.DESCRIPTION
    Checks, in order:
      1. The backend answers on 127.0.0.1:8080.
      2. The backend does NOT answer on any non-loopback address of this host.
      3. Tailscale Funnel is not enabled.
      4. Tailscale Serve proxies to the backend and the published URL is live.
      5. Unauthenticated API calls are refused when sign-in is enabled.

    Exits non-zero if any check fails, so it can gate an upgrade.

    Two postures, and -Posture says which. They do not just differ in what is
    worth checking — two checks invert, so running the wrong one reports a
    correct install as broken:

      tailscale (default)  The backend is loopback-only and Tailscale Serve
                           terminates TLS on this host. An open backend port on
                           a routable address is a finding. Funnel and Serve are
                           checked.

      public               nginx terminates TLS on a different machine and
                           reaches the backend over the LAN, so the backend port
                           is *meant* to be open on a routable address — the
                           control is the Windows Firewall scope, which cannot be
                           tested from this host. Check 2 reports the listener
                           instead of failing it, and the Tailscale checks are
                           skipped rather than failed for a missing CLI.

    -PublicUrl is the published URL in either posture.

.EXAMPLE
    .\Test-WardenDeployment.ps1 -PublicUrl https://warden.mvsu.edu

.EXAMPLE
    .\Test-WardenDeployment.ps1 -PublicUrl https://mvsu-azure.tailnet-name.ts.net
#>
[CmdletBinding()]
param(
    [int]$BackendPort = 8080,
    # -TailnetUrl kept as an alias: the parameter generalized when the app moved
    # off the tailnet, and the runbooks and scheduled tasks that call this script
    # by its old name must keep working through the cutover.
    [Alias('TailnetUrl')]
    [string]$PublicUrl = '',
    [ValidateSet('tailscale', 'public')]
    [string]$Posture = 'tailscale',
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
    if ($Posture -eq 'public') {
        # Deliberately not a pass/fail. The listener has to be open here for
        # nginx to reach it at all; what makes that safe is the firewall rule
        # scoping it to the proxy's address, and that can only be verified by
        # curling from a third machine — see the guide's §3.2.
        Write-Host ("INFO  backend-on-$address — TCP {0} is {1} (public posture: scope it to the nginx host in Windows Firewall, then confirm from a third machine)" -f `
            $BackendPort, $(if ($reachable.TcpTestSucceeded) { 'open' } else { 'CLOSED — nginx cannot reach the backend' }))
        continue
    }
    Add-Result "backend-not-on-$address" (-not $reachable.TcpTestSucceeded) `
        $(if ($reachable.TcpTestSucceeded) { "TCP $BackendPort is OPEN on $address — bind to 127.0.0.1 only" } else { "TCP $BackendPort closed on $address" })
}

# 3. Funnel must be off.
# 'funnel status' echoes the whole Serve config once Serve is configured, so its
# text cannot distinguish "no Funnel" from "Funnel on". AllowFunnel in the JSON
# config is the only reliable signal.
if ($Posture -eq 'public') {
    Write-Host 'SKIP  funnel-disabled, serve-configured — public posture, nginx terminates TLS.'
}
elseif (Test-Path $TailscaleExe) {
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

# 5. Published endpoint health and unauthenticated refusal
if ($PublicUrl) {
    try {
        $live = Invoke-WebRequest -Uri "$PublicUrl/api/livez" -UseBasicParsing -TimeoutSec 15
        Add-Result 'published-livez' ($live.StatusCode -eq 200) "HTTP $($live.StatusCode) from $PublicUrl"
    }
    catch {
        Add-Result 'published-livez' $false $_.Exception.Message
    }

    # A refusal is the expected outcome here, and Windows PowerShell 5.1 raises it
    # as a terminating error (it has no -SkipHttpErrorCheck), so read the status
    # from either the response or the exception.
    $status = 0
    $failureDetail = ''
    $jobsArgs = @{ Uri = "$PublicUrl/api/jobs"; UseBasicParsing = $true; TimeoutSec = 15 }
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
        Add-Result 'unauthenticated-refused' $false "no response from $PublicUrl/api/jobs — $failureDetail"
    }
    else {
        Add-Result 'unauthenticated-refused' ($status -in 401, 403) "GET /api/jobs returned HTTP $status without a session"
    }
}
else {
    Write-Host 'SKIP  published-endpoint checks — pass -PublicUrl to include them.'
}

Write-Host ''
if ($failures.Count -gt 0) {
    Write-Error "Deployment verification failed: $($failures -join ', ')"
    exit 1
}
Write-Host 'All deployment checks passed.'
