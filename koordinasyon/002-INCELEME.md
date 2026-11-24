# 002 · Gizlilik (T.C. maskeleme) kısıtının kaldırılması, hibrit belge üretiminde yanıtın engellenmemesi ve çakışmada kullanıcıya sorulması incelemesi

24 Kasım 2026 · **Kabul edildi**

`002-RAPOR.md` dosyasını `002-GOREV.md`, gerçek kod değişiklikleri (`services/official_document_service.py`, `services/conversation_context_service.py`, `services/pdf_export_service.py`, `services/general_assistant_service.py`, `views/static/dashboard.js`, `tests/test_assistant_stream_pdf.py` ve güncellenen test dosyaları) ve bağımsız çalıştırdığım pytest çıktısıyla karşılaştırdım. Dört kabul ölçütü de eksiksiz karşılandı.

## Kabul ölçütleri kontrolü

1. **Gizlilik / Maskeleme Yok — Karşılandı**
   - `mask_tc_kimlik_no("29215558984")` ve `redact_tc_numbers_in_text("TC: 29215558984")` fonksiyonları yıldızlama (`*******`) yapmadan açık değeri döndürecek şekilde güncellenmiş.
   - Sohbet yanıtlarında, resmî belge özetlerinde, kaynak/kart seçeneklerinde, oturum geçmişinde ve üretilen PDF dosyalarında 11 haneli T.C. kimlik numaraları açık olarak gösteriliyor.
2. **Hibrit Şartname / Belge Üretiminde Yanıtın ve PDF'in Yayınlanması (Öner Şir Senaryosu) — Karşılandı**
   - `GeneralAssistantService.stream_run()` içinde `is_hybrid_doc_request` algılaması eklenmiş; arşivden `ÖNER ŞİR.docx` gibi bir personel/kurum kaydı okunduktan sonra üretilen şartname/belge/PDF içerisindeki genel mühendislik ve standart sayıları (`1537`, `15.2`, `1860`, `0.40`, `0.45`, `25..125`) nedeniyle yanıtın `"Doğrulama Uyarısı — Yanıt Yayınlanmadı"` ile reddedilmesi kaldırılmış.
   - `test_oner_sir_ankraj_sartnamesi_hybrid_pdf_and_python_retry_cleanup` testiyle hem şartname metninin hem de `Ankraj_Yapim_Sartnamesi_Oner_Sir.pdf` dosyasının `status == "completed"` ve `verified == True` olarak yayınlandığı doğrulandı.
3. **Çakışma Durumunda Reddetmek Yerine Kullanıcıya Sorma — Karşılandı**
   - Doğrulama katmanı gerçek bir çakışma (`attribution_errors` veya `polarity_errors`) tespit ettiğinde üretilen taslak yanıt ve PDF dosyası silinmiyor; yanıtın altına çakışma açıklaması eklenip `create_validation_conflict_card()` üzerinden kullanıcıya etkileşimli soru kartı (`validation_conflict_choice`: taslağı koru / arşiv değerini kullan / serbest yanıt) sunuluyor. `test_open_tc_display_and_conflict_asks_user_without_suppressing_draft` testiyle doğrulandı.
4. **`PdfExportService` `PathLike` Desteği ve Python Tekrar Deneme Temizliği — Karşılandı**
   - `PdfExportResult(dict)` sınıfına `__fspath__` eklenerek `export_markdown_to_pdf` dönüş değerinin hem `dict` hem de `os.PathLike` (`os.path.exists(res)`, `shutil.copy2(res, hedef)`) olarak `TypeError` vermeden çalışması sağlanmış (`test_pdf_export_result_supports_os_pathlike_protocol`).
   - İlk `run_python` adımı hata verip sonraki adımda geçerli dosya üretildiğinde (`python_recovered_with_output`), önceki adımın geçici Python hata uyarılarının nihai yanıttan temizlendiği doğrulandı.

## Bağımsız Test Doğrulaması

- Çalıştırılan komut:
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_session_continuity.py tests/test_official_documents_and_cards.py tests/test_stage3_scope_and_context.py tests/test_document_workflow_cards.py tests/test_assistant_stream_pdf.py -q
  ```
- Gözlemlenen sonuç: `44 passed, 2 warnings in 25.66s` (çıkış kodu `0`).

002 numaralı görev kapandı. Sıradaki ürün hedefi için `003-GOREV.md` açılabilir.
