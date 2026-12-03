param(
    [Parameter(Mandatory = $true)]
    [string]$ArchiveRoots,
    [string]$InstanceRoot = 'D:\Istanbulzemin',
    [string]$AppDir = (Split-Path -Parent $PSScriptRoot),
    [string]$ModelsDir = '',
    [string]$Remote = 'origin',
    [string]$Branch = '',
    [string]$Marker = '-live-',
    [string]$BindHost = '0.0.0.0',
    [int]$Port = 80,
    [int]$SslPort = 443,
    [string]$AllowedHosts = 'asistan.istanbulzemin.com,*.istanbulzemin.com',
    [int]$PollSeconds = 60,
    [string]$ProfileName = 'main_eg2',
    [string]$CollectionName = 'istanbulzemin_main_eg2',
    [string]$OllamaUrl = 'http://127.0.0.1:11434',
    [string]$PythonExe = '',
    [string]$GitExe = '',
    [string]$OllamaExe = '',
    [string]$TaskUser = '',
    [System.Management.Automation.PSCredential]$TaskCredential = $null,
    [switch]$RegisterTasks,
    [switch]$SkipDeps,
    [switch]$ForceConfig,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$resolvedApp = [IO.Path]::GetFullPath($AppDir)
$resolvedRoot = [IO.Path]::GetFullPath($InstanceRoot)
$resolvedModels = if ($ModelsDir) { [IO.Path]::GetFullPath($ModelsDir) } else { Join-Path $resolvedRoot 'models' }

$gitBin = if ($GitExe -and (Test-Path -LiteralPath $GitExe)) { $GitExe } else {
    $cmdGit = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
    if ($cmdGit) { $cmdGit } else { 'git' }
}

if (-not $Branch) {
    try {
        $detectedBranch = (& $gitBin -C $resolvedApp rev-parse --abbrev-ref HEAD 2>$null).Trim()
        if ($detectedBranch -and $detectedBranch -ne 'HEAD') {
            $Branch = $detectedBranch
        } else {
            $Branch = 'main'
        }
    } catch {
        $Branch = 'main'
    }
}

$configDir = Join-Path $resolvedRoot 'config'
$indexDir = Join-Path $resolvedRoot 'index'
$workDir = Join-Path $resolvedRoot 'work'
$exportsDir = Join-Path $resolvedRoot 'exports'
$logsDir = Join-Path $resolvedRoot 'logs'

$profilePath = Join-Path $configDir 'main-profile.json'
$dbPath = Join-Path $indexDir 'main-archive.db'
$qdrantPath = Join-Path $indexDir 'main-archive.qdrant'
$startAppCmd = Join-Path $resolvedRoot 'start-istanbulzemin.cmd'
$startUpdaterCmd = Join-Path $resolvedRoot 'start-live-updater.cmd'

Write-Host "======================================================================="
Write-Host "  ISTANBULZEMIN AI - ANA SISTEM (400 GB + EMBEDDINGGEMMA2 + QDRANT)"
Write-Host "  VE GITHUB '$Marker' OTOMATIK GUNCELLEME KURULUMU"
Write-Host "======================================================================="
Write-Host "Uygulama Klasoru (Git) : $resolvedApp"
Write-Host "Veri / Indeks Koku     : $resolvedRoot"
Write-Host "Model Deposu           : $resolvedModels"
Write-Host "Arsiv Kaynaklari       : $ArchiveRoots"
Write-Host "GitHub Izleme          : $Remote/$Branch (isaret: '$Marker', aralik: ${PollSeconds}s)"
Write-Host "Profil / Koleksiyon    : $ProfileName / $CollectionName"
Write-Host "Port                   : $Port"
Write-Host ""

if ($DryRun) {
    Write-Host "[DRY-RUN] Dosya sistemi, venv veya Zamanlanmis Gorev degisikligi yapilmadi."
    exit 0
}

# 1. Klasorleri olustur
New-Item -ItemType Directory -Force -Path $resolvedRoot, $configDir, $indexDir, $workDir, $exportsDir, $logsDir, $resolvedModels | Out-Null

# 2. Python / .venv hazirligi
$venvPy = Join-Path $resolvedApp '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPy)) {
    Write-Host "[1/5] Python sanal ortami (.venv) olusturuluyor..."
    if ($PythonExe -and (Test-Path -LiteralPath $PythonExe)) {
        & $PythonExe -m venv (Join-Path $resolvedApp '.venv')
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.14 -m venv (Join-Path $resolvedApp '.venv')
        if ($LASTEXITCODE -ne 0) {
            & python -m venv (Join-Path $resolvedApp '.venv')
        }
    } else {
        & python -m venv (Join-Path $resolvedApp '.venv')
    }
    if (-not (Test-Path -LiteralPath $venvPy)) {
        throw ".venv olusturulamadi. Python 3.14 x64 kurulu oldugundan emin olun."
    }
}

