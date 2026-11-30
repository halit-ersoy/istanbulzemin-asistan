# 006 · Uygulama ve Test Raporu

## Özet
`koordinasyon/006-GOREV.md` kapsamındaki üç aşama, çalışma ağacındaki bekleyen **005** değişiklikleri korunarak uygulandı ve doğrulandı (Yakup PC bağlantısı ile **007** GitHub commit/push adımları talep doğrultusunda sonraki aşamaya bırakıldı):

1. **Bölüm A — Arşiv İşlemlerini Görünür Kılma:**
   - **Çalışma araçları** altında ayrı **Arşiv işlemleri** görünümü (`data-view="archive-ops"`, `data-panel="archive-ops"`) eklendi; sohbet formu (`#query-form`) ayarlarla kirletilmedi.
   - İlk tarama (`initial_scan`), tek dosya güncellemesi (`file_update`), yeniden vektörleme (`vector_reindex`), derin analiz (`deep_analysis`) ve uzlaştırma (`reconcile`) ayrı etiketlendi.
   - Keşif sürerken bulunan dosya sayacı ve belirsiz (indeterminate) ilerleme çubuğu (`removeAttribute('value')`), envanter sabitlenince `tamamlanma %` ve `başarı %` ayrımı, parça sayısı bilindiğinde ayrı `vektör yazımı X/Y parça` çubuğu ve yalnızca ölçülmüş hız olduğunda ETA hesabı sağlandı.
   - **Katalog / FTS5**, **Qdrant / Embedding Profili** ve **Derin Analiz** durumları ayrıldı. **Vektörler hazır** etiketi; Qdrant kapalıyken, model/boyut/digest uyuşmazlığında, deterministik hash fallback'te, kısmi/hatalı veya eski **Ölçülmedi** kayıtlarda kesinlikle verilmez.
   - Mevcut senkron `POST /api/scan` ve CLI tarama sözleşmesi korundu; arayüz için arka plan çalışma kimlikli kalıcı akış (`POST /api/archive/scans`, `GET /api/archive/operations`, `GET /api/archive/runs/{run_id}`) eklendi ve yalnızca hafif özet uç noktası yoklandı (`/api/archive/documents` periyodik çekilmez).

2. **Bölüm B — Otomatik, Güvenilir Belge Alımı:**
   - Windows için `ctypes` tabanlı harici bağımlılıksız `ReadDirectoryChangesW` izleyicisi (`_WindowsReadDirWatcher`) ve UNC/desteksiz kökler için periyodik yoklama (`polling`) geri dönüşü eklendi.
   - Başlangıçta, çevrimdışı kaynağın geri gelmesinde ve periyodik aralıkta artımlı uzlaştırma (`reconcile_sources`) devreye alındı; küçük yerel dosyada olay algılama hedefi (`<10 sn`) canlı deneyde **0,261 sn** (tam vektörleme **1,348 sn**) olarak ölçüldü.
   - SQLite üzerinde `archive_sources` (`read_only=1`), `archive_runs`, `archive_run_files` ve `archive_ingestion_queue` kalıcı tabloları oluşturuldu; tek ağır işçi süreçler arası OS kilidi (`<db>.ingest.worker.lock`) ile korundu.
   - Geçici Office/tarayıcı/kopya dosyaları filtrelendi; olay birleştirme (`coalesce`), boyut/`mtime` kararlılık beklemesi, üstel geri çekilme (`_BACKOFF_SECONDS`), dosya bazında **Neden bekliyor?** ve **Tekrar dene** işlemleri eklendi.
   - `validate_archive_root_isolation()` ile arşiv köklerinin içine `work`, `exports`, `models`, `db`, `qdrant` yollarının girmesi engellendi; dosya bazlı kilit (`_get_file_lock`), embedding ortası SHA-256 doğrulaması ve atomik Qdrant yazımı/geri alımı ile eski sağlıklı sürüm korundu.
   - Çevrimdışı paylaşım koruması ile geçici kesintide eski kayıtların silinmesi önlendi; kesinti/yeniden başlatmada yarım kalan iş ve kuyruk kurtarması sağlandı.

3. **Bölüm C — Kurulabilir Teslim ve Güncel Kurulum Rehberi:**
   - `koordinasyon/006-YAKUP-KURULUM.md` rehberi doğrulanmış temiz paket listesi (~7,6 MB kaynak, açık hariç tutma listesi), Python `3.14.7` + `pip check`, taşınabilir Ollama (~2,11 GB), model deposu boyutları, **Arşiv işlemleri** doğrulama adımları ve oturum açılmadan çalışacak tek örnek (`-MultipleInstances IgnoreNew`) Windows Zamanlanmış Görev komutlarıyla güncellendi.

---

## Değiştirilen ve Eklenen Dosyalar

### Yeni Dosyalar
1. `services/archive_watcher_service.py` — `_WindowsReadDirWatcher`, `is_ignored_archive_path()`, `ArchiveWatcherService` (olay birleştirme, kararlılık beklemesi, `<db>.ingest.worker.lock`, tek ağır işçi kuyruğu, arka plan tarama ve çevrimdışı korumalı uzlaştırma).
2. `viewmodels/archive_ops_viewmodel.py` — `ArchiveOpsViewModel` (`get_operations_overview`, `start_background_scan`, `register_source`, `reconcile_sources`, `retry_queue_item`, `retry_failed_items`, `get_run_detail`).
3. `tests/test_archive_watcher_and_progress.py` — Deney 1–7 + vektör güvenlik kilidi, kök izolasyonu, sıfır/geç dosya ve parça sayaçlarını kapsayan 9 kapsamlı test.

### Güncellenen Dosyalar (005 Değişiklikleri Korunarak)
4. `models/settings_model.py` — `default_protected_runtime_paths()`, `validate_archive_root_isolation()`, `archive_roots(validate_isolation=...)`.
5. `models/schemas.py` — `SecurityPolicy.is_path_allowed()` içinde `Path(target_path).resolve()` ve kök çözünürlük uyumu.
6. `models/catalog_model.py` — `source_id` ve `vector_*` izleme sütunları, `archive_sources`, `archive_runs`, `archive_run_files`, `archive_ingestion_queue` tabloları, kurtarma ve `get_vector_verification_summary()` doğrulaması, `get_all_documents()` ek alanları.
7. `services/vector_store_service.py` — `upsert_points(..., progress_callback=...)` ile parça bazlı canlı yazım ilerlemesi.
8. `services/ingestion_service.py` — Dosya bazlı `_get_file_lock()`, embedding ortası SHA-256 doğrulaması, `stage_callback`, `source_id`, `require_vector_sync`, `enqueue_deep_jobs`, atomik Qdrant yazım/geri alım koruması ve `record_document_vector_status()`.
9. `viewmodels/scan_viewmodel.py` — Senkron `POST /api/scan` sözleşmesini korurken `archive_runs` ve kaynak son tarama zamanlarını kalıcı güncelleme.
10. `viewmodels/main_viewmodel.py` — `ArchiveOpsViewModel` entegrasyonu, `start_archive_automation()`, profil geçişi ve kapanışta izleyici yaşam döngüsü yönetimi.
11. `views/web_view.py` — `GET /api/archive/operations`, `POST /api/archive/scans`, `GET /api/archive/runs/{run_id}`, `GET/POST /api/archive/sources`, `POST /api/archive/sources/{source_id}/reconcile`, `POST /api/archive/watcher/reconcile`, `POST /api/archive/queue/{item_id}/retry`, `POST /api/archive/queue/retry-failed`.
12. `views/templates/index.html` — **Çalışma araçları → Arşiv işlemleri** gezinme düğmesi ve `#archive-ops` paneli (`#query-form` dokunulmadı).
13. `views/static/dashboard.js` — `renderArchiveOperations()`, `refreshArchiveOperations()`, keşif aşaması belirsiz çubuk, parça bazlı `vektör yazımı X/Y parça`, hafif yoklama (`1500/5000 ms`, etkin->boşta geçişinde tek `refresh()`, katalog tablosu yoklanmaz), saf DOM üretimi.
14. `views/static/dashboard.css` — `.ops-*` ilerleme, alt sistem kartları, kaynak/kuyruk tabloları ve `.tag.ok` / `.tag.warn` stilleri.
15. `main.py` — `build_app(start_watcher=..., validate_roots=...)` ve `--no-watcher` bayrağı; normal başlatmada izleyici varsayılan etkin.
16. `koordinasyon/006-YAKUP-KURULUM.md` & `koordinasyon/006-RAPOR.md` — Doğrulanmış kurulum rehberi ve 006 uygulama/test raporu.

---

## Kabul Deneyleri Matrisi (Canlı vs Sentetik Ayrımı)

