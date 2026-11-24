# 002 · Uygulama ve Test Raporu

## Özet
`koordinasyon/002-GOREV.md` kapsamındaki üç temel değişiklik uygulandı:
1. T.C. kimlik numaraları üzerindeki maskeleme (`*******`) sohbet, belge özeti, kaynak seçimi/kartlar, oturum geçmişi ve PDF çıktılarından kaldırılarak 11 haneli numaraların açık gösterimi sağlandı.
2. Hibrit belge/şartname/PDF üretimlerinde arşivden alınan kişi/firma bağlamının yanına eklenen teknik standart değerleri nedeniyle yanıtların `"Doğrulama Uyarısı — Yanıt Yayınlanmadı"` ile reddedilmesi kaldırıldı; gerçek çakışma durumlarında (`attribution_errors`, `polarity_errors` vb.) üretilen taslak ve dosyalar korunarak kullanıcıya soru bloğu ve etkileşimli kart (`interactive_cards`) ile sorulması sağlandı.
3. `PdfExportService.export_markdown_to_pdf()` dönüş değerine `os.PathLike` (`PdfExportResult(dict)`) desteği eklendi ve önceki `run_python` adımındaki geçici hatanın sonraki başarılı çıktı üretimiyle temizlenmesi sağlandı.

---

## Değiştirilen Dosyalar ve Yapılan Değişiklikler

### 1. Üretim Kodu

1. **`services/pdf_export_service.py`**
   - `PdfExportResult(dict)` sınıfı eklendi (`__fspath__(self) -> str: return str(self.get("file_path") or "")`).
   - `PdfExportService.export_markdown_to_pdf()` bu sınıfı döndürecek şekilde güncellendi; hem `res["file_path"]` sözlük erişimi hem `os.fspath(res)`, `os.path.exists(res)` ve `shutil.copy2(res, ...)` doğrudan `PathLike` kullanımları hatasız çalışır hale getirildi.

2. **`services/official_document_service.py`**
   - `mask_tc_kimlik_no(tc)` ve `redact_tc_numbers_in_text(text)`: Yıldızlama (`*******`) kaldırılarak açık 11 haneli değerin ve ham metnin olduğu gibi döndürülmesi sağlandı.
   - `verify_pdf_against_draft()` ve `_complete_draft_and_generate_pdf()`: `"(gizlilik gereği maskeli)"` ve `"gizlilik gereği sohbette maskelenmiştir"` ifadeleri kaldırıldı; doğrudan açık numara (`f"{tc_val_disp} (Doğrulandı · PDF'ye eklendi)"` / `f"{tc_val_disp} (Doğrulandı · belgeye ve PDF'ye eklendi)"`) yazıldı.
   - Doğrulama çakışması kartı desteği eklendi: `create_validation_conflict_card()`, `_question_row_to_card_payload()` (`validation_conflict_question` tipi) ve `answer_question()` içinde `validation_conflict_choice` çözümü (`keep_draft`, `use_archive` veya serbest kullanıcı metni).

3. **`services/conversation_context_service.py`**
   - `_build_sanitized_history()` ve `preferences_state["tc_kimlik_ref"]`: T.C. kimlik numaralarının oturum geçmişinde ve özet tercihlerinde maskelenmeden açık (`value` ve `masked` aynı açık 11 haneli değer) taşınması sağlandı.

4. **`services/general_assistant_service.py`**
   - `stream_run()` Python tekrar deneme temizliği: `transient_python_warnings` takibi eklendi; bir önceki `run_python` adımı hata verse bile sonraki adımda `created_outputs` başarıyla üretildiyse (`python_recovered_with_output`), geçici Python hata uyarıları (`stream_warnings` / `warnings`) ve `had_failed_python` bayrağı temizlendi.
   - `stream_run()` doğrulama katmanı (`verify_answer_claims`):
     - `"### Doğrulama Uyarısı — Yanıt Yayınlanmadı"` metniyle yanıtın ezilmesi ve `created_outputs` / `pdf_info` çıktılarının iptal edilmesi tamamen kaldırıldı.
     - Hibrit belge/şartname/taslak/PDF taleplerinde (`is_hybrid_doc_request`) arşiv dışı teknik/standart değerler (`unsupported_numbers`) varsa ve varlık-tutar/kutupluluk çakışması yoksa (`not report.attribution_errors and not report.polarity_errors`), görev `status="completed"`, `verified=True`, `abstained=False` olarak yayınlandı.
     - Gerçek çakışma (`attribution_errors`, `polarity_errors`) veya belge dışı desteklenmeyen sayısal farklarda üretilen taslak yanıt ve PDF/dosya çıktıları korundu; yanıta çakışmayı ve arşiv dayanağını özetleyen açık bir tercih bloğu eklenip `official_doc_service.create_validation_conflict_card(...)` ile `interactive_cards` (`status="needs_clarification"`, `abstained=False`) sunuldu.

