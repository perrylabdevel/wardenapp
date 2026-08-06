<#
.SYNOPSIS
Read-only, end-to-end diagnosis of why one hybrid account will not sync.

.DESCRIPTION
Run this ON THE AZURE AD CONNECT SERVER (MVSU-AZURE) in an ELEVATED Windows
PowerShell 5.1 session. It changes nothing: no sync cycles, no writes to AD,
Entra, or Exchange.

It collects, in the order the object actually travels:

  1. Environment      host, elevation, ADSync service, AAD Connect version,
                      scheduler state, configured source anchor attribute
  2. On-prem AD       the object, both candidate anchors, the out-of-box sync
                      filters, and replication metadata for the attributes that
                      decide identity
  3. AD Connect       connectors, directory partitions and container filters,
                      run history with step-level errors, pending change counts
  4. Connector space  the AD-side CS object AND the Entra-side CS object (found
                      by the anchor), dumped in full, including join state,
                      pending holograms, and export errors
  5. Entra            the live user, anything else holding the same anchor,
                      deleted objects, and address collisions
  6. Exchange Online  active and soft-deleted mailboxes holding the addresses

Everything lands in a timestamped folder: a transcript, one file per section,
a JSON dump, and a summary listing the red flags found.

.PARAMETER SamAccountName
The on-prem sAMAccountName. The AD object is resolved from this, so a renamed
or moved object is still found (unlike a stale DN).

.PARAMETER UserPrincipalName
The UPN to look for in Entra and Exchange. Defaults to the AD object's UPN.

.PARAMETER SkipGraph
Skip section 5. Graph needs an interactive sign-in (device code).

.PARAMETER SkipExchange
Skip section 6. Exchange Online needs an interactive sign-in.

.EXAMPLE
.\Diagnose-HybridSyncLink.ps1 -SamAccountName mikayla.carter

.EXAMPLE
.\Diagnose-HybridSyncLink.ps1 -SamAccountName mikayla.carter -SkipGraph -SkipExchange

.NOTES
Save this file as UTF-8 with BOM or plain ASCII. Windows PowerShell 5.1
decodes a BOM-less script as ANSI, which turns any non-ASCII character into
mojibake - and some of those bytes are smart quotes, which PowerShell treats
as string delimiters. That produces a cascade of parse errors far from the
actual character.

Read-only by construction: no Set-*, Remove-*, Start-ADSyncSyncCycle, or
Invoke-ADSyncRunProfile calls anywhere in this file. The only thing it creates
is its own output folder on disk.
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$SamAccountName,

    [string]$UserPrincipalName = "",

    [string]$OutputFolder = "",

    [switch]$SkipGraph,

    [switch]$SkipExchange
)

$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"

# ---------------------------------------------------------------------------
# Output plumbing
# ---------------------------------------------------------------------------

if (-not $OutputFolder) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $OutputFolder = Join-Path (Get-Location) "HybridSyncDiag-$SamAccountName-$stamp"
}
if (-not (Test-Path $OutputFolder)) {
    New-Item -ItemType Directory -Path $OutputFolder -Force | Out-Null
}
$OutputFolder = (Resolve-Path $OutputFolder).Path

Start-Transcript -Path (Join-Path $OutputFolder "transcript.log") -Force | Out-Null

# Everything collected, dumped as JSON at the end for a second pair of eyes.
$Data = [ordered]@{}
$RedFlags = New-Object System.Collections.ArrayList
$Notes = New-Object System.Collections.ArrayList

function Write-Section {
    param([string]$Title)
    Write-Host ""
    Write-Host ("=" * 78) -ForegroundColor DarkCyan
    Write-Host "  $Title" -ForegroundColor Cyan
    Write-Host ("=" * 78) -ForegroundColor DarkCyan
}

function Write-Step {
    param([string]$Text)
    Write-Host "-- $Text" -ForegroundColor Yellow
}

function Add-RedFlag {
    param([string]$Text, [string]$Action = "")
    [void]$RedFlags.Add([pscustomobject]@{ Finding = $Text; Action = $Action })
    Write-Host "   [RED FLAG] $Text" -ForegroundColor Red
    if ($Action) { Write-Host "              -> $Action" -ForegroundColor Red }
}

function Add-Note {
    param([string]$Text)
    [void]$Notes.Add($Text)
    Write-Host "   $Text" -ForegroundColor Gray
}

function Save-Section {
    param([string]$Name, $Object)
    $path = Join-Path $OutputFolder $Name
    try {
        $Object | Format-List * | Out-File -FilePath $path -Encoding UTF8 -Width 500
    } catch {
        "Could not format: $($_.Exception.Message)" | Out-File -FilePath $path -Encoding UTF8
    }
}

function Format-ErrorObject {
    <# Sync/export errors are objects; printing one yields only its type name. #>
    param($ErrorObject)
    if ($null -eq $ErrorObject) { return "" }
    if ($ErrorObject -is [string]) { return $ErrorObject }
    $parts = @()
    foreach ($name in @('ErrorType', 'ErrorName', 'ErrorCode', 'ErrorMessage', 'ErrorText',
                        'Message', 'ServerErrorDetail', 'DateOccurred', 'RetryCount',
                        'AttributeName', 'ObjectDn', 'Value')) {
        if ($ErrorObject.PSObject.Properties.Name -contains $name) {
            $value = $ErrorObject.$name
            if ("$value") { $parts += "${name}=$value" }
        }
    }
    if ($parts.Count -gt 0) { return ($parts -join "; ") }
    return ($ErrorObject | Format-List * | Out-String).Trim()
}

function Get-SafeProperty {
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    if ($Object.PSObject.Properties.Name -contains $Name) { return $Object.$Name }
    return $null
}

