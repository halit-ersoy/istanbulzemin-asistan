# Ana Sistem (400 GB + EmbeddingGemma 2 + Qdrant) ve GitHub `-live-` Otomatik Güncelleme Rehberi

Bu rehber, 400 GB kurumsal arşivi `embeddinggemma-2:270m` ve gömülü **Qdrant** ile indeksleyecek ana bilgisayarın kurulumunu ve yalnızca commit mesajında `-live-` geçen GitHub sürümlerini güvenli biçimde otomatik alan güncelleme sistemini açıklar.

## 1. Kurulan Bileşenler

| Bileşen | Görevi | Dosya |
|---|---|---|
| GitHub `-live-` Güncelleyici | Uzak dalı (`origin/<branch>`) periyodik denetler; yalnızca mesajında `-live-` geçen en son commit'e geçer, sıradan geliştirme commit'lerini yok sayar. Hata/sağlık kontrolü başarısızlığında otomatik rollback yapar. | [github_live_updater.py](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/scripts/github_live_updater.py) |
| Güncelleyici PowerShell Sarmalayıcısı | UTF-8 ortamını, dış log/durum/kilit dosyalarını (`<InstanceRoot>\logs\live-state.json`) ve tek örnek kilidini yönetir. | [run_live_updater.ps1](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/scripts/run_live_updater.ps1) |
| Ana Sistem Kurulum Betiği | `.venv`, `requirements-lock.txt`, `main-profile.json` (`embeddinggemma-2:270m`, 768 boyut, digest doğrulamalı), izolasyon denetimi ve Zamanlanmış Görevleri kurar. | [install_main_system.ps1](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/scripts/install_main_system.ps1) |
| Güvenli Sunucu Kapatma | Önce `POST /api/system/graceful-stop` ile aktif dosya alımını/derin analizi temizce boşaltır; SQLite WAL ve Qdrant kapanışını bekler. | [web_view.py](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/web_view.py), [Stop-Server.ps1](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/Stop-Server.ps1) |

---

## 2. Ana Sistem Önkoşulları ve Disk Düzeni

1. **Yazılımlar:**
   - **Windows 10 22H2+ / Windows 11 x64**
   - **Git for Windows** (`git --version`)
   - **Python 3.14 x64** (`py -3.14 --version`)
   - **Ollama** (sistem servisi veya `app\work\phase3\ollama\ollama.exe`)
