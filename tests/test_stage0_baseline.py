"""İş Paketi 0 — İzole Hazırlık, Sentetik Fikstür ve Ana Katalog Koruma Doğrulama Testleri."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pymupdf

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from tests.stage0_fixtures import build_stage0_synthetic_suite


def test_stage0_synthetic_fixtures_and_isolated_catalog(tmp_path: Path):
    suite = build_stage0_synthetic_suite(tmp_path)

    assert suite["short_md"].exists()
    assert suite["short_pdf"].exists()
    assert suite["long_doc"].exists()
    assert suite["formula_xlsx"].exists()
    assert suite["failing_script"].exists()

    # Uzun belge > 15.000 karakter ve sonunda kritik istisna hükmü içermeli
    long_text = suite["long_doc"].read_text(encoding="utf-8")
    assert len(long_text) > 16000
    assert "Kritik İstisna:" in long_text[14000:]

    # Kısa PDF geçerli ve okunabilir olmalı
    doc = pymupdf.open(suite["short_pdf"])
    try:
        assert doc.page_count == 1
        assert "IZM-STAGE0-001" in doc[0].get_text()
    finally:
        doc.close()

    # Formüllü Excel beklenen formülleri ve baştaki sıfırları korumalı
    wb = openpyxl.load_workbook(suite["formula_xlsx"], data_only=False)
    try:
        ws = wb["Giderler"]
        assert ws["B4"].value == "=SUM(B2:B3)"
        assert ws["D2"].value == "=B2*$B$2"
        assert ws["C3"].value == "=B3/$B$4"
        assert ws["D3"].value == "=$B3*C$2"
        assert ws["E2"].value == "001245"
        assert wb["Ozet"]["B2"].value == "=Giderler!B4"
    finally:
        wb.close()

    # Ana veritabanı veya aktif 3 GB kataloğuna dokunmadan geçici katalogda tarama/indeksleme çalışmalı
    isolated_db = tmp_path / "stage0_isolated.db"
    policy = SecurityPolicy(allowed_roots=[suite["archive_dir"]], allow_cloud_for_internal=False)
    engine = EngineModel(security_policy=policy, db_path=isolated_db)
    try:
        assert Path(engine.catalog.db_path).resolve() == isolated_db.resolve()
        assert engine.ollama.is_available() is False
        assert engine.provider.call_gemini_api("test") is None
        stats = engine.scan_and_index([suite["archive_dir"]])
        assert stats.total_files == 4
        hits = engine.search_hybrid_rrf("IZM-STAGE0-001", top_k=5)
        assert any("ornek_bilgi_notu.pdf" in h.file_name for h in hits)
    finally:
        engine.close()
