# 008 · Uygulama ve Test Raporu

## 1. Özet
`koordinasyon/008-GOREV.md` kapsamındaki açık kişi listesinden kaynaklı alan tablosu gereksinimleri uygulandı ve geçici (`tmp_path`) sentetik arşivler üzerinde uçtan uca doğrulandı. Mevcut canlı/test veritabanı (`work/iz-test-eg2.db`) değiştirilmedi; `007` dağıtım görevi bu tur dışında bırakıldı.

---

## 2. Düzeltme Öncesi Hata Yeniden Üretimi (Sentetik `218–219` Kalıbı)

Önceki iki turlu bir oturumda 9 eski DOCX hedefi ve `needs_clarification` kartı varken, normal sohbet girişine (`POST /api/assistant/stream`) konuşma sitemi içeren (`"ben senden bunu istemedim. bana aşağıdaki..."`), 12 adet satıra bağlı `doc_id`, yerel tarih (`06.12.2021`, `09.11.2026`) ve `SGK Sicil Numarası` ipuçları barındıran sentetik istek gönderildiğinde:

- **Düzeltme öncesi gözlem:**
  - `is_bulk_research_request(msg) = False` ve `is_bulk_research_request(prep.resolved_query) = False` döndü.
  - `ConversationContextService.prepare()` `prep.target_doc_ids = []` (`0/12` istenen `doc_id`), `len(prep.prior_doc_ids) = 9` üretti.
  - `prep.active_filters = {"company_name": "ben senden bunu istemedim. bana as", "year": "2026"}` şeklinde sahte firma ve küresel yıl filtresi türetti.
  - `POST /api/assistant/stream` akışı yerel model geri dönüşüne (`provider_used = "local_qwen3"`) düştü ve `status = "partial"`, `abstained = True`, `warnings = ['Kanıt eksikliği nedeniyle çekimser yanıt döndürüldü.']` sonucu verdi.
- **Düzeltme sonrası gözlem (`test_01_prefix_bug_pattern_and_explicit_scope_override`):**
  - `parse_explicit_person_field_request()` açık listeyi yakaladı, `ConversationContextService.prepare()` `context_used["explicit_scope"] = True`, `active_filters == {}`, `needs_clarification == False` ve `target_doc_ids == [doc_a, doc_b]` döndü; önceki 9 dosya, firma ve yıl filtreleri `overridden_filters` altında geçersiz kılındı.

---

## 3. Normal Giriş Noktası ve Yürütme Akışı

Tüm kabul testleri gerçek web uygulamasının normal sohbet girişinden yürütülmüştür:

1. `POST /api/assistant/stream` → [`QueryViewModel.stream_assistant`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/query_viewmodel.py)
2. [`ConversationContextService.prepare`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/conversation_context_service.py) (`explicit_scope` çözümü ve sahte firma/yıl/eski hedef temizliği)
3. [`GeneralAssistantService.stream_run`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py) (`Hızlı Yol PFT` yönlendirmesi; tek kişi ve açık uçlu tüm-arşiv `BulkResearchService` akışlarından ayrıştırılmış)
4. [`PersonFieldTableService.stream_execute`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) (kalıcı `person_field_table_jobs` + `person_field_table_rows`, `task_registry` adımları, yayımlanmış `searchable_version_id` tam okuma, alan sınırı doğrulaması, ikincil arşiv araması, çelişki kartı üretimi ve kesinti/devam desteği)
5. Çelişki çözüm kartı yanıtı: `POST /api/official-documents/{document_id}/questions/{question_id}/answer` → [`OfficialDocumentService.answer_question`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/official_document_service.py) → [`PersonFieldTableService.handle_card_answer`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py)
6. Durum sorgulama ve kaldığı yerden devam: `GET /api/person-table/{task_id}` ve `POST /api/person-table/{task_id}/resume` → [`QueryViewModel.stream_resume_person_table`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/query_viewmodel.py)

---

## 4. 12 Kişilik Sentetik Kabul Senaryosu Sonuçları (Kişi Bazlı Beklenen / Gerçekleşen)

> Not: Aşağıdaki tüm isimler ve 11 haneli sayılar tamamen sentetik test verisidir; `work/iz-test-eg2.db` içindeki hiçbir gerçek kişisel veri kopyalanmamıştır.

