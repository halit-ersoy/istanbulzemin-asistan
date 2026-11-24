# 003 · Tüm yerel yapay zeka modellerinin `D:\SourceFiles\models` dizinine taşınması ve kodun bu dizini kullanacak şekilde güncellenmesi

## İstenen sonuç

Projede yerel olarak tutulan tüm yapay zeka modellerinin proje klasöründen (`work\phase3\ollama-models` ve `work\docling-cache`) çıkarılarak **`D:\SourceFiles\models`** dizinine eksiksiz taşınması, çalışan yerel Ollama servisinin yeni model diziniyle yeniden başlatılması ve koddaki tüm model yolu referanslarının `D:\SourceFiles\models` dizinini kullanacak şekilde güncellenmesi gerekmektedir:

1. **Modellerin `D:\SourceFiles\models` Dizinine Taşınması:**
   - **Ollama Modelleri (~13.48 GB):**
     - Şu anda `C:\Users\halit\IdeaProjects\istanbulzemin-asistan\work\phase3\ollama-models` altında bulunan tüm içerik (`blobs`, `manifests`, `manifests-v2`, `metadata` — yani `qwen3:8b`, `qwen3.5:4b`, `qwen3:4b`, `qwen3:4b-instruct`, `embeddinggemma:latest`, `embeddinggemma-2:270m` modelleri) **`D:\SourceFiles\models`** altına (`D:\SourceFiles\models\blobs`, `D:\SourceFiles\models\manifests`, `D:\SourceFiles\models\manifests-v2`, `D:\SourceFiles\models\metadata` olacak şekilde) taşınmalıdır.
     - Taşıma öncesinde dosyaları kilitleyen çalışan `ollama.exe` ve `llama-server.exe` süreçleri güvenli şekilde durdurulmalı, taşıma tamamlandıktan ve dosya bütünlüğü doğrulandıktan sonra eski `work\phase3\ollama-models` klasörü temizlenmeli ve Ollama servisi `OLLAMA_MODELS=D:\SourceFiles\models` ortam değişkeniyle yeniden başlatılmalıdır.
     - Not: `work\phase3\ollama\ollama.exe` çalışma motoru (binary) yerinde kalmalı, yalnızca model ağırlıkları/manifestleri ve model önbellekleri `D:\SourceFiles\models` dizinine taşınmalıdır.
   - **Docling / HuggingFace / Torch Yerel Model Önbelleği (~505 MB):**
     - Şu anda `C:\Users\halit\IdeaProjects\istanbulzemin-asistan\work\docling-cache` altında bulunan yerel OCR / tablo / layout modelleri (`huggingface` ve varsa `torch` alt klasörleri) **`D:\SourceFiles\models\docling-cache`** altına taşınmalı ve eski `work\docling-cache` klasörü temizlenmelidir.

2. **Kodun Yeni Model Dizinini (`D:\SourceFiles\models`) Kullanacak Şekilde Düzenlenmesi:**
   - Ortak bir varsayılan sabit/yardımcı fonksiyon (`DEFAULT_MODELS_DIR = Path(r"D:\SourceFiles\models")` veya `models/settings_model.py` içinde merkezi bir çözümleyici: `resolve_models_dir()` / `resolve_docling_cache_dir()`) tanımlanmalı ve ortam değişkeni (`OLLAMA_MODELS` veya `ISTANBULZEMIN_MODELS_DIR`) verilmediğinde varsayılan olarak **`D:\SourceFiles\models`** (eğer `D:\SourceFiles\models` mevcut değilse geri dönüş/fallback olarak `PROJECT_ROOT / "work" / "phase3" / "ollama-models"`) kullanılmalıdır.
   - Tüm başlatıcılar ve servisler bu yeni yolu kullanmalıdır:
     - `main.py` (`_ensure_local_ollama`)
     - `antigravity.bat` (`OLLAMA_MODELS`)
     - `scripts/start_local_ollama.ps1` (`$env:OLLAMA_MODELS`)
     - `scripts/run_ws2_ws3_acceptance.py` (`ensure_local_ollama`)
     - `services/docling_adapter.py` (`HF_HOME` ve `TORCH_HOME` için `D:\SourceFiles\models\docling-cache`)

## Kapsam ve etkilenen dosyalar

- `models/settings_model.py`
  - `DEFAULT_MODELS_DIR = Path(r"D:\SourceFiles\models")` tanımlanmalı.
  - `resolve_ollama_models_dir() -> Path`: Önce `os.getenv("OLLAMA_MODELS")` veya `os.getenv("ISTANBULZEMIN_MODELS_DIR")` kontrol etmeli; yoksa `D:\SourceFiles\models` dizinini döndürmeli.
  - `resolve_docling_cache_dir() -> Path`: Önce `os.getenv("ISTANBULZEMIN_DOCLING_CACHE_DIR")` kontrol etmeli; yoksa `resolve_ollama_models_dir() / "docling-cache"` (`D:\SourceFiles\models\docling-cache`) döndürmeli.