function Test-TcpEndpoint {
    <# Plain TCP reachability with a bounded wait - Test-NetConnection can hang. #>
    param([string]$ComputerName, [int]$Port = 443, [int]$TimeoutMs = 5000)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($ComputerName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function ConvertTo-AnchorBase64 {
    <# The base64 AD Connect uses as sourceAnchor for a GUID or raw byte value. #>
    param($Value)
    if ($null -eq $Value) { return "" }
    if ($Value -is [Guid]) { return [Convert]::ToBase64String($Value.ToByteArray()) }
    if ($Value -is [byte[]]) { return [Convert]::ToBase64String($Value) }
    try { return [Convert]::ToBase64String(([Guid]$Value).ToByteArray()) } catch { return "" }
}

function ConvertTo-AadConnectorSpaceDn {
    <# The Entra connector space keys objects as CN={<hex of the ASCII anchor>}. #>
    param([string]$Anchor)
    if (-not $Anchor) { return "" }
    $hex = -join ([System.Text.Encoding]::ASCII.GetBytes($Anchor) | ForEach-Object { $_.ToString("X2") })
    return "CN={$hex}"
}

Write-Host ""
Write-Host "Hybrid sync-link diagnosis for '$SamAccountName'" -ForegroundColor Green
Write-Host "Output folder: $OutputFolder" -ForegroundColor Green
Write-Host "This script is read-only. It runs no sync cycles and writes nothing." -ForegroundColor Green

# ---------------------------------------------------------------------------
# 1. Environment
# ---------------------------------------------------------------------------

Write-Section "1. Environment"

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$elevated = (New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
$adSyncService = Get-Service -Name ADSync -ErrorAction SilentlyContinue

$adSyncServiceStatus = "NotInstalled"
if ($adSyncService) { $adSyncServiceStatus = "$($adSyncService.Status)" }

$env1 = [ordered]@{
    ComputerName   = $env:COMPUTERNAME
    RunAs          = $identity.Name
    Elevated       = $elevated
    PSVersion      = "$($PSVersionTable.PSVersion)"
    Is64BitProcess = [Environment]::Is64BitProcess
    ADSyncService  = $adSyncServiceStatus
}

Write-Step "Host and session"
Add-Note "Host: $($env:COMPUTERNAME); running as $($identity.Name); elevated=$elevated; PS $($PSVersionTable.PSVersion)"

if (-not $elevated) {
    Add-RedFlag "This session is not elevated." "Re-run from an elevated Windows PowerShell prompt - the connector-space cmdlets will not answer otherwise."
}
if (-not [Environment]::Is64BitProcess) {
    Add-RedFlag "This is a 32-bit PowerShell process." "Use the 64-bit Windows PowerShell - the ADSync module misbehaves under 32-bit."
}
if ($PSVersionTable.PSVersion.Major -ge 6) {
    Add-RedFlag "This is PowerShell $($PSVersionTable.PSVersion), not Windows PowerShell 5.1." "Run in Windows PowerShell 5.1 - the ADSync module is not supported on PS 7."
}
if (-not $adSyncService) {
    Add-RedFlag "No ADSync service on this machine." "Run this on the Azure AD Connect server."
} elseif ($adSyncService.Status -ne "Running") {
    Add-RedFlag "The ADSync service is '$($adSyncService.Status)'." "Start the 'Microsoft Azure AD Sync' service."
}

Write-Step "ADSync module and version"
try {
    Import-Module ADSync -ErrorAction Stop
    $adSyncModule = Get-Module ADSync
    $env1.ADSyncModuleVersion = "$($adSyncModule.Version)"
    $installed = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Azure AD Connect" -ErrorAction SilentlyContinue
    $env1.AadConnectVersion = "$(Get-SafeProperty $installed 'CurrentVersion')"
    Add-Note "ADSync module $($adSyncModule.Version); AAD Connect $($env1.AadConnectVersion)"
} catch {
    Add-RedFlag "Could not import the ADSync module: $($_.Exception.Message)" "Everything from section 3 on will be blank."
}

Write-Step "Scheduler"
try {
    $scheduler = Get-ADSyncScheduler
    $env1.SyncCycleEnabled = [bool]$scheduler.SyncCycleEnabled
    $env1.StagingModeEnabled = [bool]$scheduler.StagingModeEnabled
    $env1.SyncCycleInProgress = [bool]$scheduler.SyncCycleInProgress
    $env1.NextSyncCycle = "$($scheduler.NextSyncCycleStartTimeInUTC)"
    Add-Note "SyncCycleEnabled=$($scheduler.SyncCycleEnabled); StagingMode=$($scheduler.StagingModeEnabled); InProgress=$($scheduler.SyncCycleInProgress)"
    if ($scheduler.StagingModeEnabled) {
        Add-RedFlag "AD Connect is in STAGING MODE." "A staging server imports and synchronizes but never exports. Nothing will ever reach Entra from here."
    }
    if (-not $scheduler.SyncCycleEnabled) {
        Add-RedFlag "The sync scheduler is disabled." "Scheduled cycles are off; only manual runs happen."
    }
} catch {
    Add-Note "Get-ADSyncScheduler failed: $($_.Exception.Message)"
}

Write-Step "Global settings (source anchor)"
try {
    $globalSettings = Get-ADSyncGlobalSettings
    $parameters = @{}
    foreach ($parameter in $globalSettings.Parameters) { $parameters[$parameter.Name] = "$($parameter.Value)" }
    $env1.SourceAnchorAttribute = $parameters['Microsoft.SourceAnchorAttribute']
    if (-not $env1.SourceAnchorAttribute) {
        foreach ($key in $parameters.Keys) {
            if ($key -match 'SourceAnchor' -and "$($parameters[$key])") {
                $env1.SourceAnchorAttribute = "$($parameters[$key]) (from $key)"
                break
            }
        }
    }
    $env1.ConsistencyGuidFeature = $parameters['Microsoft.OptionalFeature.ConsistencyGuid']
    if (-not $env1.ConsistencyGuidFeature) {
        foreach ($key in $parameters.Keys) {
            if ($key -match 'ConsistencyGuid' -and "$($parameters[$key])") {
                $env1.ConsistencyGuidFeature = "$($parameters[$key]) (from $key)"
                break
            }
        }
    }
    if (-not $env1.SourceAnchorAttribute) {
        Add-Note "No source anchor parameter found by name - see 01-GlobalSettings.csv for the full list."
    }
    $env1.DirSyncFeatures = $parameters['Microsoft.DirSyncFeatures']
    Add-Note "SourceAnchorAttribute = $($env1.SourceAnchorAttribute)"
    Add-Note "ConsistencyGuid feature = $($env1.ConsistencyGuidFeature)"
    $globalSettings.Parameters | Sort-Object Name |
        Select-Object Name, Value |
        Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "01-GlobalSettings.csv")
} catch {
    Add-Note "Get-ADSyncGlobalSettings failed: $($_.Exception.Message)"
}

$Data.Environment = $env1
Save-Section "01-Environment.txt" ([pscustomobject]$env1)

# ---------------------------------------------------------------------------
# 1b. Cloud connectivity and the sync service account
# ---------------------------------------------------------------------------

Write-Section "1b. Cloud connectivity and sync service account"

$connectivity = [ordered]@{}

Write-Step "Outbound reachability (TCP 443)"
# Required = Entra Connect v2 sync cannot work without it. Legacy = used by older
# tooling (MSOnline, Azure AD Graph); unreachable there is a note, not a fault.
$endpoints = @(
    @{ Name = 'login.microsoftonline.com';            Required = $true },
    @{ Name = 'adminwebservice.microsoftonline.com';  Required = $true },
    @{ Name = 'provisioningapi.microsoftonline.com';  Required = $false },
    @{ Name = 'graph.windows.net';                    Required = $false }
)
foreach ($endpoint in $endpoints) {
    $name = $endpoint.Name
    $resolves = $true
    try {
        Resolve-DnsName -Name $name -ErrorAction Stop | Out-Null
    } catch {
        $resolves = $false
    }
    $reachable = $false
    if ($resolves) { $reachable = Test-TcpEndpoint -ComputerName $name -Port 443 }
    $connectivity["Tcp_$name"] = $reachable
    $connectivity["Dns_$name"] = $resolves

    if ($reachable) {
        Add-Note "$name : reachable"
    } elseif (-not $resolves) {
        if ($endpoint.Required) {
            Add-RedFlag "$name does not resolve in DNS." "The sync engine cannot find the tenant endpoint. Check DNS and any split-horizon or filtering."
        } else {
            Add-Note "$name : does not resolve (legacy endpoint, not used by Entra Connect v2 sync)"
        }
    } else {
        if ($endpoint.Required) {
            Add-RedFlag "$name is NOT reachable on TCP 443." "The sync engine cannot talk to the tenant from this host. Check the firewall and proxy."
        } else {
            Add-Note "$name : not reachable on 443 (legacy endpoint, not used by Entra Connect v2 sync - not a fault on its own)"
        }
    }
}

Write-Step "WinHTTP proxy"
try {
    $proxy = (netsh winhttp show proxy) -join " "
    $connectivity.WinHttpProxy = $proxy.Trim()
    Add-Note "netsh winhttp: $($proxy.Trim())"
} catch {
    Add-Note "Could not read the WinHTTP proxy: $($_.Exception.Message)"
}

Write-Step "TLS 1.2 for .NET and SCHANNEL"
foreach ($path in @('HKLM:\SOFTWARE\Microsoft\.NETFramework\v4.0.30319',
                    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\.NETFramework\v4.0.30319')) {
    $key = Get-ItemProperty -Path $path -ErrorAction SilentlyContinue
    $systemDefault = Get-SafeProperty $key 'SystemDefaultTlsVersions'
    $strongCrypto = Get-SafeProperty $key 'SchUseStrongCrypto'
    $connectivity["$path|SystemDefaultTlsVersions"] = "$systemDefault"
    $connectivity["$path|SchUseStrongCrypto"] = "$strongCrypto"
    Add-Note "$path : SystemDefaultTlsVersions=$systemDefault SchUseStrongCrypto=$strongCrypto"
    # Explicit 0 forces the old default and breaks TLS 1.2. Absent is fine on
    # current .NET, which negotiates from the OS setting.
    if ("$systemDefault" -eq "0" -or "$strongCrypto" -eq "0") {
        Add-RedFlag "TLS 1.2 is disabled for .NET at $path (value 0)." "Set SystemDefaultTlsVersions and SchUseStrongCrypto to 1 (both 32- and 64-bit keys), then restart the ADSync service."
    }
}

$schannelClient = "HKLM:\SYSTEM\CurrentControlSet\Control\SecurityProviders\SCHANNEL\Protocols\TLS 1.2\Client"
$schannelKey = Get-ItemProperty -Path $schannelClient -ErrorAction SilentlyContinue
if ($schannelKey) {
    $enabled = Get-SafeProperty $schannelKey 'Enabled'
    $disabledByDefault = Get-SafeProperty $schannelKey 'DisabledByDefault'
    $connectivity.SchannelTls12Enabled = "$enabled"
    $connectivity.SchannelTls12DisabledByDefault = "$disabledByDefault"
    Add-Note "SCHANNEL TLS 1.2 Client: Enabled=$enabled DisabledByDefault=$disabledByDefault"
    if ("$enabled" -eq "0" -or "$disabledByDefault" -eq "1") {
        Add-RedFlag "TLS 1.2 client is disabled in SCHANNEL." "Enable TLS 1.2 for the client on this host, then restart the ADSync service."
    }
} else {
    Add-Note "SCHANNEL TLS 1.2 Client key absent (OS default applies)"
}

Write-Step "Installed Azure AD Connect / Entra Connect"
try {
    $installed = @(Get-ItemProperty HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\* -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -match 'Azure AD Connect|Microsoft Entra Connect' })
    foreach ($product in $installed) {
        $connectivity["Installed_$($product.DisplayName)"] = "$($product.DisplayVersion) (installed $($product.InstallDate))"
        Add-Note "$($product.DisplayName) $($product.DisplayVersion) installed $($product.InstallDate)"
    }
    if (-not $installed) {
        Add-Note "No Azure AD Connect entry in the uninstall registry."
    }
} catch {
    Add-Note "Could not read installed products: $($_.Exception.Message)"
}

Write-Step "Sync service account (the identity AD Connect signs in with)"
try {
    $cloudConnector = Get-ADSyncConnector | Where-Object { $_.Type -ne 'AD' } | Select-Object -First 1
    if ($cloudConnector) {
        # The cloud sign-in account looks like Sync_<server>_<hex>@<tenant>.onmicrosoft.com.
        # Anything else - a GUID, an on-prem UPN - is a different parameter that
        # happens to contain an "@", so it is reported as a candidate, not as fact.
        $syncAccount = ""
        $candidates = @()
        foreach ($parameter in $cloudConnector.ConnectivityParameters) {
            $value = "$($parameter.Value)"
            if ($value -match '@') {
                $candidates += "$($parameter.Name)=$value"
                if ($value -match '^Sync_.+@.+\.onmicrosoft\.com$') { $syncAccount = $value }
            }
        }
        if (-not $syncAccount -and $candidates.Count -gt 0) {
            Add-Note "No Sync_*@*.onmicrosoft.com account in the connector parameters. Candidates seen:"
            foreach ($candidate in $candidates) { Add-Note "  $candidate" }
            Add-Note "Confirm the real account: Synchronization Service Manager -> Connectors -> the Entra connector -> Properties -> Connectivity."
        }
        $connectivity.SyncServiceAccount = $syncAccount
        if ($syncAccount) {
            Add-Note "Sync service account: $syncAccount"
            Add-Note "CHECK THIS ACCOUNT'S SIGN-IN LOGS in the Entra portal: Users -> $syncAccount -> Sign-in logs."
            Add-Note "  Error 53003/50076/50079 = blocked by Conditional Access (the sync account must be EXCLUDED from MFA policies)."
            Add-Note "  Error 50126/50053 = bad or locked credentials."
        } else {
            Add-Note "Sync account name is not exposed in the connector's connectivity parameters."
            Add-Note "Find it in the Entra portal: Users -> search 'Sync_' -> the account for this server."
        }
        $cloudConnector.ConnectivityParameters | Select-Object Name, Value |
            Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "01b-CloudConnectorParameters.csv")
    }
} catch {
    Add-Note "Could not read the cloud connector parameters: $($_.Exception.Message)"
}

$Data.Connectivity = $connectivity
Save-Section "01b-Connectivity.txt" ([pscustomobject]$connectivity)

# ---------------------------------------------------------------------------
# 2. On-prem AD object
# ---------------------------------------------------------------------------

Write-Section "2. On-prem AD object"

$adUser = $null
try {
    Import-Module ActiveDirectory -ErrorAction Stop
    # Resolved by SAM, not DN: a renamed or moved object is still the same account.
    $adUser = Get-ADUser -Filter "SamAccountName -eq '$SamAccountName'" -Properties `
        DistinguishedName, UserPrincipalName, mail, proxyAddresses, objectGUID,
        'mS-DS-ConsistencyGuid', adminDescription, isCriticalSystemObject, sAMAccountName,
        userAccountControl, Enabled, whenCreated, whenChanged, displayName, givenName, sn,
        extensionAttribute1, extensionAttribute3, msExchRecipientTypeDetails -ErrorAction Stop
} catch {
    Add-RedFlag "Could not read the AD object: $($_.Exception.Message)" "Check the sAMAccountName."
}

if ($adUser -is [array]) {
    Add-RedFlag "$($adUser.Count) AD objects share sAMAccountName '$SamAccountName'." "Resolve the duplicate before anything else."
    $adUser = $adUser[0]
}

if ($adUser) {
    $objectGuidAnchor = ConvertTo-AnchorBase64 $adUser.ObjectGUID
    $consistencyRaw = $adUser.'mS-DS-ConsistencyGuid'
    $consistencyAnchor = ""
    if ($consistencyRaw) { $consistencyAnchor = [Convert]::ToBase64String([byte[]]$consistencyRaw) }

    $configuredAnchorAttribute = "$($env1.SourceAnchorAttribute)"
    $exportedAnchor = $objectGuidAnchor
    $exportedFrom = "objectGUID"
    if ($configuredAnchorAttribute -match 'ConsistencyGuid') {
        if ($consistencyAnchor) {
            $exportedAnchor = $consistencyAnchor
            $exportedFrom = "mS-DS-ConsistencyGuid"
        } else {
            $exportedFrom = "objectGUID (consistency GUID empty; AD Connect stamps it on first export)"
        }
    }

    $adInfo = [ordered]@{
        DistinguishedName      = $adUser.DistinguishedName
        SamAccountName         = $adUser.SamAccountName
        UserPrincipalName      = $adUser.UserPrincipalName
        Mail                   = $adUser.mail
        DisplayName            = $adUser.DisplayName
        Enabled                = $adUser.Enabled
        UserAccountControl     = $adUser.userAccountControl
        ObjectGuid             = "$($adUser.ObjectGUID)"
        ObjectGuidAnchor       = $objectGuidAnchor
        ConsistencyGuidAnchor  = $consistencyAnchor
        ExportedAnchor         = $exportedAnchor
        ExportedAnchorFrom     = $exportedFrom
        AdminDescription       = "$($adUser.adminDescription)"
        IsCriticalSystemObject = [bool]$adUser.isCriticalSystemObject
        ProxyAddresses         = ($adUser.proxyAddresses -join "; ")
        ExtensionAttribute1    = "$($adUser.extensionAttribute1)"
        ExtensionAttribute3    = "$($adUser.extensionAttribute3)"
        WhenCreated            = $adUser.whenCreated
        WhenChanged            = $adUser.whenChanged
    }

    if (-not $UserPrincipalName) { $UserPrincipalName = $adUser.UserPrincipalName }

    Write-Step "Identity"
    Add-Note "DN:  $($adUser.DistinguishedName)"
    Add-Note "UPN: $($adUser.UserPrincipalName)   mail: $($adUser.mail)"
    Add-Note "objectGUID anchor:      $objectGuidAnchor"
    $consistencyDisplay = "(empty)"
    if ($consistencyAnchor) { $consistencyDisplay = $consistencyAnchor }
    Add-Note "consistencyGUID anchor: $consistencyDisplay"
    Add-Note "AD Connect will export: $exportedAnchor  [$exportedFrom]"

    Write-Step "Out-of-box sync filters"
    if ("$($adUser.adminDescription)" -match '^(User_|Group_)') {
        Add-RedFlag "adminDescription is '$($adUser.adminDescription)'." "AD Connect discards objects whose adminDescription starts with User_ or Group_. Clear it."
    }
    if ($adUser.isCriticalSystemObject) {
        Add-RedFlag "isCriticalSystemObject is set." "AD Connect never syncs critical system objects."
    }
    if (-not $adUser.SamAccountName) {
        Add-RedFlag "The object has no sAMAccountName." "AD Connect filters user objects without one."
    }
    if (-not "$($adUser.UserPrincipalName)") {
        Add-RedFlag "The object has no userPrincipalName." "Export to Entra requires one."
    }

    Write-Step "Replication metadata (who last wrote the identity attributes, and when)"
    try {
        $metadata = Get-ADReplicationAttributeMetadata -Object $adUser.DistinguishedName `
            -Server (Get-ADDomainController -Discover -ErrorAction Stop).HostName[0] -ErrorAction Stop |
            Where-Object { $_.AttributeName -in @('userPrincipalName', 'mail', 'proxyAddresses', 'mS-DS-ConsistencyGuid', 'adminDescription', 'sAMAccountName') }
        $metadata | Select-Object AttributeName, LastOriginatingChangeTime, Version, LastOriginatingChangeDirectoryServerIdentity |
            Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "02-ReplicationMetadata.csv")
        foreach ($item in $metadata) {
            Add-Note "$($item.AttributeName): last changed $($item.LastOriginatingChangeTime) (version $($item.Version))"
        }
        $Data.ReplicationMetadata = $metadata | Select-Object AttributeName, LastOriginatingChangeTime, Version
    } catch {
        Add-Note "Replication metadata unavailable: $($_.Exception.Message)"
    }

    $Data.OnPremAd = $adInfo
    Save-Section "02-OnPremAD.txt" ([pscustomobject]$adInfo)
    $adUser | Select-Object * | Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "02-OnPremAD-Full.csv")
} else {
    $exportedAnchor = ""
}

