# Nightly update: recount from D:\USDC Calendars Local (read-only) and publish docs/data.json.
# Only this project folder is written to. Nothing in the calendar folder is changed.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$log = Join-Path $PSScriptRoot "nightly.log"
"=== $(Get-Date -Format s)" | Out-File $log -Append -Encoding utf8
& "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\calstats.py" *>> $log
git add docs/data.json
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -m "Update counts $(Get-Date -Format 'yyyy-MM-dd HH:mm')" *>> $log
    git push *>> $log
}
