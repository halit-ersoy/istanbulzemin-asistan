# 001 · Resmî belge ve taslak oturumlarında doğal takip komutlarıyla T.C. ekleme ve PDF güncelleme devamlılığı

## İstenen sonuç

Kullanıcı aynı sohbet oturumunda bir resmî belge (`official_letter`, ör. Şantiye Şefi Atama Yazısı) veya genel bir yazı taslağı oluşturduktan sonra:
1. `"guzel. ancak belgede nuri sahinin tc si de yer almali."`, `"belgede T.C. kimlik numarası da olsun"`, `"T.C.'sini de ekle"` gibi doğal takip ifadeleri yazdığında, sistem önceki konuşmayı unutmuş gibi yerel LLM (`qwen3.5:4b`) genel bilgi akışına düşmemeli; uydurma T.C. (`98456712345`), uydurma tarih (`24 Mayıs 2026`) veya uydurma sayı (`2026/158`) üretmemeli.
2. Eğer hedef taslak (`target_draft`) bir **resmî belge (`official_letter`)** taslağıysa (oturumda `official_document_drafts` tablosunda kayıtlı `document_id` varsa), takip eden T.C. ekleme / ayrıntılandırma / tarih veya firma güncelleme isteği doğrudan bu resmî belge taslağının doğrulanmış alanlarını (`issuing_company`, `assigned_person`, `project_or_site`, `role_title`, `signatory_name`, `signatory_title`, `document_date`, `detail_level`) temel almalı; kişinin T.C. kimlik numarasını arşivden (`_search_archive_person_records` / `_collect_candidate_tc_sources`) doğrulayarak çekmeli (tek doğrulanmış kayıt varsa doğrudan kullanmalı, eksik veya çelişkiliyse ilgili soru kartını açmalı) ve belgeyi yine **`official_letter` (Resmî Yazışma)** düzeninde PDF olarak üretmeli. Sohbet özet mesajını (`"**ŞANTİYE ŞEFİ ATAMA YAZISI** resmî yazışma düzeninde hazırlandı..."`) düz metin (`plain`) PDF gövdesi olarak yamamamalı.
3. Kullanıcı önceki asistan yanıtındaki taslağı kast ederek `"tamam. verdigin yanita gore pdf yap iste."`, `"verdiğin cevabı pdf yap"`, `"yazdığın metni pdf olarak kaydet"`, `"pdf yap işte"` gibi doğal takip cümleleri kurduğunda, sistem bunu oturumdaki aktif taslağa (`target_draft`) bağlayıp doğrudan PDF'e dönüştürmeli; tekrar yerel LLM'e düşüp doğrulama katmanı (`Doğrulama Uyarısı — Yanıt Yayınlanmadı`) hatasına yol açmamalı.

## Kapsam ve etkilenen akışlar

- `services/conversation_context_service.py`
  - `_DRAFT_EDIT_OR_EXPORT_MARKERS` ve `prepare()` içindeki `wants_draft_edit_or_export` / `target_draft` çözümlemesi:
    - Oturumda `draft_versions` (veya `session_db_drafts`) mevcutken, `detect_tc_preference(raw_q)` fonksiyonu `(True, False)` veya `(False, True)` döndürüyorsa (ör. `"belgede nuri sahinin tc si de yer almali"`, `"tc'si de bulunsun"`, `"kimlik numarasını kaldır"`) bu mesaj bir taslak düzenleme takip komutu (`wants_draft_edit_or_export = True`) olarak işaretlenmeli.
    - Kullanıcı önceki yanıtı/taslağı kast ederek `"verdigin yanita gore pdf yap"`, `"verdigin cevaba gore pdf yap"`, `"yazdigin yaniti pdf yap"`, `"son yaniti pdf yap"`, `"bunu pdf'e cevir"`, `"pdf yap iste"`, `"pdf olarak ver"` gibi doğal PDF dönüştürme ifadeleri kullandığında (yeni ve bağımsız bir konu/belge talep etmiyorsa) mevcut `target_draft` seçilmeli ve `edit_instructions["export_pdf"] = True` olarak işaretlenmeli.
    - `session_db_drafts` ile `draft_versions` eşleştirilirken resmî belge taslağının `document_id`, `document_type` (`official_letter` / `general_pdf`), doğrulanmış `fields` ve `provenance` bilgileri `target_draft` içine eksiksiz aktarılmalı.
