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
        done = next(ev["payload"] for ev in _parse_ndjson(resp.text) if ev.get("type") == "done")
        assert done["status"] == "completed", done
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
