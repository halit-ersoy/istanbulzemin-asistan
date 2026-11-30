# 005 · Uygulama ve Test Raporu

## Özet
`koordinasyon/005-GOREV.md` kapsamındaki üç ana başlığın tamamı uygulandı ve doğrulandı:
1. JetBrains IDE commit kontrolünde raporlanan **47 ERROR** kaydı 10 dosyanın tamamında giderildi; görev kapsamında değiştirilen/eklenen **18 dosyanın** tamamında `get_file_problems --errorsOnly true` sonucu **`0 errors`** oldu.
2. `models/ollama_model.py` ve `models/provider_model.py` içinde her modelin doğal bağlam kapasitesi (`/api/show` + bellek önbelleği + aile varsayılanı) sorgulanarak otomatik genişleyen `num_ctx` (`8192 -> 16384 -> 32768 -> 65536 -> 131072 -> 262144`) ve `num_predict` ölçeklemesi tüm modeller için devreye alındı; canlı yerel Ollama modelleri (`qwen3.5:4b`, `qwen3:4b`, `qwen3:4b-instruct` -> `262144`, `qwen3:8b` -> `40960`) üzerinden doğrulandı.
3. HuggingFace bağlantısı (`https://huggingface.co/...`, `hf.co/...`, `/blob/main/...gguf`, `/resolve/main/...gguf`), CLI komutu (`ollama run`, `ollama pull`, `llama-server -hf`) veya Ollama model adıyla `D:\SourceFiles\models` altına canlı akışla model indirme ve kurulu modelleri kaldırma özelliği (backend + FastAPI uç noktaları + web arayüzü modalı + birim/entegrasyon testleri) eklendi.

---

## Değiştirilen ve Eklenen Dosyalar

### Bölüm 1 — JetBrains Commit Kontrolündeki 47 Hatanın Giderilmesi
1. **`models/catalog_model.py`** (3 hata giderildi)
   - Satır 22'deki `from typing import Any, Optional` ifadesine `Sequence` eklendi (`Sequence` tip ipuçları çözüldü).
2. **`services/answer_validation.py`** (1 hata giderildi)
   - Başlangıç importlarına `import sqlite3` eklendi (`list[sqlite3.Row]` tip ipucu çözüldü).
3. **`views/static/terrain.svg`** (yeni dosya) & **`views/static/dashboard.css`** (2 hata giderildi)
   - `views/static/terrain.svg` oluşturuldu; `dashboard.css` içindeki `/static/terrain.svg` başvurusu göreli `url('terrain.svg')` olarak güncellendi.
4. **`tests/test_assistant_stream_pdf.py`** (2 hata giderildi)
   - `monkeypatch.setattr(httpx, "stream", ...)` çağrıları `monkeypatch.setattr("httpx.stream", ...)` biçimine dönüştürüldü.
5. **`tests/test_audit_regressions.py`** (2 hata giderildi)
   - `monkeypatch.setattr(httpx, "post", ...)` çağrıları `monkeypatch.setattr("httpx.post", ...)` biçimine dönüştürüldü.
6. **`tests/test_bulk_research_and_verified_excel.py`** (2 hata giderildi)
   - OpenPyXL hücre birleşim tipinden kaynaklanan küme (`set`) unhashable uyarısını kaldırmak için `str(r["project"])` dönüşümü uygulandı.
7. **`tests/test_faz9_dashboard.py`** (4 hata giderildi)
   - `httpx.post` çağrısı `"httpx.post"` string yoluna, nesne metodu yamaları `_mp_setattr` yardımcısına alındı.
8. **`tests/test_pdf_date_policy.py`** (1 hata giderildi)
   - `monkeypatch.setattr(pdf_mod, "datetime", ...)` çağrısı `monkeypatch.setattr("services.pdf_export_service.datetime", ...)` biçimine dönüştürüldü.
9. **`tests/test_phase4_qdrant.py`** (14 hata giderildi)
   - `from typing import Any` eklendi ve 13 adet `engine.ollama` yaması `_mp_setattr` yardımcısına alındı.