- `services/general_assistant_service.py`
  - `_try_resolve_session_continuity_turn()` içindeki `is_edit_or_pdf_followup` kontrolü:
    - `ConversationContextService.prepare()` tarafından `target_draft` ve `edit_instructions` çözümlenmişse (`add_tc`, `suppress_tc`, `export_pdf`, `expand_draft`, `shorten_paragraph_index`, `remove_date`, `apply_current_company`, `replace_explanation_paragraph` vb. herhangi biri aktifse), `general_assistant_service.py` içindeki dar sabit kelime listesine takılıp `None` dönmemeli; devamlılık dalına girmeli.
    - `wants_add_tc` kontrolü yalnızca dar sabit listeye değil, `bool(instr.get("add_tc"))` ve `detect_tc_preference(raw_q)[0]` sonucuna dayanmalı.
- `services/official_document_service.py`
  - `start_draft_revision_tc_workflow()` ve `_complete_draft_and_generate_pdf()`:
    - Eğer revize edilen taslak zaten bir `official_letter` (resmî yazışma / atama yazısı) kaydıysa (`linked_document_id` veya `session_db_drafts` üzerindeki önceki `official_letter` kaydı):
      - Önceki taslağın doğrulanmış alanları (`issuing_company`, `assigned_person`, `project_or_site`, `role_title`, `signatory_name`, `signatory_title`, `document_date`, `date_suppressed`, `start_date`, `delivery_date`, `detail_level`, `visible_title`, `subject`) ve `provenance` kayıtları korunmalı.
      - Asistanın sohbet ekranına yazdığı özet mesajı (`"**ŞANTİYE ŞEFİ ATAMA YAZISI** resmî yazışma düzeninde hazırlandı...\n- **Düzenleyen Firma:** ..."`) belge gövdesi (`revised_draft_markdown`) olarak kullanılmamalı; `revised_draft_markdown` yalnızca `plain` (genel metin/teknik bilgilendirme yazısı) taslaklarında kullanılmalı.
      - Resmî yazışma (`official_letter`) taslağına T.C. eklendiğinde ve arşivden tek doğrulanmış T.C. bulunduğunda (veya kullanıcı soru kartından seçtiğinde), belge `_compose_official_letter_markdown(..., require_tc_kimlik=True)` ile resmî yazışma formatında yeniden oluşturulmalı ve `layout_mode="official_letter"`, `document_type="official_letter"` ile PDF olarak kaydedilmeli.

## Kabul ölçütleri

