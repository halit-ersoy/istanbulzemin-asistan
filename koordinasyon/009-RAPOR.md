# 009 · İndeksleme Sırasında Arşiv Ekranı, Sohbet Silme ve Güvenli Kapanış Raporu

## 1. Özet

[`koordinasyon/009-GOREV.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/009-GOREV.md) kapsamındaki tüm maddeler geçici (`tmp_path` / `:memory:`) katalog ve Qdrant dizinleri üzerinde yeniden üretildi, kök nedenler giderildi, önce/sonra kilit süreleri ölçüldü, gerçek Windows alt sürecinde tek ve çift kapanış sinyali ile yeniden başlatma toparlaması doğrulandı ve regresyon paketleri çalıştırıldı.

Canlı pilot veritabanı ([`work/iz-test-eg2.db`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.db), son değişiklik `2026-11-25T15:09:30.909416`, `3.394.117.632` bayt, `2.796` aktif belge, `123.821` parça) ve canlı gömülü Qdrant koleksiyonu ([`work/iz-test-eg2.qdrant`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.qdrant), son değişiklik `2026-11-25T14:50:32.529443`, `158.324` nokta) **salt okunur incelendi ve kesinlikle değiştirilmedi**.

---

## 2. Kök Nedenler ve Bağımsız Yeniden Üretimden Farklar

1. **Durum GET yolundaki gizli yazma (`GET /api/archive/operations`):**
   - [`ArchiveOpsViewModel.get_operations_overview`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/archive_ops_viewmodel.py) her çağrıda `self.watcher.sync_allowed_roots_to_sources(cat)` üzerinden `upsert_archive_source(...)` (`INSERT INTO archive_sources ...`) çalıştırıyordu.
   - Bu yüzden harici bir SQLite bağlantısı `BEGIN IMMEDIATE` kilidi tuttuğunda salt okunur olması gereken arşiv ekranı yoklaması bile yazma kilidine çarpıp `500` üretiyordu.
2. **İndeksleme sırasında uzun SQLite yazma kilidi (`1.827,7 ms`):**
   - [`IngestionService.ingest_file`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/ingestion_service.py), [`CatalogModel.atomic`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py) bloğu açıkken profil embedding üretimi (`build_and_save_hierarchy` -> Ollama) ve Qdrant yazımını (`_stage_doc_to_vector_store` -> `upsert_points` + doğrulama) yürütüyordu.
   - Bağımsız yeniden üretimdeki sabit `150 ms` `busy_timeout` ile gözlenen kilit çarpışmasına ek olarak, gerçek iş yükünde yavaş Ollama embedding veya yavaş Qdrant yazımı sırasında SQLite `BEGIN IMMEDIATE` kilidi saniyeler boyunca tutulduğu için sohbet silme/oluşturma istekleri gereksiz yere bekliyordu.
3. **Sohbet silme ve akış/görev iptali yarışı:**
   - Kilit uzun sürdüğünde `DELETE /api/chats/{session_id}` jenerik `500` dönüyordu.
   - Aktif akış varken silme istendiğinde `task_runs` ve akış `cancel_event`'leri toplu koordine edilmiyordu; geciken `_finalize_chat_turn` / `append_chat_message` çağrıları silinmiş bir sohbet kimliğini tekrar yazabiliyordu.
   - Arayüzde `deleteChatSession()` içinde silme başarısız olduğunda dahi sohbet listesi/durumu tutarsızlaşma riski taşıyordu; sekme/otomatik yoklamalarda ise `refreshArchiveOperations()` çakışan paralel çağrılara karşı korumalı değildi.
4. **Kapanışta `uvicorn.Server` sinyal çatışması ve zaman damgasız bekleme:**
   - Windows'ta `uvicorn.Server.capture_signals()` içindeki varsayılan `handle_exit` davranışı 2. `Ctrl+C` geldiğinde `force_exit` veya `signal.raise_signal` tetikleyerek `finally: vm.close()` içindeki aktif yazıcı/OS kilidi temizliğini kesintiye uğratabiliyordu.
   - İlk entegrasyonda `uvicorn.Server` için geçersiz `install_signal_handlers` özniteliği çağrıldığı için gerçek alt süreç testinde `AttributeError` yakalandı ve `capture_signals` + erken kalkan handler düzeltmesiyle giderildi.

---

## 3. Uygulanan Değişiklikler ve Değişen Dosyalar

| Dosya | Değişiklik Özeti |
|---|---|
| [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py) | `CatalogBusyError` (`DatabaseBusyError` takma adı) ve `is_sqlite_lock_error`; `atomic(label=...)` + `get_write_lock_telemetry()` (wait/hold ms telemetrisi); `deleted_chat_sessions` mezar taşı (tombstone) tablosu + `create_chat_session`/`append_chat_message` koruması (`ignored_deleted=True`); sınırlı yeniden denemeli `delete_chat_session(..., retry_budget_sec=0.8)` ile `task_runs` iptali; iki aşamalı `stage_document_version` / `commit_staged_document_version` / `cleanup_staged_document_version` ve `recover_interrupted_archive_runs_and_queue()` içinde yetim `staging` satırı temizliği. |
| [`services/document_profile_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/document_profile_service.py) | `prepare_hierarchy_payload()` ile Ollama embedding çağrılarının SQLite `atomic` dışında hazırlanması ve `build_and_save_hierarchy(..., precomputed=...)` desteği. |
| [`services/ingestion_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/ingestion_service.py) | `ingest_file()` akışı ayrıştırıldı: kilitsiz çıkarım + embedding + hiyerarşi hazırlığı → Mikro-Tx 1 (`ingest_stage_catalog`) → kilitsiz `_stage_doc_to_vector_store(defer_catalog_writes=True)` → Mikro-Tx 2 (`ingest_commit_version`) / hata halinde staging geri alma → `_publish_and_cleanup_vector_version()`. `006`/`phase012` `searchable_version_id`, `FTS5`, `vector_cleanup_jobs` ve yeniden deneme garantileri korundu. |
| [`services/archive_watcher_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/archive_watcher_service.py) | `build_readonly_sources_snapshot()` (SELECT-only + kaydedilmemiş `allowed_roots` için sanal görünüm); diff-duyarlı `sync_allowed_roots_to_sources()`; `request_stop()`, `describe_active_work()`, `_active_job_info`, yeni tarama/uzlaştırma reddi (`WorkerLockConflictError`), ISO zaman damgalı durdurma/bırakma günlükleri ve etkin yazıcı çıkmadan `_os_lock_handle` bırakılmaması. |
| [`viewmodels/archive_ops_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/archive_ops_viewmodel.py) | `get_operations_overview()` salt okunur `build_readonly_sources_snapshot()` kullanır ve `write_lock_telemetry` alanını döndürür. |
| [`viewmodels/main_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/main_viewmodel.py) | `sync_allowed_roots_to_sources()` yalnızca başlangıç ve profil yenileme gibi yazmaya yetkili akışlara taşındı. |
| [`services/task_registry_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/task_registry_service.py) | Oturum bazlı canlı iptal olay kayıtları (`register_session_cancel_event`, `unregister_session_cancel_event`, `cancel_session_events`). |
| [`viewmodels/query_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/query_viewmodel.py) | `delete_chat_session()` içinde katalog silme + oturum iptal olaylarını tetikleme; `_finalize_chat_turn()`, `stream_ask()` ve `stream_assistant()` yollarında tombstone kontrolü. |
| [`views/web_view.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/web_view.py) | `DELETE /api/chats/{session_id}` kilit hatasında `503` + `Retry-After: 2` (`error_code="database_busy"`, `retryable=True`), kilit dışı SQLite hatasında `500`, zaten silinmişse `404`. |
| [`views/templates/index.html`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/templates/index.html) & [`views/static/dashboard.js`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/static/dashboard.js) | `#ops-refresh-meta` son başarılı ölçüm zaman damgası; `opsState` (`inFlight` + `queuedRefresh`) ile çakışmasız yoklama ve geçici hatada önceki veriyi koruma; `deleteChatSession()` içinde silme onayı gelmeden UI'yı temizlememe, `503`/`Retry-After` uyarısı ve `404` iki-sekme uyumu. |
| [`main.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/main.py) | `uvicorn.Config` + `uvicorn.Server` ile `capture_signals`/`handle_exit` kalkanı; `SIGINT`/`SIGTERM`/`SIGBREAK` sinyalleri için başlangıçtan kapanış sonuna kadar sinyal sayacı, ISO zaman damgalı günlükler, `watcher.request_stop()`, 2. kesmede zorla öldürmeme (`force_exit = False`). |
| [`tests/test_lock_shutdown_concurrency_009.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_lock_shutdown_concurrency_009.py) | *(Yeni)* Bölüm 1–5 kabul ve Windows alt süreç test paketi (9 test). |

---

## 4. Önce / Sonra Ölçümleri (Geçici Katalog & TestClient)

### Senaryo 1 (`REPRO_1`): Harici SQLite Bağlantısı `BEGIN IMMEDIATE` Kilidi Tutarken API Davranışı

| İşlem / Uç Nokta | Önce (`busy_timeout=150 ms` deneyinde) | Sonra (Düzeltme Sonrası) |
|---|---|---|
| `GET /api/archive/operations` | `500` (`234,6 ms`, SQL izi `INSERT INTO archive_sources (`) | **`200 OK` (`16,37 ms`, yazma SQL sayısı: `0`)** |
| `GET /api/archive/sources` | — | **`200 OK` (`4,11 ms`, yazma SQL sayısı: `0`)** |
| `GET /api/status` | — | **`200 OK` (`348,60 ms`, yazma SQL sayısı: `0`)** |
| `DELETE /api/chats/{id}` (kısa kilit ~`0,22 s` < `0,8 s`) | Kilit aşımında `500` | Sınırlı yeniden denemeyle **`200 OK`** |
| `DELETE /api/chats/{id}` (kalıcı kilit >`0,8 s`) | `500` (`232,8 ms`) | **`503` + `Retry-After: 2` (`880,92 ms`, `error_code="database_busy"`, oturum korundu)** |
| `DELETE /api/chats/{id}` (`ROLLBACK` sonrası tekrar) | `200` | **`200 OK` (`4,84 ms`)**, yinelenen 2. istek **`404`** |
| `DELETE /api/chats/{id}` (kilit dışı `sqlite3.DatabaseError`) | — | **`500`** (yanlışlıkla `503` olarak sınıflanmadı) |

### Senaryo 2 (`REPRO_2`): Yavaş Embedding (`0,5 s × 2`) + Yavaş Qdrant Yazımı (`0,8 s`) Sırasında Yazma Kilidi Süresi

| Ölçüt | Önce | Sonra | İyileşme |
|---|---|---|---|
| Toplam `ingest_file()` süresi | `2.342,1 ms` | `2.369,6 ms` | Aynı iş yükü |
| Tek SQLite `atomic()` azami kilit tutuşu (`max_hold_ms`) | **`1.827,7 ms`** | **`2,92 ms`** (`ingest_stage_catalog`) | **~626× kısalma (%99,84 azalma)** |
| Ortalama işlem tutuşu (`avg_hold_ms`) / beklemesi (`max_wait_ms`) | — | `avg_hold_ms = 0,81 ms`, `max_wait_ms = 0,16 ms` | Milisaniye altı |
| İndeksleme sürerken eşzamanlı `DELETE /api/chats/{id}` | `OperationalError: database is locked` (`262,5 ms`) | **`200 OK` (`4,98 ms`)** | Bloklanmadan başarılı |

> Yavaş Qdrant yazımı (`0,25 s/belge`) ile 3 belgeli tarama sırasında paralel çoklu `GET /api/archive/operations` yoklamaları (`test_009_part2_multipoll_operations_progress_during_slow_qdrant_scan`) her turda `200 OK` ve `0` yazma SQL'i ile `processed_files` ilerlemesinin `3`'e ulaştığını doğrulamıştır.

---

## 5. Windows Gerçek Alt Süreç Ctrl+C / SIGBREAK ve Yeniden Başlatma Sonuçları

[`test_009_part4_windows_subprocess_single_double_ctrl_c_and_restart_recovery`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_lock_shutdown_concurrency_009.py) testi canlı pilot veritabanından tamamen yalıtılmış geçici dizinde (`ISTANBULZEMIN_DB_PATH`, `ISTANBULZEMIN_QDRANT_PATH`, `ISTANBULZEMIN_ARCHIVE_ROOTS`) gerçek `main.py` sürecini başlatıp doğrulamıştır:

1. **Tek `CTRL_BREAK_EVENT` (`SIGBREAK`):**
   - `Kapatma sinyali (#1, ...)` ve `Güvenli kapanış tamamlandı` günlükleri ISO zaman damgasıyla yazıldı; süreç **`0` çıkış kodu** ile kapandı ve `.ingest.worker.lock` dosyası serbest bırakıldı.
2. **Aktif yazıcı sürerken art arda 2 `CTRL_BREAK_EVENT` (`0,2 s` arayla):**
   - Gerçek alt süreç çıktısı örneği:
     ```text
     [2026-11-25T15:20:25+03:00] Kapatma sinyali (#1, SIGBREAK) alındı; yeni iş kabulü durduruluyor, etkin yazıcı bekleniyor (dosya=alt_surec_belge.txt, run_id=-, queue_id=1; iş parçacıkları=iz-archive-poll,iz-ingest-worker)...
     [2026-11-25T15:20:25+03:00] Sunucu kapanış temizliği başlatıldı (aktif yazıcı ve kilidin serbest bırakılması bekleniyor)...
     [2026-11-25T15:20:25+03:00] İkinci kapatma sinyali (#2, SIGBREAK) alındı; aktif yazıcı güvenli çıkışını tamamlarken zorla kesme uygulanmıyor (dosya=alt_surec_belge.txt, run_id=-, queue_id=1; iş parçacıkları=iz-ingest-worker).
     [2026-11-25T15:20:27+03:00] Güvenli kapanış tamamlandı; katalog ve yazıcı kilidi temiz bırakıldı.
     ```
   - `1,8 s` süren etkin yazıcı (`WRITER_STARTED` → `WRITER_FINISHED`) zorla kesilmeden tamamlandı, yeni iş kabulü kapatıldı (`WorkerLockConflictError`), süreç **`0` kodu** ile çıktı.
3. **Kesinti sonrası yeniden başlatma toparlaması:**
   - Yarıda kalmış keşif (`run_crash_009`, `discovery_complete=0`) ve yetim `vector_status='staging'` sürüm kayıtları yeniden başlatmada `recover_interrupted_archive_runs_and_queue()` tarafından sırasıyla `interrupted` durumuna ve temiz duruma getirildi; `v2` başarısızlığında yayımlanmış `v1` (`searchable_version_id`) korundu.

---

## 6. Qdrant Gömülü Kapasite Uyarısı (Ayrı Rapor — Pilot Taşınmadı)

- **Mevcut mod:** Yerel gömülü disk Qdrant (`mode = "embedded"`), konum [`work/iz-test-eg2.qdrant`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.qdrant) (`collection/istanbulzemin_archive_eg2_d768/storage.sqlite`).
- **Ölçülen yük (salt okunur kontrol):**
  - Nokta sayısı: **`158.324` nokta** (`points` tablosu)
  - Gömülü Qdrant dosya boyutu: **`1.312.595.968` bayt (~1,31 GB / ~1,22 GiB)**
  - Embedding modeli & boyutu: **`embeddinggemma-2:270m` (`768` boyut)**
  - Katalog boyutu ([`work/iz-test-eg2.db`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.db)): **`3.394.117.632` bayt (~3,39 GB)**, `2.796` aktif belge, `123.821` parça
- **Değerlendirme:** Gömülü Qdrant istemcisi `20.000` nokta üzerinde yerel depolama performans/bellek uyarısı vermektedir; mevcut pilot bunun **~7,9 katı** seviyesindedir (`158.324` nokta).
- **Mevcut destek ve ayrı geçiş önerisi:**
  - [`services/vector_store_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/vector_store_service.py) içinde `ISTANBULZEMIN_QDRANT_URL` ile yerel HTTP Qdrant sunucusu (`mode = "remote"`) desteği halihazırda mevcuttur (`test_009_part5` ile doğrulandı).
  - 400 GB tam arşiv öncesi ayrı bir bakım görevinde yerel bir Qdrant sunucusu (`http://127.0.0.1:6333`) ayağa kaldırılıp verilerin kontrollü anlık görüntü (snapshot/re-index) ile bu sunucuya taşınması ve `ISTANBULZEMIN_QDRANT_URL=http://127.0.0.1:6333` ile çalıştırılması önerilir. Bu görev kapsamında canlı koleksiyona dokunulmamıştır.

---

## 7. Test ve Doğrulama Komutları

### Sözdizimi Kontrolü
```powershell
.\.venv\Scripts\python.exe -c "import py_compile; ..."
```
- 11 değiştirilen/eklenen Python dosyası hatasız derlendi (`PY_COMPILE_OK: 11`).

### Kabul ve Regresyon Paketleri (Birleşik Koşum)
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_lock_shutdown_concurrency_009.py tests/test_archive_watcher_and_progress.py tests/test_phase012_acceptance.py tests/test_recovery.py tests/test_session_continuity.py tests/test_faz9_dashboard.py tests/test_stream_hang_and_followup.py tests/test_person_list_field_table_008.py -q
```
- Sonuç: **`89 passed in 79.24s (0:01:19)`** (sıfır hata).
- Kapsanan paketler: `009` eşzamanlılık/kilit/Ctrl+C/kurtarma (`9`), `006` arşiv izleme (`18`+ test), `phase012`, `recovery`, `session_continuity`, `faz9_dashboard`, `stream_hang_and_followup`, `008` kişi alan tablosu.

---

## 8. `009-INCELEME.md` Düzeltmeleri (İki Bağlantı Sohbet Silme & Qdrant Çökme Kurtarma)

[`koordinasyon/009-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/009-INCELEME.md) içindeki iki bulgu geçici (`tmp_path`) katalog ve disk Qdrant üzerinde yeniden üretildi, veritabanı düzeyi/kalıcı kurtarma düzeltmeleri uygulandı ve yeni regresyonlarla doğrulandı. Canlı [`work/iz-test-eg2.db`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.db) (`3.394.117.632` bayt, `2026-11-25T15:09:30.909416`) ve [`work/iz-test-eg2.qdrant`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.qdrant) (`1.312.595.968` bayt, `2026-11-25T14:50:32.529443`) bu koşum boyunca da salt okunur kaldı ve hiç değiştirilmedi.

### Bulgu 1 · İki Bağımsız SQLite Bağlantısında Silinen Sohbetin Geciken Yazıyla Geri Gelmesi

- **Kök Neden:** `isolation_level=None` kullanan `CatalogConnection` üzerinde [`create_chat_session`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py), [`append_chat_message`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py), [`rename_chat_session`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py), [`update_auto_chat_title`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py) ve [`update_chat_message_cards`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py) yalnızca bağlantı içi Python kilidi (`_write_lock`) tutuyor, SQLite düzeyinde `BEGIN IMMEDIATE` yazma işlemi başlatmıyordu. İki ayrı `CatalogModel` bağlantısı arasında mezar taşı kontrolü ile `INSERT INTO chat_sessions`/`chat_messages` arasına `delete_chat_session()` girebiliyordu.
- **Uygulanan Çözüm ([`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py)):**
  - Tüm sohbet yazma yolları [`atomic`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L1101) (`BEGIN IMMEDIATE`) kapsamına alınarak mezar taşı kontrolü + oturum okuma/oluşturma + mesaj yazma atomik tek yazma işlemi haline getirildi.
  - Veritabanı şemasına `trg_prevent_deleted_chat_session_insert` ve `trg_prevent_deleted_chat_message_insert` `BEFORE INSERT` SQLite tetikleyicileri eklendi (`deleted_chat_session_tombstone`); `IntegrityError` yakalanarak güvenli `ignored_deleted=True` dönüşü sağlandı.
- **Önce / Sonra Sonuçları (Geçici `tmp_path` SQLite, İki Bağımsız `CatalogModel` Bağlantısı):**

| Deney / Sıralama | Önce (Kayıt Sayıları) | Sonra (Kayıt Sayıları) |
|---|---|---|
| `append_chat_message` (`FROM chat_sessions` öncesi izleme duraklatması) × `delete_chat_session` | `1` silinme kaydı, **`1` sohbet, `1` mesaj** (dirildi) | `1` silinme kaydı, **`0` sohbet, `0` mesaj** (`ignored_deleted=True`) |
| `append_chat_message` (`BEGIN IMMEDIATE` içindeyken silme yarışı) + açık kimlikle `create_chat_session` (2 sıralama) | — | Her iki sıralamada **`0` sohbet, `0` mesaj** (`test_009_part6`) |
| Doğrudan ham `sqlite3` `INSERT INTO chat_sessions` / `chat_messages` (silinmiş kimlik) | — | **`IntegrityError: deleted_chat_session_tombstone`** |
| Diğer aktif sohbet oturumuna mesaj yazma | — | Başarılı (`other_msgs = 1`, etkilenmedi) |

### Bulgu 2 · Çökme (`os._exit(42)`) Sonrası Qdrant `staging` Noktalarının Kalması ve Kurtarma Sürekliliği

- **Kök Neden:** `Micro-Tx 1` ve Qdrant `staging` yazımı sonrası `Micro-Tx 2` başlamadan süreç öldüğünde [`recover_interrupted_archive_runs_and_queue`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L7146) SQLite'taki `staging` satırlarını silerken silinmesi gereken `(doc_id, version_id, collection_name)` bilgisini kaybediyordu; Qdrant geçici olarak erişilemediğinde veya dosya yeniden indekslenmediğinde artık Qdrant noktaları sonsuza dek kalıyordu.
- **Uygulanan Çözüm:**
  - [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py): `document_versions.vector_collection` sütunu ve `ON DELETE CASCADE` bağı olmayan kalıcı `staged_vector_cleanups (doc_id, version_id, collection_name, status, ...)` tablosu eklendi. [`stage_document_version`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L2011) hedef koleksiyon adını (`_d8` vb.) kaydeder; [`_cleanup_staged_version_rows`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L2395) SQLite staging satırlarını silmeden önce aynı atomik işlem içinde temizlenecek sürüm+koleksiyon kaydını `staged_vector_cleanups` içine yazar. [`run_pending_staged_vector_cleanups`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L7083) ve [`recover_interrupted_archive_runs_and_queue`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L7146) etkin/`searchable_version_id` sürüme asla dokunmadan yalnızca yarım kalmış sürümü ve koleksiyonu temizler.
  - [`services/vector_store_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/vector_store_service.py): [`target_collection_for_dim`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/vector_store_service.py#L411), koleksiyon destekli [`count_doc_version_points`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/vector_store_service.py#L637) ve [`delete_doc_version`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/vector_store_service.py#L707) (`bool` dönüşlü) eklendi.
  - [`services/ingestion_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/ingestion_service.py), [`models/engine_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/engine_model.py) & [`services/archive_watcher_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/archive_watcher_service.py): `ingest_file` hedef koleksiyonu `Micro-Tx 1`'de saklar ve hata yolunda Qdrant silinemezse kalıcı kuyruğa yazar; Qdrant tekrar erişilebilir olduğunda [`EngineModel.__init__`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/engine_model.py#L65), [`recover_interrupted_archive_runs_and_queue`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L7146), [`IngestionService.run_pending_vector_cleanups`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/ingestion_service.py#L343) ve [`ArchiveWatcherService._run_vector_cleanup_pass`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/archive_watcher_service.py#L614) aynı dosyanın tekrar indekslenmesine bağlı kalmadan temizliği yürütür.
- **Önce / Sonra Sonuçları (Gerçek Çok Süreçli `os._exit(42)` Deneyleri):**

| Senaryo | Önce | Sonra (Kurtarma + Qdrant Kesinti/Açılış) |
|---|---|---|
| Revizyon `v2` (`os._exit(42)` sonrası anında kurtarma) | SQLite `v2`: `0`, Qdrant `v1`: **`3`**, `v2`: **`3`** (sahipsiz, toplam `6`), sonraki denemeler için sürüm bilgisi kayıp | SQLite `v2`: `0`, `staged_vector_cleanups`: `completed`, Qdrant `v1`: **`3`**, `v2`: **`0`** (toplam `3`) |
| İlk belge `v1` (`os._exit(42)`) → Açılış 1 (Qdrant erişilemiyor) → Açılış 2 (Qdrant erişilebilir, kaynak dosya silinmiş/tekrar indekslenmemiş) → Açılış 3 | — | Açılış 1: SQLite `v1`: `0`, `staged_vector_cleanups`: `1 pending` (`_d8`), Qdrant: `3`. Açılış 2: Qdrant `v1`: **`0`** (`total=0`, `completed`). Açılış 3: **`0` silme** (idempotent). |
| Revizyon `v2` (`os._exit(42)`) → Açılış 1 (Qdrant erişilemiyor) → Açılış 2 (Qdrant erişilebilir) → Açılış 3 | — | Açılış 1: SQLite `v1` aktif, `staged_vector_cleanups`: `1 pending (doc=1, ver=2)`, Qdrant `v1=3, v2=3`. Açılış 2: Qdrant **`v1=3, v2=0`** (`total=3`). Açılış 3: **`v1=3, v2=0`** (idempotent). |

### Kısa Kilit Davranışı ve Güncel 8 Paket Regresyon Sonucu (`009-INCELEME.md` Sonrası)

- Kısa kilit yeniden denemesi (`test_009_part3`): Kısa geçici kilit altında `DELETE /api/chats/{id}` **`200 OK`**, kalıcı kilitte **`503` + `Retry-After: 2`**, kilit dışı hatada `500` ve yinelenen silmede `404` korunmaktadır.
- `py_compile` (6 güncellenen dosya): Hatasız derlendi.
- `tests/test_lock_shutdown_concurrency_009.py`: **`11 passed in 28.38s`**.
- Sekiz paketin birleşik koşumu:
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_lock_shutdown_concurrency_009.py tests/test_archive_watcher_and_progress.py tests/test_phase012_acceptance.py tests/test_recovery.py tests/test_session_continuity.py tests/test_faz9_dashboard.py tests/test_stream_hang_and_followup.py tests/test_person_list_field_table_008.py -q
  ```
  - Sonuç: **`91 passed in 92.51s (0:01:32)`** (sıfır hata).