# ---------------------------------------------------------------------------
# 3. AD Connect configuration and run history
# ---------------------------------------------------------------------------

Write-Section "3. AD Connect connectors, filters, run history"

$connectors = @()
try {
    $connectors = @(Get-ADSyncConnector)
} catch {
    Add-RedFlag "Get-ADSyncConnector failed: $($_.Exception.Message)" "Sections 3 and 4 cannot run."
}

$connectorReport = @()
foreach ($connector in $connectors) {
    Write-Step "Connector: $($connector.Name)  [type $($connector.Type)]"

    $partitionReport = @()
    foreach ($partition in $connector.Partitions) {
        $scope = $partition.ConnectorPartitionScope
        $included = @()
        $excluded = @()
        if ($scope) {
            foreach ($container in $scope.ContainerInclusionList) { $included += "$container" }
            foreach ($container in $scope.ContainerExclusionList) { $excluded += "$container" }
        }
        $partitionReport += [pscustomobject]@{
            Connector = $connector.Name
            Partition = "$($partition.DN)"
            Selected  = [bool]$partition.Selected
            Included  = ($included -join " | ")
            Excluded  = ($excluded -join " | ")
        }
        Add-Note "partition $($partition.DN)  selected=$($partition.Selected)  included=$($included.Count)  excluded=$($excluded.Count)"

        if ($adUser -and $adUser.DistinguishedName.ToLower().EndsWith("$($partition.DN)".ToLower())) {
            if (-not $partition.Selected) {
                Add-RedFlag "The partition holding this user ($($partition.DN)) is NOT selected on '$($connector.Name)'." "Select it in the connector's Directory Partitions page."
            }
            # Most specific container wins, the way AD Connect resolves it.
            $bestMatch = $null
            $bestLength = -1
            foreach ($container in $included) {
                if ($adUser.DistinguishedName.ToLower().EndsWith($container.ToLower()) -and $container.Length -gt $bestLength) {
                    $bestMatch = @{ Container = $container; Included = $true }; $bestLength = $container.Length
                }
            }
            foreach ($container in $excluded) {
                if ($adUser.DistinguishedName.ToLower().EndsWith($container.ToLower()) -and $container.Length -gt $bestLength) {
                    $bestMatch = @{ Container = $container; Included = $false }; $bestLength = $container.Length
                }
            }
            if ($bestMatch) {
                if ($bestMatch.Included) {
                    Add-Note "OU scope: INCLUDED by $($bestMatch.Container)"
                } else {
                    Add-RedFlag "The user's OU is EXCLUDED by $($bestMatch.Container) on '$($connector.Name)'." "Adjust the container filter."
                }
            } elseif ($included.Count -gt 0) {
                Add-RedFlag "The user's OU matches no container in the inclusion list on '$($connector.Name)'." "Add the OU to the connector's container filter."
            } else {
                Add-Note "OU scope: whole partition included (empty inclusion list)"
            }
        }
    }
    if ($partitionReport) {
        $partitionReport | Export-Csv -NoTypeInformation -Append -Path (Join-Path $OutputFolder "03-Partitions.csv")
    }

    $pendingExports = $null
    $pendingImports = $null
    try {
        $statistics = Get-ADSyncConnectorStatistics -ConnectorName $connector.Name -ErrorAction Stop
        $pendingExports = [int](Get-SafeProperty $statistics 'PendingExportAdd') +
                          [int](Get-SafeProperty $statistics 'PendingExportUpdate') +
                          [int](Get-SafeProperty $statistics 'PendingExportDelete')
        $pendingImports = [int](Get-SafeProperty $statistics 'PendingImportAdd') +
                          [int](Get-SafeProperty $statistics 'PendingImportUpdate') +
                          [int](Get-SafeProperty $statistics 'PendingImportDelete')
        Add-Note "pending exports=$pendingExports  pending imports=$pendingImports  connectors=$(Get-SafeProperty $statistics 'Connector')  disconnectors=$(Get-SafeProperty $statistics 'Disconnector')"
        $statistics | Format-List * | Out-File -Append -FilePath (Join-Path $OutputFolder "03-ConnectorStatistics.txt") -Encoding UTF8

        if ($pendingExports -gt 0) {
            Add-RedFlag "'$($connector.Name)' holds $pendingExports unconfirmed staged change(s)." "Run Export then Delta Import on this connector - provisioning to it fails with 'the target object contains an unconfirmed change' until they are confirmed."
        }
    } catch {
        Add-Note "Get-ADSyncConnectorStatistics failed: $($_.Exception.Message)"
    }

    # Run history with step-level detail: a clean delta import after a failed
    # export hides the export, and the export is the run that matters.
    try {
        $runs = @(Get-ADSyncRunProfileResult -ConnectorId $connector.Identifier -NumberRequested 15 -ErrorAction Stop)
        # Results meaning "the connector could not run at all" - a broken engine,
        # not a per-object problem. Reported once, not once per run.
        $engineDownResults = @('stopped-server-down', 'stopped-extension-dll-exception',
                               'stopped-connectivity', 'stopped-authentication',
                               'stopped-connection-failure', 'stopped-extension-dll-load',
                               'stopped-extension-dll-timeout')
        $engineDownSeen = @{}
        $objectErrorSeen = @{}
        foreach ($run in $runs) {
            $result = "$($run.Result)"
            $line = "  $($run.StartDate)  $($run.RunProfileName)  ->  $result"
            if ($result -eq 'success') {
                Write-Host $line -ForegroundColor DarkGray
                continue
            }
            Write-Host $line -ForegroundColor Red
            if ($engineDownResults -contains $result) {
                if (-not $engineDownSeen.ContainsKey($result)) {
                    $engineDownSeen[$result] = $true
                    Add-RedFlag "CONNECTOR DOWN: '$($connector.Name)' cannot run - '$($run.RunProfileName)' ended '$result' (most recent $($run.StartDate))." "This is not specific to one account: while this connector cannot run, NOTHING syncs. Fix this before looking at any individual user."
                }
            } elseif (-not $objectErrorSeen.ContainsKey($result)) {
                $objectErrorSeen[$result] = $true
                Add-RedFlag "Run '$($run.RunProfileName)' on '$($connector.Name)' ended '$result' (most recent $($run.StartDate))." "Open Synchronization Service Manager -> Operations and read the per-object errors for that run."
            }
        }
        $runs | Select-Object @{n = 'Connector'; e = { $connector.Name } }, RunProfileName, Result, StartDate, EndDate |
            Export-Csv -NoTypeInformation -Append -Path (Join-Path $OutputFolder "03-RunHistory.csv")

        foreach ($run in $runs) {
            $steps = Get-SafeProperty $run 'RunStepResults'
            if ($steps) {
                $steps | Select-Object @{n = 'Connector'; e = { $connector.Name } },
                    @{n = 'RunProfile'; e = { $run.RunProfileName } },
                    StepResult, StageNoChange, StageAdd, StageUpdate, StageDelete,
                    ExportAdd, ExportUpdate, ExportDelete,
                    @{n = 'Errors'; e = { Get-SafeProperty $_ 'SynchronizationErrors' } } |
                    Export-Csv -NoTypeInformation -Append -Path (Join-Path $OutputFolder "03-RunStepResults.csv")
            }
        }
    } catch {
        Add-Note "Get-ADSyncRunProfileResult failed: $($_.Exception.Message)"
    }

    $connectorReport += [pscustomobject]@{
        Name           = $connector.Name
        Type           = "$($connector.Type)"
        Identifier     = "$($connector.Identifier)"
        PendingExports = $pendingExports
        PendingImports = $pendingImports
    }
}
$Data.Connectors = $connectorReport
if ($connectorReport) {
    $connectorReport | Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "03-Connectors.csv")
}

