$ErrorActionPreference = 'Stop'
$projectDirectory = [IO.Path]::GetFullPath($PSScriptRoot)
$expectedPython = Join-Path $projectDirectory '.venv\Scripts\python.exe'
$expectedMain = Join-Path $projectDirectory 'main.py'
$matches = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
    ($_.ExecutablePath -eq $expectedPython -and $_.CommandLine -match '(?i)(?:^|\s|\")main\.py(?:\s|\"|$)') -or
    ($_.CommandLine -and $_.CommandLine.Contains($expectedMain))
})
if ($matches.Count -eq 0) {
    Write-Host 'Bu projeye ait main.py sunucusu bulunamadi. Terminalden baslattiysaniz Ctrl+C kullanin.'
    exit 0
}
foreach ($serverProcess in $matches) {
    Stop-Process -Id $serverProcess.ProcessId -ErrorAction Stop
    Write-Host "Istanbulzemin sunucusu durduruldu: $($serverProcess.ProcessId)"
}
