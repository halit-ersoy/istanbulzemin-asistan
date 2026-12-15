"""Tests for Direct OOXML Word and Excel inspection, non-destructive patching, and agent integration."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.shared import Inches
from lxml import etree
import openpyxl

from services.excel_ooxml_service import edit_xlsx_ooxml, inspect_xlsx_ooxml
from services.output_validator import compute_file_sha256, validate_output_file
from services.word_edit_service import (
    NS,
    analyze_word_structure,
    compare_word_documents,
    edit_word_document_detailed,
    validate_word_ooxml,
)
from services.workbook_edit_service import WorkbookEditService
from tests.test_multi_person_profile_010 import _build_temp_app
from tests.test_workbook_chat_edit import _WorkbookAwareScriptedProvider, _make_auth_headers, _parse_ndjson

# Minimal 1x1 valid PNG bytes
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\x9cc`\x00\x02"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _build_rich_docx(path: Path) -> Path:
    img_path = path.parent / "chart.png"
    img_path.write_bytes(_TINY_PNG)

    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Kurumsal Fizibilite Üstbilgisi"
    doc.add_heading("3.1 İlk Yatırım ve Kur Varsayımı", level=2)
    p_intro = doc.add_paragraph("İlk yatırım mevcut tesiste aşağıdaki tabloda özetlenmiştir.")
    p_img = doc.add_paragraph()
    p_img.add_run().add_picture(str(img_path), width=Inches(1.0))
    doc.add_paragraph("Üç robot gövdesi ilk yatırımın ana kalemini oluşturur.")

    p_ref = doc.add_paragraph()
    p_ref.add_run("Toplam yatırım ")
    r_b = p_ref.add_run("13.234.014 TL")
    r_b.bold = True
    p_ref.add_run(" olarak tablo içinde verilmiştir.")

    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Kalem"
    tbl.cell(0, 1).text = "Tutar"
    tbl.cell(1, 0).text = "Robot"
    tbl.cell(1, 1).text = "100 TL"
    doc.save(path)
    return path


def test_word_ooxml_structure_context_and_non_destructive_patching(tmp_path: Path) -> None:
    src = _build_rich_docx(tmp_path / "fizibilite.docx")
    out = tmp_path / "fizibilite_v2.docx"

    structure = analyze_word_structure(src)
    assert structure["tables_count"] == 1
    assert structure["media_count"] == 1
    assert len(structure["images_with_context"]) == 1

    img_ctx = structure["images_with_context"][0]
    assert img_ctx["images"][0]["part_path"] == "word/media/image1.png"
    before_texts = [x["text"] for x in img_ctx["context_before"]]
    after_texts = [x["text"] for x in img_ctx["context_after"]]
    assert any("İlk Yatırım" in t for t in before_texts)
    assert any("Üç robot gövdesi" in t for t in after_texts)

    img_body_idx = img_ctx["body_index"]
    intro_body_idx = img_ctx["context_before"][-1]["body_index"]
    tbl_body_idx = structure["tables_summary"][0]["body_index"]
    ref_body_idx = next(e["body_index"] for e in structure["elements"] if "Toplam yatırım" in e.get("text", ""))

    # Birden fazla ekleme + metin + tablo + başlık değişikliği aynı planda indeks kayması olmadan uygulanmalı
    report = edit_word_document_detailed(
        src,
        out,
        [
            {
                "action": "insert_caption",
                "body_index": img_body_idx,
                "position": "before",
                "text": "Tablo 1: İlk Yatırım Maliyetleri",
            },
            {
                "action": "insert_caption",
                "body_index": tbl_body_idx,
                "position": "before",
                "text": "Tablo 2: Kalem Dağılımı",
            },
            {
                "action": "replace_text",
                "body_index": intro_body_idx,
                "old_text": "aşağıdaki tabloda",
                "new_text": "Tablo 1'de",
            },
            {
                "action": "replace_text",
                "body_index": ref_body_idx,
                "old_text": "tablo içinde",
                "new_text": "Tablo 2'de",
            },
            {
                "action": "update_table_cell",
                "table_index": 0,
                "row": 1,
                "col": 1,
                "new_text": "250 USD",
            },
            {
                "action": "insert_paragraph",
                "body_index": tbl_body_idx,
                "position": "after",
                "text": "Not: Tüm görseller korunmuştur.",
                "italic": True,
            },
        ],
    )

    assert report["valid"] is True
    assert report["media_preserved"] is True
    assert report["media_count"] == 1
    assert report["tables_count"] == 1

    cmp_res = compare_word_documents(src, out)
    assert cmp_res["media_preserved"] is True
    assert cmp_res["source_tables"] == cmp_res["target_tables"] == 1

    # XML keepNext ve boyut (11pt = 22) kontrolü
    with ZipFile(out) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
        body = root.find("w:body", NS)
        texts = ["".join(t.text or "" for t in el.findall(".//w:t", NS)) for el in body]
        cap1_idx = texts.index("Tablo 1: İlk Yatırım Maliyetleri")
        assert body[cap1_idx].find("w:pPr/w:keepNext", NS) is not None
        sz = body[cap1_idx].find(".//w:rPr/w:sz", NS)
        assert sz is not None and sz.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val") == "22"
        # Hemen sonraki öğe gömülü görsel paragrafı olmalı (indeks kayması yok)
        assert body[cap1_idx + 1].find(".//a:blip", NS) is not None
        cap2_idx = texts.index("Tablo 2: Kalem Dağılımı")
        assert etree.QName(body[cap2_idx + 1]).localname == "tbl"

    doc_out = Document(out)
    assert doc_out.tables[0].cell(1, 1).text == "250 USD"
    assert doc_out.sections[0].header.paragraphs[0].text == "Kurumsal Fizibilite Üstbilgisi"


def test_word_chat_apply_plan_and_compare_e2e(tmp_path: Path) -> None:
    class RichWordProvider(_WorkbookAwareScriptedProvider):
        def _next_reply(self, prompt: str) -> str:
            if "[ARAÇ SONUCU (edit_uploaded_word)]" in prompt:
                last = prompt.rsplit("[ARAÇ SONUCU (edit_uploaded_word)]", 1)[-1].strip()
                if "document_structure" in last:
                    first_line = last.splitlines()[0].strip()
                    payload = json.loads(first_line)
                    struct = payload["document_structure"]
                    tbl_idx = struct["tables_summary"][0]["body_index"]
                    img_idx = struct["images_with_context"][0]["body_index"]
                    return json.dumps(
                        {
                            "tool": "edit_uploaded_word",
                            "args": {
                                "operation": "apply_plan",
                                "operations": [
                                    {"action": "insert_caption", "body_index": img_idx, "position": "before", "text": "Şekil 1: Yatırım Özeti"},
                                    {"action": "insert_caption", "body_index": tbl_idx, "position": "before", "text": "Tablo 1: Maliyetler"},
                                    {"action": "update_table_cell", "table_index": 0, "row": 1, "col": 1, "new_text": "999 TL"},
                                ],
                            },
                        },
                        ensure_ascii=False,
                    )
                return "Belge OOXML üzerinden başarıyla düzenlendi ve doğrulandı.\n" + last
            return json.dumps({"tool": "edit_uploaded_word", "args": {"operation": "inspect", "query": ""}}, ensure_ascii=False)

    src = _build_rich_docx(tmp_path / "Rapor.docx")
    orig_bytes = src.read_bytes()

    client, vm, catalog = _build_temp_app(tmp_path)
    try:
        vm.engine.provider = RichWordProvider()
        _make_auth_headers(vm, client)
        sid = "rich-word-ooxml"
        up = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "Rapor.docx"},
            content=orig_bytes,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert up.status_code == 200
        aid = up.json()["attachment_id"]

        resp = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "Görsellere ve tablolara başlık ve numara ekle, tablo tutarını güncelle, görselleri koru",
                "attachment_ids": [aid],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert resp.status_code == 200
        evs = _parse_ndjson(resp.text)
        tool_results = [ev for ev in evs if ev.get("type") == "tool_result" and ev.get("tool") == "edit_uploaded_word"]
        assert len(tool_results) == 2
        assert tool_results[0]["summary"] == "Word belgesinin yapısı incelendi"
        assert "Word belgesi düzenlendi ve doğrulandı" in tool_results[1]["summary"]
        assert not any("Araç tamamlandı: edit_uploaded_word" in (tr.get("summary") or "") for tr in tool_results)
        done = next(ev["payload"] for ev in evs if ev.get("type") == "done")
        assert done["status"] == "completed", done
        act_texts = [a.get("text") or "" for a in (done.get("coverage") or {}).get("activity_log") or []]
        assert "Word belgesinin yapısı incelendi" in act_texts
        assert any("Word belgesi düzenlendi ve doğrulandı" in t for t in act_texts)
        exported = done["file_exports"][0]
        assert exported["validation"]["media_preserved"] is True
        assert exported["validation"]["media_count"] == 1

        dl = client.get(exported["download_url"])
        assert dl.status_code == 200
        doc = Document(BytesIO(dl.content))
        assert doc.tables[0].cell(1, 1).text == "999 TL"
        assert any("Tablo 1: Maliyetler" in p.text for p in doc.paragraphs)
        assert any("Şekil 1: Yatırım Özeti" in p.text for p in doc.paragraphs)
        # Orijinal kaynak korunmuş olmalı
        stored = catalog.list_session_chat_attachments(sid)[0]
        assert Path(stored["stored_path"]).read_bytes() == orig_bytes
    finally:
        vm.close()


def test_excel_ooxml_preserves_drawings_media_styles_and_shifts_formulas(tmp_path: Path) -> None:
    src = tmp_path / "maliyet.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rapor"
    ws.column_dimensions["J"].width = 18.0
    ws["H5"] = 4
    ws["I5"] = 125.5
    ws["J5"] = "=+H5*I5"
    ws["J5"].number_format = "#,##0.00"
    ws["H6"] = 2
    ws["I6"] = 300
    ws["H7"] = 5
    ws["I7"] = 50
    ws["J10"] = "=SUM(J5:J9)"
    ws2 = wb.create_sheet("Notlar")
    ws2["A1"] = "Dokunulmayacak sekme"
    wb.save(src)
    wb.close()

    # Pakete çizim + medya dosyası enjekte et (openpyxl yerine doğrudan OOXML koruması testi)
    enriched = tmp_path / "maliyet_medyali.xlsx"
    with ZipFile(src, "r") as zin, ZipFile(enriched, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/media/image1.png", _TINY_PNG)
        zout.writestr(
            "xl/drawings/drawing1.xml",
            b'<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"><xdr:twoCellAnchor/></xdr:wsDr>',
        )

    service = WorkbookEditService()
    assert service.check_editor_availability(".xlsx") == {"available": True, "engine": "ooxml_direct"}

    insp = service.inspect_workbook(enriched, focus_sheet="Rapor", scan_start_row=1, scan_end_row=12)
    assert insp["snapshot"]["engine"] == "ooxml_direct"
    assert insp["snapshot"]["sheet_count"] == 2
    assert insp["snapshot"]["media_count"] == 1

    work_dir = tmp_path / "work"
    res = service.apply_and_verify_edit(
        source_path=enriched,
        expected_sha256=compute_file_sha256(enriched),
        operations=[
            {
                "sheet_name": "Rapor",
                "operation": "extend_formulas",
                "source_cell": "J5",
                "target_cells": ["J6", "J7"],
                "allow_overwrite": False,
            }
        ],
        work_dir=work_dir,
        focus_sheet="Rapor",
        sentinel_cells=["J10"],
    )
    assert res["valid"] is True, res
    out_path = Path(res["work_copy_path"])
    verified_snap = service.inspect_workbook(
        out_path,
        focus_sheet="Rapor",
        scan_start_row=1,
        scan_end_row=12,
        sentinel_cells=["J6", "J7", "J10"],
    )["snapshot"]
    assert verified_snap["focus_sheet"]["sentinels"]["J6"]["formula"] == "=+H6*I6"
    assert verified_snap["focus_sheet"]["sentinels"]["J7"]["formula"] == "=+H7*I7"
    assert verified_snap["focus_sheet"]["sentinels"]["J10"]["formula"] == "=SUM(J5:J9)"

    # Medya, çizim ve dokunulmayan sekme bayt-düzeyinde korunmuş olmalı
    with ZipFile(enriched) as z_orig, ZipFile(out_path) as z_out:
        assert z_out.read("xl/media/image1.png") == _TINY_PNG
        assert z_out.read("xl/drawings/drawing1.xml") == z_orig.read("xl/drawings/drawing1.xml")
        assert z_out.read("xl/worksheets/sheet2.xml") == z_orig.read("xl/worksheets/sheet2.xml")
        wb_xml = etree.fromstring(z_out.read("xl/workbook.xml"))
        calc_pr = wb_xml.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}calcPr")
        assert calc_pr is not None and calc_pr.get("fullCalcOnLoad") == "1"


def test_output_validator_checks_docx_ooxml_xml_and_media(tmp_path: Path) -> None:
    good = _build_rich_docx(tmp_path / "good.docx")
    v_good = validate_output_file(good, expected_type="docx")
    assert v_good["valid"] is True
    assert v_good["details"]["media_count"] == 1

    bad = tmp_path / "bad_xml.docx"
    with ZipFile(good, "r") as zin, ZipFile(bad, "w") as zout:
        for item in zin.infolist():
            data = b"<broken-xml" if item.filename == "word/document.xml" else zin.read(item.filename)
            zout.writestr(item, data)
    v_bad = validate_output_file(bad, expected_type="docx")
    assert v_bad["valid"] is False
    assert any("OOXML" in err or "açılamadı" in err for err in v_bad["errors"])


def _build_cv_with_sdt_and_table(path: Path) -> Path:
    base = path.with_suffix(".base.docx")
    doc = Document()
    doc.add_heading("Halit ERSOY", level=1)
    doc.add_paragraph("İletişim: İstanbul/Türkiye")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Deneyim"
    tbl.cell(0, 1).text = "Mühendis (2020-2026)"
    tbl.cell(1, 0).text = "Eğitim"
    tbl.cell(1, 1).text = "İnşaat Mühendisliği"
    doc.save(base)

    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    w = f"{{{W}}}"
    sdt = etree.Element(f"{w}sdt")
    sdt_pr = etree.SubElement(sdt, f"{w}sdtPr")
    alias = etree.SubElement(sdt_pr, f"{w}alias")
    alias.set(f"{w}val", "Beceriler")
    sdt_content = etree.SubElement(sdt, f"{w}sdtContent")
    for line in ("Beceriler", "Python, OOXML, Geoteknik"):
        p = etree.SubElement(sdt_content, f"{w}p")
        r = etree.SubElement(p, f"{w}r")
        t = etree.SubElement(r, f"{w}t")
        t.text = line

    with ZipFile(base, "r") as zin, ZipFile(path, "w") as zout:
        root = etree.fromstring(zin.read("word/document.xml"))
        body = root.find(f"{w}body")
        sect_pr = body.find(f"{w}sectPr")
        sect_pr.addprevious(sdt)
        for item in zin.infolist():
            data = (
                etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
                if item.filename == "word/document.xml"
                else zin.read(item.filename)
            )
            zout.writestr(item, data)
    return path


def test_word_sdt_inspection_delete_section_and_cv_chat_e2e(tmp_path: Path) -> None:
    cv_path = _build_cv_with_sdt_and_table(tmp_path / "CV.docx")
    struct = analyze_word_structure(cv_path)
    assert struct["sdt_count"] == 1
    assert struct["sdt_summary"][0]["alias"] == "Beceriler"
    assert "Python, OOXML" in struct["sdt_summary"][0]["text"]

    # Doğrudan delete_section + delete_table_row testi
    out_direct = tmp_path / "CV_silindi.docx"
    rep = edit_word_document_detailed(
        cv_path,
        out_direct,
        [
            {"action": "delete_section", "heading_text": "Beceriler"},
            {"action": "delete_table_row", "table_index": 0, "row": 1},
        ],
    )
    assert rep["valid"] is True
    doc_direct = Document(out_direct)
    assert len(doc_direct.tables[0].rows) == 1
    with ZipFile(out_direct) as zf:
        txt = "".join(t.text or "" for t in etree.fromstring(zf.read("word/document.xml")).findall(".//w:t", NS))
        assert "Beceriler" not in txt
        assert "Python, OOXML" not in txt
        assert "Halit ERSOY" in txt

    # Uçtan uca sohbet akışı: "bu belgemdeki beceriler kismini sil"
    class CvDeleteProvider(_WorkbookAwareScriptedProvider):
        def _next_reply(self, prompt: str) -> str:
            if "[ARAÇ SONUCU (edit_uploaded_word)]" in prompt:
                last = prompt.rsplit("[ARAÇ SONUCU (edit_uploaded_word)]", 1)[-1].strip()
                if "document_structure" in last:
                    payload = json.loads(last.splitlines()[0].strip())
                    sdt_idx = payload["document_structure"]["sdt_summary"][0]["sdt_index"]
                    return json.dumps(
                        {"tool": "edit_uploaded_word", "args": {"operation": "delete_element", "sdt_index": sdt_idx}},
                        ensure_ascii=False,
                    )
                return "Beceriler bölümü SDT bloğundan temizlendi ve belge doğrulandı.\n" + last
            return json.dumps({"tool": "edit_uploaded_word", "args": {"operation": "inspect", "query": "Beceriler"}}, ensure_ascii=False)

    client, vm, _ = _build_temp_app(tmp_path)
    try:
        vm.engine.provider = CvDeleteProvider()
        _make_auth_headers(vm, client)
        sid = "cv-sdt-delete"
        up = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "CV.docx"},
            content=cv_path.read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert up.status_code == 200
        aid = up.json()["attachment_id"]

        resp = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "bu belgemdeki beceriler kismini sil",
                "attachment_ids": [aid],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert resp.status_code == 200
        evs = _parse_ndjson(resp.text)
        tool_results = [ev for ev in evs if ev.get("type") == "tool_result" and ev.get("tool") == "edit_uploaded_word"]
        assert len(tool_results) == 2
        assert tool_results[0]["summary"] == "Word belgesinin yapısı incelendi"
        assert "Word belgesi düzenlendi ve doğrulandı" in tool_results[1]["summary"]
        assert not any("Araç tamamlandı: edit_uploaded_word" in (tr.get("summary") or "") for tr in tool_results)
        done = next(ev["payload"] for ev in evs if ev.get("type") == "done")
        assert done["status"] == "completed", done
        act_texts = [a.get("text") or "" for a in (done.get("coverage") or {}).get("activity_log") or []]
        assert "Word belgesinin yapısı incelendi" in act_texts
        assert any("Word belgesi düzenlendi ve doğrulandı" in t for t in act_texts)
        dl = client.get(done["file_exports"][0]["download_url"])
        assert dl.status_code == 200
        with ZipFile(BytesIO(dl.content)) as zf:
            all_txt = "".join(t.text or "" for t in etree.fromstring(zf.read("word/document.xml")).findall(".//w:t", NS))
            assert "Beceriler" not in all_txt
            assert "Halit ERSOY" in all_txt
    finally:
        vm.close()


def test_gemini_malformed_function_call_retries_and_recovers(monkeypatch) -> None:
    from models.provider_model import ProviderModel
    from models.schemas import SecurityPolicy

    provider = ProviderModel(SecurityPolicy(allowed_roots=[]), gemini_api_key="test-key", gemini_model="gemini-3.8-flash")
    calls: list[dict] = []

    class FakeStream:
        def __init__(self, lines: list[str]) -> None:
            self.status_code = 200
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self):
            return iter(self._lines)

    def fake_stream(method, url, json=None, **kwargs):
        calls.append(json)
        if len(calls) == 1:
            return FakeStream([
                'data: {"candidates":[{"content":{"parts":[]},"finishReason":"MALFORMED_FUNCTION_CALL"}]}',
            ])
        return FakeStream([
            'data: {"candidates":[{"content":{"parts":[{"text":"{\\"tool\\":\\"edit_uploaded_word\\",\\"args\\":{\\"operation\\":\\"inspect\\"}}"}]},"finishReason":"STOP"}]}',
        ])

    monkeypatch.setattr("models.provider_model.httpx.stream", fake_stream)
    events = list(provider.stream_gemini_api("Belgeyi incele"))
    assert len(calls) == 2
    assert "functionCall" in calls[1]["contents"][0]["parts"][0]["text"]
    tokens = "".join(ev["delta"] for ev in events if ev.get("type") == "token")
    assert '"edit_uploaded_word"' in tokens
    assert not any(ev.get("type") == "error" for ev in events)


def _build_large_report_with_toc_docx(path: Path) -> Path:
    img_path = path.parent / "report_fig.png"
    img_path.write_bytes(_TINY_PNG)
    W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    w = lambda t: f"{{{W_NS}}}{t}"

    doc = Document()
    doc.add_paragraph("Rapor Kapağı")
    # İçindekiler SDT (Table of Contents) eski/eksik girdilerle eklenecek yer tutucu
    doc.add_paragraph("TOC_PLACEHOLDER")

    chapters = [
        ("1. GİRİŞ VE AMAÇ", "1.1 Çalışma Kapsamı"),
        ("2. MEVCUT DEPO ANALİZİ", "2.1 Süreç ve Sipariş Profili"),
        ("3. SİSTEM TASARIMI", "3.1 İlk Yatırım ve Kur Varsayımı"),
        ("7. DEĞERLENDİRME", "10.1 Yatırım Kararı"),  # Hatalı başlık numarası: 10.1 -> 7.1 yapılmalı
    ]
    for h1_txt, h2_txt in chapters:
        doc.add_heading(h1_txt, level=1)
        for p_i in range(20):
            doc.add_paragraph(f"{h1_txt} detay paragraf {p_i + 1}: operasyonel veri açıklaması ve kapasite notları.")
        doc.add_heading(h2_txt, level=2)
        p_img = doc.add_paragraph()
        p_img.add_run().add_picture(str(img_path), width=Inches(0.5))
        for p_i in range(18):
            doc.add_paragraph(f"{h2_txt} analiz satırı {p_i + 1}: metin uzunluğu artırılarak inspect sınırı test edilir.")
    doc.save(path)

    # TOC_PLACEHOLDER paragrafını standart Word TOC <w:sdt> bloğuyla değiştir
    with ZipFile(path, "r") as zin:
        files = {n: zin.read(n) for n in zin.namelist()}
    root = etree.fromstring(files["word/document.xml"])
    body = root.find("w:body", NS)
    assert body is not None
    placeholder = next(
        p for p in body.findall("w:p", NS)
        if "TOC_PLACEHOLDER" in "".join(t.text or "" for t in p.findall(".//w:t", NS))
    )
    sdt = etree.Element(w("sdt"))
    sdt_pr = etree.SubElement(sdt, w("sdtPr"))
    dp = etree.SubElement(sdt_pr, w("docPartObj"))
    gal = etree.SubElement(dp, w("docPartGallery"))
    gal.set(w("val"), "Table of Contents")
    etree.SubElement(dp, w("docPartUnique"))
    sdt_c = etree.SubElement(sdt, w("sdtContent"))
    p_hdr = etree.SubElement(sdt_c, w("p"))
    r_hdr = etree.SubElement(p_hdr, w("r"))
    t_hdr = etree.SubElement(r_hdr, w("t"))
    t_hdr.text = "İÇİNDEKİLER"
    p_old = etree.SubElement(sdt_c, w("p"))
    r_old = etree.SubElement(p_old, w("r"))
    t_old = etree.SubElement(r_old, w("t"))
    t_old.text = "Eski Örnek Başlık ... 1"
    placeholder.addprevious(sdt)
    body.remove(placeholder)
    files["word/document.xml"] = etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
    with ZipFile(path, "w", files_compression := 8) as zout:  # ZIP_DEFLATED=8
        for n, data in files.items():
            zout.writestr(n, data)
    return path


def test_word_ooxml_large_report_paginated_inspect_heading_fix_and_rebuild_toc(tmp_path: Path) -> None:
    from services.general_assistant_service import GeneralAssistantService

    src = _build_large_report_with_toc_docx(tmp_path / "fizibilite_buyuk.docx")
    out = tmp_path / "fizibilite_buyuk_v2.docx"

    # 1) Paginated structure inspection sees ALL headings + TOC SDT in 1st call
    st0 = analyze_word_structure(src, offset=0, limit=40)
    assert st0["paragraphs_count"] > 150
    assert st0["has_more"] is True
    assert st0["next_offset"] == 40
    assert len(st0["elements"]) == 40
    assert st0["toc_summary"]["has_toc_sdt"] is True
    outline_texts = [h["text"] for h in st0["headings_outline"]]
    assert "1. GİRİŞ VE AMAÇ" in outline_texts
    assert "10.1 Yatırım Kararı" in outline_texts

    st_headings = analyze_word_structure(src, view="headings")
    assert st_headings["elements"] == []
    assert any(h["text"] == "10.1 Yatırım Kararı" for h in st_headings["headings_outline"])

    st1 = analyze_word_structure(src, offset=40, limit=40)
    assert st1["offset"] == 40
    assert st1["elements"][0]["body_index"] > st0["elements"][-1]["body_index"]

    # 2) Even on huge documents, GeneralAssistantService inspect returns valid compact JSON (never chopped mid-JSON)
    gas = object.__new__(GeneralAssistantService)
    gas.engine = None
    raw_json_str, made = gas._run_word_edit(
        {"operation": "inspect", "query": "", "limit": 80},
        {"candidates": [{"attachment_id": "att1", "file_name": src.name, "stored_path": str(src), "sha256": compute_file_sha256(src), "extension": ".docx"}], "active_id": "att1", "context": {}},
        session_id="",
        active_task_id="",
        created_outputs=[],
        tool_meta={},
    )
    assert made is False
    assert len(raw_json_str) <= 22000
    parsed = json.loads(raw_json_str)
    assert parsed["document_structure"]["toc_summary"]["has_toc_sdt"] is True
    assert len(parsed["document_structure"]["headings_outline"]) >= 8

    # 3) Fix 10.1 -> 7.1 and rebuild_toc inside the existing TOC SDT + enable updateFields
    wrong_h = next(h for h in st0["headings_outline"] if h["text"] == "10.1 Yatırım Kararı")
    report = edit_word_document_detailed(
        src,
        out,
        [
            {"action": "update_heading", "body_index": wrong_h["body_index"], "new_text": "7.1 Yatırım Kararı"},
            {"action": "rebuild_toc", "max_level": 3},
        ],
    )
    assert report["valid"] is True
    assert report["media_preserved"] is True
    assert report["media_count"] == 1
    with ZipFile(out) as zf:
        doc_root = etree.fromstring(zf.read("word/document.xml"))
        toc_sdt = next(s for s in doc_root.findall(".//w:sdt", NS))
        toc_txt = "".join(t.text or "" for t in toc_sdt.findall(".//w:t", NS))
        assert "Eski Örnek Başlık" not in toc_txt
        assert "7.1 Yatırım Kararı" in toc_txt
        assert "10.1 Yatırım Kararı" not in toc_txt
        assert any("TOC" in (it.text or "") for it in toc_sdt.findall(".//w:instrText", NS))
        settings_root = etree.fromstring(zf.read("word/settings.xml"))
        uf = settings_root.find("w:updateFields", NS)
        assert uf is not None and uf.get(f"{{{NS['w']}}}val") == "true"


def test_word_ooxml_rebuild_toc_inserts_into_doc_without_existing_toc(tmp_path: Path) -> None:
    src = tmp_path / "no_toc.docx"
    out = tmp_path / "with_toc.docx"
    doc = Document()
    doc.add_heading("1. Giriş", level=1)
    doc.add_paragraph("İlk bölüm içeriği.")
    doc.add_heading("1.1 Amaç", level=2)
    doc.add_paragraph("Alt bölüm içeriği.")
    doc.add_heading("2. Sonuç", level=1)
    doc.save(src)

    report = edit_word_document_detailed(
        src,
        out,
        [{"action": "rebuild_toc", "title": "İÇİNDEKİLER", "max_level": 2, "page_break_after": True}],
    )
    assert report["valid"] is True
    d_out = Document(out)
    para_texts = [p.text for p in d_out.paragraphs if p.text.strip()]
    assert para_texts[0] == "İÇİNDEKİLER"
    assert "1. Giriş" in para_texts[1:5]
    assert "1.1 Amaç" in para_texts[1:5]
    assert "2. Sonuç" in para_texts[1:5]


def test_word_followup_icinekiler_forces_tool_and_never_hallucinates_stale_link(tmp_path: Path) -> None:
    src = tmp_path / "Fizibilite.docx"
    doc = Document()
    doc.add_heading("1. Yönetici Özeti", level=1)
    doc.add_paragraph("Özet metni.")
    doc.add_heading("2. Sonuç", level=1)
    doc.add_paragraph("Sonuç metni.")
    doc.save(src)

    class TocFollowupProvider(_WorkbookAwareScriptedProvider):
        def __init__(self) -> None:
            self.turn_calls = 0

        def _next_reply(self, prompt: str) -> str:
            self.turn_calls += 1
            if "tamam.simdi bana icinekiler bolumunu yap" in prompt and "[ARAÇ SONUCU (edit_uploaded_word)]" not in prompt.split("Kullanıcı Sorusu:")[-1]:
                # İlk denemede araç çağırmadan eski linki halüsine etmeyi dener; sistem nudge ile edit_uploaded_word'e zorlamalı!
                if "Henüz `edit_uploaded_word` ile doğrulanmış bir düzenleme uygulamadın" not in prompt:
                    return "İçindekiler kısmı başarıyla eklendi: [Fizibilite_duzenlenmis.docx](/api/export/file/Fizibilite_duzenlenmis_stale123.docx)"
                return json.dumps(
                    {"tool": "edit_uploaded_word", "args": {"operation": "apply_plan", "operations": [{"action": "rebuild_toc", "title": "İÇİNDEKİLER", "max_level": 2}]}},
                    ensure_ascii=False,
                )
            if "[ARAÇ SONUCU (edit_uploaded_word)]" in prompt:
                last = prompt.rsplit("[ARAÇ SONUCU (edit_uploaded_word)]", 1)[-1].strip()
                if "document_structure" in last:
                    return json.dumps(
                        {"tool": "edit_uploaded_word", "args": {"operation": "apply_plan", "operations": [{"action": "replace_text", "body_index": 0, "old_text": "1. Yönetici Özeti", "new_text": "1. YÖNETİCİ ÖZETİ"}]}},
                        ensure_ascii=False,
                    )
                return "İstenen Word düzenlemesi uygulandı ve doğrulandı.\n" + last
            return json.dumps({"tool": "edit_uploaded_word", "args": {"operation": "inspect", "view": "headings"}}, ensure_ascii=False)

    client, vm, _ = _build_temp_app(tmp_path)
    try:
        vm.engine.provider = TocFollowupProvider()
        _make_auth_headers(vm, client)
        sid = "word-toc-followup"

        up = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "Fizibilite.docx"},
            content=src.read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert up.status_code == 200
        aid = up.json()["attachment_id"]

        r1 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "bu dosyadaki baslik numaralandirmasini duzenle",
                "attachment_ids": [aid],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r1.status_code == 200
        done1 = next(ev["payload"] for ev in _parse_ndjson(r1.text) if ev.get("type") == "done")
        assert done1["status"] == "completed", done1
        export1_url = done1["file_exports"][0]["download_url"]

        r2 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "tamam.simdi bana icinekiler bolumunu yap",
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r2.status_code == 200
        evs2 = _parse_ndjson(r2.text)
        done2 = next(ev["payload"] for ev in evs2 if ev.get("type") == "done")
        assert done2["status"] == "completed", done2
        assert "stale123" not in done2.get("answer", "")
        assert done2["file_exports"][0]["download_url"] != export1_url
        dl = client.get(done2["file_exports"][0]["download_url"])
        assert dl.status_code == 200
        d_final = Document(BytesIO(dl.content))
        texts = [p.text for p in d_final.paragraphs if p.text.strip()]
        assert "İÇİNDEKİLER" in texts
        assert any("YÖNETİCİ ÖZETİ" in t for t in texts)
    finally:
        vm.close()


def test_word_ooxml_renumber_headings_clears_numpr_preserves_bookmarks_and_builds_toc(tmp_path: Path) -> None:
    from services.general_assistant_service import GeneralAssistantService

    src = tmp_path / "bozuk_basliklar.docx"

    doc = Document()
    p0 = doc.add_paragraph("BÖLÜM 4: YÖNETİCİ ÖZETİ")
    p0.runs[0].bold = True
    doc.add_paragraph("Özet metni.")
    p1 = doc.add_paragraph("9.3 2025 Yılı Hedefleri")
    p1.runs[0].bold = True
    doc.add_paragraph("Hedef metni.")
    p2 = doc.add_paragraph("9.8.1 Robot Yatırımı")
    p2.runs[0].bold = True
    doc.add_paragraph("Yatırım metni.")
    p3 = doc.add_paragraph("SONUÇ VE ÖNERİLER")
    p3.runs[0].bold = True
    p4 = doc.add_paragraph("KAYNAKÇA")
    p4.runs[0].bold = True
    doc.save(src)

    # Manuel Word liste numarası (<w:numPr>) ve _Toc yer imi ekleyerek gerçek bozuk belgeyi simüle et
    w_ns = NS["w"]
    with ZipFile(src) as zin:
        files = {n: zin.read(n) for n in zin.namelist()}
    root = etree.fromstring(files["word/document.xml"])
    body = root.find("w:body", NS)
    paras = body.findall("w:p", NS)
    for target_p in (paras[0], paras[2]):
        p_pr = etree.Element(f"{{{w_ns}}}pPr")
        num_pr = etree.SubElement(p_pr, f"{{{w_ns}}}numPr")
        etree.SubElement(num_pr, f"{{{w_ns}}}ilvl").set(f"{{{w_ns}}}val", "0")
        etree.SubElement(num_pr, f"{{{w_ns}}}numId").set(f"{{{w_ns}}}val", "5")
        target_p.insert(0, p_pr)
    bm_start = etree.Element(f"{{{w_ns}}}bookmarkStart")
    bm_start.set(f"{{{w_ns}}}id", "11")
    bm_start.set(f"{{{w_ns}}}name", "_Toc999111")
    bm_end = etree.Element(f"{{{w_ns}}}bookmarkEnd")
    bm_end.set(f"{{{w_ns}}}id", "11")
    paras[0].insert(1, bm_start)
    paras[0].append(bm_end)
    files["word/document.xml"] = etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
    with ZipFile(src, "w", 8) as zout:
        for n, data in files.items():
            zout.writestr(n, data)

    gas = object.__new__(GeneralAssistantService)
    gas.engine = None

    class _DummyExportDir:
        export_dir = tmp_path / "exports"

    gas.python_executor = _DummyExportDir()
    msg, made = gas._run_word_edit(
        {
            "operation": "apply_plan",
            "operations": [
                {
                    "action": "renumber_headings",
                    "headings": [
                        {"body_index": 0, "level": 1},
                        {"body_index": 2, "level": 2},
                        {"body_index": 4, "level": 3},
                        {"body_index": 6, "level": 1},
                        {"body_index": 7, "level": 1, "numbered": False},
                    ],
                },
                {"action": "rebuild_toc", "title": "İÇİNDEKİLER", "max_level": 3, "page_break_after": True},
            ],
        },
        {
            "candidates": [
                {
                    "attachment_id": "att_renum",
                    "file_name": src.name,
                    "stored_path": str(src),
                    "sha256": compute_file_sha256(src),
                    "extension": ".docx",
                }
            ],
            "active_id": "att_renum",
            "context": {},
        },
        session_id="",
        active_task_id="",
        created_outputs=[],
        tool_meta={},
    )
    assert made is True, msg
    assert "### Yapılan Düzenlemeler" in msg
    assert "Başlık numaralandırma ve stiller:" in msg
    assert "1. YÖNETİCİ ÖZETİ" in msg
    assert "İçindekiler (`İÇİNDEKİLER`):" in msg
    assert "### Doğrulama ve Korunan Öğeler" in msg
    assert "F9" in msg
    exported_file = next((tmp_path / "exports").glob("*.docx"))

    d_out = Document(exported_file)
    all_texts = [p.text for p in d_out.paragraphs if p.text.strip()]
    assert "1. YÖNETİCİ ÖZETİ" in all_texts
    assert "1.1 2025 Yılı Hedefleri" in all_texts  # 2025 korunmalı!
    assert "1.1.1 Robot Yatırımı" in all_texts
    assert "2. SONUÇ VE ÖNERİLER" in all_texts
    assert "KAYNAKÇA" in all_texts
    assert not any(t.startswith("3. KAYNAKÇA") for t in all_texts)

    # İçindekiler tüm yeni numaralı başlıkları ve KAYNAKÇA'yı içermeli
    toc_idx = all_texts.index("İÇİNDEKİLER")
    toc_slice = all_texts[toc_idx : toc_idx + 7]
    assert "1. YÖNETİCİ ÖZETİ" in toc_slice
    assert "1.1 2025 Yılı Hedefleri" in toc_slice
    assert "1.1.1 Robot Yatırımı" in toc_slice
    assert "2. SONUÇ VE ÖNERİLER" in toc_slice
    assert "KAYNAKÇA" in toc_slice

    # OOXML kontrolleri: numPr temizlenmiş, pStyle/outlineLvl/keepNext ve bookmarkStart korunmuş olmalı
    with ZipFile(exported_file) as zout:
        out_root = etree.fromstring(zout.read("word/document.xml"))
        out_body = out_root.find("w:body", NS)
        h1_p = [p for p in out_body.findall("w:p", NS) if "".join(t.text or "" for t in p.findall(".//w:t", NS)) == "1. YÖNETİCİ ÖZETİ"][-1]
        assert h1_p.find("w:pPr/w:numPr", NS) is None
        assert h1_p.find("w:pPr/w:pStyle", NS).get(f"{{{w_ns}}}val") == "Heading1"
        assert h1_p.find("w:pPr/w:outlineLvl", NS).get(f"{{{w_ns}}}val") == "0"
        assert h1_p.find("w:pPr/w:keepNext", NS) is not None
        assert h1_p.find("w:bookmarkStart", NS) is not None
        assert h1_p.find("w:bookmarkEnd", NS) is not None

        h2_p = [p for p in out_body.findall("w:p", NS) if "".join(t.text or "" for t in p.findall(".//w:t", NS)) == "1.1 2025 Yılı Hedefleri"][-1]
        assert h2_p.find("w:pPr/w:numPr", NS) is None
        assert h2_p.find("w:pPr/w:pStyle", NS).get(f"{{{w_ns}}}val") == "Heading2"
        assert h2_p.find("w:pPr/w:outlineLvl", NS).get(f"{{{w_ns}}}val") == "1"


def test_word_ooxml_resolves_localized_heading_styles_and_suppresses_style_numbering(tmp_path: Path) -> None:
    src = tmp_path / "turkish_styles.docx"
    out = tmp_path / "turkish_styles_out.docx"

    doc = Document()
    doc.add_paragraph("Giriş")
    doc.add_paragraph("Kapsam")
    doc.save(src)

    # styles.xml içindeki Heading1/Heading2 tanımlarını Türkçe Word styleId'lerine ("Balk1", "Balk2") çevir
    # ve Balk1 stiline style-level <w:numPr> ekle
    w_ns = NS["w"]
    with ZipFile(src) as zin:
        files = {n: zin.read(n) for n in zin.namelist()}
    styles_root = etree.fromstring(files["word/styles.xml"])
    for st in styles_root.findall("w:style", NS):
        sid = st.get(f"{{{w_ns}}}styleId")
        if sid == "Heading1":
            st.set(f"{{{w_ns}}}styleId", "Balk1")
            name_el = st.find("w:name", NS)
            if name_el is not None:
                name_el.set(f"{{{w_ns}}}val", "Başlık 1")
            p_pr = st.find("w:pPr", NS)
            if p_pr is None:
                p_pr = etree.SubElement(st, f"{{{w_ns}}}pPr")
            num_pr = etree.SubElement(p_pr, f"{{{w_ns}}}numPr")
            etree.SubElement(num_pr, f"{{{w_ns}}}numId").set(f"{{{w_ns}}}val", "7")
        elif sid == "Heading2":
            st.set(f"{{{w_ns}}}styleId", "Balk2")
            name_el = st.find("w:name", NS)
            if name_el is not None:
                name_el.set(f"{{{w_ns}}}val", "Başlık 2")
    files["word/styles.xml"] = etree.tostring(styles_root, encoding="UTF-8", xml_declaration=True, standalone=True)
    with ZipFile(src, "w", 8) as zout:
        for n, data in files.items():
            zout.writestr(n, data)

    report = edit_word_document_detailed(
        src,
        out,
        [
            {
                "action": "renumber_headings",
                "headings": [
                    {"body_index": 0, "level": 1},
                    {"body_index": 1, "level": 2},
                ],
            }
        ],
    )
    assert report["valid"] is True
    with ZipFile(out) as zout:
        out_root = etree.fromstring(zout.read("word/document.xml"))
        paras = out_root.find("w:body", NS).findall("w:p", NS)
        assert paras[0].find("w:pPr/w:pStyle", NS).get(f"{{{w_ns}}}val") == "Balk1"
        assert paras[0].find("w:pPr/w:outlineLvl", NS).get(f"{{{w_ns}}}val") == "0"
        # Balk1 stilinde numId=7 olduğu için çift numaralandırmayı bastırmak adına numId=0 yazılmış olmalı
        num_id_el = paras[0].find("w:pPr/w:numPr/w:numId", NS)
        assert num_id_el is not None and num_id_el.get(f"{{{w_ns}}}val") == "0"
        assert paras[1].find("w:pPr/w:pStyle", NS).get(f"{{{w_ns}}}val") == "Balk2"
        assert paras[1].find("w:pPr/w:outlineLvl", NS).get(f"{{{w_ns}}}val") == "1"


def test_word_ooxml_single_inspect_headings_and_outline_for_large_mixed_doc(tmp_path: Path) -> None:
    from docx.shared import Pt
    from services.general_assistant_service import GeneralAssistantService

    src = tmp_path / "karma_buyuk_rapor.docx"
    out = tmp_path / "karma_buyuk_rapor_toc.docx"
    doc = Document()

    # 3 stil verilmiş başlık (önceden >= 3 olunca diğer adaylar gizleniyordu!)
    for title in ("1. GİRİŞ", "2. MEVCUT DURUM", "3. SİSTEM TASARIMI"):
        doc.add_heading(title, level=1)
        # Stil verilmemiş kalın alt başlık ve büyük puntolu numarasız başlık adayları
        p_sub = doc.add_paragraph()
        r_sub = p_sub.add_run(f"Alt Başlık - {title}")
        r_sub.bold = True
        r_sub.font.name = "Calibri"

        p_big = doc.add_paragraph()
        r_big = p_big.add_run(f"Ekonomik Analiz ({title})")
        r_big.font.size = Pt(14)
        r_big.font.name = "Calibri"

        p_num = doc.add_paragraph()
        r_num = p_num.add_run("3.1 Yatırım Kalemleri" if title.startswith("3") else "1.1 Alt Kalem")
        r_num.font.name = "Calibri"

        p_cap = doc.add_paragraph()
        r_cap = p_cap.add_run("Tablo 1: Örnek Tablo Başlığı")
        r_cap.bold = True

        for k in range(32):
            p_body = doc.add_paragraph(f"{title} gövde paragrafı {k + 1}. Detaylı açıklama metni.")
            for run in p_body.runs:
                run.font.name = "Calibri"

    doc.save(src)

    # 1) view="headings" tek çağrıda hem stilli başlıkları hem de stillenmemiş kalın/büyük/numaralı adayları görmeli
    st_h = analyze_word_structure(src, view="headings")
    assert st_h["paragraphs_count"] > 100
    assert st_h["elements"] == []
    assert len(st_h.get("first_paragraphs") or []) >= 5
    outline_texts = [x["text"] for x in st_h["headings_outline"]]
    assert "1. GİRİŞ" in outline_texts
    assert "Alt Başlık - 1. GİRİŞ" in outline_texts
    assert "Ekonomik Analiz (3. SİSTEM TASARIMI)" in outline_texts
    assert "3.1 Yatırım Kalemleri" in outline_texts
    assert "Tablo 1: Örnek Tablo Başlığı" not in outline_texts

    # 2) view="outline" tüm belgeyi tek seferde (sayfalama olmadan) 22000 karakter altında döndürmeli
    gas = object.__new__(GeneralAssistantService)
    gas.engine = None
    raw_outline, made = gas._run_word_edit(
        {"operation": "inspect", "view": "outline"},
        {
            "candidates": [
                {
                    "attachment_id": "att_big",
                    "file_name": src.name,
                    "stored_path": str(src),
                    "sha256": compute_file_sha256(src),
                    "extension": ".docx",
                }
            ],
            "active_id": "att_big",
            "context": {},
        },
        session_id="",
        active_task_id="",
        created_outputs=[],
        tool_meta={},
    )
    assert made is False
    assert len(raw_outline) <= 22000
    parsed_outline = json.loads(raw_outline)["document_structure"]
    assert parsed_outline["has_more"] is False
    assert len(parsed_outline["elements"]) == parsed_outline["total_elements"]

    # 3) rebuild_toc karma belgede numaralı alt başlığı düşürmemeli, Calibri'yi algılamalı ve sayfa sonu eklemeli
    report = edit_word_document_detailed(
        src,
        out,
        [{"action": "rebuild_toc", "title": "İÇİNDEKİLER", "max_level": 3}],
    )
    assert report["valid"] is True
    w_ns = NS["w"]
    with ZipFile(out) as zout:
        out_root = etree.fromstring(zout.read("word/document.xml"))
        out_body = out_root.find("w:body", NS)
        all_p = out_body.findall("w:p", NS)
        toc_texts = ["".join(t.text or "" for t in p.findall(".//w:t", NS)) for p in all_p[:12]]
        assert "İÇİNDEKİLER" in toc_texts
        assert "3.1 Yatırım Kalemleri" in toc_texts
        # Baskın yazı tipi Calibri kullanılmış olmalı
        toc_entry_p = next(p for p in all_p[:12] if "".join(t.text or "" for t in p.findall(".//w:t", NS)) == "1. GİRİŞ")
        r_font = toc_entry_p.find(".//w:rPr/w:rFonts", NS)
        assert r_font is not None and r_font.get(f"{{{w_ns}}}ascii") == "Calibri"
        # >= 4 girişli yeni TOC sonrası otomatik sayfa sonu eklenmiş olmalı
        assert any(p.find(".//w:br[@w:type='page']", NS) is not None for p in all_p[:12])