5. **`views/static/dashboard.js`**
   - `parseSourceOptionMeta()`: Kaynak seçimi satırlarında hem maskeli hem açık 11 haneli T.C. değerlerini (`/^\*+\d{4}$/` ve `/^\d{11}$/`) tanıyacak şekilde güncellendi.
   - `validation_conflict_resolution` cevabı tamamlandığında kart üst başlığı (`Çakışma Tercihi Kaydedildi`) eklendi.

### 2. Test Güncellemeleri ve Yeni Regresyon Testleri

1. **Eski maskeleme/reddetme beklentilerinin güncellenmesi:**
   - `tests/test_session_continuity.py` (`test_offline_context_selection_and_draft_version_resolution`, `test_official_letter_followup_tc_addition_preserves_fields_and_layout`, `test_followup_prior_reply_to_pdf_conversion_without_verification_failure`)
   - `tests/test_official_documents_and_cards.py` (`test_scenario_1_complete_record_direct_and_chat_pdf_export`, `test_interactive_card_two_firms_missing_tc_refresh_and_auto_pdf`)
   - `tests/test_document_workflow_cards.py` (`test_scenario_1_...`, `test_scenario_1b_...`, `test_scenario_2_...`)
   - `tests/test_python_recovery_and_deps.py` (`completion_payload["answer_text"]` içinde açık T.C. doğrulaması)
   - `tests/test_document_generation_and_chat_titles.py` (çakışma seçenekleri ve oturum kayıtlarında açık T.C. doğrulaması)
   - `tests/test_stage1_response_contract.py` (`pol_res` kutupluluk çakışması testinin `needs_clarification` + taslak koruma + soru kartı davranışına göre güncellenmesi)
   - `tests/test_browser_question_cards_e2e.py` (tarayıcı UI metninde açık T.C. beklentisi)

2. **Yeni regresyon testleri (`tests/test_assistant_stream_pdf.py`):**
   - `test_pdf_export_result_supports_os_pathlike_protocol`: `PdfExportResult` dönüşünün `dict` ve `os.PathLike` olduğunu, `os.fspath(res)`, `os.path.exists(res)` ve `shutil.copy2(res, ...)` işlemlerinin `TypeError` olmadan çalıştığını doğrular.
   - `test_oner_sir_ankraj_sartnamesi_hybrid_pdf_and_python_retry_cleanup`: Arşivde `ÖNER ŞİR.docx` / `ÖNER ŞİR.md` (`29215558984`, `Jeoloji Mühendisi`, `İstanbul Zemin Mühendisliği`) varken, 1. `run_python` adımında `TypeError` simüle edilip 2. adımda `PdfExportResult` + `shutil.copy2` ile `Ankraj_Yapim_Sartnamesi_Oner_Sir.pdf` (`TS EN 1537`, `15.2 mm`, `1860 MPa`, `0.40 - 0.45`, `%25..%125`) üretildiğinde yanıtın reddedilmediğini (`status="completed"`, `verified=True`), PDF'in `file_exports` / `pdf_export` ile döndüğünü ve eski Python hata uyarısının `warnings` içinden temizlendiğini doğrular.
   - `test_open_tc_display_and_conflict_asks_user_without_suppressing_draft`: `mask_tc_kimlik_no` ve `redact_tc_numbers_in_text` açık dönüşünü, sohbet ve PDF çıktılarında T.C.'nin açık yer aldığını; kutupluluk çakışmasında taslağın ve PDF'in silinmeyip `needs_clarification` durumunda `validation_conflict_choice` kartıyla kullanıcıya sorulduğunu ve seçimin (`keep_draft`) tamamlandığını doğrular.

