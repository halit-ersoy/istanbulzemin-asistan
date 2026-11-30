# 005 · JetBrains Commit Kontrolündeki 47 Hatanın Giderilmesi, Otomatik Genişleyen Bağlam-Uzunluk Sınırı ve HuggingFace Linki ile Model Yükleme / Kaldırma

## İstenen sonuç

Kullanıcının üç talebi bu görevde eksiksiz yerine getirilmelidir:

---

### 1. JetBrains Commit & Push Kontrolündeki 47 Hatanın (`47 errors`) Tamamen Giderilmesi
IntelliJ IDEA / PyCharm "Commit and push checks" (`get_file_problems`) analizinde commit edilecek dosyalarda tespit edilen **47 ERROR** kaydının tamamı (`0 error` olacak şekilde) düzeltilmelidir:

1. **`models/catalog_model.py` (3 Hata — `Unresolved reference 'Sequence'`):**
   - Satır 22'deki `from typing import Any, Optional` ifadesine `Sequence` eklenmelidir (`from typing import Any, Optional, Sequence`). (Satır 4451, 4513 ve 4727'deki `Sequence` tip ipuçları bu sayede çözülür.)
2. **`services/answer_validation.py` (1 Hata — `Unresolved reference 'sqlite3'`):**
   - Dosya başındaki importlara `import sqlite3` eklenmelidir (Satır 822'deki `list[sqlite3.Row]` tip ipucu için).
3. **`views/static/dashboard.css` (2 Hata — `Cannot resolve directory 'static'` / `Cannot resolve file 'terrain.svg'`):**
   - Satır 292'de `background: url('/static/terrain.svg') right center / auto 120% no-repeat;` yer almaktadır ancak `views/static/terrain.svg` dosyası mevcut değildir ve mutlak `/static/...` yolu IDE CSS denetiminde hata vermektedir.
   - `views/static/terrain.svg` dosyası oluşturulup CSS içinde göreli yol `url('terrain.svg')` (veya inline data URI `url("data:image/svg+xml,...")`) kullanılmalıdır; böylece hem tarayıcıda 404 oluşmaz hem de IDE CSS dosya çözümleme hatası (`Cannot resolve directory 'static'`, `Cannot resolve file 'terrain.svg'`) tamamen kalkar.
4. **`tests/test_assistant_stream_pdf.py` (2 Hata — `Unresolved reference 'stream'` on `monkeypatch.setattr(httpx, "stream", ...)`):**
   - PyCharm/IntelliJ statik analizörü `monkeypatch.setattr(obj, "attr", val)` çağrılarında ilk argüman bir modül veya karmaşık nesne olduğunda ikinci argümanı (`"stream"`) sahte bir sembol referansı gibi denetleyip `Unresolved reference` hatası üretmektedir.
   - Satır 643 ve 663'te `monkeypatch.setattr("httpx.stream", ...)` (dotted string path) veya `setattr` sarmalayıcısı kullanılarak IDE'nin yanlış `Unresolved reference 'stream'` hatası vermesi engellenmelidir.
5. **`tests/test_audit_regressions.py` (2 Hata — `Unresolved reference 'post'`):**
   - Satır 433 ve 452'de `monkeypatch.setattr(httpx, "post", ...)` çağrıları `monkeypatch.setattr("httpx.post", ...)` biçimine dönüştürülmelidir.
6. **`tests/test_bulk_research_and_verified_excel.py` (2 Hata — `Cannot use unhashable type ... as a set element`):**
   - OpenPyXL `cell.value` dönüş tipi birleşiminde `ArrayFormula | CellRichText | ...` bulunduğu için IDE küme (`set`) oluştururken unhashable hatası vermektedir.
   - Satır 422 ve 429'da `r["project"]` değerleri `str(r["project"])` olarak dönüştürülmelidir (`{str(r["project"]) for r in veriler_rows if r["project"]}` ve `{str(r["project"]) for r in ahmet_yilmaz_rows}`).
7. **`tests/test_faz9_dashboard.py` (4 Hata — `Unresolved reference 'post'`, `'run_worker_cycle'`, `'stream_run'`, `'stream_ollama_api'`):**
   - Satır 521 (`httpx.post`), satır 541 (`main_vm.jobs_vm.worker`), satır 607 (`main_vm.query_vm.assistant_service`) ve satır 708 (`main_vm.engine.provider`) üzerindeki `monkeypatch.setattr` çağrıları IDE'nin `Unresolved reference` üretmeyeceği şekilde (ör. `monkeypatch.setattr("httpx.post", ...)` ve nesne metodlarında yardımcı fonksiyon veya tam nitelikli hedef / `type(...)` üzerinden) düzenlenmelidir.
8. **`tests/test_pdf_date_policy.py` (1 Hata — `Unresolved reference 'datetime'`):**
   - Satır 352'de `monkeypatch.setattr(pdf_mod, "datetime", _FixedDatetime2027)` çağrısı `monkeypatch.setattr("services.pdf_export_service.datetime", _FixedDatetime2027)` olarak yazılmalıdır.
9. **`tests/test_phase4_qdrant.py` (14 Hata — 13 adet `monkeypatch.setattr` `Unresolved reference` + 1 adet `Unresolved reference 'Any'`):**
   - Dosya başındaki `typing` importuna `Any` eklenmelidir (Satır 1683'teki `dict[str, Any]` için).
   - Satır 59, 160, 236, 261, 436, 453, 532, 535, 565, 570, 651, 652 ve 989'daki `monkeypatch.setattr(engine.ollama, ...)` çağrıları IDE'nin `Unresolved reference` hatası vermeyeceği şekilde düzenlenmelidir.
10. **`tests/test_stage1_response_contract.py` (16 Hata — 15 adet `monkeypatch.setattr` `Unresolved reference` + 1 adet `Cannot use unhashable type ... as a dict key`):**
    - Satır 626'da `{str(wb["Özet"].cell(r, 1).value): wb["Özet"].cell(r, 2).value ...}` kullanılarak OpenPyXL `cell.value` unhashable key hatası giderilmelidir.
    - Satır 134, 153, 177, 206, 226, 245, 266, 331, 543, 544, 554, 559, 569, 575 ve 773'teki `monkeypatch.setattr` çağrıları IDE'nin `Unresolved reference` hatası vermeyeceği şekilde düzenlenmelidir.

---

### 2. Tüm Modellerde Otomatik Genişleyen Uzunluk-Bağlam Sınırının (`num_ctx` & `num_predict`) İyileştirilmesi
- `models/provider_model.py` ve `models/ollama_model.py` içinde her modelin desteklediği doğal maksimum bağlam penceresi (`max_context_length`) ve istem/çıktı ihtiyacına göre otomatik genişleyen bağlam-uzunluk yapısı kontrol edilip geliştirilmelidir:
  1. **Modelin Doğal Bağlam Kapasitesini (`/api/show` + Bellek Önbelleği) Sorgulama:**
     - `OllamaModel.get_model_max_context(model_name: str) -> int` (veya `ProviderModel` içinde önbellekli yardımcı) eklenmelidir.
     - `/api/show` yanıtındaki `model_info` sözlüğünde yer alan `*.context_length` (ör. `qwen35moe.context_length: 262144`, `qwen3.context_length: 40960` veya `131072`) değerini okuyup bellek içi önbellekte (`_model_ctx_cache`) tutmalıdır.
     - Eğer `/api/show` erişilemezse veya test ortamındaysa model ailesine göre güvenli varsayılan üst sınır (`qwen3.6` / `35b-a3b` -> `262144`, `qwen3` / `qwen3.5` -> `131072`, diğerleri -> `65536`) kullanılmalıdır.
  2. **Otomatik Genişleyen Bağlam (`num_ctx`) ve Çıktı (`num_predict`) Kademeleri:**
     - `ProviderModel._resolve_ollama_runtime()` içinde:
       - İstem uzunluğu (`prompt_chars`), düşünme modu (`allow_think`), çok adımlı görev (`multi_step`) ve `min_ctx` dikkate alınarak ihtiyaç duyulan bağlam (`target_ctx = max(floor_ctx, needed_tokens)`) hesaplanırken kademeler `(8192, 16384, 32768, 65536, 131072, 262144)` olarak modelin desteklediği üst sınıra (`max_model_ctx`) kadar otomatik genişleyebilmelidir!
       - `qwen3.6` / `35b-a3b` hibrit MoE modellerinde taban bağlam (`floor_ctx`) `65536` (64K) olmalı; eğer istem/belge boyutu 64K'yı da aşarsa model 256K desteklediği için otomatik olarak `131072` veya `262144` kademesine genişleyebilmelidir.
       - Diğer tüm modellerde (`qwen3:8b`, `qwen3.5:4b`, `qwen3:4b-instruct` veya HuggingFace'ten yeni indirilen herhangi bir GGUF modelinde) mevcut `8192 -> 16384 -> 32768 -> 65536` otomatik büyüme davranışı korunmalı, istem 64K'yı aşarsa ve modelin doğal `context_length` kapasitesi izin veriyorsa `131072` / `262144` kademesine kadar otomatik büyüyebilmelidir.
       - Bağlam penceresi büyüdükçe (`num_ctx >= 32768` veya `>= 65536`) uzun belge/şartname çıktılarının yarım kalmaması için `num_predict` (eğer `ISTANBULZEMIN_OLLAMA_NUM_PREDICT` ortam değişkeniyle sabitlenmemişse) otomatik olarak ölçeklenmeli (ör. `num_ctx >= 65536` iken `max(num_predict, 8192)` veya `12288`) ve `OllamaModel.generate_structured_json()` da sabit `16384` yerine istem uzunluğuna göre otomatik genişleyen `num_ctx` hesaplamasını kullanmalıdır.
       - Not: Mevcut birim testlerindeki (`test_auto_scaling_num_ctx_and_timeout` vb.) `8192`, `16384`, `32768`, `65536` beklentileri birebir geçmeye devam etmelidir.

---

### 3. HuggingFace Linki (veya Ollama Model Adı) Vererek Sisteme Yeni Model Yükleme ve Model Kaldırma Özelliği
Kullanıcı istediği zaman bir **HuggingFace linki** (veya model kodu) vererek `D:\SourceFiles\models` altına yeni model indirebilmeli ve istediği zaman kurulu bir modeli sistemden kaldırabilmelidir:

1. **HuggingFace Link ve Model Referansı Çözümleyici (`normalize_model_pull_reference(raw_input: str) -> str`):**
   - Kullanıcı aşağıdaki formatlardan herhangi birini girdiğinde sistem bunu Ollama'nın doğrudan indirebileceği geçerli model referansına dönüştürmelidir:
     - Tam HuggingFace URL'si (quantization etiketli veya dosya bağlantılı):
       - `https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M` -> `hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M`
       - `https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF` -> `hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF`
       - `https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF/blob/main/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf` (veya `/resolve/main/...-<QUANT>.gguf`) -> dosya adından quantization etiketini (`UD-Q4_K_XL`, `Q4_K_M`, `Q8_0` vb.) ayıklayarak `hf.co/unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q4_K_XL`
     - `hf.co/kullanici/repo` veya `hf.co/kullanici/repo:Q4_K_M` -> olduğu gibi korunur.
     - `ollama run hf.co/...` veya `ollama pull ...` veya `llama-server -hf ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M ...` gibi komut satırı yapıştırıldığında içindeki HuggingFace / Ollama model referansı otomatik ayıklanır!
     - Standart Ollama model adı (`qwen3.5:9b`, `qwen3.6:35b-a3b` vb.) -> olduğu gibi korunur.

2. **Backend (OllamaModel, MainViewModel ve FastAPI Uç Noktaları):**
   - `models/ollama_model.py`:
     - `normalize_model_pull_reference(raw_ref: str) -> str`
     - `pull_model(raw_ref: str, stream: bool = False)` / `stream_pull_model(raw_ref: str) -> Iterator[dict[str, Any]]`:
       - Yerel Ollama `POST /api/pull` uç noktasını (`{"model": normalized_ref, "stream": True}`) kullanarak modeli `D:\SourceFiles\models` içerisine indirir ve ilerleme yüzdesini (`status`, `completed`, `total`, `percent`, `model`) canlı (NDJSON stream veya senkron) döndürür.
       - Not: Eğer çalışan Ollama servisi `OLLAMA_NO_CLOUD=1` nedeniyle `hf.co/...` veya `registry.ollama.ai` üzerinden `pull` isteğini reddederse ya da Ollama servislerde `OLLAMA_NO_CLOUD=1` yalnızca `:cloud` modelleri içinse, `pull` işleminin sorunsuz çalışması için başlatıcılarda (`main.py`, `antigravity.bat`, `scripts/start_local_ollama.ps1`) veya `pull_model` içinde `ollama.exe pull <model>` alt sürecinde `OLLAMA_NO_CLOUD=0` ve `OLLAMA_MODELS=D:\SourceFiles\models` ortamıyla indirme desteklenmelidir! (Bulut model engeli zaten Python katmanında `"cloud" in model.lower()` kontrolüyle kesin olarak korunmaktadır.)
     - `delete_model(model_name: str) -> dict[str, Any]`:
       - Yerel Ollama `DELETE /api/delete` (`{"model": model_name}`) çağrısıyla (veya `ollama.exe rm <model_name>`) modeli `D:\SourceFiles\models` içinden siler.
       - Eğer silinen model o anki `active_model` (`provider.ollama_model` / `ollama.llm_model`) ise, kalan kurulu modellerden ilkini otomatik olarak yeni aktif model seçer.
   - `views/web_view.py`:
     - `POST /api/models/local/pull`: Senkron veya NDJSON akışlı (`POST /api/models/local/pull/stream`) model indirme uç noktası (`{"reference": "..."}`).
     - `DELETE /api/models/local/{model_name:path}` (veya `POST /api/models/local/delete` `{"model": "..."}`): Kurulu yerel modeli kaldırma uç noktası.
     - `GET /api/models/local` ve `OllamaModel.list_local_llm_models()` çıktısında her model için `max_context` (veya `context_length`) bilgisi de yer almalıdır.

3. **Web Arayüzü (`views/templates/index.html`, `views/static/dashboard.js`, `views/static/dashboard.css`):**
   - Kullanıcı web arayüzünde (hem Sohbet/Kaynak Araştırma ekranındaki model seçicinin yanındaki **"Modelleri Yönet"** butonundan hem de Genel Bakış / Derin Analiz panelinden erişilebilen temiz bir **Yerel Model Yönetimi** kartı/penceresi üzerinden):
     1. **HuggingFace Linki veya Model Adı ile Yeni Model Yükleme:**
        - Metin kutusu (Örn: `https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M` veya `hf.co/...` veya `qwen3.5:9b`) ve **"Modeli İndir / Ekle"** butonu.
        - İndirme sırasında canlı ilerleme çubuğu / durum metni (`İndiriliyor... %45 (10.2 GB / 22.6 GB)`).
        - İndirme tamamlandığında model listesinin (`local-model-select` ve `jobs-model-select`) otomatik güncellenmesi ve yeni modelin hemen seçilebilir olması.
     2. **Kurulu Modelleri Listeleme ve Kaldırma:**
        - Kurulu yerel modellerin adı, boyutu (`GB`), parametre/quantization bilgisi, doğal/aktif bağlam sınırı ve yanında **"Kaldır (Sil)"** butonu (onay sorusuyla birlikte).
        - Kaldır butonuna basıldığında `/api/models/local/delete` çağrısıyla modelin silinmesi ve arayüzdeki model listelerinin anında güncellenmesi.

## Kapsam ve etkilenen dosyalar

- `models/catalog_model.py` (`Sequence` importu)
- `services/answer_validation.py` (`import sqlite3`)
- `views/static/terrain.svg` (yeni SVG dosyası) ve `views/static/dashboard.css` (`url('terrain.svg')` + model yönetimi stilleri)
- `tests/test_assistant_stream_pdf.py`, `tests/test_audit_regressions.py`, `tests/test_bulk_research_and_verified_excel.py`, `tests/test_faz9_dashboard.py`, `tests/test_pdf_date_policy.py`, `tests/test_phase4_qdrant.py`, `tests/test_stage1_response_contract.py` (JetBrains IDE `get_file_problems` 47 ERROR kaydının tamamının sıfırlanması)
- `models/ollama_model.py` (`normalize_model_pull_reference`, `get_model_max_context`, `pull_model`, `stream_pull_model`, `delete_model`, `generate_structured_json` otomatik bağlam ölçekleme)
- `models/provider_model.py` (`_resolve_ollama_runtime` tüm modellerde doğal `context_length` sınırına kadar otomatik genişleyen `num_ctx` ve `num_predict`)
- `viewmodels/main_viewmodel.py` (`pull_local_model`, `stream_pull_local_model`, `delete_local_model`)
- `views/web_view.py` (`/api/models/local/pull`, `/api/models/local/pull/stream`, `/api/models/local/delete`)
- `views/templates/index.html` ve `views/static/dashboard.js` (HuggingFace linkiyle model yükleme + ilerleme göstergesi + kurulu modeli kaldırma arayüzü)

## Kabul ölçütleri

1. **JetBrains IDE Commit Kontrolünde Sıfır Hata (`0 errors`):**
   - Değiştirilen/eklenen tüm proje dosyalarında JetBrains IDE `get_file_problems --errorsOnly true` kontrolü çalıştırıldığında **0 ERROR** dönmelidir (önceki 47 hatanın tamamı giderilmiş olmalıdır).
2. **Tüm Modellerde Otomatik Genişleyen Bağlam-Uzunluk Sınırı:**
   - `ProviderModel._resolve_ollama_runtime()` hem standart modellerde (`8192 -> 16384 -> 32768 -> 65536 -> 131072 -> 262144`) hem de MoE/HuggingFace modellerinde modelin doğal `context_length` kapasitesine ve istem/çıktı uzunluğuna göre otomatik genişlemelidir.
   - Mevcut `test_auto_scaling_num_ctx_and_timeout` testi ve yeni yüksek bağlam (`131072` / `262144`) genişleme testleri hatasız geçmelidir.
3. **HuggingFace Linkiyle Model Yükleme ve Model Kaldırma:**
   - `normalize_model_pull_reference()` fonksiyonu tam HuggingFace URL'lerini (`https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M`, `/blob/main/...gguf`, `llama-server -hf ...`), `hf.co/...` referanslarını ve Ollama model adlarını doğru çözümlemelidir.
   - `/api/models/local/pull`, `/api/models/local/pull/stream` ve `/api/models/local/delete` uç noktaları çalışmalı; web arayüzünde HuggingFace linki girerek model indirme ve kurulu modeli kaldırma bileşenleri yer almalıdır.
4. **Testlerin Geçmesi:**
   - Düzenlenen tüm test dosyaları ve yeni eklenen birim testleri `pytest` ile hatasız geçmelidir.

## Test senaryoları

- JetBrains IDE `get_file_problems` kontrolü ile 47 hatanın 0'a indiğinin doğrulanması.
- `.\.venv\Scripts\python.exe -m pytest tests/test_models_dir_resolution.py tests/test_assistant_stream_pdf.py tests/test_faz9_dashboard.py tests/test_audit_regressions.py tests/test_pdf_date_policy.py tests/test_stage1_response_contract.py -q`

## Antigravity’ye gönderilecek mesaj

> İstanbulzemin projesinde `koordinasyon/005-GOREV.md` dosyasını oku ve uygula. JetBrains commit kontrolündeki 47 hatayı gider, tüm modellerde otomatik genişleyen bağlam-uzunluk sınırını iyileştir ve HuggingFace linkiyle yeni model yükleme / kaldırma özelliğini (backend + web arayüzü + testler) ekle. Yaptığın değişiklikleri ve test sonuçlarını `koordinasyon/005-RAPOR.md` dosyasına kaydet. Sonunda Halit’in Şef’e göndereceği inceleme mesajını ver.
