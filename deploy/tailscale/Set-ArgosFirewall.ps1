<#
.SYNOPSIS
    Windows Firewall rules that keep the Argos backend port off the network.

.DESCRIPTION
    Defense in depth. config.yaml already binds Uvicorn to 127.0.0.1, so nothing
    should be listening on a routable address. These rules make a future
    misconfiguration fail closed instead of silently publishing the backend.

    Loopback traffic is never affected by Windows Firewall rules, so the local
    Tailscale Serve proxy keeps working.

.EXAMPLE
    .\Set-ArgosFirewall.ps1
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [int]$BackendPort = 8080,
    [string]$RuleName = 'Argos AD Importer - block inbound backend'
)

$ErrorActionPreference = 'Stop'

if (Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue) {
    Write-Host "Removing existing rule '$RuleName'…"
    Remove-NetFirewallRule -DisplayName $RuleName
}

if ($PSCmdlet.ShouldProcess($RuleName, "block inbound TCP $BackendPort")) {
    New-NetFirewallRule `
        -DisplayName $RuleName `
        -Description 'Argos is published through Tailscale Serve from loopback. No host on the LAN, tailnet, or internet may reach the backend port directly.' `
        -Direction Inbound `
        -Action Block `
        -Protocol TCP `
        -LocalPort $BackendPort `
        -Profile Any | Out-Null
}

Get-NetFirewallRule -DisplayName $RuleName |
    Format-List DisplayName, Enabled, Direction, Action, Profile

Write-Host ''
Write-Host "Verify with: .\Test-ArgosDeployment.ps1 -BackendPort $BackendPort"
