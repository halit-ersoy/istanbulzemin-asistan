# Yakup · İzole pilot kurulum rehberi

## Uzak Masaüstü üzerinden yönetici SSH erişimini hazırlama

Bu adımlar Yakup ile istemcinin aynı ofis ağı veya VPN içinde olduğunu ve Yakup'ta mevcut bir yerel Windows yönetici hesabı kullanılacağını varsayar.

1. **Yakup'un Uzak Masaüstü penceresinde** PowerShell'i yönetici olarak aç. Aşağıdaki komutlar kullanıcıyı, ağ adreslerini, SSH hizmetini ve sunucunun ED25519 parmak izini gösterir. Kurulum yeniden başlatma isterse uygun zamanda yeniden başlatıp devam et.

    ```powershell
    whoami
    Get-NetIPConfiguration | Where-Object IPv4DefaultGateway | Select-Object InterfaceAlias,IPv4Address
    Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
    Set-Service sshd -StartupType Automatic
    Start-Service sshd
    Get-Service sshd
    Get-NetTCPConnection -LocalPort 22 -State Listen
    Get-NetFirewallRule -Name OpenSSH-Server-In-TCP -ErrorAction SilentlyContinue
    ssh-keygen -lf "$env:ProgramData\ssh\ssh_host_ed25519_key.pub"
    ```

    Windows kurulumunun oluşturduğu kural devre dışıysa etkinleştir. Kural eksikse yönetici PowerShell'inde istemcinin Yakup tarafından görülen gerçek LAN/VPN IP adresi için TCP 22 gelen bağlantı kuralı oluştur. Örnek: `New-NetFirewallRule -Name IZ-SSH-Ofis -DisplayName 'IZ SSH ofis' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 22 -RemoteAddress 192.168.1.30`. Örnekteki adresi gerçek istemci adresiyle değiştir. Modemde port yönlendirmesi gerekmiyor.

2. **Antigravity'nin terminal çalıştırdığı bilgisayarda**, aynı kullanıcı hesabında, aşağıdaki örnek IP ve kullanıcıyı Yakup'taki sonuçlarla değiştir. İlk bağlantıda SHA256 parmak izini Yakup ekranıyla karşılaştır. Eşleşiyorsa onayla. Parola sorulursa Windows hesabının parolasını terminalde kendin gir. Windows Hello PIN'i SSH parolası olarak kullanılmaz.

    ```powershell
    Test-NetConnection 192.168.1.50 -Port 22
    ssh -o HostKeyAlgorithms=ssh-ed25519 -l halit 192.168.1.50
    ```

    Uzak kabukta `hostname` ve `whoami` çalıştır. `powershell -NoProfile` ile uzak PowerShell'e girip yönetici yetkisini doğrula:

    ```powershell
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    ```

3. **Antigravity için anahtarlı erişim.** İstemcide yeni bir yerel PowerShell aç. Yukarıdaki uzak kabukta anahtar üretme. Aşağıdaki dosya zaten varsa üzerine yazmadan mevcut kurulumunu kullan veya farklı ad seç.

    ```powershell
    New-Item -ItemType Directory -Force "$env:USERPROFILE\.ssh" | Out-Null
    ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\yakup_istanbulzemin" -C "istanbulzemin-yakup"
    Get-Content "$env:USERPROFILE\.ssh\yakup_istanbulzemin.pub"
    ```

    Bir anahtar parolası belirle. Windows istemcide yönetici PowerShell'inden `Set-Service ssh-agent -StartupType Manual` ve `Start-Service ssh-agent` çalıştır. Ardından Antigravity'yi açan normal kullanıcı oturumunda `ssh-add "$env:USERPROFILE\.ssh\yakup_istanbulzemin"` çalıştırıp anahtar parolasını kendin gir.

