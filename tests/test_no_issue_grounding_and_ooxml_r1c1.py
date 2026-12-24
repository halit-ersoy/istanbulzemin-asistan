"""Olumlu 'hata/sorun bulunmamaktadır' yanıtlarının çekimser sayılmaması ve OOXML R1C1 dönüşümü testleri."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from services.answer_validation import answer_indicates_missing_info, verify_question_grounding
from services.excel_ooxml_service import edit_xlsx_ooxml, inspect_xlsx_ooxml


def test_no_issue_phrases_not_classified_as_missing_info_in_grounding() -> None:
    positive_findings = (
        "Rapor sayfasında J9 hücresinde `=+H9*I9` formülü incelendi; formül hatası bulunmamaktadır.",
        "Çalışma kitabında hesap hatası bulunmamıştır.",
        "Bakiye kontrolünde sorun bulunmamaktadır ve tutarlılık sağlandı.",
        "Satır toplamlarında herhangi bir problem bulunmamıştır.",
        "Tablolar arasında uyumsuzluk bulunmamaktadır.",
        "Dönem verilerinde tutarsızlık yoktur.",
    )
    for ans in positive_findings:
        assert answer_indicates_missing_info(ans) is False, ans

    genuine_abstentions = (
        "İstenen belge arşivde bulunamadı.",
        "Rams Ayazağa şantiyesine ait sözleşme dosyaları arşivde bulunmamaktadır.",
        "Bu konuda yeterli bilgi yoktur.",
        "Formül hatası bulunmamaktadır; ancak arşivdeki kaynak kayıt bulunamamıştır.",
    )
    for abst in genuine_abstentions:
        assert answer_indicates_missing_info(abst) is True, abst

    wb_evidence = [
        {
            "source_type": "attached",
            "attachment_id": "att_xls",
            "file_name": "Mazot_Rapor.xls",
            "text": "Çalışma Kitabı İncelemesi (Mazot_Rapor.xls):\nSatır 9: J9: =+H9*I9 (=2500)",
        }
    ]
    ans_inspect = "Rapor sayfasında J9 hücresinde `=+H9*I9` formülü incelendi; formül hatası bulunmamaktadır."

    for tools in (["edit_uploaded_workbook"], []):
        res = verify_question_grounding(
            "Bu dosyadaki formül hatası nerede, formülleri incele",
            ans_inspect,
            wb_evidence,
            knowledge_type="archive",
            executed_tools=tools,
        )
        assert res["whole_abstained"] is False, (tools, res)
        assert res["all_verified"] is True, (tools, res)
        assert res["unverified_targets"] == [], (tools, res)
        assert res.get("location_mismatches", []) == [], (tools, res)


def test_ooxml_inspect_and_edit_populate_r1c1_with_quotes_sheets_and_mixed_refs(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "formul_test.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rapor"
    ws_other = wb.create_sheet("Sayfa Adı")
    ws_other["H9"] = 42

    ws["H9"] = 100
    ws["I9"] = 25
    ws["J9"] = "=+H9*I9"
    ws["J10"] = "=$H$9+$I9+H$10"
    ws["J11"] = '=IF(H11="H9", Sheet1!H11, \'Sayfa Adı\'!$H$9)'
    ws["K9"] = "=LOG10(H9)"
    wb.save(xlsx_path)
    wb.close()

    snap = inspect_xlsx_ooxml(
        xlsx_path,
        focus_sheet="Rapor",
        scan_start_row=8,
        scan_end_row=12,
        max_cols=15,
    )
    cells_by_addr = {
        c["cell"]: c
        for row_obj in snap["focus_sheet"]["band_rows"]
        for c in row_obj["non_empty"]
    }

    assert cells_by_addr["H9"]["has_formula"] is False
    assert cells_by_addr["H9"]["r1c1"] == ""

    assert cells_by_addr["J9"]["has_formula"] is True
    assert cells_by_addr["J9"]["formula"] == "=+H9*I9"
    assert cells_by_addr["J9"]["r1c1"] == "=+RC[-2]*RC[-1]"

    assert cells_by_addr["J10"]["has_formula"] is True
    assert cells_by_addr["J10"]["r1c1"] == "=R9C8+R[-1]C9+R10C[-2]"

    assert cells_by_addr["J11"]["has_formula"] is True
    assert cells_by_addr["J11"]["r1c1"] == '=IF(RC[-2]="H9", Sheet1!RC[-2], \'Sayfa Adı\'!R9C8)'

    assert cells_by_addr["K9"]["has_formula"] is True
    assert cells_by_addr["K9"]["r1c1"] == "=LOG10(RC[-3])"

    out_xlsx = tmp_path / "formul_test_out.xlsx"
    edit_res = edit_xlsx_ooxml(
        xlsx_path,
        out_xlsx,
        operations=[
            {
                "sheet_name": "Rapor",
                "operation": "set_formula",
                "target_cells": ["J12"],
                "formula": "=$H$9*I12",
            }
        ],
        focus_sheet="Rapor",
        scan_start_row=8,
        scan_end_row=13,
    )
    assert edit_res["ok"] is True
    assert edit_res["applied_changes"][0]["after_formula"] == "=$H$9*I12"
    assert edit_res["applied_changes"][0]["after_r1c1"] == "=R9C8*RC[-1]"
