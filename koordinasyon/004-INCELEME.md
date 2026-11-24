# 004 · İnceleme

## Karar
**Kabul edildi**

## Kontrol edilen dosyalar ve dizinler
- `D:\SourceFiles\models` (`blobs` toplam `34.54 GB`, `manifests\registry.ollama.ai\library\qwen3.6\35b-a3b`)
- `main.py`
- `antigravity.bat`
- `scripts/start_local_ollama.ps1`
- `scripts/run_ws2_ws3_acceptance.py`
- `models/provider_model.py`
- `models/ollama_model.py`
- `models/engine_model.py`
- `tests/test_models_dir_resolution.py`
- `koordinasyon/004-RAPOR.md`

## Doğrulama bulguları
1. **Modelin İndirilmiş Olması (`D:\SourceFiles\models`):**
   - `D:\SourceFiles\models\blobs` boyutunun `34.54 GB` olduğu ve `http://127.0.0.1:11434/api/tags` listesinde **`qwen3.6:35b-a3b`** (`22.621.314.381` bayt / ~21.07 GiB) modelinin yer aldığı doğrulandı.
2. **Başlatıcı ve Servis Ayarları (`q8_0` KV Cache & 6 GB VRAM Kararlılığı):**
   - `main.py`, `antigravity.bat`, `scripts/start_local_ollama.ps1` ve `scripts/run_ws2_ws3_acceptance.py` dosyalarında `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_NUM_PARALLEL=1` ve 6 GB VRAM'de multimodal projektörün VRAM taşmasını önleyen `LLAMA_ARG_MMPROJ_OFFLOAD=false` ayarlarının yapılandırıldığı doğrulandı.
3. **64K Context (`65536`), Batch (`512`) ve Varsayılan Model Entegrasyonu:**
   - `models/provider_model.py` ve `models/ollama_model.py` içinde `qwen3.6:35b-a3b` için `num_ctx=65536` ve `num_batch=512` ayarlarının aktif olduğu, `EngineModel` başlangıcında da `qwen3.6:35b-a3b` kuruluysa varsayılan yerel model olarak seçildiği doğrulandı.
4. **Bağımsız Test Çalıştırması:**
   - `.\.venv\Scripts\python.exe -m pytest tests/test_models_dir_resolution.py tests/test_assistant_stream_pdf.py -q` komutu bağımsız olarak çalıştırıldı ve **21/21 test (`21 passed in 47.86s`)** başarıyla geçti.

## Sonraki adım (005 numaralı görev)
Kullanıcının yeni talebi doğrultusunda:
1. Tüm modellerde (HuggingFace GGUF modelleri ve yerel modeller dahil) modelin gerçek bağlam kapasitesine (`context_length`) ve istem/çıktı uzunluğuna göre otomatik genişleyen bağlam-uzunluk sınırının (`num_ctx` & `num_predict`) iyileştirilmesi,
2. İstendiği zaman **HuggingFace linki** (veya `hf.co/kullanici/repo:quant` / Ollama model adı) verilerek sisteme `D:\SourceFiles\models` altına yeni model yüklenebilmesi ve istenmeyen modellerin sistemden kaldırılabilmesi (Web arayüzü + API + Servis)
`koordinasyon/005-GOREV.md` olarak hazırlanmıştır.
