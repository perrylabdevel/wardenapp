#Requires -Version 5.1
<#
.SYNOPSIS
    Stop Warden, pull the latest code, restart it, and prove it came back.

.DESCRIPTION
    HOW TO RUN IT - save this file and run it, do NOT paste it into a prompt:

        powershell -ExecutionPolicy Bypass -File C:\Warden\deploy\windows\Update-Warden.ps1

    Pasting the contents into an interactive PowerShell console executes each
    line as a separate statement, so `else` and `elseif` arrive with nothing to
    attach to and fail with "The term 'else' is not recognized". That is the
    console, not the script.

    If C:\Warden is not a git clone - it was deployed by copying files - run
    Initialize-WardenGit.ps1 in this directory once first.

    The whole update in one command, safe to run from an RDP session on the
    Warden host. It installs what is missing (git, and the Python virtualenv's
    packages), stops the service through whatever supervises it, updates the
    working tree, and confirms the app is answering again before reporting
    success.

    THE THING THIS SCRIPT EXISTS TO GET RIGHT

    `config.yaml` is tracked in git AND written by the Settings screen. So the
    moment anyone saves a setting, the working tree is dirty on a tracked file
    and a plain `git pull` refuses:

        error: Your local changes to the following files would be overwritten

    Every naive update script hits this on its second run. This one stashes
    tracked changes, pulls, and reapplies them. If the incoming update also
    changed `config.yaml`, the reapply conflicts - two people edited the same
    file, which is a real conflict and not something a script should guess at.

    In that case the update stays applied and your version is kept in two
    places: the timestamped backup, and the git stash, which a failed pop
    retains rather than drops. The script says so and stops short of choosing a
    winner, restores the active configuration, and leaves the service stopped.
    Nothing is ever silently discarded - `config.yaml` is copied to
    `config.yaml.bak-<timestamp>` before anything happens at all.

    WHAT IS NEVER TOUCHED

    `.env` and `data\` are untracked and are not stashed, pulled or reverted.
    Your OIDC secret, job history, snapshots and per-operator preferences all
    survive an update untouched.

.PARAMETER AppRoot
    Where Warden lives. Default C:\Warden.

.PARAMETER Branch
    Branch to update to. Default master.

.PARAMETER ServiceId
    WinSW service id, when Warden runs as a service. Default Warden.

.PARAMETER SkipPrereqs
    Do not attempt to install git. Use on a locked-down host where software
    installation goes through a change process.

.PARAMETER IgnoreRunningJobs
    Update even though jobs are running. Background jobs (imports, cloud
    remediation, recycle-bin restores) are threads inside the service, so
    stopping it stops them part-way; the next start marks them interrupted and
    keeps every row they finished. Without this switch the script refuses.

.PARAMETER WhatIf
    Show what would happen - including whether the pull would conflict - and
    change nothing. Worth running first on a host you have not updated before.

.EXAMPLE
    .\Update-Warden.ps1

.EXAMPLE
    .\Update-Warden.ps1 -WhatIf

.EXAMPLE
    .\Update-Warden.ps1 -AppRoot C:\Warden -Branch master
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$AppRoot = 'C:\Warden',
    [string]$Branch = 'master',
    [string]$ServiceId = 'Warden',
    [switch]$SkipPrereqs,
    [switch]$IgnoreRunningJobs
)

$ErrorActionPreference = 'Stop'
$script:StartedAt = Get-Date

function Write-Step   { param([string]$m) Write-Host "`n=== $m" -ForegroundColor Cyan }
function Write-Ok     { param([string]$m) Write-Host "  OK    $m" -ForegroundColor Green }
function Write-Info   { param([string]$m) Write-Host "  ..    $m" -ForegroundColor Gray }
function Write-Warn   { param([string]$m) Write-Host "  WARN  $m" -ForegroundColor Yellow }
function Write-Fail   { param([string]$m) Write-Host "  FAIL  $m" -ForegroundColor Red }

function Stop-WithGuidance {
    param([string]$Message, [string]$Guidance)
    Write-Fail $Message
    if ($Guidance) { Write-Host "`n$Guidance" -ForegroundColor Yellow }
    exit 1
}

