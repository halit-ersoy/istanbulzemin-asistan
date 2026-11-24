# 004 · `qwen3.6:35b-a3b` modelinin `D:\SourceFiles\models` altına indirilmesi ve 64K context + `q8_0` KV Cache ayarlarıyla sisteme entegre edilmesi

## İstenen sonuç

Kullanıcının donanımına (RTX 3060 6 GB VRAM, 32 GB RAM, 12. nesil i7 işlemci) ve 64K context gereksinimine özel olarak seçilen **`Qwen3.6-35B-A3B`** (`qwen3.6:35b-a3b`, Q4_K_M / 3B aktif parametre / hibrit Gated DeltaNet + Full Attention mimarisi) modelinin `D:\SourceFiles\models` dizinine indirilmesi ve önerilen başlangıç parametreleriyle (**64K context length (`65536`)**, **KV Cache `q8_0`**, **Flash Attention `1`**, **Parallel slots `1`**, **Batch size `512`**) İstanbulzemin sistemine entegre edilmesi gerekmektedir:

1. **Modelin `D:\SourceFiles\models` Altına İndirilmesi:**
   - Yerel Ollama (`work\phase3\ollama\ollama.exe`) `OLLAMA_MODELS=D:\SourceFiles\models` dizinine bağlıyken **`qwen3.6:35b-a3b`** modeli indirilmelidir (`ollama.exe pull qwen3.6:35b-a3b`).
   - Not: Eğer çalışan Ollama servisinde `OLLAMA_NO_CLOUD=1` ortam değişkeni `ollama pull` (kayıt defterinden model çekme) işlemini kısıtlıyorsa, indirme sırasında servis `OLLAMA_NO_CLOUD` olmadan veya doğrudan `POST http://127.0.0.1:11434/api/pull` / `ollama.exe pull qwen3.6:35b-a3b` ile çalıştırılarak model `D:\SourceFiles\models` içerisine eksiksiz (~23 GB) indirilmelidir.
   - İndirme tamamlandıktan sonra `http://127.0.0.1:11434/api/tags` listesinde `qwen3.6:35b-a3b` modelinin yer aldığı doğrulanmalıdır.