| Deney | Yöntem Türü | Kanıtlanan Davranış ve Ölçüm |
|---|---|---|
| **1. İzole 10 belgeli ilk tarama (1 bozuk, 1 desteklenmeyen)** | **Canlı yerel + Sentetik** | **Canlı pilot (`run_851f5c50b8ff`):** 10 dosyalı geçici arşivde `10/10` işlendi (`6` yeni başarılı + `2` başlangıçta uzlaştırılmış değişmeyen + `1` atlanan `.dwg` + `1` bozuk `.pdf`), `completion_percent=100.0`, `success_percent=80.0`, `chunks_written=24/24`, `qdrant_verified=true`, `eta_measured=true`. **Sentetik (`test_deney1`):** Arayüz ve `/api/archive/operations` sayaçları birebir mutabık. |
| **2. Yeni belge bırakma (Tara düğmesine basmadan)** | **Canlı yerel + Sentetik** | **Canlı pilot:** `otomatik_eklenen_tuzla.txt` bırakıldı; `read_directory_changes` ile **0,261 sn** içinde kuyruğa alındı, extract + FTS5 + Ollama `embeddinggemma-2:270m` (`dim=768`, digest `c21dd30c...09bbbfd`) + gömülü Qdrant `3/3` nokta yazımı **1,348 sn** içinde tamamlandı (`run_7fd68c0e2455`, toplam Qdrant `27` nokta, `vectors_ready=true`). Canlı hibrit aramada yeni belge **#1 sıra** (`fts5+qdrant`, `vector_score=0.7915`) ve kaynak alıntısıyla döndü. **Sentetik (`test_deney2`):** Geçti. |
| **3. Yavaş kopya / geçici ad -> yeniden adlandırma** | **Sentetik** | `test_deney3_temp_file_filter_and_slow_copy_rename_stability`: `~$...docx`, `.tmp`, `.part`, `.crdownload` filtrelendi; büyüyen geçici dosya kararlı olmadan alınmadı; yeniden adlandırma sonrası tek kararlı sürüm sorguya girdi. |
| **4. Aynı dosyayı güncelleme + manuel tarama + yinelemeli olaylar** | **Sentetik** | `test_deney4_file_update_and_duplicate_manual_scan_single_active_version`: Eki dosya güncellemesi + eşzamanlı manuel tarama + yinelenen watcher olaylarında per-file lock + SHA-256 kontrolü ile tek aktif sürüm üretildi; eski içerik aktif aramadan düştü, sürüm geçmişi korundu. |
| **5. Arayüz yenileme / kapatıp açma ve worker kilidi** | **Sentetik** | `test_deney5_restart_recovery_and_single_worker_lock`: Yarıda kesilen `processing` / `running` kayıtları yeniden başlatmada kurtarıldı; ikinci worker süreç kilidi (`<db>.ingest.worker.lock`) ikinci işçiyi engelledi; çift teslim oluşmadı. |
| **6. İki UNC kaynağından birini çevrimdışı bırakma + geri bağlama** | **Sentetik (enjekte ağ kesintisi)** | `test_deney6_offline_unc_protection_and_multi_source_isolation`: Çevrimdışı kaynağın eski kayıtları silinmedi (`offline` işaretlendi), diğer kaynağın alımı devam etti; kaynak geri gelince `reconcile_sources` kaçırılan dosyayı kuyruğa aldı ve `reconnected_sources` listesinde bildirdi. |
| **7. Qdrant erişim hatasında mevcut sürüm koruma ve iyileşme** | **Sentetik (enjekte Qdrant hatası)** | `test_deney7_qdrant_failure_preserves_version_and_recovers_on_retry`: Yazım hatasında eski sağlıklı sürüm korundu (`rollback`), kuyruk öğesi `Neden bekliyor?` açıklamasıyla hata/bekleme aldı; Qdrant düzelince **Tekrar dene** ile tamamlandı. |
| **8. Yakup temiz kurulumu, ekran görüntüsü ve RAM/disk ölçümü** | **Canlı yerel geçici kurulum + Görsel** | Geçici kurulumda (`iz-portable-test-006`) temiz kaynak (~7,6 MB), `.venv` (`Python 3.14.7`, `pip check` temiz), `yakup-profil.json` ve Windows Zamanlanmış Görev (`-MultipleInstances IgnoreNew`) nesneleri doğrulandı. Canlı sunucuda Edge headless PNG ekran görüntüsü alındı (`archive_ops_live.png`). Tepe RAM: `191,13 MB` tek süreç max / `195,11 MB` ebeveyn+çocuk süreç toplam PeakWorkingSet64; geçici runtime indeks diski: `4,79 MB` (`5.026.225 bayt`). |

---

## Bu Aşamada Uzaktan Yapılmayanlar (Yakup PC ve 400 GB Arşiv)
- **Yakup PC'ye uzaktan bağlanılmadı:** SSH/RDP kurulumu, gerçek disk harfi/boş alanı, canlı SMB/UNC paylaşım izinleri, hizmet hesabıyla `OLLAMA_MODELS` paylaşım erişimi, `Register-ScheduledTask` ile gerçek oturumsuz görev başlatması ve `requirements-docling.txt` OCR ortamı Yakup PC kurulumu aşamasında yerinde doğrulanacaktır.
- **400 GB kurumsal arşiv ve `work\iz-test-eg2.db`:** Geliştirme yönergesi gereği taranmadı ve değiştirilmedi.

---

## Çalıştırılan Komutlar ve Gözlemlenen Sonuçlar

### 1. JetBrains IDE Statik Analizi (`get_file_problems --errorsOnly true`) & Sözdizimi
- Tüm 006 dosyalarında (`main.py`, `models/schemas.py`, `models/settings_model.py`, `services/archive_watcher_service.py`, `services/ingestion_service.py`, `services/vector_store_service.py`, `viewmodels/archive_ops_viewmodel.py`, `viewmodels/main_viewmodel.py`, `viewmodels/scan_viewmodel.py`, `views/web_view.py`, `views/static/dashboard.js`, `views/static/dashboard.css`, `views/templates/index.html`, `tests/test_archive_watcher_and_progress.py`) `{"errors":[]}` (**0 hata**) alındı.
- `models/catalog_model.py` (6077 satır) IDE zaman aşımı verdi (`"errors":[], "timedOut":true`); ek olarak tüm 006 Python modülleri `.\.venv\Scripts\python.exe -m py_compile ...` ile doğrulandı (`py_compile OK`).