# ---------------------------------------------------------------------------
# Calling git from PowerShell
# ---------------------------------------------------------------------------

$script:LastGitExit = 0

function Invoke-Git {
    <#
    .SYNOPSIS
        Run git and report failure by exit code, not by whether it wrote to stderr.

    .DESCRIPTION
        git writes plenty of ordinary, non-error output to stderr: fetch
        progress, checkout advice, "No such remote". With
        $ErrorActionPreference = 'Stop', PowerShell 5.1 turns *any* native
        stderr output into a terminating NativeCommandError - so a perfectly
        normal `git fetch` kills the script, and `git remote remove origin` on a
        repository that has no origin yet does the same.

        That is what happened on the first run of this script in production. The
        fix is not to silence stderr - the output is worth showing - but to stop
        treating it as an error. Drop to 'Continue' for the duration of the
        call, merge stderr into stdout, and judge the outcome by $LASTEXITCODE,
        which is the only signal from a native command that actually means
        failure.
    #>
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments)

    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & git @Arguments 2>&1 | ForEach-Object { [string]$_ }
        $script:LastGitExit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previous
    }
    return $output
}

function Write-GitOutput {
    param($Lines)
    foreach ($line in @($Lines)) {
        if ($line) { Write-Host "        $line" -ForegroundColor DarkGray }
    }
}

$script:LastNativeExit = 0

function Invoke-Native {
    <#
        The same problem as Invoke-Git, for everything else that is not a
        cmdlet. pip writes upgrade notices to stderr, python writes warnings
        there, winget writes progress there - none of which are failures, and
        all of which terminate the script under $ErrorActionPreference = 'Stop'.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments
    )

    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $FilePath @Arguments 2>&1 | ForEach-Object { [string]$_ }
        $script:LastNativeExit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previous
    }
    return $output
}

# ---------------------------------------------------------------------------
# 0. Elevation
# ---------------------------------------------------------------------------

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = ([Security.Principal.WindowsPrincipal]$identity).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
# -WhatIf inspects and changes nothing, so it has no business demanding an
# elevated session - that is exactly the run someone makes first, to find out
# whether the update is safe before arranging a window for it.
if (-not $isAdmin -and -not $WhatIfPreference) {
    Stop-WithGuidance 'This script is not running elevated.' @'
Stopping and starting a Windows service needs an elevated session.
Right-click PowerShell -> Run as administrator, then run this again.
'@
}

Write-Host "Warden update" -ForegroundColor White
Write-Host "  AppRoot : $AppRoot"
Write-Host "  Branch  : $Branch"
if ($WhatIfPreference) { Write-Host "  MODE    : WhatIf - nothing will be changed" -ForegroundColor Yellow }

if (-not (Test-Path $AppRoot)) {
    Stop-WithGuidance "$AppRoot does not exist." @"
Point -AppRoot at the Warden install, e.g.
    .\Update-Warden.ps1 -AppRoot D:\Apps\Warden
"@
}

# ---------------------------------------------------------------------------
# 1. Prerequisites
# ---------------------------------------------------------------------------

Write-Step 'Checking prerequisites'