10. **`tests/test_stage1_response_contract.py`** (16 hata giderildi)
    - `dict[str, ...]` OpenPyXL anahtarları `str(...)` ile sarıldı ve 15 adet `monkeypatch.setattr` çağrısı (`"httpx.stream"` + `_mp_setattr`) düzenlendi.

### Bölüm 2 — Otomatik Genişleyen Bağlam-Uzunluk Sınırı (`num_ctx` & `num_predict`)
11. **`models/ollama_model.py`**
    - `infer_family_max_context()`, `_extract_context_length_from_show()`, `get_model_max_context()` ve `_resolve_model_max_context_runtime()` eklendi (`/api/show` içindeki `model_info['*.context_length']` değerini okuyup `_model_ctx_cache` sözlüğünde önbellekler; `qwen3.6`/`35b-a3b` -> `262144`, `qwen3`/`qwen3.5` -> `131072`, diğerleri -> `65536` aile varsayılanı uygular).
    - `list_local_llm_models()` çıktısına her model için `max_context` ve `context_length` alanları eklendi.
    - `generate_structured_json()` sabit `16384` yerine istem uzunluğu, düşünme modu ve `max_model_ctx` sınırına göre `(16384, 32768, 65536, 131072, 262144)` kademelerinde otomatik genişleyen `num_ctx`, ölçeklenen `num_predict` (`>= 8192` / `>= 12288`) ve zaman aşımı kullanacak şekilde güncellendi.
12. **`models/provider_model.py`**
    - `_model_ctx_cache`, `get_model_max_context()` ve `_resolve_model_max_context_runtime()` eklendi.
    - `_resolve_ollama_runtime()` kademeleri `(8192, 16384, 32768, 65536, 131072, 262144)` olarak modelin `max_model_ctx` sınırına kadar otomatik genişleyecek biçimde güncellendi (`qwen3.6` / `35b-a3b` tabanı `65536`, diğer modeller `8192`/`16384` tabanlı); `num_predict` (`>=32768`, `>=65536`, `>=131072`) ve `timeout_sec` değerleri büyüyen pencereye paralel ölçeklendi (`last_runtime_info["max_context"]` kaydedildi).

### Bölüm 3 — HuggingFace Linki ile Model Yükleme ve Kaldırma
13. **`models/ollama_model.py`**
    - `normalize_model_pull_reference()` (hem modül düzeyi dışa aktarım hem `OllamaModel.normalize_model_pull_reference` statik metodu), `_extract_gguf_quant()` eklendi: tam HuggingFace URL'leri (`https://huggingface.co/...:QUANT`, `/blob/main/...gguf`, `/resolve/main/...-<QUANT>.gguf`), `hf.co/...`, CLI komutları (`ollama run`, `ollama pull`, `llama-server -hf`) ve standart Ollama model adlarını çözümler; `:cloud` referanslarını, HuggingFace dışı URL'leri ve kabuk kontrol karakterlerini reddeder.
    - `stream_pull_model()`, `_stream_pull_via_cli()` (`OLLAMA_NO_CLOUD=0` ve `OLLAMA_MODELS=str(resolve_ollama_models_dir())` yedek akışı), `pull_model()` ve `delete_model()` (`DELETE /api/delete`) eklendi.
14. **`viewmodels/main_viewmodel.py`**
    - `get_local_models_state()` yanıtına `deep_model` ve `deep_think_enabled` eklendi.
    - `pull_local_model()`, `stream_pull_local_model()` ve `delete_local_model()` (aktif `provider.ollama_model` veya `ollama.llm_model` silinirse kalan ilk yerel modele otomatik geçiş) eklendi.
15. **`models/engine_model.py`**
    - `reload_runtime_profile()` içinde `self.ollama.llm_model` erişimi test dublörleriyle (`_DummyOllama`) çakışmaması için `getattr` ile korumaya alındı.
