@echo off
rem desk-buddy : summon the mascot.
rem Stops the background logger first, because two instances would
rem write duplicate events into the same database.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*desk_buddy*' -and $_.Name -match 'python' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
start "" pythonw -m desk_buddy
exit
