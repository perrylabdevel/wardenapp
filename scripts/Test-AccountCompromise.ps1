<#
.SYNOPSIS
    Read-only compromise and lockout check for one Microsoft 365 / AD account.

.DESCRIPTION
    Runs the checks used to investigate a suspected token theft and repeated
    lockouts, and prints a findings list (HIGH / MEDIUM / INFO) with a folder of
    CSV evidence. It changes nothing in Entra, Exchange or Active Directory.

    Checks:
      1. Account, directory roles, password age
      2. Sign-in methods (new methods, temporary access passes, unknown devices)
      3. Sign-ins, interactive and background: wrong passwords, lockouts,
         abused mail-client app IDs, one session replayed from many networks,
         successes from outside the US or from untrusted IPs
      4. Directory audit: changes made to the account, and high-impact changes
         made by it (to confirm they were you)
      5. App consents held by the account; abused apps present in the tenant
      6. Conditional Access policies that exclude the account
      7. Exchange: inbox rules, forwarding, delegates, and unified audit log
         (mail read by an abused app, rule changes)
      8. On-prem AD: per-DC bad password counts and lock state, and DC security
         events (4740 lockout, 4771 / 4776 / 4625 failures) with their source
      9. Optional: NPS (RADIUS / Wi-Fi / VPN) denials for the account

.PARAMETER UserPrincipalName
    The account to check, e.g. alex.morgan@mvsu.edu.

.PARAMETER Days
    How far back to read sign-ins, directory audit and DC events (default 30;
    Entra keeps sign-ins for 30 days).

.PARAMETER UnifiedAuditDays
    How far back to search the Microsoft 365 unified audit log (default 90, max 180).

.PARAMETER TrustedIp
    Public IPs that are known to be yours (campus egress, home). Successful
    sign-ins from anywhere else are listed for review.

.PARAMETER KnownDevice
    Device names your Authenticator should be on, e.g. 'iPhone 13 Pro Max'.

.PARAMETER UseDeviceCode
    Sign in to Graph with a device code (open https://microsoft.com/devicelogin
    on any browser) instead of a browser window.

.PARAMETER NpsServer
    NPS servers to read RADIUS denials (event 6273) from. Optional.

.EXAMPLE
    .\Test-AccountCompromise.ps1 -UserPrincipalName alex.morgan@mvsu.edu `
        -TrustedIp 209.147.224.225,67.20.4.115 -KnownDevice 'iPhone 13 Pro Max'

.NOTES
    Needs: Microsoft.Graph.Authentication (Install-Module Microsoft.Graph.Authentication)
           ExchangeOnlineManagement for section 7 (else skipped)
           RSAT ActiveDirectory module and Event Log Readers on the DCs for section 8
    Sign-in logs need Entra ID P1. MailItemsAccessed needs Audit (Standard) or
    better and may be empty on some licences; an empty result is reported as such.
    Keep this file ASCII-only: Windows PowerShell 5.1 reads it as ANSI.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$UserPrincipalName,
    [int]$Days = 30,
    [int]$UnifiedAuditDays = 90,
    [string[]]$TrustedIp = @('209.147.224.225'),
    [string[]]$KnownDevice = @(),
    [string[]]$NpsServer = @(),
    [string]$OutputDir = '',
    [switch]$SkipExchange,
    [switch]$SkipOnPrem,
    [switch]$SkipUnifiedAudit,
    [switch]$UseDeviceCode
)

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'

# App IDs seen in mailbox-theft campaigns. A token for one of these that you did
# not request is the signature of consent phishing / token replay.
$SuspiciousApps = @{
    '9e5f94bc-e8a4-4e73-b8be-63364c29d753' = 'Mozilla Thunderbird'
    'e9a7fea1-1cc0-4cd9-a31b-9137ca5deedd' = 'eM Client'
    'ff8d92dc-3d82-41d6-bcbd-b9174d163620' = 'PERFECTDATA SOFTWARE'
}

# Where Microsoft's own services stamp an admin action they performed for you.
$MicrosoftBackendPrefixes = @('20.190.', '40.126.', '2603:1036:', '2603:1037:', '4.156.')

$ErrorCodes = @{
    50126 = 'wrong password'
    50053 = 'account locked'
    50055 = 'password expired'
    50057 = 'account disabled'
    50173 = 'token revoked (password changed since it was issued)'
    53003 = 'blocked by Conditional Access'
    700082 = 'refresh token expired (inactive)'
    50074 = 'MFA required'
    50076 = 'MFA required'
    50140 = 'stay signed in prompt'
}

$since = (Get-Date).ToUniversalTime().AddDays(-$Days)
$sinceText = $since.ToString('yyyy-MM-ddTHH:mm:ssZ')
if (-not $OutputDir) {
    $safe = ($UserPrincipalName -replace '[^A-Za-z0-9._-]', '_')
    # Not the current directory: an elevated console starts in System32.
    $OutputDir = Join-Path ([Environment]::GetFolderPath('MyDocuments')) ("AccountCheck-{0}-{1}" -f $safe, (Get-Date -Format 'yyyyMMdd-HHmm'))
}
New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null

$Findings = New-Object System.Collections.Generic.List[object]
function Add-Finding {
    param([ValidateSet('HIGH', 'MEDIUM', 'INFO')][string]$Severity, [string]$Area, [string]$Message)
    $Findings.Add([pscustomobject]@{ Severity = $Severity; Area = $Area; Message = $Message })
    $color = @{ HIGH = 'Red'; MEDIUM = 'Yellow'; INFO = 'Gray' }[$Severity]
    Write-Host ("  [{0}] {1}: {2}" -f $Severity, $Area, $Message) -ForegroundColor $color
}

function Write-Section([string]$Title) { Write-Host ""; Write-Host "== $Title" -ForegroundColor Cyan }

function Save-Csv($Rows, [string]$Name) {
    if ($Rows) { $Rows | Export-Csv -Path (Join-Path $OutputDir $Name) -NoTypeInformation -Encoding UTF8 }
}

function Test-Trusted([string]$Ip) {
    if (-not $Ip) { return $false }
    return ($TrustedIp -contains $Ip)
}

function Test-MicrosoftBackend([string]$Ip) {
    foreach ($p in $MicrosoftBackendPrefixes) { if ($Ip -and $Ip.StartsWith($p)) { return $true } }
    return $false
}

function Invoke-GraphPaged {
    param([string]$Uri, [int]$Max = 50000)
    $rows = New-Object System.Collections.Generic.List[object]
    $next = $Uri
    while ($next -and $rows.Count -lt $Max) {
        $attempt = 0
        while ($true) {
            try {
                $page = Invoke-MgGraphRequest -Method GET -Uri $next -OutputType PSObject
                break
            } catch {
                $attempt++
                $msg = $_.Exception.Message
                if ($attempt -lt 5 -and ($msg -match '429' -or $msg -match 'TooManyRequests' -or $msg -match '503')) {
                    Start-Sleep -Seconds (5 * $attempt)
                    continue
                }
                throw
            }
        }
        foreach ($item in @($page.value)) { $rows.Add($item) }
        $next = $null
        if ($page.PSObject.Properties.Name -contains '@odata.nextLink') { $next = $page.'@odata.nextLink' }
    }
    return $rows
}

function Get-Prop($Object, [string]$Path) {
    $cur = $Object
    foreach ($part in $Path.Split('.')) {
        if ($null -eq $cur) { return $null }
        if ($cur.PSObject.Properties.Name -notcontains $part) { return $null }
        $cur = $cur.$part
    }
    return $cur
}

function Get-GraphFilterUri([string]$Base, [string]$Filter, [string]$Extra = '') {
    return "{0}?`$filter={1}{2}" -f $Base, [uri]::EscapeDataString($Filter), $Extra
}

