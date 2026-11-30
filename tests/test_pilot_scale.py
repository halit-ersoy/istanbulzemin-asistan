"""İstanbulzemin AI — Faz 10 Büyük Ölçekli Test ve Pilot Ölçekleme Birim Testleri."""

from pathlib import Path

from services.pilot_benchmark_service import PilotBenchmarkService


def test_faz10_01_pilot_benchmark_service_execution(tmp_path: Path):
    """Pilot benchmark servisi verilen klasörü taramalı, metrikleri ve 400 GB projeksiyonunu üretmelidir."""
    # Test klasörü hazırla
    sample_dir = tmp_path / "pilot_sample"
    sample_dir.mkdir()
    (sample_dir / "sozlesme.txt").write_text("Sözleşme şartları ve fore kazık şartnamesi.", encoding="utf-8")
    (sample_dir / "zemin_etut.txt").write_text("Zemin etüt raporu taşıma gücü 220 kPa.", encoding="utf-8")

    db_path = tmp_path / "pilot_test.db"
    service = PilotBenchmarkService(
        target_dir=sample_dir,
        output_db_path=db_path,
    )

    report = service.run_pilot_benchmark(max_extract_samples=10)

    assert report.total_files_discovered == 2
    assert report.total_size_mb > 0
    assert report.batch_processed_files == 2
    assert report.total_chunks_created >= 2
    assert report.inventory_speed_files_per_sec > 0
    assert report.peak_memory_mb > 0
    assert report.sqlite_db_size_mb > 0
    assert report.avg_query_latency_ms >= 0
    assert report.projected_400gb_disk_required_gb > 0
    assert report.projected_400gb_indexing_hours > 0

    service.catalog.close()


def test_faz10_02_400gb_projection_math_consistency(tmp_path: Path):
    """400 GB projeksiyon hesaplamaları mantıksal sınırlar içinde olmalıdır."""
    sample_dir = tmp_path / "math_sample"
    sample_dir.mkdir()
    for i in range(5):
        (sample_dir / f"dosya_{i}.txt").write_text(f"Geoteknik proje hesap verisi {i} " * 50, encoding="utf-8")

    db_path = tmp_path / "math_test.db"
    service = PilotBenchmarkService(
        target_dir=sample_dir,
        output_db_path=db_path,
    )

    report = service.run_pilot_benchmark(max_extract_samples=5)

    # 400 GB için veritabanı ek alanı 400 GB'ın %10 - %25'i arasında olmalı (~48 - 80 GB)
    assert 40.0 <= report.projected_400gb_disk_required_gb <= 100.0
    # Önerilen RAM 16 GB olmalı
    assert report.recommended_ram_gb == 16
    assert report.pdf_backend_used == "native"
    assert len(report.readiness_notes) >= 2

    service.close()


def test_faz10_03_cli_scan_supports_custom_db_pdf_backend_and_relations(tmp_path: Path, capsys):
    """CLI scan --db, --pdf-backend ve --link-relations parametreleriyle özel veritabanına indekslemelidir."""
    from models.catalog_model import CatalogModel
    from views.cli_view import cli_scan

    sample_dir = tmp_path / "iz_sample"
    sample_dir.mkdir()
    (sample_dir / "IZM-2026-501_Rapor.md").write_text(
        "# IZM-2026-501 Geoteknik Raporu\nFore kazık çapı 80 cm ve taşıma gücü 250 kPa.\n",
        encoding="utf-8",
    )
    custom_db = tmp_path / "custom_iz.db"

    cli_scan(
        str(sample_dir),
        db_path=str(custom_db),
        pdf_backend="native",
        link_relations=True,
    )

    out = capsys.readouterr().out
    assert isinstance(out, str)
    assert "[1/1]" in out and "%100.0" in out
    assert custom_db.exists()
    cat = CatalogModel(db_path=custom_db)
    try:
        stats = cat.get_catalog_stats()
        assert stats["indexed_documents"] == 1
        hits = cat.search_fts5("fore kazik", top_k=5)
        assert len(hits) >= 1
        rels = cat.get_all_relations()
        assert any(r["relation_key"] == "IZM-2026-501" for r in rels)
    finally:
        cat.close()