4. **Yakup'un RDP yönetici PowerShell'inde**, varsayılan Windows OpenSSH yönetici yapılandırması için yalnızca istemcide çıkan tek satırlık **.pub** metnini ekle. Mevcut kayıtları koru.

    ```powershell
    $keyFile = Join-Path $env:ProgramData 'ssh\administrators_authorized_keys'
    $pub = (Read-Host 'ssh-ed25519 ile başlayan açık anahtar satırını yapıştır').Trim()
    if ($pub -notmatch '^ssh-ed25519 [A-Za-z0-9+/=]+(?: .*)?$') { throw 'Açık anahtar biçimini kontrol et' }
    if (!(Test-Path $keyFile) -or $pub -notin @(Get-Content $keyFile)) {
        Add-Content -LiteralPath $keyFile -Value $pub -Encoding ascii
    }
    icacls.exe $keyFile /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F'
    icacls.exe $keyFile
    ```

    Varsayılan yönetici anahtar dosyası yönetici hesapları için ortaktır. ACL çıktısında yalnız SYSTEM ve yerel Yöneticiler grubunun yetkisi olduğunu doğrula.

5. **İstemcide**, gerçek kullanıcı ve IP ile Antigravity'nin kullanacağı etkileşimsiz bağlantıyı test et:

    ```powershell
    ssh -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -i "$env:USERPROFILE\.ssh\yakup_istanbulzemin" -l halit 192.168.1.50 hostname
    ```

    Çıktı Yakup olmalı. Antigravity'ye gerçek IP, kullanıcı ve yerel anahtar dosyasının yolunu ver. Özel anahtarın içeriği ve parolalar istemcide kalır. SMB paylaşımlarına erişimi daha sonra İstanbulzemin'i çalıştıracak görev hesabıyla ayrıca doğrula. [Microsoft Windows OpenSSH kurulumu](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse) · [Microsoft Windows SSH anahtar yönetimi](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_keymanagement)

## Uygulama kurulumu

Bu rehber geliştirme bilgisayarında geçici kurulum dizini (`iz-portable-test-006`) ve geçici canlı arşiv üzerinde doğrulanan komutları, yeni **Arşiv işlemleri** ekranını ve tek örnek Windows Zamanlanmış Görev yönetimini esas alır. Aşağıdaki `E:` örnek disk harfidir; Yakup'ta gerçek harfi doğrula. Komutlar PowerShell içindir.