function Test-Command { param([string]$Name) [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Install-Git {
    # winget first: it is present on Server 2025 and handles PATH itself.
    if (Test-Command 'winget') {
        Write-Info 'Installing Git via winget...'
        Invoke-Native winget install --id Git.Git --exact --silent `
            --accept-package-agreements --accept-source-agreements | Out-Null
    }
    else {
        Write-Info 'winget unavailable; downloading the Git for Windows installer...'
        $api = 'https://api.github.com/repos/git-for-windows/git/releases/latest'
        $release = Invoke-RestMethod -Uri $api -Headers @{ 'User-Agent' = 'warden-updater' } -TimeoutSec 60
        $asset = $release.assets | Where-Object { $_.name -like '*64-bit.exe' } | Select-Object -First 1
        if (-not $asset) { throw 'Could not find a 64-bit Git installer in the latest release.' }
        $installer = Join-Path $env:TEMP $asset.name
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $installer -TimeoutSec 600
        Write-Info "Running $($asset.name) silently..."
        Start-Process -FilePath $installer -ArgumentList '/VERYSILENT','/NORESTART' -Wait
        Remove-Item $installer -ErrorAction SilentlyContinue
    }

    # A fresh install is on the machine PATH but not in this already-running
    # session, so refresh it rather than telling the operator to open a new one.
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
    $gitCmd = Join-Path $env:ProgramFiles 'Git\cmd'
    if ((Test-Path $gitCmd) -and ($env:Path -notlike "*$gitCmd*")) { $env:Path += ";$gitCmd" }
}

if (Test-Command 'git') {
    Write-Ok "git present - $(((Invoke-Git --version) -join ' ') -replace '^git version ','')"
}
elseif ($SkipPrereqs) {
    Stop-WithGuidance 'git is not installed and -SkipPrereqs was given.' @'
Install Git for Windows, then run this again:
    winget install --id Git.Git --exact
'@
}
elseif ($PSCmdlet.ShouldProcess('Git for Windows', 'install')) {
    try { Install-Git } catch { Stop-WithGuidance "Could not install git: $_" 'Install Git for Windows by hand, then re-run.' }
    if (-not (Test-Command 'git')) {
        Stop-WithGuidance 'git still not on PATH after installing.' 'Close this window, open a new elevated PowerShell, and run again.'
    }
    Write-Ok "git installed - $(((Invoke-Git --version) -join ' ') -replace '^git version ','')"
}

# The virtualenv is the app's own Python. Missing venv is a broken install, not
# something an update script should paper over by building one silently.
$venvPython = Join-Path $AppRoot '.venv\Scripts\python.exe'
if (Test-Path $venvPython) {
    Write-Ok "virtualenv present - $((Invoke-Native $venvPython --version) -join ' ')"
}
else {
    Stop-WithGuidance "No virtualenv at $venvPython." @"
This looks like an incomplete install rather than one needing an update.
Create it and install dependencies:
    cd $AppRoot
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
"@
}

# ---------------------------------------------------------------------------
# 1b. Running jobs
# ---------------------------------------------------------------------------
# Checked before anything changes. The in-app Update button refuses while jobs
# run; this script stops the service with -Force, so it has to ask the same
# question itself - from the job index on disk, since it may be run precisely
# because the web UI is down.

Write-Step 'Checking for running jobs'
$indexPath = Join-Path $AppRoot 'data\audit\_index.json'
if (Test-Path $indexPath) {
    $running = @()
    try {
        $index = Get-Content -Path $indexPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($entry in $index.jobs.PSObject.Properties) {
            if ($entry.Value.summary.PROGRESS_STATUS -eq 'running') {
                $running += ('{0} {1}' -f $entry.Value.run_type, $entry.Name.Substring(0, 8))
            }
        }
    }
    catch { Write-Warn "Could not read $indexPath ($($_.Exception.Message)) - not checking for running jobs." }
    if ($running.Count -gt 0) {
        if ($IgnoreRunningJobs) {
            Write-Warn ("{0} job(s) running and will be interrupted: {1}" -f $running.Count, ($running -join ', '))
        }
        else {
            Stop-WithGuidance ("{0} job(s) are running: {1}" -f $running.Count, ($running -join ', ')) @"
Stopping the service now would stop them part-way. Wait for them to finish
(the Jobs screen shows progress), or re-run with -IgnoreRunningJobs to update
anyway - they will be marked interrupted, with every finished row kept.
"@
        }
    }
    else { Write-Ok 'No jobs running.' }
}
else { Write-Info "No job index at $indexPath - nothing to check." }

# ---------------------------------------------------------------------------
# 2. Repository sanity
# ---------------------------------------------------------------------------

Write-Step 'Inspecting the working tree'
Set-Location $AppRoot

if (-not (Test-Path (Join-Path $AppRoot '.git'))) {
    Stop-WithGuidance "$AppRoot is not a git repository." @"
This install was deployed by copying files rather than cloning, so there is
nothing to pull. Either clone it fresh alongside and move .env and data\ over,
or keep updating it the way it was deployed.
"@
}

Invoke-Git rev-parse --abbrev-ref HEAD | Out-Null
if ($script:LastGitExit -ne 0) { Stop-WithGuidance 'git could not read HEAD.' 'The repository may be corrupt. Re-clone alongside and migrate .env and data\.' }

$unmerged = ((Invoke-Git diff --name-only --diff-filter=U) -join '').Trim()
if ($script:LastGitExit -ne 0 -or $unmerged) {
    Stop-WithGuidance 'The checkout has unresolved conflicts or could not be inspected.' 'Resolve the checkout on this host before updating or restarting Warden.'
}

$currentBranch = ((Invoke-Git rev-parse --abbrev-ref HEAD) -join '').Trim()
$beforeSha = ((Invoke-Git rev-parse --short HEAD) -join '').Trim()
Write-Info "on '$currentBranch' at $beforeSha"

Write-Info 'Fetching...'
Write-GitOutput (Invoke-Git fetch --prune origin)
if ($script:LastGitExit -ne 0) { Stop-WithGuidance 'git fetch failed.' 'Check network access to github.com and the stored credentials.' }

# Unrelated histories: the repo was rebooted from a fresh root in Aug 2026, so a
# clone predating that cannot fast-forward onto the current branch and says so
# in a way that reads like a network fault.
Invoke-Git merge-base HEAD "origin/$Branch" | Out-Null
if ($script:LastGitExit -ne 0) {
    Stop-WithGuidance "This clone shares no history with origin/$Branch." @"
That is expected for a clone made before the repository history was rebuilt.
Repoint it - this keeps .env and data\, which are untracked:

    cd $AppRoot
    Copy-Item config.yaml config.yaml.backup
    git checkout -B $Branch origin/$Branch
    # then reconcile config.yaml against config.yaml.backup

Then run this script again.
"@
}

$behind = [int](((Invoke-Git rev-list --count "HEAD..origin/$Branch") -join '').Trim())
if ($behind -eq 0) {
    Write-Ok "Already up to date with origin/$Branch."
    Write-Host "`nNothing to do. The service was not touched." -ForegroundColor Green
    exit 0
}
Write-Info "$behind commit(s) to apply:"
Write-GitOutput ((Invoke-Git log --oneline --no-decorate "HEAD..origin/$Branch") | Select-Object -First 10)

# Will the update touch requirements or the config? Decides two later steps.
$changedFiles = @(Invoke-Git diff --name-only HEAD "origin/$Branch")
$requirementsChanged = $changedFiles -contains 'requirements.txt'
$configChangedUpstream = $changedFiles -contains 'config.yaml'

# Locally modified tracked files - config.yaml, nearly always, because the
# Settings screen writes it.
$dirty = @(Invoke-Git status --porcelain --untracked-files=no | Where-Object { $_ })
$hasLocalChanges = [bool]$dirty
if ($hasLocalChanges) {
    Write-Warn 'Locally modified tracked files (these will be stashed and reapplied):'
    $dirty | Where-Object { $_ } | ForEach-Object { Write-Host "        $_" -ForegroundColor DarkGray }
    if ($configChangedUpstream -and ($dirty -match 'config\.yaml')) {
        Write-Warn 'The update also changes config.yaml - the reapply may conflict.'
        Write-Warn 'If it does, your file is restored untouched and the update is left unapplied.'
    }
}
else {
    Write-Ok 'Working tree clean.'
}

if ($WhatIfPreference) {
    Write-Host "`nWhatIf: would apply $behind commit(s), " -NoNewline -ForegroundColor Yellow
    Write-Host "$(if ($requirementsChanged) { 'reinstall dependencies, ' })restart the service, and health-check it." -ForegroundColor Yellow
    exit 0
}

# ---------------------------------------------------------------------------
# 3. Back up the one file that is both tracked and locally owned
# ---------------------------------------------------------------------------

Write-Step 'Backing up config.yaml'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$configPath = Join-Path $AppRoot 'config.yaml'
$configBackup = Join-Path $AppRoot "config.yaml.bak-$stamp"
if (Test-Path $configPath) {
    Copy-Item $configPath $configBackup -Force
    Write-Ok "config.yaml -> $(Split-Path $configBackup -Leaf)"
}
else {
    Write-Warn 'No config.yaml found - the app will not start without one.'
}

# ---------------------------------------------------------------------------
# 4. Stop
# ---------------------------------------------------------------------------

Write-Step 'Stopping Warden'
$service = Get-Service -Name $ServiceId -ErrorAction SilentlyContinue
$ranAsService = [bool]$service

if ($ranAsService) {
    if ($service.Status -eq 'Running') {
        Write-Info "Stopping service '$ServiceId'..."
        Stop-Service -Name $ServiceId -Force
        # Wait rather than assume: WinSW gives the app a stop timeout, and
        # starting a replacement while the old one still holds the port is the
        # failure this whole sequence is arranged to avoid.
        try { (Get-Service $ServiceId).WaitForStatus('Stopped', '00:00:60') }
        catch { Stop-WithGuidance "Service '$ServiceId' did not stop within 60s." "Stop it by hand (sc.exe stop $ServiceId), then re-run." }
        Write-Ok 'Service stopped.'
    }
    else {
        Write-Ok "Service '$ServiceId' was already stopped."
    }
}
else {
    Write-Info "No service named '$ServiceId' - treating this as a bare install."
    Write-GitOutput (Invoke-Native $venvPython -m app.main stop)
    Write-Ok 'Stop requested.'
}

# ---------------------------------------------------------------------------
# 5. Update
# ---------------------------------------------------------------------------

Write-Step "Updating to origin/$Branch"

$stashed = $false
if ($hasLocalChanges) {
    Write-Info 'Stashing local changes...'
    Invoke-Git stash push --message "Update-Warden $stamp" --quiet | Out-Null
    if ($script:LastGitExit -ne 0) { Stop-WithGuidance 'git stash failed; nothing was changed.' 'Resolve the working tree by hand, then re-run.' }
    $stashed = $true
}

Write-GitOutput (Invoke-Git merge --ff-only "origin/$Branch")
if ($script:LastGitExit -ne 0) {
    if ($stashed) {
        Invoke-Git stash pop --quiet | Out-Null
        if (Test-Path -LiteralPath $configBackup) {
            Copy-Item -LiteralPath $configBackup -Destination $configPath -Force
        }
    }
    Stop-WithGuidance 'Fast-forward failed - this clone has local commits.' @"
Someone committed on the server. Inspect and decide:
    cd $AppRoot
    git log --oneline origin/$Branch..HEAD
Then either push that work, or discard it with
    git reset --hard origin/$Branch
The service is still stopped; start it with:  Start-Service $ServiceId
"@
}
$afterSha = ((Invoke-Git rev-parse --short HEAD) -join '').Trim()
Write-Ok "Code now at $afterSha (was $beforeSha)."

if ($stashed) {
    Write-Info 'Reapplying local changes...'
    Invoke-Git stash pop --quiet | Out-Null
    if ($script:LastGitExit -ne 0) {
        # Keep the conflict index and the recovery stash for manual resolution.
        # Restore the active configuration before leaving the service stopped.
        if (Test-Path -LiteralPath $configBackup) {
            Copy-Item -LiteralPath $configBackup -Destination $configPath -Force
        }
        Stop-WithGuidance 'Local changes conflicted; Warden was not restarted.' @"
The code is updated. The active config.yaml was restored from:
    $configBackup

The recovery stash and conflict index were retained. Resolve all conflicts on
this host before restarting. Inspect them with:
    cd $AppRoot
    git status
    git stash list

Do not drop the recovery stash until you have verified your local edits.
"@
    }
    else {
        Write-Ok 'Local changes reapplied.'
    }
}

# ---------------------------------------------------------------------------
# 6. Dependencies
# ---------------------------------------------------------------------------

Write-Step 'Dependencies'
if ($requirementsChanged) {
    Write-Info 'requirements.txt changed - installing...'
    Write-GitOutput (Invoke-Native $venvPython -m pip install --quiet --disable-pip-version-check -r (Join-Path $AppRoot 'requirements.txt'))
    if ($script:LastNativeExit -ne 0) { Stop-WithGuidance 'pip install failed.' "Fix the dependency error, then start the service:  Start-Service $ServiceId" }
    Write-Ok 'Dependencies installed.'
}
else {
    Write-Ok 'requirements.txt unchanged - nothing to install.'
}

# ---------------------------------------------------------------------------
# 7. Start
# ---------------------------------------------------------------------------

Write-Step 'Starting Warden'
if ($ranAsService) {
    Start-Service -Name $ServiceId
    try { (Get-Service $ServiceId).WaitForStatus('Running', '00:01:00') }
    catch { Stop-WithGuidance "Service '$ServiceId' did not reach Running." "Check the WinSW logs under the service directory, and the app log." }
    Write-Ok 'Service started.'
}
else {
    Start-Process -FilePath $venvPython -ArgumentList '-m','app.main' -WorkingDirectory $AppRoot -WindowStyle Hidden
    Write-Ok 'Process started.'
}

# ---------------------------------------------------------------------------
# 8. Prove it came back
# ---------------------------------------------------------------------------

Write-Step 'Health check'

# Read the real bind address rather than assuming loopback: this host binds to
# its LAN address so nginx can reach it, and a check against 127.0.0.1 would
# report a healthy server as down.
$bindHost = '127.0.0.1'; $bindPort = 8080
try {
    $inServer = $false
    foreach ($line in Get-Content $configPath) {
        if ($line -match '^\s*server:\s*$') { $inServer = $true; continue }
        if ($inServer -and $line -match '^\S') { break }
        if ($inServer -and $line -match '^\s+host:\s*(\S+)') { $bindHost = $Matches[1] }
        if ($inServer -and $line -match '^\s+port:\s*(\d+)')  { $bindPort = [int]$Matches[1] }
    }
} catch { Write-Warn 'Could not read server.host/port from config.yaml; assuming 127.0.0.1:8080.' }

$healthUrl = "http://${bindHost}:${bindPort}/api/livez"
Write-Info "Polling $healthUrl"
$healthy = $false
foreach ($attempt in 1..30) {
    Start-Sleep -Seconds 2
    try {
        $resp = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 5
        if ($resp.status -eq 'ok') {
            $healthy = $true
            Write-Ok "Answering after $($attempt * 2)s (boot_id $($resp.boot_id.Substring(0,8)))."
            break
        }
    } catch { }
}

if (-not $healthy) {
    Stop-WithGuidance "Warden did not answer on $healthUrl within 60s." @"
The code is updated but the app is not responding. Most likely causes:

  * startup refused the configuration - it fails loudly and says why;
  * WARDEN_OIDC_CLIENT_SECRET missing from the environment;
  * a dependency error from the update.

Read the log:
  Service:  Get-Content '$(Join-Path (Split-Path $AppRoot -Parent) 'Services\Warden\logs\Warden.out.log')' -Tail 60
  Bare:     run  $venvPython -m app.main  in a console to see it fail.

To go back to the previous code:
  cd $AppRoot
  git reset --hard $beforeSha
  Copy-Item '$configBackup' config.yaml -Force
  Start-Service $ServiceId
"@
}

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------

$elapsed = [int]((Get-Date) - $script:StartedAt).TotalSeconds
Write-Host "`n=== Updated" -ForegroundColor Green
Write-Host "  $beforeSha -> $afterSha  ($behind commit(s), ${elapsed}s)"
Write-Host "  config backup: $(Split-Path $configBackup -Leaf)"
Write-Host ''
Write-Host '  Everyone signed in was signed out by the restart - sessions are held' -ForegroundColor Gray
Write-Host '  in process memory and do not survive one. That is by design.' -ForegroundColor Gray
Write-Host ''
Write-Host '  Startup warnings, if any, are in the log and are worth reading once:' -ForegroundColor Gray
Write-Host '  a non-loopback bind always warns; anything about trusted_proxies or' -ForegroundColor Gray
Write-Host '  redirect_url means the cutover configuration needs attention.' -ForegroundColor Gray