| # | Kişi (Sentetik) | Test Koşulu | Beklenen Sonuç | Gerçekleşen Sonuç |
|---|---|---|---|---|
| 1 | Ahmet Karahan | Dosya adında 11 haneli sayı (`29876543210_ayrilis_bildirgesi.pdf`), metinde yalnız SGK Sicil | Dosya adı TC sayılmamalı → `incelenen kaynaklarda bulunamadı`, belge türü `SGK İşten Ayrılış Bildirgesi` | `incelenen kaynaklarda bulunamadı`, değer `—`, belge türü `SGK İşten Ayrılış Bildirgesi` |
| 2 | Burak Yalçın | Metinde ve istem satırında yalnızca sade `SGK Sicil Numarası` (eşdeğerlik notu yok) | SGK numarası TC sayılmamalı → `incelenen kaynaklarda bulunamadı` | `incelenen kaynaklarda bulunamadı`, değer `—` |
| 3 | Cemil Aydın | Belgede açık eşdeğerlik: `SOSYAL GÜVENLİK SİCİL NUMARASI (T.C. KİMLİK NUMARASI)` | Açık eşdeğerlik kanıtıyla `kaynakla doğrulandı` (`21234567892`) | `kaynakla doğrulandı`, `21234567892`, tıklanabilir `#source:doc=...&ver=...` |
| 4 | Deniz Arslan | Çoklu kişi dosyasında (`doc_4`) satır kırılmalı TCKN (`31234\n567894`) | Alan sınırı içinde birleştirme → `kaynakla doğrulandı` (`31234567894`), Emre'ye sızmama | `kaynakla doğrulandı`, `31234567894` |
| 5 | Emre Şahin | Aynı çoklu kişi dosyasında (`doc_4`) ikinci personel bloğu | Kendi bloğundan ayrı eşleşme → `kaynakla doğrulandı` (`39876543216`) | `kaynakla doğrulandı`, `39876543216` |
| 6 | Fatih Çelik | Aynı dosyada aynı isimli iki kişi (farklı baba adı/doğum tarihi/TC) | İlk geçişte `çelişkili` + `person_field_conflict_question` kartı (maskeli adaylar); karttan `Veli` seçilince yalnız 6. satır `kaynakla doğrulandı` (`49876543212`) | İlk geçişte `çelişkili`; kartta maskeli seçenek + Baba Adı gösterildi; seçim sonrası yalnız 6. satır `kaynakla doğrulandı` |
| 7 | Gökhan Yıldız | Atanmış belge `Yüksekte Çalışma Katılım Sertifikası` (TC yok); ikincil arşiv belgesinde (`doc_7`) TC var | Sertifika türü uydurulmamalı; ikincil belgeden `kaynakla doğrulandı` (`51234567896`) ve 2. belge sürümüne link | `read_scope` içinde sertifika türü `Yüksekte Çalışma Katılım Sertifikası`, nihai satır `kaynakla doğrulandı` (`51234567896`) → `doc_7` |
| 8 | Hakan Öztürk | Atanmış `doc_id` yok; iki ikincil belge (`sube_a`, `sube_b`) farklı TC içeriyor | İlk geçişte `çelişkili`; 2. kartta geçersiz TC `422`, geçerli serbest giriş (`65554443322`) sonrası `kullanıcı beyanı`, kaynak hücresi `kullanıcı beyanı` | Geçersiz giriş `422 valid=False`; geçerli giriş sonrası `kullanıcı beyanı` (`65554443322`), kaynak `kullanıcı beyanı` |
| 9 | İbrahim Şimşek | Bozuk/okunamayan belge (`FileHealthStatus.CORRUPTED`) | `okunamadı` (`bulunamadı` ile karıştırılmamalı; bozuk belgede OCR çalıştırılmamalı) | `okunamadı`, değer `—` |
| 10 | Kemal Doğan | İki sürümlü belge (`doc_id != searchable_version_id`, v2 güncel metin `72222222220`) | Yalnız yayımlanmış `v2` okunmalı ve `#source:doc=doc_11&ver=v2` bağlanmalı | `kaynakla doğrulandı` (`72222222220`), kaynak linki `v2`, `/source` uç noktası `v2` metnini döndürdü |
| 11 | Levent Kaya | DB parça metni boş taramalı belge + OCR/extractor yedek yolu | OCR üzerinden okuma → `kaynakla doğrulandı` (`81234567894`) ve `Okunan Kapsam` içinde `OCR` | `kaynakla doğrulandı` (`81234567894`), `Okunan Kapsam` içinde `OCR` |
| 12 | Murat Özkan | Excel `.xlsx` içinde `"Özkan, Murat"` (`Soyad, Ad` biçimi) ve `T.C. Kimlik Numarası` sütunu | Ad varyantı + sütun başlığı doğrulaması → `kaynakla doğrulandı` (`91234567896`) | `kaynakla doğrulandı` (`91234567896`), `Okunan Kapsam` sayfa+satır bilgisi |

---

## 5. Değişen ve Eklenen Dosyalar

