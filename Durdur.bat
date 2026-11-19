@echo off
cd /d "%~dp0"
powershell -NoProfile -File "%~dp0Stop-Server.ps1"
pause
