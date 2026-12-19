# Nightly update: recount from D:\USDC Calendars Local (read-only) and publish docs/data.json.
# Only this project folder is written to. Nothing in the calendar folder is changed.
Set-Location $PSScriptRoot
$log = Join-Path $PSScriptRoot "nightly.log"
function Write-Log($msg) { Add-Content -Path $log -Value $msg -Encoding utf8 }

Write-Log "=== $(Get-Date -Format s)"

# Separate private report (kept outside this repo); it logs to its own coverage.log.
$coverage = Join-Path $PSScriptRoot "..\CoverageStats\run_coverage.ps1"
if (Test-Path $coverage) { & $coverage; Write-Log "coverage report run (exit $LASTEXITCODE)" }

# cmd /c keeps the programs' warning output (stderr) from being treated as PowerShell errors
cmd /c "`"$PSScriptRoot\.venv\Scripts\python.exe`" `"$PSScriptRoot\calstats.py`" >> `"$log`" 2>&1"
if ($LASTEXITCODE -ne 0) { Write-Log "counter failed (exit $LASTEXITCODE); nothing published"; exit 1 }

cmd /c "git add docs/data.json >> `"$log`" 2>&1"
cmd /c "git diff --cached --quiet"
if ($LASTEXITCODE -ne 0) {
    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm'
    cmd /c "git commit -q -m `"Update counts $stamp`" >> `"$log`" 2>&1"
    cmd /c "git push -q >> `"$log`" 2>&1"
    if ($LASTEXITCODE -ne 0) { Write-Log "push failed (exit $LASTEXITCODE)"; exit 1 }
    Write-Log "published"
} else {
    Write-Log "no change"
}
