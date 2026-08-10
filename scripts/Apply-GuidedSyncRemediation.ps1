# Run as Administrator on MVSU-WARDEN
Set-Location C:\Warden
$env:PYTHONPATH = "."
python scripts\apply_guided_sync_remediation.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& deploy\winsw\Manage-WardenService.ps1 -Action Restart
