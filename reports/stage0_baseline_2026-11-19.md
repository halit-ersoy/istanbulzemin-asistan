# İş Paketi 0 (Aşama 0) — Başlangıç Durumu ve Güvenli Hazırlık Raporu

**Tarih:** 2026-11-19  
**Proje:** `C:\Users\halit\IdeaProjects\istanbulzemin-asistan`  
**Python / Sanal Ortam:** Python `3.14.7` (`.venv`)

> Bu rapor [SISTEM-INCELEME-VE-IYILESTIRME-PLANI-2026-11-19.md](../SISTEM-INCELEME-VE-IYILESTIRME-PLANI-2026-11-19.md) içindeki **İş Paketi 0** kapsamındaki tespitleri, izolasyon önlemlerini ve başlangıç test sonucunu gizli anahtar içermeden kayıt altına alır.

---

## 1. Çalışan Süreç ve Ortam Tespiti

- **Aktif Arka Plan Süreçleri:** İnceleme anında çalışan `python.exe` (web sunucu / worker) veya `ollama.exe` süreci tespit edilmedi.
- **Web ve CLI Giriş Noktaları:**
  - Web Sunucusu ([main.py](../main.py), [Baslat.bat](../Baslat.bat)): `C:\Users\halit\IdeaProjects\istanbulzemin-asistan\istanbulzemin_archive.db`
  - Hafta Sonu İşçisi ([Derin-Analiz.bat](../Derin-Analiz.bat)): Aynı varsayılan katalog (`main_vm.jobs_vm.start_worker_cycle`)
  - CLI ([views/cli_view.py](../views/cli_view.py)): `--db` verilmezse `istanbulzemin_archive.db`
- **Arşiv Kökleri ([archive-roots.json](../archive-roots.json)):**
  1. `C:\Users\halit\IdeaProjects\istanbulzemin-asistan\data` — **21 dosya**, **0,64 MB** (Faz 0 sentetik test arşivi)
  2. `C:\Users\halit\OneDrive\Masaüstü\iz` — **2.807 dosya**, **2.973,66 MB** (~2,90 GB gerçek pilot arşivi)
- **Model Yapılandırması (Gizli anahtarlar hariç):**
  - Yerel Ollama çalışma zamanı: `work\phase3\ollama\ollama.exe` (`http://127.0.0.1:11434`, model klasörü: `work\phase3\ollama-models`)
  - Yüklü yerel modeller: `qwen3:8b`, `qwen3:4b`, `qwen3:4b-instruct`, `qwen3.5:4b`, `embeddinggemma:latest`
  - Bulut yapılandırması: `gemini_backend=auto` (REST varsayılanı `gemini-2.5-flash`, Antigravity CLI varsayılanı `gemini-3.8-flash-low`)
  - PDF çıkarma ayarı ([extraction-settings.json](../extraction-settings.json)): `pdf_backend=auto`, `docling_python=work/phase012/docling-env/Scripts/python.exe`

---

## 2. Katalog Karşılaştırması (Ana Katalog vs. 3 GB Pilot)

Salt okunur (`mode=ro`) inceleme ile projede **iki ayrı SQLite + Qdrant kataloğu** bulunduğu doğrulanmıştır:

| Özellik | Varsayılan Ana Katalog | Ayrı 3 GB Pilot Kataloğu |
|---|---|---|
| SQLite Yolu | `C:\Users\halit\IdeaProjects\istanbulzemin-asistan\istanbulzemin_archive.db` | `C:\Users\halit\IdeaProjects\istanbulzemin-asistan\work\iz-test.db` |
| SQLite Boyutu | **856,27 MB** | **3.198,52 MB** |
| Qdrant Yolu / Boyutu | `istanbulzemin_archive.qdrant` (**131,29 MB**) | `work\iz-test.qdrant` (**1.249,74 MB**) |
| `documents` / `document_versions` | 243 / 727 | **2.807 / 2.807** (`Masaüstü\iz` ile birebir) |
| `chunks` | 63.313 | 123.616 |
| `processing_jobs` | 19.885 (`6.492 completed`, `6.627 pending`, `6.766 skipped`) | **34.453** (`34.453 pending`) |
| `document_profiles` | 611 (`419 draft`, `192 legacy_unverified`) | 1.753 (`1.753 draft`) |
| `section_profiles` | 19.274 (`12.974 draft`, `6.300 legacy_unverified`) | 32.700 (`32.700 draft`) |
| `analysis_runs` | 0 | 0 |

**Sonuç:** `Masaüstü\iz` 3 GB deneme seti `work\iz-test.db` üzerinde taranmış durumdadır; varsayılan `istanbulzemin_archive.db` ile aynı katalog değildir. Geliştirme testleri bunların ikisinden de ayrı geçici `tmp_path` dizinlerinde yürütülmektedir.

---

## 3. Git / GitHub Başlangıç Durumu ve İzolasyon

- **Uzak Depo:** `origin` → `https://github.com/halit-ersoy/istanbulzemin-asistan.git`
- **Koruma (`.gitignore`):** Büyük ikili/çalışma zamanı verileri (`.venv/`, `work/`, `*.db*`, `*.sqlite*`, `istanbulzemin_archive.qdrant/`, `exports/`, `py_runs/`, `.idea/`, `__pycache__/`, `.env*`) sürüm kontrolü dışında bırakıldı.
- **Sürüm Tabanı ve Çalışma Dalı:**
  - Başlangıç anlık görüntüsü `main` dalında sabitlendi ve `baseline-stage0-2026-11-19` etiketiyle işaretlendi.
  - Aşama 1–7 geliştirmeleri için ayrı çalışma dalı (`fix/iyilestirme-plani`) açıldı.
- **Test İzolasyonu:** [tests/conftest.py](../tests/conftest.py) oturum boyunca yerel Ollama ve bulut Gemini çağrılarını devre dışı bırakır; [tests/stage0_fixtures.py](../tests/stage0_fixtures.py) ise geçici dizinde sentetik kısa/uzun belge, geçerli PDF, formüllü `.xlsx` ve hatalı Python çıktısı fikstürleri üretir.

---

## 4. Başlangıç Test Koşusu (Aşama 0 Doğrulaması)

- **Komut:** `.\.venv\Scripts\python.exe -m pytest -q`
- **Sonuç:** **252 passed**, **1 warning** (`85.66s`) — mevcut 251 test + yeni eklenen [tests/test_stage0_baseline.py](../tests/test_stage0_baseline.py).
- **Uyarı:** `starlette.testclient` için `httpx` deprecation uyarısı (Aşama 4 bağımlılık incelemesinde değerlendirilecek).
