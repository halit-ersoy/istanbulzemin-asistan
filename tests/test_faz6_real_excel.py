"""İstanbulzemin AI — Faz 6 Gerçek Excel Kenar Durumları ve Yapısal Analitik Testleri."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

import pytest

from models.catalog_model import CatalogModel, normalize_turkish
from models.engine_model import EngineModel
from models.schemas import (
    ConfidentialityLevel,
    ExtractedCell,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    ResearchStrategy,
    SecurityPolicy,
)


class _RealExcelEnv(TypedDict):
    catalog: CatalogModel
    engine: EngineModel
    doc_id: int


@pytest.fixture
def real_excel_env() -> Iterator[_RealExcelEnv]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "faz6_real.db"
        allowed_root = tmp_path / "archive"
        allowed_root.mkdir()

        policy = SecurityPolicy(allowed_roots=[allowed_root])
        catalog = CatalogModel(db_path=db_path)

        xlsx_path = allowed_root / "Muhasebe kayit ornekleri.xlsx"
        xlsx_path.write_bytes(b"placeholder")
        rec = FileInventoryRecord(
            path=str(xlsx_path),
            name="Muhasebe kayit ornekleri.xlsx",
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=2048,
            sha256="sha_faz6_real",
            modified_at="2026-11-17T08:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=3,
        )

        cells = [
            # --- Sayfa 1: leasing (1. satır başlık, 2-3 veri, 4 özet =SUM, 6 muhasebe fişi + hesap kodu) ---
            ExtractedCell(sheet_name="leasing", cell_address="B1", row_index=1, col_index=1, raw_value="TARİH", column_header="TARİH"),
            ExtractedCell(sheet_name="leasing", cell_address="C1", row_index=1, col_index=2, raw_value="ANAPARA", column_header="ANAPARA"),
            ExtractedCell(sheet_name="leasing", cell_address="D1", row_index=1, col_index=3, raw_value="FAİZ", column_header="FAİZ"),
            ExtractedCell(sheet_name="leasing", cell_address="E1", row_index=1, col_index=4, raw_value="KDVSİZ KİRA", column_header="KDVSİZ KİRA"),
            ExtractedCell(sheet_name="leasing", cell_address="B2", row_index=2, col_index=1, raw_value="2025-11-27 00:00:00", column_header="TARİH"),
            ExtractedCell(sheet_name="leasing", cell_address="C2", row_index=2, col_index=2, raw_value="1000.5", data_type="float", column_header="ANAPARA"),
            ExtractedCell(sheet_name="leasing", cell_address="D2", row_index=2, col_index=3, raw_value="250.25", data_type="float", column_header="FAİZ"),
            ExtractedCell(sheet_name="leasing", cell_address="E2", row_index=2, col_index=4, raw_value="=C2+D2", formula="=C2+D2", cached_value="1250.75", column_header="KDVSİZ KİRA"),
            ExtractedCell(sheet_name="leasing", cell_address="B3", row_index=3, col_index=1, raw_value="2025-12-27 00:00:00", column_header="TARİH"),
            ExtractedCell(sheet_name="leasing", cell_address="C3", row_index=3, col_index=2, raw_value="2000.0", data_type="float", column_header="ANAPARA"),
            ExtractedCell(sheet_name="leasing", cell_address="D3", row_index=3, col_index=3, raw_value="150.0", data_type="float", column_header="FAİZ"),
            ExtractedCell(sheet_name="leasing", cell_address="E3", row_index=3, col_index=4, raw_value="=C3+D3", formula="=C3+D3", cached_value="2150.0", column_header="KDVSİZ KİRA"),
            # Özet =SUM satırı (çift sayılmamalı)
            ExtractedCell(sheet_name="leasing", cell_address="C4", row_index=4, col_index=2, raw_value="=SUM(C2:C3)", formula="=SUM(C2:C3)", cached_value="3000.5", column_header="ANAPARA"),
            ExtractedCell(sheet_name="leasing", cell_address="D4", row_index=4, col_index=3, raw_value="=SUM(D2:D3)", formula="=SUM(D2:D3)", cached_value="400.25", column_header="FAİZ"),
            ExtractedCell(sheet_name="leasing", cell_address="E4", row_index=4, col_index=4, raw_value="=SUM(E2:E3)", formula="=SUM(E2:E3)", cached_value="3400.75", column_header="KDVSİZ KİRA"),
            # Alt muhasebe fişi bloğu (çift sayılmamalı)
            ExtractedCell(sheet_name="leasing", cell_address="B6", row_index=6, col_index=1, raw_value="301.01.001", column_header="TARİH"),
            ExtractedCell(sheet_name="leasing", cell_address="C6", row_index=6, col_index=2, raw_value="999999", data_type="float", column_header="ANAPARA"),

            # --- Sayfa 2: binek oto gider tah. (4 satır not, 5. satır başlık, tekrar eden 'gün' sütunu) ---
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="A1", row_index=1, col_index=0, raw_value="Kasımda kiralanan araç notu"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="A3", row_index=3, col_index=0, raw_value="29.11.2025 tarihli kayıt"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="B5", row_index=5, col_index=1, raw_value="gün", column_header="gün"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="E5", row_index=5, col_index=4, raw_value="günlük tutar", column_header="günlük tutar"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="F5", row_index=5, col_index=5, raw_value="gün", column_header="gün"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="G5", row_index=5, col_index=6, raw_value="toplam", column_header="toplam"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="B6", row_index=6, col_index=1, raw_value="2", data_type="int", column_header="gün"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="E6", row_index=6, col_index=4, raw_value="1200", data_type="float", column_header="günlük tutar"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="F6", row_index=6, col_index=5, raw_value="2", data_type="int", column_header="gün"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="G6", row_index=6, col_index=6, raw_value="=E6*F6", formula="=E6*F6", cached_value="2400", column_header="toplam"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="B7", row_index=7, col_index=1, raw_value="3", data_type="int", column_header="gün"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="E7", row_index=7, col_index=4, raw_value="1000", data_type="float", column_header="günlük tutar"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="F7", row_index=7, col_index=5, raw_value="3", data_type="int", column_header="gün"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="G7", row_index=7, col_index=6, raw_value="=E7*F7", formula="=E7*F7", cached_value="3000", column_header="toplam"),
            ExtractedCell(sheet_name="binek oto gider tah.", cell_address="G8", row_index=8, col_index=6, raw_value="=SUM(G6:G7)", formula="=SUM(G6:G7)", cached_value="5400", column_header="toplam"),

            # --- Sayfa 3: serbest muhasebe fişi (yapısal sütun başlığı yok) ---
            ExtractedCell(sheet_name="kv tah.", cell_address="A1", row_index=1, col_index=0, raw_value="689 DİĞER OLAĞANDIŞI GİDER (-)", column_header="689 DİĞER OLAĞANDIŞI GİDER (-)"),
            ExtractedCell(sheet_name="kv tah.", cell_address="C1", row_index=1, col_index=2, raw_value="15000", data_type="float"),
            ExtractedCell(sheet_name="kv tah.", cell_address="E2", row_index=2, col_index=4, raw_value="=+(C1)*0.25", formula="=+(C1)*0.25", cached_value="3750"),
        ]

        doc_id = catalog.upsert_document(
            record=rec,
            chunks=[],
            cells=cells,
            embeddings=[],
            sections=[],
        )

        engine = EngineModel(security_policy=policy, db_path=db_path)
        try:
            yield _RealExcelEnv(catalog=catalog, engine=engine, doc_id=doc_id)
        finally:
            catalog.close()
            engine.close()


def test_normalize_turkish_strips_combining_dot_after_lower():
    """Python'da `'İ'.lower()` -> `'i\\u0307'` dönüşümü Türkçe normalizasyonu bozmamalıdır."""
    assert normalize_turkish("FAİZ") == "faiz"
    assert normalize_turkish("FAİZ".lower()) == "faiz"
    assert normalize_turkish("KDVSİZ KİRA".lower()) == "kdvsiz kira"


