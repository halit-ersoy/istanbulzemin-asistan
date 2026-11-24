# 001 · Uygulama ve Test Raporu

## Özet
`koordinasyon/001-GOREV.md` kapsamındaki üç ana akış (`conversation_context_service`, `general_assistant_service`, `official_document_service`) uygulandı, Senaryo A ve Senaryo B regresyon testleri `tests/test_session_continuity.py` içine eklendi ve ilgili test paketleri çalıştırılarak doğrulandı.

## Değiştirilen Dosyalar ve Yapılan Değişiklikler

1. **`services/conversation_context_service.py`**
   - Önceki yanıtı doğrudan PDF'e çeviren doğal ifadeler için `_PRIOR_REPLY_PDF_MARKERS` ve yeni/bağımsız belge talebini taslak devamlılığından ayırmak için `_looks_like_new_document_request()` eklendi.
   - `_is_substantive_draft_message()` içindeki geçersiz mesaj filtresine `"dogrulama uyarisi"` ve `"yanit yayinlanmadi"` eklendi; `draft_versions` oluşturulurken `has_cards` veya `status == "needs_clarification"` mesajları taslak sürümü olarak alınmadı (`lines 951–968`).
   - `session_db_drafts` eşleştirmesinde (`lines 1101–1174`): `document_id` veya `file_exports[*].document_id` eşleşmesi desteklendi; yalnızca tamamlanmış materyali (`approved_markdown` veya `pdf_export`) olan kayıtlar için fallback eşleme/sentezleme yapıldı. Eşleşen taslağa `draft_document_type`, `has_revised_draft_markdown`, `require_tc_kimlik`, T.C. değerleri maskelenmiş `draft_fields` ve `draft_provenance` aktarıldı; `approved_title` ile `title` güncellendi.
   - `prepare()` içinde (`lines 1298–1335`): `detect_tc_preference(raw_q)` ve `_PRIOR_REPLY_PDF_MARKERS` (yeni belge talebi olmadığı sürece) `wants_draft_edit_or_export` olarak işaretlendi.
   - `draft_versions` boşken önceki geçerli asistan yanıtından (`<140` karakterlik tek paragraflık yanıtlar dahil, kart/hata/doğrulama reddi mesajları hariç) fallback `target_draft` üretildi (`lines 1495–1530+`); çoklu adayda `draft_fields` (`assigned_person`, `project_or_site`, `issuing_company`) üzerinden konu eşleştirmesi eklendi; `"verdiğin yanıt/cevap"` ifadeleri son taslağa yönlendirildi; `target_person` çıkarımında `draft_fields["assigned_person"]` önceliklendirildi.

2. **`services/general_assistant_service.py`**
   - `detect_tc_preference` fonksiyonu `services.official_document_service` içinden içe aktarıldı.
   - `_try_resolve_session_continuity_turn()` içindeki `is_edit_or_pdf_followup` kontrolü (`lines 694–780+`): `ConversationContextService.prepare()` tarafından aktif `edit_instructions` üretildiğinde (`add_tc`, `suppress_tc`, `export_pdf`, `expand_draft`, `remove_date`, `apply_current_company` vb.), `detect_tc_preference(raw_q)` pozitif/negatif sinyal verdiğinde veya doğal yanıt-PDF takip ifadeleri kullanıldığında devamlılık dalına girmesi sağlandı.
   - `wants_add_tc`, `wants_suppress_tc` ve yapısal resmî belge yönlendirmesi (`lines 980–1036`): `instr` ve `detect_tc_preference(raw_q)` sinyalleri birleştirildi. Hedef taslak yapısal bir `official_letter` (`draft_document_type == "official_letter"` ve `not has_revised_draft_markdown`) ise veya T.C. ekleme talebi varsa işlem `official_doc_service.start_draft_revision_tc_workflow(..., linked_document_id=...)` üzerinden yürütüldü.
   - Düz metin/önceki yanıt PDF dönüşüm yolunda (`lines 1039–1068`) `redact_tc_numbers_in_text(edited_markdown)` uygulandı ve bağlı taslak varsa `approved_markdown` / `approved_title` / `pdf_export` güncellendi.
   - `stream_run()` içindeki devamlılık belge dönüşünde `cont_res.setdefault("document_type", ...)` korundu (`lines 1965–1972`).

3. **`services/official_document_service.py`**
   - `_TC_SUPPRESS_RE` (`lines 446–456`) kaldir/sil/cikar/olmadan ifadelerini kapsayacak şekilde genişletildi (`detect_tc_preference("kimlik numarasını kaldır")` -> `(False, True)`).
   - `start_draft_revision_tc_workflow()` (`lines 5440–5751`): `linked_document_id`, `add_tc`, `suppress_tc`, `remove_date`, `apply_company`, `expand_detail` parametreleri eklendi. Hedef veya oturumdaki önceki kayıt yapısal bir `official_letter` ise (`not fields.get("revised_draft_markdown")`):
     - Önceki taslağın doğrulanmış alanları (`issuing_company`, `assigned_person`, `project_or_site`, `role_title`, `signatory_name`, `signatory_title`, `document_date`, `date_suppressed`, `start_date`, `delivery_date`, `detail_level`, `visible_title`, `subject`), `provenance` (`user_skipped` firma/imza tercihleri dahil) ve `citations` korundu.
     - Sohbet özet mesajının (`"**ŞANTİYE ŞEFİ ATAMA YAZISI** resmî yazışma düzeninde hazırlandı..."`) `revised_draft_markdown` olarak PDF gövdesine yazılması engellendi.
     - Kişinin T.C. kimlik numarası arşivden (`_search_archive_person_records` / `_collect_candidate_tc_sources`) doğrulandı: tek doğrulanmış T.C. varsa doğrudan alınıp `_complete_draft_and_generate_pdf()` ile `official_letter` düzeninde yeni PDF üretildi; eksik veya çelişkiliyse yalnızca `tc_kimlik_no` / `tc_source_conflict` soru kartı açıldı.
   - `_complete_draft_and_generate_pdf()` ve soru kartı dönüşlerine `"document_type"` alanı eklendi (`lines 5735`, `6287`).