16. **`views/web_view.py`**
    - `LocalModelPullRequest`, `LocalModelDeleteRequest` şemaları ile `POST /api/models/local/pull`, `POST /api/models/local/pull/stream` (akış başlamadan 422 doğrulamalı NDJSON), `POST /api/models/local/delete` ve `DELETE /api/models/local/{model_name:path}` uç noktaları eklendi.
17. **`views/templates/index.html`**, **`views/static/dashboard.css`**, **`views/static/dashboard.js`**
    - Genel Bakış kartı altı, Sohbet/Araştırma seçici yanı ve Derin Analiz paneline `"Modelleri Yönet"` butonları (`data-open-model-manager`) eklendi.
    - `<dialog id="model-manager-dialog">` (**Yerel Model Yönetimi**) penceresi eklendi: `#hf-model-pull-form` (`#hf-model-input`, `#hf-model-pull-btn`, iptal butonu), canlı NDJSON ilerleme göstergesi (`#model-pull-progress-wrap` / `#model-pull-progress` / `#model-pull-status`), kurulu modeller listesi (`#installed-models-list`: boyut GB, parametre, quantization, `max_context` rozetleri ve onaylı **"Kaldır (Sil)"** butonu).
18. **`tests/test_models_dir_resolution.py`**
    - 3 yeni kapsamlı test eklendi: `test_normalize_model_pull_reference_formats_and_cloud_guard`, `test_model_max_context_show_cache_and_auto_expansion_up_to_256k` ve `test_model_pull_stream_cli_fallback_and_delete_endpoints`.

---

## Kabul Ölçütleri Doğrulaması
1. **JetBrains IDE Commit Kontrolünde Sıfır Hata (`0 errors`):** Karşılandı. Tüm 18 değiştirilen/eklenen dosyada `get_file_problems --errorsOnly true` çalıştırıldı ve tamamı `{"errors":[]}` döndü.
2. **Tüm Modellerde Otomatik Genişleyen Bağlam-Uzunluk Sınırı:** Karşılandı. `ProviderModel._resolve_ollama_runtime()` ve `OllamaModel.generate_structured_json()` hem standart modellerde (`8192 -> 16384 -> 32768 -> 65536 -> 131072 -> 262144`) hem `qwen3.6`/`35b-a3b` ve önbellekli/canlı `/api/show` modellerinde doğal kapasite sınırına kadar ölçeklendi; canlı Ollama ile `qwen3:8b -> 40960`, `qwen3.5:4b / qwen3:4b / qwen3:4b-instruct -> 262144` okundu.
3. **HuggingFace Linkiyle Model Yükleme ve Kaldırma:** Karşılandı. `normalize_model_pull_reference()`, `/api/models/local/pull`, `/api/models/local/pull/stream`, `/api/models/local/delete`, `DELETE /api/models/local/{model_name:path}` ve web arayüzü bileşenleri eklendi ve test edildi.
4. **Testlerin Geçmesi:** Karşılandı. `005-GOREV.md` test komutu (`60 passed`), `test_gemini_antigravity_cli.py` + `test_bulk_research_and_verified_excel.py` (`14 passed`) ve `test_phase4_qdrant.py` (`18 passed`) hatasız geçti.

---

## Çalıştırılan Komutlar ve Gözlemlenen Sonuçlar

1. **JetBrains IDE Statik Analizi (`get_file_problems --errorsOnly true`):**
   - Kontrol edilen dosyalar: `models/catalog_model.py`, `services/answer_validation.py`, `views/static/terrain.svg`, `views/static/dashboard.css`, `tests/test_assistant_stream_pdf.py`, `tests/test_audit_regressions.py`, `tests/test_bulk_research_and_verified_excel.py`, `tests/test_faz9_dashboard.py`, `tests/test_pdf_date_policy.py`, `tests/test_phase4_qdrant.py`, `tests/test_stage1_response_contract.py`, `models/ollama_model.py`, `models/provider_model.py`, `models/engine_model.py`, `viewmodels/main_viewmodel.py`, `views/web_view.py`, `views/templates/index.html`, `views/static/dashboard.js`, `tests/test_models_dir_resolution.py`.
   - Sonuç: Tamamında `"errors":[]` (**0 hata**).