- `main.py`
  - `_ensure_local_ollama()` içinde `models_dir = phase3_dir / "ollama-models"` yerine `resolve_ollama_models_dir()` (varsayılan `D:\SourceFiles\models`) kullanılmalı.
- `antigravity.bat`
  - `if "%OLLAMA_MODELS%"=="" set "OLLAMA_MODELS=D:\SourceFiles\models"` olarak güncellenmeli.
- `scripts/start_local_ollama.ps1`
  - `$env:OLLAMA_MODELS` tanımlanmamışsa varsayılan olarak `'D:\SourceFiles\models'` atamalı (`if (-not $env:OLLAMA_MODELS) { $env:OLLAMA_MODELS = 'D:\SourceFiles\models' }`).
- `scripts/run_ws2_ws3_acceptance.py`
  - `ensure_local_ollama()` içinde `"OLLAMA_MODELS"` değeri `os.environ.get("OLLAMA_MODELS") or str(resolve_ollama_models_dir())` (`D:\SourceFiles\models`) olmalı.
- `services/docling_adapter.py`
  - `cache = project / 'work' / 'docling-cache'` yerine `resolve_docling_cache_dir()` (`D:\SourceFiles\models\docling-cache`) kullanılmalı.
- `tests/`
  - Model dizini çözümleme (`resolve_ollama_models_dir`, `resolve_docling_cache_dir`), `main._ensure_local_ollama` ve `DoclingAdapter` ortam değişkeni yapılandırmasını doğrulayan birim testleri eklenmeli.

## Kabul ölçütleri

1. **Fiziksel Taşıma ve Eski Klasörlerin Temizliği:**
   - `D:\SourceFiles\models\blobs` ve `D:\SourceFiles\models\manifests` (veya `manifests-v2`) dizinleri mevcut olmalı ve tüm Ollama model dosyaları (~13.48 GB) eksiksiz buraya taşınmış olmalıdır.
   - `D:\SourceFiles\models\docling-cache\huggingface` dizini mevcut olmalı ve Docling model önbelleği (~505 MB) buraya taşınmış olmalıdır.
   - Proje içindeki eski `work\phase3\ollama-models` ve `work\docling-cache` klasörleri artık model dosyası barındırmamalıdır (kaldırılmış veya boş olmalıdır).
2. **Canlı Ollama Servisinin Yeni Dizinden Çalışması:**
   - Yerel Ollama servisi `OLLAMA_MODELS=D:\SourceFiles\models` ile yeniden başlatılmış olmalı ve `http://127.0.0.1:11434/api/tags` sorgulandığında 6 modelin tamamı (`qwen3:8b`, `qwen3.5:4b`, `qwen3:4b`, `qwen3:4b-instruct`, `embeddinggemma:latest`, `embeddinggemma-2:270m`) eksiksiz listelenmelidir.
3. **Kod ve Başlatıcı Uyumluluğu:**
   - `main.py`, `antigravity.bat`, `scripts/start_local_ollama.ps1`, `scripts/run_ws2_ws3_acceptance.py` ve `services/docling_adapter.py` dosyalarında varsayılan model dizini `D:\SourceFiles\models` (ve Docling için `D:\SourceFiles\models\docling-cache`) olarak yapılandırılmış olmalıdır.
4. **Birim Testleri:**
   - Yeni model yolu çözümleme testleri ve mevcut test paketi hatasız geçmelidir.

## Test senaryoları

- `Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags"` çıktısında 6 yerel modelin (`embeddinggemma-2:270m`, `embeddinggemma:latest`, `qwen3.5:4b`, `qwen3:4b`, `qwen3:4b-instruct`, `qwen3:8b`) yeni `D:\SourceFiles\models` dizininden sunulduğunun doğrulanması.
- `.\.venv\Scripts\python.exe -m pytest tests/ -q` (veya ilgili birim testleri + yeni model yolu testi).

## Antigravity’ye gönderilecek mesaj

> İstanbulzemin projesinde `koordinasyon/003-GOREV.md` dosyasını oku ve uygula. Yerel yapay zeka modellerini `D:\SourceFiles\models` dizinine taşı, kodu güncelle ve kabul ölçütlerini test et. Yaptığın değişiklikleri, çalıştırdığın testleri ve kalan eksikleri `koordinasyon/003-RAPOR.md` dosyasına kaydet. Sonunda Halit’in Şef’e göndereceği inceleme mesajını ver.