def test_parse_numeric_rejects_account_codes_dates_and_uncached_formulas(real_excel_env):
    analytics = real_excel_env["engine"].analytics_service

    # Hesap kodları ve noktalı tarihler milyonluk sayıya çevrilmez
    assert analytics.parse_numeric_value("301.01.001") == (None, None)
    assert analytics.parse_numeric_value("29.11.2025") == (None, None)
    # Gerçek binlik gruplama çalışmaya devam eder
    assert analytics.parse_numeric_value("2.450.000 TL") == (2450000.0, "TL")

    # Önbelleksiz ham formül asla sayı sayılmaz
    with pytest.raises(ValueError, match="Formül"):
        analytics.parse_numeric_value("=SUM(C2:C3)")


def test_reconstruct_excludes_summary_sum_and_resolves_cached_formulas(real_excel_env):
    analytics = real_excel_env["engine"].analytics_service
    doc_id = real_excel_env["doc_id"]

    leasing = analytics.reconstruct_table(doc_id=doc_id, sheet_name="leasing")[0]
    assert len(leasing.rows) == 2  # Satır 4 (=SUM) ve Satır 6 (alt fiş) hariç

    anapara = analytics.calculate_metric(leasing, "ANAPARA", "SUM")
    faiz = analytics.calculate_metric(leasing, "FAİZ", "SUM")
    kdvsiz = analytics.calculate_metric(leasing, "KDVSİZ KİRA", "SUM")

    assert anapara.result_value == 3000.5
    assert faiz.result_value == 400.25
    assert kdvsiz.result_value == 3400.75
    assert [c["cell_address"] for c in kdvsiz.contributing_cells] == ["E2", "E3"]


