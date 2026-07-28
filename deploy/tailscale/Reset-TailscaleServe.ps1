<#
.SYNOPSIS
    Remove all Tailscale Serve and Funnel configuration from this node.

.DESCRIPTION
    Emergency revocation: after this runs, no tailnet HTTPS endpoint proxies to
    Warden. The service keeps running on loopback and stays reachable from the
    console of the host itself.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TailscaleExe = 'C:\Program Files\Tailscale\tailscale.exe'
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path $TailscaleExe)) { throw "Tailscale CLI not found: $TailscaleExe" }

if ($PSCmdlet.ShouldProcess('tailscale serve/funnel', 'reset')) {
    & $TailscaleExe serve reset
    & $TailscaleExe funnel reset 2>$null
}

& $TailscaleExe serve status
Write-Host 'Serve and Funnel configuration cleared. Revoke operator sessions too:'
Write-Host '  POST /api/auth/sessions/revoke-all  (X-Warden-Confirm: REVOKE)'