### 2. 006 Yeni Otomatik Test Paketi
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_archive_watcher_and_progress.py -v
```
- Sonuç: **`9 passed, 1 warning in 4.16s`** (çıkış kodu `0`).

### 3. Regresyon Test Paketleri (Tüm Son Düzenlemeler Sonrası)
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_archive_watcher_and_progress.py tests/test_faz9_dashboard.py tests/test_models_dir_resolution.py tests/test_recovery.py tests/test_audit_regressions.py tests/test_phase4_qdrant.py tests/test_stage4_install_and_web.py -q
```
- Sonuç: **`78 passed, 1 failed, 2 warnings in 66.08s`**.
- Tek hata (`tests/test_stage4_install_and_web.py::test_b06_dependency_manifests_and_ast_imports`): 006 öncesi mevcut `services/official_document_service.py` içindeki `import fitz` kaydından kaynaklanmaktadır; 006 ile eklenen/değiştirilen dosyalarda hiçbir AST veya bağımlılık hatası yoktur.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_archive_watcher_and_progress.py tests/test_stage5_tasks_and_pilot.py tests/test_stage7_migration_and_recovery.py -q
```
- Sonuç: **`19 passed, 1 failed, 1 warning in 12.17s`** (Faz 7 tam geçti; Faz 5 `test_b09_50_question_pilot_eval_with_predeclared_thresholds` içinde yalnız PDF dışa aktarım doğrulama alt soruları `PILOT-EXP-1/3/5` mevcut ortamda `output_valid: False` verdi, arşiv alımı/vektör/izleme testlerinin tamamı geçti).

### 4. Canlı Geçici Arşiv + Gerçek Edge Ekran Görüntüsü + Paketleme Ölçümleri
- Canlı sunucu (`start_watcher=True`, Ollama `embeddinggemma-2:270m`, gömülü Qdrant): `otomatik_eklenen_tuzla.txt` **0,261 sn** algılama / **1,348 sn** tam indeks+vektör / Hibrit arama #1 (`vector_score: 0.7915`).
- Canlı tarayıcı ekran görüntüsü artifactı: `C:\Users\halit\.gemini\antigravity-acp\brain\89960b69-e5f8-4941-b433-9b35f2eace6f\archive_ops_live.png`
- Temiz kaynak boyutu `~7,6 MB`, taşınabilir Ollama (`work\phase3\ollama`) `2.162,24 MB` (~2,11 GB), `D:\SourceFiles\models` `11,64 GB` (`embeddinggemma-2:270m` `~304 MB`), `.venv` `pip check` temiz (`No broken requirements found.`).

---

## Düzeltme Turu (25 Kasım 2026 · `006-INCELEME.md` Dört Düzeltmesi)

`koordinasyon/006-INCELEME.md` içinde bildirilen dört bulgu geçici yerel arşivde kontrollü olarak yeniden üretilip sırayla giderilmiş; kapsam yalnızca **006** ile sınırlandırılmıştır (`work\iz-test-eg2.db`, 400 GB arşiv, Yakup PC ve `007` adımlarına dokunulmamıştır).

### 1. İki Veri Bütünlüğü Hatasının Yeniden Üretimi (Önce -> Sonra)

| Bulgu | Düzeltme Öncesi Yeniden Üretim Çıktısı | Düzeltme Sonrası Doğrulanan Davranış |
|---|---|---|
| **Hata 1 · Alt klasör erişim kesintisi** (`os.scandir` `PermissionError`) | Önce: `docs=1, qdrant_points=3`. Alt klasörde `os.scandir` reddedilince `reconcile_sources` belgeyi silinenler listesine yazıp katalog ve Qdrant'ı sıfırladı (`docs=0, qdrant_points=0`). | Uzlaştırma, polling, arka plan keşfi ve `ScanViewModel.run_archive_scan` içinde `onerror` + `stat()` hataları `walk_errors` olarak kaydedildi; `docs=1, qdrant_points=3` korundu (`status=completed_with_errors`, `current_stage=partial_access`, kaynak `status=partial`, `last_success_scan_at` değişmedi). |
| **Hata 2 · Katalog vs Qdrant sürüm ayrışması** (erken `delete_obsolete_doc_versions` sonrası kesinti) | Sürüm 1 indekslendikten sonra Sürüm 2 yazılırken `delete_obsolete_doc_versions` noktasında kesinti enjekte edilince SQLite Sürüm 1'e döndü; Qdrant ise Sürüm 1'i silip yalnız Sürüm 2'yi tuttu. | Sürüm-özel Qdrant kimliği (`version_id`), `is_active=False` staging + doğrulama, SQLite `atomic()` kalıcı commit'i, commit sonrası yayın (`activate_doc_version`) ve tekrar çalıştırılabilir `vector_cleanup_jobs` ile iki depo ayrışması önlendi. |

### 2. Uygulanan Düzeltmeler ve Değişen Dosyalar

1. **Düzeltme 1 — Kısmi klasör erişiminde envanter ve arayüz koruması:**
   - `models/schemas.py`, `models/filesystem_model.py`, `viewmodels/scan_viewmodel.py`: `ArchiveInventoryReport.walk_errors` eklendi; `os.walk(..., onerror=...)` ve `stat()` hataları kaydedildi; eksik taramada `status="completed_with_errors"`, `current_stage="partial_access"`, kaynak `status="partial"` işlendi ve `last_success_scan_at` güncellenmedi.
   - `services/archive_watcher_service.py`: `_walk_root_safely()`, `_error_scopes_from_walk_errors()`, `_is_path_in_error_scopes()` eklendi. `_attach_watchers`, `_poll_source_once`, `start_background_scan`, `_maybe_finalize_run` ve `reconcile_sources` içinde kısmi hatalar kaydedildi; hata kapsamındaki belge ve snapshot kayıtları korunup yalnızca kapsam dışı ve temiz doğrulanan yürüyüşlerde silme/çıkarma yapıldı; 0-işli kısmi taramaların `"completed"` görünmesi önlendi. `sync_allowed_roots_to_sources()` içindeki periyodik sorgunun `"partial"` kaynağını `"online"` olarak ezmesi engellendi; `_maybe_finalize_stop()` içinde tüm iş parçacıkları çıkınca `_stop_event.clear()` ile durdurma sonrası manuel uzlaştırmanın yarıda kesilmesi giderildi.
   - `views/static/dashboard.js`: `partial_access` (`Kısmi erişim / Eksik tarama`), `source.status === 'partial'` (`Kısmi erişim`), `completed_with_errors` uyarı rozeti ve `worker.status === 'stopping'` (`Durduruluyor`) gösterimleri eklendi.
2. **Düzeltme 2 — Kesintiye dayanıklı vektör sürüm yayını:**
   - `models/catalog_model.py`: `vector_cleanup_jobs` tablosu ve `idx_vector_cleanup_status` indeksi eklendi (`enqueue_vector_cleanup_job`, `list_pending_vector_cleanup_jobs`, `mark_vector_cleanup_job_done`, `mark_vector_cleanup_job_error`, `get_active_document_version_map`). `atomic()` içinde `commit` istisnalarında `rollback()` güvencesi ile test edilebilir `_commit_connection()` eklendi.
   - `services/vector_store_service.py`: Sürüm-özel `point_id(level, record_id, version_id=...)`, `count_doc_version_points()`, `verify_doc_version_points()`, `activate_doc_version()`, `delete_doc_version()` eklendi; `upsert_points` `version_id` destekli hale getirildi.
   - `services/ingestion_service.py`: `_collect_doc_points(..., is_active=...)`, `_stage_doc_to_vector_store()`, `_publish_and_cleanup_vector_version()` ve `run_pending_vector_cleanups()` uygulandı; `ingest_file()` yeni noktaları `is_active=False` aşamalayıp yalnızca SQLite kalıcı commit'i tamamlandıktan sonra etkinleştirir ve eski sürümleri temizlik işi ile kaldırır. `scan()` içindeki geçersiz `report.failed_files` artımı düzeltildi.
   - `models/engine_model.py`, `services/retrieval_service.py`, `services/pilot_audit_service.py`: `EngineModel.search_vector()` ve `RetrievalService` L1/L2/L3 Qdrant aramaları SQLite aktif sürüm haritasına (`get_active_document_version_map`) sabitlendi; `PilotAuditService._check_qdrant_id_parity()` hem sürüm-özel hem eski nokta kimliklerini destekledi.
3. **Düzeltme 3 — Kapanış süresince işçi kilidi sahipliği ve 409 API çakışması:**
   - `services/archive_watcher_service.py`: `WorkerLockConflictError` eklendi; `stop(timeout=...)` ve `_maybe_finalize_stop(exiting_self=...)` tüm takip edilen iş parçacıkları (`iz-ingest-worker`, `iz-archive-poll`, `iz-scan-*`) gerçekten çıkana dek `_worker_status="stopping"` bildirip OS kilidini (`<db>.ingest.worker.lock`) elinde tutar. `is_running` durdurma istendiğinde `False` dönerken `lock_owned=True` ve `status="stopping"` korunur; `start_background_scan()` ve `reconcile_sources()` kilit çakışmasında işlem başlatmadan hata üretir.
   - `viewmodels/archive_ops_viewmodel.py`, `views/web_view.py`: `WorkerLockConflictError` için `POST /api/archive/scans`, `POST /api/archive/sources/{source_id}/reconcile` ve `POST /api/archive/watcher/reconcile` uç noktaları `HTTP 409 Conflict` (`lock_conflict: true`, `worker`) döndürür.
4. **Düzeltme 4 — Qdrant hata testi zamanlama yarışının giderilmesi:**
   - `tests/test_archive_watcher_and_progress.py`: `test_deney7_qdrant_failure_preserves_version_and_recovers_on_retry` içindeki arka plan işçisi + eşzamanlı `process_pending_once()` yarışı kaldırıldı; kuyruk yalnızca arka plan işçisi tek yolundan sürülüp `retry_wait` ve yeniden deneme sonrası `completed` geçişleri `_wait_until(...)` ile beklendi.

### 3. Yeni Kabul Deneyleri (Beklenen vs Gerçekleşen)

| Test / Deney | Beklenen | Gerçekleşen |
|---|---|---|
| `test_partial_folder_access_preserves_inventory_across_reconcile_poll_and_discovery` | Alt klasörde `PermissionError` + dosyada `stat` hatasında uzlaştırma, polling, arka plan keşfi ve `ScanViewModel` belgeleri ve vektörleri korumalı; 0-iş kısmi koşum `completed` olmamalı; kaynak `partial` ve aranabilir kalmalı; erişim dönünce çift kayıt oluşmamalı; gerçek silme tam taramada kalkmalı. | **Geçti.** Kısmi hatalarda `docs=2`, `qdrant_points` korundu, `search_vector` + `search_multi_level` `rapor_alt.txt`'yi buldu, run `completed_with_errors`/`partial_access`, `/api/archive/operations` kaynak `partial` döndü; erişim dönünce çift kayıt oluşmadı (`docs=2`), dosya silinince `docs=1`'e düştü. |
| `test_vector_version_publishing_survives_half_write_commit_error_and_post_cleanup` | 3 senaryo ayrı ayrı: (2A) yarım Qdrant yazımı, (2B) SQLite commit hatası (`_commit_connection`), (2C) commit sonrası temizlik kesintisi (`delete_obsolete_doc_versions`). Restart öncesi ve sonrasında son yayımlanmış sürüm `search_vector`, `search_multi_level` ve `search_hybrid_rrf` içinde bulunmalı; temizlik işi tekrar çalışıp eski sürümü kaldırmalı. | **Geçti.** 2A ve 2B'de restart öncesi ve sonrası `SURUM_BIR_KODU` aktif sürüm ve vektör aramada döndü; 2C'de restart öncesi ve sonrası `SURUM_UC_YAYIMLANDI` döndü, `vector_cleanup_jobs` (`failed`) kaydedilip yeniden çalıştırmada temizlendi ve eski `v1` noktaları `0`'a indi. |
| `test_single_worker_ownership_stopping_409_and_two_process_lock` | (3A) 3 sn'yi aşan embedding (`3.3 sn`) sırasında `stop(timeout=0.35)` -> `status="stopping"`, `lock_owned=True`, çakışan tarama/uzlaştırmalar `409 Conflict` + `WorkerLockConflictError`, bitişte `stopped` + `lock_owned=False`. (3B) Aynı SQLite üzerinde **iki ayrı OS süreci** (`subprocess.Popen`): `3.4 sn` yavaş süreç `stopping` iken 2. süreç `409`+kilit reddi almalı; normal kapanış sonrası 3. süreç devralmalı; `proc.kill()` sonrası yeni süreç kurtarıp tamamlamalı. | **Geçti.** İşlem içi API `409` ve gerçek çoklu süreç senaryoları (`slow_holder` -> `conflict_probe` -> `normal_takeover` -> `hold_until_killed` (`kill`) -> `normal_takeover`) eksiksiz doğrulandı. |
| `test_deney7_qdrant_failure_preserves_version_and_recovers_on_retry` | Eşzamanlı yarış olmadan `retry_wait` + yeniden denemede `completed`. | **Geçti.** Tekil ve birleşik ardışık tekrarlarda sıfır hata. |

### 4. Çalıştırılan Doğrulama Komutları ve Sonuçlar (Tüm Düzeltmeler Sonrası)

1. **Sözdizimi & JetBrains IDE Statik Denetimi (`get_file_problems --errorsOnly true`):**
   ```powershell
   .\.venv\Scripts\python.exe -m py_compile models/schemas.py models/filesystem_model.py viewmodels/scan_viewmodel.py models/catalog_model.py services/vector_store_service.py services/pilot_audit_service.py services/ingestion_service.py models/engine_model.py services/retrieval_service.py services/archive_watcher_service.py viewmodels/archive_ops_viewmodel.py views/web_view.py tests/test_archive_watcher_and_progress.py
   node --check views/static/dashboard.js
   ```
   - `py_compile` ve `node --check` hatasız tamamlandı (çıkış kodu `0`).
   - JetBrains `get_file_problems --errorsOnly true` sonucu: `services/archive_watcher_service.py`, `services/ingestion_service.py`, `services/vector_store_service.py`, `services/retrieval_service.py`, `services/pilot_audit_service.py`, `models/schemas.py`, `models/filesystem_model.py`, `viewmodels/scan_viewmodel.py`, `viewmodels/archive_ops_viewmodel.py`, `views/web_view.py`, `views/static/dashboard.js`, `tests/test_archive_watcher_and_progress.py` için `{"errors":[]}` (**0 hata**); büyük dosyalar `models/catalog_model.py` ve `models/engine_model.py` `{"errors":[],"timedOut":true}` (`py_compile` temiz).

2. **Tekil Tekrarlı Koşum (3 Ardışık Tur):**
   ```powershell
   for ($i=1; $i -le 3; $i++) { .\.venv\Scripts\python.exe -m pytest -q tests/test_archive_watcher_and_progress.py --tb=line }
   ```
   - Tur 1: **`12 passed, 1 warning in 21.15s`**
   - Tur 2: **`12 passed, 1 warning in 30.17s`**
   - Tur 3: **`12 passed, 1 warning in 23.13s`**

3. **Birleşik Tekrarlı Koşum (3 Ardışık Tur · `006-INCELEME.md` Komutu):**
   ```powershell
   for ($i=1; $i -le 3; $i++) { .\.venv\Scripts\python.exe -m pytest -q tests/test_archive_watcher_and_progress.py tests/test_faz9_dashboard.py tests/test_recovery.py --tb=line }
   ```
   - Tur 1: **`37 passed, 1 warning in 64.69s`**
   - Tur 2: **`37 passed, 1 warning in 53.23s`**
   - Tur 3: **`37 passed, 1 warning in 62.25s`**

4. **Geniş Regresyon Paketleri:**
   - Toplu koşum (`tests/test_phase4_qdrant.py tests/test_models_dir_resolution.py tests/test_audit_regressions.py tests/test_stage7_migration_and_recovery.py`): `44 passed, 1 failed in 161.77s` (`test_round2_fix2_writer_gating_pre_cutover_validation_and_recovery` eşzamanlı yükte `writer_wait_sec=5.0` aşımına takıldı; hemen ardından tekil ve tam `test_phase4_qdrant.py` koşumlarında **geçti**).
   - `.\.venv\Scripts\python.exe -m pytest tests/test_phase4_qdrant.py -q --tb=line` -> **`18 passed, 1 warning in 93.52s`**
   - Böylece `test_phase4_qdrant.py` (18) + `test_models_dir_resolution.py` (7) + `test_audit_regressions.py` (13) + `test_stage7_migration_and_recovery.py` (7) = **`45 passed`** (sıfır 006 regresyonu).

5. **006 Öncesi İki Hatanın Git Atıf Doğrulaması (`HEAD ba98674`):**
   ```powershell
   git diff --stat HEAD -- services/official_document_service.py tests/test_stage4_install_and_web.py tests/test_stage5_tasks_and_pilot.py
   git grep -n "fitz" ba98674 -- services/official_document_service.py
   .\.venv\Scripts\python.exe -m pytest tests/test_stage4_install_and_web.py::test_b06_dependency_manifests_and_ast_imports tests/test_stage5_tasks_and_pilot.py::test_b09_50_question_pilot_eval_with_predeclared_thresholds --tb=short
   ```
   - Üç dosyanın tamamında `HEAD ba98674` (`v2.0`, 006 öncesi) ile fark **boş (`0 satır`)**.
   - `ba98674:services/official_document_service.py:1525: import fitz` -> `test_b06_dependency_manifests_and_ast_imports` `AssertionError: Üretim modülünde tanımlanmamış 3. parti import: fitz` üretti.
   - `tests/test_stage5_tasks_and_pilot.py:782` -> `PILOT-EXP-1`, `PILOT-EXP-3`, `PILOT-EXP-5` (PDF dışa aktarım pilot soruları) 006 öncesinden gelen aynı ortam hatasını verdi.

---

## Düzeltme Turu 2 (25 Kasım 2026 Kapanış Kararı · `activate_doc_version` Kesintisi, Aranabilir Sürüm Ayrımı ve Otomatik Toparlanma)

`koordinasyon/006-INCELEME.md` **25 Kasım 2026** kararındaki açık kalan bulgu ("yeni vektör sürümünün Qdrant'ta etkinleştirilmesi başarısız olduğunda aranabilirlik boşluğu") yalnızca **006** sınırları içinde kalınarak giderildi (`work\iz-test-eg2.db`, 400 GB kurumsal arşiv, Yakup PC kurulumu ve `007` adımlarına dokunulmadı).

### 1. Kök Neden ve Mimari Çözüm

- **Önceki sorun:** SQLite kalıcı commit'i sırasında `document_versions.is_active = 1` güncellendikten hemen sonra `activate_doc_version` istisna ürettiğinde `IngestionService` hatayı yakalayıp `vector_status="synced"` dönebiliyordu; ayrıca `EngineModel.search_vector()`, `RetrievalService` ve FTS5/okuma yolları `document_versions.is_active = 1` (`v2`) üzerinden sorgu yaptığı için `v1` eleniyor, `v2` ise Qdrant'ta `is_active=False` kaldığından her iki sürüm de boş dönüyordu. İlk kez eklenen belgede ise önceki sürüm yokken arayüz/API katalog veya vektörü hazır gösterebiliyordu.
- **Kalıcı çözüm:**
  1. **Katalog aktif sürümü ile aranabilir sürüm ayrıldı:** `documents.searchable_version_id` sütunu ve `vector_cleanup_jobs` yeniden deneme/faz alanları (`phase`, `desired_vector_status`, `next_retry_at`, `activated_at`) eklendi. Mevcut veritabanları geri uyumlu olarak taşındı; güncellemede (`v1 -> v2`) `searchable_version_id` etkinleştirme doğrulanana dek `v1` olarak korunur ve `v1` `chunks_fts` kayıtları silinmez. İlk kez eklenen belgede `searchable_version_id = NULL` kalır.
  2. **Qdrant etkinleştirme sırası ve doğrulaması sertleştirildi (`services/vector_store_service.py`):** `activate_doc_version()` önce Qdrant erişilebilirliğini kontrol eder, yeni `version_id` noktalarını `is_active=True` yapıp sayım doğrulaması (`count_doc_version_points(..., active_only=True)`) yapar, başarısız olursa `RuntimeError` fırlatarak eski sürümlere dokunmaz; ancak yeni sürüm sorgulanabilir olduktan sonra eski sürümleri `is_active=False` yapar.
  3. **Sahte `"synced"` engellendi & kalıcı yeniden deneme eklendi (`services/ingestion_service.py`, `services/archive_watcher_service.py`):** `activate_doc_version` kesildiğinde belge/koşum durumu `activation_pending` (arayüz etiketi: `"Etkinleştirme bekleniyor"`) olarak işaretlenir; cached-hash tekrar alımlarında yeniden embedding yapmadan `"activation_pending"` döner ve `ArchiveWatcherService._worker_loop` + `start()` kalıcı `vector_cleanup_jobs` üzerinden otomatik yeniden dener. Etkinleştirme tamamlandığında `searchable_version_id = v2`, `vector_status = "synced"` yapılır, eski `v1` Qdrant noktaları ve geçersiz `chunks_fts` satırları temizlenir ve bekleyen `archive_runs` kaydı `"completed"` / `qdrant_verified=True` durumuna geçer.
  4. **Tüm arama, okuma ve alıntı yolları `searchable_version_id` üzerine bağlandı:** `EngineModel` (`search_vector`, `search_hybrid_rrf`, `_search_with_ai_analysis`, `_expand_short_hits`, `_load_target_doc_fallback_hits`), `CatalogModel` (`get_document_canonical_text`, `read_document_range`, `search_fts5`, `get_profile_candidates`, `get_cells_by_doc_id`, `search_fts5_doc_ids`, `search_cells_doc_ids`, `get_document_chunks_page`, `get_document_cells_page`), `RetrievalService` (`L1/L2/L3`), `ProviderModel`, `GeneralAssistantService`, `response_contract.py`, `ResearchService`, `BulkResearchService` ve `answer_validation.py` etkinleştirme bekleyen belgede kesinlikle son aranabilir sürümü (`v1`) veya sıfır sonucu döner; `v2` içeriği ya da `v2` atfı sızmaz.
  5. **Profil uzlaştırma ve Windows doğal izleyici kararlılık düzeltmeleri:** Regresyon doğrulaması sırasında tespit edilen `services/profile_switch_service.py` içindeki `searchable_version_id` eşitleme eksiği (`_copy_and_reembed_document_versions`) giderildi; ayrıca `services/archive_watcher_service.py` (`_WindowsReadDirWatcher`) içinde durdurma anında bekleyen `ReadDirectoryChangesW` overlapped I/O isteğinin `_loop()` çıkışından önce `CancelIoEx` + `GetOverlappedResult(..., True)` ile boşaltılması sağlanarak Windows `0xc0000374` / erişim ihlali riski ve gereksiz periyodik `IngestionService` kurulumları ortadan kaldırıldı.

### 2. Değiştirilen Dosyalar

- `models/schemas.py`: `SearchHit.version_id` eklendi.
- `models/catalog_model.py`: `documents.searchable_version_id`, `vector_cleanup_jobs` faz/gecikme kolonları, `_searchable_version_sql()`, `get_searchable_document_version()`, `get_searchable_document_version_map()`, `mark_document_vector_activated()`, `mark_document_vector_activation_pending()`, `get_vector_verification_summary()` (`activation_pending` / `vectors_ready=False`), `get_all_documents()` (`activation_pending`, `search_ready`, `vector_status_label`, `searchable_version_id`, `active_version_id`) ve arama/FTS5/aralık okuma sorgularının aranabilir sürüm filtresi.
- `services/vector_store_service.py`: `activate_doc_version()` güvenli etkinleştirme-doğrulama-sonra-devreden-çıkarma sırası.
- `services/ingestion_service.py`: `_call_activate_doc_version()`, `_stage_doc_to_vector_store()`, `_publish_and_cleanup_vector_version()`, `run_pending_vector_cleanups(..., due_only=...)` ve cached-hash `activation_pending` korunumu.
- `services/archive_watcher_service.py`: `_run_vector_cleanup_pass()`, `_process_one_item()` / `_maybe_finalize_run()` `activation_pending` durumu, `_worker_loop()` otomatik yeniden deneme döngüsü ve `_WindowsReadDirWatcher` IRP güvenli kapanış boşaltması.
- `models/engine_model.py`, `services/retrieval_service.py`, `models/provider_model.py`, `services/general_assistant_service.py`, `services/response_contract.py`, `services/research_service.py`, `services/bulk_research_service.py`, `services/answer_validation.py`: tüm vektör/FTS5/hibrit/çok-seviyeli arama, metin okuma ve alıntılarda `searchable_version_id` + `version_id` aktarımı.
- `services/profile_switch_service.py`: profil geçişi / geri alma uzlaştırmasında hedef `documents.searchable_version_id` güncellemesi.
- `viewmodels/main_viewmodel.py`, `viewmodels/archive_ops_viewmodel.py`, `views/static/dashboard.js`: `/api/status`, `/api/archive/operations`, `/api/archive/documents` ve arayüzde `"Etkinleştirme bekleniyor"` / `vectors_ready=False` / `subsystems.catalog_fts.ready=False` (0 aranabilir belge varken kesinlikle `"hazır"` yazılmaması) ve otomatik yoklama.
- `tests/test_archive_watcher_and_progress.py`: `_mock_token_sensitive_embeddings`, `test_qdrant_activation_failure_update_preserves_v1_restart_and_auto_recovers`, `test_qdrant_activation_failure_brand_new_doc_not_ready_until_recovered` ve iki-süreçli kilit testinde alt süreç zamanlama el sıkışması.

### 3. Yeni Kabul Testleri (Beklenen vs Gerçekleşen)

| Test | Beklenen Davranış | Gerçekleşen Sonuç |
|---|---|---|
| `test_qdrant_activation_failure_update_preserves_v1_restart_and_auto_recovers` | `v1 -> v2` güncellemesinde yalnız `activate_doc_version` kesilir. Kesinti anında ve süreç yeniden açıldığında (`vm2` kesinti sürerken): Qdrant'ta `v1` aktif, `v2` pasif kalmalı; `search_vector`, `search_fts5`, `search_hybrid_rrf`, `search_multi_level`, `read_document_range` ve `answer_question` alıntıları yalnız `v1` içeriğini ve `v1` sürümünü döndürmeli (`v2` sızmamalı); API/durum `"etkinleştirme bekleniyor"`, `vectors_ready=False`, `search_ready=True`, `searchable_version_id=v1`; cached-hash tekrar çağrısı `"activation_pending"` dönmeli. Kesinti kalkınca arka plan işçisi elle tarama/temizlik çağrılmadan otomatik toparlanmalı, `v2` aktif edilip `v1` temizlenmeli ve tüm sorgular `v2` içeriği + `v2` sürümü dönmeli. | **Geçti.** Üç aşamanın tamamında (kesinti anı, yeniden açılış, otomatik toparlanma) içerik, `version_id`, Qdrant aktif/pasif nokta sayıları ve API/durum sözleşmesi doğrulandı. |
| `test_qdrant_activation_failure_brand_new_doc_not_ready_until_recovered` | İlk kez eklenen belgede `activate_doc_version` kesilir. Kesinti anında ve yeniden açılışta `searchable_version_id=None`, `search_ready=False`, Qdrant aktif nokta `0`, arama yolları ve `read_document_range` boş/`found=False`; `/api/archive/operations` (`vector_qdrant` ve `catalog_fts`), `/api/status` ve `dashboard.js` kesinlikle `"hazır"` / `ready=True` göstermemeli (`"etkinleştirme bekleniyor"`). Kesinti kalkınca otomatik toparlanıp `searchable_version_id=v1`, `vectors_ready=True`, `catalog_fts.ready=True` olmalı ve tüm arama/alıntı yolları `v1` dönmeli. | **Geçti.** Kesinti anında ve yeniden başlatmada sıfır erken `"hazır"` bildirimi ve sıfır erken arama sızıntısı; toparlanma sonrası tam aranabilirlik doğrulandı. |

### 4. Son Düzenleme Sonrası Doğrulama Komutları ve Sonuçlar

1. **Sözdizimi (`py_compile`) ve JetBrains IDE Statik Denetimi (`get_file_problems --errorsOnly true`):**
   ```powershell
   .\.venv\Scripts\python.exe -m py_compile models\schemas.py models\catalog_model.py models\engine_model.py models\provider_model.py services\vector_store_service.py services\ingestion_service.py services\archive_watcher_service.py services\retrieval_service.py services\general_assistant_service.py services\response_contract.py services\research_service.py services\bulk_research_service.py services\answer_validation.py services\profile_switch_service.py viewmodels\main_viewmodel.py viewmodels\archive_ops_viewmodel.py tests\test_archive_watcher_and_progress.py
   ```
   - `py_compile`: çıkış kodu `0`.
   - JetBrains `get_file_problems --errorsOnly true`: `services/archive_watcher_service.py`, `models/engine_model.py`, `services/ingestion_service.py`, `services/vector_store_service.py`, `services/retrieval_service.py`, `services/profile_switch_service.py`, `viewmodels/main_viewmodel.py`, `viewmodels/archive_ops_viewmodel.py`, `views/static/dashboard.js`, `models/schemas.py`, `models/provider_model.py`, `services/response_contract.py`, `services/research_service.py`, `services/bulk_research_service.py`, `services/answer_validation.py`, `tests/test_archive_watcher_and_progress.py` dosyalarında `{"errors":[]}` (**0 hata**); `models/catalog_model.py` ve `services/general_assistant_service.py` büyük dosya nedeniyle `{"errors":[],"timedOut":true}` (`py_compile` temiz).

2. **Birleşik Kararlılık Paketi (3 Ardışık Tur · Son Kod Düzenlemesi Sonrası):**
   ```powershell
   for ($i=1; $i -le 3; $i++) { .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_archive_watcher_and_progress.py tests\test_faz9_dashboard.py tests\test_recovery.py --tb=line; if (-not $?) { exit 1 } }
   ```
   - Tur 1: **`39 passed, 1 warning in 69.42s`**
   - Tur 2: **`39 passed, 1 warning in 70.56s`**
   - Tur 3: **`39 passed, 1 warning in 70.67s`**

3. **Hedefli Regresyon Paketleri (Son Kod Düzenlemesi Sonrası):**
   ```powershell
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_phase4_qdrant.py --tb=line
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_models_dir_resolution.py tests\test_audit_regressions.py tests\test_stage7_migration_and_recovery.py tests\test_stage1_response_contract.py --tb=line
   ```
   - `tests\test_phase4_qdrant.py`: **`18 passed, 1 warning in 93.46s`** (Not: 5 dosyayı tek komutta çalıştıran ilk toplu koşumda `test_round2_fix2_writer_gating_pre_cutover_validation_and_recovery` ağır Qdrant yükü altında önceden bilinen `writer_wait_sec=5.0` sınırına takıldı; yukarıdaki tekil `test_phase4_qdrant.py` koşumunda `18/18` geçti).
   - `tests\test_models_dir_resolution.py` + `tests\test_audit_regressions.py` + `tests\test_stage7_migration_and_recovery.py` + `tests\test_stage1_response_contract.py`: **`34 passed, 2 warnings in 48.96s`**.
   - Toplam regresyon kapsamı: **`52 passed`**, sıfır 006 regresyonu (`work\iz-test-eg2.db` değiştirilmedi).

---

## Düzeltme Turu 2 Kapanış Kararı (25 Kasım 2026 · SQLite Yayın Commit'i Öncesi Qdrant Eski Sürüm Koruması ve Aday Limiti Koruması)

`koordinasyon/006-INCELEME.md` **"Düzeltme Turu 2 sonrası kapanış kararı"** bölümündeki son engel ("yeni vektör sürümünün Qdrant'ta etkinleştirilmesi sırasında eski sürümün SQLite yayını kalıcılaşmadan devreden çıkarılması ve Qdrant aday limitinin eski sürümü dışarı itmesi") geçici arşivlerde ve gömülü Qdrant üzerinde giderilip doğrulandı (kapsam yalnızca **006**; `work\iz-test-eg2.db`, 400 GB arşiv, Yakup kurulumu ve **007** dokunulmadı).

### 1. Yapılan Teknik Değişiklikler

1. **`activate_doc_version` içinde erken pasifleştirme kaldırıldı (`services/vector_store_service.py:667-703`):**
   - Hem normal yolda hem de `expected_count <= 0` dalında `is_active=False` çağrısı kaldırıldı; `activate_doc_version()` yalnızca yeni `version_id` noktalarını `is_active=True` yapıp sayımla doğrular. Eski Qdrant noktaları, SQLite `searchable_version_id` ve `chunks_fts` yayını kalıcı olarak commit edilene kadar sorgulanabilir bırakılır.
   - `VectorStoreService.search(..., exclude_doc_versions=...)` (`services/vector_store_service.py:774-833`) eklendi; verilen `(doc_id, version_id)` çiftleri Qdrant `must_not=[Filter(must=[doc_id, version_id])]` koşuluyla ön-filtreye alındı (gömülü Qdrant istemcisinde doğrulandı).
2. **SQLite yayın commit'i ve tekrarlanabilir temizlik sırası ayrıldı (`models/catalog_model.py`, `services/ingestion_service.py`):**
   - `CatalogModel.mark_document_vector_activated()` (`models/catalog_model.py:5743-5755`) aynı `with self.atomic():` işlemi içinde `documents.searchable_version_id`, `chunks_fts` ve `vector_cleanup_jobs` (`phase = 'cleanup'`, `activated_at`) güncellemesini atomik olarak commit eder; `CatalogModel.get_qdrant_excluded_doc_versions()` (`models/catalog_model.py:2139-2160`) ve `idx_documents_vec_status` indeksi eklendi.
   - `IngestionService._publish_and_cleanup_vector_version()` (`services/ingestion_service.py:472-555`) ve `IngestionService.run_pending_vector_cleanups()` (`services/ingestion_service.py:369-470`) önce `activate_doc_version`, ardından `mark_document_vector_activated` (SQLite yayın hatasında temizlik çalıştırılmadan `_pending_result` / `activation_pending` dönüşü), ancak `sqlite_published=True` olduktan sonra `delete_obsolete_doc_versions` ve `mark_vector_cleanup_job_done` adımlarını yürütür. Temizlik başarısız olursa `sqlite_published` sayesinde belge yeniden `activation_pending`'e düşürülmez ve güncel sürüm korunarak temizlik işi yeniden denenir.
3. **Aday limiti koruması (`services/retrieval_service.py:439-530`, `models/engine_model.py:551-600`):**
   - `RetrievalService.search_qdrant_searchable_hits()` eklendi; `RetrievalService` L1/L2/L3 ve `EngineModel.search_vector()` bu yardımcı üzerinden çalışır.
   - İki sürümün geçici olarak birlikte `is_active=True` olduğu pencerede yayımlanmamış/temizlenmemiş `(doc_id, version_id)` çiftleri ön-filtrelenir; ayrıca uyumsuz noktalar gelirse `fetch_limit` adaptif olarak genişletilip (en fazla 400'e kadar, 4 tur) elenen çiftler `exclude_doc_versions` listesine eklenir. Böylece küçük `top_k` (`top_k=1`, `limit=3`) aramalarında dahi çok parçalı yeni sürüm eski `v1` sonucunu dışarı itmez.

### 2. Yeni Regresyon Testleri (Beklenen vs Gerçekleşen)

| Test | Senaryo ve Beklenen Davranış | Gerçekleşen Sonuç |
|---|---|---|
| `test_qdrant_activation_ack_timeout_preserves_v1_and_candidate_limit_before_recovery` | `v1 -> v2` (6 bölüm, çok parçalı ve ortak ifadede daha yüksek benzerlik skorlu `v2`) güncellemesinde `activate_doc_version` Qdrant'ta gerçek yazmayı tamamlayıp `TimeoutError` fırlatır. Kesinti sürerken ve süreç yeniden açıldığında (`vm2`) hem `v1` hem `v2` Qdrant'ta `is_active=True` olmalı; `top_k=1` ortak terim araması dahil `search_vector`, `search_fts5`, `search_hybrid_rrf`, `search_multi_level`, `read_document_range` ve `answer_question` yalnız `v1` içeriği ve `v1` sürümünü döndürmeli (`v2` sızmamalı), durum `activation_pending` / `vectors_ready=False` kalmalı. Zaman aşımı kalkınca otomatik toparlanıp `v2` (`version_id == v2_id`) bulunmalı ve `v1` Qdrant noktaları `0`'a inmelidir. | **Geçti.** Kesinti anında (`v1 > 0`, `v2 >= 5` aktif nokta), yeniden açılışta ve toparlanma sonrasında içerik, `version_id`, `top_k=1` ortak terim testi, tüm arama/alıntı yolları ve `v1` nokta temizliği (`0`) doğrulandı. |
| `test_sqlite_publish_commit_failure_preserves_v1_restart_and_auto_recovers` | `v1 -> v2` güncellemesinde `activate_doc_version` Qdrant'ta gerçek olarak tamamlanır; ancak `CatalogModel.mark_document_vector_activated` içindeki `_commit_connection` `sqlite3.OperationalError("database or disk is full")` fırlatır. Kesinti anında ve süreç yeniden açıldığında (`vm2`) Qdrant'ta `v1` ve `v2` aktif kalmalı; `top_k=1` ortak ifade dahil tüm arama, okuma ve alıntı yolları yalnız `v1` içeriğini ve `v1` sürümünü döndürmeli; cached-hash tekrar alımı `"activation_pending"` dönmeli ve `vectors_ready=False` kalmalıdır. Commit hatası kalkınca arka plan işçisi otomatik yayımlayıp `v2` içeriğini (`top_k=1` dahil) döndürmeli ve `v1` noktalarını temizlemelidir. | **Geçti.** Kesinti anında, yeniden açılışta ve otomatik toparlanma sonrasında tüm arama/alıntı/API doğrulamaları ve `v1` nokta temizliği (`0`) geçti. |

### 3. Son Düzenleme Sonrası Doğrulama Komutları ve Gözlenen Sonuçlar

1. **Sözdizimi (`py_compile`) ve JetBrains IDE Statik Denetimi (`get_file_problems --errorsOnly true`):**
   ```powershell
   .\.venv\Scripts\python.exe -m py_compile services\vector_store_service.py services\ingestion_service.py services\retrieval_service.py models\catalog_model.py models\engine_model.py tests\test_archive_watcher_and_progress.py
   ```
   - `py_compile`: çıkış kodu `0`.
   - JetBrains `get_file_problems --errorsOnly true`: `services/ingestion_service.py`, `services/retrieval_service.py`, `tests/test_archive_watcher_and_progress.py` -> `{"errors":[]}` (**0 hata**); `services/vector_store_service.py`, `models/catalog_model.py`, `models/engine_model.py` -> `{"errors":[],"timedOut":true}` (`py_compile` temiz).

2. **Hedefli Etkinleştirme & Kapanış Testleri (`4/4`):**
   ```powershell
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests/test_archive_watcher_and_progress.py -k "ack_timeout or sqlite_publish_commit_failure or qdrant_activation_failure" --tb=short
   ```
   - Sonuç: **`4 passed, 12 deselected, 1 warning in 14.19s`** (önceki ilk-belge ve API hazır durumu testleri dahil).

3. **Birleşik Kararlılık Paketi (3 Ardışık Tur · Son Kod Düzenlemesi Sonrası):**
   ```powershell
   for ($i=1; $i -le 3; $i++) { .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_archive_watcher_and_progress.py tests\test_faz9_dashboard.py tests\test_recovery.py --tb=line; if (-not $?) { exit 1 } }
   ```
   - Tur 1: **`41 passed, 1 warning in 84.29s (0:01:24)`**
   - Tur 2: **`41 passed, 1 warning in 75.35s (0:01:15)`**
   - Tur 3: **`41 passed, 1 warning in 74.40s (0:01:14)`**

4. **Hedefli Regresyon Paketleri (Son Kod Düzenlemesi Sonrası):**
   ```powershell
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_phase4_qdrant.py --tb=line
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_models_dir_resolution.py tests\test_audit_regressions.py tests\test_stage7_migration_and_recovery.py tests\test_stage1_response_contract.py tests\test_review_20261118.py --tb=line
   ```
   - `tests\test_phase4_qdrant.py`: **`18 passed, 1 warning in 95.13s (0:01:35)`**
   - `tests\test_models_dir_resolution.py` + `tests\test_audit_regressions.py` + `tests\test_stage7_migration_and_recovery.py` + `tests\test_stage1_response_contract.py` + `tests\test_review_20261118.py`: **`45 passed, 2 warnings in 77.30s (0:01:17)`**
   - Toplam regresyon kapsamı: **`63 passed`**, sıfır 006 regresyonu (`work\iz-test-eg2.db`, 400 GB arşiv ve `007` adımları dokunulmadı).

---

## Düzeltme Turu 3 (25 Kasım 2026 · Araştırma Yanıtı Sürüm Korunumu, Komşu Parçalar ve Profil Üretimi Ayrımı)

`koordinasyon/006-INCELEME.md` **"Güncel karar · Düzeltme Turu 3"** bölümündeki açık bulgu ("yayımlanmamış `v2` beklerken `ResearchService._expand_section_context` ve ilgili okuma/profil yollarının `is_active = 1` olan `v2` parçalarını getirebilmesi") geçici arşivlerde ve gömülü Qdrant üzerinde kök nedenleriyle kapatılıp doğrulandı (kapsam yalnızca **006**; `work\iz-test-eg2.db`, 400 GB arşiv, Yakup kurulumu ve **007** dokunulmadı).

### 1. Yapılan Teknik Değişiklikler

1. **`CatalogModel` sürüm izolasyonu (`models/catalog_model.py`):**
   - `get_sections_by_doc_id(doc_id, version_id=None)` (`models/catalog_model.py:2080-2092`) ve `get_chunks_for_section(doc_id, section_id, version_id=None)` (`models/catalog_model.py:2169-2186`): `version_id` açıkça verilmediğinde artık `is_active = 1` yerine `get_searchable_document_version(doc_id)` sonucunu tek seferde çözümler (yayımlanmış sürüm yoksa boş döner). Profil/iş kuyruğu gibi işlenen sürüme yönelik çağrılar `version_id` parametresini açıkça geçirir.
   - `get_document_profile(doc_id, version_id=None)` (`models/catalog_model.py:2326-2359`) eklendi; `get_all_document_profiles()` (`models/catalog_model.py:2361-2392`) ve `get_all_section_profiles()` (`models/catalog_model.py:2394-2430`) artık `v.is_active = 1` yerine `documents` ile birleşip `d.is_deleted = 0 AND self._searchable_version_sql("d", "p")` koşulunu uygular.
   - `remove_document(doc_id)` (`models/catalog_model.py:3668-3680`): Belge yumuşak silinirken `documents.searchable_version_id = NULL` temizlenir; böylece silinen bir dosya sonradan tekrar eklendiğinde eski silinmiş sürüm kimliği kalmaz ve Qdrant etkinleştirmesi tamamlanmadan yanlışlıkla eski sürüme düşülmez.
2. **Arama sonucunda `version_id` taşınması (`services/retrieval_service.py`):**
   - `MultiLevelSearchResult` (`services/retrieval_service.py:58-106`) `version_id` alanını birinci sınıf özellik olarak alır, `metadata["version_id"]` ile eşitler ve `to_dict()` çıktısına dahil eder.
3. **Araştırma akışı boyunca sürüm korunumu (`services/research_service.py`):**
   - `_resolve_hit_version_id(hit, *, doc_id=None, fallback_version_id=None)` (`services/research_service.py:649-697`): Hit üzerinde `version_id` varsa korur; eksikse yayımlanmış/aranabilir sürümü (`get_searchable_document_version`) **yalnız bir kez** çözümleyip `hit.version_id` ve `hit.metadata["version_id"]` üzerine önbellekler.
   - `_get_document_overview_content(..., version_id=None)` (`services/research_service.py:699-751`) verilen `version_id` ile okuma yapar (`None` ise `get_searchable_document_version` kullanır).
   - `_execute_exact_document` (`services/research_service.py:872-922`), `_execute_document_summary` (`services/research_service.py:975-1045`), `_execute_multi_doc_compare` (`services/research_service.py:1313-1438`), `_expand_section_context` (`services/research_service.py:1582-1679`), `_execute_section_deep_read` (`services/research_service.py:1711-1858`), `_execute_structured_analytics` (`services/research_service.py:1998-2008`), `_execute_entity_relation` (`services/research_service.py:2278-2338`) ve `_execute_hybrid_general` (`services/research_service.py:2405-2490`) yollarında sentetik hit üretimi, komşu bölüm parçası genişletme, `read_document_range`, belge özeti, `evidence_blocks` ve `sources` kayıtları boyunca arama sonucundaki `version_id` korunur.
4. **Profil üretimi ve derin analiz işlerinde açık sürüm aktarımı + ilişki çıkarımı:**
   - `DocumentProfileService.build_and_save_hierarchy(..., version_id=None)` (`services/document_profile_service.py:62-183`) ve `_extract_and_save_facts` (`services/document_profile_service.py:269-283`), `IngestionService.ingest_file` (`services/ingestion_service.py:873-880`), `DeepIndexService._execute_document_profile_job` (`services/deep_index_service.py:466`), `MigrationScaleService` (`services/migration_scale_service.py:578`) ve `JobsViewModel.enqueue_unindexed_documents` (`viewmodels/jobs_viewmodel.py:255`) işlenen `version_id` değerini açıkça geçirir. Böylece `v2` profilleri ve olguları `activation_pending` sırasında bile kendi `v2` parçalarından üretilir.
   - `RelationService.extract_and_link_relations` (`services/relation_service.py:167-180`) arama/ilişki çıkarımında `get_searchable_document_version(doc_id)` kullanır.
5. **Eski test fikstürlerindeki gizli sürüm uyuşmazlığının düzeltilmesi:**
   - `tests/test_relations.py`, `tests/test_research.py` ve `tests/test_retrieval.py` içindeki çok belgeli fikstürlerde `doc2`/`doc3` profillerine sabit `version_id=1` yazan yerler gerçek `catalog.get_active_document_version(doc_id)["id"]` değeriyle güncellendi.

### 2. Yeni Regresyon Testi (`test_section_deep_read_preserves_version_id_and_profiles_across_activation_pending`)

| Test (`tests/test_archive_watcher_and_progress.py:1866-2125`) | Senaryo ve Beklenen Davranış | Gerçekleşen Sonuç |
|---|---|---|
| `test_section_deep_read_preserves_version_id_and_profiles_across_activation_pending` | Aynı `section_id` başlığına sahip `>= 4` parçalı iki sürümde (`v1` ve `v2`) ortak sorgu terimi (`ZEMINORTAKSORGUHEDEF`) korunurken önceki/orta/sonraki komşu paragraflar, proje kodları ve tutarlar farklılaştırıldı. `v2` yazılırken `activate_doc_version` Qdrant'ta yazımı bitirip `TimeoutError` (`activation_pending`) fırlattı. **Beklenen:** (1) `v2` `section_profiles` ve `extracted_facts` kayıtları yalnızca `v2` komşu/parça verisinden oluşmalı, ancak `get_all_section_profiles()` / `get_all_document_profiles()` kesintide yalnız `v1` döndürmeli; (2) Seviye 2, Seviye 3 ve `version_id=None` sentetik hitleriyle doğrudan `_expand_section_context` yalnız `v1` döndürmeli (`missing_vid_hit.version_id == v1_id`); (3) kesinti anında ve süreç yeniden açılışında (`vm2`) tam `execute_research(SECTION_DEEP_READ)` akışında `provider.synthesize_research_blocks` casusuna gönderilen `evidence_blocks` ve `sources_cited` yalnızca `v1` komşu paragraflarını ve `v1` sürüm kimliğini içermeli (`v2` sızmamalı); (4) hata kaldırılıp otomatik toparlanma bitince yeni sorgu yalnız `v2` göstermeli. | **Geçti.** Profil izolasyonu, doğrudan `_expand_section_context` (L2, L3, eksik `version_id`), kesinti anı ve yeniden açılışta (`vm2`) `evidence_blocks` / `final_synthesis` / `sources_cited` için `0` adet `v2` sızıntısı ve toparlanma sonrası saf `v2` kanıt/alıntı sonucu doğrulandı. |

### 3. Son Düzenleme Sonrası Doğrulama Komutları ve Gözlenen Sonuçlar

1. **Sözdizimi (`py_compile`) ve JetBrains IDE Statik Denetimi (`get_file_problems --errorsOnly true`):**
   ```powershell
   .\.venv\Scripts\python.exe -m py_compile models\catalog_model.py services\document_profile_service.py services\ingestion_service.py services\deep_index_service.py services\migration_scale_service.py services\relation_service.py services\retrieval_service.py services\research_service.py viewmodels\jobs_viewmodel.py tests\test_archive_watcher_and_progress.py tests\test_relations.py tests\test_research.py tests\test_retrieval.py
   ```
   - `py_compile`: çıkış kodu `0`.
   - JetBrains `get_file_problems --errorsOnly true`: `services/document_profile_service.py`, `services/ingestion_service.py`, `services/deep_index_service.py`, `services/migration_scale_service.py`, `services/relation_service.py`, `services/retrieval_service.py`, `viewmodels/jobs_viewmodel.py`, `tests/test_archive_watcher_and_progress.py`, `tests/test_relations.py`, `tests/test_research.py`, `tests/test_retrieval.py` -> `{"errors":[]}` (**0 hata**); `models/catalog_model.py` ve `services/research_service.py` -> `{"errors":[],"timedOut":true}` (`py_compile` temiz).

2. **Hedefli Düzeltme Turu 2 + 3 Derin Okuma & Etkinleştirme Testleri (`5/5`):**
   ```powershell
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_archive_watcher_and_progress.py -k "section_deep_read_preserves_version_id or ack_timeout or sqlite_publish_commit_failure or qdrant_activation_failure" --tb=short
   ```
   - Sonuç: **`5 passed, 12 deselected, 1 warning in 14.71s`**.

3. **Hedefli Regresyon Paketleri (Son Kod Düzenlemesi Sonrası · `135/135`):**
   ```powershell
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_audit_regressions.py tests\test_relations.py tests\test_research.py tests\test_retrieval.py tests\test_phase012_acceptance.py tests\test_phase012_completion.py tests\test_review_regressions.py tests\test_stage7_migration_and_recovery.py tests\test_review_20261118.py tests\test_models_dir_resolution.py tests\test_stage1_response_contract.py --tb=line
   .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_phase4_qdrant.py --tb=line
   ```
   - 11 dosyalık regresyon paketi: **`117 passed, 2 warnings in 75.32s (0:01:15)`**.
   - `tests\test_phase4_qdrant.py`: **`18 passed, 1 warning in 92.91s (0:01:32)`**.
   - Toplam regresyon kapsamı: **`135 passed`**, sıfır 006 regresyonu (`work\iz-test-eg2.db` ve 400 GB arşiv dokunulmadı).

4. **Birleşik Kararlılık Paketi (3 Ardışık Tur · Son Kod Düzenlemesi Sonrası):**
   ```powershell
   for ($i=1; $i -le 3; $i++) { Write-Output "=== TUR $i ==="; .\.venv\Scripts\python.exe -X faulthandler -m pytest -q tests\test_archive_watcher_and_progress.py tests\test_faz9_dashboard.py tests\test_recovery.py --tb=line; if (-not $?) { exit 1 } }
   ```
   - Tur 1: **`42 passed, 1 warning in 74.45s (0:01:14)`**
   - Tur 2: **`42 passed, 1 warning in 74.53s (0:01:14)`**
   - Tur 3: **`42 passed, 1 warning in 75.79s (0:01:15)`**

---

## Codex'e İletilecek Yeniden İnceleme Mesajı

> `koordinasyon/006-INCELEME.md` **"Güncel karar · Düzeltme Turu 3"** bulgusunu kapatıp `koordinasyon/006-RAPOR.md` dosyasına ekledik (kapsam yalnızca `006`; `work\iz-test-eg2.db`, 400 GB arşiv, Yakup ve `007` dışı): (1) `CatalogModel.get_sections_by_doc_id` ve `get_chunks_for_section` `version_id=None` olduğunda artık `is_active=1` yerine `get_searchable_document_version(doc_id)` çözümlüyor; `get_document_profile` eklendi, `get_all_document_profiles` / `get_all_section_profiles` `_searchable_version_sql` ile yayımlanmış sürümle sınırlandı ve `remove_document` içinde `searchable_version_id=NULL` temizliği eklendi; (2) `DocumentProfileService` (`build_and_save_hierarchy`, `_extract_and_save_facts`), `IngestionService`, `DeepIndexService`, `MigrationScaleService` ve `JobsViewModel` profil üretimi ve iş kuyruğu sırasında işlenen `version_id`'yi açıkça geçiriyor, böylece `activation_pending` sırasında dahi yeni sürümün profil/olguları kendi parçalarından üretiliyor; (3) `MultiLevelSearchResult` ve `ResearchService` (`_resolve_hit_version_id`, `_get_document_overview_content`, `_expand_section_context`, `_execute_section_deep_read`, `_execute_exact_document`, `_execute_document_summary`, `_execute_multi_doc_compare`, `_execute_structured_analytics`, `_execute_entity_relation`, `_execute_hybrid_general`) arama sonucunun `version_id` değerini (eksikse yayımlanmış sürümü tek seferde çözümleyip önbellekleyerek) komşu parça genişletme, aralık okuma, belge özeti, `evidence_blocks` ve `sources` boyunca koruyor; (4) aynı `section_id` ve farklı komşu paragraflı `v1 -> v2` senaryosunda `test_section_deep_read_preserves_version_id_and_profiles_across_activation_pending` eklendi (hem kesinti anında hem yeniden açılışta sağlayıcıya giden kanıt ve alıntı yalnız `v1`, toparlanma sonrasında yalnız `v2`). Son düzenleme sonrası hedefli Tur 2+3 testleri **`5 passed`**, 11+1 regresyon paketleri **`135 passed`** (`117 + 18`) ve 3/3 birleşik kararlılık paketi **`42 passed`** verdi. 006 kapanışı için yeniden inceleyebilir misin?