2. **Önerilen Başlangıç ve Çalışma Zamanı Ayarlarının (`64K Context`, `q8_0 KV Cache`, `Flash Attention`, `Batch 512`) Entegre Edilmesi:**
   - **KV Cache Quantization (`q8_0`):**
     - `main.py`, `antigravity.bat`, `scripts/start_local_ollama.ps1` ve `scripts/run_ws2_ws3_acceptance.py` içinde `OLLAMA_KV_CACHE_TYPE` varsayılan değeri `q4_0` yerine **`q8_0`** olarak güncellenmelidir (64K context'te uzun belgelerde doğruluk kaybını önlemek ve Qwen3.6-35B-A3B'nin yalnızca 10 Full Attention katmanında tutulan ~0.66 GiB KV Cache avantajından yararlanmak için).
     - `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1` ayarları korunmalı ve çalışan yerel Ollama servisi `OLLAMA_KV_CACHE_TYPE=q8_0` ve `OLLAMA_MODELS=D:\SourceFiles\models` ile yeniden başlatılmalıdır.
   - **`qwen3.6:35b-a3b` (ve `35b-a3b` / `qwen3.6` ailesi) İçin 64K (`65536`) Context ve `num_batch=512` Desteği:**
     - `models/provider_model.py` içinde:
       - `_is_qwen36_moe_model(model_name: str) -> bool` yardımcı metodu eklenerek `qwen3.6` veya `35b-a3b` içeren modeller tanınmalıdır.
       - `_resolve_ollama_runtime()` içinde:
         - Eğer seçilen model `qwen3.6` / `35b-a3b` ailesindeyse (ve `ISTANBULZEMIN_OLLAMA_NUM_CTX` ortam değişkeni açıkça farklı bir değerle zorlanmamışsa), `num_ctx` doğrudan **`65536` (64K)** olarak çözümlenmelidir! (Diğer `qwen3:8b`, `qwen3:4b` gibi modeller için mevcut `8192 -> 16384 -> 32768 -> 65536` kademeli ölçekleme davranışı ve mevcut birim testleri aynen korunmalıdır.)
         - `num_ctx >= 65536` olduğunda `base_timeout` en az `300.0` (veya MoE ilk yükleme/okuma için `360.0`) saniye olmalıdır.
       - `_build_ollama_options()` içinde:
         - Önerilen `num_batch: 512` parametresi (`int(os.getenv("ISTANBULZEMIN_OLLAMA_NUM_BATCH", "512"))`) Ollama `options` sözlüğüne eklenmelidir.
     - `models/ollama_model.py` içinde:
       - `generate_structured_json()` metodunda kullanılan `num_ctx` değeri, aktif `self.llm_model` `qwen3.6` / `35b-a3b` ailesindeyse **`65536`** (diğer modellerde `16384`) olarak ayarlanmalı ve `"num_batch": 512` eklenmelidir.
       - `list_local_llm_models()` zaten `/api/tags` üzerinden modelleri dinamik listelediği için `qwen3.6:35b-a3b` otomatik olarak arayüzdeki model seçicide (`supports_thinking: True` ile) görünecektir; ayrıca varsayılan model seçiminde `antigravity.bat` içindeki `ISTANBULZEMIN_LLM_MODEL` varsayılanı `qwen3.6:35b-a3b` olarak güncellenmeli, `EngineModel` / `MainViewModel` başlangıcında da ortam değişkeni (`ISTANBULZEMIN_LLM_MODEL`) verilmemişse ve yerel Ollama'da `qwen3.6:35b-a3b` kuruluysa (ancak `PYTEST_CURRENT_TEST` çalışmıyorken veya mevcut test beklentilerini bozmayacak şekilde) aktif yerel model olarak `qwen3.6:35b-a3b` tercih edilmelidir (veya `DEFAULT_LOCAL_LLM_MODEL = "qwen3.6:35b-a3b"` yapılandırılmalıdır — dikkat: mevcut testlerde `ProviderModel` / `OllamaModel` varsayılanını `"qwen3:8b"` bekleyen test varsa kırılmamalıdır!).

## Kapsam ve etkilenen dosyalar

- `D:\SourceFiles\models`
  - `qwen3.6:35b-a3b` modelinin manifest ve blob dosyaları `work\phase3\ollama\ollama.exe pull qwen3.6:35b-a3b` ile bu dizine indirilmeli.
- `main.py`
  - `_ensure_local_ollama()` içinde `env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")` olarak güncellenmeli.
- `antigravity.bat`
  - `if "%ISTANBULZEMIN_LLM_MODEL%"=="" set ISTANBULZEMIN_LLM_MODEL=qwen3.6:35b-a3b`
  - `if "%OLLAMA_KV_CACHE_TYPE%"=="" set "OLLAMA_KV_CACHE_TYPE=q8_0"`
- `scripts/start_local_ollama.ps1`
  - `$env:OLLAMA_KV_CACHE_TYPE = 'q8_0'` olarak güncellenmeli.
- `scripts/run_ws2_ws3_acceptance.py`
  - `"OLLAMA_KV_CACHE_TYPE": "q8_0"` olarak güncellenmeli.
- `models/provider_model.py`
  - `_is_qwen36_moe_model(model_name: str) -> bool` eklenmeli.
  - `_resolve_ollama_runtime()` içinde `qwen3.6` / `35b-a3b` modelleri için `ISTANBULZEMIN_OLLAMA_NUM_CTX` belirtilmemişse `num_ctx = 65536` döndürülmeli.
  - `_build_ollama_options()` içine `"num_batch": 512` (veya `ISTANBULZEMIN_OLLAMA_NUM_BATCH`) eklenmeli.
