"""Execute the PowerShell updater's conflict recovery without touching a service."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


def test_powershell_conflict_restores_config_and_stops_before_start(tmp_path):
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is needed to execute Windows updater recovery")
    source = Path(__file__).resolve().parents[1] / "deploy/windows/Update-Warden.ps1"
    script = source.read_text(encoding="utf-8")
    start = script.index('if ($stashed) {\n    Write-Info')
    end = script.index('# 6. Dependencies', start)
    recovery = script[start:end]
    original = b"# local install\r\nserver:\r\n  port: 8081\r\n"
    (tmp_path / "backup.yaml").write_bytes(original)
    (tmp_path / "config.yaml").write_text("conflict markers", encoding="utf-8")
    harness = tmp_path / "recovery.ps1"
    harness.write_text(
        """param($AppRoot, $Source)
$ErrorActionPreference = 'Stop'
$tokens = $null; $parseErrors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($Source, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
$configPath = Join-Path $AppRoot 'config.yaml'
$configBackup = Join-Path $AppRoot 'backup.yaml'
$stashed = $true
$started = $false
$stopped = $false
function Write-Info { param($Message) }
function Write-Ok { param($Message) }
function Invoke-Git {
    if ($args[0] -ne 'stash' -or $args[1] -ne 'pop') { throw 'Unexpected git mutation' }
    $script:LastGitExit = 1
}
function Stop-WithGuidance { param($Message, $Guidance); throw 'recovery stopped' }
try {
""" + recovery + """
    $started = $true
} catch {
    if ($_.Exception.Message -ne 'recovery stopped') { throw }
    $stopped = $true
}
@{started=$started; stopped=$stopped} | ConvertTo-Json -Compress
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(harness), str(tmp_path), str(source)],
        capture_output=True, text=True, timeout=30, check=True,
    )
    assert json.loads(result.stdout) == {"started": False, "stopped": True}
    assert (tmp_path / "config.yaml").read_bytes() == original
