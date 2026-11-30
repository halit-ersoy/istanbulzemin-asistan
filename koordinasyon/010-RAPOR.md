# 010 · Birden Fazla Kişiyi Ayrı Araştırma, `"bu tarzda"` Takip İsteği, Doğrulama ve Akış Devamı Raporu

## 1. Özet

[`koordinasyon/010-GOREV.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/010-GOREV.md) kapsamındaki iki turlu çoklu kişi profil hatası, canlı pilot veritabanına ve gerçek kimlik numaralarına dokunulmadan geçici (`tmp_path`) sentetik kataloglar ve gerçek Chrome CDP tarayıcı oturumları üzerinde yeniden üretildi, kök nedenler giderildi, önce/sonra metrikleri ölçüldü ve 10 paketlik regresyon koşumuyla doğrulandı.

**Canlı Pilot Veri Bütünlüğü Teyidi (Salt Okunur / Değişiklik Yok):**
- Canlı veritabanı [`work/iz-test-eg2.db`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.db): `3.394.117.632` bayt (`mtime: 2026-11-25T15:45:17.603730`), görev boyunca **değiştirilmedi** ve yeniden indekslenmedi.
- Canlı Qdrant koleksiyonu [`work/iz-test-eg2.qdrant`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/work/iz-test-eg2.qdrant) (`collection/istanbulzemin_archive_eg2_d768/storage.sqlite`): `1.312.595.968` bayt (`mtime: 2026-11-25T14:50:32.529443`), görev boyunca **değiştirilmedi**.
- Bu rapor ve [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py) içindeki tüm kimlik/SGK/bordro verileri tamamen sentetiktir (`_valid_tc()` ile algoritmik olarak üretilmiş sahte test numaralarıdır).

---

## 2. Kök Nedenler ve Yeniden Üretimde Gözlenen Kusurlar

1. **Tur 1 niyet ve kişi bazlı araştırma eksikliği:**
   - `"A ve B kimdir, bilgilerini alt alta yaz"` isteği çok kişili kalıcı profil iş akışına yönlenmiyor, isimleri birleştiren tek `search_archive` (`top_k=12`) çağrısına düşüyordu; `read` adımı `skipped` kaldığı halde çıktı `verified=true` / `completed` işaretlenebiliyordu.
   - Eksik haneli (9 haneli) sayılar TCKN olarak 11 haneye tamamlanabiliyor, ortak soyadlı veya ilgisiz nüfus belgelerinden `Doğum Yeri` / `Baba Adı` sızabiliyor, üç kelimeli adlarda ikinci ad `Baba Adı` olarak yorumlanabiliyordu.
2. **Tur 2 `"bu tarzda"` takip isteğinin yanlış sınıflanması ve durdurulamayan ilk kişi döngüsü:**
   - `"aşağıdaki isimleri de bu tarzda yaz"` + `doc_id` + `SGK Sicil Numarası` / `Eğitim Tarihi` / `İşe Giriş Bildirgesi Tarihleri` girdisi önceki profil yanıtına bağlanmak yerine `requested_field=tc_kimlik_no` ve `output_format=table` olarak ayrıştırılıyordu; çok satırlı metinler yanında satır sonları boşluğa dönen yapıştırmalarda da biçim bozuluyordu.
   - `_evaluate_person_row` ilk kişide sınırsız aday/belge okuyabiliyor (`26`–`47` belge), belgeler arasında akış ilerlemesi/heartbeat yayınlamadığı için tarayıcı `idle_timeout` sınırına çarpıp `1/12` satırda `partial` kalıyordu.
3. **Doğrulama ve dürüst durum bildirimi boşlukları:**
   - [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) içinde reddedilen eksik haneli TCKN (`unresolved_rejections`), doğrulanamayan ipuçları veya bütçe aşımı `_row_profile_gaps` tarafından eksik sayılmadığında yanıt yanlışlıkla `completed` dönebiliyordu.
   - `inherited_profile_style` bayrağı görev yüküne ve kart çözümü sonrası yeniden oluşturulan yanıta taşınmıyordu.
4. **Tarayıcı akışı, sayfa yenileme (`pagehide`) ve TCP kopma senkronizasyonu:**
   - [`views/web_view.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/web_view.py) içindeki `_ndjson_streaming_response` `await request.is_disconnected()` kontrolü yapmadığından tarayıcı yenilense bile sunucu işçisi tüm kalan satırları bitirene kadar arka planda koşmaya devam ediyordu.
   - [`views/static/dashboard.js`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/static/dashboard.js) tarafında `pagehide` ile tetiklenen `AbortError`, gerçek kullanıcı iptaliyle (`cancelledByUser`) ayrılmadığında `iz_active_pft_task` bilgisini silebiliyor ve yenileme sonrası otomatik kısmi toparlamayı aksatabiliyordu; ayrıca `heartbeat` metni ile `statusText` ayrımı ve `Devam et` çift tıklama koruması eksikti.

---

## 3. Uygulanan Değişiklikler ve Değişen Dosyalar

| Dosya | Değişiklik Özeti |
|---|---|
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) | `parse_multi_person_profile_request()` (Tur 1 küçük harfli/numaralı profil ve Tur 2 `"bu tarzda"` çok satırlı + tek satıra düzleştirilmiş ayrıştırma, önceki kişi sızıntısı olmadan hedef + ipucu devri, `inherited_profile_style` bayrağı); `max_docs_per_person` & `person_budget_seconds` bütçeleri; çalışma düzeyinde belge/indeks önbelleği (`_read_document_cached`) ve belge bazlı checkpoint; ayrı kişi aramaları (`_find_candidate_doc_ids_for_person`); katı çıkarım/atama korumaları (`_extract_profile_claims_from_doc`, `_evaluate_hint_checks`, orta ad `Baba Adı` engeli, <11 hane TCKN tamamlamama, başka kişi/ortak soyad izolasyonu, dönem+sütun+birim bazlı bordro eşleştirme); `_row_profile_gaps` ve `render_markdown_profiles` dürüst `partial` / `needs_clarification` kapısı; kişi metrikleri (`person_metrics`: `search_count`, `read_count`, `duration_ms`, `max_eventless_gap_ms`, `budget_exhausted`); `type="heartbeat"` akış olayları ve `_active_task_ids` çift başlatma koruması. |
| [`services/conversation_context_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/conversation_context_service.py) | Kişi takip bağlamının önceki kişi değerlerini yeni kişi/hedef listelerine taşımasını önleyen profil takip sınırı ve bağlam aktarımı. |
| [`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py) | Normal sohbet akışında `parse_multi_person_profile_request(..., prior_messages=...)` ile `"bu tarzda"` takip isteğinin `person_field_table_workflow` profil moduna yönlendirilmesi; `008` açık kimlik tablosu ve tek kişilik sorgu yollarının korunması. |
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py) | `detect_person_profile_attribution_errors()` eklendi ve `verify_answer_claims()` içine bağlandı (eksik haneli/tamamlanmış TCKN, orta adın `Baba Adı` sanılması, desteklenmeyen doğum yeri/tarih/gelir sızıntısı yakalanır). |
| [`viewmodels/query_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/query_viewmodel.py) | `get_chat_session()` çalışan veya `partial` görevler için `pending_person_table_task_id` döndürür; `get_person_table_state()` yanıtına `"found": True` eklendi; `stream_resume_person_table()` aktif/tamamlanmış/iptal edilmiş görev durumlarıyla koordine edildi. |
| [`views/web_view.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/web_view.py) | `_ndjson_streaming_response(..., request=request)` içinde `0,15 s` kuyruk zaman aşımı + `await request.is_disconnected()` kontrolü ile tarayıcı bağlantısı koptuğunda (yenileme/çıkış) işçinin hızlıca `partial` konumunda durdurulması (`/api/assistant/stream` ve `/api/person-table/{task_id}/resume`). |
| [`views/static/dashboard.js`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/static/dashboard.js) & [`views/static/dashboard.css`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/static/dashboard.css) | `iz_active_pft_task` kalıcılığı, `state.pageUnloading` ayrımı (`pagehide`), oturum açılışında `pending_person_table_task_id` geri yükleme ve `syncPendingPersonTableTurn()` nihai yanıt beklemesi; `.stream-heartbeat` (`Canlı ...`) ile `[data-stage]` gerçek ilerleme metninin ayrılması; `Devam et` için `state.activeResumingTaskIds` çift başlatma koruması; açık `#query-cancel-btn` iptalinde `cancelled` (`İptal Edildi`) ile kopma `partial` ayrımı. |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py) | *(Yeni)* Tur 1 ayrı araştırma + negatif koruma, Tur 2 `"bu tarzda"` 12 kişi + bütçe/çelişki + metrikler, gerçek Chrome CDP akış/heartbeat/yenileme/devam/iptal ve eşzamanlı çift resume koruması kabul testleri (5 kapsamlı test). |

---

## 4. Önce / Sonra Ölçümleri ve Kabul Deneyleri (Geçici Sentetik Katalog)

### Deney A · Tur 1: İki Küçük Harfli Kişi (`"deniz kaya ve emre can arslan kimdir, bilgilerini alt alta yaz."`)

| Ölçüt | Önce (Olay Kaydı / Reprodüksiyon Tabanı) | Sonra (`test_02_turn1_separate_search_profile_and_negative_guards`) |
|---|---|---|
| Sağlayıcı / Biçim | Tek birleştirilmiş `search_archive` (`top_k=12`), `read=skipped` | `provider_used="person_field_table_workflow"`, `requested_field="profile"`, `output_format="profile"` |
| Arama İzi | İki kişi tek sorguda birleşik | `recorded_search_people == ["Deniz Kaya", "Emre Can Arslan"]` (kişi başına `search_count=1`, `read_count=2`) |
| Süre ve Olaysız Aralık | Tek uzun adım, okuma yok | `Deniz Kaya`: `269 ms` (max gap `5 ms`); `Emre Can Arslan`: `267 ms` (max gap `2 ms`) |
| Negatif Halüsinasyon Korumaları | 9 haneli sayı TCKN gibi 11 haneye tamamlandı; başka nüfus belgesinden `Sivas` aktarıldı; orta ad `Baba Adı` oldu | `91234567800` **yok**; SGK dönüştürülmedi; orta ad `Can` `Baba Adı` **olmadı**; ilgisiz `Ahmet Kaya` (`Adana`/`Hasan`) ve `Bora Demir` (`Sivas`/`Kemal`) sızmadı; `Bordro_2026_04.xlsx` satırları izole (`38.500 TL` vs `42.750 TL`) |
| Doğrulama & Durum | Eksiklere rağmen `verified=true` / `completed` | Deniz Kaya'nın 9 haneli TCKN'si reddedildiği için dürüst **`status="partial"`**; `citations: 3`; `verify_answer_claims()` uydurma orta ad/`91234567800` metnini `verified=False` ile reddeder |

### Deney B · Tur 2: `"bu tarzda"` + 12 Yeni Kişi (`test_01` & `test_03`)

- **Niyet & Yapıştırma Dayanıklılığı (`test_01_intent_parsing_multiline_flattened_and_008_regression`):**
  - Çok satırlı (`multiline`) ve satır sonları boşluğa dönmüş (`flattened`) 12 kişili `"aşağıdaki isimleri de bu tarzda yaz"` girdilerinin her ikisinde de `parse_explicit_person_field_request(...) is None`, `parse_multi_person_profile_request(...)` ise `output_format="profile"`, `inherited_profile_style=True`, `12` hedef + `doc_id` + `SGK Sicil Numarası` / `Eğitim Tarihi` / `İşe Giriş Bildirgesi Tarihleri` ipuçlarını eksiksiz çıkardı; önceki tur kişileri taşınmadı.
  - Yalın `"yaz"` + ipucu etiketleri (öncesinde profil yanıtı yokken) yanlışlıkla TCKN tablosuna düşmedi; buna karşın açık `008` TCKN tablosu (`table`/`tc_kimlik_no`) ve tek kişilik sorgu akışları korundu.