- `models/ollama_model.py`
  - `generate_structured_json()` içinde `qwen3.6` / `35b-a3b` modeli aktifken `num_ctx: 65536` ve `num_batch: 512` kullanılmalı.
- `tests/test_models_dir_resolution.py` (veya yeni test fonksiyonları)
  - `qwen3.6:35b-a3b` modeli seçildiğinde `_resolve_ollama_runtime()` fonksiyonunun `num_ctx == 65536` döndürdüğünü, `_build_ollama_options()` içinde `num_batch == 512` yer aldığını ve başlatıcı betiklerde `OLLAMA_KV_CACHE_TYPE=q8_0` kullanıldığını doğrulayan birim testleri eklenmeli.

## Kabul ölçütleri

1. **Modelin İndirilmiş Olması (`D:\SourceFiles\models`):**
   - `http://127.0.0.1:11434/api/tags` sorgulandığında `qwen3.6:35b-a3b` modeli listede görünmeli ve model blob dosyaları `D:\SourceFiles\models\blobs` altında yer almalıdır.
2. **Başlatıcı ve Servis Ayarları (`q8_0` KV Cache & Flash Attention):**
   - `main.py`, `antigravity.bat`, `scripts/start_local_ollama.ps1` ve `scripts/run_ws2_ws3_acceptance.py` içinde `OLLAMA_KV_CACHE_TYPE` değeri `q8_0` olmalı; çalışan yerel Ollama servisi bu ayarlarla (`OLLAMA_MODELS=D:\SourceFiles\models`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_NUM_PARALLEL=1`) aktif çalışır durumda bırakılmalıdır.
3. **64K Context (`65536`) ve Batch (`512`) Çalışma Zamanı Entegrasyonu:**
   - `ProviderModel._resolve_ollama_runtime(model="qwen3.6:35b-a3b")` çağrıldığında (kısa bir istemde bile) `num_ctx == 65536` ve `timeout_sec >= 300.0` döndürmelidir.
   - `ProviderModel._build_ollama_options(...)` çıktısında `"num_batch": 512` yer almalıdır.
   - Web/API model listesinde (`OllamaModel.list_local_llm_models()`) `qwen3.6:35b-a3b` modeli `supports_thinking: True` ile listelenmelidir.
4. **Canlı Yanıt Doğrulaması ve Birim Testleri:**
   - İndirilen `qwen3.6:35b-a3b` modeline yerel Ollama üzerinden kısa bir Türkçe test istemi gönderilerek modelin başarıyla yanıt ürettiği doğrulanmalıdır.
   - Mevcut testler (`tests/test_assistant_stream_pdf.py`, `tests/test_models_dir_resolution.py` vb.) ve yeni eklenen `qwen3.6:35b-a3b` birim testleri hatasız geçmelidir.

## Test senaryoları

- `Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags"` çıktısında `qwen3.6:35b-a3b` modelinin doğrulanması.
- `qwen3.6:35b-a3b` ile `/api/generate` üzerinden kısa bir Türkçe test çağrısının başarılı yanıt döndürmesi.
- `.\.venv\Scripts\python.exe -m pytest tests/test_models_dir_resolution.py tests/test_assistant_stream_pdf.py -q`

## Antigravity’ye gönderilecek mesaj

> İstanbulzemin projesinde `koordinasyon/004-GOREV.md` dosyasını oku ve uygula. `qwen3.6:35b-a3b` modelini `D:\SourceFiles\models` dizinine indir, 64K context (`65536`) ve `q8_0` KV Cache ayarlarını koda entegre et ve kabul ölçütlerini test et. Yaptığın değişiklikleri, indirme/canlı model doğrulamasını ve çalıştırdığın testleri `koordinasyon/004-RAPOR.md` dosyasına kaydet. Sonunda Halit’in Şef’e göndereceği inceleme mesajını ver.
