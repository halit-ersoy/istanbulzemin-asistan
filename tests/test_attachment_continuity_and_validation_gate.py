"""Oturum ek sürekliliği, Grup 20/34 regresyonları ve çıktısız tamamlama kapısı testleri."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from lxml import etree
import openpyxl

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.answer_validation import prune_supporting_citations
from services.document_structure_service import DocumentStructureService
from services.general_assistant_service import GeneralAssistantService
from tests.test_multi_person_profile_010 import _build_temp_app
from tests.test_workbook_chat_edit import (
    _WorkbookAwareScriptedProvider,
    _make_auth_headers,
    _parse_ndjson,
)


def _seed_archive_pdf(cat, root: Path, name: str, text: str) -> int:
    fp = root / "archive" / name
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(b"%PDF-1.4\n%test\n")
    doc_id = cat.upsert_document(
        FileInventoryRecord(
            path=str(fp),
            name=name,
            extension=".pdf",
            category=FileCategory.PDF,
            size_bytes=fp.stat().st_size,
            modified_at="2026-05-01T10:00:00Z",
            sha256=f"sha-{name}",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=1,
        ),
        [ExtractedChunk(chunk_index=0, text=text, char_start=0, char_end=len(text), page_number=1, section_title="Özet")],
        [],
    )
    return int(doc_id)


def _make_xlsx_bytes(rows: list[list[object]], sheet_name: str = "Hesap") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_cv_docx_bytes() -> bytes:
    doc = Document()
    doc.add_heading("Kişisel Bilgiler", level=1)
    doc.add_paragraph("Halit ERSOY — İnşaat Mühendisi")
    doc.add_heading("Beceriler", level=1)
    doc.add_paragraph("Python, AutoCAD, SAP2000")
    doc.add_heading("Deneyim", level=1)
    doc.add_paragraph("İstanbulzemin Mühendislik")
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_session_attachment_continuity_and_context_disambiguation(tmp_path: Path) -> None:
    client, vm, cat = _build_temp_app(tmp_path, db_name="att_continuity.db")
    try:
        pdf1_id = _seed_archive_pdf(cat, tmp_path, "2021 07 Muhtasar.pdf", "2021 Temmuz Muhtasar vergi beyannamesi")
        pdf2_id = _seed_archive_pdf(cat, tmp_path, "İSTANBUL ZEMİN - KASIM.PDF", "Kasım ayı bordro vergi özeti")

        class _ContinuityProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                user_q = self._extract_section(prompt, "KULLANICI İSTEĞİ:").split("\n\n", 1)[0].strip().lower()
                if "[ARAÇ SONUCU (recall_session_history)]" in prompt:
                    tail = prompt.rsplit("[ARAÇ SONUCU (recall_session_history)]", 1)[-1]
                    assert "session_attachments" in tail
                    assert "stored_path" not in tail
                    assert "notlar_ek.txt" in tail
                    assert "saha_raporu_ek.pdf" in tail
                    return "Oturumdaki ekli dosya bilgisi doğrulandı."
                if "hangi dosyalar" in user_q:
                    return json.dumps({"tool": "recall_session_history", "args": {"target": "summary"}}, ensure_ascii=False)
                if "saha_raporu_ek.pdf" in user_q:
                    assert "OTURUMDAKİ EKLİ KULLANICI DOSYALARI" in prompt
                    assert "saha_raporu_ek.pdf" in prompt
                    return "saha_raporu_ek.pdf takip turunda doğrulandı."
                if "saha raporunu" in user_q:
                    return "saha_raporu_ek.pdf özeti incelendi."
                if "2026 vergi dilimlerine" in user_q:
                    assert "OTURUMDAKİ EKLİ KULLANICI DOSYALARI" in prompt
                    return "Kitap1.xlsx dosyasındaki hesaplama incelendi."
                return "İlk turdaki ekli dosya özeti: Zemin taşıma gücü 340 kPa."

        prov = _ContinuityProvider()
        vm.engine.provider = prov
        _make_auth_headers(vm, client)
        sid = "sess-continuity-1"

        up_txt = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "notlar_ek.txt"},
            content="Zemin taşıma gücü 340 kPa olarak ölçüldü.".encode("utf-8"),
            headers={"Content-Type": "text/plain"},
        )
        assert up_txt.status_code == 200
        txt_aid = up_txt.json()["attachment_id"]

        # 1. Tur: Arşivden iki belge atfı simüle eden önceki oturum durumu için context_service doğrudan da test edilir
        r1 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "Bu dosyadaki değer nedir?",
                "attachment_ids": [txt_aid],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r1.status_code == 200
        d1 = next(e["payload"] for e in _parse_ndjson(r1.text) if e["type"] == "done")
        assert d1["status"] == "completed"

        up_pdf = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "saha_raporu_ek.pdf"},
            content=b"%PDF-1.4\n%saha eki\n",
            headers={"Content-Type": "application/pdf"},
        )
        assert up_pdf.status_code == 200
        pdf_aid = up_pdf.json()["attachment_id"]
        r_pdf = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "Bu dosyadaki saha raporunu özetle",
                "attachment_ids": [pdf_aid],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r_pdf.status_code == 200
        d_pdf = next(e["payload"] for e in _parse_ndjson(r_pdf.text) if e["type"] == "done")
        assert d_pdf["status"] == "completed"

        # 2. Tur (attachment_ids=[]): Önceki ekler (.txt ve .pdf) oturum bağlamında taşınmalı ve recall_session_history sızıntısız listelemeli
        r2 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "Bu dosyadaki bilgiyi koruyarak hangi dosyalar vardı hatırla",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r2.status_code == 200
        d2 = next(e["payload"] for e in _parse_ndjson(r2.text) if e["type"] == "done")
        assert d2["status"] == "completed"
        assert any("OTURUMDAKİ EKLİ KULLANICI DOSYALARI" in p and "EKLİ KULLANICI DOSYALARI" in p for p in prov.prompts[-2:])

        r_pdf_follow = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "saha_raporu_ek.pdf dosyasındaki bilgiyi koru",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r_pdf_follow.status_code == 200
        d_pdf_follow = next(e["payload"] for e in _parse_ndjson(r_pdf_follow.text) if e["type"] == "done")
        assert d_pdf_follow["status"] == "completed"
        assert pdf_aid in (d_pdf_follow["coverage"].get("context_used", {}).get("target_attachment_ids") or [])
        assert any(c.get("source_type") == "attached" and c.get("attachment_id") == pdf_aid for c in d_pdf_follow["citations"])

        # 3. Tur: Arşivde çoklu belge atfı bulunan oturumda yeni eklenen Kitap1.xlsx ile "bu dosyada" denildiğinde
        # ambiguous_this_document üretilmemeli ve session_attachments sürekliliği korunmalıdır.
        cat.append_chat_message(
            session_id=sid,
            role="user",
            content="gelir vergisini yaz",
            mode="assistant",
            status="completed",
        )
        cat.append_chat_message(
            session_id=sid,
            role="assistant",
            content="Muhtasar ve Kasım belgeleri incelendi.",
            mode="assistant",
            status="completed",
            citations=[
                {"doc_id": pdf1_id, "file_name": "2021 07 Muhtasar.pdf", "source_type": "archive"},
                {"doc_id": pdf2_id, "file_name": "İSTANBUL ZEMİN - KASIM.PDF", "source_type": "archive"},
            ],
            coverage={"verified": True},
        )
        xlsx_bytes = _make_xlsx_bytes([["Kalem", "Tutar"], ["Gelir Vergisi", 28500]])
        up_xl = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "Kitap1.xlsx"},
            content=xlsx_bytes,
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert up_xl.status_code == 200
        xl_aid = up_xl.json()["attachment_id"]
        xl_row = vm.query_vm.attachment_service.get_attachments([xl_aid])[0]

        r3 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "2026 vergi dilimlerine göre bu dosyada yazan gelir vergisini nasıl hesapladığını göster",
                "attachment_ids": [xl_aid],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r3.status_code == 200
        d3 = next(e["payload"] for e in _parse_ndjson(r3.text) if e["type"] == "done")
        ctx_used = d3["coverage"].get("context_used") or {}
        assert ctx_used.get("needs_clarification") is False
        assert ctx_used.get("reason") != "ambiguous_this_document"
        assert xl_aid in (ctx_used.get("target_attachment_ids") or [])
        assert d3["status"] != "needs_clarification"

        prep_check = vm.query_vm.context_service.prepare(
            session_id=sid,
            current_query="bu dosyada yazan gelir vergisi nedir",
        )
        assert len(prep_check.session_attachments) == 3
        assert [a["upload_order"] for a in prep_check.session_attachments] == [1, 2, 3]
        assert [a["extension"] for a in prep_check.session_attachments] == [".txt", ".pdf", ".xlsx"]
        assert prep_check.session_attachments[1]["attachment_id"] == pdf_aid
        assert prep_check.session_attachments[2]["sha256"] == xl_row["sha256"]
    finally:
        vm.close()


def test_group20_workbook_followup_guards_and_excel_inspection_priority(tmp_path: Path) -> None:
    client, vm, cat = _build_temp_app(tmp_path, db_name="group20_wb.db")
    try:
        svc = vm.query_vm.assistant_service
        wb_state_sample = {
            "active_attachment": {"attachment_id": "a1", "file_name": "Mazot.xls", "extension": ".xls"},
            "edit_context": {"active_attachment_id": "a1", "file_name": "Mazot.xls"},
        }
        assert svc._is_workbook_edit_turn("şekil değişmiş", wb_state_sample) is True
        assert svc._is_workbook_edit_turn("rapor sayfasının görünümü biçimi aynı kalsın", wb_state_sample) is True
        assert svc._is_workbook_edit_turn("tekrar dene", wb_state_sample) is True
        assert svc._is_workbook_edit_turn("yeniden dene", wb_state_sample) is True
        assert svc._is_workbook_edit_turn("devam et", wb_state_sample) is True

        # İlgisiz arşiv belgesi tohumla; Excel analizinde ve takip düzenlemesinde asla sahte kaynak olmamalı
        arch_id = _seed_archive_pdf(cat, tmp_path, "ALIBEYKOY_MAZOT.pdf", "Alibeyköy mazot belgesi 999 TL")

        class _Group20Provider(_WorkbookAwareScriptedProvider):
            def __init__(self) -> None:
                super().__init__(use_local=True)
                self.tried_python = False

            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                req = self._extract_section(prompt, "KULLANICI İSTEĞİ:").split("\n\n", 1)[0].lower()
                if "[ARAÇ SONUCU (edit_uploaded_workbook)]" in prompt:
                    tail = prompt.rsplit("[ARAÇ SONUCU (edit_uploaded_workbook)]", 1)[-1]
                    if "28500" in tail or "gelir vergisi" in tail.lower():
                        return "Gelir vergisi 28.500 TL olarak hesaplanmıştır."
                    return "Çalışma kitabı doğrulandı."
                if "HATA: Yüklü çalışma kitabının biçimini" in prompt:
                    return json.dumps({"tool": "edit_uploaded_workbook", "args": {"operation": "export_copy"}}, ensure_ascii=False)
                if "şekil değişmiş" in req or "sekil degismis" in req:
                    if not self.tried_python:
                        self.tried_python = True
                        return json.dumps(
                            {"tool": "run_python", "args": {"code": "print('fake excel')"}},
                            ensure_ascii=False,
                        )
                    return json.dumps({"tool": "edit_uploaded_workbook", "args": {"operation": "export_copy"}}, ensure_ascii=False)
                return json.dumps(
                    {"tool": "edit_uploaded_workbook", "args": {"operation": "inspect", "sheet_name": "Vergi"}},
                    ensure_ascii=False,
                )

        prov = _Group20Provider()
        vm.engine.provider = prov
        _make_auth_headers(vm, client)
        sid = "group20-wb-session"
        xlsx_data = _make_xlsx_bytes([["Kalem", "Tutar"], ["Gelir Vergisi", 28500], ["Damga Vergisi", 350]], sheet_name="Vergi")
        up = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "2025_kazanc.xlsx"},
            content=xlsx_data,
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert up.status_code == 200
        att_id = up.json()["attachment_id"]

        # 1. Tur: Hesaplama sorusunda prompt search_archive öncesi Excel incelemesini zorunlu kılmalı
        r_calc = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "gelir ve damga vergisini nasıl hesapladığını yaz",
                "attachment_ids": [att_id],
                "allow_archive_search": True,
                "allow_web_search": False,
            },
        )
        assert r_calc.status_code == 200
        d_calc = next(e["payload"] for e in _parse_ndjson(r_calc.text) if e["type"] == "done")
        assert d_calc["status"] == "completed"
        assert "search_archive" in prov.prompts[0] and "edit_uploaded_workbook" in prov.prompts[0]
        assert "ekli çalışma kitabını incele" in prov.prompts[0].lower()
        assert any(c.get("source_type") == "attached" and c.get("attachment_id") == att_id for c in d_calc["citations"])

        # prune_supporting_citations başka yüksek puanlı arşiv belgesi varken bile aktif ekli kaynağı silmemeli
        kept = prune_supporting_citations(
            "gelir vergisi nedir",
            "2021 07 Muhtasar belgesine göre tutar 999 TL.",
            [
                {"doc_id": arch_id, "file_name": "ALIBEYKOY_MAZOT.pdf", "source_type": "archive"},
                {"attachment_id": att_id, "file_name": "2025_kazanc.xlsx", "source_type": "attached"},
            ],
            [
                {"doc_id": arch_id, "source_type": "archive", "text": "ALIBEYKOY_MAZOT belgesinde 999 TL yazıyor."},
                {"attachment_id": att_id, "source_type": "attached", "text": "Dosya: 2025_kazanc.xlsx"},
            ],
        )
        assert any(c.get("attachment_id") == att_id for c in kept)

        # 2. Tur (attachments=[]): "şekil değişmiş" takip mesajında run_python reddedilmeli ve arşiv belgesi sızmamalı
        r_follow = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "şekil değişmiş",
                "attachment_ids": [],
                "allow_archive_search": True,
                "allow_web_search": False,
            },
        )
        assert r_follow.status_code == 200
        d_follow = next(e["payload"] for e in _parse_ndjson(r_follow.text) if e["type"] == "done")
        rej = d_follow["coverage"]["execution_plan"]["rejected_tool_calls"]
        assert any(r.get("tool") == "run_python" for r in rej)
        assert d_follow["status"] == "completed"
        assert d_follow["file_exports"][0]["source_attachment_id"] == att_id
        assert not any(c.get("source_type") == "archive" for c in d_follow["citations"])
    finally:
        vm.close()


def test_group34_word_retry_and_unverified_claim_gate(tmp_path: Path) -> None:
    client, vm, _ = _build_temp_app(tmp_path, db_name="group34_word.db")
    try:
        cv_bytes = _make_cv_docx_bytes()
        _make_auth_headers(vm, client)
        sid = "group34-retry-session"
        up = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "CV.docx"},
            content=cv_bytes,
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
        )
        assert up.status_code == 200
        att_id = up.json()["attachment_id"]

        # 1. Tur: Inspect sonrası MALFORMED_FUNCTION_CALL ile partial kalır (chat_edit_contexts henüz yazılmamış olsa bile!)
        class _FailFirstProvider(_WorkbookAwareScriptedProvider):
            def stream_ollama_api(self, prompt: str, **kwargs):
                self.prompts.append(prompt)
                yield {"type": "error", "message": "MALFORMED_FUNCTION_CALL", "finish_reason": "MALFORMED_FUNCTION_CALL"}

            stream_gemini_api = stream_ollama_api

        vm.engine.provider = _FailFirstProvider()
        r1 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "belgemdeki beceriler kismini sil.",
                "attachment_ids": [att_id],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r1.status_code == 200
        d1 = next(e["payload"] for e in _parse_ndjson(r1.text) if e["type"] == "done")
        assert d1["status"] in {"partial", "failed"}
        assert d1["file_exports"] == []

        # 2. Tur ("tekrar dene"): Önce run_python dener (reddedilmeli), sonra çıktı üretmeden sahte "güncellenmiştir/indirebilirsiniz" der -> engellenmeli!
        class _FakeClaimRetryProvider(_WorkbookAwareScriptedProvider):
            def __init__(self) -> None:
                super().__init__(use_local=True)
                self.step = 0

            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                self.step += 1
                if self.step == 1:
                    return json.dumps({"tool": "run_python", "args": {"code": "print('cv')"}}, ensure_ascii=False)
                return (
                    "CV.docx belgesindeki beceriler ve teknik yetkinlikler bölümü başarıyla silinmiş ve "
                    "dosyanız güncellenmiştir. Sistem arayüzünden indirebilirsiniz."
                )

        fake_prov = _FakeClaimRetryProvider()
        vm.engine.provider = fake_prov
        r2_fake = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "tekrar dene",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r2_fake.status_code == 200
        d2_fake = next(e["payload"] for e in _parse_ndjson(r2_fake.text) if e["type"] == "done")
        assert any(r.get("tool") == "run_python" for r in d2_fake["coverage"]["execution_plan"]["rejected_tool_calls"])
        assert d2_fake["file_exports"] == []
        assert d2_fake["status"] == "failed"
        assert d2_fake["coverage"]["verified"] is False
        assert d2_fake["coverage"]["validation_rejected"] is True
        assert "güncellenmiştir" not in d2_fake["answer_text"].lower()
        assert "indirebilirsiniz" not in d2_fake["answer_text"].lower()

        # 3. Tur ("tekrar dene"): Gerçek edit_uploaded_word mutasyonu ile başarılı teslimat
        class _RealWordRetryProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                return json.dumps(
                    {
                        "tool": "edit_uploaded_word",
                        "args": {
                            "operation": "apply_plan",
                            "operations": [{"action": "delete_section", "heading_text": "Beceriler"}],
                        },
                    },
                    ensure_ascii=False,
                )

        vm.engine.provider = _RealWordRetryProvider()
        r3_ok = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "tekrar dene",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r3_ok.status_code == 200
        d3_ok = next(e["payload"] for e in _parse_ndjson(r3_ok.text) if e["type"] == "done")
        assert d3_ok["status"] == "completed", d3_ok
        assert len(d3_ok["file_exports"]) == 1
        assert d3_ok["file_exports"][0]["validation"]["valid"] is True
        assert any(c.get("source_type") == "attached" and c.get("attachment_id") == att_id for c in d3_ok["citations"])

        dl = client.get(d3_ok["file_exports"][0]["download_url"])
        assert dl.status_code == 200
        out_doc = Document(BytesIO(dl.content))
        full_txt = "\n".join(p.text for p in out_doc.paragraphs)
        assert "Python, AutoCAD" not in full_txt
        assert "Halit ERSOY" in full_txt
    finally:
        vm.close()


def test_general_unverified_file_claim_gate_all_formats(tmp_path: Path) -> None:
    assert GeneralAssistantService._claims_file_created("CV.docx belgeniz güncellenmiştir.") is True
    assert GeneralAssistantService._claims_file_created("Raporunuz.xlsx dosyası düzenlendi, indirebilirsiniz.") is True
    assert GeneralAssistantService._claims_file_created("Bölüm silinmiş ve dosyanız hazır.") is True
    assert GeneralAssistantService._claims_file_created("Tablo.xls dosyası değiştirildi.") is True
    assert GeneralAssistantService._claims_file_created("Çıktı.csv hazırlandı.") is True
    assert GeneralAssistantService._claims_file_created("Dosyanız güncellenemedi.") is False

    client, vm, _ = _build_temp_app(tmp_path, db_name="general_gate.db")
    try:
        class _HallucinatedFileProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                return "Raporunuz.xlsx dosyası güncellenmiştir, sistem arayüzünden indirebilirsiniz."

        prov = _HallucinatedFileProvider()
        vm.engine.provider = prov
        _make_auth_headers(vm, client)
        resp = client.post(
            "/api/assistant/stream",
            json={
                "session_id": "gen-gate-1",
                "question": "Aylık özet tablosunu güncelle",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert resp.status_code == 200
        done = next(e["payload"] for e in _parse_ndjson(resp.text) if e["type"] == "done")
        assert len(prov.prompts) >= 2
        assert done["file_exports"] == []
        assert done["status"] in {"failed", "partial"}
        assert done["coverage"]["verified"] is False
        assert done["coverage"]["validation_rejected"] is True
        assert "indirebilirsiniz" not in done["answer_text"].lower()
        assert "güncellenmiştir" not in done["answer_text"].lower()
    finally:
        vm.close()


def test_xlsx_narrow_dimension_metadata_fallback_extracts_all_rows(tmp_path: Path) -> None:
    raw_bytes = _make_xlsx_bytes(
        [
            ["İŞYERİ BİLGİLERİ", "Tutar"],
            ["Gelir Vergisi", 28500],
            ["Damga Vergisi", 350],
            ["Net Ödeme", 120000],
            ["Toplam", 148850],
        ],
        sheet_name="Aylık Gelir Vergisi Raporu",
    )
    patched_path = tmp_path / "narrow_dim.xlsx"
    with ZipFile(BytesIO(raw_bytes), "r") as zin, ZipFile(patched_path, "w", compression=ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                root = etree.fromstring(data)
                ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                dim = root.find("s:dimension", ns)
                if dim is not None:
                    dim.set("ref", "A1:A1")
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
            zout.writestr(item, data)

    res = DocumentStructureService(max_chunk_chars=2400, chunk_overlap_chars=160).extract_structured(patched_path)
    assert res.health_status == FileHealthStatus.HEALTHY
    assert res.excel_schemas and res.excel_schemas[0].row_count >= 5
    assert "28500" in res.full_text
    assert "350" in res.full_text
    assert "148850" in res.full_text