# ---------------------------------------------------------------------------
# 3b. ADSync errors in the Application event log
# ---------------------------------------------------------------------------

Write-Section "3b. ADSync errors in the Application event log"

# The run result names the failure class; the event log names the cause. A
# stopped-extension-dll-exception is a wrapper - the message underneath is what
# says whether it is a schema problem, a service-side error, or something else.
try {
    $events = @(Get-WinEvent -LogName Application -MaxEvents 600 -ErrorAction Stop |
        Where-Object { $_.ProviderName -match 'ADSync|Directory Sync|Azure AD' -and
                       $_.LevelDisplayName -in 'Error', 'Warning' })

    if ($events.Count -eq 0) {
        Add-Note "No ADSync errors or warnings in the last 600 Application events."
    } else {
        Add-Note "$($events.Count) ADSync error/warning event(s) found; newest $($events[0].TimeCreated)"
        $events | Select-Object TimeCreated, Id, LevelDisplayName, ProviderName, Message |
            Format-List | Out-File -FilePath (Join-Path $OutputFolder "03b-AdSyncEvents.txt") -Encoding UTF8 -Width 500
        $events | Select-Object TimeCreated, Id, LevelDisplayName, ProviderName |
            Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "03b-AdSyncEvents.csv")

        $seenSignature = @{}
        foreach ($event in $events) {
            $message = "$($event.Message)"

            # Known signature: the connector asks for an attribute its schema does
            # not carry, and the engine crashes. Seen after an Agent Updater push
            # moved the connector to ImportV2, which needs reasonFiltered.
            if ($message -match 'Schema could not get attribute\s+(\S+)') {
                $attribute = $matches[1].TrimEnd('.', '"', "'")
                if (-not $seenSignature.ContainsKey('schema')) {
                    $seenSignature['schema'] = $true
                    Add-RedFlag "The connector schema is missing attribute '$attribute' ($($event.TimeCreated))." "Refresh the directory schema: Entra Connect wizard -> Configure -> Refresh directory schema, then run Full Import. The connector binary expects an attribute the stored schema does not list, which crashes every import."
                }
            }

            if ($message -match 'Error Code:\s*78') {
                if (-not $seenSignature.ContainsKey('code78')) {
                    $seenSignature['code78'] = $true
                    Add-RedFlag "Import returned service-side Error Code 78 ($($event.TimeCreated))." "Collect the Tracking IDs from 03b-AdSyncEvents.txt. If a schema refresh does not clear it, open a Microsoft support case with them."
                }
            }
            if ($message -match 'Tracking ID:\s*([0-9a-fA-F-]{36})') {
                Add-Note "Tracking ID $($matches[1]) at $($event.TimeCreated)"
            }
        }
    }
} catch {
    Add-Note "Could not read the Application event log: $($_.Exception.Message)"
}

