# 003 · Uygulama ve Test Raporu

## Özet
`koordinasyon/003-GOREV.md` kapsamındaki tüm yerel yapay zeka modelleri (`work\phase3\ollama-models` ve `work\docling-cache`) proje dizininden **`D:\SourceFiles\models`** altına eksiksiz taşındı, eski model klasörleri temizlendi, yerel Ollama servisi `OLLAMA_MODELS=D:\SourceFiles\models` ile yeniden başlatıldı ve tüm başlatıcı/servis kodları yeni dizini kullanacak şekilde güncellendi.

---

## Fiziksel Taşıma ve Servis İşlemleri

1. **Çalışan Kilitli Süreçlerin Durdurulması:**
   - Taşıma öncesinde model dosyalarını kilitleyen `ollama.exe` ve `llama-server.exe` süreçleri güvenli biçimde durduruldu.
   - Çalıştırıcı motor `work\phase3\ollama\ollama.exe` proje içinde korundu.

2. **Model Dosyalarının Taşınması ve Bütünlük Doğrulaması (`robocopy`):**
   - **Ollama Modelleri (`work\phase3\ollama-models` -> `D:\SourceFiles\models`):**
     - `blobs`, `manifests`, `manifests-v2` ve `metadata` klasörleri eksiksiz kopyalandı.
     - Doğrulama: Kaynak `51` dosya (`14.470.009.969` bayt / `~13.48 GiB`) = Hedef `51` dosya (`14.470.009.969` bayt), `0` hata.
   - **Docling / HuggingFace Önbelleği (`work\docling-cache` -> `D:\SourceFiles\models\docling-cache`):**
     - `huggingface` alt dizini eksiksiz kopyalandı.
     - Doğrulama: Kaynak `22` dosya (`530.003.301` bayt / `~505.45 MiB`) = Hedef `22` dosya (`530.003.301` bayt), `0` hata.
   - Bütünlük doğrulaması sonrasında eski `work\phase3\ollama-models` ve `work\docling-cache` dizinleri silindi (`Test-Path` ile ikisinin de `False` olduğu doğrulandı).

3. **Canlı Ollama Servisinin Yeniden Başlatılması:**
   - Yerel Ollama (`work\phase3\ollama\ollama.exe serve`) `OLLAMA_MODELS=D:\SourceFiles\models` ortam değişkeniyle yeniden başlatıldı ve `http://127.0.0.1:11434/api/tags` + `POST /api/embeddings` (`embeddinggemma-2:270m` -> 768 boyut) üzerinden yeni dizinden canlı çalıştığı doğrulandı.

---

## Değiştirilen Dosyalar ve Yapılan Değişiklikler

1. **`models/settings_model.py`**
   - `DEFAULT_MODELS_DIR = Path(r"D:\SourceFiles\models")`, `LEGACY_OLLAMA_MODELS_DIR`, `LEGACY_DOCLING_CACHE_DIR` tanımlandı.
   - `resolve_ollama_models_dir() -> Path`: Önce `OLLAMA_MODELS` ardından `ISTANBULZEMIN_MODELS_DIR` ortam değişkenlerini kontrol eder; yoksa `DEFAULT_MODELS_DIR` mevcutsa onu, değilse geriye uyumlu fallback olarak `LEGACY_OLLAMA_MODELS_DIR`'i, hiçbiri yoksa yine `DEFAULT_MODELS_DIR`'i döndürür.
   - `resolve_docling_cache_dir() -> Path`: Önce `ISTANBULZEMIN_DOCLING_CACHE_DIR` ortam değişkenini kontrol eder; özel env verilmemiş ve `DEFAULT_MODELS_DIR` yokken eski `work\docling-cache` varsa ona düşer; aksi durumda `resolve_ollama_models_dir() / "docling-cache"` (`D:\SourceFiles\models\docling-cache`) döndürür.

2. **`main.py`**
   - `_ensure_local_ollama()` içinde `models_dir = phase3_dir / "ollama-models"` yerine `resolve_ollama_models_dir()` (`D:\SourceFiles\models`) kullanıldı.

3. **`antigravity.bat`**
   - `if "%OLLAMA_MODELS%"=="" set "OLLAMA_MODELS=D:\SourceFiles\models"` olarak güncellendi.

4. **`scripts/start_local_ollama.ps1`**
   - `if (-not $env:OLLAMA_MODELS) { $env:OLLAMA_MODELS = 'D:\SourceFiles\models' }` olarak güncellendi.

5. **`scripts/run_ws2_ws3_acceptance.py`**
   - `resolve_ollama_models_dir` içe aktarıldı; `ensure_local_ollama()` içinde `"OLLAMA_MODELS": os.environ.get("OLLAMA_MODELS") or str(resolve_ollama_models_dir())` olarak güncellendi.

6. **`services/docling_adapter.py`**
   - `convert()` içinde `cache = project / 'work' / 'docling-cache'` yerine `cache = resolve_docling_cache_dir()` (`D:\SourceFiles\models\docling-cache`) kullanıldı (`HF_HOME` ve `TORCH_HOME` buraya yönlendirildi).