def test_faz10_04_catalog_pragmas_and_cells_doc_version_index(tmp_path: Path):
    """Büyük ölçekli veritabanı için WAL, synchronous=NORMAL, temp_store=MEMORY ve cells indeksi aktif olmalıdır."""
    from models.catalog_model import CatalogModel

    db_path = tmp_path / "pragmas_test.db"
    cat = CatalogModel(db_path=db_path)
    try:
        jmode = cat._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        sync_mode = cat._conn.execute("PRAGMA synchronous;").fetchone()[0]
        temp_store = cat._conn.execute("PRAGMA temp_store;").fetchone()[0]
        indexes = {
            row[1]
            for row in cat._conn.execute("PRAGMA index_list(cells);").fetchall()
        }
        assert str(jmode).lower() == "wal"
        assert int(sync_mode) == 1  # NORMAL
        assert int(temp_store) == 2  # MEMORY
        assert "idx_cells_doc_version" in indexes
    finally:
        cat.close()


def test_faz10_05_unchanged_oversized_file_not_reversioned(tmp_path: Path):
    """500 MB sınırı nedeniyle sha256=None atanmış dosyalar tekrar tarandığında yeni sürüm üretmemelidir."""
    from models.catalog_model import CatalogModel
    from models.schemas import ConfidentialityLevel, FileCategory, FileHealthStatus, FileInventoryRecord, SecurityPolicy
    from services.ingestion_service import IngestionService

    root = tmp_path / "oversized"
    root.mkdir()
    big_stub = root / "video.mp4"
    big_stub.write_bytes(b"0" * 32)

    cat = CatalogModel(db_path=tmp_path / "oversized.db")
    try:
        policy = SecurityPolicy(allowed_roots=[root])
        ing = IngestionService(cat, policy)
        rec = FileInventoryRecord(
            path=str(big_stub.resolve()),
            name="video.mp4",
            extension=".mp4",
            category=FileCategory.UNSUPPORTED,
            size_bytes=1024 * 1024 * 600,
            modified_at="2026-11-17T00:00:00+00:00",
            sha256=None,
            health_status=FileHealthStatus.UNSUPPORTED,
            confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail="Dosya boyutu 500 MB işleme sınırını aşıyor.",
        )
        r1 = ing.ingest_file(big_stub, record=rec)
        r2 = ing.ingest_file(big_stub, record=rec)
        assert r1["changed"] is True
        assert r2["changed"] is False
        assert len(cat.get_document_versions(r1["doc_id"])) == 1
    finally:
        cat.close()


def test_faz10_06_single_pass_pdf_extraction_avoids_duplicate_reader(tmp_path: Path, monkeypatch):
    """DocumentStructureService.extract_structured PDF dosyalarını tek geçişte (PdfReader=1) ayrıştırmalıdır."""
    import pypdf
    from pypdf import PdfWriter
    import services.document_structure_service as dss

    pdf_path = tmp_path / "single_pass.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=400, height=400)
    with pdf_path.open("wb") as f:
        writer.write(f)

    open_count = 0
    orig_reader = pypdf.PdfReader

    def counting_reader(*args, **kwargs):
        nonlocal open_count
        open_count += 1
        return orig_reader(*args, **kwargs)

    monkeypatch.setattr("services.document_structure_service.PdfReader", counting_reader)
    svc = dss.DocumentStructureService(pdf_backend="native")
    res = svc.extract_structured(pdf_path)

    assert res.page_or_sheet_count == 1
    assert open_count == 1