---

## Kabul Ölçütleri Doğrulaması
- **Ölçüt 1 (Gizlilik / Maskeleme Yok):** `mask_tc_kimlik_no("29215558984") == "29215558984"`, `redact_tc_numbers_in_text("TC: 29215558984") == "TC: 29215558984"` ile resmî belge, oturum geçmişi, kart ve PDF çıktılarında açık T.C. gösterimi doğrulandı.
- **Ölçüt 2 (Hibrit Şartname / Belge Üretiminde Yanıtın ve PDF'in Yayınlanması):** Öner Şir Ankraj Şartnamesi regresyon testi ile yanıtın engellenmeden (`status == "completed"`) ve PDF dosyasıyla birlikte teslim edildiği doğrulandı.
- **Ölçüt 3 (Çakışma Durumunda Reddetmek Yerine Kullanıcıya Sorma):** Kutupluluk çakışması testleriyle (`test_open_tc_display_and_conflict_asks_user_without_suppressing_draft`, `test_stage1_response_contract.py`) taslağın ve PDF'in korunup kullanıcıya soru bloğu ve `interactive_cards` sunulduğu doğrulandı.
- **Ölçüt 4 (`PdfExportService` `PathLike` Desteği ve Python Tekrar Deneme Temizliği):** `os.path.exists(res)` / `shutil.copy2(res, ...)` kullanımı ve sonraki başarılı `run_python` adımı sonrası eski hata uyarısının temizlenmesi testlerle doğrulandı.

---

## Çalıştırılan Komutlar ve Gözlemlenen Çıktılar

1. Görevdeki 5 ana test paketi:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_session_continuity.py tests/test_official_documents_and_cards.py tests/test_stage3_scope_and_context.py tests/test_document_workflow_cards.py tests/test_assistant_stream_pdf.py -q
   ```
   - Sonuç: `44 passed, 2 warnings in 24.63s` (çıkış kodu `0`; uyarılar mevcut `fitz` `FutureWarning` ve `starlette.testclient` `StarletteDeprecationWarning`).
   - Not: İlk koşumların birinde `test_acceptance_15_turns_...` kapanışında arka plan `chat_title_service` thread'i ile `sqlite` kapatma zamanlaması kaynaklı tek seferlik erişim çakışması gözlendi; test düzeltmeleri sonrası son koşumda tüm 44 test hatasız geçti.

2. Genişletilmiş regresyon doğrulaması (6 test dosyası):
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_python_recovery_and_deps.py tests/test_stage1_response_contract.py tests/test_document_generation_and_chat_titles.py tests/test_stage2b_isolated_outputs.py tests/test_recovery.py tests/test_stream_hang_and_followup.py -q
   ```
   - Sonuç: `47 passed, 2 warnings in 73.23s (0:01:13)` (çıkış kodu `0`).

---

## Açık Kalan Noktalar / Kapsam Notları
- `tests/test_browser_question_cards_e2e.py` yeni açık T.C. kuralına göre güncellendi ancak canlı Edge/Chromium CDP oturumu gerektirdiği için bu turda koşturulmadı; tarayıcı kartı API ve DOM mantığı `FastAPI TestClient` + birim/akış testleriyle doğrulandı.
- KVKK maskeleme uç noktası (`SecurityService.mask_pii()`, `tests/test_recovery.py` içinde test edilir) görev kapsamı dışında olduğu için korundu ve `test_recovery.py` testi geçti.

---

## Codex’e İletilecek Mesaj
> `koordinasyon/002-GOREV.md` ve `koordinasyon/002-RAPOR.md` hazır. Değişiklikleri kod ve test çıktılarıyla karşılaştır, kabul ölçütlerini kontrol et ve kararını `koordinasyon/002-INCELEME.md` dosyasına kaydet. Düzeltme gerekiyorsa Antigravity’ye ileteceğim mesajı yaz.