Write-Host "Read-only account check for $UserPrincipalName (last $Days days)" -ForegroundColor Cyan
Write-Host "Evidence folder: $OutputDir"

# ---------------------------------------------------------------------------
# Connect
# ---------------------------------------------------------------------------
if (-not (Get-Module -ListAvailable -Name Microsoft.Graph.Authentication)) {
    throw "Install the Graph module first: Install-Module Microsoft.Graph.Authentication -Scope CurrentUser"
}
Import-Module Microsoft.Graph.Authentication
$scopes = @('AuditLog.Read.All', 'Directory.Read.All', 'Policy.Read.All',
    'UserAuthenticationMethod.Read.All', 'RoleManagement.Read.Directory')
$ctx = Get-MgContext
$missing = @()
if ($ctx) { $missing = @($scopes | Where-Object { $ctx.Scopes -notcontains $_ }) }
if (-not $ctx -or $missing.Count -gt 0) {
    # The Windows broker (WAM) sign-in needs a parent window, which an elevated
    # or embedded console does not give it ("A window handle must be
    # configured"). Use the browser instead, or a device code when asked.
    if (Get-Command Set-MgGraphOption -ErrorAction SilentlyContinue) {
        try { Set-MgGraphOption -DisableLoginByWAM $true } catch { }
    }
    if ($UseDeviceCode) {
        Connect-MgGraph -Scopes $scopes -NoWelcome -UseDeviceCode | Out-Null
    } else {
        Connect-MgGraph -Scopes $scopes -NoWelcome | Out-Null
    }
}

# ---------------------------------------------------------------------------
# 1. Account and roles
# ---------------------------------------------------------------------------
Write-Section '1. Account'
$user = Invoke-MgGraphRequest -Method GET -OutputType PSObject -Uri ("https://graph.microsoft.com/v1.0/users/{0}?`$select=id,displayName,userPrincipalName,accountEnabled,onPremisesSyncEnabled,onPremisesSamAccountName,lastPasswordChangeDateTime,createdDateTime" -f $UserPrincipalName)
$userId = $user.id
$sam = $user.onPremisesSamAccountName
if (-not $sam) { $sam = $UserPrincipalName.Split('@')[0] }
Add-Finding INFO 'Account' ("{0}, enabled={1}, synced from AD={2}, password last changed {3} UTC" -f $user.displayName, $user.accountEnabled, [bool]$user.onPremisesSyncEnabled, $user.lastPasswordChangeDateTime)

$roles = @(Invoke-GraphPaged "https://graph.microsoft.com/v1.0/users/$userId/transitiveMemberOf/microsoft.graph.directoryRole?`$select=displayName")
if ($roles.Count -gt 0) {
    $names = ($roles | ForEach-Object { $_.displayName }) -join ', '
    Add-Finding MEDIUM 'Roles' "Holds directory roles: $names. Admin roles are safest on a separate cloud-only account with no mailbox."
}

