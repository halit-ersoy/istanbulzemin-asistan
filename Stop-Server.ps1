param(
    [int]$Port = $(if ($env:ISTANBULZEMIN_PORT) { [int]$env:ISTANBULZEMIN_PORT } else { 8000 }),
    [int]$TimeoutSec = 120
)
$ErrorActionPreference = 'Stop'
$projectDirectory = [IO.Path]::GetFullPath($PSScriptRoot)
$expectedPython = Join-Path $projectDirectory '.venv\Scripts\python.exe'
$expectedMain = Join-Path $projectDirectory 'main.py'

function Get-ProjectMainProcesses {
    @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
        ($_.ExecutablePath -eq $expectedPython -and $_.CommandLine -match '(?i)(?:^|\s|\")main\.py(?:\s|\"|$)') -or
        ($_.CommandLine -and $_.CommandLine.Contains($expectedMain))
    })
}

$matches = Get-ProjectMainProcesses
if ($matches.Count -eq 0) {
    Write-Host 'Bu projeye ait main.py sunucusu bulunamadi. Terminalden baslattiysaniz Ctrl+C kullanin.'
    exit 0
}

try {
    $graceResp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/system/graceful-stop" -TimeoutSec 5
    Write-Host "Guvenli durdurma sinyali gonderildi ($($graceResp.active_work)). Aktif yazicinin cikmasi bekleniyor..."
    $deadline = (Get-Date).AddSeconds([Math]::Max(5, $TimeoutSec))
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 750
        $alive = Get-ProjectMainProcesses
        if ($alive.Count -eq 0) {
            Write-Host 'Istanbulzemin sunucusu guvenli sekilde kapandi.'
            exit 0
        }
    }
    Write-Warning "Guvenli kapanis $TimeoutSec sn icinde tamamlanmadi; kalan surecler sonlandirilacak."
} catch {
    Write-Warning "HTTP guvenli durdurma cagrisi yapilamadi ($($_.Exception.Message)); surecler sonlandiriliyor."
}

$remaining = Get-ProjectMainProcesses
foreach ($serverProcess in $remaining) {
    Stop-Process -Id $serverProcess.ProcessId -ErrorAction SilentlyContinue
    Write-Host "Istanbulzemin sunucusu durduruldu: $($serverProcess.ProcessId)"
}
