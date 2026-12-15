param(
    [Parameter(Mandatory = $true)][string]$WorkerPath,
    [Parameter(Mandatory = $true)][string]$RequestPath,
    [Parameter(Mandatory = $true)][string]$ResponsePath,
    [Parameter(Mandatory = $true)][string]$DesktopUser,
    [Parameter(Mandatory = $true)][int]$TimeoutSeconds
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$taskName = 'Istanbulzemin-Excel-' + [guid]::NewGuid().ToString('N')
$registered = $false
$locked = $false
$mutex = [Threading.Mutex]::new($false, 'Local\Istanbulzemin.ExcelDesktopWorker')
$clock = [Diagnostics.Stopwatch]::StartNew()

try {
    try { $locked = $mutex.WaitOne([TimeSpan]::FromSeconds($TimeoutSeconds)) }
    catch [Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { throw 'Excel masaustu islem sirasi dolu. Tekrar deneyin.' }
    $remaining = $TimeoutSeconds - [int][Math]::Ceiling($clock.Elapsed.TotalSeconds)
    if ($remaining -lt 2) { throw 'Excel masaustu islem sirasi zaman asimina ugradi.' }

    $directory = Split-Path -Parent $RequestPath
    $worker = Join-Path $directory 'worker.ps1'
    Copy-Item -LiteralPath $WorkerPath -Destination $worker
    $acl = Get-Acl -LiteralPath $directory
    $rule = [Security.AccessControl.FileSystemAccessRule]::new(
        $DesktopUser, 'Modify', 'ContainerInherit,ObjectInherit', 'None', 'Allow'
    )
    $acl.AddAccessRule($rule)
    Set-Acl -LiteralPath $directory -AclObject $acl

    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -RequestPath "{1}" -ResponsePath "{2}"' -f $worker, $RequestPath, $ResponsePath
    $action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments -WorkingDirectory $directory
    $principal = New-ScheduledTaskPrincipal -UserId $DesktopUser -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::FromSeconds($remaining)) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings | Out-Null
    $registered = $true
    Start-ScheduledTask -TaskName $taskName

    while ($clock.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
        $task = Get-ScheduledTask -TaskName $taskName
        if ($task.State -eq 'Ready') {
            if (Test-Path -LiteralPath $ResponsePath -PathType Leaf) { return }
            $info = Get-ScheduledTaskInfo -TaskName $taskName
            if ($info.LastRunTime -gt (Get-Date).AddSeconds(-$TimeoutSeconds)) {
                throw ('Excel masaustu gorevi sonuc vermedi (0x{0:X8}). Yapilandirilan Windows oturumunun acik oldugunu kontrol edin.' -f $info.LastTaskResult)
            }
        }
        Start-Sleep -Milliseconds 400
    }
    throw 'Excel masaustu gorevi zaman asimina ugradi. Yapilandirilan Windows oturumunu kontrol edin.'
}
catch {
    $detail = @{ok = $false; error = $_.Exception.Message; error_kind = 'desktop_worker'} | ConvertTo-Json -Compress
    [IO.File]::WriteAllText($ResponsePath, $detail, [Text.UTF8Encoding]::new($false))
}
finally {
    try {
        if ($registered) {
            if ((Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue).State -in @('Running', 'Queued')) {
                Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
            }
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
        }
    }
    finally {
        if ($locked) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}