# ---------------------------------------------------------------------------
# 2. Sign-in methods
# ---------------------------------------------------------------------------
Write-Section '2. Sign-in methods'
$methods = @(Invoke-GraphPaged "https://graph.microsoft.com/v1.0/users/$userId/authentication/methods")
$methodRows = foreach ($m in $methods) {
    $type = ($m.'@odata.type' -replace '#microsoft.graph.', '')
    $created = Get-Prop $m 'createdDateTime'
    $detail = @((Get-Prop $m 'displayName'), (Get-Prop $m 'phoneNumber'), (Get-Prop $m 'emailAddress'),
        (Get-Prop $m 'model'), (Get-Prop $m 'deviceTag')) | Where-Object { $_ }
    [pscustomobject]@{ Type = $type; Detail = ($detail -join ' / '); Created = $created; Id = $m.id }
}
Save-Csv $methodRows 'methods.csv'
foreach ($r in $methodRows) {
    if ($r.Type -eq 'passwordAuthenticationMethod') { continue }
    $line = "{0}: {1} (added {2})" -f $r.Type, $r.Detail, $(if ($r.Created) { $r.Created } else { 'date not reported' })
    if ($r.Type -eq 'temporaryAccessPassAuthenticationMethod') {
        Add-Finding HIGH 'Methods' "Temporary Access Pass present - $line"
    } elseif ($r.Created -and ([datetime]$r.Created).ToUniversalTime() -gt $since) {
        Add-Finding HIGH 'Methods' "Added in the last $Days days - confirm it was you: $line"
    } elseif ($KnownDevice.Count -gt 0 -and $r.Type -like 'microsoftAuthenticator*' -and $r.Detail -and
        -not ($KnownDevice | Where-Object { $r.Detail -like "*$_*" })) {
        Add-Finding HIGH 'Methods' "Authenticator on a device not in -KnownDevice: $line"
    } else {
        Add-Finding INFO 'Methods' $line
    }
}

# ---------------------------------------------------------------------------
# 3. Sign-ins
# ---------------------------------------------------------------------------
Write-Section '3. Sign-ins (this can take a few minutes)'
$signins = New-Object System.Collections.Generic.List[object]
foreach ($kind in @('interactiveUser', 'nonInteractiveUser')) {
    $f = "userId eq '$userId' and createdDateTime ge $sinceText and signInEventTypes/any(t: t eq '$kind')"
    $uri = Get-GraphFilterUri 'https://graph.microsoft.com/beta/auditLogs/signIns' $f '&$top=999'
    try {
        foreach ($e in (Invoke-GraphPaged $uri)) {
            $code = [int](Get-Prop $e 'status.errorCode')
            $signins.Add([pscustomobject]@{
                    Time       = Get-Prop $e 'createdDateTime'
                    Kind       = $(if ($kind -eq 'interactiveUser') { 'interactive' } else { 'background' })
                    Code       = $code
                    Reason     = $(if ($ErrorCodes.ContainsKey($code)) { $ErrorCodes[$code] } elseif ($code -eq 0) { 'success' } else { Get-Prop $e 'status.failureReason' })
                    App        = Get-Prop $e 'appDisplayName'
                    AppId      = Get-Prop $e 'appId'
                    Resource   = Get-Prop $e 'resourceDisplayName'
                    Ip         = Get-Prop $e 'ipAddress'
                    Asn        = Get-Prop $e 'autonomousSystemNumber'
                    City       = Get-Prop $e 'location.city'
                    State      = Get-Prop $e 'location.state'
                    Country    = Get-Prop $e 'location.countryOrRegion'
                    Device     = Get-Prop $e 'deviceDetail.displayName'
                    Os         = Get-Prop $e 'deviceDetail.operatingSystem'
                    Browser    = Get-Prop $e 'deviceDetail.browser'
                    UserAgent  = Get-Prop $e 'userAgent'
                    SessionId  = Get-Prop $e 'sessionId'
                })
        }
    } catch {
        Add-Finding MEDIUM 'Sign-ins' "Could not read $kind sign-ins: $($_.Exception.Message)"
    }
}
Save-Csv $signins 'signins.csv'
Add-Finding INFO 'Sign-ins' ("{0} sign-ins read ({1} interactive)" -f $signins.Count, @($signins | Where-Object Kind -eq 'interactive').Count)

foreach ($code in 50126, 50053) {
    $hits = @($signins | Where-Object Code -eq $code)
    if ($hits.Count -gt 0) {
        $by = $hits | Group-Object App, Ip, Device | Sort-Object Count -Descending | Select-Object -First 5 |
            ForEach-Object { "{0}x {1}" -f $_.Count, $_.Name }
        Add-Finding HIGH 'Sign-ins' ("{0} x {1} ({2}). Top sources: {3}" -f $hits.Count, $code, $ErrorCodes[$code], ($by -join '; '))
    }
}
if (-not ($signins | Where-Object { $_.Code -in 50126, 50053 })) {
    Add-Finding INFO 'Sign-ins' "No wrong-password (50126) or lockout (50053) in Entra - a lockout, if any, is on-prem (section 8)."
}

foreach ($appId in $SuspiciousApps.Keys) {
    $hits = @($signins | Where-Object AppId -eq $appId)
    if ($hits.Count -eq 0) { continue }
    $ok = @($hits | Where-Object Code -eq 0).Count
    $places = ($hits | ForEach-Object { "{0}, {1}" -f $_.City, $_.State } | Sort-Object -Unique | Select-Object -First 8) -join '; '
    Add-Finding HIGH 'Sign-ins' ("{0} attempts as {1}, {2} succeeded, from {3} IPs ({4}). Sessions: {5}" -f
        $hits.Count, $SuspiciousApps[$appId], $ok, @($hits | Select-Object -ExpandProperty Ip -Unique).Count, $places,
        (($hits | Select-Object -ExpandProperty SessionId -Unique) -join ', '))
}