- **12 Kişi Yürütmesi, Kişi Başı Bütçe (`max_docs_per_person=5`), İlk Kişide Çelişki + Kalan 11 Kişi (`test_03_turn2_bu_tarzda_12_people_budget_conflict_isolation_and_metrics`):**
  - **Önce:** `provider_used=person_field_table_workflow`, `requested_field=tc_kimlik_no` (profil biçimi kayıp), `checked=1/12` (ilk kişide `47` belge okuma), `11` kontrolsüz satır, akış arası ilerleme yok (`idle_timeout` → `partial`).
  - **Sonra:** `inherited_profile_style=True`, `output_format="profile"`, `60` canlı `status` olayı, **`checked_count=12/12`**, `verified_count=11`, `conflict_count=1`, `unchecked_count=0`, `status="needs_clarification"`.

| Satır / Kişi | Önce (`read_count`) | Sonra `search_count` | Sonra `read_count` | Süre (`duration_ms`) | En Uzun Olaysız Aralık (`max_eventless_gap_ms`) | Durum / Not |
|---|---|---|---|---|---|---|
| `1. Selin Karahan` *(çelişkili TCKN + 9 ek aday)* | `26`–`47` (kalanları durdurdu) | `1` | `5` *(bütçe sınırı `max_docs_per_person=5`)* | `270 ms` | `2 ms` | `çelişkili` (`budget_exhausted=True`, yalnızca 1 kart üretildi) |
| `2. Murat Demirci` .. `11. Derya Güneş` *(10 kişi)* | `0` (kontrol edilmedi) | `0` *(verilen `doc_id` yeterli)* | `1` | `253` – `268 ms` | `1 ms` | `kaynakla doğrulandı` (`budget_exhausted=False`) |
| `12. Ozan Polat` *(kasıtlı eksik `Eğitim Tarihi`)* | `0` (kontrol edilmedi) | `1` *(eksik ipucu için ikincil kontrol)* | `1` | `265 ms` | `1 ms` | `kaynakla doğrulandı` ancak eksik ipucu için açıkça `"Kaynakta bulunamadı / doğrulanamadı (eksik kanıt)"` yazıldı |

- **Kart Çözümü Sonrası Durum:** `Selin Karahan` çelişki kartı `/api/official-documents/{doc_id}/questions/{question_id}/answer` ile çözüldüğünde `conflict_count=0`, `checked_count=12`, `Kişi 2..12` profilleri korundu ve 12. kişideki eksik `Eğitim Tarihi` yüzünden final durumu uydurma `completed` yerine dürüst **`status="partial"`** döndü.

### Deney C · Tarayıcı (Gerçek Chrome CDP) Akış, Heartbeat, Yenileme/Kopma, Çift Başlatma ve İptal (`test_04` & `test_05`)

- **Heartbeat vs İlerleme Ayrımı:** `0,45 s/belge` yapay yavaş okuma + `0,25 s` heartbeat aralığında `.stream-status .stream-heartbeat` (`Canlı ...`) göstergesi görünürken `[data-stage]` durum metni (`statusText`) `"Canlı"` ile ezilmeden ayrı kaldı.
- **Sayfa Yenileme (`pagehide` → Kopma `partial`) ve Otomatik Geri Yükleme:** 1. kişi tamamlandıktan hemen sonra `browser.reload()` uygulandığında sunucu kopmayı yakalayıp görevi `status="partial"` (`1 <= checked_count < 4`) olarak kaydetti; tarayıcı yeniden yüklendiğinde kısmi çıktı + tek `Devam et` düğmesi otomatik geri getirildi.
- **Hızlı Çift Başlatma Koruması (`Devam et` çift tık + `test_05` eşzamanlı `ThreadPoolExecutor`):** Ardışık hızlı iki `Devam et` tıklamasına rağmen satırlar DOM'a çoğalmadan tam 4 başlık (`1. Birinci Kişi` .. `4. Dördüncü Kişi`) ile `status="completed"`, `checked_count=4` olarak tamamlandı; tamamlanmış göreve tekrar `POST /api/person-table/{task_id}/resume` çağrısı satır çalıştırmadan `idempotent_replay=True` döndü. `test_05` eşzamanlı `stream_resume` yarışında ikinci çağrının paralel çalışması engellendi.
- **Açık Kullanıcı İptali (`#query-cancel-btn`):** Durdur düğmesi tıklandığında arayüzde `İptal Edildi` rozeti, sunucu `person_field_table_jobs` tablosunda ise `status="cancelled"` kalıcılaştırılarak kopma `partial` durumundan temiz biçimde ayrıldı (`browser.exceptions == []`).

---

## 5. Test ve Doğrulama Komutları

### Sözdizimi Kontrolü
```powershell
.\.venv\Scripts\python.exe -m py_compile services/person_field_table_service.py services/conversation_context_service.py services/general_assistant_service.py services/answer_validation.py views/web_view.py viewmodels/query_viewmodel.py tests/test_multi_person_profile_010.py
```
- Sonuç: Çıkış kodu **`0`** (hatasız derlendi).

### 010 Kabul Paketi (Tekil Koşum)
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_multi_person_profile_010.py -v
```
- Sonuç: **`5 passed, 1 warning in 13.27s`** (`test_01`..`test_05`).

### 10 Paketlik Birleşik Regresyon Koşumu (Son Düzenlemeler Sonrası)
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_multi_person_profile_010.py tests/test_person_list_field_table_008.py tests/test_lock_shutdown_concurrency_009.py tests/test_archive_watcher_and_progress.py tests/test_phase012_acceptance.py tests/test_recovery.py tests/test_session_continuity.py tests/test_faz9_dashboard.py tests/test_stream_hang_and_followup.py tests/test_browser_question_cards_e2e.py -q
```
- Sonuç: **`97 passed, 2 warnings in 140.78s (0:02:20)`** (sıfır hata; `006`, `008`, `009`, `010`, oturum sürekliliği, kurtarma, kart E2E ve dashboard akışlarının tamamı yeşil).

---

## 6. 010-INCELEME Düzeltme Turu (25 Kasım 2026)

[`koordinasyon/010-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/010-INCELEME.md) içindeki üç bulgu, iki gerçek turlu uçtan uca sohbet koşulu ve salt-okunur pilot yalıtımı gereksinimi aşağıda detaylandırıldığı biçimde giderildi ve doğrulandı.

### 6.1 İzole Test Ortamı, Çözümlenen Yollar ve Salt-Okunur Pilot Koruması

- Tüm yeniden üretim, ölçüm ve regresyon testleri, canlı `work/` dizinine (`open(..., 'w'/'a'/'x'/'+')`, `os.open` yazma bayrakları, salt-okunur URI dışındaki `sqlite3.connect`, `os.makedirs`, `os.mkdir`, `os.remove`, `os.unlink`, `os.replace`, `os.rename`) erişimi `PermissionError` ile engelleyen `sitecustomize.py` koruma katmanı `PYTHONPATH` üzerinde etkinleştirilerek yürütüldü.
- **Ana süreç ve alt süreç negatif yazma engeli sınaması:** `work\_should_never_write_probe.tmp` ve `subprocess.run([sys.executable, ...])` içindeki `work\_sub_probe.tmp` yazma denemeleri `PermissionError: İzole test ortamında canlı pilot dizinine yazma/erişim engellendi (open(w))` hatasıyla reddedildi.
- **Ölçüm koşumunda çözümlenen örnek yollar (tamamı `%TEMP%` altında):**
  - SQLite kataloğu: `C:\Users\halit\AppData\Local\Temp\iz_meas_010_con1wt_4\case1\m1.db`
  - Qdrant deposu: `C:\Users\halit\AppData\Local\Temp\iz_meas_010_con1wt_4\case1\qdrant_data`
  - Alt süreç çalışma/temp dizini: `SUB_TEMP = C:\Users\halit\AppData\Local\Temp` (`work/` dışında olduğu `test_08` içinde `assert` ile de doğrulandı).
- *Not:* Pilot açık olabileceği için `work/` altındaki dosya zaman damgalarına bakılarak bir çıkarım yapılmadı.

### 6.2 Değişen Dosyalar (Düzeltme Turu)

| Dosya | Değişiklik Özeti |
|---|---|
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) | Kısmi profil iddialarının `field_value` olarak saklanması ve `render_markdown_profiles` içinde TCKN sütununa/etiketine taşınması engellendi; TCKN dışı kanıtlı satırlar `STATUS_PARTIAL` (`"kısmi kanıt"`) olarak işaretlenir ve `verified_count` / `profile_complete_count` sayaçlarını artırmaz. Tablo/hücre/piped-satır/metin yollarında `Personel` vs `Amir`/`Kefil` vb. rol + alan sahipliği birleştirildi; para `Birim` (`TL`/`TRY`/`USD`/`EUR`) değerlerinin `Şantiye / Proje` sayılması engellendi. `_build_run_index_cache` ön tam taraması kaldırıldı; `run_doc_cache` sürüm anahtarlı LRU (`MAX_RUN_DOC_CACHE=48`) ile sınırlandı; `_find_candidate_doc_ids_for_person` yalnızca FTS5 + SQL `cells` + dosya adı indekslerine ve metadata önceliğine dayanır (`cancel_check`/`progress_cb` destekli); `_build_final_payload` içinde üretim sonrası `detect_person_profile_attribution_errors` + `verify_answer_claims` kapısı bağlandı (`profile_complete_count` / `profile_gap_count` raporlanır). |
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py) | `detect_person_profile_attribution_errors()` eklendi/güçlendirildi: her kişi başlığı altındaki iddiaları segment (`\|`) bazında ayırır, cited `#source:doc=...` ve `cells` dahil satır/blok kanıtlarında kişi + ikincil rol (`Amir`, `Kefil`, vb.) sahipliğini, 11 haneli TCKN biçimini ve SGK'dan eşdeğerliksiz TCKN dönüşümünü denetler. |
| [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py) | `search_fts5_doc_ids` içindeki `bm25(chunks_fts)` + `GROUP BY` SQLite hatası (`OperationalError`) `WITH fts_hits AS MATERIALIZED (...)` CTE ile düzeltildi; `require_all_tokens` (FTS5 + `cells`) ve gövde okumayan `search_filename_doc_ids` eklendi. |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py) | `test_06` (sentetik Personel–Amir karşı örneği, 4 tekli kabul deneyi, ters sütun + ortak soyadı + 2 dönem bordro + `008` regresyonu + `verify_answer_claims` redleri), `test_07` (elle eklemesiz gerçek 2 turlu E2E aynı `session_id`, `multiline` ve `flattened`), `test_08` (ön tam tarama yasağı, 36 yavaş alakasız belgede akış/ilerleme/iptal gecikmesi ve izole yol/alt süreç doğrulaması) eklendi. |

### 6.3 Bulgu 1 ve 2 · Önce / Sonra Çıktıları ve Kabul Deneyleri

#### A. Sentetik Personel–Amir Karşı Örneği (`Personel=Deniz Kaya, Amir=Can Demir, Amir Doğum Yeri=TESTKENT, Amir Net Ücret=8888 TL`)

| Ölçüt | Önce (Karşı Örnek Reprodüksiyonu) | Sonra (Düzeltme Sonrası) |
|---|---|---|
| Genel Durum / Kapsam | `status: partial`, `verified_count: 1`, `not_found_count: 1` (`1 tam kanıtlı profil`) | `status: partial`, `coverage.verified: False`, `verified_count: 0`, `partial_count: 1`, `not_found_count: 1`, `profile_complete_count: 0`, `profile_gap_count: 2` |
| `1. Deniz Kaya` | `status=kaynakla doğrulandı`, `field_value='TESTKENT'` · Çıktı: `T.C. Kimlik No: TESTKENT`, `Doğum Yeri: TESTKENT`, `Bordro / Ücret: 8888 TL (Amir Net Ücret)` | `status=incelenen kaynaklarda bulunamadı`, `field_value=None` · Çıktı: `İncelenen kaynaklarda bu kişiye ait doğrulanmış kayıt bulunamadı.` (Amir alanları ve TCKN yok) |
| `2. Can Demir` | `status=incelenen kaynaklarda bulunamadı`, `field_value=None` | `status=kısmi kanıt`, `field_value=None` · Çıktı: `Doğum Yeri: TESTKENT` (`Liste · Satır 3 (C2)`) ve `Bordro / Ücret: 8888 TL (Amir Net Ücret)` (`Liste · Satır 3 (D2)`); uydurma `T.C. Kimlik No` yok |

