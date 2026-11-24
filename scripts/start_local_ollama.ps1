$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $projectRoot 'work\phase3\ollama\ollama.exe'
if (-not (Test-Path -LiteralPath $runtime)) { throw 'Project-local Ollama runtime is not installed.' }
$env:OLLAMA_HOST = '127.0.0.1:11434'
$env:OLLAMA_NO_CLOUD = '1'
if (-not $env:OLLAMA_MODELS) { $env:OLLAMA_MODELS = 'D:\SourceFiles\models' }
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
$env:OLLAMA_FLASH_ATTENTION = '1'
$env:OLLAMA_KV_CACHE_TYPE = 'q4_0'
try {
    $existing = Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 2
    Write-Output 'An Ollama service is already listening. Existing service was left untouched.'
    return
} catch {}
$process = Start-Process -FilePath $runtime -ArgumentList 'serve' -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $projectRoot 'work\phase3\ollama-stdout.log') -RedirectStandardError (Join-Path $projectRoot 'work\phase3\ollama-stderr.log')
$process.Id | Set-Content (Join-Path $projectRoot 'work\phase3\ollama.pid')
Write-Output "Started local-only Ollama service (PID $($process.Id))."
