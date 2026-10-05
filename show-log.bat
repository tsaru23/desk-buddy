@echo off
rem desk-buddy : show the most recent activity log.
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
chcp 65001 >nul
python tools\show_log.py 30
pause