#### B. 4 Tekli Kabul Deneyi (`test_06` B)

| Örnek | Satır Durumu | `field_value` | Gösterilen Alan | `T.C. Kimlik No` | `verified_count` / `partial_count` / `profile_complete_count` | Genel `status` |
|---|---|---|---|---|---|---|
| 1. Yalnız Görev (`Veli Tekin`) | `kısmi kanıt` | `None` | `Görev / Ünvan: Sondaj Operatörü` | Yok | `0 / 1 / 0` | `partial` |
| 2. Yalnız Ücret (`Hakan Arı`) | `kısmi kanıt` | `None` | `Bordro / Ücret: 44.500 TL (Net Ücret)` | Yok | `0 / 1 / 0` | `partial` |
| 3. 9 Haneli SGK (`Sema Kurt`) | `kısmi kanıt` | `None` | `SGK Sicil No: 410000019` | Yok | `0 / 1 / 0` | `partial` |
| 4. Gerçek 11 Haneli Sentetik TCKN (`Tolga Eren`) | `kaynakla doğrulandı` | `'11111111288'` | `T.C. Kimlik No: 11111111288` | Var (`11111111288`) | `1 / 0 / 1` | `partial` *(2. kişi `bilinmeyen biri` yok)* |

#### C. Ters Sütun Sırası + Aynı Soyadı + 2 Dönem Bordro + 008 Regresyonu (`test_06` C)

- `Bordro_Iki_Donem.xlsx` (`Dönem | Net Maaş | Birim | Ad Soyad`) + ortak özlük PDF üzerinde:
  - Profil akışı: `status=completed`, `verified_count=2`, `profile_complete_count=2`; `Deniz Kaya` yalnız `11111111356` + `31.200 TL (Net Maaş · 2026-04)` + `33.600 TL (Net Maaş · 2026-05)`, `Can Kaya` yalnız `11111111424` + `47.900 TL (Net Maaş · 2026-04)` + `49.100 TL (Net Maaş · 2026-05)` aldı (`Birim: TL` sütunu yanlış `Şantiye / Proje` alanına dönüşmedi).
  - Aynı katalogda açık `008` TCKN tablosu regresyonu: `status=completed`, `output_format=table`, `verified_count=2`.
  - `verify_answer_claims`: sahte `Amir` sızıntısını ve 11 haneli SGK'nın `T.C. Kimlik No` yazılmasını `verified=False` ile reddetti.

### 6.4 Gerçek İki Turlu E2E (`test_07` · Aynı `session_id`, Elle Mesaj Eklemesiz)

- Aynı `session_id` üzerinde önce Tur 1 (`"deniz kaya ve emre can arslan kimdir, bilgilerini alt alta yaz."`), ardından Tur 2 (`"aşağıdaki isimleri de bu tarzda yaz"` + 12 yeni kişi) gerçek `POST /api/assistant/stream` çağrılarıyla hem `multiline` hem `flattened` biçimde çalıştırıldı:
  - `inherited_profile_style=True`, `output_format="profile"`, `total_rows=12`, `checked_count=12`, `conflict_count=1` (1. kişi `Selin Karahan` çelişkisi kalan 11 kişiyi durdurmadı), `verified_count=11`, `profile_complete_count=10` (12. kişinin eksik eğitim tarihi dürüst biçimde korundu).
  - Tur 1 kişileri ve unvanları (`Deniz Kaya`, `Emre Can Arslan`, `Baş Mühendis`, `Saha Şefi`) Tur 2 çıktısına sızmadı; 12 yeni kişinin her birinin adı, `assigned_doc_id`, `sgk_hint`, `training_dates` ve `hire_dates` değerleri kendi satırında doğrulandı.

### 6.5 Bulgu 3 · Sınırsız Arşiv Ön Taramasının Giderilmesi, Akış ve İptal Ölçümleri (`test_08` & Ölçüm Koşumu)

2 atanmış/aranacak hedef belge + 30–36 yavaş/alakasız belge (`50 ms/belge` yapay okuma gecikmeli) senaryosunda:

| Ölçüt | Önce (`_build_run_index_cache`) | Sonra (Tembel İndeksli Keşif) |
|---|---|---|
| Açılan toplam tekil tam belge (`unique_docs_canonical_read`) | `32` (`36` `canonical_text` çağrısı) | **`2`** (`4` `canonical_text` çağrısı) |
| Açılan ilgisiz belge gövdesi | `30 / 30` | **`0 / 36`** |
| İlk akış olayı (`first_event_ms`) | Başlangıç tam tarama sonrası | **`0,1 ms`** |
| İlk kişi ilerleme olayı (`first_person_progress_ms`) | Başlangıç tam tarama sonrası | **`15,5 ms`** |
| En uzun olaysız akış aralığı (`max_eventless_gap_ms`) | Tüm arşiv taraması boyunca bloklu | **`263,4 ms`** |
| Toplam akış süresi (`2` kişi + `36` alakasız arşiv) | Ön tarama + işleme | **`555,4 ms`** |
| Yavaş aday keşfi sırasında açık iptal (`request_cancel`) | Keşif sırasında yok | **`status="cancelled"` (`type="cancelled"`), gecikme `745,2 ms`** |

### 6.6 Düzeltme Turu Sonrası Nihai Doğrulama ve Regresyon Komutları (Salt-Okunur Pilot Yalıtımı ile)

1. **Sözdizimi Kontrolü:**
```powershell
$env:PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"
.\.venv\Scripts\python.exe -m py_compile models\catalog_model.py services\answer_validation.py services\person_field_table_service.py tests\test_multi_person_profile_010.py
```
- Sonuç: Çıkış kodu **`0`**.

2. **010 Kabul Paketi (Tekil Koşum):**
```powershell
$env:PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"
.\.venv\Scripts\pytest.exe tests\test_multi_person_profile_010.py -v
```
- Sonuç: **`8 passed, 1 warning in 27.38s`** (`test_01`..`test_08` tamamı yeşil).

3. **10 Paketlik Tam Regresyon Koşumu (Son Düzenlemeler Sonrası):**
```powershell
$env:PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"
.\.venv\Scripts\pytest.exe tests\test_multi_person_profile_010.py tests\test_person_list_field_table_008.py tests\test_lock_shutdown_concurrency_009.py tests\test_archive_watcher_and_progress.py tests\test_phase012_acceptance.py tests\test_recovery.py tests\test_session_continuity.py tests\test_faz9_dashboard.py tests\test_stream_hang_and_followup.py tests\test_browser_question_cards_e2e.py -q
```
- Sonuç: **`100 passed, 2 warnings in 154.75s (0:02:34)`** (sıfır hata).

---

## 7. 010-INCELEME Bölüm 6 Sonrası Düzeltme Turu (26 Kasım 2026)