# ---------------------------------------------------------------------------
# 4. Connector space - both sides
# ---------------------------------------------------------------------------

Write-Section "4. Connector space objects"

function Show-CsObject {
    param($CsObject, [string]$Label, [string]$FileName)

    Write-Step $Label
    if (-not $CsObject) {
        Add-Note "not found"
        return $null
    }

    $isConnector = [bool](Get-SafeProperty $CsObject 'IsConnector')
    $mvId = "$(Get-SafeProperty $CsObject 'ConnectedMVObjectId')"
    $summary = [ordered]@{
        ConnectorName       = "$(Get-SafeProperty $CsObject 'ConnectorName')"
        DistinguishedName   = "$(Get-SafeProperty $CsObject 'DistinguishedName')"
        ObjectType          = "$(Get-SafeProperty $CsObject 'ObjectType')"
        IsConnector         = $isConnector
        IsPlaceHolder       = [bool](Get-SafeProperty $CsObject 'IsPlaceHolder')
        IsTransient         = [bool](Get-SafeProperty $CsObject 'IsTransient')
        HasSyncError        = [bool](Get-SafeProperty $CsObject 'HasSyncError')
        HasExportError      = [bool](Get-SafeProperty $CsObject 'HasExportError')
        ConnectedMVObjectId = $mvId
        Anchor              = "$(Get-SafeProperty $CsObject 'Anchor')"
    }
    foreach ($key in $summary.Keys) { Add-Note "$key = $($summary[$key])" }

    if (-not $isConnector -or -not $mvId) {
        Add-RedFlag "$Label is a DISCONNECTOR (not joined to a metaverse object)." "Nothing is ever exported for it. Preview the object in Synchronization Service Manager to see which sync rule discards it."
    }
    if (Get-SafeProperty $CsObject 'HasSyncError') {
        $syncErrorText = Format-ErrorObject (Get-SafeProperty $CsObject 'SynchronizationError')
        Add-RedFlag "$Label has a synchronization error: $syncErrorText" "Read the full error in the dumped file."
        (Get-SafeProperty $CsObject 'SynchronizationError') | Format-List * |
            Out-File -Append -FilePath (Join-Path $OutputFolder $FileName) -Encoding UTF8 -Width 500
    }
    if (Get-SafeProperty $CsObject 'HasExportError') {
        $exportErrorText = Format-ErrorObject (Get-SafeProperty $CsObject 'ExportError')
        Add-RedFlag "$Label has an export error: $exportErrorText" "Read the full error in the dumped file."
        (Get-SafeProperty $CsObject 'ExportError') | Format-List * |
            Out-File -Append -FilePath (Join-Path $OutputFolder $FileName) -Encoding UTF8 -Width 500
    }

    # Full dump: property names vary across AD Connect versions, so capture
    # everything rather than guessing which ones matter.
    $CsObject | Format-List * | Out-File -FilePath (Join-Path $OutputFolder $FileName) -Encoding UTF8 -Width 500
    try {
        $attributes = Get-SafeProperty $CsObject 'Attributes'
        if ($attributes) {
            $attributes | ForEach-Object {
                [pscustomobject]@{ Name = $_.Name; Values = ($_.Values -join " | ") }
            } | Sort-Object Name | Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder ($FileName -replace '\.txt$', '-Attributes.csv'))

            $cloudFiltered = $attributes | Where-Object { $_.Name -eq 'cloudFiltered' }
            if ($cloudFiltered -and "$($cloudFiltered.Values)" -match 'true') {
                Add-RedFlag "$Label has cloudFiltered = True." "A sync rule is filtering this object out. Find the rule that sets cloudFiltered (often adminDescription or a custom rule)."
            }
        }
    } catch {
        Add-Note "Could not enumerate attributes: $($_.Exception.Message)"
    }

    try {
        $lineage = Get-SafeProperty $CsObject 'Lineage'
        if ($lineage) {
            $lineage | Format-List * | Out-File -Append -FilePath (Join-Path $OutputFolder $FileName) -Encoding UTF8 -Width 500
            foreach ($item in $lineage) {
                Add-Note "lineage: rule '$(Get-SafeProperty $item 'SyncRuleName')' ($(Get-SafeProperty $item 'Operation'))"
            }
        }
    } catch { }

    return $summary
}

