<#
.SYNOPSIS
    Publish the loopback Warden listener over the tailnet with Tailscale Serve.

.DESCRIPTION
    Serve terminates HTTPS on the tailnet and proxies to http://127.0.0.1:8080.
    Funnel (public internet exposure) is never configured here, and this script
    refuses to run if Funnel is already enabled on the node.

.EXAMPLE
    .\Set-TailscaleServe.ps1
.EXAMPLE
    # Publish a side-by-side test instance without touching the running endpoint
    .\Set-TailscaleServe.ps1 -BackendPort 8081 -HttpsPort 8443
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [int]$BackendPort = 8080,
    # Publish a second instance on its own tailnet HTTPS port (for example 8443)
    # to test a new release beside the running one. 443 is the default endpoint.
    [int]$HttpsPort = 443,
    [string]$TailscaleExe = 'C:\Program Files\Tailscale\tailscale.exe'
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path $TailscaleExe)) { throw "Tailscale CLI not found: $TailscaleExe" }

# 'funnel status' echoes the whole Serve config once Serve is configured, so its
# text cannot distinguish "no Funnel" from "Funnel on" — checking it would refuse
# to publish a second endpoint beside an existing one. AllowFunnel in the JSON
# config is the only reliable signal.
$serveJson = & $TailscaleExe serve status --json 2>&1 | Out-String
$parsed = $null
try { $parsed = $serveJson | ConvertFrom-Json } catch { $parsed = $null }
if ($null -ne $parsed -and $parsed.PSObject.Properties.Name -contains 'AllowFunnel') {
    $exposed = @($parsed.AllowFunnel.PSObject.Properties | Where-Object { $_.Value })
    if ($exposed.Count -gt 0) {
        Write-Warning "Funnel is enabled for: $($exposed.Name -join ', ')"
        throw 'Tailscale Funnel is enabled. Warden must never be exposed to the public internet — run Reset-TailscaleServe.ps1 and disable Funnel first.'
    }
}

if ($PSCmdlet.ShouldProcess("http://127.0.0.1:$BackendPort", "publish via Tailscale Serve on :$HttpsPort")) {
    if ($HttpsPort -eq 443) {
        & $TailscaleExe serve --bg "http://127.0.0.1:$BackendPort"
    }
    else {
        & $TailscaleExe serve --bg --https $HttpsPort "http://127.0.0.1:$BackendPort"
    }
    if ($LASTEXITCODE -ne 0) { throw "tailscale serve failed with exit code $LASTEXITCODE" }
}

& $TailscaleExe serve status

Write-Host ''
Write-Host 'Reminders:'
Write-Host '  - Restrict the node with tailnet grants/ACLs (for example tag:warden-server).'
Write-Host '  - Set security.web.trusted_hosts in config.yaml to this tailnet hostname.'
Write-Host '  - Set security.auth.redirect_url to https://<tailnet-host>/auth/callback.'
Write-Host '  - Never run: tailscale funnel'