1. [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) *(Yeni)* — `parse_explicit_person_field_request()`, alan sınırı içinde satır kırılmalı rakam birleştirme, açık eşdeğerlik doğrulaması, bozuk dosyada OCR atlama, ikincil arşiv araması, adaşlık/çelişki tespiti, kesinti (`interrupted`) ve devam (`stream_resume`), kart yanıt işleme (`handle_card_answer`) ve kalıcı satır kayıtlarından deterministik Markdown tablo üretimi.
2. [`models/catalog_model.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py) — `person_field_table_jobs` ve `person_field_table_rows` tabloları ile CRUD metotları; ayrıca arka plan iş parçacıkları kapanırken C seviyesi SQLite yarışını önleyen `CatalogConnection.close()` + `CatalogCursor._ensure_open()` kilitlemesi.
3. [`services/conversation_context_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/conversation_context_service.py) — Açık kişi listesi + `doc_id` kapsamında önceki hedeflerin (`overridden_filters`) geçersiz kılınması (`explicit_scope=True`), `_is_valid_company_suffix_candidate` ile sahte firma çıkarımının engellenmesi.
4. [`services/bulk_research_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/bulk_research_service.py) — `is_bulk_research_request()` içinde açık kişi listesi taleplerinin açık uçlu tüm-arşiv toplu keşfinden ayrılması.
5. [`services/official_document_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/official_document_service.py) — `_is_valid_company_suffix_candidate()`, `person_field_conflict_question` kart dönüştürme (ham TCKN maskeleme) ve `person_field_table` kart yanıtlarının `PersonFieldTableService.handle_card_answer` yönlendirmesi.
6. [`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py) — `Hızlı Yol PFT` ile açık kişi listelerinin `PersonFieldTableService`'e yönlendirilmesi ve `coverage.context_used` alanının korunması.
7. [`viewmodels/query_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/query_viewmodel.py) — `person_field_table_workflow` etiketleri, `get_person_table_state()` ve `stream_resume_person_table()`.
8. [`views/web_view.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/web_view.py) — `GET /api/person-table/{task_id}` ve `POST /api/person-table/{task_id}/resume` uç noktaları.
9. [`views/static/dashboard.js`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/static/dashboard.js) & [`views/static/dashboard.css`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/static/dashboard.css) — Tablo içi tıklanabilir `#source:doc=D&ver=V` düğmeleri (`openSource(docId, verId)`), ayrı **Kişi kapsamı** / **Belge kapsamı** gösterimi, `person_field_conflict_question` kart desteği, yarıda kalan işler için **Devam et** (`resumePersonTableTask`) ve tablo durum hücresi vurguları.
10. [`tests/test_person_list_field_table_008.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py) *(Yeni)* — `test_01`..`test_05` kabul ve regresyon testleri.

---

## 6. Çalıştırılan Komutlar ve Test Çıktıları

### 1. Sözdizimi ve IDE Statik Analizi
- `.\.venv\Scripts\python.exe -m py_compile services/person_field_table_service.py services/official_document_service.py services/conversation_context_service.py services/bulk_research_service.py services/general_assistant_service.py models/catalog_model.py viewmodels/query_viewmodel.py views/web_view.py tests/test_person_list_field_table_008.py` → **çıkış kodu `0`**.
- JetBrains `get_file_problems --errorsOnly true`: `services/conversation_context_service.py`, `services/bulk_research_service.py`, `viewmodels/query_viewmodel.py`, `views/web_view.py`, `views/static/dashboard.js`, `views/static/dashboard.css`, `tests/test_person_list_field_table_008.py` → **`"errors":[]`** (büyük dosyalarda `person_field_table_service.py`, `official_document_service.py`, `general_assistant_service.py` zaman aşımı sınırında `"errors":[]`).

### 2. 008 Kabul Testleri + Regresyon Paketleri (Birleşik Koşum)
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_person_list_field_table_008.py tests/test_stage3_scope_and_context.py tests/test_session_continuity.py tests/test_bulk_research_and_verified_excel.py tests/test_official_documents_and_cards.py tests/test_faz9_dashboard.py -v
```
- **Sonuç:** **`44 passed, 2 warnings in 68.86s`** (`exit code 0`):
  - `tests/test_person_list_field_table_008.py`: **5 passed** (`test_01_prefix_bug_pattern_and_explicit_scope_override`, `test_02_twelve_person_e2e_synthetic_via_normal_chat_stream`, `test_03_interruption_preserves_completed_rows_and_resume_finishes_remaining`, `test_04_regressions_single_person_followup_and_open_ended_bulk`, `test_05_frontend_contract_wiring_in_dashboard_js`)
  - `tests/test_stage3_scope_and_context.py`: **8 passed**
  - `tests/test_session_continuity.py`: **5 passed**
  - `tests/test_bulk_research_and_verified_excel.py`: **6 passed**
  - `tests/test_official_documents_and_cards.py`: **8 passed**
  - `tests/test_faz9_dashboard.py`: **12 passed**

---

## 7. Kalan Sınırlar ve Kapsam Dışı Öğeler
- **Kapsam dışı tutulanlar:** `work/iz-test-eg2.db`, canlı 3 GB / 400 GB arşiv ve `007` dağıtım görevi bu çalışma kapsamında değiştirilmedi / yeniden indekslenmedi.
- **Alan kapsamı:** Şu an `parse_explicit_person_field_request()` açık kişi listesi + tablo taleplerinde birincil olarak T.C. Kimlik Numarası alanını ayrıştıracak şekilde tasarlanmıştır; ileride farklı özlük alanları (ör. işe giriş tarihi, SGK sicil) aynı satır motoruna kolayca genişletilebilir.
- **Excel çıktısı:** Kullanıcı özellikle `.xlsx` dosya üretimi yerine sohbet içi kaynaklı tablo istediği senaryoda Markdown tablosu doğrudan satır kayıtlarından üretilir; Excel ihracı istendiğinde `PersonFieldTableRows` aynı kalıcı kaynak verisinden yararlanmaya hazırdır.

---

## 8. Düzeltme Turu · 25 Kasım 2026 (`koordinasyon/008-INCELEME.md` Bulguları)

> Bu düzeltme turunda da `work/iz-test-eg2.db` yalnızca salt okunur yapısal şema incelemesi için referans alınmış, hiçbir yazma/değişiklik yapılmamıştır (`LastWriteTime: 25.11.2026 11:54:51` korunmuştur). Tüm test verileri ve aşağıdaki tablo örnekleri tamamen sentetiktir; gerçek kişisel veri içermez.

### 8.1 Uygulanan 4 Düzeltme ve Tarayıcı UI Doğrulaması

1. **Kişi–Alan Aidiyeti Sınırlarının Kurulması (`Bulgu 1`)**
   - [`_detect_person_anchors_in_lines`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L572) ve [`_extract_candidates_from_text_block`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L680) yeniden yazıldı: kişi/rol sınırları alan eşleştirmesinden **önce** çıkarılıyor (`split_form`, `labeled_line`, `target_match`, `list_line`), `Baba Adı` / `Ana Adı` / `İlk Soyadı` / `Eğitimi Veren` gibi hedef dışı satırlar dışlanıyor.
   - Önce sert form ayraçları (`---`, `===`, `***`, yeni bildirge başlığı), ardından boş satır alt blokları ve kişi-önce sıralı dilimler (`[P_k.start, P_{k+1}.start)`) uygulanıyor; önceki kişinin satırlarına geriye taşma tamamen engellendi.
   - Tek kişilik formda veya boş satırla ayrılmış bloklarda **adlardan önce alan** yazılan düzenler doğrulanabiliyor; ayraç/boş satır olmadan alanların karıştığı çoklu düzenlerde ise `ambiguous_ownership=True` (`read_scope.ownership_ambiguous=True`) işaretlenip doğrulanmış değer üretilmiyor.
   - **Test ([`test_06_person_ownership_isolation_and_field_before_name`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L929)):** `Deniz Aslan` + TCKN + `Can Demir` + kimliksiz eğitim notu senaryosunda hem **birleşik 2 kişilik** hem **ayrı ayrı** `POST /api/assistant/stream` sorgularında `Can Demir` `incelenen kaynaklarda bulunamadı` (`—`) aldı, `Deniz Aslan` `11111111110` ile doğrulandı; ad-öncesi tek/çok bloklu formlar doğrulandı; karışık belgede aidiyet belirsizliği (`kişi-alan aidiyeti belirsiz`) ile yanlış eşleşme engellendi.

2. **Yalnız Yayımlanmış Sürüm (`searchable_version_id`) Şartı ve OCR Öncesi Disk SHA-256 Doğrulaması (`Bulgu 2`)**
   - [`PersonFieldTableService._read_document_complete`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L996) ve [`PersonFieldTableService._find_candidate_doc_ids_for_person`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1204) içindeki `get_active_document_version()` geri dönüşü tamamen kaldırıldı; yalnızca [`CatalogModel.get_searchable_document_version`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/catalog_model.py) kullanılıyor.
   - Ayrıca `search_fts5_doc_ids(person_name, ...)` çağrısındaki dizi argümanı hatası `search_fts5_doc_ids([person_name], limit=25).keys()` olarak düzeltildi ve FTS5/yedek tarama sonuçları da `get_searchable_document_version()` kapısından geçirildi.
   - DB metin/hücre katmanı boş belgelerde fiziksel dosyadan OCR çağrılmadan önce diskteki dosyanın SHA-256 özeti atıf yapılan yayımlanmış sürümün `sha256` değeriyle karşılaştırılıyor; uyuşmazlıkta OCR çalıştırılmadan `okunamadı` döndürülüyor.
   - **Test ([`test_07_published_version_only_activation_pending_rollback_and_ocr_sha_mismatch`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L1096)):**
     - İlk kez eklenen `vector_status='activation_pending'`, `searchable_version_id=NULL` belge hem doğrudan atamada (`okunamadı` · `yayımlanmış sürüm hazır değil`) hem ikincil aramada gizlendi.
     - `v1` yayımlanmışken `v2` `activation_pending` durumunda kaldığında yalnızca `v1` değeri ve `#source:doc=...&ver=v1` döndü.
     - `searchable_version_id = v2` ve `verified` toparlanması sonrasında yeni sorguda `v2` değeri ve `v2` linki döndü.
     - Disk dosyası yayımlanmış SHA-256 ile uyuşmadığında OCR çıkarıcısının hiç çağrılmadığı (`ocr_invocations == []`) doğrulandı.

3. **Özgün 218 Çok Satırlı Mesaj Düzeni — Tam 12 Kişi ve 3 Tarih Bloğu (`Bulgu 3`)**
   - [`_is_attribute_subline`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L152), [`_NON_PERSON_WORDS`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L54) ve [`parse_explicit_person_field_request`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L235) güncellendi: numarasız kişi satırlarının altına gelen `Eğitim Tarihi:`, `SGK Sicil Numarası:`, `İşe Giriş Bildirgesi Tarihleri:` ve yalın tarih/rakam devam satırları yeni kişi adayı üretilmeden önceki kişi satırına (`date_hints`, `sgk_hint`, `raw_row_text`) bağlanıyor.
   - **Test ([`test_08_original_msg218_layout_exact_12_rows_and_sgk_bildirge_plus_columnar_form`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L1251)):** 218 numaralı mesaj düzeninin kişisel verisiz sentetik kopyası (`POST /api/assistant/stream`) **15 değil tam 12 satır** üretti; sıradaki 12 isim eksiksiz eşleşti, üç adet `İşe Giriş Bildirgesi Tarihleri: 09.11.2026` satırı kendi kişilerinin `date_hints` alanına bağlandı ve `row_progress` (`total_rows=12`, `checked_count=12`, `verified_count=11`, `not_found_count=1`) doğru raporlandı.

4. **Gerçek SGK Bildirgesi ve Sütunlu Liste Düzenleri (`Bulgu 4`)**
   - [`_find_authorized_tc_fields_in_range`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L499) iki satıra kırılmış eşdeğerlik etiketlerini (`SOSYAL GÜVENLİK SİCİL NUMARASI (T.C.Kimlik\nNumarası)`) tanıyor; [`_extract_digits_within_field_boundary`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L397) form PDF'lerindeki dikey 11 tek-rakam satırını yalnızca alan sınırı içinde birleştiriyor (boş satır, `:`, `|`, `[`, harf gelince kesiyor; rastgele sayfa rakamı toplamıyor).
   - `[Bölüm: Belge Girişi > AD]` / `Soyad` yapısındaki ayrık form ad-soyad blokları (`_read_next_form_field_value`) ve `TC Kimlik No. Adı Soyadı İşi İmza` düz metin sütunlu tabloları (`_extract_candidates_from_text_block`) desteklendi; `REFERANS KODU` veya yetkisiz `Belge Kodu: 1 2 3 ...` dizileri reddedildi.
   - **Test (`test_08`):** Sentetik SGK İşe Giriş Bildirgesi (`doc_sgk_1`, `doc_sgk_2`) ve sentetik sütunlu katılım listesi (`doc_col`) doğru değerleri doğrularken, yalnızca yetkisiz sayfa rakamları içeren belgede (`doc_no_match`) `incelenen kaynaklarda bulunamadı` ve `Okunan Kapsam` gösterildi.

5. **Statik JS Sözleşmesi ile Gerçek Tarayıcı Tıklama Testinin Ayrılması**
   - [`test_05_frontend_contract_wiring_in_dashboard_js`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L912) **statik JS/CSS sözleşme kontrolü** olarak açıkça ayrıldı.
   - [`test_09_browser_ui_click_source_link_opens_correct_version`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L1455) ise gerçek `uvicorn` + headless Chromium CDP (`_CDPBrowser`) ile canlı arayüzde sorguyu gönderip DOM'da **Kişi kapsamı** bandı ve `.inline-source-link` oluştuğunu, iki sürümlü (`doc_id != v2_id`) satırdaki `(v...)` kaynak linkine **tıklandığında** `#source-dialog` penceresinin tam olarak **`Sürüm 2`** seçili ve `v2` metni (`72222222220`, `v1` olmadan) ile açıldığını JS hatası olmadan doğruladı.

### 8.2 Düzeltme Turu Doğrulama Komutları ve Sonuçları

- **Sözdizimi ve IDE Kontrolü:**
  - `.\.venv\Scripts\python.exe -m py_compile services\person_field_table_service.py tests\test_person_list_field_table_008.py` → **çıkış kodu `0`**.
  - JetBrains `get_file_problems --errorsOnly true`: `tests/test_person_list_field_table_008.py` → `"errors":[]`; `services/person_field_table_service.py` → `"errors":[],"timedOut":true`.
- **008 Paketi Tekli Koşum:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_person_list_field_table_008.py -v
  ```
  - **Sonuç:** **`9 passed, 1 warning in 4.42s`** (`test_01`..`test_09`).
- **Altı Paketin Birleşik Regresyon Koşumu:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_person_list_field_table_008.py tests/test_stage3_scope_and_context.py tests/test_session_continuity.py tests/test_bulk_research_and_verified_excel.py tests/test_official_documents_and_cards.py tests/test_faz9_dashboard.py -v
  ```
  - **Sonuç:** **`48 passed, 2 warnings in 56.07s`** (`exit code 0`):
    - `tests/test_person_list_field_table_008.py`: **9 passed**
    - `tests/test_stage3_scope_and_context.py`: **8 passed**
    - `tests/test_session_continuity.py`: **5 passed**
    - `tests/test_bulk_research_and_verified_excel.py`: **6 passed**
    - `tests/test_official_documents_and_cards.py`: **8 passed**
    - `tests/test_faz9_dashboard.py`: **12 passed**
- **Arka Plan Görevleri ve Canlı DB Kontrolü:** `manage_task list` → çalışan arka plan görevi yok; `(Get-Item work\iz-test-eg2.db).LastWriteTime` → `25 Kasım 2026 Çarşamba 11:54:51` (değişmedi).

---

## 9. Düzeltme Turu 2 · Tablo Satırı Kişi Rolü ve Kimlik Sütunu Sahipliği (`koordinasyon/008-INCELEME.md` · Bölüm 8 Sonrası)

> Bu turda da yalnızca geçici (`tmp_path`) sentetik arşivler ve sentetik isim/numaralar kullanılmıştır; `work/iz-test-eg2.db` dosyasına hiçbir yazma yapılmamıştır (`LastWriteTime: 25 Kasım 2026 Çarşamba 11:54:51`). `007` dağıtım görevi ve Yakup kurulumu kapsam dışı bırakılmıştır.

### 9.1 Kök Neden ve Yapılan Değişiklikler

1. **Çift Katmanlı Sızıntı Kök Nedeni:**
   - Eski [`_extract_candidates_from_cells`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1581-L1712) satır içindeki herhangi bir hücrede kişi adını gördüğünde aynı satırdaki tüm TC hücrelerini o kişiye bağlıyordu.
   - Gerçek `.xlsx` alımında [`DocumentStructureService._parse_xlsx_structured`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/document_structure_service.py) hem `cells` kayıtlarını hem de `"Personel (A2): ... | T.C. Kimlik No (B2): ... | Amir (C2): ..."` biçimli parça metinlerini ürettiği için, yalnızca hücre çıkarıcısını düzeltmek metin katmanı üzerinden sızıntıyı durdurmaya yetmiyordu; aynı şekilde Markdown tabloları ve düz sütunlu metinler de satır genelinde eşleştirme yapıyordu.
2. **Sütun Rolü ve Kimlik Sütunu Sahipliği Motoru ([`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py)):**
   - [`_classify_tc_column_owner`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L579-L610): TC sütunu başlığının kime ait olduğunu sınıflandırır (`generic`, `subject`, `supervisor`, `guardian`, `witness`, `signatory`, `employer`, `trainer`, `parent_relative` veya çift/belirsiz başlıkta `ambiguous`).
   - [`_classify_person_column_role`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L613-L669): Kişi sütununun rolünü (`subject` vs. `supervisor`, `guardian`, `witness`, `signatory`, `trainer`, `parent_relative`, `ambiguous_person`, `non_person` / `Açıklama` / `Not`) ve bölünmüş `Adı` + `Soyadı` sütun parçalarını belirler. İsimlere veya sabit sütun sırasına bağımlı değildir.
   - [`_bind_table_columns`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L672-L745) ve [`_extract_tabular_row_candidates`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L748-L815):
     - Genel (`generic`) `T.C. Kimlik No` sütunu yalnızca **tek** net `subject` kişi grubu varsa ve belirsiz kişi sütunu yoksa `subject` rolüne bağlanır; `Amir`, `Veli`, `Tanık`, `İmzacı`, `Açıklama` vb. ikincil rollerde adı geçen kişilere atanmaz.
     - Açık etiketli `Amir T.C. Kimlik No` (veya diğer açık rol TC sütunları) ise sütun sırasından bağımsız olarak yalnızca `supervisor` rolüne bağlanır.
     - İki olası sahip (`Personel` + `Yedek Personel` veya `Kişi 1` + `Kişi 2`), `subject` yokken genel TC (`Amir` + `Veli` + `T.C. Kimlik No`), karma başlık (`Personel / Amir T.C. Kimlik No`) veya ayraçsız aynı tarafta çoklu rol birikimi (`Personel Amir T.C. Kimlik No`) durumlarında `ambiguous_ownership = True` (`read_scope.ownership_ambiguous = True`) işaretlenir ve değer doğrulanmaz.
   - **Ortak Tablo Yollarının Birleştirilmesi:**
     - Excel/CSV hücreleri: [`_extract_candidates_from_cells`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1581-L1712) (başlık satırı doğrulama dahil).
     - Metin katmanı ([`_extract_candidates_from_text_block`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1104)): Step 1 (Markdown / ayraçlı `|` tabloları), Step 1.5 (`.xlsx` parça metni `Başlık (Koordinat): Değer | ...` satırları, [`_strip_cell_coord_suffix`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L575-L576)), Step 2a (`\t`, `;`, `2+ boşluk` tabloları), Step 2b (tek boşluklu sütunlu metinler + [`_parse_inline_columnar_header`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L835-L900)) ve Step 3 (dikey bloklarda ikincil rol yalıtımı + [`_find_authorized_tc_fields_in_range`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L904-L975)).

### 9.2 Eklenen Uçtan Uca Sohbet Testleri (`tests/test_person_list_field_table_008.py`)

Tüm yeni testler gerçek `POST /api/assistant/stream` akışı üzerinden, hem gerçek `openpyxl` → `DocumentStructureService.extract_structured` `.xlsx` belgeleri hem de metne dönüştürülmüş tablo çeşitleriyle koşulmuştur:

- [`test_10_excel_and_text_table_role_ownership_supervisor_isolated_via_chat`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L1614-L1735):
  - `Personel = Deniz Aslan`, `T.C. Kimlik No = 11111111110`, `Amir = Can Demir` düzenini gerçek `.xlsx`, Markdown tablo, ters sütun sırası (`| Amir | T.C. Kimlik No | Personel |`), sekmeli düz metin ve tek boşluklu sütunlu metin (`Personel T.C. Kimlik No Amir`) üzerinde sınar.
  - Her biçimde `Deniz Aslan` `kaynakla doğrulandı` (`11111111110`), `Can Demir` ise ayrı kanıt olmadığı için `incelenen kaynaklarda bulunamadı` (`—`) döndürdü ve son metinde Deniz'in numarası Can satırına sızmadı.
- [`test_11_positive_explicit_supervisor_tc_column_in_excel_and_text_via_chat`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L1738-L1834):
  - Ayrı `Amir T.C. Kimlik No` sütununu ters sıralı `.xlsx` (`["Amir T.C. Kimlik No", "Amir", "Personel", "T.C. Kimlik No"]`), Markdown tablo ve tek boşluklu düz metinde (`Personel T.C. Kimlik No Amir Amir T.C. Kimlik No`) doğrular; ayrıca bölünmüş `Adı` + `Soyadı` + `Amir` `.xlsx` tablosunda yalnız asıl personelin doğrulandığını kanıtlar.
- [`test_12_guardian_witness_signatory_note_exclusion_and_ambiguous_ownership_rejected`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L1837-L2008):
  - `Veli`, `Tanık`, `İmzacı`, `Açıklama` ve `TC Kimlik No. Adı Soyadı İşi İmza` sonundaki imza sahibinin TC almadığını doğrular.
  - Çoklu/belirsiz sahip senaryolarında (`.xlsx` iki personel sütunu, `subject` olmadan genel TC, karma `Personel / Amir T.C. Kimlik No` başlığı, Markdown `Kişi 1 | Kişi 2 | T.C. Kimlik No`, ayraçsız `Personel Amir T.C. Kimlik No`) hiçbir satırın doğrulanmadığını ve `read_scope.ownership_ambiguous == True` kaydedildiğini doğrular.

### 9.3 Doğrulama Komutları ve Sonuçları

- **Sözdizimi ve IDE Kontrolü:**
  - `.\.venv\Scripts\python.exe -m py_compile services\person_field_table_service.py tests\test_person_list_field_table_008.py` → **çıkış kodu `0`**.
  - JetBrains `get_file_problems --errorsOnly true`: [`tests/test_person_list_field_table_008.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py) → `"errors":[]`; [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) → `"errors":[],"timedOut":true`.
- **008 Paketi Tekli Koşum:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_person_list_field_table_008.py -v
  ```
  - **Sonuç:** **`12 passed, 1 warning in 5.99s`** (`test_01`..`test_12`).
- **Altı Paketin Birleşik Regresyon Koşumu:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_person_list_field_table_008.py tests/test_stage3_scope_and_context.py tests/test_session_continuity.py tests/test_bulk_research_and_verified_excel.py tests/test_official_documents_and_cards.py tests/test_faz9_dashboard.py -v
  ```
  - **Sonuç:** **`51 passed, 2 warnings in 56.06s`** (`exit code 0`):
    - `tests/test_person_list_field_table_008.py`: **12 passed**
    - `tests/test_stage3_scope_and_context.py`: **8 passed**
    - `tests/test_session_continuity.py`: **5 passed**
    - `tests/test_bulk_research_and_verified_excel.py`: **6 passed**
    - `tests/test_official_documents_and_cards.py`: **8 passed**
    - `tests/test_faz9_dashboard.py`: **12 passed**
- **Arka Plan Görevleri ve Canlı DB Kontrolü:** `manage_task list` → çalışan arka plan görevi yok; `(Get-Item work\iz-test-eg2.db).LastWriteTime` → `25 Kasım 2026 Çarşamba 11:54:51` (değişmedi).

---

## 10. Düzeltme Turu 3 · Tanınmayan Sahiplik Niteleyicili Kimlik Başlıkları (`koordinasyon/008-INCELEME.md` · Bölüm 9 Sonrası)

> Bu turda da yalnızca geçici (`tmp_path`) sentetik arşivler ve sentetik isim/numaralar kullanılmıştır; `work/iz-test-eg2.db` dosyasına hiçbir yazma yapılmamıştır (`LastWriteTime: 25 Kasım 2026 Çarşamba 11:54:51`). `007` dağıtım görevi ve Yakup kurulumu kapsam dışı bırakılmıştır.

### 10.1 Kök Neden ve Yapılan Değişiklikler

1. **Kök Neden:**
   - Eski [`_classify_tc_column_owner`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L762-L769) kabul edilen bir kimlik etiketinde yalnızca sınırlı sayıda sabit ikincil rol regex'ini (`Amir`, `Veli`, `Tanık` vb.) arıyor; tanıdığı bir rol bulamadığında `Kefil T.C. Kimlik No` veya `Refakatçisinin T.C. Kimlik No` gibi başlıklara da varsayılan olarak `"generic"` dönüyordu.
   - [`_bind_table_columns`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L833-L996) da `"generic"` döndürülen her sütunu tek `subject` (`Personel`) sütununa bağladığı için, başlıkta açıkça belirtilen sahip nitelemesi (`Kefil`, `Refakatçi` vb.) yitiriliyor ve yabancı numara personele doğrulanmış değer olarak atanıyordu.
2. **Pozitif Genel Başlık Beyaz Listesi + Genel Niteleyici Eşleştirme ([`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py)):**
   - **Pozitif Genel Kimlik Başlığı Tanıma ([`_extract_tc_header_details`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L722-L759)):** Yetkili TC/eşdeğerlik ifadeleri ([`_GENERIC_TC_STRIP_RE`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L166-L175), [`_GENERIC_EQUIV_STRIP_RE`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L177-L179)) ve biçim/etiket sözcükleri ([`_GENERIC_TC_FORMAT_NOISE`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L181-L184): `no`, `numara`, `numarası`, `bilgi*`, `alan*`, `hane*`, `zorunlu`, `isteğe bağlı`, `11`, `rakam`) soyulduktan sonra **hiç artık sözcük kalmıyorsa** başlık `"generic"` kabul edilir (`TC Kimlik Numarası`, `T.C.K.N.`, `T.C. Kimlik No (11 Hane)` vb.). Yalnız özne sözcükleri kalıyorsa (`Personel T.C. Kimlik No`) `"subject"` olur.
   - **Açıklanmamış Sahiplik Niteleyicisi Asla Personele Bağlanmaz:** Artık kalan herhangi bir sahiplik belirteci (`"kefil"`, `"refakatci"`, `"sirket yetkilisi"` vb. — hiçbir kelimeye özel kural yazılmadan) `"qual:<tokenlar>"` sahipliği üretir ve `_bind_table_columns` bu sütunu **yalnız** Türkçe gövde/ek eşleşmesiyle doğrulanan tek karşılık gelen isim sütunu grubuna bağlar ([`_strip_tr_apostrophe_suffix`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L607-L613), [`_role_token_stems`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L616-L671), [`_qualifiers_match`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L674-L677), [`_roles_equivalent`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L680-L690); örn. `Refakatçi Adı Soyadı` ↔ `Refakatçisinin T.C. Kimlik No`).
   - **Karşılık Gelen İsim Sütunu Yoksa Belirsizlik Kaydı:** Eşleşen isim sütunu bulunamayan niteleyicili TC sütunları `unmatched_tc_cols` listesine alınır. Satırda kişi görülüp doğrulanmış başka kimlik bulunmadığında geçerli 11 haneli değer bu eşleşmemiş sütundaysa ([`_extract_tabular_row_candidates`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L999-L1075), tek boşluk düz liste yolu [satır 1703–1760](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1703-L1760)), değer asla ana personele bağlanmaz ve `ambiguous_ownership = True` (`read_scope.ownership_ambiguous = True`) kaydedilir.
   - **Düz Metin, Tek Boşluklu Başlık ve Dikey Blok Uyumu:**
     - [`_parse_inline_columnar_header`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1102-L1247) tanınmayan niteleyici sözcükleri yalnız takip eden veri satırında 11 haneli değer varken ve düzyazı durak sözcüğü yokken tablo sütunu olarak ayırır, bitişik niteleyici+TC veya niteleyici+`Adı Soyadı` başlıklarını birleştirir (`Personel Kefil T.C. Kimlik No` → `["personel", "kefil t.c. kimlik no"]`).
     - Dikey/satır içi bloklarda [`_find_authorized_tc_fields_in_range`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1250-L1333) ve [`_resolve_field_owner_for_target`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L692-L719) açıklanamayan niteleyici veya değer-önü bağlamı varsa alanın konu kişiye sızmasını engeller; ikincil `Etiket: Kişi` + `Etiket T.C. Kimlik No: ...` eşleşmesi sabit rol listesi yerine genel `qual:*` sınıflandırıcısı ve `_roles_equivalent` ile çalışır ([satır 1833–1856](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L1833-L1856)).

### 10.2 Eklenen Uçtan Uca Sohbet Testleri (`tests/test_person_list_field_table_008.py`)

- [`test_13_unrecognized_owner_qualifier_tc_header_binding_via_chat`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py#L2011-L2260) — her senaryo kendi yalıtılmış geçici kataloğunda ve normal `POST /api/assistant/stream` akışı üzerinden koşulmuştur:
  1. **İnceleme örneği (`Personel | Kefil | Kefil T.C. Kimlik No`, gerçek `.xlsx`):** `Deniz Aslan` → `—` (`incelenen kaynaklarda bulunamadı`), `Can Demir` → `22222222220` (`kaynakla doğrulandı` + `#source:doc=...&ver=...`); kalıcı satırlarda Deniz için `field_value=None`.
  2. **İkinci tanınmayan rol + Türkçe çekim (`Personel | T.C. Kimlik No | Refakatçi Adı Soyadı | Refakatçisinin T.C. Kimlik No`, gerçek `.xlsx`):** `Deniz Aslan` → `11111111110`, `Can Demir` → `33333333330`.
  3. **Metne dönüştürülmüş tablolar:** Markdown (`| Personel | Kefil | Kefil T.C. Kimlik No |`), sekme ayraçlı (`Personel\tKefil\tKefil T.C. Kimlik No`) ve çekimli `Refakatçi` Markdown tablosu.
  4. **Karşılık gelen isim sütunu yokken (gerçek `.xlsx`, Markdown tablo, tek boşluklu düz metin tablosu):** `Personel | Kefil T.C. Kimlik No`, `Personel | Refakatçi T.C. Kimlik No` ve `Personel Kefil T.C. Kimlik No` örneklerinde yabancı değer yanıt metnine ve ana personel satırına hiç yazılmadı, kalıcı görev satırında `read_scope.ownership_ambiguous == True` kaydedildi.
  5. **Pozitif genel kimlik başlığı varyantları:** Gerçek `.xlsx`'te `TC Kimlik Numarası`, `T.C.K.N.` ve `T.C. Kimlik No (11 Hane)` başlıkları `Personel` sütununa güvenle bağlandı.

### 10.3 Doğrulama Komutları ve Sonuçları

- **Sözdizimi ve IDE Kontrolü:**
  - `.\.venv\Scripts\python.exe -m py_compile services\person_field_table_service.py tests\test_person_list_field_table_008.py` → **çıkış kodu `0`**.
  - JetBrains `get_file_problems --errorsOnly true`: [`tests/test_person_list_field_table_008.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py) → `"errors":[]`; [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py) → `"errors":[],"timedOut":true`.
- **008 Paketi Tekli Koşum:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_person_list_field_table_008.py -v
  ```
  - **Sonuç:** **`13 passed, 1 warning in 7.21s`** (`test_01`..`test_13`).
- **Altı Paketin Birleşik Regresyon Koşumu:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_person_list_field_table_008.py tests/test_stage3_scope_and_context.py tests/test_session_continuity.py tests/test_bulk_research_and_verified_excel.py tests/test_official_documents_and_cards.py tests/test_faz9_dashboard.py -v
  ```
  - **Sonuç:** **`52 passed, 2 warnings in 65.04s`** (`exit code 0`):
    - `tests/test_person_list_field_table_008.py`: **13 passed**
    - `tests/test_stage3_scope_and_context.py`: **8 passed**
    - `tests/test_session_continuity.py`: **5 passed**
    - `tests/test_bulk_research_and_verified_excel.py`: **6 passed**
    - `tests/test_official_documents_and_cards.py`: **8 passed**
    - `tests/test_faz9_dashboard.py`: **12 passed**
- **Arka Plan Görevleri ve Canlı DB Kontrolü:** `manage_task list` → çalışan arka plan görevi yok; `(Get-Item work\iz-test-eg2.db).LastWriteTime` → `25 Kasım 2026 Çarşamba 11:54:51` (`2026-11-25T11:54:51.5602744+03:00`, değişmedi).