4. **`tests/test_session_continuity.py`**
   - **Senaryo A (`test_official_letter_followup_tc_addition_preserves_fields_and_layout`, `lines 702–846`):** Nuri Şahin / RAMS Ayazağa Şantiyesi atama yazısı firma ve boş bırakılan imza kartlarıyla tamamlandıktan sonra `"guzel. ancak belgede nuri sahinin tc si de yer almali."` takip mesajıyla `official_document_workflow` akışına girildiği, firma/imza kartlarının yeniden açılmadığı (`user_skipped` imza ve seçilen firma korunduğu), arşivdeki geçerli T.C.'nin (`29068688456`) sohbet yanıtında maskelenip `official_letter` PDF çıktısına yazıldığı, sohbet özet sarmalayıcısının PDF gövdesine sızmadığı; ayrıca T.C.'siz arşiv durumunda yalnızca `tc_kimlik_no` kartının açılıp tamamlandığı doğrulandı.
   - **Senaryo B (`test_followup_prior_reply_to_pdf_conversion_without_verification_failure`, `lines 848–945`):** Önceki asistan yanıtında maskelenmemiş geçerli T.C. (`10000000146`) ve geçersiz sayı (`98456712345`) varken `"tamam. verdigin yanita gore pdf yap iste."` komutuyla LLM çağrısı yapılmadan ve `"Doğrulama Uyarısı — Yanıt Yayınlanmadı"` oluşmadan doğrudan geçerli PDF üretildiği, geçerli T.C.'nin `redact_tc_numbers_in_text` ile maskelendiği (`*******0146`); ayrıca `<140` karakterlik tek paragraflık yanıtta `"verdiğin cevabı pdf yap"` komutunun da PDF ürettiği doğrulandı.

## Kabul Ölçütleri Doğrulaması
- **Ölçüt 1 (`official_letter` devamlılığı ve doğal cümleyle T.C. ekleme):** Senaryo A testi ve mevcut resmî belge/kart testleriyle doğrulandı.
- **Ölçüt 2 (Önceki asistan yanıtını doğal ifadeyle PDF'e dönüştürme):** Senaryo B testiyle LLM'e düşmeden ve doğrulama reddi üretmeden `redact_tc_numbers_in_text` uygulanarak PDF üretildiği doğrulandı.
- **Ölçüt 3 (Mevcut testlerin korunması):** Görevde belirtilen çekirdek test dosyaları ile ek kart/revizyon/akış testleri eksiksiz geçti.

## Çalıştırılan Komutlar ve Gözlemlenen Çıktılar

1. Görevdeki 3 ana test paketi:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_session_continuity.py tests/test_official_documents_and_cards.py tests/test_stage3_scope_and_context.py -q
   ```
   - Çıktı: `21 passed, 2 warnings in 15.62s` (çıkış kodu `0`; uyarılar mevcut `fitz` `FutureWarning` ve `starlette.testclient` `StarletteDeprecationWarning`).

2. Genişletilmiş kart ve revizyon regresyon kontrolü (5 test dosyası):
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_session_continuity.py tests/test_official_documents_and_cards.py tests/test_stage3_scope_and_context.py tests/test_document_workflow_cards.py tests/test_python_recovery_and_deps.py -q
   ```
   - Çıktı: `32 passed, 2 warnings in 37.45s` (çıkış kodu `0`).

3. Akış (stream) devamlılık testi:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_stream_hang_and_followup.py -q
   ```
   - Çıktı: `6 passed, 1 warning in 3.71s` (çıkış kodu `0`).

## Açık Kalan Noktalar
- Görev kapsamındaki birim/entegrasyon testleri (`FastAPI TestClient` dahil) tamamen geçmiştir; canlı masaüstü/tarayıcı arayüzünde manuel E2E kontrolü bu turda yapılmamıştır (kapsam dışı, otomatik API/PDF metin kontrolleriyle doğrulanmıştır).
- `git status` içinde görev öncesinden kalan diğer çalışma ağacı değişiklikleri mevcuttur; 001 görevi kapsamında yalnızca yukarıda listelenen 4 dosya (`services/conversation_context_service.py`, `services/general_assistant_service.py`, `services/official_document_service.py`, `tests/test_session_continuity.py`) ve `koordinasyon/001-RAPOR.md` güncellenmiştir.

## Codex’e İletilecek Mesaj
> `koordinasyon/001-GOREV.md` ve `koordinasyon/001-RAPOR.md` hazır. Değişiklikleri kod ve test çıktılarıyla karşılaştır, kabul ölçütlerini kontrol et ve kararını `koordinasyon/001-INCELEME.md` dosyasına kaydet. Düzeltme gerekiyorsa Antigravity’ye ileteceğim mesajı yaz.
