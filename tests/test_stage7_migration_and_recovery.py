"""İstanbulzemin AI — İş Paketi 7 (400 GB Geçiş, Ayrı İş Kuyrukları, Kurtarma ve Artımlı Delta) Testleri (§13)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import openpyxl
import pymupdf

from models.catalog_model import CatalogModel
from models.ollama_model import LocalModelUnavailable, OllamaModel
from models.schemas import (
    ConfidentialityLevel,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    JobStatus,
    JobType,
    NetworkShareConfig,
    ProcessingJobRecord,
    SecurityPolicy,
)
from services.deep_index_service import DeepIndexService
from services.incremental_sync_service import IncrementalSyncService
from services.ingestion_service import IngestionService
from services.migration_scale_service import (
    MigrationScaleService,
    QueueStageBudgets,
    analyze_incremental_version_delta,
    collect_hardware_snapshot,
    measure_concurrent_query_during_indexing,
    profile_archive_workload,
    run_progressive_subset_benchmarks,
    snapshot_document_derived_state,
    summarize_pilot_baseline,
    verify_isolated_restore_equivalence,
)
from services.vector_store_service import VectorStoreService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app
from workers.indexing_worker import IndexingWorker


def _create_sample_pdf(path: Path, pages: list[str]) -> None:
    doc = pymupdf.open()
    for text in pages:
        p = doc.new_page()
        p.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


def _create_blank_ocr_pdf(path: Path) -> None:
    doc = pymupdf.open()
    p = doc.new_page(width=400, height=400)
    p.draw_rect(pymupdf.Rect(40, 40, 200, 120), color=(0, 0, 0))
    doc.save(str(path))
    doc.close()


def _create_sample_xlsx(path: Path, rows: list[list[object]]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Kesif"
    for row in rows:
        ws.append(row)
    wb.save(path)
    wb.close()


def test_s13_01_pilot_baseline_summary_and_workload_hardware_profile(tmp_path: Path):
    """§13.1 & §13.2: 3 GB pilot özeti ve ham GB dışındaki iş yükü/donanım ölçümleri doğrulanmalıdır."""
    pilot_report_path = Path(__file__).resolve().parent.parent / "work" / "pilot_stage5_audit_report.json"
    if pilot_report_path.exists():
        pilot_summary = summarize_pilot_baseline(pilot_report_path)
        assert pilot_summary["read_only"] is True
        assert pilot_summary["total_documents"] > 0
        assert pilot_summary["qdrant_parity_ok"] is True
        assert pilot_summary["ocr_candidates_count"] >= 0
        assert 0.0 <= pilot_summary["ocr_ratio"] <= 1.0
    else:
        synthetic_audit = {
            "pilot_3gb": {
                "read_only": True,
                "sqlite_size_mb": 100.0,
                "documents": {"total": 10, "indexed": 8, "health_status": {"healthy": 6, "partial_ocr": 2}, "categories": {"pdf": 8, "image": 1}},
                "versions_and_extractions": {"sections_active": 20, "chunks_active": 80, "cells_total": 100, "orphan_chunks_count": 0},
                "processing_jobs": {"active_queue": {"pending": 5, "failed": 0}},
                "qdrant": {"collections": [{"storage_size_mb": 20.0}]},
                "qdrant_parity": {"parity_ok": True, "qdrant_total": 100},
            }
        }
        pilot_summary = summarize_pilot_baseline(synthetic_audit)
        assert pilot_summary["ocr_candidates_count"] == 3
        assert pilot_summary["qdrant_parity_ok"] is True

    archive_dir = tmp_path / "mixed_archive"
    archive_dir.mkdir()
    _create_sample_pdf(archive_dir / "IZM-2026-101_Zemin.pdf", [
        "# IZM-2026-101 Zemin Raporu\nTaşıma gücü 260 kPa.",
        "## Sondaj Verileri\nSPT-N30 değeri 28 olarak ölçülmüştür.",
        "## Sonuç\nFore kazık boyu 18 m önerilir.",
    ])
    _create_blank_ocr_pdf(archive_dir / "taranmis_kroki.pdf")
    _create_sample_xlsx(archive_dir / "maliyet.xlsx", [
        ["Proje", "Kalem", "Tutar_TL"],
        ["IZM-2026-101", "Kazık", 150000],
        ["IZM-2026-101", "Beton", 95000],
    ])
    (archive_dir / "notlar.txt").write_text("Saha mühendisi kontrol tutanağı.", encoding="utf-8")

    db_path = tmp_path / "profile.db"
    policy = SecurityPolicy(allowed_roots=[archive_dir])
    cat = CatalogModel(db_path=db_path)
    vs = VectorStoreService(db_path=db_path)
    try:
        ing = IngestionService(cat, policy, vector_store=vs)
        inv = ing.filesystem.scan_archive([archive_dir], deep_check=False)
        ing.scan([archive_dir], use_remote_embeddings=False)
        # Re-read records after extraction so page/health counts reflect parsed content
        docs = cat.get_all_documents()
        records_for_profile = [
            FileInventoryRecord(
                path=d["file_path"],
                name=d["file_name"],
                extension=d["extension"],
                category=FileCategory(d["category"]),
                size_bytes=int(d["size_bytes"]),
                modified_at=str(d["modified_at"] or ""),
                sha256=d["sha256"],
                health_status=FileHealthStatus(d["health_status"]),
                confidentiality=ConfidentialityLevel(d["confidentiality"]),
                page_or_sheet_count=int(
                    cat._conn.execute("SELECT page_or_sheet_count FROM documents WHERE id=?", (d["id"],)).fetchone()[0]
                ),
            )
            for d in docs
        ]
        hw = collect_hardware_snapshot(db_path)
        assert hw["cpu_count"] >= 1
        assert hw["disk_free_gb"] is not None and hw["disk_free_gb"] >= 0

        profile = profile_archive_workload(records_for_profile, catalog=cat, disk_path=db_path)
        assert profile["raw_gb_only_insufficient"] is True
        assert profile["total_files"] == 4
        assert profile["ocr_candidate_count"] >= 1
        assert profile["ocr_ratio"] > 0.0
        assert profile["total_pages_or_sheets"] >= 4
        assert profile["avg_pages_per_doc"] > 1.0
        assert profile["chunk_density"]["total_chunks"] >= 3
        assert profile["chunk_density"]["total_cells"] >= 9
        assert len(inv.records) == 4
    finally:
        vs.close()
        cat.close()


def test_s13_02_progressive_subsets_and_staged_batch_ingestion_with_ledger(tmp_path: Path):
    """§13.3, §13.4, §13.9, §13.10: Kademeli alt küme, ayrı bütçeli partiler, bozuk dosya yalıtımı ve geçiş defteri."""
    src_dir = tmp_path / "progressive_src"
    src_dir.mkdir()
    for i in range(4):
        (src_dir / f"rapor_{i}.txt").write_text(
            f"# IZM-2026-20{i} Rapor\nZemin emniyet gerilmesi {210 + i * 10} kPa değerindedir.\n",
            encoding="utf-8",
        )
    _create_blank_ocr_pdf(src_dir / "taranmis_1.pdf")
    _create_blank_ocr_pdf(src_dir / "taranmis_2.pdf")
    (src_dir / "bozuk_belge.pdf").write_bytes(b"NOT_A_VALID_PDF_FILE_HEADER")
    (src_dir / "bos_belge.txt").write_text("", encoding="utf-8")

    # 1. Kademeli artan alt küme testi
    prog = run_progressive_subset_benchmarks(
        archive_root=src_dir,
        work_dir=tmp_path / "tiers",
        subset_tiers=(3, 8),
        use_remote_embeddings=False,
    )
    assert len(prog["tiers"]) == 2
    assert prog["tiers"][0]["actual_files"] == 3
    assert prog["tiers"][1]["actual_files"] == 8
    proj = prog["latest_projection"]
    assert proj["is_projection"] is True
    assert proj["measured_subset"]["files_processed"] >= 4
    assert proj["projected_for_target_gb"]["projected_total_storage_with_backup_gb"] > 0
    assert proj["adaptive_batch_plan"]["recommended_batch_files"] >= 25

    # 2. Ölçülmüş partiler + OCR bütçe sınırı + bozuk/boş izolasyonu + geçiş defteri + geri dönüş planı
    db_path = tmp_path / "staged.db"
    backup_dir = tmp_path / "pre_migration_backups"
    policy = SecurityPolicy(allowed_roots=[src_dir, tmp_path])
    cat = CatalogModel(db_path=db_path)
    vs = VectorStoreService(db_path=db_path)
    try:
        svc = MigrationScaleService(cat, policy, vector_store=vs)
        budgets = QueueStageBudgets(
            scan_max_files_per_batch=3,
            ocr_max_files_per_batch=1,
            min_free_disk_mb=1.0,
        )
        res = svc.run_staged_batch_ingestion(
            [src_dir],
            budgets=budgets,
            use_remote_embeddings=False,
            enqueue_enrichment=True,
            snapshot_dir=backup_dir,
            stage_name="stage7_pilot_batches",
        )
        assert res["status"] == "completed"
        assert len(res["batches"]) >= 3
        all_failed = [f for b in res["batches"] for f in b["failed_files"]]
        all_skipped = [s for b in res["batches"] for s in b["skipped_files"]]
        assert any("bozuk_belge.pdf" in f["name"] for f in all_failed)
        assert any("bos_belge.txt" in s["name"] for s in all_skipped)
        # Sağlıklı belgeler bozuk dosyaya rağmen başarıyla indekslenmiş olmalı
        stats = cat.get_catalog_stats()
        assert stats["indexed_documents"] >= 4

        # Geçiş defteri ve geri dönüş adımları doğrulanmalı
        ledger = cat.list_migration_ledger()
        assert len(ledger) == 1
        entry = ledger[0]
        assert entry["stage_name"] == "stage7_pilot_batches"
        assert entry["data_snapshot_id"] is not None
        assert entry["data_snapshot_sha256"] is not None
        assert entry["index_version_tag"]
        assert len(entry["rollback_plan"]) >= 4
    finally:
        vs.close()
        cat.close()


def test_s13_03_separate_worker_queue_budgets_and_resource_guards(tmp_path: Path, monkeypatch):
    """§13.4 & §13.6: Ayrı kuyruk bütçeleri, çökme kurtarma, model kesintisi ve disk/RAM sınır koruması."""
    db_path = tmp_path / "worker_guards.db"
    root = tmp_path / "docs"
    root.mkdir()
    doc_file = root / "rapor.txt"
    doc_file.write_text("# 1. Bölüm\nTaşıma gücü 240 kPa.\n\n# 2. Bölüm\nKazık boyu 16 m.\n", encoding="utf-8")

    policy = SecurityPolicy(allowed_roots=[root])
    cat = CatalogModel(db_path=db_path)
    vs = VectorStoreService(db_path=db_path)
    ollama = OllamaModel()
    monkeypatch.setattr(ollama, "is_available", lambda: True)
    ing = IngestionService(cat, policy, ollama=ollama, vector_store=vs)
    ing.scan([root], use_remote_embeddings=False)

    doc = cat.get_all_documents()[0]
    doc_id = int(doc["id"])
    ver_id = int(cat.get_active_document_version(doc_id)["id"])
    idx_ver_id = cat.ensure_default_index_version()
    sections = cat.get_sections_by_doc_id(doc_id)
    assert len(sections) >= 2

    sec_job_ids = [
        cat.enqueue_processing_job(
            ProcessingJobRecord(
                doc_id=doc_id,
                version_id=ver_id,
                index_version_id=idx_ver_id,
                section_db_id=int(s["id"]),
                job_type=JobType.SECTION_PROFILE,
                status=JobStatus.PENDING,
            )
        )
        for s in sections
    ]
    cat.enqueue_processing_job(
        ProcessingJobRecord(
            doc_id=doc_id,
            version_id=ver_id,
            index_version_id=idx_ver_id,
            section_db_id=None,
            job_type=JobType.DOCUMENT_PROFILE,
            status=JobStatus.PENDING,
        )
    )

    calls = 0

    def fake_json(prompt: str, json_schema: dict, fallback_data=None):
        nonlocal calls
        calls += 1
        if "Belge anlam kartı" in prompt or "document_type" in json.dumps(json_schema):
            return {
                "document_type": "Rapor",
                "subject": "Geoteknik Rapor",
                "purpose": "Zemin değerlendirmesi",
                "scope": "240 kPa ve 16 m kazık",
                "overall_summary": "Taşıma gücü 240 kPa ve kazık boyu 16 m olarak hesaplanmıştır.",
                "key_entities": ["IZM"],
            }
        # Bölüm metnine göre sayısal doğrulama uyumlu yanıt dön
        if "240" in prompt:
            summary = "Taşıma gücü 240 kPa olarak belirlenmiştir."
        else:
            summary = "Kazık boyu 16 m olarak önerilmiştir."
        return {
            "summary": summary,
            "key_concepts": ["Zemin"],
            "key_amounts": [],
            "key_dates": [],
            "exceptions_and_notes": [],
            "facts": [],
        }

    monkeypatch.setattr(ollama, "generate_structured_json", fake_json)
    deep = DeepIndexService(cat, ollama=ollama)
    worker = IndexingWorker(deep, vector_store=vs)

    try:
        # 1. Ayrı kuyruk bütçesi: yalnızca 1 section_profile çalıştır
        r_budget = worker.run_worker_cycle(
            queue_budgets={JobType.SECTION_PROFILE.value: 1},
            idle_sleep_sec=0.0,
            sync_vectors=False,
        )
        assert r_budget["processed_by_type"].get("section_profile") == 1
        assert r_budget["processed_by_type"].get("document_profile", 0) == 0

        # 2. Disk sınırı koruması
        r_disk = worker.run_worker_cycle(
            min_free_disk_mb=1e12,  # Mevcut boş diskten kesinlikle büyük
            idle_sleep_sec=0.0,
            sync_vectors=False,
        )
        assert r_disk["blocked_reason"] and r_disk["blocked_reason"].startswith("insufficient_disk_space:")
        assert r_disk["total_processed"] == 0

        # 3. Bellek sınırı koruması
        r_mem = worker.run_worker_cycle(
            max_memory_mb=0.001,
            idle_sleep_sec=0.0,
            sync_vectors=False,
        )
        assert r_mem["blocked_reason"] and r_mem["blocked_reason"].startswith("memory_budget_exceeded:")
        assert r_mem["total_processed"] == 0

        # 4. Süreç kesintisi kurtarma (running işi kurtar) + model kesintisi + devam
        second_sec_job = sec_job_ids[1]
        cat._conn.execute("UPDATE processing_jobs SET status='running', attempt_count=1 WHERE id=?", (second_sec_job,))
        cat._conn.commit()

        def failing_model(*args, **kwargs):
            raise LocalModelUnavailable("Ollama bağlantısı koptu")

        monkeypatch.setattr(ollama, "generate_structured_json", failing_model)
        r_lost = worker.run_worker_cycle(idle_sleep_sec=0.0, sync_vectors=False)
        assert "Ollama bağlantısı koptu" in (r_lost["blocked_reason"] or "")
        row_after_loss = cat._conn.execute("SELECT status, attempt_count FROM processing_jobs WHERE id=?", (second_sec_job,)).fetchone()
        assert row_after_loss["status"] == "pending"

        # Model geri geldiğinde kalan işler tamamlanır, önceki tamamlanan iş tekrarlanmaz
        monkeypatch.setattr(ollama, "generate_structured_json", fake_json)
        r_resume = worker.run_worker_cycle(idle_sleep_sec=0.0, sync_vectors=False)
        assert r_resume["blocked_reason"] is None
        assert r_resume["total_succeeded"] >= 2
        assert cat.get_job_counts(active_only=True)["pending"] == 0
        assert cat.get_job_counts(active_only=True)["completed"] == len(sec_job_ids) + 1
    finally:
        vs.close()
        cat.close()


def test_s13_04_concurrent_queries_during_background_indexing(tmp_path: Path):
    """§13.5: Arka plan indeksleme çalışırken eşzamanlı sorgularda kilitlenme ve hata oranı 0 olmalıdır."""
    db_path = tmp_path / "concurrent.db"
    root = tmp_path / "archive"
    root.mkdir()
    for i in range(6):
        (root / f"dosya_{i}.txt").write_text(
            f"IZM-2026-30{i} zemin etüt sondaj ve fore kazık taşıma gücü {200 + i * 5} kPa raporu.\n",
            encoding="utf-8",
        )

    policy = SecurityPolicy(allowed_roots=[root])
    init_cat = CatalogModel(db_path=db_path)
    ing0 = IngestionService(init_cat, policy)
    ing0.scan([root], use_remote_embeddings=False)
    init_cat.close()

    def _bg_writer(wcat: CatalogModel) -> dict[str, int]:
        w_ing = IngestionService(wcat, policy)
        added = 0
        for i in range(6, 14):
            fp = root / f"ek_dosya_{i}.txt"
            fp.write_text(
                f"IZM-2026-40{i} eşzamanlı indeksleme kazık boyu {12 + i} m sondaj verisi.\n",
                encoding="utf-8",
            )
            w_ing.ingest_file(fp, use_remote_embeddings=False)
            added += 1
        return {"added_docs": added}

    metrics = measure_concurrent_query_during_indexing(
        db_path=db_path,
        allowed_roots=[root],
        worker_runner=_bg_writer,
        queries=["zemin etüt", "fore kazık", "sondaj", "IZM-2026-301"],
        min_query_iterations=16,
    )
    assert metrics["concurrency_ok"] is True
    assert metrics["lock_errors_count"] == 0
    assert metrics["failed_queries"] == 0
    assert metrics["error_rate"] == 0.0
    assert metrics["total_queries"] >= 16
    assert metrics["writer_stats"]["added_docs"] == 8


def test_s13_05_isolated_environment_restore_and_query_equivalence(tmp_path: Path):
    """§13.7: Yedeği ayrı ortama geri yükle; SQLite + Qdrant eşleşmesini ve aynı örnek soru sonuçlarını doğrula."""
    src_archive = tmp_path / "src_archive"
    src_archive.mkdir()
    _create_sample_pdf(src_archive / "IZM-2026-555_Rapor.pdf", [
        "# IZM-2026-555 Geoteknik Analiz\nFore kazık boyu 22 m ve zemin taşıma gücü 340 kPa olarak belirlenmiştir."
    ])
    _create_sample_xlsx(src_archive / "IZM-2026-555_Kesif.xlsx", [
        ["Proje_Kodu", "Kalem", "Tutar_TL"],
        ["IZM-2026-555", "Fore Kazik", 250000],
        ["IZM-2026-555", "Deney", 50000],
    ])

    src_db = tmp_path / "source_env" / "source.db"
    src_db.parent.mkdir()
    vm = MainViewModel(allowed_roots=[src_archive, tmp_path], db_path=src_db)
    try:
        vm.scan_vm.run_archive_scan([src_archive], use_remote_embeddings=False)
        xlsx_doc = next(d for d in vm.engine.catalog.get_all_documents() if d["file_name"].endswith(".xlsx"))
        report = verify_isolated_restore_equivalence(
            source_vm=vm,
            backup_dir=tmp_path / "backups",
            isolated_dir=tmp_path / "isolated_restore_env",
            sample_queries=["IZM-2026-555 taşıma gücü", "fore kazık boyu"],
            calc_check={
                "doc_id": int(xlsx_doc["id"]),
                "target_column": "Tutar_TL",
                "operation": "SUM",
                "sheet_name": "Kesif",
            },
        )
        assert report["backup_verified"] is True
        assert report["restore_success"] is True
        assert report["parity_ok"] is True
        assert report["qdrant_parity"]["missing_in_qdrant_count"] == 0
        assert report["qdrant_parity"]["orphan_in_qdrant_count"] == 0
        assert report["all_queries_match"] is True
        assert report["calc_match"] is True
    finally:
        vm.close()


def test_s13_06_incremental_version_delta_avoids_full_archive_re_enrichment(tmp_path: Path):
    """§13.8: 1 belgenin kaynak sürümü değişince yalnızca o belgenin türetilmiş kayıtları ve vektörleri yenilenmelidir."""
    share_dir = tmp_path / "delta_archive"
    share_dir.mkdir()
    files = []
    for i in range(4):
        fp = share_dir / f"belge_{i}.txt"
        fp.write_text(f"# IZM-2026-60{i}\nBaşlangıç sürümü metni {i} ve değer {100 + i}.\n", encoding="utf-8")
        files.append(fp)

    db_path = tmp_path / "delta.db"
    policy = SecurityPolicy(allowed_roots=[share_dir])
    cat = CatalogModel(db_path=db_path)
    vs = VectorStoreService(db_path=db_path)
    try:
        sync_svc = IncrementalSyncService(catalog=cat, security_policy=policy, vector_store=vs)
        share = NetworkShareConfig(share_id="delta_s1", name="Delta", path=str(share_dir))
        rep1 = sync_svc.sync_shares([share])
        assert len(rep1.added_files) == 4

        # Başlangıç v1 analiz işlerinin tamamlanmış olduğunu simüle et
        cat._conn.execute(
            "UPDATE processing_jobs SET status='completed', attempt_count=1 WHERE status='pending'"
        )
        cat._conn.commit()

        before = snapshot_document_derived_state(cat)
        changed_doc_id = next(int(d["id"]) for d in cat.get_all_documents() if d["file_name"] == "belge_1.txt")
        old_ver_id = before[changed_doc_id]["version_id"]

        # Yalnızca belge_1.txt güncelleniyor
        files[1].write_text("# IZM-2026-601\nGüncellenmiş v2 metni ve yeni taşıma gücü 390 kPa.\n", encoding="utf-8")
        rep2 = sync_svc.sync_shares([share])
        assert len(rep2.modified_files) == 1
        assert rep2.unchanged_count == 3

        # Yeni aktif sürüm için kuyruğu güncelle (değişmeyenler dokunulmaz)
        scale_svc = MigrationScaleService(cat, policy, vector_store=vs)
        changed_doc_ids = [
            int(d["id"]) for d in cat.get_all_documents()
            if int(cat.get_active_document_version(int(d["id"]))["id"]) != before[int(d["id"])]["version_id"]
        ]
        scale_svc._enqueue_enrichment_jobs_for_docs(changed_doc_ids)

        delta = analyze_incremental_version_delta(cat, before)
        assert delta["changed_or_added_count"] == 1
        assert delta["preserved_unchanged_count"] == 3
        assert delta["all_unchanged_reused"] is True
        assert delta["changed_docs"][0]["doc_id"] == changed_doc_id
        assert delta["changed_docs"][0]["previous_version_id"] == old_ver_id
        assert delta["changed_docs"][0]["pending_jobs_for_version"] >= 1

        # Qdrant'ta değişen belgenin eski sürüm noktaları silinmiş, yalnızca yeni sürüm noktaları kalmış olmalı
        hits = vs.search(sync_svc.ingestion.ollama.embed_texts(["390 kPa"], use_remote_if_available=False)[0][0], level=3, limit=20)
        v1_hits = [h for h in hits if h["doc_id"] == changed_doc_id and h["version_id"] == old_ver_id]
        assert v1_hits == []
    finally:
        vs.close()
        cat.close()


def test_s13_07_fastapi_migration_readiness_and_ledger_endpoints(tmp_path: Path):
    """§13.9: FastAPI geçiş hazırlığı ve geçiş defteri uç noktaları donanım + kuyruk + ledger bilgisini dönmelidir."""
    root = tmp_path / "web_mig"
    root.mkdir()
    (root / "ornek.txt").write_text("Zemin etüt özet belgesi.", encoding="utf-8")
    vm = MainViewModel(allowed_roots=[root, tmp_path], db_path=tmp_path / "web_mig.db")
    try:
        svc = MigrationScaleService(vm.engine.catalog, vm.security_policy, vector_store=vm.engine.vector_store)
        svc.run_staged_batch_ingestion([root], use_remote_embeddings=False, stage_name="web_stage7_test")
        app = create_app(vm)
        client = TestClient(app)

        r_ready = client.get("/api/migration/readiness")
        assert r_ready.status_code == 200
        data_ready = r_ready.json()
        assert data_ready["hardware"]["cpu_count"] >= 1
        assert data_ready["catalog_stats"]["indexed_documents"] == 1
        assert "queue_by_type" in data_ready["queue_overview"]
        assert len(data_ready["ledger_entries"]) == 1

        r_ledger = client.get("/api/migration/ledger")
        assert r_ledger.status_code == 200
        assert r_ledger.json()[0]["stage_name"] == "web_stage7_test"
    finally:
        vm.close()