### 1. Disk düzeni ve Windows önkoşulu
Yeni 1,5 TB diskte program için `E:\Istanbulzemin\app`, modeller için `E:\Istanbulzemin\models`, indeks için `E:\Istanbulzemin\index`, log ve görev betiği için `E:\Istanbulzemin`, yalnız deneme dosyaları için `E:\IZ-Pilot` kullan. Arşiv kökü olarak disk kökünü (`E:\`) seçme. Ayrıca `validate_archive_root_isolation` kuralı gereği `models`, `index`, `work` veya `exports` klasörlerini arşiv kökünün içine koyma.

`winver` ile Windows sürümünü kontrol et. Windows'ta Ollama için 22H2 veya üstünü esas al. [Ollama Windows kurulumu](https://docs.ollama.com/windows)

### 2. Temiz taşınabilir uygulama paketini aktarma ve Python kurulumu
Geliştirme bilgisayarından Yakup'taki `E:\Istanbulzemin\app` klasörüne **yalnız temiz kaynak ve yapılandırma dosyalarını** (~7,6 MB) kopyala:
- **Kopyalanacaklar:** `main.py`, `models/`, `services/`, `viewmodels/`, `views/`, `workers/`, `scripts/`, `tests/`, `requirements-lock.txt`, `requirements-docling.txt`, `embedding-profile.json`, `extraction-settings.json`, `Baslat.bat`.
- **Kesinlikle hariç tutulacaklar:** `.venv/` (~332 MB), `.git/` (~964 MB), kök dizindeki `istanbulzemin_archive.db*` (~856 MB) ve `istanbulzemin_archive.qdrant/` (~131 MB), `reports/` (~39 MB), `exports/` ve `work/` (~12,6 GB — içindeki eski `iz-test*` veritabanları/indeksleri).

Hedef bilgisayara Python `3.14` serisinin x64 sürümünü kur (yerelde `Python 3.14.7` ile doğrulandı). Ardından `app` içinde:

```powershell
Set-Location 'E:\Istanbulzemin\app'
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pip check
```

Beklenen çıktı: `No broken requirements found.`

> [!NOTE]
> Geliştirici ortamında `fastapi==0.165.0`, `uvicorn==0.54.0`, `qdrant-client==1.20.0`, `httpx==0.28.1`, `pydantic==2.14.3`, `pypdf==7.1.1`, `pymupdf==2.1`, `pymupdf4llm==2.1`, `openpyxl==3.1.5`, `python-docx==1.2.0`, `portalocker==4.4.2` doğrulandı (`requirements-lock.txt` içinde `fastapi==0.162.5` ve `pypdf==7.0.1` sabitleri bulunur; temiz kurulumda `pip check` ile tutarlılık mutlaka doğrulanmalıdır). Taranmış PDF'ler için OCR gerekiyorsa ayrı bir sanal ortamda `requirements-docling.txt` (`docling==2.150.0`, `pypdfium2==5.15.2`) kurulur ve yolu `extraction-settings.json` (`docling_python`) içine yazılır.

### 3. Taşınabilir Ollama ve model deposu
- Projenin kullandığı taşınabilir Ollama klasörünü (yardımcı DLL ve alt klasörleriyle, ~2,11 GB) geliştirme ortamındaki `work\phase3\ollama\` dizininden `E:\Istanbulzemin\app\work\phase3\ollama\` altına kopyala.
- Alternatif olarak mevcut yerel Ollama Windows servisi kullanılacaksa, çalışan servisin ortamında `OLLAMA_MODELS=E:\Istanbulzemin\models` kalıcı tanımlı olmalı ve servis hesabı bu dizine okuma yetkisine sahip olmalıdır.
- Modelleri `manifests` ve `blobs` alt klasörleriyle birlikte `E:\Istanbulzemin\models` altına kopyala:
  - Yalnız embedding doğrulaması için asgari olarak `embeddinggemma-2:270m` (~304 MB, `768` boyut, digest `c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd`) bulunmalıdır.
  - Yerel sohbet/analiz modelleri (`qwen3.5:4b`, `qwen3:4b`, `qwen3:4b-instruct`, `qwen3:8b`) ve `docling-cache` ile birlikte tam geliştirme deposu ~11,64 GB yer kaplar. Sadece model adına bakarak doğru ağırlığın yüklendiğini varsayma; digest eşleşmesini aşağıda doğrula.

### 4. Hedef klasörler ve izole pilot profili (`yakup-profil.json`)
Aynı PowerShell oturumunda hedef klasörleri ve örnek profili oluştur:

```powershell
New-Item -ItemType Directory -Force 'E:\Istanbulzemin\index','E:\Istanbulzemin\models','E:\IZ-Pilot' | Out-Null
$env:OLLAMA_MODELS = 'E:\Istanbulzemin\models'
$env:ISTANBULZEMIN_ARCHIVE_ROOTS = 'E:\IZ-Pilot'
$env:ISTANBULZEMIN_PROFILE_PATH = 'E:\Istanbulzemin\yakup-profil.json'
$env:ISTANBULZEMIN_EMBEDDING_PROFILE = 'yakup_pilot'
```

İlk kurulumda aşağıdaki komut `pilot_eg2` embedding modelini (`embeddinggemma-2:270m`), sorgu biçimini, `model_digest` ve `768` boyutunu koruyarak yeni profil oluşturur. Dosya zaten varsa üzerine yazmaz:

```powershell
@'
import json, os
from pathlib import Path
base = json.loads(Path("embedding-profile.json").read_text(encoding="utf-8-sig"))
p = dict(base["profiles"]["pilot_eg2"])
p.update(
    db_path="E:/Istanbulzemin/index/yakup-pilot.db",
    qdrant_path="E:/Istanbulzemin/index/yakup-pilot.qdrant",
    collection_name="yakup_pilot_eg2",
)
cfg = {"active_profile": "yakup_pilot", "profiles": {"yakup_pilot": p}}
with Path(os.environ["ISTANBULZEMIN_PROFILE_PATH"]).open("x", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2)
'@ | .\.venv\Scripts\python.exe -
```

### 5. Uygulamayı başlatma, model ve "Arşiv işlemleri" ekranını doğrulama
Uygulamayı proje kökünden başlat (otomatik dosya izleme varsayılan olarak etkindir; yalnız izlemesiz tanılama için `--no-watcher` kullanılır):

```powershell
.\.venv\Scripts\python.exe .\main.py --host 127.0.0.1 --port 8000 --no-browser
```

1. **Ollama ve servis sağlığı:** İkinci bir PowerShell penceresinde modeli ve canlı API durumunu doğrula:
   ```powershell
   (Invoke-RestMethod http://127.0.0.1:11434/api/tags).models | Select-Object name, digest
   Invoke-RestMethod http://127.0.0.1:8000/api/archive/operations | ConvertTo-Json -Depth 4
   ```
   `digest` değeri profildeki `c21dd30c...09bbbfd` ile eşleşmelidir.
2. **Arayüz doğrulaması:** Tarayıcıda `http://127.0.0.1:8000` adresini aç. Sol kenar çubuğunda **Çalışma araçları → Arşiv işlemleri** görünümünü seç:
   - Üst karttaki üç alt sistem kutusunu kontrol et: **Katalog / FTS5**, **Qdrant / Embedding Profili** (`Vektörler hazır` yalnız Qdrant açık + profil/model/boyut/digest mutabık + ölçülmemiş/kısmi/hatalı dosya yokken görünür) ve **Derin Analiz**.
   - **İzlenen Kaynaklar** tablosunda `E:\IZ-Pilot` kaynağının `Çevrimiçi` ve izleme kipinin `read_directory_changes` olduğunu doğrula.
3. **Otomatik belge alımı testi (Tara düğmesine basmadan):**
   - `E:\IZ-Pilot` klasörüne benzersiz bir ifade içeren küçük bir `.txt` veya metinli `.pdf` kaydet (ör. `TUZLA-PILOT-TEST`).
   - **Tüm kaynakları tara** düğmesine **basma**. Birkaç saniye içinde **Arşiv işlemleri** ekranında **Tek dosya güncellemesi** çalışmasını, dosya ilerlemesini (`1 / 1`), `vektör yazımı X/Y parça` sayacını ve ardından `Tamamlandı` durumunu gör.
   - Hata veya bekleme varsa **Dosya İşlem Kuyruğu ve Hata / Bekleme Nedenleri** tablosunda **Neden bekliyor?** açıklamasını ve **Tekrar dene** düğmesini kullan.
   - Sol menüde **Kaynak araştırma** alanına geçip benzersiz ifadeyi sor; yeni dosyanın kaynak alıntısıyla yanıtlandığını doğrula.
4. **OCR doğrulaması (isteğe bağlı):** Taranmış PDF'ler işlenecekse `requirements-docling.txt` ile ayrı OCR ortamını kurduktan sonra yalnız resim içeren tek sayfalık bir PDF bırak; metin ve sayfa numarası dönmeden OCR'yi hazır sayma.

### 6. UNC ağ kaynaklarını ekleme
Pilot doğrulaması geçtikten sonra UNC arşiv köklerini salt okunur biçimde `ISTANBULZEMIN_ARCHIVE_ROOTS` içine ekle (örnek: `'E:\IZ-Pilot;\\OFIS-02\Arsiv;\\OFIS-03\Arsiv'`) ve uygulamayı aynı profille yeniden başlat.
- UNC paylaşımlarda dosya bildirim mekanizması desteklenmediğinde sistem otomatik `polling` kipine geçer; **İzlenen Kaynaklar** tablosunda her kaynak için gerçek `max_detection_interval_sec` değeri gösterilir.
- Bir UNC paylaşımı geçici olarak çevrimdışı olursa mevcut indeks ve vektörler silinmez (`çevrimdışı` işaretlenir); paylaşım geri geldiğinde artımlı uzlaştırma ile kaçırılan dosyalar kuyruğa alınır.
- Üretim arşivi ekleneceğinde ayrı bir profil ve ayrı `db_path` / `qdrant_path` tanımla.

### 7. Oturum açılmadan çalışacak tek örnek Windows Zamanlanmış Görevi
PowerShell ortam değişkenleri pencere kapanınca kaybolur. Kalıcı işletim için ayarları tek bir başlatıcı betikte sakla ve Windows Görev Zamanlayıcı ile **tek örnek (`IgnoreNew`)** olarak çalıştır. Aynı anda eski `Baslat.bat` oturumunu açma; SQLite üzerinde ayrıca `<db>.ingest.worker.lock` kilit dosyası ikinci ağır işçiyi engeller.

1. **Kalıcı başlatıcı betik oluştur (`E:\Istanbulzemin\start-istanbulzemin.cmd`):**
   ```bat
   @echo off
   setlocal
   cd /d "E:\Istanbulzemin\app"
   set "OLLAMA_MODELS=E:\Istanbulzemin\models"
   set "ISTANBULZEMIN_PROFILE_PATH=E:\Istanbulzemin\yakup-profil.json"
   set "ISTANBULZEMIN_EMBEDDING_PROFILE=yakup_pilot"
   set "ISTANBULZEMIN_ARCHIVE_ROOTS=E:\IZ-Pilot"
   if not exist "E:\Istanbulzemin\logs" mkdir "E:\Istanbulzemin\logs"
   "E:\Istanbulzemin\app\.venv\Scripts\python.exe" main.py --host 127.0.0.1 --port 8000 --no-browser >> "E:\Istanbulzemin\logs\service.log" 2>&1
   ```
2. **Görevi kaydetme (oturum açılmadan, tek örnek):**
   *(Not: UNC ağ paylaşımlarına erişecekse görev kullanıcısı yerel/alan hesabı ve `-LogonType Password` ile kaydedilmelidir; `SYSTEM` hesabı ağ paylaşımlarına erişemez.)*
   ```powershell
   $taskName = 'Istanbulzemin-Asistan'
   $action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c "E:\Istanbulzemin\start-istanbulzemin.cmd"' -WorkingDirectory 'E:\Istanbulzemin\app'
   $trigger = New-ScheduledTaskTrigger -AtStartup
   $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
   $cred = Get-Credential -UserName "$env:COMPUTERNAME\halit" -Message 'Gorev hesabinin parolasini girin (oturum acilmadan calisma ve UNC erisimi icin)'
   Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Highest -Force
   ```
3. **Başlatma, durum ve hizmet hesabı erişim doğrulaması:**
   ```powershell
   Start-ScheduledTask -TaskName 'Istanbulzemin-Asistan'
   Get-ScheduledTask -TaskName 'Istanbulzemin-Asistan' | Select-Object TaskName, State
   Get-ScheduledTaskInfo -TaskName 'Istanbulzemin-Asistan'
   Invoke-RestMethod http://127.0.0.1:8000/api/archive/operations | Select-Object -ExpandProperty sources
   ```
   Aynı Windows kullanıcısının UNC paylaşıma ve `E:\Istanbulzemin\models` dizinine gerçekten erişebildiğini görev hesabı oturumunda veya çalışan görev altındaki `/api/archive/operations` yanıtında her kaynağın `status = online` ve Ollama bağlantısının `ready` görünmesiyle doğrula.
4. **Durdurma ve geri alma (kaldırma):**
   ```powershell
   Stop-ScheduledTask -TaskName 'Istanbulzemin-Asistan'
   Disable-ScheduledTask -TaskName 'Istanbulzemin-Asistan'
   # Tamamen kaldirmak icin:
   Unregister-ScheduledTask -TaskName 'Istanbulzemin-Asistan' -Confirm:$false
   ```

### Doğrulanmış kapsam ve Yakup PC'de yerinde yapılacaklar
- **Geliştirme bilgisayarında doğrudan doğrulananlar:** Temiz kopya kapsamı (~7,6 MB kaynak, ~2,11 GB taşınabilir Ollama), `venv` + `pip check`, `yakup-profil.json` üretimi, `New-ScheduledTaskAction`/`Trigger`/`SettingsSet (-MultipleInstances IgnoreNew)` nesne oluşturma ve geçici canlı arşivde **Arşiv işlemleri** + otomatik dosya izleme (`0,261 sn` algılama, `1,348 sn` tam vektörleme, `191–195 MB` tepe RAM).
- **Yakup PC'de yerinde doğrulanacaklar:** Yakup makinesine bu aşamada uzaktan bağlanılmadı. Gerçek disk harfi, boş alan, Windows derlemesi, hizmet hesabıyla canlı SMB/UNC erişimi, `OLLAMA_MODELS` paylaşım izinleri, Zamanlanmış Görevin `Register-ScheduledTask`/`Start-ScheduledTask` çalıştırması, OCR (`requirements-docling.txt`) ve 3 GB pilot sonrası aşamalı arşiv alımı Yakup kurulum aşamasında yerinde doğrulanacaktır.