1. **Resmî belge ardından doğal cümleyle T.C. ekleme (`official_letter` devamlılığı):**
   - Bir oturumda Nuri Şahin ve RAMS AYAZAĞA Şantiyesi için Şantiye Şefi Atama Yazısı (`official_letter`) tamamlanıp PDF üretildikten sonra, kullanıcı aynı oturumda `"guzel. ancak belgede nuri sahinin tc si de yer almali."` dediğinde:
     - İstek yerel LLM (`local_qwen3`) genel bilgi akışına düşmez; `official_document_workflow` tarafından yürütülür.
     - Önceki adımda seçilmiş olan `issuing_company` (ör. `İstanbul Zemin Mühendisliği İnşaat Sanayi Ve Ticaret Anonim Şirketi`), `assigned_person` (`Nuri Şahin`), `project_or_site` (`RAMS AYAZAĞA Şantiyesi`), `role_title` (`şantiye şefi`) ve imza yetkilisi tercihi (`user_skipped` / boş bırakıldı) tekrar sorulmadan korunur.
     - Arşivde Nuri Şahin için tek doğrulanmış T.C. varsa doğrudan PDF'e işlenir ve yeni `official_letter` düzeninde PDF üretilir (`file_exports` dolu döner); arşivde T.C. yoksa veya çelişkiliyse yalnızca T.C. soru kartı (`tc_kimlik_no` / `tc_source_conflict`) açılır.
     - Sohbet yanıtında ham T.C. kimlik numarası açık basılmaz (maskelenir veya doğrulanıp PDF'e eklendiği bildirilir), ancak üretilen PDF dosyasının metninde doğrulanmış T.C. kimlik numarası ve resmî yazışma yapısı yer alır (sohbet özet maddeleri olan `"PDF olarak kaydedildi"`, `"İmza Yetkilisi: Boş bırakıldı"` gibi meta satırlar PDF gövdesine sızmaz).
2. **Önceki asistan yanıtını doğal ifadeyle PDF'e dönüştürme:**
   - Oturumda bir asistan taslak yanıtı varken kullanıcı `"tamam. verdigin yanita gore pdf yap iste."` veya `"verdiğin cevabı pdf yap"` dediğinde:
     - İstek `_try_resolve_session_continuity_turn` üzerinden hedef taslağa (`target_draft`) bağlanır.
     - Doğrulama katmanı reddi (`Doğrulama Uyarısı — Yanıt Yayınlanmadı`) oluşmadan geçerli bir PDF dosyası (`pdf_export` / `file_exports`) üretilir.
     - Eğer önceki asistan mesajında maskelenmemiş veya uydurma bir T.C. kimlik numarası varsa, bu numara `redact_tc_numbers_in_text` kurallarına uygun şekilde ele alınır ve arşiv dayanağı olmayan sayısal iddialar yüzünden akış çökmez.
3. **Mevcut oturum devamlılığı ve resmî belge testlerinin korunması:**
   - Mevcut `tests/test_session_continuity.py`, `tests/test_official_documents_and_cards.py` ve `tests/test_stage3_scope_and_context.py` testleri kırılmadan geçmeye devam etmeli.

## Test senaryoları

- `pytest tests/test_session_continuity.py tests/test_official_documents_and_cards.py tests/test_stage3_scope_and_context.py -q`
- Yeni eklenecek regresyon testleri (`tests/test_session_continuity.py` içine):
  1. **Senaryo A:** Nuri Şahin / RAMS AYAZAĞA Şantiyesi atama yazısı kartlarla tamamlanıp ilk PDF üretildikten sonra `"guzel. ancak belgede nuri sahinin tc si de yer almali."` mesajı gönderildiğinde; firma/imza kartlarının tekrar açılmadığı, arşivdeki T.C.'nin (`29068688456` veya test fikstüründeki geçerli T.C.) bulunup `official_letter` düzeninde yeni PDF'e yazıldığı ve PDF içine sohbet özet sarmalayıcısının (`"resmî yazışma düzeninde hazırlandı ve PDF olarak kaydedildi"`) sızmadığı doğrulanmalı.
  2. **Senaryo B:** Oturumda bir taslak yanıt üretildikten sonra `"tamam. verdigin yanita gore pdf yap iste."` mesajı gönderildiğinde; model/doğrulama hatasına düşmeden doğrudan PDF üretildiği (`status == "completed"`, `file_exports` dolu) doğrulanmalı.

## Antigravity’ye gönderilecek mesaj

> İstanbulzemin projesinde `koordinasyon/001-GOREV.md` dosyasını oku ve uygula. Kabul ölçütlerini test et. Yaptığın değişiklikleri, çalıştırdığın testleri ve kalan eksikleri `koordinasyon/001-RAPOR.md` dosyasına kaydet. Sonunda Halit’in Codex’e göndereceği inceleme mesajını ver.
