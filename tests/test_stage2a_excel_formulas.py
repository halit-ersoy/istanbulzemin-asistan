"""İş Paketi 2A (B02) — Excel Formül, Referans Kaydırma, İdempotensi ve Yeniden Hesaplama Testleri."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import openpyxl
from lxml import etree
from openpyxl.chart import BarChart, Reference
from openpyxl.formatting.rule import CellIsRule
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.table import Table

from services.excel_formatter import (
    polish_excel_file_with_report,
    shift_formula_references,
    style_worksheet,
)
from services.python_executor_service import PythonExecutorService
from tests.stage0_fixtures import build_stage0_synthetic_suite


def test_stage2a_formula_shifting_on_stage0_fixture_and_recalc(tmp_path: Path):
    suite = build_stage0_synthetic_suite(tmp_path)
    src_xlsx = suite["formula_xlsx"]
    out_xlsx = tmp_path / "formullu_polished.xlsx"

    wb = openpyxl.load_workbook(src_xlsx)
    try:
        ws = wb["Giderler"]
        ws_ozet = wb["Ozet"]
        # Ozet sayfasındaki yerel referans (B2:B2) kaymamalı, Giderler!B4 kaymalı
        ws_ozet["C2"] = "=B2+10"

        style_worksheet(ws, title="Maliyet Dağılımı", subtitle="İstanbulzemin AI · B02 Test")
        wb.save(out_xlsx)
    finally:
        wb.close()

    report = polish_excel_file_with_report(out_xlsx)
    assert report["ok"] is True
    assert report["recalculated"] is True
    assert report["formula_errors"] == []
    assert report["unrecalculated_formulas"] == []

    # 1. Formül metinleri ve $ kilitleri doğru kaymış olmalı (2 başlık satırı eklendi)
    wb_f = openpyxl.load_workbook(out_xlsx, data_only=False)
    try:
        g = wb_f["Giderler"]
        o = wb_f["Ozet"]
        assert g["A1"].value == "Maliyet Dağılımı"
        assert g["A2"].value == "İstanbulzemin AI · B02 Test"
        assert g["B6"].value == "=SUM(B4:B5)"
        assert g["D4"].value == "=B4*$B$4"
        assert g["C5"].value == "=B5/$B$6"
        assert g["D5"].value == "=$B5*C$4"
        assert o["B2"].value == "=Giderler!B6"
        assert o["C2"].value == "=B2+10"
        # Baştaki sıfırlı sicil kodları str ve '@' formatında korunmalı
        assert g["E4"].value == "001245"
        assert g["E4"].number_format == "@"
        assert g["E5"].value == "009876"
        assert g["E5"].number_format == "@"
    finally:
        wb_f.close()

    # 2. Yeniden hesaplanan OOXML <v> önbellek değerleri data_only=True ile okunabilmeli
    wb_v = openpyxl.load_workbook(out_xlsx, data_only=True)
    try:
        g = wb_v["Giderler"]
        o = wb_v["Ozet"]
        assert g["B6"].value == 300
        assert g["D4"].value == 10000
        assert abs(float(g["C5"].value) - (200.0 / 300.0)) < 1e-6
        assert g["D5"].value == 50
        assert o["B2"].value == 300
        assert o["C2"].value == 310
    finally:
        wb_v.close()


def test_stage2a_tokenizer_preserves_string_literals_and_function_names():
    shifted = shift_formula_references(
        '=IF(A2="B2", SUM(B2:B3), LOG10(B2))',
        target_sheet="Giderler",
        current_sheet="Giderler",
        row_delta=2,
        min_row=1,
    )
    assert shifted == '=IF(A4="B2", SUM(B4:B5), LOG10(B4))'


def test_stage2a_shifts_defined_names_tables_cf_charts_and_lower_merges(tmp_path: Path):
    from openpyxl.worksheet.worksheet import Worksheet

    wb = openpyxl.Workbook()
    ws = wb.active
    assert isinstance(ws, Worksheet)
    ws.title = "Veri"
    ws.append(["Kalem", "Tutar", "Not"])
    ws.append(["Sondaj", 100, "Grup Notu"])
    ws.append(["Deney", 200, ""])
    ws.append(["Toplam", "=SUM(B2:B3)", ""])

    # Alt satırda önceden var olan birleştirilmiş hücre: ilk başlık eklemeyi engellememeli ve kaymalı
    ws.merge_cells("C2:C3")
    ws.conditional_formatting.add("B2:B3", CellIsRule(operator="greaterThan", formula=["150"]))
    ws.add_table(Table(displayName="VeriTablosu", ref="A1:C4"))
    wb.defined_names.add(DefinedName("Tutarlar", attr_text="Veri!$B$2:$B$3"))

    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=3))
    ws.add_chart(chart, "E1")

    style_worksheet(ws, title="Proje Tablosu", subtitle="Alt Başlık")
    out_path = tmp_path / "complex.xlsx"
    wb.save(out_path)
    wb.close()

    report = polish_excel_file_with_report(out_path)
    assert report["ok"] is True
    assert report["recalculated"] is True

    wb2 = openpyxl.load_workbook(out_path, data_only=False)
    try:
        from openpyxl.worksheet.worksheet import Worksheet

        ws2 = wb2["Veri"]
        assert isinstance(ws2, Worksheet)
        assert ws2["A1"].value == "Proje Tablosu"
        assert ws2["B6"].value == "=SUM(B4:B5)"
        merges = {str(r) for r in ws2.merged_cells.ranges}
        assert "C4:C5" in merges
        assert wb2.defined_names["Tutarlar"].attr_text == "Veri!$B$4:$B$5"
        assert [t.ref for t in ws2.tables.values()] == ["A3:C6"]
        assert [str(cf.sqref) for cf in ws2.conditional_formatting] == ["B4:B5"]
        s0 = getattr(ws2, "_charts")[0].series[0]
        assert s0.val.numRef.f == "'Veri'!$B$4:$B$5"
        assert s0.cat.numRef.f == "'Veri'!$A$4:$A$5"
    finally:
        wb2.close()


def test_stage2a_idempotent_second_style_and_polish_even_on_single_column(tmp_path: Path):
    from openpyxl.worksheet.worksheet import Worksheet

    wb = openpyxl.Workbook()
    ws = wb.active
    assert isinstance(ws, Worksheet)
    ws.title = "TekSutun"
    ws.append(["Deger"])
    ws.append([100])
    ws.append([200])
    ws.append(["=SUM(A2:A3)"])

    style_worksheet(ws, title="Tek Sütun Başlık", subtitle="Alt Başlık")
    assert ws["A6"].value == "=SUM(A4:A5)"

    # İkinci style_worksheet çağrısı aynı satırları ve formülü bir daha kaydırmamalı
    style_worksheet(ws, title="Tek Sütun Başlık", subtitle="Alt Başlık")
    assert ws["A6"].value == "=SUM(A4:A5)"
    assert ws["A1"].value == "Tek Sütun Başlık"

    out_path = tmp_path / "idempotent.xlsx"
    wb.save(out_path)
    wb.close()

    rep1 = polish_excel_file_with_report(out_path)
    rep2 = polish_excel_file_with_report(out_path)
    assert rep1["recalculated"] is True and rep2["recalculated"] is True

    wb_v = openpyxl.load_workbook(out_path, data_only=True)
    try:
        assert wb_v["TekSutun"]["A6"].value == 300
    finally:
        wb_v.close()


def test_stage2a_preserves_explicit_text_format_and_leading_zeros(tmp_path: Path):
    from openpyxl.worksheet.worksheet import Worksheet

    wb = openpyxl.Workbook()
    ws = wb.active
    assert isinstance(ws, Worksheet)
    ws.append(["Kişi", "TC Kimlik No", "Sicil Kodu", "Telefon", "Ozel Metin Kod"])
    ws.append(["Ali Veli", "11537478422", "001245", "05321234567", "123456"])
    ws["E2"].number_format = "@"

    style_worksheet(ws)
    out = tmp_path / "leading_zeros.xlsx"
    wb.save(out)
    wb.close()

    wb2 = openpyxl.load_workbook(out)
    try:
        ws2 = wb2.active
        assert ws2["B2"].value == 11537478422
        assert ws2["B2"].number_format == "0"
        assert ws2["C2"].value == "001245"
        assert ws2["C2"].number_format == "@"
        assert ws2["D2"].value == "05321234567"
        assert ws2["D2"].number_format == "@"
        assert ws2["E2"].value == "123456"
        assert ws2["E2"].number_format == "@"
    finally:
        wb2.close()


def test_stage2a_unsupported_formula_clears_stale_cache_and_warns(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("services.excel_formatter._find_libreoffice_bin", lambda: None)

    xlsx_path = tmp_path / "stale_vlookup.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Kalem", "Tutar"])
    ws.append(["Sondaj", 100])
    ws.append(["Arama", '=VLOOKUP("Sondaj", A2:B2, 2, FALSE)'])
    wb.save(xlsx_path)
    wb.close()

    # Eski/bayat önbellek değerini (<v>9999</v>) elle enjekte et
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    buf_in = io.BytesIO(xlsx_path.read_bytes())
    buf_out = io.BytesIO()
    with zipfile.ZipFile(buf_in, "r") as zin, zipfile.ZipFile(buf_out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                root = etree.fromstring(data)
                for c in root.xpath(".//s:c[@r='B3']", namespaces=ns):
                    c.set("t", "n")
                    v = c.find("s:v", namespaces=ns)
                    if v is None:
                        v = etree.SubElement(c, f"{{{ns['s']}}}v")
                    v.text = "9999"
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
            zout.writestr(item, data)
    xlsx_path.write_bytes(buf_out.getvalue())

    wb_before = openpyxl.load_workbook(xlsx_path, data_only=True)
    assert wb_before.active["B3"].value == 9999
    wb_before.close()

    report = polish_excel_file_with_report(xlsx_path)
    assert report["ok"] is True
    assert report["recalculated"] is False
    assert len(report["unrecalculated_formulas"]) == 1
    assert report["warnings"]

    wb_after = openpyxl.load_workbook(xlsx_path, data_only=True)
    try:
        # Bayat 9999 değeri doğrulanmış sonuç gibi kalmamalı
        assert wb_after.active["B3"].value is None
    finally:
        wb_after.close()


def test_stage2a_python_executor_propagates_excel_recalc_and_warnings(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("services.excel_formatter._find_libreoffice_bin", lambda: None)

    executor = PythonExecutorService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
        work_root=tmp_path / "runs",
    )

    ok_code = """