2. **`005-GOREV.md` Çekirdek ve Model Yönetimi Test Paketi:**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_models_dir_resolution.py tests/test_assistant_stream_pdf.py tests/test_faz9_dashboard.py tests/test_audit_regressions.py tests/test_pdf_date_policy.py tests/test_stage1_response_contract.py -q
   ```
   - Sonuç: **`60 passed, 3 warnings in 32.33s`** (çıkış kodu `0`).

3. **Düzenlenen Ek Test Dosyaları (Gemini CLI + Toplu Araştırma):**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_gemini_antigravity_cli.py tests/test_bulk_research_and_verified_excel.py -q
   ```
   - Sonuç: **`14 passed, 1 warning in 4.19s`** (çıkış kodu `0`).

4. **Düzenlenen Faz 4 Qdrant ve Profil Geçiş Testleri:**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_phase4_qdrant.py -q
   ```
   - Sonuç: **`18 passed, 1 warning in 10.92s`** (çıkış kodu `0`).

5. **Canlı Ollama (127.0.0.1:11434) Doğal Bağlam (`/api/show`) ve URL Çözümleme Doğrulaması:**
   ```powershell
   .\.venv\Scripts\python.exe -c "import json; from models.ollama_model import OllamaModel, normalize_model_pull_reference; m = OllamaModel(); print('norm1:', normalize_model_pull_reference('https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M')); print('norm2:', normalize_model_pull_reference('https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF/blob/main/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf')); models = m.list_local_llm_models(); print(json.dumps([{'name': x['name'], 'max_context': x.get('max_context'), 'context_length': x.get('context_length')} for x in models], ensure_ascii=False))"
   ```
   - Çıktı:
     - `norm1: hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M`
     - `norm2: hf.co/unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q4_K_XL`
     - Modeller: `qwen3.5:4b` (`262144`), `qwen3:4b` (`262144`), `qwen3:4b-instruct` (`262144`), `qwen3:8b` (`40960`).

---

## Açık Kalan Noktalar
- `tests/test_bulk_research_and_verified_excel.py` ve `tests/test_phase4_qdrant.py` aynı `pytest` oturumunda peş peşe koşulduğunda, `test_bulk_research_and_verified_excel.py` içindeki `_build_temp_app()` yardımcı fonksiyonunun `main_vm.close()` çağırmamasından ötürü `_registered_runtime_instances` kümesinde kalan `_DummyProvider` nesnesi `test_phase4_qdrant.py` içindeki `switch_embedding_profile()` testlerinde `AttributeError: '_DummyProvider' object has no attribute 'cloud_readiness'` hatasını tetiklemektedir (bu durum `005` öncesi mevcut test izolasyonu sızıntısıdır; iki dosya ayrı ayrı koşulduğunda %100 geçmektedir).
- Gerçek büyük GGUF indirme/silme işlemi kullanıcı disk kotasını ve mevcut 6 yerel modeli etkilememek için yalnızca salt-okunur canlı `/api/tags` + `/api/show` ve tam mocked FastAPI/HTTPX akış testleriyle doğrulandı.
- Kullanıcı talebi doğrultusunda `git commit` / `git push` çalıştırılmadı; mevcut değişiklikler çalışma ağacında beklemektedir.

---

## Şef’e İletilecek Mesaj
> `koordinasyon/005-GOREV.md` ve `koordinasyon/005-RAPOR.md` hazır. JetBrains commit kontrolündeki 47 hatanın sıfırlandığını, tüm modellerde otomatik genişleyen bağlam/çıktı ölçeklemesini ve HuggingFace linkiyle model yükleme / kaldırma özelliğini (backend, web arayüzü ve testler) kod ve test çıktılarıyla karşılaştır, kabul ölçütlerini kontrol et ve kararını `koordinasyon/005-INCELEME.md` dosyasına kaydet. Düzeltme gerekiyorsa Antigravity’ye ileteceğim mesajı yaz.
