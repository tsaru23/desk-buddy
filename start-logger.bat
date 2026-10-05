@echo off
rem desk-buddy : observe only, no mascot window.
rem Use this for the first two weeks to calibrate thresholds.
cd /d "%~dp0"
python -m desk_buddy --logger-only
pause