$adConnector = $connectors | Where-Object { "$($_.Type)" -eq 'AD' } | Select-Object -First 1
$aadConnector = $connectors | Where-Object { "$($_.Type)" -ne 'AD' } | Select-Object -First 1

if ($adConnector -and $adUser) {
    $adCsObject = $null
    try {
        $adCsObject = @(Get-ADSyncCSObject -ConnectorName $adConnector.Name -DistinguishedName $adUser.DistinguishedName -ErrorAction Stop)[0]
    } catch {
        Add-RedFlag "Could not query the AD connector space: $($_.Exception.Message)" "If this is a net.pipe error, restart the 'Microsoft Azure AD Sync' service - the management endpoint is not listening."
    }
    $Data.AdConnectorSpace = Show-CsObject -CsObject $adCsObject -Label "AD connector space object" -FileName "04-CS-AD.txt"
}

if ($aadConnector -and $exportedAnchor) {
    $aadDn = ConvertTo-AadConnectorSpaceDn $exportedAnchor
    Add-Note "Entra connector space DN for this anchor: $aadDn"
    $aadCsObject = $null
    try {
        $aadCsObject = @(Get-ADSyncCSObject -ConnectorName $aadConnector.Name -DistinguishedName $aadDn -ErrorAction Stop)[0]
    } catch {
        Add-Note "Entra connector space lookup failed: $($_.Exception.Message)"
    }
    if (-not $aadCsObject) {
        Add-Note "No Entra connector space object exists for this anchor yet - expected until a successful export creates one."
    }
    $Data.AadConnectorSpace = Show-CsObject -CsObject $aadCsObject -Label "Entra connector space object" -FileName "04-CS-AAD.txt"
}

