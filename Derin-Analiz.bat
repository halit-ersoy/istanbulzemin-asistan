@echo off
cd /d "%~dp0"
chcp 65001 > nul
echo =======================================================================
echo   İSTANBULZEMİN AI — HAFTA SONU DERİN ANLAMLAMA MOTORU (WORKER)
echo =======================================================================
echo.

if exist "%~dp0scripts\start_local_ollama.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_local_ollama.ps1"
)

if exist .venv\Scripts\python.exe (
    .\.venv\Scripts\python.exe -c "from main import main_vm; res = main_vm.jobs_vm.start_worker_cycle(max_jobs=100, max_seconds=None); print(res); main_vm.close()"
) else (
    python -c "from main import main_vm; res = main_vm.jobs_vm.start_worker_cycle(max_jobs=100, max_seconds=None); print(res); main_vm.close()"
)
pause
