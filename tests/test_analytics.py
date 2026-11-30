"""İstanbulzemin AI — Faz 6: Excel, Finans ve Yapısal Veri Analizi Testleri.

Kapsam:
1. Türkçe Sayı, Tutar ve Para Birimi Ayrıştırma ("2.450.000 TL", "125.500,75 TL", "$45,000", "220 kPa")
2. Hücrelerden Yapısal Tablo Oluşturma (reconstruct_table)
3. %100 Doğrulanabilir Deterministik Matematik (SUM, AVG, MIN, MAX, COUNT)
4. Filtreli Hesaplamalar (Görev = 'Mühendis' olanların toplamı)
5. Hücre Düzeyinde Kaynak Doğrulama (cell-level provenance: Dosya!Sayfa!D14)
6. Maaş Zammı, Enflasyon ve Şirket Ek Maliyet Simülasyonu
7. FastAPI Analitik Uç Noktaları (/api/analytics/calculate ve /api/analytics/simulate-salary)
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

import pytest
from fastapi.testclient import TestClient

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import (
    ConfidentialityLevel,
    ExtractedCell,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    SecurityPolicy,
)
from services.analytics_service import AnalyticsService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _AnalyticsEnv(TypedDict):
    catalog: CatalogModel
    engine: EngineModel
    analytics: AnalyticsService
    doc1_id: int


@pytest.fixture
def analytics_env() -> Iterator[_AnalyticsEnv]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "test_analytics.sqlite"
        allowed_root = tmp_path / "archive"
        allowed_root.mkdir()

        policy = SecurityPolicy(allowed_roots=[allowed_root])
        catalog = CatalogModel(db_path=db_path)

        # Örnek Şirket Maaş ve Personel Bordrosu (Excel tablosu)
        p1 = allowed_root / "personel_maas_listesi_2024.xlsx"
        p1.write_text("Personel maaş listesi", encoding="utf-8")
        rec1 = FileInventoryRecord(
            path=str(p1),
            name="personel_maas_listesi_2024.xlsx",
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=3500,
            sha256="sha_maas_2024",
            modified_at="2026-03-01T09:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.CONFIDENTIAL,
            page_or_sheet_count=1,
        )

        # Satır 0: Başlıklar
        # Satır 1: Ahmet Yılmaz | Kıdemli Geoteknik Mühendisi | 85.000 TL
        # Satır 2: Mehmet Demir | Saha Teknisyeni             | 45.000 TL
        # Satır 3: Ayşe Kaya    | Proje Yöneticisi            | 95.000 TL
        # Satır 4: Can Öztürk   | Sondaj Operatörü           | 50.000 TL
        cells = [
            # Başlıklar
            ExtractedCell(sheet_name="Bordro", cell_address="A1", row_index=0, col_index=0, raw_value="Ad_Soyad", column_header="Ad_Soyad"),
            ExtractedCell(sheet_name="Bordro", cell_address="B1", row_index=0, col_index=1, raw_value="Gorev", column_header="Gorev"),
            ExtractedCell(sheet_name="Bordro", cell_address="C1", row_index=0, col_index=2, raw_value="Departman", column_header="Departman"),
            ExtractedCell(sheet_name="Bordro", cell_address="D1", row_index=0, col_index=3, raw_value="Maas", column_header="Maas"),
            # Satır 1
            ExtractedCell(sheet_name="Bordro", cell_address="A2", row_index=1, col_index=0, raw_value="Ahmet Yılmaz", column_header="Ad_Soyad"),
            ExtractedCell(sheet_name="Bordro", cell_address="B2", row_index=1, col_index=1, raw_value="Kıdemli Geoteknik Mühendisi", column_header="Gorev"),
            ExtractedCell(sheet_name="Bordro", cell_address="C2", row_index=1, col_index=2, raw_value="Mühendislik", column_header="Departman"),
            ExtractedCell(sheet_name="Bordro", cell_address="D2", row_index=1, col_index=3, raw_value="85.000 TL", column_header="Maas"),
            # Satır 2
            ExtractedCell(sheet_name="Bordro", cell_address="A3", row_index=2, col_index=0, raw_value="Mehmet Demir", column_header="Ad_Soyad"),
            ExtractedCell(sheet_name="Bordro", cell_address="B3", row_index=2, col_index=1, raw_value="Saha Teknisyeni", column_header="Gorev"),
            ExtractedCell(sheet_name="Bordro", cell_address="C3", row_index=2, col_index=2, raw_value="Saha", column_header="Departman"),
            ExtractedCell(sheet_name="Bordro", cell_address="D3", row_index=2, col_index=3, raw_value="45.000 TL", column_header="Maas"),
            # Satır 3
            ExtractedCell(sheet_name="Bordro", cell_address="A4", row_index=3, col_index=0, raw_value="Ayşe Kaya", column_header="Ad_Soyad"),
            ExtractedCell(sheet_name="Bordro", cell_address="B4", row_index=3, col_index=1, raw_value="Proje Yöneticisi", column_header="Gorev"),
            ExtractedCell(sheet_name="Bordro", cell_address="C4", row_index=3, col_index=2, raw_value="Yönetim", column_header="Departman"),
            ExtractedCell(sheet_name="Bordro", cell_address="D4", row_index=3, col_index=3, raw_value="95.000 TL", column_header="Maas"),
            # Satır 4
            ExtractedCell(sheet_name="Bordro", cell_address="A5", row_index=4, col_index=0, raw_value="Can Öztürk", column_header="Ad_Soyad"),
            ExtractedCell(sheet_name="Bordro", cell_address="B5", row_index=4, col_index=1, raw_value="Sondaj Operatörü", column_header="Gorev"),
            ExtractedCell(sheet_name="Bordro", cell_address="C5", row_index=4, col_index=2, raw_value="Saha", column_header="Departman"),
            ExtractedCell(sheet_name="Bordro", cell_address="D5", row_index=4, col_index=3, raw_value="50.000 TL", column_header="Maas"),
        ]

        doc1_id = catalog.upsert_document(
            record=rec1,
            chunks=[],
            cells=cells,
            embeddings=[],
            sections=[],
        )

        engine = EngineModel(
            db_path=db_path,
            security_policy=policy,
        )

        try:
            yield _AnalyticsEnv(
                catalog=catalog,
                engine=engine,
                analytics=engine.analytics_service,
                doc1_id=doc1_id,
            )
        finally:
            catalog.close()
            engine.catalog.close()


def test_faz6_01_parse_numeric_turkish_formats(analytics_env):
    """Farklı para birimi ve Türkçe sayı formatları doğru sayısal değer ve birime dönüştürülür."""
    service: AnalyticsService = analytics_env["analytics"]

    v1, u1 = service.parse_numeric_value("2.450.000 TL")
    assert v1 == 2450000.0
    assert u1 == "TL"

    v2, u2 = service.parse_numeric_value("125.500,75 TL")
    assert v2 == 125500.75
    assert u2 == "TL"

    v3, u3 = service.parse_numeric_value("$45,000.50")
    assert v3 == 45000.5
    assert u3 == "USD"

    v4, u4 = service.parse_numeric_value("220 kPa")
    assert v4 == 220.0
    assert u4 == "kPa"

    v5, u5 = service.parse_numeric_value("%35")
    assert v5 == 35.0
    assert u5 == "%"


def test_faz6_02_reconstruct_table_from_cells(analytics_env):
    """Ayrık hücre kayıtları satır-sütun yapısına ve hücre koordinat haritasına dönüştürülür."""
    service: AnalyticsService = analytics_env["analytics"]
    doc_id = analytics_env["doc1_id"]

    tables = service.reconstruct_table(doc_id=doc_id, sheet_name="Bordro")

    assert len(tables) == 1
    table = tables[0]
    assert table.sheet_name == "Bordro"
    assert "Ad_Soyad" in table.headers
    assert "Maas" in table.headers
    assert len(table.rows) == 4
    # Koordinat haritası kontrolü
    assert table.cell_coordinates.get("row_1:Maas") == "D2"
    assert table.cell_coordinates.get("row_4:Maas") == "D5"


def test_faz6_03_exact_arithmetic_sum_avg_min_max(analytics_env):
    """SUM, AVG, MIN, MAX ve COUNT işlemleri %100 matematiksel doğrulukla hesaplanır."""
    service: AnalyticsService = analytics_env["analytics"]
    doc_id = analytics_env["doc1_id"]
    table = service.reconstruct_table(doc_id=doc_id)[0]

    # Maaşlar: 85.000 + 45.000 + 95.000 + 50.000 = 275.000 TL
    sum_res = service.calculate_metric(table=table, target_column="Maas", operation="SUM")
    assert sum_res.result_value == 275000.0
    assert sum_res.currency_or_unit == "TL"
    assert sum_res.row_count == 4
    assert sum_res.is_exact_math is True

    # Ortalama: 275.000 / 4 = 68.750 TL
    avg_res = service.calculate_metric(table=table, target_column="Maas", operation="AVG")
    assert avg_res.result_value == 68750.0

    # Min & Max
    min_res = service.calculate_metric(table=table, target_column="Maas", operation="MIN")
    max_res = service.calculate_metric(table=table, target_column="Maas", operation="MAX")
    assert min_res.result_value == 45000.0
    assert max_res.result_value == 95000.0


def test_faz6_04_filtered_metric_calculation(analytics_env):
    """Belirli bir filtreye uyan (örneğin Departman == 'Saha') satırların toplamı tam doğru hesaplanır."""
    service: AnalyticsService = analytics_env["analytics"]
    doc_id = analytics_env["doc1_id"]
    table = service.reconstruct_table(doc_id=doc_id)[0]

    # Saha çalışanları: Mehmet Demir (45.000) + Can Öztürk (50.000) = 95.000 TL
    saha_sum = service.calculate_metric(
        table=table,
        target_column="Maas",
        operation="SUM",
        filter_fn=lambda r: r.get("Departman") == "Saha",
    )

    assert saha_sum.result_value == 95000.0
    assert saha_sum.row_count == 2


def test_faz6_05_cell_level_provenance_preserved(analytics_env):
    """Hesaplamaya giren her satır orijinal dosya, sayfa ve hücre koordinatını taşır."""
    service: AnalyticsService = analytics_env["analytics"]
    doc_id = analytics_env["doc1_id"]
    table = service.reconstruct_table(doc_id=doc_id)[0]

    res = service.calculate_metric(table=table, target_column="Maas", operation="SUM")

    assert len(res.contributing_cells) == 4
    first_cell = res.contributing_cells[0]
    assert first_cell["file_name"] == "personel_maas_listesi_2024.xlsx"
    assert first_cell["sheet_name"] == "Bordro"
    assert first_cell["cell_address"] == "D2"
    assert first_cell["parsed_value"] == 85000.0


def test_faz6_06_salary_raise_and_cost_simulation(analytics_env):
    """Kullanıcının talep ettiği enflasyon zammı ve şirket toplam maliyet simülasyonu kusursuz hesaplanır."""
    service: AnalyticsService = analytics_env["analytics"]
    doc_id = analytics_env["doc1_id"]
    table = service.reconstruct_table(doc_id=doc_id)[0]

    # Enflasyon: %35, Mühendis/Yönetici bonus: +%5 (toplam %40), Diğerleri: %35
    # Ahmet Yılmaz (Mühendis): 85.000 * 1.40 = 119.000 TL (Zam: 34.000)
    # Mehmet Demir (Teknisyen): 45.000 * 1.35 = 60.750 TL (Zam: 15.750)
    # Ayşe Kaya (Yönetici): 95.000 * 1.40 = 133.000 TL (Zam: 38.000)
    # Can Öztürk (Operatör): 50.000 * 1.35 = 67.500 TL (Zam: 17.500)
    # Eski Brüt Toplam: 275.000 TL
    # Yeni Brüt Toplam: 119.000 + 60.750 + 133.000 + 67.500 = 380.250 TL
    # Eski Şirket Maliyeti (* 1.225): 275.000 * 1.225 = 336.875 TL
    # Yeni Şirket Maliyeti (* 1.225): 380.250 * 1.225 = 465.806,25 TL
    # Ek Aylık Maliyet: 465.806,25 - 336.875 = 128.931,25 TL
    # Ek Yıllık Maliyet: 128.931,25 * 12 = 1.547.175 TL

    sim = service.simulate_salary_raise(
        table=table,
        salary_column="Maas",
        name_column="Ad_Soyad",
        role_column="Gorev",
        inflation_rate=0.35,
        senior_roles_bonus=0.05,
        employer_overhead_multiplier=1.225,
    )

    totals = sim["summary_totals"]
    assert totals["old_total_gross_salary"] == 275000.0
    assert totals["new_total_gross_salary"] == 380250.0
    assert totals["old_monthly_company_cost"] == 336875.0
    assert totals["new_monthly_company_cost"] == 465806.25
    assert totals["additional_monthly_company_cost"] == 128931.25
    assert totals["additional_annual_company_cost"] == 1547175.0
    assert sim["is_exact_math"] is True

    # Personel detayları
    ahmet = next(p for p in sim["personnel_details"] if "Ahmet" in p["name"])
    assert ahmet["cell_address"] == "personel_maas_listesi_2024.xlsx!Bordro!D2"
    assert ahmet["raise_rate_percent"] == 40.0
    assert ahmet["new_salary"] == 119000.0


def test_faz6_07_fastapi_analytics_endpoints(analytics_env):
    """FastAPI /api/analytics/calculate ve /api/analytics/simulate-salary uç noktaları çalışır."""
    engine: EngineModel = analytics_env["engine"]
    main_vm = MainViewModel(engine=engine)
    app = create_app(main_vm)
    client = TestClient(app)
    doc_id = analytics_env["doc1_id"]

    # 1. Toplam Hesaplama
    calc_resp = client.post(
        "/api/analytics/calculate",
        json={"doc_id": doc_id, "target_column": "Maas", "operation": "SUM", "sheet_name": "Bordro"},
    )
    assert calc_resp.status_code == 200
    calc_data = calc_resp.json()
    assert calc_data["result_value"] == 275000.0
    assert calc_data["is_exact_math"] is True

    # 2. Maaş Simülasyonu
    sim_resp = client.post(
        "/api/analytics/simulate-salary",
        json={
            "doc_id": doc_id,
            "salary_column": "Maas",
            "name_column": "Ad_Soyad",
            "role_column": "Gorev",
            "inflation_rate": 0.35,
        },
    )
    assert sim_resp.status_code == 200
    sim_data = sim_resp.json()
    assert "summary_totals" in sim_data
    assert sim_data["summary_totals"]["new_total_gross_salary"] == 380250.0
