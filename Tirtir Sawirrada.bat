@echo off
title FireGuard - tirtir sawirrada
cd /d "%~dp0"
".venv\Scripts\python.exe" scripts\delete_private_alerts.py "2026-12-29 22:08"
echo.
pause