if (-not $SkipDeps) {
    $reqLock = Join-Path $resolvedApp 'requirements-lock.txt'
    if (Test-Path -LiteralPath $reqLock) {
        Write-Host "[2/5] Kilitli bagimliliklar yukleniyor (requirements-lock.txt)..."
        & $venvPy -m pip install --upgrade pip
        & $venvPy -m pip install -r $reqLock
        if ($LASTEXITCODE -ne 0) { throw "pip install basarisiz oldu." }
        $reqVoice = Join-Path $resolvedApp 'requirements-voice.txt'
        if (Test-Path -LiteralPath $reqVoice) {
            Write-Host "[2b/5] Sesli okuma ve dikte bagimliliklari yukleniyor (requirements-voice.txt)..."
            & $venvPy -m pip install -r $reqVoice
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "requirements-voice.txt kurulumu tamamlanamadi; ses modelleri ilk kullanimda tekrar kurulacaktir."
            }
        }
        & $venvPy -m pip check
        if ($LASTEXITCODE -ne 0) { throw "pip check tutarsizlik bildirdi." }
    }
} else {
    Write-Host "[2/5] Bagimlilik kurulumu -SkipDeps ile atlandi."
}

# 3. Arsiv koku izolasyonunu dogrula (400 GB kokunun icine DB/Qdrant/model girmesini engelle)
Write-Host "[3/5] Arsiv koku ve indeks yolu izolasyonu dogrulaniyor..."
$rootList = @($ArchiveRoots -split ';' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($rootList.Count -eq 0) {
    throw "En az bir gecerli -ArchiveRoots yolu verilmelidir."
}
$isoPayload = @{
    roots = $rootList
    db_path = $dbPath
    qdrant_path = $qdrantPath
    work_dir = $workDir
    exports_dir = $exportsDir
    models_dir = $resolvedModels
} | ConvertTo-Json -Compress

$isoScript = @"
import json, sys
from pathlib import Path
sys.path.insert(0, r'$resolvedApp')
from models.settings_model import validate_archive_root_isolation
d = json.loads(sys.stdin.read())
validate_archive_root_isolation(
    d['roots'],
    db_path=d['db_path'],
    qdrant_path=d['qdrant_path'],
    work_dir=d['work_dir'],
    exports_dir=d['exports_dir'],
    models_dir=d['models_dir'],
)
print('ISOLATION_OK')
"@
$isoOut = $isoPayload | & $venvPy -c $isoScript
if ($LASTEXITCODE -ne 0 -or $isoOut -notmatch 'ISOLATION_OK') {
    throw "Arsiv izolasyon dogrulamasi basarisiz!"
}

# 4. main-profile.json olustur (pilot_eg2'den embeddinggemma-2:270m + 768d + digest korunur)
Write-Host "[4/5] Ana sistem profili ($profilePath) ve baslatici betikler olusturuluyor..."
if (-not (Test-Path -LiteralPath $profilePath) -or $ForceConfig) {
    $profGenPayload = @{
        base_file = (Join-Path $resolvedApp 'embedding-profile.json')
        out_file = $profilePath
        profile_name = $ProfileName
        collection_name = $CollectionName
        db_path = ($dbPath -replace '\\', '/')
        qdrant_path = ($qdrantPath -replace '\\', '/')
        force = [bool]$ForceConfig
    } | ConvertTo-Json -Compress

    $profGenScript = @"
import json, sys
from pathlib import Path
d = json.loads(sys.stdin.read())
base = json.loads(Path(d['base_file']).read_text(encoding='utf-8-sig'))
p = dict(base['profiles']['pilot_eg2'])
p.update(
    description='Ana Sistem 400 GB Uretim Katalogu (EmbeddingGemma 2 270m + Qdrant)',
    db_path=d['db_path'],
    qdrant_path=d['qdrant_path'],
    collection_name=d['collection_name'],
)
cfg = {'active_profile': d['profile_name'], 'profiles': {d['profile_name']: p}}
out = Path(d['out_file'])
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
print('PROFILE_OK')
"@
    $profOut = $profGenPayload | & $venvPy -c $profGenScript
    if ($LASTEXITCODE -ne 0 -or $profOut -notmatch 'PROFILE_OK') {
        throw "main-profile.json olusturulamadi."
    }
} else {
    Write-Host "Mevcut profil korundu (uzerine yazilmadi): $profilePath"
}

$allowLanVal = if ($BindHost -notin @('127.0.0.1', 'localhost', '::1')) { '1' } else { '0' }
$ollamaEnvLine = if ($OllamaExe -and (Test-Path -LiteralPath $OllamaExe)) { "set `"ISTANBULZEMIN_OLLAMA_EXE=$OllamaExe`"`r`n" } else { '' }
$appCmdContent = @"
@echo off
chcp 65001 > nul
setlocal
cd /d "$resolvedApp"
set "PYTHONUTF8=1"
set "OLLAMA_MODELS=$resolvedModels"
set "ISTANBULZEMIN_MODELS_DIR=$resolvedModels"
set "ISTANBULZEMIN_OLLAMA_URL=$OllamaUrl"
$ollamaEnvLine`set "ISTANBULZEMIN_PROFILE_PATH=$profilePath"
set "ISTANBULZEMIN_EMBEDDING_PROFILE=$ProfileName"
set "ISTANBULZEMIN_ARCHIVE_ROOTS=$ArchiveRoots"
set "ISTANBULZEMIN_WORK_DIR=$workDir"
set "ISTANBULZEMIN_EXPORTS_DIR=$exportsDir"
set "ISTANBULZEMIN_NO_BROWSER=1"
set "ISTANBULZEMIN_HOST=$BindHost"
set "ISTANBULZEMIN_ALLOW_LAN=$allowLanVal"
set "ISTANBULZEMIN_ALLOWED_HOSTS=$AllowedHosts"
set "ISTANBULZEMIN_PORT=$Port"
set "ISTANBULZEMIN_SSL_PORT=$SslPort"
if not exist "$logsDir" mkdir "$logsDir"
"$venvPy" "$resolvedApp\main.py" --host $BindHost --port $Port --ssl-port $SslPort --no-browser >> "$logsDir\service.log" 2>&1
"@
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($startAppCmd, ($appCmdContent -replace "`r?`n", "`r`n"), $utf8NoBom)

if ($allowLanVal -eq '1') {
    $fwPorts = @($Port)
    if ($SslPort -gt 0 -and $SslPort -ne $Port) { $fwPorts += $SslPort }
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) {
        foreach ($fwPort in $fwPorts) {
            $ruleName = "Istanbulzemin-Asistan-Web-$fwPort"
            try {
                $existingRule = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
                if (-not $existingRule) {
                    New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $fwPort -Action Allow -Profile Any | Out-Null
                    Write-Host "Windows Guvenlik Duvari kurali eklendi: $ruleName (TCP $fwPort)"
                }
            } catch {
                Write-Warning "Guvenlik duvari kurali eklenemedi ($ruleName): $($_.Exception.Message)"
            }
        }
    } else {
        Write-Warning "Yonetici yetkisi yok; agdan erisim icin Windows Guvenlik Duvarinda TCP $($fwPorts -join ', ') portlarini acin."
    }
}

$gitEnvLine = if ($GitExe -and (Test-Path -LiteralPath $GitExe)) { "set `"ISTANBULZEMIN_GIT_EXE=$GitExe`"`r`n" } else { '' }
$taskArg = if ($RegisterTasks) { ' -TaskName "Istanbulzemin-Asistan"' } else { '' }
$updaterCmdContent = @"
@echo off
chcp 65001 > nul
setlocal
cd /d "$resolvedApp"
$gitEnvLine`powershell -NoProfile -ExecutionPolicy Bypass -File "$resolvedApp\scripts\run_live_updater.ps1" -RepoDir "$resolvedApp" -InstanceRoot "$resolvedRoot" -Remote "$Remote" -Branch "$Branch" -Marker "$Marker" -Port $Port -PollSeconds $PollSeconds$taskArg -StartCmd "$startAppCmd"
"@
[System.IO.File]::WriteAllText($startUpdaterCmd, ($updaterCmdContent -replace "`r?`n", "`r`n"), $utf8NoBom)

# 5. Ollama ve model hazirlik denetimi
Write-Host "[5/5] Ollama ve gerekli modeller (embeddinggemma-2:270m, qwen3.5:4b) kontrol ediliyor..."
try {
    $tagsResp = Invoke-RestMethod -Uri "$OllamaUrl/api/tags" -TimeoutSec 4
    $modelNames = @($tagsResp.models | ForEach-Object { $_.name })
    $hasEg2 = $modelNames | Where-Object { $_ -like 'embeddinggemma-2:270m*' }
    $hasQwen = $modelNames | Where-Object { $_ -like 'qwen3.5:4b*' }
    Write-Host "Ollama erisilebilir ($OllamaUrl). Modeller: $($modelNames -join ', ')"
    if (-not $hasEg2) {
        Write-Warning "embeddinggemma-2:270m bulunamadi! 'ollama pull embeddinggemma-2:270m' veya model klasorunu kopyalayin."
    }
    if (-not $hasQwen) {
        Write-Warning "qwen3.5:4b bulunamadi! Derin analiz icin 'ollama pull qwen3.5:4b' calistirin."
    }
} catch {
    Write-Warning "Ollama su an $OllamaUrl adresinde yanit vermedi (uygulama acilirken work\phase3\ollama varsa otomatik baslatilacak veya sistem Ollama servisi kullanilacir)."
}

if ($RegisterTasks) {
    Write-Host ""
    Write-Host "Windows Zamanlanmis Gorevleri kaydediliyor..."
    if ($TaskCredential -ne $null) {
        $cred = $TaskCredential
    } else {
        $effectiveUser = if ($TaskUser) { $TaskUser } else { "$env:USERDOMAIN\$env:USERNAME" }
        $cred = Get-Credential -UserName $effectiveUser -Message 'Gorev hesabi parolasini girin (oturum acilmadan ve UNC ag kaynaklari icin)'
    }
    $rawUser = $cred.UserName
    $rawPass = $cred.GetNetworkCredential().Password

    $taskSettings = New-ScheduledTaskSettingsSet `
        -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Hours 0) `
        -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1)

    $appAction = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$startAppCmd`"" -WorkingDirectory $resolvedApp
    $appTrigger = New-ScheduledTaskTrigger -AtStartup
    Register-ScheduledTask -TaskName 'Istanbulzemin-Asistan' -Action $appAction -Trigger $appTrigger -Settings $taskSettings -User $rawUser -Password $rawPass -RunLevel Highest -Force | Out-Null

    $updAction = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$startUpdaterCmd`"" -WorkingDirectory $resolvedApp
    $updTrigger = New-ScheduledTaskTrigger -AtStartup
    Register-ScheduledTask -TaskName 'Istanbulzemin-LiveUpdater' -Action $updAction -Trigger $updTrigger -Settings $taskSettings -User $rawUser -Password $rawPass -RunLevel Highest -Force | Out-Null

    Write-Host "Kaydedilen gorevler: Istanbulzemin-Asistan, Istanbulzemin-LiveUpdater"
    Write-Host "Baslatmak icin:"
    Write-Host "  Start-ScheduledTask -TaskName 'Istanbulzemin-Asistan'"
    Write-Host "  Start-ScheduledTask -TaskName 'Istanbulzemin-LiveUpdater'"
} else {
    Write-Host ""
    Write-Host "Kurulum hazirlandi. Zamanlanmis gorev kaydetmek icin -RegisterTasks ekleyin veya elle baslatin:"
    Write-Host "  1) Uygulama   : $startAppCmd"
    Write-Host "  2) LiveUpdater: $startUpdaterCmd"
}