# ---------------------------------------------------------------------------
# 5. Entra (Microsoft Graph)
# ---------------------------------------------------------------------------

if (-not $SkipGraph) {
    Write-Section "5. Entra ID (Microsoft Graph)"
    try {
        Import-Module Microsoft.Graph.Users -ErrorAction Stop
        Import-Module Microsoft.Graph.Identity.DirectoryManagement -ErrorAction Stop
        Connect-MgGraph -Scopes "User.Read.All", "Directory.Read.All" -NoWelcome -ErrorAction Stop | Out-Null

        $properties = "id,displayName,userPrincipalName,mail,proxyAddresses,accountEnabled," +
                      "onPremisesSyncEnabled,onPremisesImmutableId,onPremisesDistinguishedName," +
                      "onPremisesSamAccountName,onPremisesLastSyncDateTime,createdDateTime"

        Write-Step "Live user by UPN"
        $entraUser = $null
        try {
            $entraUser = Get-MgUser -UserId $UserPrincipalName -Property $properties -ErrorAction Stop
            Add-Note "id=$($entraUser.Id)"
            Add-Note "onPremisesSyncEnabled = $($entraUser.OnPremisesSyncEnabled)"
            Add-Note "onPremisesImmutableId = $($entraUser.OnPremisesImmutableId)"
            Add-Note "onPremisesLastSyncDateTime = $($entraUser.OnPremisesLastSyncDateTime)"

            if ($exportedAnchor -and "$($entraUser.OnPremisesImmutableId)" -ne $exportedAnchor) {
                Add-RedFlag "Entra holds anchor '$($entraUser.OnPremisesImmutableId)' but AD Connect will export '$exportedAnchor'." "The export cannot hard-match. Set onPremisesImmutableId to the exported value."
            } elseif ($exportedAnchor) {
                Add-Note "Anchor matches what AD Connect will export."
            }
            $entraUser | Format-List * | Out-File -FilePath (Join-Path $OutputFolder "05-EntraUser.txt") -Encoding UTF8
            $Data.EntraUser = $entraUser | Select-Object Id, UserPrincipalName, Mail, AccountEnabled, OnPremisesSyncEnabled, OnPremisesImmutableId, OnPremisesDistinguishedName
        } catch {
            Add-RedFlag "No live Entra user for '$UserPrincipalName': $($_.Exception.Message)" "Provisioning has never completed for this account."
        }

        Write-Step "Anything else holding the same anchor"
        if ($exportedAnchor) {
            try {
                $anchorHolders = @(Get-MgUser -Filter "onPremisesImmutableId eq '$exportedAnchor'" -Property $properties -ConsistencyLevel eventual -CountVariable anchorCount -ErrorAction Stop)
                foreach ($holder in $anchorHolders) {
                    Add-Note "anchor held by: $($holder.UserPrincipalName)  (id $($holder.Id))"
                }
                if ($anchorHolders.Count -gt 1) {
                    Add-RedFlag "$($anchorHolders.Count) Entra users hold anchor '$exportedAnchor'." "Two cloud objects claim the same on-prem source. Resolve before syncing."
                }
                if ($anchorHolders.Count -eq 1 -and $entraUser -and $anchorHolders[0].Id -ne $entraUser.Id) {
                    Add-RedFlag "The anchor is held by '$($anchorHolders[0].UserPrincipalName)', NOT by '$UserPrincipalName'." "AD Connect will join the on-prem object to that other cloud account."
                }
                $anchorHolders | Select-Object Id, UserPrincipalName, Mail, OnPremisesSyncEnabled, OnPremisesImmutableId |
                    Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "05-AnchorHolders.csv")
            } catch {
                Add-Note "Anchor filter query failed (older Graph may not filter this property): $($_.Exception.Message)"
            }
        }

        Write-Step "Deleted Entra objects that collide"
        try {
            $deleted = @(Get-MgDirectoryDeletedItemAsUser -All -Property $properties -ErrorAction Stop)
            $collisions = $deleted | Where-Object {
                $_.UserPrincipalName -like "*$($adUser.UserPrincipalName)" -or
                $_.Mail -eq $adUser.mail -or
                "$($_.OnPremisesImmutableId)" -eq $exportedAnchor -or
                ($_.ProxyAddresses -contains ("SMTP:" + $adUser.mail)) -or
                ($_.ProxyAddresses -contains ("smtp:" + $adUser.mail))
            }
            foreach ($item in $collisions) {
                Add-Note "deleted: $($item.UserPrincipalName)  anchor=$($item.OnPremisesImmutableId)  deleted=$($item.DeletedDateTime)"
                if ("$($item.OnPremisesImmutableId)" -eq $exportedAnchor) {
                    Add-RedFlag "A DELETED Entra object holds the same anchor ($($item.UserPrincipalName))." "Export will fail as a duplicate while it sits in the recycle bin. Purge or restore it."
                }
            }
            if (-not $collisions) { Add-Note "no colliding deleted objects" }
            $collisions | Select-Object Id, UserPrincipalName, Mail, OnPremisesImmutableId, DeletedDateTime |
                Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "05-EntraDeleted.csv")
        } catch {
            Add-Note "Deleted-object query failed: $($_.Exception.Message)"
        }

        Write-Step "Address collisions among live users"
        try {
            $upnLocal = ($adUser.UserPrincipalName -split '@')[0]
            $similar = @(Get-MgUser -Filter "startsWith(userPrincipalName,'$upnLocal')" -Property $properties -ErrorAction Stop)
            foreach ($item in $similar) {
                Add-Note "similar: $($item.UserPrincipalName)  sync=$($item.OnPremisesSyncEnabled)  anchor=$($item.OnPremisesImmutableId)"
            }
            $similar | Select-Object Id, UserPrincipalName, Mail, OnPremisesSyncEnabled, OnPremisesImmutableId |
                Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "05-SimilarUsers.csv")
        } catch {
            Add-Note "Similar-user query failed: $($_.Exception.Message)"
        }
    } catch {
        Add-Note "Graph section skipped: $($_.Exception.Message)"
    }
}

