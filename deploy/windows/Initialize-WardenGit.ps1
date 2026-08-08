#Requires -Version 5.1
<#
.SYNOPSIS
    Turn a copied Warden install into a git clone, in place, without losing data.

.DESCRIPTION
    Run this ONCE on a host where C:\Warden was deployed by copying files rather
    than cloning. After it, Update-Warden.ps1 works and so does the Update &
    restart button in the console.

    HOW TO RUN IT

    Save this file to the server and run it from an ELEVATED PowerShell:

        powershell -ExecutionPolicy Bypass -File C:\Temp\Initialize-WardenGit.ps1

    Do NOT paste the contents into a PowerShell prompt. The console executes
    each line as its own statement, so `else` and `elseif` arrive with no
    preceding `if` and fail with "The term 'else' is not recognized".

    WHY IN PLACE RATHER THAN A FRESH CLONE

    `.venv` bakes absolute paths into its scripts, so moving the install to a
    new directory breaks the virtualenv and the service definition that points
    at it. Initialising git inside the existing directory keeps both.

    WHAT SURVIVES

    Everything untracked, which is everything that matters operationally:

        .env            the OIDC client secret
        .venv\          the virtualenv, with its absolute paths intact
        data\           job history, snapshots, per-operator preferences

    WHAT IS REPLACED

    Tracked files - the application code, the docs, and `config.yaml`. Your
    config.yaml is backed up first and then restored over the repository's, so
    the host keeps running with the settings it has now. Git will show it as
    modified from that point on, which is the normal steady state on a server:
    the Settings screen writes that file and it is tracked.

.PARAMETER AppRoot
    Where Warden lives. Default C:\Warden.

.PARAMETER RepoUrl
    Remote to attach. Default is the perrylabdevel/warden repository.

.PARAMETER Branch
    Branch to track. Default master.

.PARAMETER KeepRepoConfig
    Keep the repository's config.yaml instead of restoring the server's. Only
    when you know the committed one is the one you want.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Initialize-WardenGit.ps1
#>
[CmdletBinding()]
param(
    [string]$AppRoot = 'C:\Warden',
    [string]$RepoUrl = 'https://github.com/perrylabdevel/warden.git',
    [string]$Branch = 'master',
    [switch]$KeepRepoConfig
)

$ErrorActionPreference = 'Stop'

function Write-Step { param([string]$m) Write-Host "`n=== $m" -ForegroundColor Cyan }
function Write-Ok   { param([string]$m) Write-Host "  OK    $m" -ForegroundColor Green }
function Write-Info { param([string]$m) Write-Host "  ..    $m" -ForegroundColor Gray }
function Write-Warn { param([string]$m) Write-Host "  WARN  $m" -ForegroundColor Yellow }

function Stop-WithGuidance {
    param([string]$Message, [string]$Guidance)
    Write-Host "  FAIL  $Message" -ForegroundColor Red
    if ($Guidance) { Write-Host "`n$Guidance" -ForegroundColor Yellow }
    exit 1
}

function Test-Command {
    param([string]$Name)
    [bool](Get-Command $Name -ErrorAction SilentlyContinue)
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
# 0. Elevation and sanity
# ---------------------------------------------------------------------------

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = ([Security.Principal.WindowsPrincipal]$identity).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Stop-WithGuidance 'Not running elevated.' @'
Installing git and writing under C:\ both need an elevated session.
Right-click PowerShell -> Run as administrator, then:
    powershell -ExecutionPolicy Bypass -File .\Initialize-WardenGit.ps1
'@
}

Write-Host 'Warden - convert a copied install into a git clone' -ForegroundColor White
Write-Host "  AppRoot : $AppRoot"
Write-Host "  Remote  : $RepoUrl"
Write-Host "  Branch  : $Branch"

if (-not (Test-Path $AppRoot)) {
    Stop-WithGuidance "$AppRoot does not exist." 'Point -AppRoot at the Warden install.'
}

if (Test-Path (Join-Path $AppRoot '.git')) {
    Write-Ok 'Already a git repository - nothing to do.'
    Write-Host "`nUse Update-Warden.ps1 from now on." -ForegroundColor Green
    exit 0
}