# One session used from many unrelated networks = a token being replayed.
$sessions = $signins | Where-Object { $_.SessionId } | Group-Object SessionId
foreach ($s in $sessions) {
    $asns = @($s.Group | Where-Object { $_.Asn } | Select-Object -ExpandProperty Asn -Unique)
    $untrusted = @($s.Group | Where-Object { -not (Test-Trusted $_.Ip) } | Select-Object -ExpandProperty Ip -Unique)
    $ok = @($s.Group | Where-Object Code -eq 0).Count
    # A phone roaming between carriers keeps one session across a few networks
    # and almost always succeeds; a replayed token hops across many networks or
    # fails most of the time. Flag only the second shape.
    $mostlyFails = ($s.Count -gt 0) -and (($ok / $s.Count) -lt 0.5)
    if ($untrusted.Count -ge 4 -and ($asns.Count -ge 6 -or ($asns.Count -ge 3 -and $mostlyFails))) {
        $apps = ($s.Group | Select-Object -ExpandProperty App -Unique) -join ', '
        Add-Finding HIGH 'Sign-ins' ("Session {0} used from {1} networks / {2} untrusted IPs ({3}); {4} of {5} succeeded" -f
            $s.Name, $asns.Count, $untrusted.Count, $apps, $ok, $s.Count)
    }
}

$abroad = @($signins | Where-Object { $_.Code -eq 0 -and $_.Country -and $_.Country -ne 'US' })
if ($abroad.Count -gt 0) {
    $where = ($abroad | Group-Object Country, Ip | ForEach-Object { "{0}x {1}" -f $_.Count, $_.Name }) -join '; '
    Add-Finding HIGH 'Sign-ins' "Successful sign-ins from outside the US: $where"
}
$elsewhere = $signins | Where-Object { $_.Code -eq 0 -and -not (Test-Trusted $_.Ip) } |
    Group-Object Ip | Sort-Object Count -Descending
$review = foreach ($g in $elsewhere) {
    $first = $g.Group[0]
    [pscustomobject]@{
        Ip = $g.Name; Count = $g.Count; Asn = $first.Asn
        Place = ("{0}, {1}" -f $first.City, $first.State)
        Apps = (($g.Group | Select-Object -ExpandProperty App -Unique | Select-Object -First 4) -join ', ')
        Devices = (($g.Group | Select-Object -ExpandProperty Device -Unique | Where-Object { $_ }) -join ', ')
    }
}
Save-Csv $review 'signins-untrusted-ips.csv'
foreach ($r in ($review | Select-Object -First 12)) {
    Add-Finding INFO 'Sign-ins' ("Success from untrusted IP {0} ({1}, AS{2}) x{3}: {4} {5}" -f $r.Ip, $r.Place, $r.Asn, $r.Count, $r.Apps, $r.Devices)
}

# ---------------------------------------------------------------------------
# 4. Directory audit
# ---------------------------------------------------------------------------
Write-Section '4. Directory audit'
$auditBase = 'https://graph.microsoft.com/v1.0/auditLogs/directoryAudits'
$onTarget = @()
$byUser = @()
try {
    $onTarget = @(Invoke-GraphPaged (Get-GraphFilterUri $auditBase "activityDateTime ge $sinceText and targetResources/any(t: t/id eq '$userId')"))
    $byUser = @(Invoke-GraphPaged (Get-GraphFilterUri $auditBase "activityDateTime ge $sinceText and initiatedBy/user/id eq '$userId'"))
} catch {
    Add-Finding MEDIUM 'Audit' "Could not read the directory audit log: $($_.Exception.Message)"
}
function ConvertTo-AuditRow($e) {
    [pscustomobject]@{
        Time = Get-Prop $e 'activityDateTime'; Activity = Get-Prop $e 'activityDisplayName'; Result = Get-Prop $e 'result'
        By = $(if (Get-Prop $e 'initiatedBy.user.userPrincipalName') { Get-Prop $e 'initiatedBy.user.userPrincipalName' } else { Get-Prop $e 'initiatedBy.app.displayName' })
        Ip = Get-Prop $e 'initiatedBy.user.ipAddress'
        Target = (@(Get-Prop $e 'targetResources') | Where-Object { $_ } | ForEach-Object { if (Get-Prop $_ 'userPrincipalName') { Get-Prop $_ 'userPrincipalName' } else { Get-Prop $_ 'displayName' } }) -join '; '
    }
}
$targetRows = @($onTarget | ForEach-Object { ConvertTo-AuditRow $_ })
$byRows = @($byUser | ForEach-Object { ConvertTo-AuditRow $_ })
Save-Csv $targetRows 'audit-on-account.csv'
Save-Csv $byRows 'audit-by-account.csv'

$alarming = 'registered security info|Add member to role|Consent to application|Add app role assignment|Add delegated permission grant|Add owner|Update user principal name|Disable Strong Authentication|Reset password|Reset user password|Change user password|Set force change user password'
foreach ($r in $targetRows) {
    if ($r.Activity -match $alarming -and $r.By -ne 'Azure MFA StrongAuthenticationService') {
        # Done by the account itself from a trusted network is a confirmation,
        # not an alarm (e.g. consenting to an app you were setting up).
        $self = ($r.By -eq $UserPrincipalName) -and ((Test-Trusted $r.Ip) -or (Test-MicrosoftBackend $r.Ip))
        $sev = $(if ($self) { 'MEDIUM' } else { 'HIGH' })
        Add-Finding $sev 'Audit' ("{0} {1} on your account by {2} {3}" -f $r.Time, $r.Activity, $r.By, $r.Ip)
    }
}
$impact = 'conditional access|Certificates and secrets|Consent to application|Add member to role|Invite external user|Add service principal|Add application|Reset password|Update policy|federation|Set domain authentication|Add partner'
$confirm = @($byRows | Where-Object { $_.Activity -match $impact })
foreach ($r in $confirm) {
    $where = $(if (Test-Trusted $r.Ip) { 'trusted IP' } elseif (Test-MicrosoftBackend $r.Ip) { 'via a Microsoft portal' } else { "IP $($r.Ip)" })
    $sev = $(if ((Test-Trusted $r.Ip) -or (Test-MicrosoftBackend $r.Ip)) { 'INFO' } else { 'MEDIUM' })
    Add-Finding $sev 'Audit' ("Confirm this was you: {0} {1} on {2} ({3})" -f $r.Time, $r.Activity, $r.Target, $where)
}
if ($targetRows.Count -eq 0 -and $byRows.Count -eq 0) { Add-Finding INFO 'Audit' 'No directory audit events in the window.' }