def test_reconstruct_delayed_header_and_duplicate_column_disambiguation(real_excel_env):
    analytics = real_excel_env["engine"].analytics_service
    doc_id = real_excel_env["doc_id"]

    binek = analytics.reconstruct_table(doc_id=doc_id, sheet_name="binek oto gider tah.")[0]
    assert "gün" in binek.headers
    assert "gün (F)" in binek.headers
    assert "günlük tutar" in binek.headers
    assert "toplam" in binek.headers
    assert len(binek.rows) == 2

    res_total = analytics.calculate_metric(binek, "toplam", "SUM")
    assert res_total.result_value == 5400.0
    assert [c["cell_address"] for c in res_total.contributing_cells] == ["G6", "G7"]


def test_structured_analytics_research_multicolumn_turkish_and_abstention(real_excel_env):
    engine: EngineModel = real_excel_env["engine"]

    # Çoklu Türkçe İ içeren sütunlar ve çekimli ek ("faizi") doğru eşleşir
    res = engine.plan_and_research(
        "Muhasebe kayit ornekleri.xlsx leasing sayfasındaki toplam anapara, faizi ve kdvsiz kira tutarı ne kadar?"
    )
    assert res.strategy == ResearchStrategy.STRUCTURED_ANALYTICS
    assert res.unresolved_questions == []
    assert "3.000,50" in res.final_synthesis
    assert "400,25" in res.final_synthesis
    assert "3.400,75" in res.final_synthesis
    assert "C2, C3" in res.final_synthesis

    # Olmayan sütun sorulduğunda uydurma hesap yapmaz, açıkça bildirir
    missing_col = engine.plan_and_research("leasing sayfasında toplam maas ne kadar?")
    assert missing_col.strategy == ResearchStrategy.STRUCTURED_ANALYTICS
    assert missing_col.unresolved_questions
    assert "varsayımsal hesaplama yapılmadı" in missing_col.final_synthesis

    # Serbest yevmiye fişi sayfasında tek harfli yedek sütunları yanlış eşleştirmez
    unstructured = engine.plan_and_research("kv tah. sayfasındaki toplam vergi ne kadar?")
    assert unstructured.strategy == ResearchStrategy.STRUCTURED_ANALYTICS
    assert unstructured.unresolved_questions
    assert "varsayımsal hesaplama yapılmadı" in unstructured.final_synthesis
