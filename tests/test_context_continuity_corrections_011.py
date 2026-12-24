"""Çok turlu oturum bağlamı, konum/düzeltme yakalama, cevapsız tur devamlılığı,
okunmuş belge/e-posta sürekliliği ve kişi başlığı yanlış-pozitif regresyon testleri.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from models.schemas import FileCategory
from services.archive_batch import prior_archive_evidence
from services.conversation_context_service import ConversationContextService
from services.person_field_table_service import _looks_like_explicit_person_entry
from tests.test_case_site_attribution_and_scope import _make_vm, _seed_doc


def test_group16_hasan_yazar_read_documents_and_wrong_party_isolation(tmp_path: Path) -> None:
    vm, archive_dir = _make_vm(tmp_path)
    try:
        tender_text = (
            "Form No.2 - Teklif Sahibinin Dava Geçmişi Beyanı: "
            "Davacı Hasan Yazar, Bakırköy 3. İş Mahkemesi 2024/118 E. devam eden iş davası."
        )
        tender_id, tender_ver, tender_sha = _seed_doc(
            vm,
            archive_dir,
            rel_path="İhale/teklif sahibinin dava geçmişi.docx",
            text=tender_text,
            category=FileCategory.WORD,
            page_count=1,
        )
        ali_id, ali_ver, ali_sha = _seed_doc(
            vm,
            archive_dir,
            rel_path="DAVALAR/Ali Beyazit/durusma_tutanagi.pdf",
            text="Davacı Ali Beyazit, Bakırköy 12. İş Mahkemesi davalı listesi.",
            category=FileCategory.PDF,
            page_count=1,
        )

        sid = "sess-group16"
        vm.engine.catalog.create_chat_session(session_id=sid, title="Hasan Yazar")
        vm.engine.catalog.append_chat_message(
            sid,
            "user",
            "hasan yazar dava dosyasını özetlermisin",
        )
        a1 = vm.engine.catalog.append_chat_message(
            sid,
            "assistant",
            "Teklif sahibinin dava geçmişi formunda Bakırköy 3. İş Mahkemesi belirtilmiştir.",
            status="completed",
            citations=[
                {
                    "source_type": "archive",
                    "doc_id": tender_id,
                    "version_id": tender_ver,
                    "sha256": tender_sha,
                    "file_name": "teklif sahibinin dava geçmişi.docx",
                    "file_path": str((archive_dir / "İhale/teklif sahibinin dava geçmişi.docx").resolve()),
                    "excerpt": tender_text,
                    "chunk_index": 0,
                }
            ],
            coverage={
                "verified": True,
                "response_tier": "verified",
                "document_coverage": [
                    {
                        "doc_id": tender_id,
                        "version_id": tender_ver,
                        "file_name": "teklif sahibinin dava geçmişi.docx",
                        "coverage_ratio": 1.0,
                        "is_complete_document": True,
                    }
                ],
            },
        )

        ctx_svc = ConversationContextService(vm.engine.catalog)
        prep_286 = ctx_svc.prepare(
            session_id=sid,
            current_query="daavada bilir kişi raporu düzenlendimi",
            resolve_archive_names=False,
        )
        assert prep_286.context_used["applied"] is True
        assert prep_286.context_used["resolved_persons"] == ["Hasan Yazar"]
        assert prep_286.session_summary["entities"]["active_person"] == "Hasan Yazar"
        assert any("Hasan Yazar" in p["value"] for p in prep_286.session_summary["entities"]["person_history"])
        read_docs = prep_286.session_summary["read_documents"]
        assert any(
            rd["doc_id"] == tender_id
            and rd["coverage_ratio"] == 1.0
            and rd["is_complete_document"] is True
            for rd in read_docs
        )
        assert tender_id in prep_286.context_used["read_doc_ids"]
        assert tender_id in prep_286.context_used["target_doc_ids"]
        assert int(a1["id"]) in prep_286.context_used["referenced_message_ids"]

        # Yanlış taraf belgesi (Ali Beyazit) ara turda atıfta geçse bile sonraki turda elenmeli ve 8267 korunmalı
        vm.engine.catalog.append_chat_message(sid, "user", "daavada bilir kişi raporu düzenlendimi")
        vm.engine.catalog.append_chat_message(
            sid,
            "assistant",
            "Bilirkişi raporu bulunamadı.",
            status="partial",
            citations=[
                {
                    "source_type": "archive",
                    "doc_id": ali_id,
                    "version_id": ali_ver,
                    "sha256": ali_sha,
                    "file_name": "durusma_tutanagi.pdf",
                    "file_path": str((archive_dir / "DAVALAR/Ali Beyazit/durusma_tutanagi.pdf").resolve()),
                    "excerpt": "Ali Beyazit davası",
                    "chunk_index": 0,
                }
            ],
        )

        prep_298 = ctx_svc.prepare(
            session_id=sid,
            current_query="hasan yazar davasında davalıları listele",
            resolve_archive_names=False,
        )
        assert ali_id in prep_298.excluded_doc_ids
        assert tender_id in prep_298.context_used["read_doc_ids"]
        assert tender_id in prep_298.context_used["target_doc_ids"]

        carried, reminder = prior_archive_evidence(
            vm.engine.catalog,
            sid,
            "hasan yazar davasında davalıları listele",
            prep_298,
        )
        assert any(c["doc_id"] == tender_id for c in carried)
        assert all(c["doc_id"] != ali_id for c in carried)
        assert tender_text in reminder

        prompt = vm.query_vm.assistant_service._build_agent_prompt(
            "hasan yazar davasında davalıları listele",
            [],
            allow_web_search=False,
            allow_archive_search=True,
            prepared_context=prep_298,
        )
        assert "ZATEN TAM OKUNMUŞ BELGELER" in prompt
        assert "teklif sahibinin dava geçmişi.docx" in prompt
        assert f"doc_id={tender_id}" in prompt
    finally:
        vm.close()


def test_group17_email_sources_and_location_hint_routing(tmp_path: Path) -> None:
    vm, archive_dir = _make_vm(tmp_path)
    try:
        tss_id, _, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Sigortalar/2025_TSS_Police.pdf",
            text="2025 yılı Tamamlayıcı Sağlık Sigortası poliçe bedeli 145.000 TL.",
            category=FileCategory.PDF,
        )
        isg_id, _, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Güncel Projeler/Merkez/isg_sigorta_beyani.pdf",
            text="Şantiye İSG sigorta işe giriş bildirgesi.",
            category=FileCategory.PDF,
        )

        sid = "sess-group17"
        vm.engine.catalog.create_chat_session(session_id=sid, title="Sigorta Teklifi")
        vm.engine.catalog.append_chat_message(
            sid,
            "user",
            "sigorta borsam dan gelen güncel teklif mailini özetle",
        )
        vm.engine.catalog.append_chat_message(
            sid,
            "assistant",
            "Türkiye Sigorta 2026-2027 TSS teklifi esra@sigortaborsam.com tarafından gönderilmiştir.",
            status="completed",
            citations=[
                {
                    "doc_id": None,
                    "email_message_id": 767,
                    "account_id": 1,
                    "file_name": "esra@sigortaborsam.com — Türkiye Sigorta 2026-2027 TSS Teklifi",
                    "file_path": "E-posta Hesabı: info@istanbulzemin.com",
                    "section_title": "E-posta (Gelen · 10.12.2026)",
                    "source_type": "email",
                    "snippet": "2026-2027 TSS teklif tutarı 182.000 TL.",
                    "excerpt": "2026-2027 TSS teklif tutarı 182.000 TL.",
                }
            ],
        )

        ctx_svc = ConversationContextService(vm.engine.catalog)
        prep_290 = ctx_svc.prepare(
            session_id=sid,
            current_query="bu yılkı teklif fiyat ve içerik olarak önceki yıllar ilekarşılaştır",
            resolve_archive_names=False,
        )
        assert prep_290.context_used["applied"] is True
        assert prep_290.needs_clarification is False
        assert any(
            es.get("email_message_id") == 767 and "esra@sigortaborsam.com" in str(es.get("sender") or "")
            for es in prep_290.session_summary["email_sources"]
        )
        assert any(
            ss.get("source_type") == "email" and ss.get("email_message_id") == 767
            for ss in prep_290.session_summary["selected_sources"]
        )

        # Asistan modunda konum bildirimi verilince resolve_archive_names hafif katalog çözümlemesi açılmalı
        _, _, prep_292, _ = vm.query_vm._prepare_chat_turn_with_message(
            sid,
            "sigortalar dosyasında önceki yıllar policeleri var",
            mode="assistant",
            model_name="qwen3:8b",
        )
        assert prep_292 is not None
        assert prep_292.context_used["applied"] is True
        assert any(
            c.get("kind") == "location_hint" and c.get("value") == "sigortalar"
            for c in prep_292.session_summary["corrections"]
        )
        assert "sigortalar" in (prep_292.active_filters.get("folder_hints") or [])
        assert "sigortalar" in (prep_292.active_filters.get("file_hints") or [])
        assert tss_id in prep_292.target_doc_ids
        assert isg_id not in prep_292.target_doc_ids

        prompt_292 = vm.query_vm.assistant_service._build_agent_prompt(
            "sigortalar dosyasında önceki yıllar policeleri var",
            [],
            allow_web_search=False,
            allow_archive_search=True,
            prepared_context=prep_292,
        )
        assert "KULLANICI KONUM/KLASÖR İPUÇLARI" in prompt_292
        assert "OTURUMDAKİ E-POSTA KAYNAKLARI" in prompt_292
        assert "sigortalar" in prompt_292

        captured_queries: list[str] = []

        def _capture_search(q: str, top_k: int = 10, **kwargs: Any):
            captured_queries.append(q)
            return []

        vm.engine.search_hybrid_rrf = _capture_search
        vm.query_vm.assistant_service._run_tool(
            "search_archive",
            {"query": "sigorta poliçe"},
            False,
            True,
            [],
            set(),
            [],
            [],
            question="sigortalar dosyasında önceki yıllar policeleri var",
            prepared_context=prep_292,
        )
        assert captured_queries
        assert "sigortalar" in captured_queries[0].lower()
    finally:
        vm.close()


def test_group19_numbered_item_5_talu_tekstil_narrows_target_docs(tmp_path: Path) -> None:
    vm, archive_dir = _make_vm(tmp_path)
    try:
        t1, v1, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Projeler/Bağcılar - Talu Tekstil/SGK_Kapanis.pdf",
            text="Bağcılar - Talu Tekstil şantiyesi SGK dosyası kapanış tarihi 18.06.2024.",
        )
        # t2 ve t3 dosya yolu/adında şantiye adı geçmez; yalnızca 5. maddedeki virgüllü doc_id listesiyle çözülmelidir
        t2, v2, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Arşiv/Genel/Ruhsat_2024.pdf",
            text="Yapı ruhsatı belgesi.",
        )
        t3, v3, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Arşiv/Genel/Hizmet_Listesi.pdf",
            text="Çalışan hizmet listesi.",
        )
        ilyas_id, ilyas_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Projeler/İlyas Karahan Projesi/SGK.pdf",
            text="İlyas Karahan şantiyesi SGK belgesi.",
        )
        hq_other_id, hq_other_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Projeler/Göktürk - İnter Yapı/Merkez_2471_Sk.pdf",
            text="Şirket merkez adresi 2471. Sk. No:12 Göktürk İnter Yapı şantiyesi SGK kaydı.",
        )

        ctx_svc = ConversationContextService(vm.engine.catalog)
        msgs = [
            {"id": 302, "role": "user", "content": "bana bağcılardaki şantiyeleri listele."},
            {
                "id": 303,
                "role": "assistant",
                "content": (
                    "Bağcılar'daki şantiyeler:\n"
                    "1. Göktürk - İnter Yapı (Merkez: 2471. Sk.)\n"
                    "2. Örnek B\n"
                    "3. Örnek C\n"
                    "4. İlyas Karahan Projesi\n"
                    f"5. **Bağcılar - Talu Tekstil** (doc_id={t1}, {t2}, {t3})"
                ),
                "status": "completed",
                "coverage": {"verified": True, "response_tier": "verified"},
                "citations": [
                    {
                        "source_type": "archive",
                        "doc_id": hq_other_id,
                        "version_id": hq_other_ver,
                        "file_name": "Merkez_2471_Sk.pdf",
                        "file_path": str((archive_dir / "Projeler/Göktürk - İnter Yapı/Merkez_2471_Sk.pdf").resolve()),
                        "excerpt": "2471. Sk. merkez adresi Göktürk İnter Yapı",
                    },
                    {
                        "source_type": "archive",
                        "doc_id": ilyas_id,
                        "version_id": ilyas_ver,
                        "file_name": "SGK.pdf",
                        "file_path": str((archive_dir / "Projeler/İlyas Karahan Projesi/SGK.pdf").resolve()),
                    },
                    {
                        "source_type": "archive",
                        "doc_id": t1,
                        "version_id": v1,
                        "file_name": "SGK_Kapanis.pdf",
                        "file_path": str((archive_dir / "Projeler/Bağcılar - Talu Tekstil/SGK_Kapanis.pdf").resolve()),
                    },
                    {
                        "source_type": "archive",
                        "doc_id": t2,
                        "version_id": v2,
                        "file_name": "Ruhsat_2024.pdf",
                        "file_path": str((archive_dir / "Arşiv/Genel/Ruhsat_2024.pdf").resolve()),
                    },
                    {
                        "source_type": "archive",
                        "doc_id": t3,
                        "version_id": v3,
                        "file_name": "Hizmet_Listesi.pdf",
                        "file_path": str((archive_dir / "Arşiv/Genel/Hizmet_Listesi.pdf").resolve()),
                    },
                ],
            },
        ]
        prep = ctx_svc.prepare(
            session_id="sess-group19",
            current_query="5. maddedeki şantiyede sgk dosyası hangi tarihrte kapandı",
            prior_messages=msgs,
            resolve_archive_names=False,
        )
        assert prep.context_used["applied"] is True
        rli = prep.context_used["resolved_list_item"]
        assert rli is not None
        assert rli["index"] == 5
        assert "Talu Tekstil" in rli["title"]
        assert set(rli["doc_ids"]) == {t1, t2, t3}
        assert set(prep.target_doc_ids) == {t1, t2, t3}
        assert t2 in prep.target_doc_ids and t3 in prep.target_doc_ids
        assert ilyas_id not in prep.target_doc_ids
        assert hq_other_id not in prep.target_doc_ids
        assert prep.active_filters["project_name"] == "Bağcılar - Talu Tekstil"
        assert prep.context_used["active_place"] == "Bağcılar - Talu Tekstil"
        assert "Talu Tekstil" in prep.resolved_query
    finally:
        vm.close()


def test_group20_person_heading_false_positives_and_real_names(tmp_path: Path) -> None:
    assert _looks_like_explicit_person_entry("Yapılan Düzenlemeler:") is False
    assert _looks_like_explicit_person_entry("Damga Vergisi Hesaplaması") is False
    assert _looks_like_explicit_person_entry("Hasan Yazar") is True
    assert _looks_like_explicit_person_entry("Ali Güler") is True
    assert _looks_like_explicit_person_entry("Metin Yılmaz") is True
    assert _looks_like_explicit_person_entry("Ahmet Özel") is True

    vm, _ = _make_vm(tmp_path)
    try:
        ctx_svc = ConversationContextService(vm.engine.catalog)
        msgs_headings = [
            {"id": 348, "role": "user", "content": "Bu tabloyu düzenle"},
            {
                "id": 349,
                "role": "assistant",
                "content": "## Yapılan Düzenlemeler:\n- Satırlar hizalandı\n\n### Damga Vergisi Hesaplaması\n- Tutar: 1.250 TL",
                "status": "completed",
            },
        ]
        prep = ctx_svc.prepare(
            session_id="sess-g20-headings",
            current_query="özetle",
            prior_messages=msgs_headings,
            resolve_archive_names=False,
        )
        ents = prep.session_summary["entities"]
        assert ents["active_person_list"] == []
        assert ents["person_history"] == []
    finally:
        vm.close()


def test_group20_format_and_numeric_corrections(tmp_path: Path) -> None:
    vm, _ = _make_vm(tmp_path)
    try:
        ctx_svc = ConversationContextService(vm.engine.catalog)

        # 1. Biçim düzeltmesi ("şekil değişmiş")
        msgs_format = [
            {"id": 348, "role": "user", "content": "Bu tabloyu düzenle"},
            {
                "id": 349,
                "role": "assistant",
                "content": "## Yapılan Düzenlemeler:\n- Satırlar hizalandı\n\n### Damga Vergisi Hesaplaması\n- Tutar: 1.250 TL",
                "status": "completed",
            },
        ]
        prep_350 = ctx_svc.prepare(
            session_id="sess-g20-fmt",
            current_query="şekil değişmiş",
            prior_messages=msgs_format,
            resolve_archive_names=False,
        )
        assert prep_350.context_used["applied"] is True
        assert any(c.get("kind") == "format_complaint" for c in prep_350.session_summary["corrections"])
        assert 349 in prep_350.context_used["referenced_message_ids"]
        assert prep_350.session_summary["entities"]["active_person_list"] == []

        # 2. Sayısal düzeltme ("doğru değil tolam 50.074,71")
        msgs_num = [
            {"id": 416, "role": "user", "content": "Toplam vergiyi hesapla"},
            {
                "id": 417,
                "role": "assistant",
                "content": "### Damga Vergisi Hesaplaması\nToplam Hesaplanan Vergi: 45.863,38 TL",
                "status": "completed",
            },
        ]
        prep_418 = ctx_svc.prepare(
            session_id="sess-g20-num",
            current_query="Toplam Hesaplanan Vergi: 28.500 + 21.574,71 ≈ 45.863,38 TL doğru değil tolam 50.074,71",
            prior_messages=msgs_num,
            resolve_archive_names=False,
        )
        assert prep_418.context_used["applied"] is True
        assert 417 in prep_418.context_used["referenced_message_ids"]
        assert any(
            c.get("kind") == "numeric_correction" and "50.074,71" in str(c.get("to") or c.get("value") or "")
            for c in prep_418.session_summary["corrections"]
        )
        assert prep_418.session_summary["entities"]["active_person_list"] == []
        prompt_418 = vm.query_vm.assistant_service._build_agent_prompt(
            "Toplam Hesaplanan Vergi: 28.500 + 21.574,71 ≈ 45.863,38 TL doğru değil tolam 50.074,71",
            [],
            allow_web_search=False,
            allow_archive_search=False,
            prepared_context=prep_418,
        )
        assert "KULLANICI DÜZELTMELERİ" in prompt_418
        assert "50.074,71" in prompt_418
    finally:
        vm.close()


def test_group20_unanswered_prior_user_message_and_short_ack(tmp_path: Path) -> None:
    vm, _ = _make_vm(tmp_path)
    try:
        sid_ack = "sess-g20-ack"
        vm.engine.catalog.create_chat_session(session_id=sid_ack, title="Fatura Excel")
        vm.engine.catalog.save_chat_attachment(
            attachment_id="c18735bf863e4e6da148e9245bf7a5b7",
            session_id=sid_ack,
            file_name="Turkcell 14 12 26.pdf",
            stored_path=str((tmp_path / "Turkcell 14 12 26.pdf").resolve()),
            extension=".pdf",
            mime_type="application/pdf",
            size_bytes=120,
            sha256="sha-turkcell",
            health_status="healthy",
            extracted_text="Turkcell fatura tutarı 1.450,00 TL",
            preview="Turkcell fatura",
        )
        m374 = vm.engine.catalog.append_chat_message(sid_ack, "user", "Önceki Excel dosyası açık kaldı")
        vm.engine.catalog.append_chat_message(sid_ack, "assistant", "Dosya kilitli olduğu için yazamadım, kapatıp bildirin.", status="partial")
        m375 = vm.engine.catalog.append_chat_message(
            sid_ack,
            "user",
            "Turkcell 14 12 26.pdf faturasını Excel tablosuna yaz",
            status="completed",
            attachments=[
                {
                    "attachment_id": "c18735bf863e4e6da148e9245bf7a5b7",
                    "file_name": "Turkcell 14 12 26.pdf",
                }
            ],
        )
        assert m374["id"] < m375["id"]

        _, _, prep_376, _ = vm.query_vm._prepare_chat_turn_with_message(
            sid_ack,
            "kapattım",
            mode="assistant",
            model_name="qwen3:8b",
        )
        assert prep_376 is not None
        assert prep_376.context_used["applied"] is True
        assert int(m375["id"]) in prep_376.context_used["referenced_message_ids"]
        assert "c18735bf863e4e6da148e9245bf7a5b7" in prep_376.context_used["target_attachment_ids"]
        assert "dosya kapatıldı" in prep_376.resolved_query.lower()
        assert "turkcell" in prep_376.resolved_query.lower()

        prompt_376 = vm.query_vm.assistant_service._build_agent_prompt(
            "kapattım",
            [],
            allow_web_search=False,
            allow_archive_search=False,
            prepared_context=prep_376,
        )
        assert "CEVAPSIZ ÖNCEKİ KULLANICI MESAJI" in prompt_376
        assert "Turkcell 14 12 26.pdf" in prompt_376
    finally:
        vm.close()


def test_group20_current_attachment_priority_avoids_clarification(tmp_path: Path) -> None:
    vm, _ = _make_vm(tmp_path)
    try:
        ctx_svc = ConversationContextService(vm.engine.catalog)
        prior_multi = [
            {"id": 390, "role": "user", "content": "Eski bordro belgelerini getir"},
            {
                "id": 391,
                "role": "assistant",
                "content": "## Yapılan Düzenlemeler:\nİki belge listelendi.",
                "status": "completed",
                "citations": [
                    {"source_type": "archive", "doc_id": 101, "file_name": "Eski1.pdf"},
                    {"source_type": "archive", "doc_id": 102, "file_name": "Eski2.pdf"},
                ],
            },
        ]
        prep_392 = ctx_svc.prepare(
            session_id="sess-g20-att",
            current_query="bu dosyada yazan gelir vergisini kontrol eder misin?",
            prior_messages=prior_multi,
            current_attachments=[
                {
                    "attachment_id": "kitap1-att",
                    "file_name": "Kitap1.xlsx",
                    "extension": ".xlsx",
                    "preview": "Gelir Vergisi: 28.500 TL",
                }
            ],
            resolve_archive_names=False,
        )
        assert prep_392.needs_clarification is False
        assert "kitap1-att" in prep_392.context_used["target_attachment_ids"]
        assert prep_392.target_doc_ids == []
    finally:
        vm.close()
