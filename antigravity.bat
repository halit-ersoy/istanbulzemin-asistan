@echo off
cd /d "%~dp0"
chcp 65001 > nul
set PYTHONIOENCODING=utf-8
if "%ISTANBULZEMIN_ALLOW_CLOUD%"=="" set ISTANBULZEMIN_ALLOW_CLOUD=1
if "%ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL%"=="" set ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL=1
if "%ISTANBULZEMIN_OLLAMA_THINK%"=="" set ISTANBULZEMIN_OLLAMA_THINK=0
if "%ISTANBULZEMIN_LLM_MODEL%"=="" set ISTANBULZEMIN_LLM_MODEL=qwen3:4b-instruct

if exist "%~dp0work\phase3\ollama\ollama.exe" (
    powershell -NoProfile -Command "try { Invoke-WebRequest -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 1 -UseBasicParsing | Out-Null; exit 0 } catch { exit 1 }" > nul 2>&1
    if errorlevel 1 (
        if "%OLLAMA_MODELS%"=="" set "OLLAMA_MODELS=%~dp0work\phase3\ollama-models"
        if "%OLLAMA_NUM_PARALLEL%"=="" set "OLLAMA_NUM_PARALLEL=1"
        if "%OLLAMA_MAX_LOADED_MODELS%"=="" set "OLLAMA_MAX_LOADED_MODELS=1"
        if "%OLLAMA_FLASH_ATTENTION%"=="" set "OLLAMA_FLASH_ATTENTION=1"
        if "%OLLAMA_KV_CACHE_TYPE%"=="" set "OLLAMA_KV_CACHE_TYPE=q4_0"
        start "Istanbulzemin Ollama" /MIN "%~dp0work\phase3\ollama\ollama.exe" serve
        timeout /t 2 /nobreak > nul
    )
)

if exist .venv\Scripts\python.exe (
    .\.venv\Scripts\python.exe -m views.cli_view %*
) else (
    python -m views.cli_view %*
)