# ---------------------------------------------------------------------------
# 6. Exchange Online
# ---------------------------------------------------------------------------

if (-not $SkipExchange) {
    Write-Section "6. Exchange Online"
    try {
        Import-Module ExchangeOnlineManagement -ErrorAction Stop
        Connect-ExchangeOnline -ShowBanner:$false -ErrorAction Stop

        Write-Step "Active mailbox"
        try {
            $mailbox = Get-EXOMailbox -Identity $UserPrincipalName -ErrorAction Stop
            Add-Note "$($mailbox.RecipientTypeDetails)  primary=$($mailbox.PrimarySmtpAddress)  ExchangeGuid=$($mailbox.ExchangeGuid)"
            $mailbox | Format-List * | Out-File -FilePath (Join-Path $OutputFolder "06-Mailbox.txt") -Encoding UTF8
        } catch {
            Add-Note "no active mailbox for $UserPrincipalName"
        }

        Write-Step "Soft-deleted mailboxes holding these addresses"
        try {
            $softDeleted = @(Get-EXOMailbox -SoftDeletedMailbox -ResultSize Unlimited -ErrorAction Stop | Where-Object {
                $_.UserPrincipalName -eq $UserPrincipalName -or
                $_.PrimarySmtpAddress -eq $adUser.mail -or
                $_.PrimarySmtpAddress -eq $UserPrincipalName
            })
            foreach ($item in $softDeleted) {
                Add-RedFlag "Soft-deleted mailbox holds '$($item.PrimarySmtpAddress)' (ExchangeGuid $($item.ExchangeGuid))." "A soft-deleted mailbox on the same address causes duplicate-attribute export failures. Consider purging it."
            }
            if (-not $softDeleted) { Add-Note "none" }
            $softDeleted | Select-Object DisplayName, UserPrincipalName, PrimarySmtpAddress, ExchangeGuid, WhenMailboxCreated |
                Export-Csv -NoTypeInformation -Path (Join-Path $OutputFolder "06-SoftDeletedMailboxes.csv")
        } catch {
            Add-Note "soft-deleted query failed: $($_.Exception.Message)"
        }
    } catch {
        Add-Note "Exchange section skipped: $($_.Exception.Message)"
    }
}

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

Write-Section "Summary"

$summaryLines = New-Object System.Collections.ArrayList
[void]$summaryLines.Add("Hybrid sync-link diagnosis")
[void]$summaryLines.Add("Account:   $SamAccountName")
[void]$summaryLines.Add("UPN:       $UserPrincipalName")
$dnDisplay = "(not found)"
if ($adUser) { $dnDisplay = $adUser.DistinguishedName }
[void]$summaryLines.Add("DN:        $dnDisplay")
[void]$summaryLines.Add("Anchor:    $exportedAnchor")
[void]$summaryLines.Add("Collected: $(Get-Date -Format 'u') on $($env:COMPUTERNAME)")
[void]$summaryLines.Add("")

if ($RedFlags.Count -eq 0) {
    [void]$summaryLines.Add("No red flags found. See the per-section files - the cause is in something this")
    [void]$summaryLines.Add("script captured but does not know how to judge (start with 04-CS-*.txt and")
    [void]$summaryLines.Add("03-RunStepResults.csv).")
    Write-Host "No red flags found." -ForegroundColor Green
} else {
    [void]$summaryLines.Add("RED FLAGS ($($RedFlags.Count)), in the order found:")
    [void]$summaryLines.Add("")
    $index = 1
    foreach ($flag in $RedFlags) {
        [void]$summaryLines.Add("$index. $($flag.Finding)")
        if ($flag.Action) { [void]$summaryLines.Add("   -> $($flag.Action)") }
        [void]$summaryLines.Add("")
        $index++
    }
}

[void]$summaryLines.Add("")
[void]$summaryLines.Add("Notes:")
foreach ($note in $Notes) { [void]$summaryLines.Add("  $note") }

$summaryLines | Out-File -FilePath (Join-Path $OutputFolder "00-Summary.txt") -Encoding UTF8
$Data.RedFlags = $RedFlags
$Data | ConvertTo-Json -Depth 8 | Out-File -FilePath (Join-Path $OutputFolder "00-Data.json") -Encoding UTF8

Write-Host ""
Write-Host "Report written to: $OutputFolder" -ForegroundColor Green
Write-Host "  00-Summary.txt          red flags first, then every note" -ForegroundColor Green
Write-Host "  00-Data.json            everything, machine-readable" -ForegroundColor Green
Write-Host "  04-CS-AD.txt            AD connector space object, all properties" -ForegroundColor Green
Write-Host "  04-CS-AAD.txt           Entra connector space object, all properties" -ForegroundColor Green
Write-Host "  03-RunStepResults.csv   per-run step counts and errors" -ForegroundColor Green
Write-Host ""
Write-Host "Send 00-Summary.txt first - it is the short version." -ForegroundColor Green

Stop-Transcript | Out-Null