7. **`tests/test_models_dir_resolution.py` (Yeni Test Dosyası)**
   - `resolve_ollama_models_dir()` / `resolve_docling_cache_dir()` varsayılan, ortam değişkeni önceliği ve fallback davranışları,
   - `main._ensure_local_ollama()` ile `OLLAMA_MODELS` aktarımı,
   - `DoclingAdapter.convert()` ile `HF_HOME` / `TORCH_HOME` ortam değişkenlerinin `docling-cache` yoluna yönlendirilmesi,
   - `antigravity.bat`, `scripts/start_local_ollama.ps1` ve `scripts/run_ws2_ws3_acceptance.py` yol tanımları test edildi.

---

## Kabul Ölçütleri Doğrulaması
- **Ölçüt 1 (Fiziksel Taşıma ve Eski Klasörlerin Temizliği):** `D:\SourceFiles\models` (`blobs`, `manifests`, `manifests-v2`, `metadata`, 51 dosya / ~13.48 GB) ve `D:\SourceFiles\models\docling-cache\huggingface` (22 dosya / ~505 MB) doğrulandı; `work\phase3\ollama-models` ve `work\docling-cache` kaldırıldı, `work\phase3\ollama\ollama.exe` korundu.
- **Ölçüt 2 (Canlı Ollama Servisinin Yeni Dizinden Çalışması):** `http://127.0.0.1:11434/api/tags` çıktısında 6 modelin tamamı (`embeddinggemma-2:270m`, `qwen3.5:4b`, `qwen3:4b-instruct`, `qwen3:4b`, `embeddinggemma:latest`, `qwen3:8b`) doğrulandı ve `embeddinggemma-2:270m` ile canlı 768 boyutlu gömme (embedding) üretimi test edildi.
- **Ölçüt 3 (Kod ve Başlatıcı Uyumluluğu):** İstenen 6 kaynak/başlatıcı dosyasının tamamı `D:\SourceFiles\models` (ve `D:\SourceFiles\models\docling-cache`) yapısına geçirildi.
- **Ölçüt 4 (Birim Testleri):** Yeni model yolu testleri (`4 passed`) ve ilgili çekirdek/entegrasyon testleri geçti.

---

## Çalıştırılan Komutlar ve Gözlemlenen Çıktılar

1. Canlı Ollama model listesi ve gömme testi:
   ```powershell
   Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" | Select-Object -ExpandProperty models | Select-Object name,size | Format-Table -AutoSize
   ```
   - Çıktı: 6 model (`embeddinggemma-2:270m` `303957438`, `qwen3.5:4b` `3324173934`, `qwen3:4b-instruct` `2497293803`, `qwen3:4b` `2497293931`, `embeddinggemma:latest` `621875917`, `qwen3:8b` `5225388164`).
   - Canlı `/api/embeddings` (`embeddinggemma-2:270m`): `embedding_len=768`.

2. Yeni model dizini birim testleri:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_models_dir_resolution.py -q
   ```
   - Sonuç: `4 passed, 1 warning in 15.20s` (çıkış kodu `0`).

3. İlgili kurulum, çıkarım ve çekirdek test paketi (8 dosya):
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_models_dir_resolution.py tests/test_extraction.py tests/test_phase3_completion.py tests/test_stage4_install_and_web.py tests/test_faz9_dashboard.py tests/test_assistant_stream_pdf.py tests/test_session_continuity.py tests/test_official_documents_and_cards.py -q
   ```
   - Sonuç: `74 passed, 1 failed, 3 warnings in 81.44s`.
   - Başarısız olan tek test: `tests/test_stage4_install_and_web.py::test_b06_dependency_manifests_and_ast_imports` (`AssertionError: Üretim modülünde tanımlanmamış 3. parti import: fitz`) — bu hata `003` görevi öncesinden kalan mevcut kodda `import pymupdf` yerine `import fitz` kullanımından kaynaklanmaktadır.

---

## Açık Kalan Noktalar
- `work\phase3\ollama.pid` yeni çalışan Ollama PID'i (`69868`) ile güncellendi. Ancak önceden başlatılmış olan web uygulamasının (`main.py`) konsol çıktısı/süreç ortamında eski değişken kalıntısı olmaması için kullanıcı isterse web arayüzünü yeniden başlatabilir (HTTP üzerinden `127.0.0.1:11434` ile haberleştiği için çalışan yeni Ollama servisinden doğrudan yararlanır).
- Tüm `tests/` klasörünün tamamı tek seferde çalıştırılmadı; `003` kapsamında model yolu, çıkarım, Faz 3, web kurulum ve çekirdek test dosyaları (8 dosya) koşuldu ve yeni model yolu testleri dahil `74` test geçti (`test_b06_dependency_manifests_and_ast_imports` mevcut `fitz` importu nedeniyle önceden de kırık durumdadır).

---

## Şef’e İletilecek Mesaj
> `koordinasyon/003-GOREV.md` ve `koordinasyon/003-RAPOR.md` hazır. Değişiklikleri kod, `D:\SourceFiles\models` dosya yerleşimi ve test çıktılarıyla karşılaştır, kabul ölçütlerini kontrol et ve kararını `koordinasyon/003-INCELEME.md` dosyasına kaydet. Düzeltme gerekiyorsa Antigravity’ye ileteceğim mesajı yaz.
