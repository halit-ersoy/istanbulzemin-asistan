@echo off
cd /d "%~dp0"
chcp 65001 > nul
echo =======================================================================
echo   İSTANBULZEMİN AI — SİSTEM YÖNETİM MERKEZİ BAŞLATILIYOR
echo =======================================================================
echo Web Paneli: http://127.0.0.1:8000
echo.

if exist "%~dp0scripts\start_local_ollama.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_local_ollama.ps1"
)

if exist .venv\Scripts\python.exe (
    .\.venv\Scripts\python.exe "%~dp0main.py"
) else (
    python "%~dp0main.py"
)
pause