# ---------------------------------------------------------------------------
# 5. App consents
# ---------------------------------------------------------------------------
Write-Section '5. App consents'
$grants = @(Invoke-GraphPaged "https://graph.microsoft.com/v1.0/users/$userId/oauth2PermissionGrants")
$grantRows = foreach ($g in $grants) {
    $sp = $null
    $clientId = Get-Prop $g 'clientId'
    try { $sp = Invoke-MgGraphRequest -Method GET -OutputType PSObject -Uri "https://graph.microsoft.com/v1.0/servicePrincipals/$($clientId)?`$select=displayName,appId,appOwnerOrganizationId,verifiedPublisher" } catch { }
    [pscustomobject]@{
        App = $(if ($sp) { Get-Prop $sp 'displayName' } else { $clientId }); AppId = $(if ($sp) { Get-Prop $sp 'appId' } else { '' })
        Publisher = $(if ($sp) { Get-Prop $sp 'verifiedPublisher.displayName' } else { '' })
        Scope = Get-Prop $g 'scope'; ConsentType = Get-Prop $g 'consentType'
    }
}
Save-Csv $grantRows 'consents.csv'
foreach ($r in $grantRows) {
    if ($SuspiciousApps.ContainsKey([string]$r.AppId)) {
        Add-Finding HIGH 'Consents' ("Consent held for {0}: {1}. Remove it." -f $SuspiciousApps[[string]$r.AppId], $r.Scope)
    } elseif ($r.ConsentType -eq 'Principal') {
        Add-Finding INFO 'Consents' ("You consented to {0} ({1}): {2}" -f $r.App, $r.Publisher, $r.Scope)
    }
}
foreach ($appId in $SuspiciousApps.Keys) {
    $sp = @(Invoke-GraphPaged (Get-GraphFilterUri 'https://graph.microsoft.com/v1.0/servicePrincipals' "appId eq '$appId'"))
    if ($sp.Count -gt 0) {
        Add-Finding MEDIUM 'Consents' ("{0} ({1}) is registered in the tenant - someone consented to it. Review its users, and block it with Conditional Access if nobody needs it." -f $SuspiciousApps[$appId], $appId)
    }
}

# ---------------------------------------------------------------------------
# 6. Conditional Access exclusions
# ---------------------------------------------------------------------------
Write-Section '6. Conditional Access'
try {
    $policies = @(Invoke-GraphPaged 'https://graph.microsoft.com/v1.0/identity/conditionalAccess/policies')
    foreach ($p in $policies) {
        $excluded = @(Get-Prop $p 'conditions.users.excludeUsers')
        if ($excluded -contains $userId) {
            $controls = @(Get-Prop $p 'grantControls.builtInControls')
            $isMfa = ($controls -contains 'mfa') -or (Get-Prop $p 'grantControls.authenticationStrength')
            $sev = $(if ($isMfa -and $roles.Count -gt 0 -and $p.state -eq 'enabled') { 'HIGH' } else { 'MEDIUM' })
            $why = $(if ($sev -eq 'HIGH') { ' - an admin account exempt from MFA; keep exclusions to break-glass accounts' } else { '' })
            Add-Finding $sev 'Conditional Access' ("Excluded from '{0}' (state: {1}){2}" -f $p.displayName, $p.state, $why)
        }
    }
} catch {
    Add-Finding MEDIUM 'Conditional Access' "Could not read policies: $($_.Exception.Message)"
}