2. **Disk Yerleşimi (Önemli İzolasyon Kuralı):**
   - 400 GB özgün arşiv klasörü olduğu yerde salt okunur taranır (ör. `D:\Arsiv400GB`). **Disk kökünü (`D:\` veya `E:\`) seçmeyin**; ayrı bir klasör seçin.
   - Uygulama, modeller, SQLite kataloğu, Qdrant indeksi, `work`, `exports` ve `logs` klasörlerini **arşiv kökünün dışındaki** hızlı/geniş bir diske koyun (ör. `E:\Istanbulzemin`):
     - `E:\Istanbulzemin\app` → Git deposu (`istanbulzemin-asistan`)
     - `E:\Istanbulzemin\index` → `main-archive.db` + `main-archive.qdrant`
     - `E:\Istanbulzemin\config` → `main-profile.json`
     - `E:\Istanbulzemin\models` → `OLLAMA_MODELS`
     - `E:\Istanbulzemin\logs` → `service.log`, `live-updater.log`, `live-state.json`
     - `E:\Istanbulzemin\work`, `E:\Istanbulzemin\exports`

---

## 3. Geliştirme Bilgisayarından İlk `-live-` Sürümünü GitHub'a Gönderme

Ana sistemin bu yeni kurulum ve `-live-` güncelleyici kodlarını alabilmesi için geliştirme bilgisayarından güncel durumu GitHub'a gönderin:

```powershell
git status
# Takip ettiğiniz üretim dalı hangisiyse (örn. main veya fix/iyilestirme-plani):
git add .
git commit -m "feat: ana sistem 400gb embeddinggemma2 ve github live guncelleyici -live-"
git push origin HEAD
```

> [!TIP]
> Bundan sonraki tüm geliştirmelerde:
> - **Ana makinenin güncellemesini istemediğiniz** ara commit'lerde `-live-` **yazmayın** (`git commit -m "wip: test"`). Ana makine bu commit'leri görse bile yok sayar ve çalışan indekslemeyi durdurmaz.
> - **Ana makinenin otomatik almasını istediğiniz** sürümlerde commit mesajının herhangi bir yerine `-live-` ekleyin (`git commit -m "fix: hiz iyilestirmesi -live-"`).

---

## 4. Ana Sisteme Kurulum Adımları

### Adım 1: Depoyu Ana Makineye Klonlama
Depo özel (private) ise ana makinede `git` kimlik bilgisini bir kez kaydedin (Windows Credential Manager veya salt-okunur Deploy Key / PAT ile etkileşimsiz `git fetch` çalışmalıdır; güncelleyici şifre soramaz).

```powershell
New-Item -ItemType Directory -Force 'E:\Istanbulzemin' | Out-Null
# Örnek: main veya fix/iyilestirme-plani dalını klonlayın
git clone --branch main https://github.com/halit-ersoy/istanbulzemin-asistan.git E:\Istanbulzemin\app
```

Kimlik bilgisini doğrulamak için ana makinede şunu deneyin (parola sormadan `0` dönmeli):
```powershell
git -C E:\Istanbulzemin\app fetch origin main
```

### Adım 2: Modelleri Hazırlama (`embeddinggemma-2:270m` ve `qwen3.5:4b`)
Seçenek A — **İnternetten Ollama ile indirme:**
```powershell
$env:OLLAMA_MODELS = 'E:\Istanbulzemin\models'
ollama pull embeddinggemma-2:270m
ollama pull qwen3.5:4b
```

Seçenek B — **Geliştirme makinesinden kopyalama:**
`D:\SourceFiles\models` (`manifests` ve `blobs` klasörleriyle) içeriğini `E:\Istanbulzemin\models` altına kopyalayın. Taşınabilir Ollama kullanacaksanız geliştirme makinesindeki `work\phase3\ollama\` klasörünü `E:\Istanbulzemin\app\work\phase3\ollama\` altına koyun.

Model digest doğrulaması (`embeddinggemma-2:270m` için beklenen digest `c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd`):
```powershell
(Invoke-RestMethod http://127.0.0.1:11434/api/tags).models | Select-Object name, digest
```

*(İsteğe bağlı — taranmış PDF'ler için Docling OCR gerekiyorsa `requirements-docling.txt` ile ayrı bir ortam kurup yolunu `E:\Istanbulzemin\app\extraction-settings.json` içine yazın.)*

### Adım 3: Ana Sistem Kurulum Betiğini Çalıştırma
PowerShell'i **Yönetici olarak** açıp aşağıdaki komutu kendi arşiv yolunuza göre uyarlayarak çalıştırın (`-RegisterTasks` iki Windows Zamanlanmış Görevi de kaydeder; UNC ağ paylaşımları varsa birden fazla yolu `;` ile ayırın):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File E:\Istanbulzemin\app\scripts\install_main_system.ps1 `
  -ArchiveRoots "D:\Arsiv400GB" `
  -InstanceRoot "E:\Istanbulzemin" `
  -ModelsDir "E:\Istanbulzemin\models" `
  -Branch "main" `
  -PollSeconds 60 `
  -RegisterTasks
```

Bu komut şunları otomatik yapar:
1. `.venv` oluşturur, `requirements-lock.txt` kurar ve `pip check` doğrular.
2. `D:\Arsiv400GB` ile indeks/model/work/exports yollarının çakışmadığını doğrular.
3. `E:\Istanbulzemin\config\main-profile.json` dosyasını üretir (`embeddinggemma-2:270m`, `expected_dim: 768`, `collection_name: istanbulzemin_main_eg2`, `db_path: E:/Istanbulzemin/index/main-archive.db`, `qdrant_path: E:/Istanbulzemin/index/main-archive.qdrant`).
4. `E:\Istanbulzemin\start-istanbulzemin.cmd` ve `E:\Istanbulzemin\start-live-updater.cmd` dosyalarını oluşturur.
5. `Istanbulzemin-Asistan` ve `Istanbulzemin-LiveUpdater` Windows Zamanlanmış Görevlerini tek örnek (`IgnoreNew`) olarak kaydeder.

### Adım 4: Başlatma ve 400 GB Vektörlemeyi Doğrulama
```powershell
Start-ScheduledTask -TaskName 'Istanbulzemin-Asistan'
Start-ScheduledTask -TaskName 'Istanbulzemin-LiveUpdater'
```

1. **API ve Model Sağlığı:**
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/api/status | Select-Object profile_name, embedding_model, vector_backend, ollama_online
   Invoke-RestMethod http://127.0.0.1:8000/api/archive/operations | Select-Object -ExpandProperty subsystems
   ```
2. **Web Paneli:** Tarayıcıdan `http://127.0.0.1:8000` adresini açın → **Çalışma araçları → Arşiv işlemleri** ekranından:
   - `Qdrant / Embedding Profili` kutusunda `embeddinggemma-2:270m` (768d) görüldüğünü doğrulayın.
   - `İzlenen Kaynaklar` tablosunda 400 GB arşiv kaynağının `Çevrimiçi` olduğunu görüp **Tüm kaynakları tara** ile 400 GB alım/vektörleme sürecini başlatın.

---

## 5. GitHub `-live-` Güncelleme İşleyişi ve İzleme Komutları

`Istanbulzemin-LiveUpdater` her `60` saniyede bir:
1. `git fetch origin <branch> --prune` çalıştırır.
2. Mesajında `-live-` geçen en güncel commit'i arar (`-live-` içermeyen commit'leri atlar).
3. Yeni bir `-live-` commit varsa:
   - `POST http://127.0.0.1:8000/api/system/graceful-stop` ile aktif dosya yazımını ve derin analizi kilit bozmadan durdurur (`<db>.ingest.worker.lock` temiz kapanır).
   - İlgili `-live-` commit'e geçer (SQLite/Qdrant/model/`.venv`/dış config dosyalarına dokunmaz).
   - `requirements-lock.txt` değiştiyse `pip install` + `pip check` çalıştırır.
   - `compileall` + modül duman testi yapar.
   - `Istanbulzemin-Asistan` görevini başlatıp `/api/status` yanıtını bekler.
   - Herhangi bir adımda hata olursa otomatik önceki commit'e döner (**rollback**), sistemi ayağa kaldırır ve hatalı SHA'yı tekrar denememek için işaretler.

**Faydalı İzleme ve Bakım Komutları:**
```powershell
# Güncelleyici durumunu görme
Get-Content E:\Istanbulzemin\logs\live-state.json

# Canlı güncelleyici logu izleme
Get-Content E:\Istanbulzemin\logs\live-updater.log -Tail 40 -Wait

# Ana uygulama logu izleme
Get-Content E:\Istanbulzemin\logs\service.log -Tail 40 -Wait

# Kuru test (dosya veya süreç değiştirmeden GitHub'ı kontrol eder)
powershell -NoProfile -ExecutionPolicy Bypass -File E:\Istanbulzemin\app\scripts\run_live_updater.ps1 -RepoDir E:\Istanbulzemin\app -InstanceRoot E:\Istanbulzemin -Branch main -DryRun

# Güvenli elle durdurma (SQLite / Qdrant kilidini bekleyerek kapatır)
powershell -NoProfile -ExecutionPolicy Bypass -File E:\Istanbulzemin\app\Stop-Server.ps1
```
