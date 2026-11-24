# 001 · Resmî belge ve taslak oturumlarında doğal takip komutlarıyla T.C. ekleme ve PDF güncelleme devamlılığı incelemesi

24 Kasım 2026 · **Kabul edildi**

`001-RAPOR.md` dosyasını `001-GOREV.md`, gerçek kod değişiklikleri (`services/conversation_context_service.py`, `services/general_assistant_service.py`, `services/official_document_service.py`, `tests/test_session_continuity.py`) ve bağımsız çalıştırdığım pytest çıktısıyla karşılaştırdım. Üç kabul ölçütü de eksiksiz karşılandı.

## Kabul ölçütleri kontrolü

1. **Resmî belge ardından doğal cümleyle T.C. ekleme (`official_letter` devamlılığı) — Karşılandı**
   - `ConversationContextService.prepare()` içinde `detect_tc_preference(raw_q)` sinyali ve `session_db_drafts` eşleştirmesi (`document_id`, `file_exports[*].document_id`, `draft_document_type`, `draft_fields`, `draft_provenance`) doğru bağlanmış.
   - `GeneralAssistantService._try_resolve_session_continuity_turn()` ve `OfficialDocumentService.start_draft_revision_tc_workflow()` içinde hedef taslak bir `official_letter` olduğunda sohbet özet sarmalayıcısının (`"**ŞANTİYE ŞEFİ ATAMA YAZISI** resmî yazışma düzeninde hazırlandı..."`) PDF gövdesine sızması engellenmiş; önceki taslağın doğrulanmış alanları (`issuing_company`, `assigned_person`, `project_or_site`, `role_title`, `user_skipped` imza tercihi) korunarak arşivdeki T.C. (`29068688456`) çekilmiş ve yine `official_letter` düzeninde yeni PDF üretilmiş. Arşivde T.C. olmadığında ise yalnızca `tc_kimlik_no` soru kartının açıldığı `test_official_letter_followup_tc_addition_preserves_fields_and_layout` testiyle doğrulandı.
2. **Önceki asistan yanıtını doğal ifadeyle PDF'e dönüştürme — Karşılandı**
   - `_PRIOR_REPLY_PDF_MARKERS` ve `_looks_like_new_document_request()` ile `"tamam. verdigin yanita gore pdf yap iste."` ve `"verdiğin cevabı pdf yap"` ifadeleri yerel LLM'e veya doğrulama katmanı reddine (`Doğrulama Uyarısı — Yanıt Yayınlanmadı`) düşmeden doğrudan hedef taslağa (`target_draft`, `<140` karakterlik kısa yanıtlar için fallback dahil) bağlanıp PDF'e dönüştürüldü; geçerli T.C. kimlik numaralarının `redact_tc_numbers_in_text` ile maskelendiği `test_followup_prior_reply_to_pdf_conversion_without_verification_failure` testiyle doğrulandı.
3. **Mevcut oturum devamlılığı ve resmî belge testlerinin korunması — Karşılandı**
   - Bağımsız olarak çalıştırılan `.\.venv\Scripts\python.exe -m pytest tests/test_session_continuity.py tests/test_official_documents_and_cards.py tests/test_stage3_scope_and_context.py -q` komutu `21 passed in 16.23s` (çıkış kodu `0`) ile geçti.

001 numaralı görev kapandı. Sıradaki ürün hedefi için `002-GOREV.md` açılabilir.