# ---------------------------------------------------------------------------
# 7. Exchange Online
# ---------------------------------------------------------------------------
Write-Section '7. Mailbox'
if ($SkipExchange) {
    Add-Finding INFO 'Mailbox' 'Skipped (-SkipExchange).'
} elseif (-not (Get-Module -ListAvailable -Name ExchangeOnlineManagement)) {
    Add-Finding MEDIUM 'Mailbox' 'ExchangeOnlineManagement is not installed - inbox rules, forwarding and the unified audit log were not checked. Install-Module ExchangeOnlineManagement'
} else {
    Import-Module ExchangeOnlineManagement
    if (-not (Get-Command Get-InboxRule -ErrorAction SilentlyContinue)) {
        if ($UseDeviceCode) {
            Connect-ExchangeOnline -Device -ShowBanner:$false
        } else {
            $exoArgs = @{ UserPrincipalName = (Get-MgContext).Account; ShowBanner = $false }
            # Same window-handle problem as Graph; -DisableWAM exists from module 3.7.2 on.
            if ((Get-Command Connect-ExchangeOnline).Parameters.ContainsKey('DisableWAM')) { $exoArgs['DisableWAM'] = $true }
            Connect-ExchangeOnline @exoArgs
        }
    }
    $rules = @(Get-InboxRule -Mailbox $UserPrincipalName -IncludeHidden -ErrorAction SilentlyContinue)
    $ruleRows = $rules | Select-Object Name, Enabled, Priority, From, SubjectContainsWords, BodyContainsWords,
        ForwardTo, ForwardAsAttachmentTo, RedirectTo, DeleteMessage, MarkAsRead, MoveToFolder, Description
    Save-Csv $ruleRows 'inbox-rules.csv'
    foreach ($r in $rules) {
        $sends = @($r.ForwardTo) + @($r.ForwardAsAttachmentTo) + @($r.RedirectTo) | Where-Object { $_ }
        $hides = $r.DeleteMessage -or ($r.MoveToFolder -match 'RSS|Archive|Conversation History|Junk|Deleted') -or $r.MarkAsRead
        # Attackers hide the mail that would expose them: security alerts,
        # consent and sign-in notices, password resets. A rule that bins a
        # newsletter is housekeeping; one that bins those is the signature.
        $sensitive = "$($r.Description) $($r.Name)" -match 'secur|consent|alert|password|sign-in|signin|verif|mfa|unusual|suspicious|phish|helpdesk|invoice|payment|wire'
        $describe = (($r.Description -replace '\s+', ' ').Trim())
        if ($sends) { Add-Finding HIGH 'Mailbox' ("Inbox rule '{0}' forwards or redirects mail: {1}" -f $r.Name, ($sends -join ', ')) }
        elseif ($hides -and $sensitive) { Add-Finding HIGH 'Mailbox' ("Inbox rule '{0}' deletes or hides security-related mail - confirm you made it: {1}" -f $r.Name, $describe) }
        elseif ($hides -and $r.Name -notmatch '^Junk E-mail Rule$') { Add-Finding INFO 'Mailbox' ("Inbox rule '{0}' deletes or files mail: {1}" -f $r.Name, $describe) }
        else { Add-Finding INFO 'Mailbox' ("Inbox rule '{0}' (enabled={1})" -f $r.Name, $r.Enabled) }
    }
    $mbx = Get-Mailbox -Identity $UserPrincipalName
    if ($mbx.ForwardingSmtpAddress -or $mbx.ForwardingAddress) {
        Add-Finding HIGH 'Mailbox' ("Mailbox forwarding is set: {0} {1} (keep a copy: {2})" -f $mbx.ForwardingSmtpAddress, $mbx.ForwardingAddress, $mbx.DeliverToMailboxAndForward)
    }
    $perms = @(Get-MailboxPermission -Identity $UserPrincipalName | Where-Object { -not $_.IsInherited -and $_.User -notmatch 'NT AUTHORITY\\SELF' })
    foreach ($p in $perms) { Add-Finding MEDIUM 'Mailbox' ("{0} has {1} on the mailbox" -f $p.User, ($p.AccessRights -join ',')) }
    $sendAs = @(Get-RecipientPermission -Identity $UserPrincipalName -ErrorAction SilentlyContinue | Where-Object { $_.Trustee -notmatch 'NT AUTHORITY\\SELF' })
    foreach ($p in $sendAs) { Add-Finding MEDIUM 'Mailbox' ("{0} can send as this mailbox" -f $p.Trustee) }
    if ($mbx.GrantSendOnBehalfTo) { Add-Finding MEDIUM 'Mailbox' ("Send on behalf granted to: {0}" -f ($mbx.GrantSendOnBehalfTo -join ', ')) }

    if ($SkipUnifiedAudit) {
        Add-Finding INFO 'Unified audit' 'Skipped (-SkipUnifiedAudit).'
    } else {
        $uaDays = [Math]::Min([Math]::Max($UnifiedAuditDays, 1), 180)
        $start = (Get-Date).AddDays(-$uaDays)
        $ops = 'MailItemsAccessed', 'New-InboxRule', 'Set-InboxRule', 'UpdateInboxRules', 'Set-Mailbox',
            'Add-MailboxPermission', 'Consent to application.', 'Add delegated permission grant.'
        $records = New-Object System.Collections.Generic.List[object]
        $session = [guid]::NewGuid().ToString()
        do {
            $batch = @(Search-UnifiedAuditLog -StartDate $start -EndDate (Get-Date) -UserIds $UserPrincipalName `
                    -Operations $ops -SessionId $session -SessionCommand ReturnLargeSet -ResultSize 5000)
            foreach ($b in $batch) { $records.Add($b) }
        } while ($batch.Count -eq 5000 -and $records.Count -lt 50000)
        # ReturnLargeSet can hand the same record back on two pages.
        $seen = @{}
        $unique = foreach ($rec in $records) {
            $key = [string]$rec.Identity
            if ($key -and $seen.ContainsKey($key)) { continue }
            if ($key) { $seen[$key] = $true }
            $rec
        }
        $uaRows = foreach ($rec in $unique) {
            $data = $rec.AuditData | ConvertFrom-Json
            $props = $data.PSObject.Properties.Name
            # Entra records carry the app and scope in Target / ModifiedProperties,
            # not Parameters.
            $entra = @()
            if ($props -contains 'Target') { $entra += @($data.Target | Where-Object { $_ } | ForEach-Object { if ($_.PSObject.Properties.Name -contains 'ID') { $_.ID } }) }
            if ($props -contains 'ModifiedProperties') {
                $entra += @($data.ModifiedProperties | Where-Object { $_ -and $_.NewValue } | ForEach-Object { "{0}={1}" -f $_.Name, ([string]$_.NewValue).Substring(0, [Math]::Min(200, ([string]$_.NewValue).Length)) })
            }
            $actorIp = ''
            if ($props -contains 'ActorIpAddress') { $actorIp = $data.ActorIpAddress }
            $appId = ''
            if ($data.PSObject.Properties.Name -contains 'AppId') { $appId = [string]$data.AppId }
            if (-not $appId -and $data.PSObject.Properties.Name -contains 'ClientAppId') { $appId = [string]$data.ClientAppId }
            [pscustomobject]@{
                Time = $rec.CreationDate; Operation = $rec.Operations; AppId = $appId
                ClientIp = $(if ($props -contains 'ClientIPAddress') { $data.ClientIPAddress } elseif ($props -contains 'ClientIP') { $data.ClientIP } else { $actorIp })
                Mailbox = $(if ($props -contains 'ObjectId') { [string]$data.ObjectId } else { '' })
                Detail = $(if ($props -contains 'Parameters') { ($data.Parameters | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join '; ' } else { ($entra | Where-Object { $_ }) -join ' | ' })
            }
        }
        Save-Csv $uaRows 'unified-audit.csv'
        Add-Finding INFO 'Unified audit' ("{0} records over {1} days" -f @($uaRows).Count, $uaDays)
        foreach ($appId in $SuspiciousApps.Keys) {
            $hits = @($uaRows | Where-Object AppId -eq $appId)
            if ($hits.Count -gt 0) {
                $first = ($hits | Sort-Object Time | Select-Object -First 1).Time
                $last = ($hits | Sort-Object Time | Select-Object -Last 1).Time
                Add-Finding HIGH 'Unified audit' ("{0} mailbox operations by {1} between {2} and {3} - mail was read by that app" -f $hits.Count, $SuspiciousApps[$appId], $first, $last)
            }
        }
        if (-not ($uaRows | Where-Object Operation -eq 'MailItemsAccessed')) {
            Add-Finding INFO 'Unified audit' 'No MailItemsAccessed records - either none happened or this licence does not log them; absence is not proof.'
        }
        $alias = $UserPrincipalName.Split('@')[0]
        foreach ($r in @($uaRows | Where-Object { $_.Operation -match 'InboxRule' })) {
            Add-Finding MEDIUM 'Unified audit' ("{0} {1} from {2}: {3}" -f $r.Time, $r.Operation, $r.ClientIp, $r.Detail)
        }
        # Permission and mailbox changes the account made are mostly admin work
        # on other mailboxes; only the ones on this mailbox are about it.
        $mbxOps = @($uaRows | Where-Object { $_.Operation -match 'Set-Mailbox|Add-MailboxPermission' })
        $own = @($mbxOps | Where-Object { "$($_.Mailbox) $($_.Detail)" -match ("Identity=[^;]*" + [regex]::Escape($alias)) })
        foreach ($r in $own) { Add-Finding HIGH 'Unified audit' ("{0} {1} on YOUR mailbox from {2}: {3}" -f $r.Time, $r.Operation, $r.ClientIp, $r.Detail) }
        if ($mbxOps.Count -gt $own.Count) {
            Add-Finding INFO 'Unified audit' ("{0} mailbox permission/settings changes you made on other mailboxes (admin work) - see unified-audit.csv" -f ($mbxOps.Count - $own.Count))
        }
        foreach ($r in @($uaRows | Where-Object { $_.Operation -match 'Consent to application|delegated permission grant' })) {
            $bad = $SuspiciousApps.Keys | Where-Object { $r.Detail -match $_ }
            $sev = $(if ($bad -or $r.Detail -match 'Thunderbird|eM Client|PERFECTDATA') { 'HIGH' } else { 'MEDIUM' })
            Add-Finding $sev 'Unified audit' ("{0} {1} from {2} - confirm which app and that it was you: {3}" -f $r.Time, $r.Operation, $r.ClientIp, $r.Detail)
        }
    }
}

# ---------------------------------------------------------------------------
# 8. On-prem Active Directory
# ---------------------------------------------------------------------------
Write-Section '8. On-prem AD'
if ($SkipOnPrem) {
    Add-Finding INFO 'AD' 'Skipped (-SkipOnPrem).'
} elseif (-not (Get-Module -ListAvailable -Name ActiveDirectory)) {
    Add-Finding MEDIUM 'AD' 'The ActiveDirectory module is not installed - per-DC lockout state and DC events were not checked.'
} else {
    Import-Module ActiveDirectory
    $dcs = @(Get-ADDomainController -Filter * | Select-Object -ExpandProperty HostName)
    $pdc = (Get-ADDomain).PDCEmulator
    $state = foreach ($dc in $dcs) {
        try {
            $u = Get-ADUser -Identity $sam -Server $dc -Properties badPwdCount, LastBadPasswordAttempt, LockedOut, AccountLockoutTime, PasswordLastSet
            [pscustomobject]@{ DC = $dc; BadPwdCount = $u.badPwdCount; LastBad = $u.LastBadPasswordAttempt; Locked = $u.LockedOut; LockoutTime = $u.AccountLockoutTime; PasswordLastSet = $u.PasswordLastSet }
        } catch {
            [pscustomobject]@{ DC = $dc; BadPwdCount = 'unreachable'; LastBad = $_.Exception.Message; Locked = ''; LockoutTime = ''; PasswordLastSet = '' }
        }
    }
    Save-Csv $state 'ad-lockout-state.csv'
    foreach ($s in $state) {
        if ($s.Locked -eq $true) { Add-Finding HIGH 'AD' ("Locked out on {0} since {1}" -f $s.DC, $s.LockoutTime) }
        elseif ($s.BadPwdCount -is [int] -and $s.BadPwdCount -gt 0) { Add-Finding MEDIUM 'AD' ("{0}: {1} bad password(s), last {2}" -f $s.DC, $s.BadPwdCount, $s.LastBad) }
        else { Add-Finding INFO 'AD' ("{0}: bad password count {1}, last bad {2}" -f $s.DC, $s.BadPwdCount, $s.LastBad) }
    }

    $ms = [int64]$Days * 86400000
    $xpath = "*[System[(EventID=4740 or EventID=4771 or EventID=4776 or EventID=4625) and TimeCreated[timediff(@SystemTime) <= $ms]]] and *[EventData[Data[@Name='TargetUserName']='$sam']]"
    $events = New-Object System.Collections.Generic.List[object]
    foreach ($dc in $dcs) {
        try {
            $oldest = (Get-WinEvent -ComputerName $dc -LogName Security -MaxEvents 1 -Oldest).TimeCreated
            if ($oldest -gt (Get-Date).AddDays(-$Days)) {
                $span = (Get-Date) - $oldest
                Add-Finding MEDIUM 'AD' ("{0} Security log only reaches back {1:N0} minutes (to {2}) - lockout events are overwritten before anyone looks. Enlarge it (e.g. wevtutil sl Security /ms:4294967296) or forward it to your SIEM." -f $dc, $span.TotalMinutes, $oldest)
            } else {
                Add-Finding INFO 'AD' ("{0} Security log reaches back to {1}" -f $dc, $oldest)
            }
            foreach ($ev in @(Get-WinEvent -ComputerName $dc -LogName Security -FilterXPath $xpath -MaxEvents 5000 -ErrorAction SilentlyContinue)) {
                $xml = [xml]$ev.ToXml()
                $d = @{}
                foreach ($n in $xml.Event.EventData.Data) { $d[$n.Name] = $n.'#text' }
                $source = switch ($ev.Id) {
                    4740 { $d['TargetDomainName'] }            # caller computer name
                    4771 { $d['IpAddress'] }
                    4776 { $d['Workstation'] }
                    4625 { '{0} {1}' -f $d['WorkstationName'], $d['IpAddress'] }
                }
                $status = switch ($ev.Id) {
                    4771 { $d['Status'] }
                    4776 { $d['Status'] }
                    4625 { $d['SubStatus'] }
                    default { '' }
                }
                $events.Add([pscustomobject]@{ Time = $ev.TimeCreated; DC = $dc; EventId = $ev.Id; Source = $source; Status = $status })
            }
        } catch {
            Add-Finding MEDIUM 'AD' ("Could not read {0}'s Security log: {1}" -f $dc, $_.Exception.Message)
        }
    }
    Save-Csv $events 'ad-events.csv'
    $lockouts = @($events | Where-Object EventId -eq 4740)
    foreach ($g in ($lockouts | Group-Object Source)) {
        Add-Finding HIGH 'AD' ("{0} lockout(s) caused by computer '{1}' (last {2})" -f $g.Count, $g.Name, ($g.Group | Sort-Object Time | Select-Object -Last 1).Time)
    }
    # 0x18 / 0xC000006A = wrong password; the source is the thing to fix.
    $bad = @($events | Where-Object { $_.EventId -ne 4740 -and $_.Status -match '0x18|0xc000006a' })
    foreach ($g in ($bad | Group-Object Source | Sort-Object Count -Descending | Select-Object -First 10)) {
        Add-Finding HIGH 'AD' ("{0} wrong-password attempt(s) from '{1}' (last {2})" -f $g.Count, $g.Name, ($g.Group | Sort-Object Time | Select-Object -Last 1).Time)
    }
    if ($events.Count -eq 0) {
        Add-Finding INFO 'AD' "No lockout or failed-logon events for '$sam' on any DC in the window. If you were locked out inside it, check that 'Audit Account Lockout' and 'Audit Kerberos Authentication Service' are enabled (auditpol /get /category:*)."
    }
    Add-Finding INFO 'AD' "PDC emulator (where lockouts are recorded first): $pdc"
}

# ---------------------------------------------------------------------------
# 9. NPS / RADIUS (optional)
# ---------------------------------------------------------------------------
if ($NpsServer.Count -gt 0) {
    Write-Section '9. NPS / RADIUS'
    $ms = [int64]$Days * 86400000
    $npsRows = New-Object System.Collections.Generic.List[object]
    foreach ($nps in $NpsServer) {
        try {
            foreach ($ev in @(Get-WinEvent -ComputerName $nps -LogName Security -FilterXPath "*[System[EventID=6273 and TimeCreated[timediff(@SystemTime) <= $ms]]]" -MaxEvents 20000 -ErrorAction SilentlyContinue)) {
                $xml = [xml]$ev.ToXml()
                $d = @{}
                foreach ($n in $xml.Event.EventData.Data) { $d[$n.Name] = $n.'#text' }
                $who = "{0} {1}" -f $d['SubjectUserName'], $d['FullyQualifiedSubjectUserName']
                if ($who -notmatch [regex]::Escape($sam) -and $who -notmatch [regex]::Escape($UserPrincipalName)) { continue }
                $npsRows.Add([pscustomobject]@{ Time = $ev.TimeCreated; Server = $nps; Station = $d['CallingStationID']; Nas = $d['NASIPv4Address']; Client = $d['ClientName']; Reason = $d['Reason'] })
            }
        } catch {
            Add-Finding MEDIUM 'NPS' ("Could not read {0}: {1}" -f $nps, $_.Exception.Message)
        }
    }
    Save-Csv $npsRows 'nps-denials.csv'
    foreach ($g in ($npsRows | Group-Object Station, Client | Sort-Object Count -Descending | Select-Object -First 10)) {
        Add-Finding HIGH 'NPS' ("{0} RADIUS denial(s) from device/station {1} - a phone or laptop with a saved old Wi-Fi/VPN password" -f $g.Count, $g.Name)
    }
    if ($npsRows.Count -eq 0) { Add-Finding INFO 'NPS' 'No RADIUS denials for this account.' }
}

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
Save-Csv $Findings 'findings.csv'
$high = @($Findings | Where-Object Severity -eq 'HIGH').Count
$medium = @($Findings | Where-Object Severity -eq 'MEDIUM').Count
Write-Host ""
Write-Host ("Done. {0} HIGH, {1} MEDIUM. Evidence in {2}" -f $high, $medium, $OutputDir) -ForegroundColor Cyan
if ($high -gt 0) {
    Write-Host "HIGH findings:" -ForegroundColor Red
    $Findings | Where-Object Severity -eq 'HIGH' | ForEach-Object { Write-Host ("  - [{0}] {1}" -f $_.Area, $_.Message) -ForegroundColor Red }
}
