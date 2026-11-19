@echo off
cd /d "%~dp0"
chcp 65001 > nul
echo =======================================================================
echo   İSTANBULZEMİN AI — HAFTA SONU DERİN ANLAMLAMA MOTORU (WORKER)
echo =======================================================================
echo.

if exist .venv\Scripts\python.exe (
    .\.venv\Scripts\python.exe -c "from main import main_vm; print(main_vm.jobs_vm.start_worker_cycle(max_jobs=100))"
) else (
    python -c "from main import main_vm; print(main_vm.jobs_vm.start_worker_cycle(max_jobs=100))"
)
pause