# A missing virtualenv means this is not the install we think it is, and
# `git checkout -f` is not something to run against a directory by mistake.
$venvPython = Join-Path $AppRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
    Stop-WithGuidance "No virtualenv at $venvPython." @"
This does not look like a Warden install. Check -AppRoot before continuing -
this script replaces tracked files in whatever directory it is pointed at.
"@
}
Write-Ok "Found the install ($((Invoke-Native $venvPython --version) -join ' '))."

# ---------------------------------------------------------------------------
# 1. git
# ---------------------------------------------------------------------------

Write-Step 'Checking git'

if (-not (Test-Command 'git')) {
    Write-Info 'git is not installed.'
    if (Test-Command 'winget') {
        Write-Info 'Installing via winget (this takes a minute)...'
        Invoke-Native winget install --id Git.Git --exact --silent `
            --accept-package-agreements --accept-source-agreements | Out-Null
    }
    else {
        Write-Info 'winget unavailable; downloading the Git for Windows installer...'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $api = 'https://api.github.com/repos/git-for-windows/git/releases/latest'
        $release = Invoke-RestMethod -Uri $api -Headers @{ 'User-Agent' = 'warden-bootstrap' } -TimeoutSec 60
        $asset = $release.assets | Where-Object { $_.name -like '*64-bit.exe' } | Select-Object -First 1
        if (-not $asset) { Stop-WithGuidance 'No 64-bit Git installer found.' 'Install Git for Windows by hand, then re-run.' }
        $installer = Join-Path $env:TEMP $asset.name
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $installer -TimeoutSec 900
        Start-Process -FilePath $installer -ArgumentList '/VERYSILENT','/NORESTART' -Wait
        Remove-Item $installer -ErrorAction SilentlyContinue
    }

    # Refresh PATH in this session rather than making the operator reopen it.
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
    $gitCmd = Join-Path $env:ProgramFiles 'Git\cmd'
    if ((Test-Path $gitCmd) -and ($env:Path -notlike "*$gitCmd*")) { $env:Path += ";$gitCmd" }

    if (-not (Test-Command 'git')) {
        Stop-WithGuidance 'git still not on PATH.' 'Close this window, open a new elevated PowerShell, and run again.'
    }
}
$gitVersion = (Invoke-Git --version) -join ' '
Write-Ok "git present - $($gitVersion -replace '^git version ','')"

# ---------------------------------------------------------------------------
# 2. Back up the files that are yours
# ---------------------------------------------------------------------------

Write-Step 'Backing up'

Set-Location $AppRoot
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupDir = Join-Path $AppRoot "pre-git-backup-$stamp"
New-Item -ItemType Directory -Path $backupDir | Out-Null

foreach ($name in @('config.yaml', '.env')) {
    $path = Join-Path $AppRoot $name
    if (Test-Path $path) {
        Copy-Item $path (Join-Path $backupDir $name) -Force
        Write-Ok "$name -> $(Split-Path $backupDir -Leaf)\$name"
    }
    else {
        Write-Warn "$name not found."
    }
}
Write-Info 'data\ and .venv\ are untracked and are not touched by any of this.'

# ---------------------------------------------------------------------------
# 3. Attach the repository
# ---------------------------------------------------------------------------

Write-Step "Attaching $RepoUrl"

Invoke-Git init --quiet | Out-Null
if ($script:LastGitExit -ne 0) { Stop-WithGuidance 'git init failed.' 'Check write permissions on the directory.' }

# Only remove an origin that exists. Removing one that does not is not an error
# worth stopping for, but git reports it on stderr, which under 'Stop' would
# terminate the script - which is exactly how this failed the first time.
Invoke-Git remote get-url origin | Out-Null
if ($script:LastGitExit -eq 0) {
    Invoke-Git remote remove origin | Out-Null
    Write-Info 'Replaced the existing origin.'
}
Invoke-Git remote add origin $RepoUrl | Out-Null
if ($script:LastGitExit -ne 0) { Stop-WithGuidance 'Could not add the remote.' "Check the URL: $RepoUrl" }
Write-Ok 'Remote added.'

Write-Info 'Fetching (a private repo will prompt for credentials)...'
Write-GitOutput (Invoke-Git fetch --prune origin)
if ($script:LastGitExit -ne 0) {
    Stop-WithGuidance 'git fetch failed.' @"
For a private repository this is nearly always authentication.

Git for Windows ships Git Credential Manager, which opens a browser prompt on
the first fetch. On a server with no interactive browser, use a personal access
token with 'repo' scope instead:

    git remote set-url origin https://<TOKEN>@github.com/perrylabdevel/warden.git
    git fetch origin

Nothing was changed except adding a remote. The backups are in:
    $backupDir
"@
}

Invoke-Git rev-parse --verify "origin/$Branch" | Out-Null
if ($script:LastGitExit -ne 0) {
    $available = (Invoke-Git branch -r) -join ', '
    Stop-WithGuidance "origin/$Branch does not exist." "Check -Branch. Available: $available"
}
Write-Ok "Fetched origin/$Branch."

# ---------------------------------------------------------------------------
# 4. Adopt the tracked files
# ---------------------------------------------------------------------------

Write-Step "Checking out $Branch"

Write-Warn 'Tracked files are about to be replaced with the repository versions.'
Write-Info "Untracked files (.env, .venv\, data\) are left exactly as they are."

# -f is required and is the whole point: the working tree currently holds copies
# that git has never seen, and without it every one of them is an obstruction.
Write-GitOutput (Invoke-Git checkout -f -B $Branch "origin/$Branch")
if ($script:LastGitExit -ne 0) {
    Stop-WithGuidance 'Checkout failed.' @"
The repository is attached but the working tree was not replaced.
Your backups are in:
    $backupDir
"@
}
$sha = ((Invoke-Git rev-parse --short HEAD) -join '').Trim()
Write-Ok "Now on $Branch at $sha."

# ---------------------------------------------------------------------------
# 5. Put the server's config back
# ---------------------------------------------------------------------------

Write-Step 'Reconciling config.yaml'

$savedConfig = Join-Path $backupDir 'config.yaml'
if ($KeepRepoConfig) {
    Write-Warn "Keeping the repository's config.yaml (-KeepRepoConfig)."
    Write-Info "The server's previous file is at $savedConfig"
}
elseif (Test-Path $savedConfig) {
    Copy-Item (Join-Path $AppRoot 'config.yaml') (Join-Path $backupDir 'config.yaml.from-repo') -Force
    Copy-Item $savedConfig (Join-Path $AppRoot 'config.yaml') -Force
    Write-Ok "Restored the server's config.yaml."
    Write-Info 'git will now report it as modified. That is the normal steady state:'
    Write-Info 'the Settings screen writes that file and it is tracked in git.'
    Write-Info "The repository's version is at $backupDir\config.yaml.from-repo - worth"
    Write-Info 'diffing once, because the committed one carries the cutover values.'
}
else {
    Write-Warn 'No previous config.yaml was found; the repository version is in place.'
}

# ---------------------------------------------------------------------------
# 6. Dependencies
# ---------------------------------------------------------------------------

Write-Step 'Dependencies'
Write-Info 'Installing from the repository requirements.txt...'
Write-GitOutput (Invoke-Native $venvPython -m pip install --quiet --disable-pip-version-check -r (Join-Path $AppRoot 'requirements.txt'))
if ($script:LastNativeExit -ne 0) {
    Write-Warn 'pip install reported an error - review it before starting the service.'
}
else {
    Write-Ok 'Dependencies installed.'
}

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------

Write-Host "`n=== Done" -ForegroundColor Green
Write-Host "  $AppRoot is now a git clone tracking origin/$Branch at $sha."
Write-Host "  Backups: $backupDir"
Write-Host ''
Write-Host '  Next:' -ForegroundColor White
Write-Host "    1. Compare the two configs and settle on one:"
Write-Host "         code --diff $AppRoot\config.yaml $backupDir\config.yaml.from-repo"
Write-Host '    2. Restart the service:'
Write-Host '         Restart-Service Warden'
Write-Host '    3. From now on, update with:'
Write-Host "         powershell -ExecutionPolicy Bypass -File $AppRoot\deploy\windows\Update-Warden.ps1"
Write-Host '       or the Update & restart button in the console (Admin only).'
Write-Host ''
Write-Host '  The service was NOT restarted by this script - the code changed under a' -ForegroundColor Gray
Write-Host '  running process, so restart it deliberately once the config is settled.' -ForegroundColor Gray
