@echo off
cd /d "%~dp0"
chcp 65001 > nul
echo =======================================================================
echo   İSTANBULZEMİN AI — ARŞİV BELGE TARAMA VE ENVANTER
echo =======================================================================
echo.

if exist .venv\Scripts\python.exe (
    .\.venv\Scripts\python.exe -m views.cli_view scan %*
) else (
    python -m views.cli_view scan %*
)
pause
