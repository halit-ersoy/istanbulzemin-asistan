param(
    [string]$RepoDir = (Split-Path -Parent $PSScriptRoot),
    [string]$InstanceRoot = '',
    [string]$Remote = 'origin',
    [string]$Branch = 'main',
    [string]$Marker = '-live-',
    [int]$Port = 8000,
    [int]$PollSeconds = 60,
    [string]$TaskName = '',
    [string]$StartCmd = '',
    [switch]$Once,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$resolvedRepo = [IO.Path]::GetFullPath($RepoDir)
$pyVenv = Join-Path $resolvedRepo '.venv\Scripts\python.exe'
$pythonExe = if (Test-Path -LiteralPath $pyVenv) { $pyVenv } else { 'python' }
$updaterPy = Join-Path $resolvedRepo 'scripts\github_live_updater.py'

if (-not (Test-Path -LiteralPath $updaterPy)) {
    throw "github_live_updater.py bulunamadi: $updaterPy"
}

$logBase = if ($InstanceRoot) { Join-Path ([IO.Path]::GetFullPath($InstanceRoot)) 'logs' } else { Join-Path $resolvedRepo 'work' }
New-Item -ItemType Directory -Force -Path $logBase | Out-Null

$stateFile = Join-Path $logBase 'live-state.json'
$logFile = Join-Path $logBase 'live-updater.log'
$lockFile = Join-Path $logBase 'live-updater.lock'

$argsList = @(
    $updaterPy,
    '--repo-dir', $resolvedRepo,
    '--remote', $Remote,
    '--branch', $Branch,
    '--marker', $Marker,
    '--state-file', $stateFile,
    '--log-file', $logFile,
    '--lock-file', $lockFile,
    '--port', "$Port",
    '--poll-seconds', "$PollSeconds"
)

if ($TaskName) {
    $argsList += @('--task-name', $TaskName)
}
if ($StartCmd) {
    $argsList += @('--start-cmd', $StartCmd)
}
if ($Once) {
    $argsList += '--once'
}
if ($DryRun) {
    $argsList += '--dry-run'
}

& $pythonExe @argsList
exit $LASTEXITCODE