import os, openpyxl
from pathlib import Path
from services.excel_formatter import style_worksheet

wb = openpyxl.Workbook()
ws = wb.active
ws.title = "Giderler"
ws.append(["Kalem", "Tutar"])
ws.append(["A", 100])
ws.append(["B", 200])
ws.append(["Toplam", "=SUM(B2:B3)"])
style_worksheet(ws, title="Hesaplama")
wb.save(Path(os.environ["IZ_DESKTOP_DIR"]) / "Hesap.xlsx")
"""
    res_ok = executor.execute(ok_code)
    assert res_ok["ok"] is True
    assert res_ok["warnings"] == []
    assert res_ok["created_outputs"][0]["recalculated"] is True
    wb_v = openpyxl.load_workbook(res_ok["created_outputs"][0]["desktop_path"], data_only=True)
    assert wb_v["Giderler"]["B5"].value == 300
    wb_v.close()

    warn_code = """
import os, openpyxl
from pathlib import Path

wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Kalem", "Tutar"])
ws.append(["A", 100])
ws.append(["B", '=INDIRECT("B2")'])
wb.save(Path(os.environ["IZ_DESKTOP_DIR"]) / "Uyarili.xlsx")
"""
    res_warn = executor.execute(warn_code)
    assert res_warn["ok"] is True
    assert res_warn["warnings"]
    assert res_warn["created_outputs"][0]["recalculated"] is False
