@echo off
rem desk-buddy : show whether it is running, and its footprint.
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*desk_buddy*' -and $_.Name -match 'python' }; if ($p) { $p | ForEach-Object { $ws = (Get-Process -Id $_.ProcessId).WorkingSet64/1MB; Write-Host ('running  PID={0}  RAM={1:N1} MB' -f $_.ProcessId, $ws) } } else { Write-Host 'not running' }"
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$l = \"$env:USERPROFILE\.desk-buddy\desk-buddy.log\"; if (Test-Path $l) { Write-Host '--- last log lines ---'; Get-Content $l -Tail 5 -Encoding UTF8 }"
pause
