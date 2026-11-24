# 003 · İnceleme

## Karar
**Kabul edildi**

## Kontrol edilen dosyalar ve dizinler
- `D:\SourceFiles\models` (`blobs`, `manifests`, `manifests-v2`, `metadata`, `docling-cache`)
- `models/settings_model.py`
- `main.py`
- `antigravity.bat`
- `scripts/start_local_ollama.ps1`
- `scripts/run_ws2_ws3_acceptance.py`
- `services/docling_adapter.py`
- `tests/test_models_dir_resolution.py`
- `koordinasyon/003-RAPOR.md`

## Doğrulama bulguları
1. **Fiziksel Taşıma ve Eski Klasörlerin Temizliği:**
   - `D:\SourceFiles\models\blobs` altında `13.48 GB` Ollama model ağırlıkları ile `manifests`, `manifests-v2`, `metadata` dizinlerinin eksiksiz yer aldığı doğrulandı.
   - `D:\SourceFiles\models\docling-cache` altında `505.45 MB` Docling/HuggingFace model önbelleğinin eksiksiz yer aldığı doğrulandı.
   - Proje içindeki eski `work\phase3\ollama-models` (`False`) ve `work\docling-cache` (`False`) klasörlerinin kaldırıldığı, `work\phase3\ollama\ollama.exe` yürütücüsünün ise yerinde korunduğu doğrulandı.
2. **Canlı Ollama Servisinin Yeni Dizinden Çalışması:**
   - `scripts/start_local_ollama.ps1` çalıştırılarak yerel Ollama servisi `OLLAMA_MODELS=D:\SourceFiles\models` ile ayağa kaldırıldı (PID `45848`).
   - `http://127.0.0.1:11434/api/tags` üzerinden 6 yerel modelin (`embeddinggemma-2:270m`, `qwen3.5:4b`, `qwen3:4b-instruct`, `qwen3:4b`, `embeddinggemma:latest`, `qwen3:8b`) yeni `D:\SourceFiles\models` dizininden eksiksiz sunulduğu doğrulandı.
3. **Kod ve Başlatıcı Uyumluluğu:**
   - `models/settings_model.py` içinde `DEFAULT_MODELS_DIR = Path(r"D:\SourceFiles\models")`, `resolve_ollama_models_dir()` ve `resolve_docling_cache_dir()` fonksiyonlarının tanımlandığı; `main.py`, `antigravity.bat`, `scripts/start_local_ollama.ps1`, `scripts/run_ws2_ws3_acceptance.py` ve `services/docling_adapter.py` dosyalarının bu yeni yolu kullandığı doğrulandı.
4. **Bağımsız Test Çalıştırması:**
   - `.\.venv\Scripts\python.exe -m pytest tests/test_models_dir_resolution.py -q` komutu bağımsız olarak çalıştırıldı ve **4/4 test (`4 passed in 16.51s`)** başarıyla geçti.

## Sonraki adım
003 numaralı görev tamamlanmıştır. Yeni görev (`004`) için hazırız.