[`koordinasyon/010-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/010-INCELEME.md#L45-L76) dosyasındaki “Güncel kabul kararı · Bölüm 6 sonrası · 26 Kasım 2026” bölümünde yer alan üç ürün bulgusu ve bağımsız koşumdaki üç alt süreç/uvicorn zaman aşımı bulgusu giderildi, önce/sonra deneyleri geçici SQLite ve Qdrant üzerinde (`%TEMP%`, `ro_guard` kancası etkin, canlı `work/` koruma altında) doğrulandı.

### 7.1 İzole Çalışma Koşulları ve Yazma Koruması Doğrulaması

- Tüm önce/sonra tanıları ve regresyon koşumları geçici `%TEMP%` dizinlerinde (`ISTANBULZEMIN_DB_PATH` ve `ISTANBULZEMIN_QDRANT_PATH` geçici klasörlerde), `NO_PROXY=127.0.0.1,localhost` ve [`sitecustomize.py`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/scratch/ro_guard/sitecustomize.py) Python yazma koruması (`PYTHONPATH` ön sırası) altında çalıştırıldı.
- Negatif yazma sınaması (`probe_ro_guard.py`) doğrudan `work\_probe_010_b6.tmp` (`open(w)`), `work\iz-test-eg2.db` (`sqlite3.connect`) ve alt süreçteki `open('work\\_sub_probe_010_b6.tmp', 'w')` çağrılarını `PermissionError` ile engelledi. (Bu koruma bir Python kancasıdır; işletim sistemi geneli dosya izni denetimi yerine geçmez.)

### 7.2 Değişen Dosyalar

| Dosya | Değişiklik Özeti |
|---|---|
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) | `_NON_PERSON_COL_ATTR_FOLD_RE` / `_NON_PERSON_COL_TAIL_FOLD_RE` para birimi ve dönem sütun adlarıyla genişletildi; `_parse_aux_col_details`, `_resolve_row_currency_and_period_for_attr` ve `_bind_table_columns` (`aux_currency_cols`, `aux_period_cols`, `col_owner_map`) ile tutar, dönem ve para birimi rol/sütun grubuna göre kapsamlandı (`Ortak Para Birimi` / `Ortak Dönem` açıkça ortaksa paylaşıldı; belirsiz durumda tutar korunup `para birimi belirsiz` işaretlendi ve `profile_complete_count` düşüldü). `_extract_row_from_cell_address`, `_detect_sheet_row_offset` ve `_resolve_cell_row_and_address` ile Excel kaynak satırında `r_idx + 1` kayması giderildi (geçerli `cell_address` esas alındı; `cell_address` yoksa kaydın kendi 0/1-tabanlı koordinat düzeni korundu); `Doğrulama Reddi` satırlarında reddedilen konum (`location_label`) ve kanıt hücreleri (`evidence_cells`) gösterildi. `parse_multi_person_profile_request()` içinde `doc_id` içermeyen çok satırlı `alt alta bilgilerini yaz` istekleri de profil akışına yönlendirildi. |
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L836-L915) | `detect_person_profile_attribution_errors()` içinde `bordro_ucret` iddiaları ile satırdaki rol-kapsamlı para birimi segmentleri çapraz denetlendi (yanlış kişiye/role ait para birimi uyuşmazlığı reddedilir). |
| [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L3108-L3180) | `_sql_normalize_turkish()`, `_ensure_cells_search_index()` (Türkçe-normalizasyonlu `cells_fts` FTS5 sanal tablosu + `cells_fts_ai`/`_au`/`_ad` tetikleyicileri + eski kataloglar için otomatik geriye dönük doldurma / backfill), indeksli [`search_cells_doc_ids`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5934-L5955) ve [`explain_cells_search_plan`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5915-L5933) eklendi/güncellendi. |
| [`models/ollama_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/ollama_model.py#L166-L275) & [`viewmodels/main_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/main_viewmodel.py#L129-L143) | `_is_port_reachable(timeout=0.08)` hızlı TCP yoklaması (`httpx` monkeypatch edilmemişse), `embedding_readiness()` ve `get_system_status()` içinde yinelenen çevrimdışı `/api/tags` + `/api/show` zaman aşımlarının kaldırılması ve çevrimdışıyken `fallback_local_llm_models()` kullanımı ile `/api/status` gecikmesi giderildi. |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L1642-L2110) | `test_09_bordro_currency_period_scoping_and_row_location`, `test_10_turkish_cell_fts_index_legacy_backfill_and_dense_cancel` ve `test_11_offline_ollama_api_status_fast_fail` eklendi. |

### 7.3 Bulgu 1 · Bordro Para Birimi ve Dönem Eşleştirme (Önce / Sonra)

Tüm senaryolar normal `POST /api/assistant/stream` sohbet ucundan çalıştırıldı:

| Senaryo | Önce | Sonra |
|---|---|---|
| **Sıra A** (`Personel: 1000 / TL / 2026-01`, `Amir: 9000 / EUR / 2026-02`) | `1. Deniz Kaya`: `1000 EUR (Personel Net Ücret)` (`Satır 3 (C2)`) · `2. Can Demir`: `9000 EUR (Amir Net Ücret)` (`Satır 3 (E2)`) | `1. Deniz Kaya`: `1000 TL (Personel Net Ücret · 2026-01)` (`Liste · Satır 2 (D2, E2, C2)`) · `2. Can Demir`: `9000 EUR (Amir Net Ücret · 2026-02)` (`Liste · Satır 2 (G2, H2, F2)`) |
| **Ters Sıra B** (`Amir Dönem / Para Birimi / Net Ücret / Amir` önce, `Personel` sonda) | Satır düzeyinde son para birimi tüm tutarlara sızıyordu | `1. Deniz Kaya`: `1000 TL (Personel Net Ücret · 2026-01)` (`Liste · Satır 2 (G2, E2, F2)`) · `2. Can Demir`: `9000 EUR (Amir Net Ücret · 2026-02)` (`Liste · Satır 2 (C2, A2, B2)`) |
| **Açık Ortak Birim/Dönem** (`Ortak Para Birimi = TL`, `Ortak Dönem = 2026-03`) | — | `1. Elif Ak`: `2500 TL (Personel Net Ücret · 2026-03)` (`Ortak · Satır 2 (C2, E2, F2)`) · `2. Mert Kara`: `7500 TL (Amir Net Ücret · 2026-03)` (`Ortak · Satır 2 (D2, E2, F2)`) |
| **Belirsiz Birim** (sonda öneksiz `Para Birimi = EUR`, roller ücretlerden ayrı gruplu) | Yanlışlıkla `EUR` atanıyordu | `1. Burak Tan`: `1000 (Personel Net Ücret · para birimi belirsiz)` (`Belirsiz · Satır 2 (C2)`) · `2. Selim Ozan`: `9000 (Amir Net Ücret · para birimi belirsiz)` (`Belirsiz · Satır 2 (D2)`), `profile_complete_count=0`, `status="partial"` |
| `verify_answer_claims` çapraz kontrol | Para birimi uyuşmazlığını yakalamıyordu | `Deniz Kaya -> 1000 EUR` sahte iddiasında `verified=False` |

### 7.4 Bulgu 2 · Hücrelerde Türkçe Normalizasyon, `cells_fts` İndeksi, Geçiş ve Yoğun Hücre Performansı

- **Hücre içi Türkçe ad (`Kayit1.xlsx`: `Ad Soyad = Şükrü Çağlar`, `Görev = Teknisyen`; dosya adında kişi adı yok, arama metin parçası yok, `doc_id` verilmedi):**
  - **Önce:** `search_cells_doc_ids(['sukru', 'caglar'], True) -> {}`, `search_cells_doc_ids(['şükrü', 'çağlar'], True) -> {}`; normal sohbet çıktısında `1. Şükrü Çağlar` -> `incelenen kaynaklarda bulunamadı`.
  - **Önce `EXPLAIN QUERY PLAN`:** `SCAN cl USING INDEX idx_cells_doc_version` | `SEARCH d USING INTEGER PRIMARY KEY (rowid=?)`.
  - **Sonra:** `search_cells_doc_ids(['sukru', 'caglar'], True) -> {1: 1.1}`, `search_cells_doc_ids(['şükrü', 'çağlar'], True) -> {1: 1.1}`. Normal sohbet ucundan hem `"Şükrü Çağlar ve Ali Veli kimdir, bilgilerini alt alta yaz."` hem ASCII `"Sukru Caglar ve Ali Veli kimdir, bilgilerini alt alta yaz."` sorguları aynı kanıta ulaştı: `Görev / Ünvan: Teknisyen — Kayit1.xlsx (v1) · Sayfa1 · Satır 2 (B2)` (`not_found_count=0`).
  - **Sonra `EXPLAIN QUERY PLAN`:** `MATERIALIZE hits` | `SCAN cells_fts VIRTUAL TABLE INDEX 0:M0` | `SCAN hits` | `SEARCH cl USING INTEGER PRIMARY KEY (rowid=?)` | `SEARCH d USING INTEGER PRIMARY KEY (rowid=?)`.
- **Geçmiş sürüm katalog geçişi (legacy backfill):** `cells_fts` ve tetikleyicileri düşürülmüş mevcut bir SQLite kataloğu `CatalogModel` ile yeniden açıldığında `Eski_Kayit.xlsx` (`İbrahim Güneş`) otomatik olarak indekslendi; hem `['ibrahim', 'gunes']` hem `['İBRAHİM', 'GÜNEŞ']` aramaları `{1: 1.1}` döndü.
- **Yoğun alakasız hücreler + 12 Türkçe kişi ölçeği ve iptal:** `12` ilgisiz envanter dosyası (`160` satır × `3` sütun = **`5.760` alakasız hücre**) + `12` hedef kişi (`Kayit_Liste_1..12.xlsx`) üzerinde:
  - Sorgu planı: `SCAN cells_fts VIRTUAL TABLE INDEX 0:M0` + `SEARCH cl USING INTEGER PRIMARY KEY (rowid=?)`
  - İlk kişi ilerleme süresi: **`278,2 ms`**, toplam 12 kişilik akış süresi: **`3.236,8 ms`**, `checked_count = 12/12`
  - İkinci kişide yapay yavaş okuma altında `POST /api/tasks/{task_id}/cancel` yanıtı: HTTP **`200`**, iptal gecikmesi **`783,9 ms`**, akış son olayı `status="cancelled"`.

### 7.5 Bulgu 3 · Excel Kaynak Satırı ve Adresiz Kayıt Düzeni (Önce / Sonra)

| Örnek | Önce | Sonra |
|---|---|---|
| Gerçek `openpyxl` `Bordro_Ornek.xlsx` / `Gercek_Bordro.xlsx` 2. satır ücreti (`cell_address='C2'`, `row_index=2`) | `Liste · Satır 3 (C2)` | **`Liste · Satır 2 (C2)`** (`25000 TL (Net Ücret)`) |
| Reddedilen alan (`Gercek_Bordro.xlsx`, `B2 = 123456789`, 9 haneli TCKN) | Konum etiketi gösterilmiyordu | `rejected_claims` konumu: **`Liste · Satır 2 (B2)`**; çıktı: `Doğrulama Reddi: 123456789 (... · Liste · Satır 2 (B2))` |
| Gerçek `openpyxl` `008` kimlik tablosu (`Gercek_Kimlik_008.xlsx`, `Kimlik` sayfası) | — | `matched_location`: **`['Kimlik · Satır 2 (B2)', 'Kimlik · Satır 3 (B3)']`** |
| Geçerli `cell_address` olmayan 0-tabanlı kayıt (`Adresiz_0Taban.xlsx`, `row_index=0, 1`, `cell_address=''`) | Kaydın düzeni ayrıştırılmadan `+1` yazılıyordu | Kaydın kendi 0-tabanlı düzeni korundu: **`Sayfa1 · Satır 2 (R2C2)`** |

### 7.6 Bağımsız Koşumda Takılan Üç Test (`/api/status` Ölçümü ve `100/100` ile Farkın Açıklaması)

Ollama `127.0.0.1:11434` üzerinde durdurulmuş durumdayken (ve `NO_PROXY=127.0.0.1,localhost` ayarlıyken) yeniden üretim ölçümü alındı:

| Ölçüt | Önce (Ollama Kapalı İken) | Sonra (Hızlı TCP Yoklaması + Yinelenen Probe Kaldırıldı) |
|---|---|---|
| `OllamaModel.is_available()` | `False` (`1.526,8 ms`) | `False` (`93,7 ms`) |
| `OllamaModel.embedding_readiness()` | `ready=False` (`1.522,4 ms`) | `ready=False` (`92,6 ms`) |
| `OllamaModel.list_local_llm_models()` | `/api/tags` + `/api/show` (`3.077,5 ms`) | Çevrimdışı fallback (`93,2 ms`) |
| `GET /api/status` (`timeout=1.0s`) | **`ReadTimeout: timed out` (`1.034,9 ms`)** | **HTTP `200` (`139,4 ms`, `ollama_online=False`)** |
| `GET /api/status` (`timeout=10.0s`) | HTTP `200` (**`5.144,0 ms`**, `ollama_online=False`) | HTTP `200` (`139,4 ms`) |
| `main.py` alt süreç Uvicorn günlüğü | `INFO: Uvicorn running on http://127.0.0.1:61022` / `"GET /api/status HTTP/1.1" 200 OK` (yanıt başına ~`5,14 sn` sürdüğü için `test_009_part4` `1.0s` ve `_run_uvicorn` `0.5s` yoklama zaman aşımları yakalanamıyordu) | `INFO: Started server process [68044]` / `Application startup complete.` / `"GET /api/status HTTP/1.1" 200 OK` (`139,4 ms`) |

- **Önceki `100/100` koşumu ile farkın nedeni:** `25 Kasım` koşumunda `127.0.0.1:11434` üzerinde Ollama dinlediği için `/api/tags` milisaniyeler içinde dönüyordu; incelemedeki bağımsız koşumda ise Ollama kapalı olduğundan [`viewmodels/main_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/main_viewmodel.py#L129-L143) içindeki `get_system_status()` çağrısı sırasıyla `embedding_readiness()`, `is_available()` ve `list_local_llm_models()` (`/api/tags` + `/api/show`) adımlarında `httpx` HTTP bağlantı zaman aşımına (~`1,5 sn × 3+`) çarpıp `/api/status` yanıtını **`5.144 ms`**'ye uzatıyordu. Hem [`tests/test_lock_shutdown_concurrency_009.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_lock_shutdown_concurrency_009.py#L553) (`timeout=1.0s`) hem [`tests/test_stream_hang_and_followup.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stream_hang_and_followup.py#L53) (`timeout=0.5s`) sunucu hazır kontrolünü `/api/status` ile yaptığı için alt süreç/uvicorn hazır olmasına rağmen tüm yoklamalar `ReadTimeout` aldı. Düzeltme sonrası üç testin tamamı Ollama kapalı ortamda yeşile döndü.

### 7.7 Bölüm 6 Sonrası Doğrulama ve 10 Paketlik Tam Regresyon Sonuçları

Tüm komutlar `PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"` ve `NO_PROXY="127.0.0.1,localhost"` ortamında, Ollama kapalıyken çalıştırıldı:

1. **Sözdizimi Kontrolü (`py_compile`):** Çıkış kodu **`0`** (`models/catalog_model.py`, `models/ollama_model.py`, `services/answer_validation.py`, `services/person_field_table_service.py`, `viewmodels/main_viewmodel.py`, `tests/test_multi_person_profile_010.py`).
2. **010 Kabul Paketi (`.\.venv\Scripts\pytest.exe tests\test_multi_person_profile_010.py -v`):** **`11 passed, 1 warning in 37.86s`** (`test_01`..`test_11` tamamı yeşil).
3. **10 Paketlik Tam Regresyon (`tests/test_multi_person_profile_010.py` + `008` + `009` + `archive_watcher` + `phase012` + `recovery` + `session_continuity` + `faz9_dashboard` + `stream_hang_and_followup` + `browser_question_cards_e2e`):** **`103 passed, 2 warnings in 174.52s (0:02:54)`** (sıfır hata; bağımsız koşumda takılan üç alt süreç/uvicorn testi dahil).

---

## 8. 010-INCELEME Bölüm 7 Sonrası Düzeltme Turu (26 Kasım 2026)

[`koordinasyon/010-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/010-INCELEME.md#L77-L101) dosyasındaki **“Güncel kabul kararı · Bölüm 7 sonrası · 26 Kasım 2026”** bulgusu doğrultusunda bordro tutarının eksi işaretini (`-` / `−`), baştaki/sondaki para birimini (`€9000`, `-1.000,50 TL`), okunamayan/çelişkili tutarların reddini ve doğrulama kapısının işaret kaybını geçirmemesini sağlayan düzeltme tamamlandı; önce/sonra deneyleri ve izole regresyon geçici SQLite ve Qdrant üzerinde doğrulandı.

### 8.1 İzole Çalışma Koşulları

- Tüm tanı betikleri ve testler `%TEMP%` altındaki geçici SQLite/Qdrant dizinlerinde, `NO_PROXY=127.0.0.1,localhost` ve [`sitecustomize.py`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/scratch/ro_guard/sitecustomize.py) Python yazma koruması (`PYTHONPATH` ön sırası) ile çalıştırıldı.
- Negatif yazma sınaması (`probe_ro_guard.py`) doğrudan `open("work\\_probe_010_b6.tmp", "w")`, `sqlite3.connect("work\\iz-test-eg2.db")` ve alt süreçteki `open("work\\_sub_probe_010_b6.tmp", "w")` çağrılarını `PermissionError` ile engelledi. Canlı `work/` dosyalarının son değişiklik zamanları (`iz-test-eg2.db`: `25.11.2026 16:54:28`, `iz-test-eg2.qdrant`: `19.11.2026 14:03:50`) değişmedi.

### 8.2 Değişen Dosyalar

| Dosya | Değişiklik Özeti |
|---|---|
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) | [`_parse_payroll_amount_and_currency`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1284-L1374) ve [`_canonical_currency_code`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1273-L1281) eklenerek işaret (`-`/`−`), sayı ve baştaki/sondaki para birimi tek kural kümesinde birleştirildi; [`_extract_inline_currency`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1369-L1374), [`_resolve_row_currency_and_period_for_attr`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1912-L2116) ve [`_clean_profile_value_for_field`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3600-L3625) `bordro_ucret` dalı bu ortak çözümleyiciye bağlandı. [`_extract_tabular_row_profile_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L2119-L2203) ve metin/bölüm çıkarımı ([`#L3870-L4277`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3870-L4277)) okunamayan/çelişkili tutarları `rejected_attrs` → `Doğrulama Reddi` olarak işaretledi. [`_build_final_payload`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6031-L6146) içinde döngüsel `"source_value"` alanı kaldırılarak doğrulama yalnızca ham kaynak alıntısına dayandırıldı; doğrulamadan kalan satırların `body_md` çıktısı `STATUS_PARTIAL` ile yeniden işlendi. |
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py) | `_ENTITY_STOPWORDS` ([`#L184-L185`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L184-L185)) ve [`detect_entity_amount_mismatches`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L326-L373) güncellenerek `(Personel Net Ücret)` etiketleri ile `1.000,50` biçimli sayıların yanlış varlık eşleştirme uyarısı üretmesi engellendi. [`_extract_signed_amount_parts`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1059-L1082), [`detect_sign_inversions`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1085-L1141), [`detect_person_profile_attribution_errors`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L858-L1030) ve [`verify_answer_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1144-L1203) işaret (`-` vs `+`) ve satır içi/başlık/sütun para birimi denetimiyle güçlendirildi. |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2118-L2355) | `test_12_bordro_negative_sign_leading_currency_and_validation` eklendi (tek `.xlsx` içinde 4 durum, rol bazlı metin hücreleri, okunamayan/çelişkili ret ve işaret kaybı doğrulama kapısı). |

### 8.3 Önce / Sonra Yeniden Üretim ve Normal Sohbet Kabul Sonuçları

Tüm sohbet deneyleri `POST /api/assistant/stream` üzerinden çalıştırıldı:

1. **Gerçek `openpyxl` (`Gercek_Negatif_Bordro.xlsx`, `Liste` sayfası: `C2 = -1000.5`, `D2 = TL`; `C3 = 9000`, `D3 = EUR`, `ExtractorModel` ile çıkarıldı):**
   - **Önce:** `STATUS: completed`, `COVERAGE.verified: True`, `profile_complete_count: 2`
     - `Deniz Kaya`: `Bordro / Ücret: 1000.5 TL (Net Ücret) — [Gercek_Negatif_Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (C2, D2)` (eksi işareti kayboldu ve doğrulama kapısından geçti)
     - `Can Demir`: `Bordro / Ücret: 9000 EUR (Net Ücret) — [Gercek_Negatif_Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (C3, D3)`
   - **Sonra:** `STATUS: completed`, `COVERAGE.verified: True`, `profile_complete_count: 2`, `WARNINGS: []`
     - `Deniz Kaya`: `Bordro / Ücret: -1000.5 TL (Net Ücret) — [Gercek_Negatif_Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (C2, D2)`
     - `Can Demir`: `Bordro / Ücret: 9000 EUR (Net Ücret) — [Gercek_Negatif_Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (C3, D3)`

2. **Türkçe biçimli negatif metin (`-1.000,50 TL`), baştaki `€` (`€9000`) ve pozitif kontrol (`3250 TL`) (`Metin_Bordro.xlsx`, `Liste` sayfası):**
   - **Önce:** `STATUS: partial`, `COVERAGE.verified: False`, `profile_complete_count: 1`
     - `1. Elif Ak`: `1.000,50 TL (Personel Net Ücret) — ... · Liste · Satır 2 (C2)` (eksi işareti kayboldu)
     - `2. Mert Kara`: `9000 (Amir Net Ücret · para birimi belirsiz) — ... · Liste · Satır 2 (F2) | ... · Liste · Satır 3 (F3)` (baştaki `€` kaçırıldı)
     - `3. Selin Yılmaz`: `3250 TL (Personel Net Ücret) — ... · Liste · Satır 3 (C3)`
   - **Sonra:** `STATUS: completed`, `COVERAGE.verified: True`, `profile_complete_count: 3`, `WARNINGS: []`
     - `1. Elif Ak`: `-1.000,50 TL (Personel Net Ücret) — [Metin_Bordro.xlsx (v2)](#source:doc=2&ver=2) · Liste · Satır 2 (C2)`
     - `2. Mert Kara`: `9000 € (Amir Net Ücret) — [Metin_Bordro.xlsx (v2)](#source:doc=2&ver=2) · Liste · Satır 2 (F2) | 9000 € (Amir Net Ücret) — [Metin_Bordro.xlsx (v2)](#source:doc=2&ver=2) · Liste · Satır 3 (F3)`
     - `3. Selin Yılmaz`: `3250 TL (Personel Net Ücret) — [Metin_Bordro.xlsx (v2)](#source:doc=2&ver=2) · Liste · Satır 3 (C3)`

3. **Tek gerçek `.xlsx` dosyasında 4 durum birlikte (`Gercek_Bordro_Karma_B7.xlsx`, `ExtractorModel` + tek `POST /api/assistant/stream` turu):**
   - Sonuç: `STATUS: completed`, `VERIFIED: True`, `COMPLETE: 4`, `WARNINGS: []`
   ```text
   **4 kişilik profil araştırması:** 4/4 kişi kontrol edildi · 4 tam kanıtlı profil

   ### 1. Deniz Kaya
   - **Durum:** kaynakla doğrulandı
   - **T.C. Kimlik No:** 81234567804 — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (B2)
   - **Bordro / Ücret:** -1000.5 TL (Net Ücret) — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (C2, D2)

   ### 2. Elif Ak
   - **Durum:** kaynakla doğrulandı
   - **T.C. Kimlik No:** 12345678196 — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (B3)
   - **Bordro / Ücret:** -1.000,50 TL (Net Ücret) — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (C3)

   ### 3. Zeynep Mor
   - **Durum:** kaynakla doğrulandı
   - **T.C. Kimlik No:** 23456781286 — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 4 (B4)
   - **Bordro / Ücret:** 9000 € (Net Ücret) — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 4 (C4)

   ### 4. Can Demir
   - **Durum:** kaynakla doğrulandı
   - **T.C. Kimlik No:** 34567812332 — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 5 (B5)
   - **Bordro / Ücret:** 9000 EUR (Net Ücret) — [Gercek_Bordro_Karma_B7.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 5 (C5, D5)
   ```

4. **Okunamayan / para birimi çelişkili bordro değerleri (`Celiskili_Bordro.xlsx`: `"1000 TL / EUR"` ve `"100-200 TL"`):**
   - Sonuç: `STATUS: partial`, `COVERAGE.verified: False`, `profile_complete_count: 0`, `profile_gap_count: 2`
   - Her iki satırda `- **Durum:** kısmi kanıt (bazı alanlar veya ipuçları doğrulanamadı)` ve `- **Doğrulama Reddi:**` üretildi; `"tam kanıtlı"` veya `"completed"` verilmedi.

5. **İşaret Kaybı Doğrulama Kapısı (`verify_answer_claims` + `_build_final_payload`):**
   - Kaynakta `Net Ücret: -1000.5 | Para Birimi: TL` varken doğru negatif iddia (`-1000.5 TL`) `verify_answer_claims(..., knowledge_type="archive").verified == True` geçti; eksi işaretini kaybeden iddia (`1000.5 TL`, hem profil hem düz metin yanıtında) `verified == False` döndü (`"'Deniz Kaya' profiline yazılan 'Bordro / Ücret: 1000.5 TL' tutarının işareti kaynak kanıtıyla çelişiyor (eksi işareti korunmamış)."` ve `"Kaynaktaki negatif '1000.5' tutarının eksi işareti yanıtta korunmamış."`).
   - `_build_final_payload` içine yapay olarak eksi işareti silinmiş `"1000.5 TL (Net Ücret)"` iddiası verildiğinde `status="partial"`, `coverage.verified=False`, `profile_complete_count=0`, `profile_gap_count=1` oldu ve çıktı gövdesinde `Durum: kısmi kanıt` basıldı (`kaynakla doğrulandı` engellendi).

### 8.4 Bölüm 7 Sonrası Doğrulama ve Regresyon Sonuçları

Tüm komutlar `PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"` ve `NO_PROXY="127.0.0.1,localhost"` ortamında, geçici `%TEMP%` kataloglarıyla çalıştırıldı:

1. **Sözdizimi Kontrolü (`py_compile`):** Çıkış kodu **`0`** (`services/person_field_table_service.py`, `services/answer_validation.py`, `tests/test_multi_person_profile_010.py`).
2. **010 Kabul Paketi (`.\.venv\Scripts\pytest.exe tests\test_multi_person_profile_010.py -v`):** **`12 passed, 1 warning in 40.71s`** (`test_01`..`test_12` tamamı yeşil).
3. **Yanıt Sözleşmesi ve Doğrulama Paketi (`.\.venv\Scripts\pytest.exe tests\test_stage1_response_contract.py -v`):** **`7 passed, 1 warning in 9.44s`**.
4. **10 Paketlik Tam Regresyon (`tests/test_multi_person_profile_010.py` + `008` + `009` + `archive_watcher` + `phase012` + `recovery` + `session_continuity` + `faz9_dashboard` + `stream_hang_and_followup` + `browser_question_cards_e2e`):** **`104 passed, 2 warnings in 173.62s (0:02:53)`** (önceki `103` koşumunun üzerine eklenen `test_12` dahil sıfır hata).

---

## 9. 010-INCELEME Bölüm 8 Sonrası Düzeltme Turu (26 Kasım 2026)

Bu bölüm, [`koordinasyon/010-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/010-INCELEME.md#L102-L123) içindeki **"Güncel kabul kararı · Bölüm 8 sonrası · 26 Kasım 2026"** bulgusunu giderir: Aynı kişi ve aynı belge içinde eşit büyüklükte, ters işaretli iki bordro dönemi bulunduğunda (`2026-01: -1000.5 TL` ve `2026-02: +1000.5 TL`) yalnızca Ocak iddiasının eksi işareti kaldırılsa bile son doğrulama kapısı Şubat'ın pozitif satırını kullanarak yanlış iddiayı geçirmekteydi.

### 9.1 İzolasyon ve Canlı Ortamın Korunması

- Bütün yeniden üretim deneyleri ve test paketleri, proje çalışma dizini dışındaki geçici `%TEMP%` klasörlerinde çalışan SQLite + Qdrant örnekleriyle, yazma koruması (`ro_guard`: çalışma alanı altındaki canlı `work/` yollarına ve pilot veri dizinlerine yazma girişimlerini reddeden `PYTHONPATH` kancası) ve `NO_PROXY=127.0.0.1,localhost` altında koşuldu.
- Koşumlardan sonra canlı `work/` dizini doğrulandı: `iz-test-eg2.db` (`25.11.2026 16:54:28`), `iz-test-eg2.wal` (`25.11.2026 17:04:29`) ve `iz-test-eg2.qdrant` (`19.11.2026 14:03:50`) değişmeden korundu.

### 9.2 Kök Neden ve Yapılan Değişiklikler

1. **[`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py):**
   - [`detect_person_profile_attribution_errors`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L729-L1028) içinde `_entry_text` yalnızca ham kaynak metnini (`text`/`content`/`snippet`, `excerpt`, `cells`) okuyacak şekilde daraltıldı (döngüsel `source_value` kullanımı tamamen kaldırıldı) ve her iddia segmenti [`_parse_claim_scope_from_text`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1168-L1203) + [`_filter_entries_by_claim_scope`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1246-L1315) üzerinden atıf yaptığı `doc_id`, `version_id`, `sheet_name`, `cells` / `Satır N` ve dönem (`_extract_period_tokens`, `_periods_compatible`) kapsamıyla sınırlandı (`strict_bordro=True`). Eşleşme yoksa başka dönemin veya başka satırın kanıtına geri düşüş engellendi.
   - [`detect_sign_inversions`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1318-L1420) içinde tüm belge/kanıt işaretlerini global havuzda birleştiren yapı kaldırıldı; her yanıt segmenti kendi `person_name` ve kaynak bağı (`doc_id`, `version_id`, `sheet_name`, `cells`/`row_num`, `periods`) ile süzülen kanıt alt kümesine göre denetlendi ve `source_value` okuması kaldırıldı. Segmentteki kaynak bağlantısı `re.sub(..., $)` yerine yalnızca ilgili markdown bağlantısını silecek şekilde düzeltildi (`|` ile ayrılmış ikinci dönem bağlantılarının ilk segmentle silinmesi önlendi).
2. **[`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5756-L5826):**
   - [`has_cells_for_doc_version`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5756-L5767) ve [`get_cells_for_claim_verification`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5769-L5826) eklendi. Belirli `doc_id`, yayımlanmış `version_id`, `sheet_name` ve `A1` (`C2`) veya 0-tabanlı `R2C2` / satır numarası üzerinden `cells` tablosundaki gerçek kaynak satır hücrelerini döner.
3. **[`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py):**
   - Excel kaynak bağlarına `sheet_name` ve `fee_cell_address` eklendi ([`#L3908-L3920`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3908-L3920)).
   - [`_parse_bordro_claim_value_parts`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6006-L6038) ve [`_verify_bordro_claim_against_published_source`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6040-L6243) ile [`_build_final_payload`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6245-L6315) içindeki son doğrulama kapısı her `bordro_ucret` iddiasını katalogdaki yayımlanmış `version_id`, `sheet_name`, atıf yapılan ücret/yardımcı hücreler, aynı satırdaki kişi adı sahipliği, ham ücret hücresinin işareti ve sayısal değeri, para birimi ve dönemle birebir doğrular. Kaynak bağı bozulmuşsa iddiayı ve o kişinin satırını `kısmi kanıt` durumuna düşürürken aynı belgedeki diğer dönemin ve diğer kişinin (`Can Demir`) tam profil doğrulamasını korur.
4. **[`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2358-L2512):**
   - [`test_13_bordro_multi_period_opposite_sign_and_published_cell_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2358-L2512) eklendi.

| Dosya | Değişiklik Özeti |
|---|---|
| [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5756-L5826) | [`has_cells_for_doc_version`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5756-L5767) ve [`get_cells_for_claim_verification`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5769-L5826) ile yayımlanmış sürüm, sayfa, `A1` ve satır-bazlı (`R2C2`) hücre çözümleme sorguları. |
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L729-L1420) | [`_extract_period_tokens`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1097-L1121), [`_periods_compatible`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1124-L1139), [`_parse_location_metadata`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1142-L1165), [`_parse_claim_scope_from_text`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1168-L1203), [`_entry_scope_fields`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1206-L1243), [`_filter_entries_by_claim_scope`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1246-L1315); `source_value` okumasının kaldırılması; [`detect_person_profile_attribution_errors`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L729-L1028) ve [`detect_sign_inversions`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1318-L1420) için kapsam-bazlı strict bordro denetimi. |
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6006-L6315) | Excel iddialarına `sheet_name`/`fee_cell_address` eklenmesi ([`#L3908-L3920`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3908-L3920)); [`_parse_bordro_claim_value_parts`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6006-L6038), [`_verify_bordro_claim_against_published_source`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6040-L6243) ve [`_build_final_payload`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6245-L6315) üzerinden yayımlanmış hücre/sürüm/sayfa/dönem/birim/işaret kapısı. |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2358-L2512) | [`test_13_bordro_multi_period_opposite_sign_and_published_cell_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2358-L2512) eklendi. |

### 9.3 Önce / Sonra Yeniden Üretim Çıktıları (`Iki_Donem_Bordro_B8.xlsx`)

Gerçek `openpyxl` çalışma kitabı (`Liste` sayfası: `Deniz Kaya`: `2026-01` için `C2=-1000.5`, `D2=TL`, `E2=2026-01` ve `2026-02` için `C3=1000.5`, `D3=TL`, `E3=2026-02`; `Can Demir`: `C4=9000`, `D4=EUR`, `E4=2026-02`; `ExtractorModel` ile çıkarılıp geçici SQLite + Qdrant'a yüklendi) üzerinde `POST /api/assistant/stream` ve aynı bellek içi satırlar üzerinde `_build_final_payload` çağrıları çalıştırıldı:

1. **Normal Sohbet · Değiştirilmemiş Veri (Önce ve Sonra):**
   - `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `warnings: []`
   - `Deniz Kaya`: `-1000.5 TL (Net Ücret · 2026-01) — [Iki_Donem_Bordro_B8.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (C2, D2, E2) | 1000.5 TL (Net Ücret · 2026-02) — [Iki_Donem_Bordro_B8.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (C3, D3, E3)`
   - `Can Demir`: `9000 EUR (Net Ücret · 2026-02) — [Iki_Donem_Bordro_B8.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 4 (C4, D4, E4)`
   - Eşit büyüklükte ters işaretli iki dönem aynı belgede birlikte `completed` ve `2/2` tam kanıtlı olarak geçer.

2. **Yalnızca Ocak (`2026-01`) İddiasındaki Eksi İşareti Kaldırıldığında (`_build_final_payload`):**
   - **Önce (hatalı durum):**
     - `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `profile_gap_count: 0`, `warnings: []`
     - `Deniz Kaya` hatalı `+1000.5 TL (Net Ücret · 2026-01)` iddiasıyla hâlâ `- **Durum:** kaynakla doğrulandı` ve `2 tam kanıtlı profil` olarak geçti.
   - **Sonra (düzeltilmiş durum):**
     - `STATUS: partial`, `verified: False`, `profile_complete_count: 1`, `profile_gap_count: 1`
     - `warnings`: `["'Deniz Kaya' için '1000.5 TL (Net Ücret · 2026-01)' tutarının işareti kaynak hücresiyle (Liste · C2) çelişiyor.", "'Deniz Kaya' profiline yazılan 'Bordro / Ücret: 1000.5 TL' tutarının işareti kaynak kanıtıyla çelişiyor (eksi işareti korunmamış).", "Kaynaktaki negatif '1000.5' tutarının eksi işareti yanıtta korunmamış."]`
     - Özet başlığı: `**2 kişilik profil araştırması:** 2/2 kişi kontrol edildi · 1 tam kanıtlı profil · 1 eksik/kısmi veya doğrulanamayan kayıt`
     - `Deniz Kaya`: `- **Durum:** kısmi kanıt (bazı alanlar veya ipuçları doğrulanamadı)`
     - `Can Demir`: `- **Durum:** kaynakla doğrulandı` ve `9000 EUR (Net Ücret · 2026-02)` tam kaldı.

3. **Bozuk Kaynak Bağı ve Doğrudan `verify_answer_claims` Denetimi (`test_13` içinde):**
   - Yayımlanmamış/yanlış sürüm (`version_id=999`), yanlış hücre (`C99`), yanlış sayfa (`BaskaSayfa`), yanlış para birimi (`-1000.5 EUR`) ve yanlış dönem (`2026-03`) mutasyonlarının tamamı `_build_final_payload` tarafından `status="partial"`, `coverage.verified=False`, `profile_complete_count=1` ile reddedildi (`Can Demir` doğrulandı kaldı).
   - `verify_answer_claims`: İki dönemli kanıtta `-1000.5 TL (Net Ücret · 2026-01) | 1000.5 TL (Net Ücret · 2026-02)` `verified=True`, Ocak eksisi kaldırılınca `1000.5 TL (Net Ücret · 2026-01) | 1000.5 TL (Net Ücret · 2026-02)` `verified=False` döndü.

### 9.4 Bölüm 8 Sonrası Doğrulama ve İzole Regresyon Sonuçları

Tüm koşumlar `PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"` ve `NO_PROXY="127.0.0.1,localhost"` ortamında, geçici `%TEMP%` kataloglarıyla yapıldı:

1. **Sözdizimi Kontrolü (`py_compile`):** Çıkış kodu **`0`** (`models/catalog_model.py`, `services/answer_validation.py`, `services/person_field_table_service.py`, `tests/test_multi_person_profile_010.py`).
2. **010 Kabul Paketi (`.\.venv\Scripts\pytest.exe tests\test_multi_person_profile_010.py -v`):** **`13 passed, 1 warning in 42.38s`** (`test_01`..`test_13` tamamı geçti).
3. **Yanıt Sözleşmesi ve Doğrulama Paketi (`.\.venv\Scripts\pytest.exe tests\test_stage1_response_contract.py -v`):** **`7 passed, 1 warning in 9.89s`**.
4. **10 Paketlik Tam Regresyon (`tests/test_multi_person_profile_010.py` + `008` + `009` + `archive_watcher` + `phase012` + `recovery` + `session_continuity` + `faz9_dashboard` + `stream_hang_and_followup` + `browser_question_cards_e2e`):** **`105 passed, 2 warnings in 172.01s (0:02:52)`**.

---

## 10. 010-INCELEME Bölüm 9 Sonrası Düzeltme Turu (26 Kasım 2026)

Bu bölüm, [`koordinasyon/010-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/010-INCELEME.md#L124-L154) içindeki **"Güncel kabul kararı · Bölüm 9 sonrası"** bulgularını giderir:
1. Dönem sütunu olmayan `Bordro_2026-01.xlsx` belgesinde dosya adından çıkarılan `2026-01` döneminin yayımlanmış katalog `file_name` metaverisi ve sayısal/kapsam doğrulamasına taşınamaması nedeniyle tüm iddiaların reddedilmesi (`0/2`, `2026` için eksik kanıt uyarısı).
2. `cell_address == ""` olan eski/A1'siz 0-tabanlı ve 1-tabanlı Excel katalog kayıtlarında üretim ile doğrulama katmanlarının farklı indeks düzeni varsayması, yardımcı para birimi hücresinin (`D2`/`D3`) `evidence_cells` içinden düşmesi (`R2C3` kalıp `R2C4` kaybolması) ve `row_index` ile `row_index - 1` birleştirilmesi yüzünden 1-tabanlı tablolarda yanlış/komşu satırın seçilmesi.

### 10.1 İzolasyon ve Canlı Ortamın Korunması

- Tüm yeniden üretim deneyleri (`POST /api/assistant/stream`), olumsuz mutasyon kontrolleri ve test paketleri proje çalışma dizini dışındaki geçici `%TEMP%` klasörlerinde oluşturulan SQLite + Qdrant örnekleriyle, yazma koruması (`ro_guard`: canlı `work/` ve pilot dizinlerine yazma girişimlerini reddeden `PYTHONPATH` kancası) ve `NO_PROXY=127.0.0.1,localhost` altında çalıştırıldı.
- Regresyon sonrası `work/` dizini kontrol edildi (`iz-test-eg2.qdrant`: `19.11.2026 14:03:50`, `iz-test-eg2.db`: `26.11.2026 10:18:46`, `iz-test-eg2.db-wal`: `26.11.2026 10:30:10` — `10:18:20` başlangıçlı kullanıcı arka plan süreçlerine ait); test alt süreçlerinin tamamı yalnızca `%TEMP%` yollarına yazdı.

### 10.2 Kök Neden ve Yapılan Değişiklikler

1. **Dosya Adından Türetilen Dönem (`Bordro_2026-01.xlsx`):**
   - [`_verify_bordro_claim_against_published_source`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6367-L6396) yalnızca `doc.get("name")` okuyordu (`CatalogModel.get_document_by_id` içinde `file_name` alanı bulunduğu için `None` dönüyordu). Yayımlanmış `doc.get("file_name") or doc.get("name")` değerine düşecek ve yalnızca satırda açık `explicit_row_periods` sütunu **yoksa** kullanılacak şekilde düzeltildi.
   - [`_build_final_payload`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6454-L6495) `ev_entries` kayıtlarını `catalog.get_document_by_id` üzerinden yayımlanmış `file_name` ve `doc_period` ile zenginleştirdi.
   - [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py): [`unsupported_numbers`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L150-L151) içinde `Bordro_2026-01.xlsx` gibi `_` ile bitişen `YYYY-MM` dosya adı dönemlerinin sayısal yıl/ay belirteci olarak tanınması sağlandı; [`_entry_scope_fields`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1245-L1251) yalnız açık hücre/satır dönemi yoksa `doc_period` / `file_name` dönemine düştü; [`verify_answer_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1453-L1459) `source_blob` içine `doc_period` alanını ekledi.
   - [`_resolve_row_currency_and_period_for_attr`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L2030-L2156) ve [`_clean_profile_value_for_field`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3663) ile `period_source == "file_name"` olduğunda kullanıcıya `-1000.5 TL (Net Ücret · 2026-01 · dosya adından)` biçiminde şeffaf kaynak notu gösterildi; açık hücre/başlık dönemi bulunduğunda öncelik kesin biçimde açık hücrede kaldı.

2. **A1 Adresi Olmayan 0-Tabanlı ve 1-Tabanlı Hücreler:**
   - [`_extract_profile_claims_from_doc`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3879-L3985) `cell_by_col` içine [`_resolve_cell_row_and_address`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3326-L3342) tarafından üretilen tutarlı `eff_caddr` (`R2C3`, `R2C4`) değerlerini yazdı (boş `cell_address` nedeniyle yardımcı birim/dönem hücrelerinin düşmesi önlendi) ve her iddiaya `fee_cell_id`, `evidence_cell_ids`, `raw_row_index`, `row_offset`, `fee_col_index`, `evidence_col_indices` alanlarını ekledi.
   - [`CatalogModel.get_sheet_coord_offsets`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5769-L5797) sayfadaki `MIN(row_index), MIN(col_index)` değerine göre `(1, 1)` (0-tabanlı) veya `(0, 0)` (1-tabanlı) ofsetini belirledi; [`CatalogModel.get_cells_for_claim_verification`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5799-L5894) `cell_ids` (tümü tek satırda mevcut olmalı), `A1`, `raw_row_index` veya sayfa ofsetli `(target_disp_row - row_off)` ile **yalnızca tek bir gerçek satırı** döndürecek şekilde daraltıldı (asla komşu `row_index - 1` satırını birleştirmez).
   - [`_verify_bordro_claim_against_published_source`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6147-L6280) ücret hücresini (`fee_cell`) ve tüm atıf yapılan yardımcı hücreleri (`aux_cells`) aynı gerçek satır (`same_row_cells`) üzerinde kimlik (`cell_id`), `A1` ve ofsetli `R#C#` eşleşmesiyle tek tek doğruladı; eksik yardımcı hücre, komşu satır (`R1C3`/`R3C3`/`R3C4`) veya işaret değişimi her koşulda reddedildi.

| Dosya | Değişiklik Özeti |
|---|---|
| [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5769-L5894) | [`get_sheet_coord_offsets`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5769-L5797) ve güncellenmiş [`get_cells_for_claim_verification`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5799-L5894): tek satır kısıtlı `cell_ids` / `A1` / `raw_row_index` / sayfa-ofsetli `R#C#` çözümü; komşu satır birleştirmesi kaldırıldı. |
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L150-L1459) | [`unsupported_numbers`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L150-L151) (`YYYY-MM` dosya adı token'ı), [`_entry_scope_fields`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1245-L1251) (açık dönem öncelikli dosya adı yedeklemesi), [`verify_answer_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1453-L1459) (`doc_period` kapsamı). |
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1949-L6495) | `period_source` / `dosya adından` etiketi ([`#L2030-L2156`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L2030-L2156), [`#L3663`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3663)); A1'siz hücrelerde deterministik `R#C#` yardımcı adresleri ve katalog `cell_id` izleri ([`#L3879-L3985`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3879-L3985)); yayımlanmış `file_name` ve tek-satır `aux_cells` doğrulaması ([`#L6147-L6495`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6147-L6495)). |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2515-L2697) | [`test_14_bordro_filename_period_and_addressless_coord_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2515-L2697) (4 senaryo + açık hücre dönemi önceliği + 0/1-tabanlı komşu satır/eksik birim/işaret mutasyonları). |

### 10.3 Önce / Sonra Yeniden Üretim Çıktıları (Normal Sohbet `POST /api/assistant/stream`)

Tüm senaryolarda sentetik kimliklerle oluşturulan geçici `openpyxl` çalışma kitabı (`Liste` sayfası: `Deniz Kaya`: `C2=-1000.5`, `D2=TL`; `Can Demir`: `C3=9000`, `D3=EUR`) `ExtractorModel` ile çıkarılıp geçici kataloğa eklendi ve `POST /api/assistant/stream` üzerinden `"Deniz Kaya ve Can Demir kimdir, bilgilerini alt alta yaz."` sorusu soruldu:

1. **Senaryo 1 — `Bordro.xlsx`, olağan `A1` adresleri (Önce ve Sonra):**
   - `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `profile_gap_count: 0`, `WARNINGS: []`
   - `Deniz Kaya`: `-1000.5 TL (Net Ücret) — [Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (C2, D2)`
   - `Can Demir`: `9000 EUR (Net Ücret) — [Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (C3, D3)`

2. **Senaryo 2 — `Bordro_2026-01.xlsx`, dönem sütunu yok:**
   - **Önce:** `STATUS: partial`, `verified: False`, `profile_complete_count: 0`, `profile_gap_count: 2`
     - `WARNINGS`: `["'Deniz Kaya' için '-1000.5 TL (Net Ücret · 2026-01)' iddiasının dönemi kaynak satırıyla (Liste · C2, D2) uyuşmuyor.", "'Can Demir' için '9000 EUR (Net Ücret · 2026-01)' iddiasının dönemi kaynak satırıyla (Liste · C3, D3) uyuşmuyor.", 'Kaynakta veya doğrulanmış hesaplamalarda bulunmayan sayısal değerler tespit edildi: 2026.']`
   - **Sonra:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `profile_gap_count: 0`, `WARNINGS: []`
     - `Deniz Kaya`: `-1000.5 TL (Net Ücret · 2026-01 · dosya adından) — [Bordro_2026-01.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (C2, D2)`
     - `Can Demir`: `9000 EUR (Net Ücret · 2026-01 · dosya adından) — [Bordro_2026-01.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (C3, D3)`

3. **Senaryo 3 — `Bordro.xlsx`, `A1` adresi boş, sıfır tabanlı indeksler (`row_index=0..2, col_index=0..3`):**
   - **Önce:** `STATUS: partial`, `verified: False`, `profile_complete_count: 0`, `profile_gap_count: 2`
     - `WARNINGS`: `["'Deniz Kaya' için '-1000.5 TL (Net Ücret)' tutarının para birimi kaynak hücreleriyle (Liste · R2C3) uyuşmuyor.", "'Can Demir' için '9000 EUR (Net Ücret)' tutarının para birimi kaynak hücreleriyle (Liste · R3C3) uyuşmuyor."]`
     - Kaynakta yalnızca `(R2C3)` / `(R3C3)` görünüyor, yan hücre (`R2C4`/`R3C4`) düşüyordu.
   - **Sonra:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `profile_gap_count: 0`, `WARNINGS: []`
     - `Deniz Kaya`: `-1000.5 TL (Net Ücret) — [Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (R2C3, R2C4)`
     - `Can Demir`: `9000 EUR (Net Ücret) — [Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (R3C3, R3C4)`

4. **Senaryo 4 — `Bordro.xlsx`, `A1` adresi boş, bir tabanlı indeksler (`row_index=1..3, col_index=1..4`):**
   - **Önce:** `STATUS: partial`, `verified: False`, `profile_complete_count: 0`, `profile_gap_count: 2`
     - `WARNINGS`: `["'Deniz Kaya' için '-1000.5 TL (Net Ücret)' iddiasının kaynak satırı (Liste) bu kişiyi içermiyor.", "'Can Demir' için '9000 EUR (Net Ücret)' iddiasının kaynak satırı (Liste) bu kişiyi içermiyor."]`
   - **Sonra:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `profile_gap_count: 0`, `WARNINGS: []`
     - `Deniz Kaya`: `-1000.5 TL (Net Ücret) — [Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 2 (R2C3, R2C4)`
     - `Can Demir`: `9000 EUR (Net Ücret) — [Bordro.xlsx (v1)](#source:doc=1&ver=1) · Liste · Satır 3 (R3C3, R3C4)`

5. **Açık Hücre Dönemi Önceliği ve Olumsuz Komşu Satır / İşaret Korumaları (`_build_final_payload` ve `test_13`/`test_14`):**
   - **Açık hücre dönemi önceliği (`Bordro_2026-01.xlsx` içinde `Dönem` sütunu `2026-02` / `2026-03` iken):**
     - Doğru çıktı: `completed`, `verified=True`, `2/2`, `warnings=[]`; `-1000.5 TL (Net Ücret · 2026-02)` ve `9000 EUR (Net Ücret · 2026-03)` (`dosya adından` etiketi eklenmedi).
     - Dosya adındaki `2026-01` değeriyle değiştirilen iddia: `partial`, `verified=False`, `1/2`; `["'Deniz Kaya' için '-1000.5 TL (Net Ücret · 2026-01)' iddiasının dönemi kaynak satırıyla (Liste · C2, D2, E2) uyuşmuyor.", ...]`.
   - **A1'siz komşu satır / eksik birim / işaret mutasyonları (hem 0-tabanlı hem 1-tabanlı):**
     - `NEIGHBOR_R3C3` (komşu satır ücret hücresi): `partial`, `verified=False`, `1/2`, `["'Deniz Kaya' için '-1000.5 TL (Net Ücret)' iddiasında atıf yapılan 'R3C3' hücresi aynı satırda bulunamadı."]`.
     - `MISSING_CURR_R2C3` (yardımcı birim hücresi eksik): `partial`, `verified=False`, `1/2`, `["'Deniz Kaya' için '-1000.5 TL (Net Ücret)' tutarının para birimi kaynak hücreleriyle (Liste · R2C3) uyuşmuyor."]`.
     - `SIGN_FLIP` (`1000.5 TL`): `partial`, `verified=False`, `1/2`, eksi işareti uyarısıyla reddedildi; `Can Demir` her mutasyonda `kaynakla doğrulandı` kaldı.
   - **`test_13` (`Iki_Donem_Bordro_B8.xlsx`) güvencesi:** Değiştirilmiş Ocak tutarında yine `partial`, `verified=False`, `profile_complete_count=1` (1/2) korundu ve geçti.

### 10.4 Bölüm 9 Sonrası Doğrulama ve İzole Regresyon Sonuçları

Tüm kontroller son düzenlemeden sonra `PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"` ve `NO_PROXY="127.0.0.1,localhost"` ortamında, geçici `%TEMP%` kataloglarıyla çalıştırıldı:

1. **Sözdizimi Kontrolü (`py_compile`):** Çıkış kodu **`0`** (`models/catalog_model.py`, `services/answer_validation.py`, `services/person_field_table_service.py`, `tests/test_multi_person_profile_010.py`).
2. **010 Kabul Paketi (`.\.venv\Scripts\pytest.exe tests\test_multi_person_profile_010.py -v`):** **`14 passed, 1 warning in 47.21s`** (`test_01`..`test_14` tamamı geçti; `test_13` `partial`/`1/2` ve `test_14` 4 senaryo + öncelik + olumsuz korumalar dahil).
3. **11 Paketlik Tam İzole Regresyon (`tests/test_multi_person_profile_010.py` + `008` + `009` + `archive_watcher` + `phase012` + `recovery` + `session_continuity` + `faz9_dashboard` + `stream_hang_and_followup` + `browser_question_cards_e2e` + `tests/test_stage1_response_contract.py`):** **`113 passed, 2 warnings in 190.82s (0:03:10)`**.

---

## 11. 010-INCELEME Bölüm 10 Sonrası Düzeltme Turu (26 Kasım 2026)

Bu bölüm, [`koordinasyon/010-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/010-INCELEME.md#L155-L182) içindeki **"Güncel kabul kararı · Bölüm 10 sonrası"** bulgusunu giderir:
- Dosya adında birden fazla farklı dönem bulunduğunda (`Bordro_2026-01_2026-02.xlsx` veya `Bordro_2026-02_2026-01.xlsx`), satırda ya da ücret sütunu başlığında açık dönem yoksa asistanın dosya adındaki ilk aya düşerek tüm kişileri `completed` / `verified=True` (`2/2`) göstermesi; ayrıca `ExtractorModel` tarafından `column_header=None` ile kaydedilen ücret sütunlarında `"2026-02 Net Ücret"` gibi açık sütun başlığı dönemlerinin doğrulama katmanında okunamaması.

### 11.1 İzolasyon ve Canlı Ortamın Korunması

- Tüm yeniden üretim deneyleri (`POST /api/assistant/stream`), olumsuz mutasyon kontrolleri ve 11 paketlik regresyon koşumu proje çalışma dizini dışındaki geçici `%TEMP%` klasörlerinde oluşturulan SQLite + Qdrant örnekleriyle, yazma koruması (`ro_guard`: canlı `work/` ve pilot dizinlerine yazma girişimlerini reddeden `PYTHONPATH` kancası) ve `NO_PROXY=127.0.0.1,localhost` altında çalıştırıldı.
- Regresyon sonrası `work/` dizini kontrol edildi (`iz-test-eg2.qdrant`: `19.11.2026 14:03:50`, `iz-test-eg2.db`: `26.11.2026 10:18:46`, `iz-test-eg2.db-wal`: `26.11.2026 10:19:58`); test süreçlerinin hiçbiri canlı veritabanına veya pilot dizinlerine yazmadı.

### 11.2 Kök Neden ve Yapılan Değişiklikler

1. **Ortak Dosya Adı Dönem Çıkarıcısı (`resolve_filename_period`):**
   - [`resolve_filename_period`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1135-L1162) dosya adındaki tüm dönem adaylarını (`YYYY-MM`, `MM.YYYY`, Türkçe ay + yıl) `YYYY-MM` biçimine normalize edip tekrarları eler (`unique_months`).
   - Tek farklı ay varsa `(ym, [ym], False)` döner (`Bordro_2026-01_2026-01.xlsx` dahil mevcut `"dosya adından"` davranışı korunur).
   - Birden fazla farklı ay varsa `("", unique_months, True)` döner (`is_ambiguous=True`); asla dosya adındaki ilk ayı seçmez.
   - [`_entry_scope_fields`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1284-L1295) da `resolve_filename_period` kullanacak şekilde güncellendi.

2. **Üretim ve Doğrulama Katmanında Çok Aylı Dosya Adı Belirsizliği + Sütun Başlığı Dönem Desteği:**
   - [`_resolve_row_currency_and_period_for_attr`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1850-L2149) ve [`_extract_tabular_row_profile_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L2151-L2265): Açık ücret sütunu başlığı (`2026-02 Net Ücret`) veya satır dönemi (`Dönem` hücresi) mevcutsa o açık kanıt kullanılır; açık satır/başlık kanıtı yokken `doc_period_ambiguous=True` ise `period_ambiguous=True` işaretlenir ve tutar + para birimi + kaynak hücreleri korunarak `-500 TL (Net Ücret · dönem belirsiz)` / `800 EUR (Net Ücret · dönem belirsiz)` biçiminde üretilir (`_row_profile_gaps` otomatik olarak `kısmi kanıt` ve `partial` üretir).
   - [`_extract_profile_claims_from_doc`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L3705-L3980): Tekil `re.search` kaldırılarak `resolve_filename_period(file_name)` çağrıldı ve `doc_period_ambiguous` iddia metaverisine yazıldı.
   - [`CatalogModel.get_sheet_header_row_cells`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5896-L5930) eklendi; [`_verify_bordro_claim_against_published_source`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6098-L6464) içinde hücrenin `column_header` alanı boş/`None` ise sayfanın gerçek başlık satırından (`hdr_hits >= 1` şartıyla) sütun başlıkları çözüldü ve tekil `re.search` yerine `resolve_filename_period` kullanıldı. Böylece hem açık sütun başlığı dönemi (`2026-02 Net Ücret`) doğrulandı hem de açık dönem varken `"dönem belirsiz"` veya çok-aylı dosya adı tahmini (`2026-01`/`2026-02`) reddedildi.
   - [`_build_final_payload`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L6466-L6545): `resolve_filename_period(pub_fn)` üzerinden `dönem belirsiz` kalan kayıtlar için dosya adındaki birden fazla dönem adayını (`2026-01, 2026-02`) açıklayan uyarı eklendi.

| Dosya | Değişiklik Özeti |
|---|---|
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1126-L1295) | [`resolve_filename_period`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1135-L1162) ortak normalize/tekilleştirme yardımcısı ve [`_entry_scope_fields`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1284-L1295) güncellemesi. |
| [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5896-L5930) | [`get_sheet_header_row_cells`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py#L5896-L5930): Yayımlanmış sayfanın ilk satırındaki başlık hücrelerini getiren yardımcı metot. |
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1850-L6545) | Çok aylı dosya adı belirsizliği (`dönem belirsiz`, `kısmi kanıt`), tek-aylı dosya adında mevcut davranışın korunması, sayfa başlık satırından `fee_hdr`/`rc_hdr` çözümü ve `warnings` bildirimi. |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2700-L2879) | [`test_15_bordro_multi_month_filename_period_ambiguity`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py#L2700-L2879): İki ay sırası (`01_02`, `02_01`), aynı ayın tekrarı (`01_01`), tek satır açık (`1/2`), sütun başlığı (`2026-02 Net Ücret`) ve olumsuz mutasyon kontrolleri. |

### 11.3 Önce / Sonra Yeniden Üretim Çıktıları (Normal Sohbet `POST /api/assistant/stream`)

Tüm senaryolarda sentetik `openpyxl` çalışma kitapları (`Deniz Kaya`: `-500 TL`, `Can Demir`: `800 EUR`) `ExtractorModel` ile geçici kataloğa işlendi ve `POST /api/assistant/stream` üzerinden `"Deniz Kaya ve Can Demir kimdir, bilgilerini alt alta yaz."` sorgusu gönderildi:

1. **İki farklı ay artan sırada — `Bordro_2026-01_2026-02.xlsx` (dönem sütunu/başlığı yok):**
   - **Önce:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `WARNINGS: []` — her iki kişi de dosya adındaki ilk aydan `2026-01 · dosya adından` gösterildi.
   - **Sonra:** `STATUS: partial`, `verified: False`, `profile_complete_count: 0`, `profile_gap_count: 2` (`0 tam kanıtlı profil`)
     - `Deniz Kaya`: `Durum: kısmi kanıt`, `-500 TL (Net Ücret · dönem belirsiz) — Liste · Satır 2 (C2, D2)`
     - `Can Demir`: `Durum: kısmi kanıt`, `800 EUR (Net Ücret · dönem belirsiz) — Liste · Satır 3 (C3, D3)`
     - `WARNINGS`: Her iki kayıt için `dosya adında birden fazla farklı dönem (2026-01, 2026-02) bulunduğu için satır dönemi belirsiz bırakıldı.`
     - Olumsuz kontrol: İddia değeri `2026-01` veya `2026-02` ile değiştirildiğinde `_build_final_payload` `partial`, `verified: False`, `0/2` döndü.

2. **İki farklı ay ters sırada — `Bordro_2026-02_2026-01.xlsx` (dönem sütunu/başlığı yok):**
   - **Önce:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `WARNINGS: []` — her iki kişi de `2026-02 · dosya adından` gösterildi.
   - **Sonra:** `STATUS: partial`, `verified: False`, `profile_complete_count: 0`, `profile_gap_count: 2` (`0/2`); her iki kişi de `kısmi kanıt` ve `dönem belirsiz` (`(C2, D2)` ve `(C3, D3)`).

3. **Aynı ay iki kez yazılmış — `Bordro_2026-01_2026-01.xlsx` (dönem sütunu yok):**
   - **Önce ve Sonra:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `profile_gap_count: 0`, `WARNINGS: []`
   - `Deniz Kaya`: `-500 TL (Net Ücret · 2026-01 · dosya adından) — Liste · Satır 2 (C2, D2)`
   - `Can Demir`: `800 EUR (Net Ücret · 2026-01 · dosya adından) — Liste · Satır 3 (C3, D3)`

4. **İki aylı dosyada yalnız bir kişinin dönemi hücrede açık — `Bordro_2026-01_2026-02.xlsx` (`E2=""`, `E3="2026-01"`):**
   - **Önce:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2` — `Deniz Kaya` yanlış biçimde `2026-01 · dosya adından` ile tam kanıtlı sayıldı.
   - **Sonra:** `STATUS: partial`, `verified: False`, `profile_complete_count: 1`, `profile_gap_count: 1`
     - `Deniz Kaya`: `Durum: kısmi kanıt`, `-500 TL (Net Ücret · dönem belirsiz) — Liste · Satır 2 (C2, D2)`
     - `Can Demir`: `Durum: kaynakla doğrulandı`, `800 EUR (Net Ücret · 2026-01) — Liste · Satır 3 (C3, D3, E3)`
     - Olumsuz kontrol: `Can Demir` iddiası `"dönem belirsiz"` olarak bozulduğunda kaynakta açık dönem (`E3`) bulunduğu için doğrulama reddedildi (`0/2`, `verified: False`).

5. **İki aylı dosyada ücret sütunu başlığında açık dönem — `Bordro_2026-01_2026-02.xlsx` (`C1="2026-02 Net Ücret"`):**
   - **Sonra:** `STATUS: completed`, `verified: True`, `profile_complete_count: 2`, `profile_gap_count: 0`, `WARNINGS: []`
   - `Deniz Kaya`: `-500 TL (2026-02 Net Ücret · 2026-02) — Liste · Satır 2 (C2, D2)`
   - `Can Demir`: `800 EUR (2026-02 Net Ücret · 2026-02) — Liste · Satır 3 (C3, D3)`

### 11.4 Bölüm 10 Sonrası Doğrulama ve İzole Regresyon Sonuçları

Tüm kontroller son kod düzenlemesinden sonra `PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"` ve `NO_PROXY="127.0.0.1,localhost"` ortamında, geçici `%TEMP%` kataloglarıyla çalıştırıldı:

1. **Sözdizimi Kontrolü (`py_compile`):** Çıkış kodu **`0`** (`models/catalog_model.py`, `services/answer_validation.py`, `services/person_field_table_service.py`, `tests/test_multi_person_profile_010.py`).
2. **010 Kabul Paketi (`.\.venv\Scripts\pytest.exe tests\test_multi_person_profile_010.py -v`):** **`15 passed, 1 warning in 48.21s`** (`test_01`..`test_15` tamamı geçti; `test_13`, `test_14` ve `test_15` dahil).
3. **11 Paketlik Tam İzole Regresyon (`tests/test_multi_person_profile_010.py` + `008` + `009` + `archive_watcher` + `phase012` + `recovery` + `session_continuity` + `faz9_dashboard` + `stream_hang_and_followup` + `browser_question_cards_e2e` + `tests/test_stage1_response_contract.py`):** **`114 passed, 2 warnings in 184.05s (0:03:04)`**.