def test_faz10_07_cli_scan_fast_mode_skips_remote_embeddings(tmp_path: Path, monkeypatch, capsys):
    """CLI scan --fast bayrağı Ollama HTTP embedding çağrılarını atlayıp FTS5, hücreler ve ilişkileri hızlıca indekslemelidir."""
    import openpyxl
    from models.catalog_model import CatalogModel
    from models.ollama_model import OllamaModel
    from viewmodels.main_viewmodel import MainViewModel
    from views.cli_view import cli_scan

    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    post_calls: list[str] = []

    def fail_if_embed_post(url, *args, **kwargs):
        post_calls.append(str(url))
        raise AssertionError(f"--fast modunda Ollama HTTP çağrısı yapılmamalı: {url}")

    monkeypatch.setattr("httpx.post", fail_if_embed_post)

    sample_dir = tmp_path / "fast_sample"
    sample_dir.mkdir()
    (sample_dir / "IZM-2026-888_Rapor.md").write_text(
        "# IZM-2026-888 Geoteknik Analizi\nTemel derinliği 3.5 m, emniyet gerilmesi 275 kPa.\n",
        encoding="utf-8",
    )
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Kesif"
    ws.append(["Proje_Kodu", "Kalem", "Tutar_TL"])
    ws.append(["IZM-2026-888", "Fore Kazik", 125000])
    wb.save(sample_dir / "IZM-2026-888_Kesif.xlsx")
    wb.close()

    custom_db = tmp_path / "fast_iz.db"
    cli_scan(
        str(sample_dir),
        db_path=str(custom_db),
        pdf_backend="native",
        link_relations=True,
        fast=True,
    )

    out = capsys.readouterr().out
    assert isinstance(out, str)
    assert "Hızlı Yerel 512d (--fast)" in out
    assert post_calls == []

    cat = CatalogModel(db_path=custom_db)
    try:
        stats = cat.get_catalog_stats()
        assert stats["indexed_documents"] == 2
        assert stats["total_cells"] >= 6
        assert len(cat.search_fts5("emniyet gerilmesi", top_k=5)) >= 1
        assert any(r["relation_key"] == "IZM-2026-888" for r in cat.get_all_relations())
    finally:
        cat.close()

    monkeypatch.setattr(OllamaModel, "is_available", lambda self: False)
    vm = MainViewModel(allowed_roots=[sample_dir], db_path=custom_db)
    try:
        ans = vm.query_vm.ask("IZM-2026-888 emniyet gerilmesi nedir?")
        assert ans.get("answer_text")
        assert "275" in ans["answer_text"]
    finally:
        vm.close()


def test_faz10_08_pymupdf_extracts_valid_pdf(tmp_path: Path):
    """PyMuPDF arka ucu sağlıklı, şifreli ve bozuk PDF dosyalarını doğru durumla ayrıştırmalıdır."""
    import pymupdf
    from pypdf import PdfWriter
    from models.extractor_model import ExtractorModel
    from models.schemas import FileHealthStatus
    from services.document_structure_service import DocumentStructureService

    valid_pdf = tmp_path / "geoteknik.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "# IZM-2026-777 Geoteknik Raporu\nFore kazik boyu 18 m, tasima gucu 310 kPa.")
    p2 = doc.new_page()
    p2.insert_text((72, 72), "## 2. Sonuclar\nYeralti su seviyesi 5.2 m derinliktedir.")
    doc.save(str(valid_pdf))
    doc.close()

    enc_pdf = tmp_path / "sifreli.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    writer.encrypt("gizli123")
    with enc_pdf.open("wb") as f:
        writer.write(f)

    bad_pdf = tmp_path / "bozuk.pdf"
    bad_pdf.write_bytes(b"NOT_A_PDF_HEADER")

    svc = DocumentStructureService(pdf_backend="native")
    ext = ExtractorModel()

    res_ok = svc.extract_structured(valid_pdf)
    assert res_ok.health_status == FileHealthStatus.HEALTHY
    assert res_ok.page_or_sheet_count == 2
    assert "310 kPa" in res_ok.full_text
    assert len(res_ok.chunks) >= 1

    res_base = ext.extract(valid_pdf)
    assert res_base.health_status == FileHealthStatus.HEALTHY
    assert res_base.page_or_sheet_count == 2
    assert "310 kPa" in res_base.full_text

    assert svc.extract_structured(enc_pdf).health_status == FileHealthStatus.ENCRYPTED
    assert ext.extract(enc_pdf).health_status == FileHealthStatus.ENCRYPTED
    assert svc.extract_structured(bad_pdf).health_status == FileHealthStatus.CORRUPTED
    assert ext.extract(bad_pdf).health_status == FileHealthStatus.CORRUPTED


