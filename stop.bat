@echo off
rem desk-buddy : stop the background process started at logon.
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*desk_buddy*' -and $_.Name -match 'python' }; if ($p) { $p | ForEach-Object { Write-Host ('stopped PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force } } else { Write-Host 'desk-buddy is not running.' }"
pause
