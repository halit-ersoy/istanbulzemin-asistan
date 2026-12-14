"""İstanbulzemin AI — 006 Arşiv İlerlemesi, Otomatik İzleme ve Uzlaştırma Kabul Testleri."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import ExtractionResult, FileHealthStatus, SecurityPolicy
from models.settings_model import validate_archive_root_isolation
from services.archive_watcher_service import ArchiveWatcherService, WorkerLockConflictError, is_ignored_archive_path
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _mock_dense_embeddings(engine: EngineModel, dim: int = 8) -> None:
    """Testlerde harici Ollama gereksinimi olmadan yoğun vektör üretimini doğrular."""
    model_name = getattr(engine.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"

    def _fake_embed_texts(texts: list[str], *args: Any, **kwargs: Any) -> tuple[list[list[float]], str]:
        vecs: list[list[float]] = []
        for idx, t in enumerate(texts):
            seed = sum(ord(ch) for ch in str(t)) + idx + 1
            vecs.append([round(((seed + k) % 97) / 97.0 + 0.01, 4) for k in range(dim)])
        engine.ollama.last_embedding_dim = dim
        engine.ollama.last_embed_model_used = model_name
        engine.ollama.last_embed_model_digest = "sha256:testdigest006"
        engine.ollama.last_embed_used_fallback = False
        return vecs, model_name

    engine.ollama.embed_texts = _fake_embed_texts  # type: ignore[method-assign]
    engine.ollama.expected_model_digest = "sha256:testdigest006"
    engine.ollama.probe = lambda force=False: True  # type: ignore[method-assign]
    engine.ollama.get_live_embedding_digest = lambda: "sha256:testdigest006"  # type: ignore[method-assign]
    engine.vector_store.expected_embedding_model = model_name
    engine.vector_store.expected_model_digest = "sha256:testdigest006"
    engine.runtime_profile["vector_dim"] = dim


def _wait_until(predicate, timeout: float = 10.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def test_ingestion_worker_prioritizes_latest_creation_or_modification(tmp_path):
    from datetime import datetime, timedelta, timezone

    archive = tmp_path / "archive"
    archive.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=tmp_path / "queue.db")
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    catalog = engine.catalog

    def enqueue(name, modified, created=-1, status="pending", run_id=None):
        return catalog.enqueue_ingestion_item(
            source_id="default", file_path=str(archive / name), status=status,
            observed_mtime_ns=modified, observed_created_ns=created, run_id=run_id,
        )

    try:
        old = enqueue("01-old.pdf", 100)
        modified = enqueue("02-modified.pdf", 300, 110)
        created = enqueue("03-created.pdf", 50, 350)
        enqueue("04-still-copying.pdf", 600, status="waiting_stable")
        retry = enqueue("05-retry.pdf", 500, status="retry_wait")
        paused_run = catalog.create_archive_run(run_kind="initial_scan", status="paused")
        paused = enqueue("06-paused.pdf", 700, run_id=paused_run["run_id"])
        now = datetime.now(timezone.utc)
        future = (now + timedelta(minutes=5)).isoformat()
        catalog._conn.execute("UPDATE archive_ingestion_queue SET next_retry_at=? WHERE id=?", (future, retry["id"]))

        assert created["observed_mtime_ns"] == 50
        assert created["observed_created_ns"] == 350
        assert watcher._next_ready_queue_item(catalog)["id"] == created["id"]
        assert [row["id"] for row in catalog.list_ingestion_queue() if row["status"] == "pending"] == [
            paused["id"], created["id"], modified["id"], old["id"],
        ]

        past = (now - timedelta(seconds=1)).isoformat()
        catalog._conn.execute("UPDATE archive_ingestion_queue SET next_retry_at=? WHERE id=?", (past, retry["id"]))
        assert watcher._next_ready_queue_item(catalog)["id"] == retry["id"]
    finally:
        vm.close()


def test_ingestion_priority_migration_preserves_existing_pending_dates(tmp_path):
    db_path = tmp_path / "legacy.db"
    catalog = CatalogModel(db_path)
    try:
        row = catalog.enqueue_ingestion_item(
            source_id="default", file_path=str(tmp_path / "already-queued.pdf"),
            status="pending", observed_mtime_ns=4200,
        )
        catalog._conn.execute("DROP INDEX idx_ingest_queue_file_recency")
        catalog._conn.execute("ALTER TABLE archive_ingestion_queue DROP COLUMN observed_created_ns")
    finally:
        catalog.close()

    migrated = CatalogModel(db_path)
    try:
        pending, = migrated.list_ingestion_queue(statuses=["pending"])
        assert pending["id"] == row["id"]
        assert pending["observed_mtime_ns"] == 4200
        assert pending["observed_created_ns"] == -1
    finally:
        migrated.close()


def test_deney1_isolated_10_doc_scan_with_corrupted_and_unsupported_counters(tmp_path: Path):
    """Deney 1: İzole 10 belgeli ilk tarama (1 bozuk + 1 desteklenmeyen), API & arayüz sayaç mutabakatı."""
    archive = tmp_path / "arsiv_deney1"
    archive.mkdir()
    for i in range(8):
        (archive / f"belge_{i}.txt").write_text(
            f"Kadıköy Zemin İyileştirme Raporu #{i}: Fore kazık derinliği {12 + i} metre.\n",
            encoding="utf-8",
        )
    (archive / "bozuk_rapor.pdf").write_bytes(b"%PDF-1.4\n%%CORRUPTED_BINARY_JUNK_WITHOUT_EOF")
    (archive / "ek_dosya.dwg").write_bytes(b"AC1032_BINARY_CAD_HEADER")

    db_path = tmp_path / "work" / "deney1.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05
    app = create_app(vm)
    client = TestClient(app)

    try:
        resp = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert resp.status_code == 200
        run_id = resp.json()["run_id"]

        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("status")
            in {"completed", "completed_with_errors"},
            timeout=12.0,
        )
        run = client.get(f"/api/archive/runs/{run_id}").json()
        assert run["discovery_complete"] is True
        assert run["total_files"] == 10
        assert run["processed_files"] == 10
        assert run["succeeded_files"] == 8
        assert run["failed_files"] == 1
        assert run["skipped_files"] == 1
        # Tamamlama %100 olabilir, ama başarı %100 OLAMAZ!
        assert run["completion_percent"] == 100.0
        assert run["success_percent"] == 80.0
        assert run["ready_files"] == 8
        assert run["non_ready_files"] == 2
        assert run["eta_measured"] is True

        ops = client.get("/api/archive/operations").json()
        vec = ops["subsystems"]["vector_qdrant"]
        assert vec["counts"]["synced"] == 8
        assert vec["vectors_ready"] is True
        cat_sub = ops["subsystems"]["catalog_fts"]
        assert cat_sub["indexed_documents"] == 8
        # İlk tarama başarıyla tamamlandığı için kaynakta son başarılı tarama zamanı dolu olmalı
        assert len(ops["sources"]) == 1
        assert ops["sources"][0]["last_success_scan_at"] is not None
        assert ops["sources"][0]["read_only"] is True
    finally:
        vm.close()


def test_deney2_auto_watch_new_file_without_manual_scan_and_search_citation(tmp_path: Path):
    """Deney 2: İzlenen klasöre yeni belge bırak, 'Tara'ya basmadan <10 sn içinde kuyruk+vektör+kaynaklı arama."""
    archive = tmp_path / "arsiv_watch"
    archive.mkdir()
    db_path = tmp_path / "work" / "watch.db"
    db_path.parent.mkdir()

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine, dim=8)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.poll_interval_sec = 0.2
    watcher.stability_window_sec = 0.25
    watcher.reconcile_interval_sec = 30.0
    vm.start_archive_automation(run_startup_reconcile=False)

    try:
        drop_time = time.monotonic()
        new_doc = archive / "yeni_ihale_ozeti.txt"
        new_doc.write_text(
            "Maltepe İZ-99421 metro bağlantı tüneli için shotcrete kalınlığı 25 cm olarak onaylandı.",
            encoding="utf-8",
        )

        # 10 saniye hedefi içinde kuyruğa ve tamamlanmaya ulaşmalı
        assert _wait_until(
            lambda: any(
                d["file_name"] == "yeni_ihale_ozeti.txt" and d["is_indexed"] == 1
                for d in engine.catalog.get_all_documents()
            ),
            timeout=9.0,
        )
        detect_elapsed = time.monotonic() - drop_time
        assert detect_elapsed < 10.0

        assert _wait_until(
            lambda: any(
                r["run_kind"] == "file_update" and r["status"] == "completed"
                for r in engine.catalog.list_archive_runs(limit=10)
            ),
            timeout=5.0,
        )

        # Kayıtlı vektör profili & Qdrant durumu doğrulanmalı
        ops = vm.archive_ops_vm.get_operations_overview()
        assert ops["subsystems"]["vector_qdrant"]["vectors_ready"] is True
        assert ops["subsystems"]["vector_qdrant"]["qdrant_points"] >= 3
        assert ops["subsystems"]["vector_qdrant"]["qdrant_dim"] == 8

        # Kaynaklı arama sonucu dönmeli
        hits = engine.search_multi_level("shotcrete kalınlığı 25 cm", top_k=5)
        assert any("yeni_ihale_ozeti.txt" in h.file_name for h in hits)
    finally:
        vm.close()


def test_deney3_temp_file_filter_and_slow_copy_rename_stability(tmp_path: Path):
    """Deney 3: Geçici dosya adları yoksayılır; yavaş büyüyen dosya kararlı olana dek sorguya girmez."""
    archive = tmp_path / "arsiv_slow"
    archive.mkdir()
    db_path = tmp_path / "work" / "slow.db"
    db_path.parent.mkdir()

    # Geçici dosya desenleri engellenmeli
    assert is_ignored_archive_path(archive / "~$rapor.docx") is True
    assert is_ignored_archive_path(archive / "kopya.tmp") is True
    assert is_ignored_archive_path(archive / "indirme.crdownload") is True
    assert is_ignored_archive_path(archive / "AB12CD34.tmp") is True
    assert is_ignored_archive_path(archive / "gecerli_rapor.txt") is False

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.poll_interval_sec = 0.2
    watcher.stability_window_sec = 0.6
    watcher.use_native_watcher = False  # deterministik polling testi

    try:
        src = watcher.sync_allowed_roots_to_sources(engine.catalog)[0]
        tmp_part = archive / "yuklenen_rapor.part"
        tmp_part.write_text("GECICI_TASLAK_987", encoding="utf-8")
        watcher._poll_source_once(engine.catalog, src)
        assert engine.catalog.list_ingestion_queue() == []
        assert engine.catalog.search_fts5("GECICI_TASLAK_987") == []

        # Şimdi hedef ada taşındı ama içerik halen büyüyor
        final_file = archive / "tamamlanan_rapor.txt"
        final_file.write_text("Bölüm 1: İlk blok\n", encoding="utf-8")
        watcher._poll_source_once(engine.catalog, src)
        # Kararlılık penceresi dolmadan beklemeli
        assert watcher._promote_stable_items(engine.catalog) == 0
        assert engine.catalog.search_fts5("İlk blok") == []

        # Dosya büyütülür -> kararlılık penceresi sıfırlanır
        time.sleep(0.15)
        final_file.write_text("Bölüm 1: İlk blok\nBölüm 2: Kesin nihai veri ZEMIN_FINAL_555\n", encoding="utf-8")
        assert watcher._promote_stable_items(engine.catalog) == 0
        q_items = engine.catalog.list_ingestion_queue()
        assert q_items[0]["status"] == "waiting_stable"
        assert "kararlılık" in (q_items[0]["wait_reason"] or "").lower()

        # Kararlılık penceresi dolduktan sonra terfi eder ve işlenir
        time.sleep(0.75)
        assert watcher.process_pending_once() == 1
        hits = engine.catalog.search_fts5("ZEMIN_FINAL_555")
        assert len(hits) == 1
        assert hits[0].file_name == "tamamlanan_rapor.txt"
        assert engine.catalog.get_all_documents() and len(engine.catalog.get_all_documents()) == 1
    finally:
        vm.close()


def test_deney4_file_update_and_duplicate_manual_scan_single_active_version(tmp_path: Path):
    """Deney 4: Aynı dosyayı güncelle + manuel tarama + tekrar olay; tek güncel sürüm, geçmiş izlenebilir."""
    archive = tmp_path / "arsiv_v2"
    archive.mkdir()
    doc_path = archive / "sozlesme_rev.txt"
    doc_path.write_text("İlk kayıt: ALFAKANARYA11", encoding="utf-8")

    db_path = tmp_path / "work" / "v2.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05

    try:
        vm.scan_vm.run_archive_scan([archive])
        docs1 = engine.catalog.get_all_documents()
        assert len(docs1) == 1
        doc_id = docs1[0]["id"]

        # Dosyayı güncelle + manuel tarama + uzlaştırma olayı yinele
        time.sleep(0.08)
        doc_path.write_text("İkinci kayıt: ZEYTINORMAN22", encoding="utf-8")
        vm.scan_vm.run_archive_scan([archive])
        vm.scan_vm.run_archive_scan([archive])

        docs2 = engine.catalog.get_all_documents()
        assert len(docs2) == 1
        versions = engine.catalog.get_document_versions(doc_id)
        assert len(versions) == 2
        active_vers = [v for v in versions if v["is_active"]]
        assert len(active_vers) == 1
        assert active_vers[0]["version_number"] == 2

        # Eski sürüm aktif FTS ve vektör aramada çıkmamalı
        assert engine.catalog.search_fts5("ALFAKANARYA11") == []
        assert all("ALFAKANARYA11" not in h.snippet for h in engine.search_vector("ALFAKANARYA11"))
        assert len(engine.catalog.search_fts5("ZEYTINORMAN22")) >= 1
        assert any("ZEYTINORMAN22" in h.snippet for h in engine.search_vector("ZEYTINORMAN22"))
    finally:
        vm.close()


def test_explicit_reextract_bypasses_cache_and_preserves_evidence_on_failure(tmp_path: Path, monkeypatch):
    path = tmp_path / "not.txt"
    path.write_text("Korunması gereken özgün kanıt.", encoding="utf-8")
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[tmp_path]), db_path=tmp_path / "archive.db")
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    try:
        ingestion = engine.ingestion_service
        baseline = ingestion.ingest_file(path)
        doc_id, version = baseline["doc_id"], baseline["version_id"]
        extractor, method = (ingestion.structure, "extract_structured") if ingestion.structural else (ingestion.filesystem.extractor, "extract")
        original_extract = getattr(extractor, method)
        calls = []

        def failed_extract(path):
            calls.append(path)
            return ExtractionResult(str(path), FileHealthStatus.EMPTY, "Okunabilir içerik yok")

        monkeypatch.setattr(extractor, method, failed_extract)
        with pytest.raises(OSError, match="Okunabilir içerik yok"):
            ingestion.ingest_file(path, reextract=True)
        assert calls == [path]
        assert engine.catalog.get_active_document_version(doc_id)["id"] == version
        assert "özgün kanıt" in engine.catalog.read_document_range(doc_id, version_id=version)["text"]

        monkeypatch.setattr(extractor, method, original_extract)
        reprocessed = ingestion.ingest_file(path, reextract=True)
        assert reprocessed["changed"] and reprocessed["version_id"] != version
        assert "özgün kanıt" in engine.catalog.read_document_range(doc_id, version_id=version)["text"]
    finally:
        vm.close()


def test_deney5_restart_recovery_and_single_worker_lock(tmp_path: Path):
    """Deney 5: Yarım kalan iş / restart sonrası kurtarma, çift işçi kilidi ve kuyruk sıfırlama."""
    archive = tmp_path / "arsiv_rec"
    archive.mkdir()
    f1 = archive / "a.txt"
    f2 = archive / "b.txt"
    f1.write_text("Kurtarma belgesi A içeriği", encoding="utf-8")
    f2.write_text("Kurtarma belgesi B içeriği", encoding="utf-8")

    db_path = tmp_path / "work" / "rec.db"
    db_path.parent.mkdir()

    # Çökmüş süreç simülasyonu: discovery_complete=1 run + 'processing' dosya
    cat = CatalogModel(db_path)
    src = cat.upsert_archive_source(root_path=archive, source_type="local", read_only=True)
    run = cat.create_archive_run(run_kind="initial_scan", roots=[str(archive)], status="running")
    rid = run["run_id"]
    cat.update_archive_run(rid, discovery_complete=1, total_files=2, discovered_files=2)
    cat.upsert_archive_run_file(run_id=rid, file_path=str(f1.resolve()), source_id=src["source_id"], outcome="processing", stage="embed")
    cat.upsert_archive_run_file(run_id=rid, file_path=str(f2.resolve()), source_id=src["source_id"], outcome="pending", stage="queued")
    cat.enqueue_ingestion_item(
        source_id=src["source_id"],
        file_path=str(f1.resolve()),
        status="processing",
        stage="embed",
        run_id=rid,
    )
    cat.close()

    # Aynı DB üzerinde ikinci bir süreç başlatıldığında kurtarma otomatik çalışmalı
    eng1 = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(eng1)
    vm1 = MainViewModel(engine=eng1)
    vm1.archive_ops_vm.watcher.stability_window_sec = 0.05
    vm1.archive_ops_vm.watcher.reconcile_interval_sec = 60.0

    # İkinci bir instance aynı DB kilidini almaya kalkarsa reddedilmeli (tek işçi garantisi)
    eng2 = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    vm2 = MainViewModel(engine=eng2)

    try:
        st1 = vm1.start_archive_automation(run_startup_reconcile=False)
        assert st1["is_running"] is True
        assert st1["lock_conflict"] is False

        st2 = vm2.start_archive_automation(run_startup_reconcile=False)
        assert st2["is_running"] is False
        assert st2["lock_conflict"] is True
        assert "zaten etkin" in (st2["last_error"] or "")

        assert _wait_until(
            lambda: (eng1.catalog.get_archive_run(rid) or {}).get("status") == "completed",
            timeout=10.0,
        )
        done_run = eng1.catalog.get_archive_run(rid)
        assert done_run is not None
        assert done_run["total_files"] == 2
        assert done_run["succeeded_files"] == 2
        assert len(eng1.catalog.get_all_documents()) == 2
    finally:
        vm2.close()
        vm1.close()


def test_deney6_offline_unc_protection_and_multi_source_isolation(tmp_path: Path):
    """Deney 6: İki kaynaktan biri çevrimdışı kalınca eski belgeleri silinmez; geri dönünce yeniler yakalanır."""
    root_a = tmp_path / "share_a"
    root_b = tmp_path / "share_b"
    root_a.mkdir()
    root_b.mkdir()
    (root_a / "a_ilk.txt").write_text("Paylaşım A mevcut belge içeriği", encoding="utf-8")
    (root_b / "b_ilk.txt").write_text("Paylaşım B mevcut belge içeriği", encoding="utf-8")

    db_path = tmp_path / "work" / "multi.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[root_a, root_b]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05

    offline_flag = {"a_down": False}

    def _custom_online(root_str: str) -> tuple[bool, str | None]:
        if offline_flag["a_down"] and Path(root_str).resolve() == root_a.resolve():
            return False, "Ağ paylaşımına erişilemiyor (simüle çevrimdışı)"
        p = Path(root_str)
        return (True, None) if p.exists() else (False, "Klasör yok")

    watcher._is_source_online = _custom_online  # type: ignore[method-assign]

    try:
        vm.scan_vm.run_archive_scan([root_a, root_b])
        assert len(engine.catalog.get_all_documents()) == 2

        # Paylaşım A çevrimdışı oluyor; bu sırada içine yeni dosya düşüyor ve B güncelleniyor
        offline_flag["a_down"] = True
        (root_a / "a_yeni.txt").write_text("Çevrimdışıyken eklenen A belgesi", encoding="utf-8")
        (root_b / "b_yeni.txt").write_text("B paylaşımı kesintisiz devam ediyor", encoding="utf-8")

        rep1 = watcher.reconcile_sources(create_run=False)
        assert len(rep1["offline_sources"]) == 1
        assert rep1["deleted_files"] == []
        # Çevrimdışı kaynaktaki a_ilk.txt KESİNLİKLE silinmemiş olmalı
        assert any(d["file_name"] == "a_ilk.txt" for d in engine.catalog.get_all_documents())
        # B paylaşımındaki yeni belge sıraya alınıp işlenmeli
        assert str((root_b / "b_yeni.txt").resolve()) in rep1["queued_files"]
        watcher.process_pending_once()
        assert any(d["file_name"] == "b_yeni.txt" for d in engine.catalog.get_all_documents())

        # Paylaşım A tekrar bağlanınca a_yeni.txt yakalanmalı
        offline_flag["a_down"] = False
        rep2 = watcher.reconcile_sources(create_run=False)
        assert rep2["offline_sources"] == []
        assert len(rep2["reconnected_sources"]) == 1
        assert str((root_a / "a_yeni.txt").resolve()) in rep2["queued_files"]
        watcher.process_pending_once()
        assert len(engine.catalog.get_all_documents()) == 4
    finally:
        vm.close()


def test_deney7_qdrant_failure_preserves_version_and_recovers_on_retry(tmp_path: Path):
    """Deney 7: Vektör yazımı / Qdrant erişim hatasında son sağlıklı sürüm korunur, toparlanınca tamamlanır."""
    archive = tmp_path / "arsiv_fail"
    archive.mkdir()
    doc = archive / "kritik_rapor.txt"
    doc.write_text("SAĞLIKLI_SURUM_1: başlangıç metni", encoding="utf-8")

    db_path = tmp_path / "work" / "fail.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05
    watcher.require_vector_sync = True

    try:
        vm.scan_vm.run_archive_scan([archive])
        assert len(engine.search_vector("SAĞLIKLI_SURUM_1")) >= 1

        # Şimdi Qdrant yazımı bozulsun ve dosya v2 ile güncellensin
        orig_upsert = engine.vector_store.upsert_points

        def _broken_upsert(*args: Any, **kwargs: Any) -> int:
            raise RuntimeError("Qdrant bağlantısı kesildi")

        engine.vector_store.upsert_points = _broken_upsert  # type: ignore[method-assign]
        time.sleep(0.08)
        doc.write_text("ARIZALI_SURUM_2: Qdrant yokken yazıldı", encoding="utf-8")
        run = watcher.start_background_scan([archive], run_kind="file_update", wait_for_discovery=True)

        # Arka plan işçisi (tek yol) retry_wait geçişini tamamlamalı; eşzamanlı process_pending_once çağrılmaz
        assert _wait_until(
            lambda: bool(
                (qs := engine.catalog.list_ingestion_queue())
                and qs[0]["status"] == "retry_wait"
                and (engine.catalog.get_archive_run(run["run_id"]) or {}).get("retry_pending_files") == 1
            ),
            timeout=10.0,
        )

        # Eski sağlıklı sürüm 1 hem katalogda hem Qdrant'ta hala aktif olmalı!
        docs = engine.catalog.get_all_documents()
        assert len(docs) == 1
        active_before = [v for v in engine.catalog.get_document_versions(docs[0]["id"]) if v["is_active"]]
        assert len(active_before) == 1 and active_before[0]["version_number"] == 1
        assert any("SAĞLIKLI_SURUM_1" in h.snippet for h in engine.search_vector("SAĞLIKLI_SURUM_1"))
        assert all("ARIZALI_SURUM_2" not in h.snippet for h in engine.search_vector("ARIZALI_SURUM_2"))

        # Kuyrukta "Neden bekliyor?" görünür durumda retry_wait olmalı
        q = engine.catalog.list_ingestion_queue()
        assert q[0]["status"] == "retry_wait"
        assert "Qdrant" in (q[0]["wait_reason"] or "")

        # Qdrant düzelir ve kullanıcı "Tekrar dene" ister; aynı arka plan işçisinin tamamlaması beklenir
        engine.vector_store.upsert_points = orig_upsert  # type: ignore[method-assign]
        vm.archive_ops_vm.retry_queue_item(int(q[0]["id"]))
        assert _wait_until(
            lambda: (engine.catalog.get_archive_run(run["run_id"]) or {}).get("status") == "completed",
            timeout=10.0,
        )

        docs_after = engine.catalog.get_all_documents()
        active_after = [v for v in engine.catalog.get_document_versions(docs_after[0]["id"]) if v["is_active"]]
        assert len(active_after) == 1 and active_after[0]["version_number"] == 2
        assert len(engine.search_vector("ARIZALI_SURUM_2")) >= 1
        ops = vm.archive_ops_vm.get_operations_overview()
        assert ops["subsystems"]["vector_qdrant"]["vectors_ready"] is True
        run_done = engine.catalog.get_archive_run(run["run_id"])
        assert run_done is not None and run_done["status"] == "completed"
    finally:
        vm.close()


def test_vector_ready_safety_and_cross_root_isolation_and_ui_contracts(tmp_path: Path):
    """Vektör sahte-hazır engeli, aynı içerik farklı kök kaynağı, yol yalıtımı ve UI sözleşmesi."""
    # 1. Yol yalıtımı engeli (work, models, exports, db içi kök reddedilmeli)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    with pytest.raises(ValueError):
        validate_archive_root_isolation([work_dir], work_dir=work_dir)
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    with pytest.raises(ValueError):
        validate_archive_root_isolation([models_dir], models_dir=models_dir)

    # 2. Aynı içerik iki ayrı kaynakta source_id bağını korumalı; hash_fallback ve unmeasured asla hazır olmamalı
    r1 = tmp_path / "kok1"
    r2 = tmp_path / "kok2"
    r1.mkdir()
    r2.mkdir()
    (r1 / "ortak.txt").write_text("Aynı içerikli teknik şartname metni 2026.", encoding="utf-8")
    (r2 / "ortak.txt").write_text("Aynı içerikli teknik şartname metni 2026.", encoding="utf-8")

    db_path = work_dir / "cross.db"
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[r1, r2]), db_path=db_path)
    vm = MainViewModel(engine=engine)
    try:
        vm.scan_vm.run_archive_scan([r1, r2])
        docs = engine.catalog.get_all_documents()
        assert len(docs) == 2
        assert docs[0]["source_id"] != docs[1]["source_id"]

        # Ollama offline olduğu için hash_fallback kullanıldı -> KESİNLİKLE 'Vektörler hazır' dönmemeli
        ops = vm.archive_ops_vm.get_operations_overview()
        v_sub = ops["subsystems"]["vector_qdrant"]
        assert v_sub["vectors_ready"] is False
        assert v_sub["status_code"] in {"hash_fallback", "profile_mismatch"}
        assert "vektörler hazır" not in v_sub["status_label"].lower()

        # Legacy 'unmeasured' durumu asla hazır sayılmamalı (profil uyumlu olsa bile)
        engine.catalog._conn.execute("UPDATE documents SET vector_status = 'unmeasured'")
        engine.catalog._conn.commit()
        col_model = engine.vector_store.collection_embedding_model() or "stored"
        col_dim = engine.vector_store.collection_dim() or 512
        engine.vector_store.expected_embedding_model = col_model
        engine.ollama.embedding_model = col_model  # type: ignore[assignment]
        engine.runtime_profile["vector_dim"] = col_dim
        ops2 = vm.archive_ops_vm.get_operations_overview()
        assert ops2["subsystems"]["vector_qdrant"]["vectors_ready"] is False
        assert ops2["subsystems"]["vector_qdrant"]["status_code"] == "unmeasured"
        assert "ölçülmedi" in ops2["subsystems"]["vector_qdrant"]["status_label"].lower()

        # Web UI HTML/JS/CSS sözleşme kontrolü
        app = create_app(vm)
        client = TestClient(app)
        html = client.get("/").text
        assert 'data-view="archive-ops"' in html
        assert "Arşiv işlemleri" in html
        assert 'data-panel="archive-ops"' in html
        assert "Katalog / FTS5" in html
        assert "Qdrant / Embedding Profili" in html
        assert "Neden bekliyor?" in html

        # Sohbet formunda yeni ayar olmamalı
        q_start = html.index('<form id="query-form"')
        q_end = html.index("</form>", q_start)
        query_form_html = html[q_start:q_end]
        assert "scan" not in query_form_html.lower()
        assert "reconcile" not in query_form_html.lower()
        assert "watch" not in query_form_html.lower()

        js = client.get("/static/dashboard.js").text
        assert ".innerHTML=" not in js.replace(" ", "")
        assert "/api/archive/operations" in js
        assert "vektör yazımı" in js
        # Yeni ops poll işlevi /api/archive/documents çağırmamalı (opsState / refreshArchiveOperations içinde yok)
        ops_fn = js[js.index("async function refreshArchiveOperations") :]
        assert "innerHTML" not in ops_fn[:1500]
        assert "/api/archive/documents" not in ops_fn[:1200]
    finally:
        vm.close()


def test_zero_file_late_addition_and_chunk_counters(tmp_path: Path):
    """Sıfır dosyalı tarama, çalışma sırasında sonradan eklenen dosya ve vektör parça sayaçları."""
    archive = tmp_path / "empty_then_late"
    archive.mkdir()
    db_path = tmp_path / "work" / "zero_late.db"
    db_path.parent.mkdir()

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05

    try:
        # 1. Sıfır dosyalı tarama
        empty_run = watcher.start_background_scan([archive], run_kind="initial_scan", wait_for_discovery=True)
        assert empty_run["status"] == "completed"
        assert empty_run["total_files"] == 0
        assert empty_run["completion_percent"] == 100.0
        assert empty_run["success_percent"] == 0.0
        assert "0 dosya" in (empty_run.get("eta_note") or "")

        # 2. Aktif bir çalışma sırasında dosya sonradan eklendiğinde late_added_files artmalı ve parça yazımı sayılmalı
        watcher.stop()
        first_file = archive / "baslangic.txt"
        first_file.write_text("İlk keşfedilen belge içeriği", encoding="utf-8")
        src = watcher.sync_allowed_roots_to_sources(engine.catalog)[0]
        run2 = engine.catalog.create_archive_run(run_kind="initial_scan", source_id=src["source_id"], roots=[str(archive)], status="running")
        engine.catalog.update_archive_run(run2["run_id"], discovery_complete=1, total_files=1, discovered_files=1)
        engine.catalog.upsert_archive_run_file(run_id=run2["run_id"], file_path=str(first_file.resolve()), source_id=src["source_id"])
        engine.catalog.enqueue_ingestion_item(source_id=src["source_id"], file_path=str(first_file.resolve()), status="pending", stage="queued", run_id=run2["run_id"])

        late_file = archive / "sonradan_eklenen.txt"
        late_file.write_text("Tarama sırasında sonradan gelen belge içeriği", encoding="utf-8")
        watcher._ensure_run_for_watcher_file(engine.catalog, src["source_id"], str(late_file.resolve()))
        engine.catalog.enqueue_ingestion_item(source_id=src["source_id"], file_path=str(late_file.resolve()), status="pending", stage="queued", run_id=run2["run_id"])

        assert watcher.process_pending_once() == 2
        final_run = engine.catalog.get_archive_run(run2["run_id"], include_files=True)
        assert final_run is not None
        assert final_run["status"] == "completed"
        assert final_run["late_added_files"] == 1
        assert final_run["total_files"] == 2
        assert final_run["chunks_expected"] > 0
        assert final_run["chunks_written"] == final_run["chunks_expected"]
    finally:
        vm.close()


def test_partial_folder_access_preserves_inventory_across_reconcile_poll_and_discovery(tmp_path: Path):
    """Düzeltme 1: Alt klasör listeleme veya stat hatasında son sağlam envanter/vektörler korunur, eksik tarama bildirilir."""
    archive = tmp_path / "arsiv_kismi"
    healthy_dir = archive / "saglam_bolum"
    sub_dir = archive / "gizli_alt"
    healthy_dir.mkdir(parents=True)
    sub_dir.mkdir(parents=True)
    healthy_doc = healthy_dir / "ana_rapor.txt"
    sub_doc = sub_dir / "rapor_alt.txt"
    healthy_doc.write_text("Sondaj SK-01 ana zemin etüt raporu sağlama verisi.", encoding="utf-8")
    sub_doc.write_text("Sondaj SK-11 alt klasör gizli taşıyıcı tabaka raporu.", encoding="utf-8")

    db_path = tmp_path / "work" / "kismi.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05
    watcher.use_native_watcher = False
    app = create_app(vm)
    client = TestClient(app)

    try:
        # İlk temiz tarama ve ilk sağlıklı polling anlık görüntüsü
        vm.scan_vm.run_archive_scan([archive])
        watcher.sync_allowed_roots_to_sources(engine.catalog)
        sources0 = engine.catalog.list_archive_sources(active_only=True)
        assert len(sources0) == 1
        watcher._poll_source_once(engine.catalog, sources0[0])
        assert len(engine.catalog.get_all_documents()) == 2
        pts_before = engine.vector_store.total_points()
        assert pts_before >= 2
        prev_success_at = sources0[0]["last_success_scan_at"]
        assert prev_success_at is not None

        orig_scandir = os.scandir

        def _deny_subdir(path: Any = "."):
            if Path(path).resolve() == sub_dir.resolve():
                raise PermissionError(13, "Erişim engellendi", str(path))
            return orig_scandir(path)

        # 1A. Uzlaştırma sırasında gizli_alt PermissionError versin (0 yeni dosya)
        with patch("os.scandir", side_effect=_deny_subdir):
            rep = vm.archive_ops_vm.reconcile_sources()
            run_rec = engine.catalog.get_archive_run(rep["run_id"])
            assert rep["deleted_files"] == []
            assert len(rep["walk_errors"]) >= 1
            assert run_rec is not None
            assert run_rec["status"] == "completed_with_errors"
            assert run_rec["current_stage"] == "partial_access"
            assert "erişim hatası" in (run_rec.get("eta_note") or "").lower()

            src_after_rec = engine.catalog.list_archive_sources(active_only=True)[0]
            assert src_after_rec["status"] == "partial"
            assert src_after_rec["last_success_scan_at"] == prev_success_at

            # Alt klasördeki belge ve vektörleri HALA aranabilir olmalı!
            assert len(engine.catalog.get_all_documents()) == 2
            assert engine.vector_store.total_points() == pts_before
            assert any("rapor_alt.txt" in h.file_name for h in engine.search_vector("taşıyıcı tabaka raporu"))
            assert any("rapor_alt.txt" in h.file_name for h in engine.search_multi_level("taşıyıcı tabaka raporu"))

            # 1B. Polling hem alt klasör scandir hem healthy_doc stat hatasını kaydedip korumalı
            orig_stat = Path.stat

            def _deny_healthy_stat(self: Path, *args: Any, **kwargs: Any):
                if self.resolve() == healthy_doc.resolve():
                    raise PermissionError(13, "stat erişim engellendi", str(self))
                return orig_stat(self, *args, **kwargs)

            with patch.object(Path, "stat", _deny_healthy_stat):
                watcher._poll_source_once(engine.catalog, src_after_rec)
                src_after_poll = engine.catalog.list_archive_sources(active_only=True)[0]
                assert src_after_poll["status"] == "partial"
                assert "erişim" in (src_after_poll.get("last_error") or "").lower()
                assert len(engine.catalog.get_all_documents()) == 2
                snap = watcher._poll_snapshots.get(str(src_after_rec["source_id"])) or {}
                assert str(sub_doc.resolve()) in snap
                assert str(healthy_doc.resolve()) in snap

            # Manuel arka plan taraması (keşif) kısmi erişimde tamamlandı görünmemeli ve belgeleri korumalı
            bg_run = watcher.start_background_scan([archive], run_kind="initial_scan", wait_for_discovery=True)
            assert _wait_until(
                lambda: (engine.catalog.get_archive_run(bg_run["run_id"]) or {}).get("status")
                in {"completed", "completed_with_errors"},
                timeout=10.0,
            )
            bg_done = engine.catalog.get_archive_run(bg_run["run_id"])
            assert bg_done is not None
            assert bg_done["status"] == "completed_with_errors"
            assert bg_done["current_stage"] == "partial_access"
            assert engine.catalog.list_archive_sources(active_only=True)[0]["last_success_scan_at"] == prev_success_at
            assert len(engine.catalog.get_all_documents()) == 2
            assert any("rapor_alt.txt" in h.file_name for h in engine.search_multi_level("taşıyıcı tabaka raporu"))

            # ScanViewModel.run_archive_scan da walk_errors kaydetmeli
            inv_summary = vm.scan_vm.run_archive_scan([archive])
            assert len(inv_summary.get("walk_errors") or []) >= 1

            # Arayüz ve operations sözleşmesi kısmi erişimi ve durduruluyor etiketini içermeli
            ops_resp = client.get("/api/archive/operations").json()
            assert ops_resp["sources"][0]["status"] == "partial"

        js_txt = client.get("/static/dashboard.js").text
        assert "partial_access" in js_txt
        assert "Kısmi erişim" in js_txt
        assert "Durduruluyor" in js_txt

        # 1C. Erişim geri geldiğinde çift kayıt oluşmamalı ve son başarılı tarama güncellenmeli
        watcher.stop()
        time.sleep(0.08)
        rep_ok = vm.archive_ops_vm.reconcile_sources()
        assert rep_ok["walk_errors"] == []
        assert len(engine.catalog.get_all_documents()) == 2
        src_ok = engine.catalog.list_archive_sources(active_only=True)[0]
        assert src_ok["status"] == "online"
        assert src_ok["last_success_scan_at"] != prev_success_at

        # 1D. Gerçekten silinen dosya başarılı tam taramadan sonra kaldırılmalı
        sub_doc.unlink()
        rep_del = vm.archive_ops_vm.reconcile_sources()
        assert str(sub_doc.resolve()) in rep_del["deleted_files"]
        assert len(engine.catalog.get_all_documents()) == 1
        assert all("rapor_alt.txt" not in h.file_name for h in engine.search_vector("taşıyıcı tabaka raporu"))
    finally:
        vm.close()


def test_vector_version_publishing_survives_half_write_commit_error_and_post_cleanup(tmp_path: Path):
    """Düzeltme 2: Yarım Qdrant yazımı, SQLite commit hatası ve yayımlama sonrası temizlik kesintisi testi."""
    archive = tmp_path / "arsiv_surum"
    archive.mkdir()
    doc = archive / "kritik_etut.txt"
    # Birden fazla parça ve Qdrant noktası üretecek kadar metin
    v1_text = (
        "SURUM_BIR_KODU: Kadıköy Zemin Etüt İlk Sağlıklı Yayım.\n\n"
        + ("İlk sürüm sondaj değerlendirmesi ve SPT değerleri tablosu.\n" * 40)
    )
    doc.write_text(v1_text, encoding="utf-8")

    db_path = tmp_path / "work" / "version_atomic.db"
    db_path.parent.mkdir()

    def _open_vm() -> tuple[EngineModel, MainViewModel]:
        eng = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
        _mock_dense_embeddings(eng, dim=8)
        return eng, MainViewModel(engine=eng)

    def _assert_cited_search(eng: EngineModel, token: str, expected_text: str, forbidden_text: str) -> None:
        vec_hits = eng.search_vector(token, top_k=5)
        ml_hits = eng.search_multi_level(token, top_k=5)
        hyb_hits = eng.search_hybrid_rrf(token, top_k=5)
        assert any("kritik_etut.txt" in h.file_name and expected_text in h.snippet for h in vec_hits)
        assert any("kritik_etut.txt" in h.file_name for h in ml_hits)
        assert any("kritik_etut.txt" in h.file_name and expected_text in h.snippet for h in hyb_hits)
        assert all(forbidden_text not in h.snippet for h in vec_hits)
        assert all(forbidden_text not in h.content for h in ml_hits)
        assert all(forbidden_text not in h.snippet for h in hyb_hits)

    # Sürüm 1'i kalıcı olarak indeksle
    eng1, vm1 = _open_vm()
    try:
        r1 = eng1.ingestion_service.ingest_file(doc, require_vector_sync=True)
        doc_id = int(r1["doc_id"])
        v1_id = int(r1["version_id"])
        assert eng1.vector_store.total_points() >= 3

        # 2A. Yarım Qdrant yazımı (ilk nokta grubunu yazıp devamında hata üret)
        time.sleep(0.08)
        doc.write_text(
            "SURUM_IKI_YARIM: Yarım kalan bozuk güncelleme.\n\n" + ("Kesintiye uğrayan metin.\n" * 40),
            encoding="utf-8",
        )
        orig_upsert = eng1.vector_store.upsert_points

        def _half_written_upsert(points: list[dict[str, Any]], *args: Any, **kwargs: Any) -> int:
            if len(points) >= 1:
                orig_upsert(points[:1], *args, **kwargs)
            raise RuntimeError("Yarım Qdrant yazımı simülasyonu")

        eng1.vector_store.upsert_points = _half_written_upsert  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="Yarım Qdrant"):
            eng1.ingestion_service.ingest_file(doc, require_vector_sync=True)
        eng1.vector_store.upsert_points = orig_upsert  # type: ignore[method-assign]

        active_after_2a = eng1.catalog.get_active_document_version(doc_id)
        assert active_after_2a is not None and int(active_after_2a["id"]) == v1_id
        _assert_cited_search(eng1, "SURUM_BIR_KODU", "SURUM_BIR_KODU", "SURUM_IKI_YARIM")
    finally:
        vm1.close()

    # Yeniden başlatma sonrasında da sürüm 1 kaynaklı aramada bulunmalı
    eng1_re, vm1_re = _open_vm()
    try:
        _assert_cited_search(eng1_re, "SURUM_BIR_KODU", "SURUM_BIR_KODU", "SURUM_IKI_YARIM")

        # 2B. Katalog SQLite commit hatası (Qdrant v2 stage edilir ama SQLite commit patlar)
        time.sleep(0.08)
        doc.write_text(
            "SURUM_IKI_COMMIT_HATA: Katalog commit hatası alan sürüm.\n\n" + ("Commit başarısız metni.\n" * 40),
            encoding="utf-8",
        )
        orig_stage = eng1_re.ingestion_service._stage_doc_to_vector_store
        arm_commit_fail = {"armed": False}

        def _arm_after_stage(*args: Any, **kwargs: Any) -> dict[str, Any]:
            res = orig_stage(*args, **kwargs)
            arm_commit_fail["armed"] = True
            return res

        orig_commit_conn = eng1_re.catalog._commit_connection

        def _failing_commit() -> None:
            if arm_commit_fail["armed"]:
                arm_commit_fail["armed"] = False
                raise sqlite3.OperationalError("Simüle edilmiş SQLite commit kesintisi")
            orig_commit_conn()

        eng1_re.ingestion_service._stage_doc_to_vector_store = _arm_after_stage  # type: ignore[method-assign]
        eng1_re.catalog._commit_connection = _failing_commit  # type: ignore[method-assign]
        try:
            with pytest.raises(sqlite3.OperationalError, match="commit kesintisi"):
                eng1_re.ingestion_service.ingest_file(doc, require_vector_sync=True)
        finally:
            eng1_re.catalog._commit_connection = orig_commit_conn  # type: ignore[method-assign]
            eng1_re.ingestion_service._stage_doc_to_vector_store = orig_stage  # type: ignore[method-assign]

        active_after_2b = eng1_re.catalog.get_active_document_version(doc_id)
        assert active_after_2b is not None and int(active_after_2b["id"]) == v1_id
        assert eng1_re.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) >= 1
        _assert_cited_search(eng1_re, "SURUM_BIR_KODU", "SURUM_BIR_KODU", "SURUM_IKI_COMMIT_HATA")
    finally:
        vm1_re.close()

    # Yeniden başlatma sonrasında da sürüm 1 kaynaklı aramada bulunmalı
    eng2_re, vm2_re = _open_vm()
    try:
        _assert_cited_search(eng2_re, "SURUM_BIR_KODU", "SURUM_BIR_KODU", "SURUM_IKI_COMMIT_HATA")

        # 2C. SQLite commit tamamlandıktan SONRA temizlik kesintisi
        time.sleep(0.08)
        doc.write_text(
            "SURUM_UC_YAYIMLANDI: Nihai kalıcı olarak yayımlanan üçüncü sürüm.\n\n"
            + ("Yayımlanmış güncel zemin parametresi verileri.\n" * 40),
            encoding="utf-8",
        )
        orig_delete_obs = eng2_re.vector_store.delete_obsolete_doc_versions

        def _fail_cleanup(did: int, keep_vid: int) -> int:
            raise RuntimeError("Temizlik adımı kesildi (simüle)")

        eng2_re.vector_store.delete_obsolete_doc_versions = _fail_cleanup  # type: ignore[method-assign]
        r3 = eng2_re.ingestion_service.ingest_file(doc, require_vector_sync=True)
        v_final_id = int(r3["version_id"])
        assert v_final_id != v1_id

        # Sürüm kalıcı yayımlanmış, eski sürüm temizliği iş kuyruğuna yazılmış ve v1 hâlâ temizlenmemiş olmalı
        pending_cleanups = eng2_re.catalog.list_pending_vector_cleanup_jobs(doc_id=doc_id)
        assert len(pending_cleanups) >= 1
        assert pending_cleanups[0]["status"] == "failed"
        assert eng2_re.vector_store.count_doc_version_points(doc_id, v1_id) >= 1
        assert eng2_re.vector_store.count_doc_version_points(doc_id, v_final_id, active_only=True) >= 1

        # Yeniden başlatma öncesi kaynaklı aramada son yayımlanmış sürüm bulunmalı
        _assert_cited_search(eng2_re, "SURUM_UC_YAYIMLANDI", "SURUM_UC_YAYIMLANDI", "SURUM_BIR_KODU")
        eng2_re.vector_store.delete_obsolete_doc_versions = orig_delete_obs  # type: ignore[method-assign]
    finally:
        vm2_re.close()

    # Yeniden başlatma sonrasında (temizlik henüz bitmeden) son yayımlanmış sürüm bulunmalı ve tekrar çalışabilen temizlik tamamlamalı
    eng3_re, vm3_re = _open_vm()
    try:
        _assert_cited_search(eng3_re, "SURUM_UC_YAYIMLANDI", "SURUM_UC_YAYIMLANDI", "SURUM_BIR_KODU")
        cleanup_res = eng3_re.ingestion_service.run_pending_vector_cleanups()
        assert cleanup_res["cleaned"] >= 1
        assert eng3_re.catalog.list_pending_vector_cleanup_jobs(doc_id=doc_id) == []
        assert eng3_re.vector_store.count_doc_version_points(doc_id, v1_id) == 0
        assert eng3_re.vector_store.count_doc_version_points(doc_id, v_final_id, active_only=True) >= 1
        _assert_cited_search(eng3_re, "SURUM_UC_YAYIMLANDI", "SURUM_UC_YAYIMLANDI", "SURUM_BIR_KODU")
    finally:
        vm3_re.close()


def test_single_worker_ownership_stopping_409_and_two_process_lock(tmp_path: Path):
    """Düzeltme 3: 3 sn'yi aşan durdurmada 'stopping'+kilit sahipliği, 409 API çakışması ve iki gerçek süreçte kilit."""
    archive = tmp_path / "arsiv_lock"
    archive.mkdir()
    doc1 = archive / "uzun_belge.txt"
    doc1.write_text("Uzun süren OCR/embedding işlemi için örnek belge.", encoding="utf-8")

    db_path = tmp_path / "work" / "two_proc.db"
    db_path.parent.mkdir()
    repo_root = str(Path(__file__).resolve().parent.parent)
    child_env = {**os.environ, "PYTHONPATH": repo_root}

    # 3A. İşlem içi API 409 Conflict ve 3.2 sn'lik durdurma sırasında sahiplik koruma testi
    eng = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(eng)
    orig_embed = eng.ollama.embed_texts

    slept = {"done": False}

    def _slow_embed(texts: list[str], *args: Any, **kwargs: Any):
        if not slept["done"]:
            slept["done"] = True
            time.sleep(3.3)
        return orig_embed(texts, *args, **kwargs)

    eng.ollama.embed_texts = _slow_embed  # type: ignore[method-assign]
    vm = MainViewModel(engine=eng)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05
    app = create_app(vm)
    client = TestClient(app)

    try:
        run_resp = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert run_resp.status_code == 200
        run_id = run_resp.json()["run_id"]
        assert _wait_until(
            lambda: (eng.catalog.get_archive_run(run_id) or {}).get("current_stage") == "embed",
            timeout=8.0,
        )

        # Sınırlı bekleme ile stop() -> 3 sn'yi aşan yazıcı çıkmadan 'stopping' ve kilit sahipliği korunmalı
        st_stopping = watcher.stop(timeout=0.35)
        assert st_stopping["status"] == "stopping"
        assert st_stopping["is_running"] is False
        assert st_stopping["lock_owned"] is True
        assert len(st_stopping["alive_threads"]) >= 1

        # Çakışan API ve VM istekleri explicit 409 Conflict / WorkerLockConflictError dönmeli
        r_scan = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert r_scan.status_code == 409
        assert r_scan.json()["lock_conflict"] is True
        assert r_scan.json()["worker"]["status"] == "stopping"

        r_rec = client.post("/api/archive/watcher/reconcile")
        assert r_rec.status_code == 409
        assert r_rec.json()["lock_conflict"] is True

        with pytest.raises(WorkerLockConflictError):
            watcher.reconcile_sources(create_run=False)

        # Yazıcı bitince kendiliğinden stopped ve kilit serbest olmalı
        assert _wait_until(lambda: watcher.get_worker_state()["status"] == "stopped", timeout=8.0)
        assert watcher.get_worker_state()["lock_owned"] is False
    finally:
        vm.close()

    # 3B. İki ayrı işletim sistemi süreci ile aynı SQLite üzerinde kilit, 3 sn aşımı, normal kapanış ve kill testi
    proc_script = """
import os, sys, time
from pathlib import Path
from fastapi.testclient import TestClient
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.archive_watcher_service import WorkerLockConflictError
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app

mode = sys.argv[1]
archive = Path(sys.argv[2])
db_path = Path(sys.argv[3])
marker = Path(sys.argv[4])

def mock_emb(eng):
    def fake(texts, *a, **kw):
        vecs = [[0.25, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25] for _ in texts]
        eng.ollama.last_embedding_dim = 8
        eng.ollama.last_embed_model_used = eng.ollama.embedding_model
        eng.ollama.last_embed_model_digest = "sha256:testdigest006"
        return vecs, eng.ollama.embedding_model
    eng.ollama.embed_texts = fake
    eng.ollama.expected_model_digest = "sha256:testdigest006"
    eng.ollama.probe = lambda force=False: True
    eng.ollama.get_live_embedding_digest = lambda: "sha256:testdigest006"
    eng.vector_store.expected_embedding_model = eng.ollama.embedding_model
    eng.vector_store.expected_model_digest = "sha256:testdigest006"
    eng.runtime_profile["vector_dim"] = 8

eng = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
mock_emb(eng)
vm = MainViewModel(engine=eng)
w = vm.archive_ops_vm.watcher
w.stability_window_sec = 0.05
w.reconcile_interval_sec = 60.0

if mode == "slow_holder":
    orig = eng.ollama.embed_texts
    slept = {"done": False}
    probe_done = marker.parent / (marker.name + ".probe_done")
    def slow_fn(texts, *a, **kw):
        if not slept["done"]:
            slept["done"] = True
            marker.write_text("in_embed", encoding="utf-8")
            t0 = time.monotonic()
            while (time.monotonic() - t0) < 3.4 or (not probe_done.exists() and (time.monotonic() - t0) < 12.0):
                time.sleep(0.05)
        return orig(texts, *a, **kw)
    eng.ollama.embed_texts = slow_fn
    run = w.start_background_scan([archive], run_kind="initial_scan", wait_for_discovery=True)
    for _ in range(150):
        if marker.exists():
            break
        time.sleep(0.05)
    st_mid = w.stop(timeout=0.35)
    assert st_mid["status"] == "stopping" and st_mid["lock_owned"] is True, st_mid
    marker.write_text("stopping_holding", encoding="utf-8")
    # Tam durana kadar bekle (>3.4 sn)
    st_end = w.stop(timeout=15.0)
    assert st_end["status"] == "stopped" and st_end["lock_owned"] is False, st_end
    vm.close()
    print("SLOW_HOLDER_OK")
elif mode == "conflict_probe":
    st = vm.start_archive_automation(run_startup_reconcile=False)
    assert st["lock_conflict"] is True and st["is_running"] is False, st
    raised_scan = False
    try:
        w.start_background_scan([archive], run_kind="initial_scan")
    except WorkerLockConflictError:
        raised_scan = True
    assert raised_scan
    app = create_app(vm)
    r = TestClient(app).post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
    assert r.status_code == 409 and r.json()["lock_conflict"] is True, r.text
    vm.close()
    print("CONFLICT_PROBE_OK")
elif mode == "normal_takeover":
    st = vm.start_archive_automation(run_startup_reconcile=False)
    assert st["lock_conflict"] is False and st["is_running"] is True, st
    run = w.start_background_scan([archive], run_kind="reconcile", wait_for_discovery=True)
    for _ in range(200):
        cur = eng.catalog.get_archive_run(run["run_id"]) or {}
        if cur.get("status") in {"completed", "completed_with_errors"}:
            break
        time.sleep(0.05)
    assert (eng.catalog.get_archive_run(run["run_id"]) or {}).get("status") == "completed"
    vm.close()
    print("NORMAL_TAKEOVER_OK")
elif mode == "hold_until_killed":
    st = w.start_background_scan([archive], run_kind="initial_scan", wait_for_discovery=True)
    marker.write_text(st["run_id"], encoding="utf-8")
    while True:
        time.sleep(0.2)
"""

    marker1 = tmp_path / "m1.txt"
    probe_done1 = tmp_path / "m1.txt.probe_done"
    (archive / "ikinci_belge.txt").write_text("İkinci belge zorla sonlandırma kurtarma içeriği.", encoding="utf-8")
    proc1 = subprocess.Popen(
        [sys.executable, "-c", proc_script, "slow_holder", str(archive), str(db_path), str(marker1)],
        cwd=repo_root,
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert _wait_until(lambda: marker1.exists() and marker1.read_text(encoding="utf-8") == "stopping_holding", timeout=15.0)
        # Süreç 1 stopping durumundayken Süreç 2 aynı DB'de kilidi alamamalı (409 + WorkerLockConflictError)
        try:
            proc2 = subprocess.run(
                [sys.executable, "-c", proc_script, "conflict_probe", str(archive), str(db_path), str(marker1)],
                cwd=repo_root,
                env=child_env,
                capture_output=True,
                text=True,
                timeout=20,
            )
        finally:
            probe_done1.write_text("ok", encoding="utf-8")
        assert proc2.returncode == 0, f"conflict_probe failed: {proc2.stdout}\n{proc2.stderr}"
        assert "CONFLICT_PROBE_OK" in proc2.stdout

        out1, err1 = proc1.communicate(timeout=20)
        assert proc1.returncode == 0, f"slow_holder failed: {out1}\n{err1}"
        assert "SLOW_HOLDER_OK" in out1
    finally:
        if proc1.poll() is None:
            proc1.kill()
            proc1.wait(timeout=5)

    # Süreç 1 normal kapandıktan sonra Süreç 3 kilidi devralabilmeli
    proc3 = subprocess.run(
        [sys.executable, "-c", proc_script, "normal_takeover", str(archive), str(db_path), str(marker1)],
        cwd=repo_root,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc3.returncode == 0, f"normal_takeover failed: {proc3.stdout}\n{proc3.stderr}"
    assert "NORMAL_TAKEOVER_OK" in proc3.stdout

    # Zorla sonlandırma (kill): Süreç 4 kilitliyken kill edilir -> Süreç 5 kilidi devralıp kurtarmalı
    marker_kill = tmp_path / "m_kill.txt"
    proc4 = subprocess.Popen(
        [sys.executable, "-c", proc_script, "hold_until_killed", str(archive), str(db_path), str(marker_kill)],
        cwd=repo_root,
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert _wait_until(lambda: marker_kill.exists() and marker_kill.read_text(encoding="utf-8").startswith("run_"), timeout=15.0)
        proc4.kill()
        proc4.wait(timeout=10)
    finally:
        if proc4.poll() is None:
            proc4.kill()
            proc4.wait(timeout=5)

    proc5 = subprocess.run(
        [sys.executable, "-c", proc_script, "normal_takeover", str(archive), str(db_path), str(marker_kill)],
        cwd=repo_root,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc5.returncode == 0, f"post-kill takeover failed: {proc5.stdout}\n{proc5.stderr}"
    assert "NORMAL_TAKEOVER_OK" in proc5.stdout


def _mock_token_sensitive_embeddings(engine: EngineModel, dim: int = 16) -> None:
    """Anahtar kelimeye duyarlı deterministik yoğun vektör üretimi (sürüm ayrımını vektörde de doğrular)."""
    model_name = getattr(engine.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"

    def _fake_embed_texts(texts: list[str], *args: Any, **kwargs: Any) -> tuple[list[list[float]], str]:
        import re as _re
        vecs: list[list[float]] = []
        for t in texts:
            vec = [0.0] * dim
            for tok in _re.findall(r"[a-z0-9çğıöşü]+", str(t).lower()):
                slot = sum(ord(ch) for ch in tok) % dim
                vec[slot] += 1.0
            norm = sum(x * x for x in vec) ** 0.5
            if norm > 0:
                vec = [round(x / norm, 6) for x in vec]
            else:
                vec[0] = 1.0
            vecs.append(vec)
        engine.ollama.last_embedding_dim = dim
        engine.ollama.last_embed_model_used = model_name
        engine.ollama.last_embed_model_digest = "sha256:testdigest006"
        engine.ollama.last_embed_used_fallback = False
        return vecs, model_name

    engine.ollama.embed_texts = _fake_embed_texts  # type: ignore[method-assign]
    engine.ollama.expected_model_digest = "sha256:testdigest006"
    engine.ollama.probe = lambda force=False: True  # type: ignore[method-assign]
    engine.ollama.get_live_embedding_digest = lambda: "sha256:testdigest006"  # type: ignore[method-assign]
    engine.vector_store.expected_embedding_model = model_name
    engine.vector_store.expected_model_digest = "sha256:testdigest006"
    engine.runtime_profile["vector_dim"] = dim


def test_qdrant_activation_failure_update_preserves_v1_restart_and_auto_recovers(tmp_path: Path):
    """25 Kasım Kararı (Güncelleme v1->v2): activate_doc_version kesintisi, restart ve otomatik toparlanma."""
    archive = tmp_path / "arsiv_act_upd"
    archive.mkdir()
    doc_path = archive / "zemin_karar_raporu.txt"
    v1_token = "ALFAKAPILARIOTUZBES"
    v2_token = "BETAMAKINADOKSANIKI"
    doc_path.write_text(f"{v1_token}: Kadıköy zemin taşıma gücü 350 kPa.", encoding="utf-8")

    db_path = tmp_path / "work" / "act_upd.db"
    db_path.parent.mkdir()
    qdrant_path = tmp_path / "qdrant_upd"
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05
    app = create_app(vm)
    client = TestClient(app)

    try:
        scan_r = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_r.status_code == 200
        run1_id = scan_r.json()["run_id"]
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run1_id}").json() or {}).get("status") == "completed",
            timeout=12.0,
        )
        docs1 = client.get("/api/archive/documents").json()
        assert len(docs1) == 1
        doc_id = int(docs1[0]["id"])
        v1_id = int(docs1[0]["active_version_id"])
        assert docs1[0]["searchable_version_id"] == v1_id
        assert docs1[0]["vector_status"] == "synced"
        assert docs1[0]["activation_pending"] is False

        # Faz A: activate_doc_version başarısız olsun ve belge v2 ile güncellensin
        def _fail_activate(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("Qdrant etkinleştirme kesintisi (test)")

        engine.vector_store.activate_doc_version = _fail_activate  # type: ignore[method-assign]
        time.sleep(0.08)
        doc_path.write_text(f"{v2_token}: Güncel zemin taşıma gücü 900 kPa.", encoding="utf-8")
        run2 = watcher.start_background_scan([archive], run_kind="file_update", wait_for_discovery=True)
        run2_id = run2["run_id"]

        def _check_v2_pending() -> bool:
            r2 = client.get(f"/api/archive/runs/{run2_id}").json() or {}
            ops = client.get("/api/archive/operations").json() or {}
            return (
                r2.get("current_stage") == "activation_pending"
                and ops.get("active_run") is None
                and (ops.get("focus_run") or {}).get("current_stage") == "activation_pending"
            )

        assert _wait_until(_check_v2_pending, timeout=12.0)

        # Katalogda v2 active görünse bile searchable_version_id hâlâ v1 ve vector_status='activation_pending'
        docs_mid = client.get("/api/archive/documents").json()
        assert len(docs_mid) == 1
        v2_id = int(docs_mid[0]["active_version_id"])
        assert v2_id != v1_id
        assert docs_mid[0]["searchable_version_id"] == v1_id
        assert docs_mid[0]["vector_status"] == "activation_pending"
        assert docs_mid[0]["activation_pending"] is True
        assert docs_mid[0]["search_ready"] is True
        assert "etkinleştirme bekleniyor" in docs_mid[0]["vector_status_label"].lower()

        # Qdrant'ta v1 aktif kalmalı, v2 pasif (staged) durmalı
        assert engine.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) > 0
        assert engine.vector_store.count_doc_version_points(doc_id, v2_id, active_only=False) > 0
        assert engine.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True) == 0

        # Tüm arama yolları yalnızca v1 içeriğini ve v1 sürümünü döndürmeli, v2 sızmamalı
        v_hits_v1 = engine.search_vector(v1_token, top_k=5)
        assert v_hits_v1 and all(h.version_id == v1_id and v1_token in h.snippet for h in v_hits_v1)
        assert all(h.version_id != v2_id and v2_token not in h.snippet for h in engine.search_vector(v2_token, top_k=5))

        fts_v1 = engine.catalog.search_fts5(v1_token, top_k=5)
        assert fts_v1 and all(h.version_id == v1_id and v1_token in h.snippet for h in fts_v1)
        assert engine.catalog.search_fts5(v2_token, top_k=5) == []

        hyb_v1 = engine.search_hybrid_rrf(v1_token, top_k=5)
        assert hyb_v1 and all(h.version_id == v1_id and v1_token in h.snippet for h in hyb_v1)
        assert all(h.version_id != v2_id and v2_token not in h.snippet for h in engine.search_hybrid_rrf(v2_token, top_k=5))

        ml_v1 = engine.retrieval_service.search_multi_level(v1_token, top_k=5)
        assert ml_v1
        assert all(m.metadata.get("version_id") == v1_id for m in ml_v1), [(m.level, m.metadata, m.content) for m in ml_v1]
        assert any(m.level == 3 and v1_token in m.content for m in ml_v1), [(m.level, m.content) for m in ml_v1]
        assert all(v2_token not in m.content for m in ml_v1)
        ml_v2_leak = engine.retrieval_service.search_multi_level(v2_token, top_k=5)
        assert all(m.metadata.get("version_id") != v2_id and v2_token not in m.content for m in ml_v2_leak), [
            (m.level, m.metadata, m.content) for m in ml_v2_leak
        ]

        rng_v1 = engine.catalog.read_document_range(doc_id=doc_id)
        assert rng_v1 and rng_v1["found"] is True and rng_v1["version_id"] == v1_id and v1_token in rng_v1["content"]

        ans_v1 = engine.answer_question(f"{v1_token} nedir?", prefer_cloud=False)
        assert ans_v1.citations and all(c.get("version_id") == v1_id for c in ans_v1.citations), ans_v1.citations
        assert any(v1_token in str(c.get("snippet") or "") for c in ans_v1.citations)
        assert all(v2_token not in str(c.get("snippet") or "") for c in ans_v1.citations)

        # Operasyon / Durum API'leri 'etkinleştirme bekleniyor' ve vectors_ready=False göstermeli
        ops_mid = client.get("/api/archive/operations").json()
        vq_mid = ops_mid["subsystems"]["vector_qdrant"]
        assert vq_mid["vectors_ready"] is False
        assert vq_mid["status_code"] == "activation_pending"
        assert "etkinleştirme bekleniyor" in vq_mid["status_label"].lower()
        assert vq_mid["counts"]["activation_pending"] == 1
        assert ops_mid["focus_run"]["status"] == "completed_with_errors"
        assert ops_mid["focus_run"]["current_stage"] == "activation_pending"
        assert ops_mid["focus_run"]["qdrant_verified"] is False

        st_mid = client.get("/api/status").json()
        assert st_mid["vectors_ready"] is False
        assert st_mid["vector_status_code"] == "activation_pending"
        assert "etkinleştirme bekleniyor" in st_mid["vector_status_label"].lower()

        # Cached-hash tekrar çağrısı sahte 'synced' dönmemeli
        direct_ing = watcher._build_worker_ingestion(engine.catalog)
        re_res = direct_ing.ingest_file(doc_path, source_id=docs_mid[0]["source_id"])
        assert re_res["vector"]["vector_status"] == "activation_pending"
    finally:
        vm.close()

    # Faz B: Uygulama / motor yeniden açıldığında (kesinti hâlâ sürerken) v1 korunmalı ve activation_pending görünmeli
    engine2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine2)
    orig_activate = engine2.vector_store.activate_doc_version

    def _still_fail_activate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("Yeniden açılışta etkinleştirme kesintisi sürüyor")

    engine2.vector_store.activate_doc_version = _still_fail_activate  # type: ignore[method-assign]
    vm2 = MainViewModel(engine=engine2)
    vm2.archive_ops_vm.watcher.stability_window_sec = 0.05
    app2 = create_app(vm2)
    client2 = TestClient(app2)

    try:
        vm2.start_archive_automation(run_startup_reconcile=False)

        assert engine2.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) > 0
        assert engine2.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True) == 0

        assert all(h.version_id == v1_id and v1_token in h.snippet for h in engine2.search_vector(v1_token, top_k=5))
        assert engine2.catalog.search_fts5(v1_token, top_k=5)[0].version_id == v1_id
        assert engine2.catalog.search_fts5(v2_token, top_k=5) == []
        assert all(h.version_id != v2_id and v2_token not in h.snippet for h in engine2.search_hybrid_rrf(v2_token, top_k=5))
        rng_re = engine2.catalog.read_document_range(doc_id=doc_id)
        assert rng_re and rng_re["version_id"] == v1_id and v1_token in rng_re["content"]

        ops_re = client2.get("/api/archive/operations").json()
        assert ops_re["subsystems"]["vector_qdrant"]["vectors_ready"] is False
        assert ops_re["subsystems"]["vector_qdrant"]["status_code"] == "activation_pending"
        st_re = client2.get("/api/status").json()
        assert st_re["vectors_ready"] is False
        assert st_re["vector_status_code"] == "activation_pending"

        # Faz C: Kesinti kalkınca elle 'Tara' / 'Temizle' çağırmadan arka plan işçisi otomatik toparlanmalı
        engine2.vector_store.activate_doc_version = orig_activate  # type: ignore[method-assign]
        assert _wait_until(
            lambda: (
                (d := client2.get("/api/archive/documents").json()[0])["vector_status"] == "synced"
                and d["searchable_version_id"] == v2_id
                and (client2.get("/api/archive/operations").json()["subsystems"]["vector_qdrant"]["vectors_ready"] is True)
            ),
            timeout=10.0,
        )

        # Qdrant'ta yalnızca v2 aktif olmalı ve eski v1 noktaları temizlenmeli
        assert engine2.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True) > 0
        assert engine2.vector_store.count_doc_version_points(doc_id, v1_id, active_only=False) == 0

        # Tüm arama ve kaynak yolları artık v2 içeriği ile v2 sürümünü döndürmeli
        v_hits_v2 = engine2.search_vector(v2_token, top_k=5)
        assert v_hits_v2 and all(h.version_id == v2_id and v2_token in h.snippet for h in v_hits_v2)
        fts_v2 = engine2.catalog.search_fts5(v2_token, top_k=5)
        assert fts_v2 and all(h.version_id == v2_id and v2_token in h.snippet for h in fts_v2)
        assert engine2.catalog.search_fts5(v1_token, top_k=5) == []

        hyb_v2 = engine2.search_hybrid_rrf(v2_token, top_k=5)
        assert hyb_v2 and all(h.version_id == v2_id and v2_token in h.snippet for h in hyb_v2)
        ml_v2 = engine2.retrieval_service.search_multi_level(v2_token, top_k=5)
        assert ml_v2 and all(m.metadata.get("version_id") == v2_id for m in ml_v2), [(m.level, m.metadata, m.content) for m in ml_v2]
        assert any(m.level == 3 and v2_token in m.content for m in ml_v2)
        assert all(v1_token not in m.content for m in ml_v2)
        rng_v2 = engine2.catalog.read_document_range(doc_id=doc_id)
        assert rng_v2 and rng_v2["version_id"] == v2_id and v2_token in rng_v2["content"]
        ans_v2 = engine2.answer_question(f"{v2_token} nedir?", prefer_cloud=False)
        assert ans_v2.citations and all(c.get("version_id") == v2_id for c in ans_v2.citations), ans_v2.citations
        assert any(v2_token in str(c.get("snippet") or "") for c in ans_v2.citations)

        ops_final = client2.get("/api/archive/operations").json()
        assert ops_final["subsystems"]["vector_qdrant"]["vectors_ready"] is True
        assert ops_final["subsystems"]["vector_qdrant"]["status_code"] == "ready"
        assert ops_final["subsystems"]["vector_qdrant"]["counts"]["activation_pending"] == 0
        assert ops_final["focus_run"]["status"] == "completed"
        assert ops_final["focus_run"]["qdrant_verified"] is True
    finally:
        vm2.close()


def test_qdrant_activation_failure_brand_new_doc_not_ready_until_recovered(tmp_path: Path):
    """25 Kasım Kararı (İlk Kez Eklenen Belge): Etkinleştirme tamamlanana dek hazır gösterilmemeli ve aranmamalı."""
    archive = tmp_path / "arsiv_act_new"
    archive.mkdir()
    new_token = "GAMMASONDAJYETMISBES"
    (archive / "yeni_etut.txt").write_text(f"{new_token}: İlk kez eklenen sondaj raporu.", encoding="utf-8")

    db_path = tmp_path / "work" / "act_new.db"
    db_path.parent.mkdir()
    qdrant_path = tmp_path / "qdrant_new"
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine)

    def _fail_activate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("İlk belgede Qdrant etkinleştirme kesintisi")

    engine.vector_store.activate_doc_version = _fail_activate  # type: ignore[method-assign]
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05
    app = create_app(vm)
    client = TestClient(app)

    try:
        run_r = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert run_r.status_code == 200
        run_id = run_r.json()["run_id"]
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("current_stage") == "activation_pending",
            timeout=12.0,
        )

        # İlk kez eklenen belgede searchable_version_id NULL kalmalı ve search_ready False olmalı
        docs = client.get("/api/archive/documents").json()
        assert len(docs) == 1
        doc_id = int(docs[0]["id"])
        v1_id = int(docs[0]["active_version_id"])
        assert docs[0]["searchable_version_id"] is None
        assert docs[0]["vector_status"] == "activation_pending"
        assert docs[0]["activation_pending"] is True
        assert docs[0]["search_ready"] is False
        assert "etkinleştirme bekleniyor" in docs[0]["vector_status_label"].lower()

        # Qdrant'ta v1 yalnızca pasif (staged) olmalı, aktif nokta 0 olmalı
        assert engine.vector_store.count_doc_version_points(doc_id, v1_id, active_only=False) > 0
        assert engine.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) == 0

        # Arama yollarından hiçbiri henüz etkinleşmemiş belgeyi döndürmemeli
        assert engine.search_vector(new_token, top_k=5) == []
        assert engine.catalog.search_fts5(new_token, top_k=5) == []
        assert engine.search_hybrid_rrf(new_token, top_k=5) == []
        assert engine.retrieval_service.search_multi_level(new_token, top_k=5) == []
        rng = engine.catalog.read_document_range(doc_id=doc_id)
        assert rng is not None and rng["found"] is False

        # API ve UI sözleşmesi kesinlikle 'hazır' göstermemeli
        ops = client.get("/api/archive/operations").json()
        assert ops["subsystems"]["vector_qdrant"]["vectors_ready"] is False
        assert ops["subsystems"]["vector_qdrant"]["status_code"] == "activation_pending"
        assert "hazır" not in ops["subsystems"]["vector_qdrant"]["status_label"].lower()
        assert ops["subsystems"]["catalog_fts"]["ready"] is False
        assert "hazır" not in ops["subsystems"]["catalog_fts"]["status_label"].lower()
        assert "etkinleştirme bekleniyor" in ops["subsystems"]["catalog_fts"]["status_label"].lower()

        st = client.get("/api/status").json()
        assert st["vectors_ready"] is False
        assert st["vector_status_code"] == "activation_pending"
        assert "hazır" not in st["vector_status_label"].lower()

        js = client.get("/static/dashboard.js").text
        assert "Etkinleştirme bekleniyor" in js
        assert "status.vector_verification" in js
        assert "activation_pending" in js
    finally:
        vm.close()

    # Uygulama yeniden açıldıktan sonra kesinti sürerken hâlâ hazır değil -> kesinti kalkınca otomatik hazır
    engine2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine2)
    orig_activate = engine2.vector_store.activate_doc_version

    def _still_fail_activate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("Yeniden açılışta etkinleştirme kesintisi sürüyor")

    engine2.vector_store.activate_doc_version = _still_fail_activate  # type: ignore[method-assign]
    vm2 = MainViewModel(engine=engine2)
    vm2.archive_ops_vm.watcher.stability_window_sec = 0.05
    client2 = TestClient(create_app(vm2))

    try:
        vm2.start_archive_automation(run_startup_reconcile=False)
        assert engine2.search_vector(new_token, top_k=5) == []
        assert engine2.catalog.search_fts5(new_token, top_k=5) == []
        ops_re = client2.get("/api/archive/operations").json()
        assert ops_re["subsystems"]["vector_qdrant"]["vectors_ready"] is False
        assert ops_re["subsystems"]["catalog_fts"]["ready"] is False

        # Otomatik toparlanma
        engine2.vector_store.activate_doc_version = orig_activate  # type: ignore[method-assign]
        assert _wait_until(
            lambda: (
                (ops_now := client2.get("/api/archive/operations").json())["subsystems"]["vector_qdrant"]["vectors_ready"] is True
                and ops_now["subsystems"]["catalog_fts"]["ready"] is True
            ),
            timeout=10.0,
        )

        docs_ok = client2.get("/api/archive/documents").json()
        assert docs_ok[0]["searchable_version_id"] == v1_id
        assert docs_ok[0]["vector_status"] == "synced"
        assert docs_ok[0]["activation_pending"] is False
        assert docs_ok[0]["search_ready"] is True
        assert engine2.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) > 0

        assert all(h.version_id == v1_id and new_token in h.snippet for h in engine2.search_vector(new_token, top_k=5))
        assert engine2.catalog.search_fts5(new_token, top_k=5)[0].version_id == v1_id
        assert engine2.search_hybrid_rrf(new_token, top_k=5)[0].version_id == v1_id
        assert engine2.retrieval_service.search_multi_level(new_token, top_k=5)[0].metadata.get("version_id") == v1_id
        rng_ok = engine2.catalog.read_document_range(doc_id=doc_id)
        assert rng_ok and rng_ok["found"] is True and rng_ok["version_id"] == v1_id and new_token in rng_ok["content"]
        ans_ok = engine2.answer_question(f"{new_token} nedir?", prefer_cloud=False)
        assert ans_ok.citations and ans_ok.citations[0].get("version_id") == v1_id
    finally:
        vm2.close()


def _make_multichunk_v2_text(shared_phrase: str, v2_token: str) -> str:
    sections = []
    for idx in range(1, 7):
        body = (
            f"## Bölüm {idx} - {shared_phrase}\n"
            + (f"{v2_token} {shared_phrase} {shared_phrase}. " * 16)
            + "Güncel jeoteknik sondaj ve kazık yükleme analiz özeti 950 kPa."
        )
        sections.append(body)
    return "\n\n".join(sections)


def test_qdrant_activation_ack_timeout_preserves_v1_and_candidate_limit_before_recovery(tmp_path: Path):
    """Düzeltme Turu 2 (Deney 1): activate_doc_version Qdrant'ta tamamlanıp zaman aşımı dönerse."""
    archive = tmp_path / "arsiv_ack_timeout"
    archive.mkdir()
    doc_path = archive / "zemin_ack_raporu.txt"
    v1_token = "OMEGAESKIOTUZDOKUZ"
    v2_token = "SIGMAYENIALTMISDORT"
    shared_phrase = "kadikoy zemin tasima gucu sondaj raporu"
    doc_path.write_text(
        f"{v1_token} {v1_token}: {shared_phrase}. İlk onaylı taşıma gücü 320 kPa. Arşiv numarası belge kontrol kayıt notları teknik değerlendirme inceleme.",
        encoding="utf-8",
    )

    db_path = tmp_path / "work" / "ack_timeout.db"
    db_path.parent.mkdir()
    qdrant_path = tmp_path / "qdrant_ack_timeout"
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05
    client = TestClient(create_app(vm))

    try:
        scan_r = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_r.status_code == 200
        run1_id = scan_r.json()["run_id"]
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run1_id}").json() or {}).get("status") == "completed",
            timeout=12.0,
        )
        docs1 = client.get("/api/archive/documents").json()
        assert len(docs1) == 1
        doc_id = int(docs1[0]["id"])
        v1_id = int(docs1[0]["active_version_id"])
        assert docs1[0]["searchable_version_id"] == v1_id

        # Qdrant'ta gerçek yazmayı tamamla ama çağırana zaman aşımı fırlat (onay kaybı)
        orig_activate1 = engine.vector_store.activate_doc_version

        def _activate_then_timeout(d_id: int, v_id: int, **kwargs: Any) -> None:
            orig_activate1(d_id, v_id, **kwargs)
            raise TimeoutError("Qdrant yazma onayı kayboldu (zaman aşımı testi)")

        engine.vector_store.activate_doc_version = _activate_then_timeout  # type: ignore[method-assign]
        time.sleep(0.08)
        doc_path.write_text(_make_multichunk_v2_text(shared_phrase, v2_token), encoding="utf-8")
        run2 = vm.archive_ops_vm.watcher.start_background_scan([archive], run_kind="file_update", wait_for_discovery=True)
        run2_id = run2["run_id"]

        def _check_v2_pending2() -> bool:
            r2 = client.get(f"/api/archive/runs/{run2_id}").json() or {}
            ops = client.get("/api/archive/operations").json() or {}
            return (
                r2.get("current_stage") == "activation_pending"
                and ops.get("active_run") is None
                and (ops.get("focus_run") or {}).get("current_stage") == "activation_pending"
            )

        assert _wait_until(_check_v2_pending2, timeout=12.0)

        docs_mid = client.get("/api/archive/documents").json()
        v2_id = int(docs_mid[0]["active_version_id"])
        assert v2_id != v1_id
        assert docs_mid[0]["searchable_version_id"] == v1_id
        assert docs_mid[0]["vector_status"] == "activation_pending"
        assert docs_mid[0]["activation_pending"] is True

        # İki sürüm de Qdrant'ta aktif (v1 silinmemiş/pasifleştirilmemiş; v2 yazılmış ama onay kayıp)
        assert engine.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) > 0
        v2_active_cnt = engine.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True)
        assert v2_active_cnt >= 5, f"Expected multi-chunk v2 active points >= 5, got {v2_active_cnt}"

        # Ortak terimde top_k=1 (limit=3 < v2 nokta sayısı) dahi eski v1 sonucunu dışarı itmemeli
        top1_shared = engine.search_vector(shared_phrase, top_k=1)
        assert top1_shared and top1_shared[0].version_id == v1_id
        assert v1_token in top1_shared[0].snippet and v2_token not in top1_shared[0].snippet

        v_hits_v1 = engine.search_vector(v1_token, top_k=5)
        assert v_hits_v1 and all(h.version_id == v1_id and v1_token in h.snippet for h in v_hits_v1)
        assert all(h.version_id != v2_id and v2_token not in h.snippet for h in engine.search_vector(v2_token, top_k=5))

        fts_v1 = engine.catalog.search_fts5(v1_token, top_k=5)
        assert fts_v1 and all(h.version_id == v1_id and v1_token in h.snippet for h in fts_v1)
        assert engine.catalog.search_fts5(v2_token, top_k=5) == []

        hyb_shared = engine.search_hybrid_rrf(shared_phrase, top_k=1)
        assert hyb_shared and all(h.version_id == v1_id and v2_token not in h.snippet for h in hyb_shared)

        ml_shared = engine.retrieval_service.search_multi_level(shared_phrase, top_k=1)
        assert ml_shared and all(m.metadata.get("version_id") == v1_id and v2_token not in m.content for m in ml_shared)
        assert all(m.metadata.get("version_id") != v2_id and v2_token not in m.content for m in engine.retrieval_service.search_multi_level(v2_token, top_k=5))

        rng_v1 = engine.catalog.read_document_range(doc_id=doc_id)
        assert rng_v1 and rng_v1["found"] is True and rng_v1["version_id"] == v1_id and v1_token in rng_v1["content"]

        ans_v1 = engine.answer_question(f"{v1_token} nedir?", prefer_cloud=False)
        assert ans_v1.citations and all(c.get("version_id") == v1_id for c in ans_v1.citations)
        assert any(v1_token in str(c.get("snippet") or "") for c in ans_v1.citations)

        ops_mid = client.get("/api/archive/operations").json()
        assert ops_mid["subsystems"]["vector_qdrant"]["vectors_ready"] is False
        assert ops_mid["subsystems"]["vector_qdrant"]["status_code"] == "activation_pending"
    finally:
        vm.close()

    # Uygulama yeniden açıldığında kesinti hâlâ sürerken v1 korunmalı
    engine2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine2)
    orig_activate2 = engine2.vector_store.activate_doc_version

    def _still_timeout(d_id: int, v_id: int, **kwargs: Any) -> None:
        orig_activate2(d_id, v_id, **kwargs)
        raise TimeoutError("Yeniden açılışta onay zaman aşımı sürüyor")

    engine2.vector_store.activate_doc_version = _still_timeout  # type: ignore[method-assign]
    vm2 = MainViewModel(engine=engine2)
    vm2.archive_ops_vm.watcher.stability_window_sec = 0.05
    client2 = TestClient(create_app(vm2))

    try:
        vm2.start_archive_automation(run_startup_reconcile=False)

        assert engine2.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) > 0
        assert engine2.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True) >= 5
        top1_re = engine2.search_vector(shared_phrase, top_k=1)
        assert top1_re and top1_re[0].version_id == v1_id and v1_token in top1_re[0].snippet
        assert engine2.catalog.search_fts5(v2_token, top_k=5) == []
        assert client2.get("/api/archive/operations").json()["subsystems"]["vector_qdrant"]["vectors_ready"] is False

        # Kesinti kalkınca otomatik toparlanma: v2 yayımlanmalı ve v1 temizlenmeli
        engine2.vector_store.activate_doc_version = orig_activate2  # type: ignore[method-assign]
        assert _wait_until(
            lambda: (
                (d := client2.get("/api/archive/documents").json()[0])["vector_status"] == "synced"
                and d["searchable_version_id"] == v2_id
                and client2.get("/api/archive/operations").json()["subsystems"]["vector_qdrant"]["vectors_ready"] is True
            ),
            timeout=10.0,
        )
        assert engine2.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True) >= 5
        assert engine2.vector_store.count_doc_version_points(doc_id, v1_id, active_only=False) == 0

        top1_v2 = engine2.search_vector(shared_phrase, top_k=1)
        assert top1_v2 and top1_v2[0].version_id == v2_id and v2_token in top1_v2[0].snippet
        v_hits_v2 = engine2.search_vector(v2_token, top_k=5)
        assert v_hits_v2 and all(h.version_id == v2_id and v2_token in h.snippet for h in v_hits_v2)
        assert engine2.catalog.search_fts5(v1_token, top_k=5) == []
        fts_v2 = engine2.catalog.search_fts5(v2_token, top_k=5)
        assert fts_v2 and all(h.version_id == v2_id and v2_token in h.snippet for h in fts_v2)
        ml_v2 = engine2.retrieval_service.search_multi_level(v2_token, top_k=5)
        assert ml_v2 and all(m.metadata.get("version_id") == v2_id for m in ml_v2)
        ans_v2 = engine2.answer_question(f"{v2_token} nedir?", prefer_cloud=False)
        assert ans_v2.citations and all(c.get("version_id") == v2_id for c in ans_v2.citations)
    finally:
        vm2.close()


def test_sqlite_publish_commit_failure_preserves_v1_restart_and_auto_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Düzeltme Turu 2 (Deney 2): Qdrant etkinleşip SQLite mark_document_vector_activated commit hatası verirse."""
    import threading as _threading

    archive = tmp_path / "arsiv_sqlite_commit_fail"
    archive.mkdir()
    doc_path = archive / "zemin_commit_raporu.txt"
    v1_token = "KAPPAYAYINONCESIBIR"
    v2_token = "LAMBDAYAYINSONRASIIKI"
    shared_phrase = "besiktas zemin etudu yeralti suyu raporu"
    doc_path.write_text(
        f"{v1_token} {v1_token}: {shared_phrase}. Yeraltı su seviyesi 4.5 m. Arşiv numarası belge kontrol kayıt notları teknik değerlendirme inceleme.",
        encoding="utf-8",
    )

    db_path = tmp_path / "work" / "sqlite_commit_fail.db"
    db_path.parent.mkdir()
    qdrant_path = tmp_path / "qdrant_sqlite_commit_fail"

    fail_state = {"enabled": False}
    local_state = _threading.local()
    orig_mark_activated = CatalogModel.mark_document_vector_activated
    orig_commit_conn = CatalogModel._commit_connection

    def _wrapped_mark_activated(self: CatalogModel, doc_id: int, version_id: int, **kwargs: Any) -> None:
        in_scope = str(self.db_path) == str(db_path) and fail_state["enabled"]
        prev = getattr(local_state, "in_publish", False)
        if in_scope:
            local_state.in_publish = True
        try:
            return orig_mark_activated(self, doc_id, version_id, **kwargs)
        finally:
            local_state.in_publish = prev

    def _wrapped_commit(self: CatalogModel) -> None:
        if fail_state["enabled"] and str(self.db_path) == str(db_path) and getattr(local_state, "in_publish", False):
            raise sqlite3.OperationalError("database or disk is full")
        return orig_commit_conn(self)

    monkeypatch.setattr(CatalogModel, "mark_document_vector_activated", _wrapped_mark_activated)
    monkeypatch.setattr(CatalogModel, "_commit_connection", _wrapped_commit)

    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05
    client = TestClient(create_app(vm))

    try:
        scan_r = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_r.status_code == 200
        run1_id = scan_r.json()["run_id"]
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run1_id}").json() or {}).get("status") == "completed",
            timeout=12.0,
        )
        docs1 = client.get("/api/archive/documents").json()
        doc_id = int(docs1[0]["id"])
        v1_id = int(docs1[0]["active_version_id"])
        assert docs1[0]["searchable_version_id"] == v1_id

        # Qdrant'ta gerçek etkinleştirme tamamlanacak, ancak SQLite yayın commit'i disk dolu hatası verecek
        fail_state["enabled"] = True
        time.sleep(0.08)
        doc_path.write_text(_make_multichunk_v2_text(shared_phrase, v2_token), encoding="utf-8")
        run2 = vm.archive_ops_vm.watcher.start_background_scan([archive], run_kind="file_update", wait_for_discovery=True)
        run2_id = run2["run_id"]

        def _check_v2_pending3() -> bool:
            r2 = client.get(f"/api/archive/runs/{run2_id}").json() or {}
            ops = client.get("/api/archive/operations").json() or {}
            return (
                r2.get("current_stage") == "activation_pending"
                and ops.get("active_run") is None
                and (ops.get("focus_run") or {}).get("current_stage") == "activation_pending"
            )

        assert _wait_until(_check_v2_pending3, timeout=12.0)

        docs_mid = client.get("/api/archive/documents").json()
        v2_id = int(docs_mid[0]["active_version_id"])
        assert v2_id != v1_id
        assert docs_mid[0]["searchable_version_id"] == v1_id
        assert docs_mid[0]["vector_status"] == "activation_pending"
        assert docs_mid[0]["activation_pending"] is True

        # Qdrant'ta eski v1 hâlâ aktif kalmalı, v2 de aktif edilmiş durumda olmalı
        assert engine.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) > 0
        assert engine.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True) >= 5

        top1_shared = engine.search_vector(shared_phrase, top_k=1)
        assert top1_shared and top1_shared[0].version_id == v1_id
        assert v1_token in top1_shared[0].snippet and v2_token not in top1_shared[0].snippet

        assert all(h.version_id == v1_id and v1_token in h.snippet for h in engine.search_vector(v1_token, top_k=5))
        assert engine.catalog.search_fts5(v1_token, top_k=5)[0].version_id == v1_id
        assert engine.catalog.search_fts5(v2_token, top_k=5) == []
        hyb_v1 = engine.search_hybrid_rrf(shared_phrase, top_k=1)
        assert hyb_v1 and all(h.version_id == v1_id and v2_token not in h.snippet for h in hyb_v1)
        ml_v1 = engine.retrieval_service.search_multi_level(shared_phrase, top_k=1)
        assert ml_v1 and all(m.metadata.get("version_id") == v1_id and v2_token not in m.content for m in ml_v1)
        rng_v1 = engine.catalog.read_document_range(doc_id=doc_id)
        assert rng_v1 and rng_v1["version_id"] == v1_id and v1_token in rng_v1["content"]
        ans_v1 = engine.answer_question(f"{v1_token} nedir?", prefer_cloud=False)
        assert ans_v1.citations and all(c.get("version_id") == v1_id for c in ans_v1.citations)

        direct_ing = vm.archive_ops_vm.watcher._build_worker_ingestion(engine.catalog)
        re_res = direct_ing.ingest_file(doc_path, source_id=docs_mid[0]["source_id"])
        assert re_res["vector"]["vector_status"] == "activation_pending"
    finally:
        vm.close()

    # Süreç yeniden açıldığında disk dolu hatası sürerken v1 aranabilir kalmalı
    engine2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine2)
    vm2 = MainViewModel(engine=engine2)
    vm2.archive_ops_vm.watcher.stability_window_sec = 0.05
    client2 = TestClient(create_app(vm2))

    try:
        vm2.start_archive_automation(run_startup_reconcile=False)

        assert engine2.vector_store.count_doc_version_points(doc_id, v1_id, active_only=True) > 0
        top1_re = engine2.search_vector(shared_phrase, top_k=1)
        assert top1_re and top1_re[0].version_id == v1_id and v1_token in top1_re[0].snippet
        assert engine2.catalog.search_fts5(v1_token, top_k=5)[0].version_id == v1_id
        assert engine2.catalog.search_fts5(v2_token, top_k=5) == []
        assert client2.get("/api/archive/operations").json()["subsystems"]["vector_qdrant"]["vectors_ready"] is False

        # SQLite disk/commit sorunu düzelince arka plan işçisi otomatik yayımlayıp v1 noktalarını temizlemeli
        fail_state["enabled"] = False
        assert _wait_until(
            lambda: (
                (d := client2.get("/api/archive/documents").json()[0])["vector_status"] == "synced"
                and d["searchable_version_id"] == v2_id
                and client2.get("/api/archive/operations").json()["subsystems"]["vector_qdrant"]["vectors_ready"] is True
            ),
            timeout=10.0,
        )
        assert engine2.vector_store.count_doc_version_points(doc_id, v2_id, active_only=True) >= 5
        assert engine2.vector_store.count_doc_version_points(doc_id, v1_id, active_only=False) == 0

        top1_v2 = engine2.search_vector(shared_phrase, top_k=1)
        assert top1_v2 and top1_v2[0].version_id == v2_id and v2_token in top1_v2[0].snippet
        v_hits_v2 = engine2.search_vector(v2_token, top_k=5)
        assert v_hits_v2 and all(h.version_id == v2_id and v2_token in h.snippet for h in v_hits_v2)
        assert engine2.catalog.search_fts5(v1_token, top_k=5) == []
        fts_v2 = engine2.catalog.search_fts5(v2_token, top_k=5)
        assert fts_v2 and all(h.version_id == v2_id and v2_token in h.snippet for h in fts_v2)
        ml_v2 = engine2.retrieval_service.search_multi_level(v2_token, top_k=5)
        assert ml_v2 and all(m.metadata.get("version_id") == v2_id for m in ml_v2)
        rng_v2 = engine2.catalog.read_document_range(doc_id=doc_id)
        assert rng_v2 and rng_v2["version_id"] == v2_id and v2_token in rng_v2["content"]
        ans_v2 = engine2.answer_question(f"{v2_token} nedir?", prefer_cloud=False)
        assert ans_v2.citations and all(c.get("version_id") == v2_id for c in ans_v2.citations)
    finally:
        vm2.close()


def _build_same_section_markdown(
    *,
    anchor_token: str,
    neighbor_before: str,
    neighbor_mid: str,
    neighbor_after: str,
    project_code: str,
    amount_str: str,
) -> str:
    p0 = (f"{neighbor_before} Teknik şartname kapsamı proje kodu {project_code}. " * 15).strip()
    p1 = (f"{neighbor_mid} Sözleşme mali sınırı {amount_str} komşu paragraf. " * 15).strip()
    p2 = (
        f"ZEMINORTAKSORGUHEDEF kazık tasarım esasları analiz notu: {anchor_token}. "
        "Ortak taşıma kapasitesi ve yatay zemin katsayısı kontrolü. " * 8
    ).strip()
    p3 = (f"{neighbor_after} Sonraki komşu paragraf uygulama esasları. " * 15).strip()
    return f"# İstanbulzemin Geoteknik Raporu\n\n## Ortak Kazık Tasarım Bölümü\n\n{p0}\n\n{p1}\n\n{p2}\n\n{p3}\n"


def test_section_deep_read_preserves_version_id_and_profiles_across_activation_pending(tmp_path: Path):
    """Düzeltme Turu 3: Aynı bölüm başlığı + farklı komşu paragraflarla derin bölüm okuma ve profil sürüm izolasyonu."""
    from models.schemas import ResearchPlan, ResearchStrategy
    from services.retrieval_service import MultiLevelSearchResult

    archive = tmp_path / "arsiv_deep_read_v3"
    archive.mkdir()
    doc_path = archive / "kazik_tasarim_notlari.md"

    v1_tokens = ("V1ANAMETINBIR", "V1ONCEKOMSUBIR", "V1KOMSUORTABIR", "V1SONRAKOMSUBIR", "IZM-2025-101", "110.000 TL")
    v2_tokens = ("V2ANAMETINIKI", "V2ONCEKOMSUKI", "V2KOMSUORTAIKI", "V2SONRAKOMSUIKI", "IZM-2026-202", "290.000 TL")

    doc_path.write_text(
        _build_same_section_markdown(
            anchor_token="V1ANAMETINBIR",
            neighbor_before="V1ONCEKOMSUBIR",
            neighbor_mid="V1KOMSUORTABIR",
            neighbor_after="V1SONRAKOMSUBIR",
            project_code="IZM-2025-101",
            amount_str="110.000 TL",
        ),
        encoding="utf-8",
    )

    db_path = tmp_path / "work" / "deep_read_v3.db"
    db_path.parent.mkdir()
    qdrant_path = tmp_path / "qdrant_deep_read_v3"
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05
    client = TestClient(create_app(vm))

    def _run_deep_read_with_spy(target_engine: EngineModel) -> tuple[Any, list[dict[str, Any]]]:
        captured: list[dict[str, Any]] = []

        def _spy_synth(
            *,
            question: str,
            evidence_blocks: list[dict[str, Any]],
            strategy_label: str,
            doc_confidentialities: Any,
            explicit_confidential: bool,
            prefer_cloud: bool,
            task_instruction: str,
            max_blocks: int = 6,
        ) -> tuple[str, str, list[str]]:
            captured.clear()
            captured.extend(dict(b) for b in evidence_blocks)
            joined = "\n\n".join(str(b.get("content") or "") for b in evidence_blocks)
            return f"Kanıta Dayalı Sentez:\n{joined}", "local_test_spy", []

        target_engine.provider.synthesize_research_blocks = _spy_synth  # type: ignore[method-assign]
        plan = ResearchPlan(
            query="ZEMINORTAKSORGUHEDEF kazık tasarım esasları",
            strategy=ResearchStrategy.SECTION_DEEP_READ,
            max_steps=3,
        )
        res = target_engine.research_service.execute_research(plan, prefer_cloud=False)
        return res, captured

    try:
        scan_r = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_r.status_code == 200
        run1_id = scan_r.json()["run_id"]
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run1_id}").json() or {}).get("status") == "completed",
            timeout=12.0,
        )
        docs1 = client.get("/api/archive/documents").json()
        assert len(docs1) == 1
        doc_id = int(docs1[0]["id"])
        v1_id = int(docs1[0]["active_version_id"])
        assert docs1[0]["searchable_version_id"] == v1_id

        v1_secs = engine.catalog.get_sections_by_doc_id(doc_id, version_id=v1_id)
        target_sec = next(s for s in v1_secs if "Ortak Kazık" in str(s["title"]))
        shared_section_id = str(target_sec["section_id"])
        v1_chunks = engine.catalog.get_chunks_for_section(doc_id, shared_section_id, version_id=v1_id)
        assert len(v1_chunks) >= 4

        # v2 yazılırken gerçek Qdrant etkinleştirmesi tamamlanıp onay zaman aşımı (activation_pending) oluşsun
        orig_activate1 = engine.vector_store.activate_doc_version

        def _activate_then_timeout(d_id: int, v_id: int, **kwargs: Any) -> None:
            orig_activate1(d_id, v_id, **kwargs)
            raise TimeoutError("Qdrant onay zaman aşımı (Düzeltme Turu 3)")

        engine.vector_store.activate_doc_version = _activate_then_timeout  # type: ignore[method-assign]
        time.sleep(0.08)
        doc_path.write_text(
            _build_same_section_markdown(
                anchor_token="V2ANAMETINIKI",
                neighbor_before="V2ONCEKOMSUKI",
                neighbor_mid="V2KOMSUORTAIKI",
                neighbor_after="V2SONRAKOMSUIKI",
                project_code="IZM-2026-202",
                amount_str="290.000 TL",
            ),
            encoding="utf-8",
        )
        run2 = vm.archive_ops_vm.watcher.start_background_scan([archive], run_kind="file_update", wait_for_discovery=True)
        run2_id = run2["run_id"]
        assert _wait_until(
            lambda: (
                (r2 := (client.get(f"/api/archive/runs/{run2_id}").json() or {})).get("current_stage") == "activation_pending"
                and (ops := (client.get("/api/archive/operations").json() or {})).get("active_run") is None
            ),
            timeout=12.0,
        )

        docs_mid = client.get("/api/archive/documents").json()
        v2_id = int(docs_mid[0]["active_version_id"])
        assert v2_id != v1_id
        assert docs_mid[0]["searchable_version_id"] == v1_id
        assert docs_mid[0]["vector_status"] == "activation_pending"

        # Her iki sürüm de aynı section_id ile >= 4 parçaya sahip olmalı
        v2_secs = engine.catalog.get_sections_by_doc_id(doc_id, version_id=v2_id)
        v2_target_sec = next(s for s in v2_secs if "Ortak Kazık" in str(s["title"]))
        assert str(v2_target_sec["section_id"]) == shared_section_id
        v2_chunks = engine.catalog.get_chunks_for_section(doc_id, shared_section_id, version_id=v2_id)
        assert len(v2_chunks) >= 4

        # Profil üretimi (DocumentProfileService) yayın beklerken dahi v2'nin kendi parça/olgularından beslenmiş olmalı
        v2_sec_profile = engine.catalog._conn.execute(
            "SELECT * FROM section_profiles WHERE doc_id = ? AND version_id = ? AND section_id = ?",
            (doc_id, v2_id, shared_section_id),
        ).fetchone()
        assert v2_sec_profile is not None
        assert "V2ONCEKOMSUKI" in str(v2_sec_profile["summary"])
        assert all(tok not in str(v2_sec_profile["summary"]) for tok in v1_tokens)
        v2_facts = [
            str(r["fact_value"])
            for r in engine.catalog._conn.execute(
                "SELECT fact_value FROM extracted_facts WHERE doc_id = ? AND version_id = ?",
                (doc_id, v2_id),
            ).fetchall()
        ]
        assert "IZM-2026-202" in v2_facts and "IZM-2025-101" not in v2_facts
        assert any("290.000 TL" in fv for fv in v2_facts)
        assert all("110.000 TL" not in fv for fv in v2_facts)

        # Arama profilleri ise kesinti sürerken yalnız v1'i görmeli
        searchable_profs = engine.catalog.get_all_section_profiles()
        assert searchable_profs and all(p.version_id == v1_id for p in searchable_profs)
        searchable_doc_profs = engine.catalog.get_all_document_profiles()
        assert searchable_doc_profs and all(p.version_id == v1_id for p in searchable_doc_profs)
        assert engine.catalog.get_document_profile(doc_id, version_id=v2_id) is not None

        # Çok seviyeli arama + eksik version_id fallback çözümleme testi (hem Seviye 2 hem Seviye 3)
        ml_hits = engine.retrieval_service.search_multi_level(
            "ZEMINORTAKSORGUHEDEF kazık tasarım esasları",
            top_k=10,
            max_per_document=10,
        )
        assert ml_hits and all(h.version_id == v1_id for h in ml_hits)
        assert any(h.level == 2 for h in ml_hits) and any(h.level == 3 for h in ml_hits)
        for h in ml_hits:
            exp_h = engine.research_service._expand_section_context(
                h,
                query="ZEMINORTAKSORGUHEDEF kazık tasarım esasları",
            )
            assert "V1" in exp_h and all(tok not in exp_h for tok in v2_tokens), (h.level, exp_h)

        missing_vid_hit = MultiLevelSearchResult(
            level=2,
            doc_id=doc_id,
            score=1.0,
            title="Ortak Kazık Tasarım Bölümü",
            content="Özet: Ortak Kazık Tasarım Bölümü",
            file_path=str(doc_path),
            file_name=doc_path.name,
            section_id=shared_section_id,
            metadata={},
        )
        expanded_missing = engine.research_service._expand_section_context(
            missing_vid_hit,
            query="ZEMINORTAKSORGUHEDEF kazık tasarım esasları",
        )
        assert missing_vid_hit.version_id == v1_id
        assert "V1" in expanded_missing
        assert all(tok not in expanded_missing for tok in v2_tokens)

        # Faz A (Kesinti anı): Tam SECTION_DEEP_READ yolunda kanıt + yanıt + alıntı yalnız v1 içermeli
        res_mid, ev_mid = _run_deep_read_with_spy(engine)
        assert ev_mid, "Sağlayıcıya gönderilen kanıt boş olmamalı"
        assert all(b.get("version_id") == v1_id for b in ev_mid), ev_mid
        all_ev_mid = "\n".join(str(b.get("content") or "") for b in ev_mid)
        assert "V1ANAMETINBIR" in all_ev_mid
        assert "V1KOMSUORTABIR" in all_ev_mid and "V1SONRAKOMSUBIR" in all_ev_mid
        assert all(tok not in all_ev_mid for tok in v2_tokens), f"v2 kanıta sızdı: {all_ev_mid}"
        assert "V1KOMSUORTABIR" in res_mid.final_synthesis and "V1SONRAKOMSUBIR" in res_mid.final_synthesis
        assert all(tok not in res_mid.final_synthesis for tok in v2_tokens)
        assert res_mid.sources_cited and all(c.get("version_id") == v1_id for c in res_mid.sources_cited), res_mid.sources_cited
        assert all(tok not in str(c) for c in res_mid.sources_cited for tok in v2_tokens)
    finally:
        vm.close()

    # Faz B: Uygulama yeniden açıldığında kesinti sürerken kanıt ve alıntı hâlâ yalnız v1 olmalı
    engine2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    _mock_token_sensitive_embeddings(engine2)
    orig_activate2 = engine2.vector_store.activate_doc_version

    def _still_timeout(d_id: int, v_id: int, **kwargs: Any) -> None:
        orig_activate2(d_id, v_id, **kwargs)
        raise TimeoutError("Yeniden açılışta Qdrant onay zaman aşımı sürüyor")

    engine2.vector_store.activate_doc_version = _still_timeout  # type: ignore[method-assign]
    vm2 = MainViewModel(engine=engine2)
    vm2.archive_ops_vm.watcher.stability_window_sec = 0.05
    client2 = TestClient(create_app(vm2))

    try:
        vm2.start_archive_automation(run_startup_reconcile=False)

        res_re, ev_re = _run_deep_read_with_spy(engine2)
        assert ev_re and all(b.get("version_id") == v1_id for b in ev_re), ev_re
        all_ev_re = "\n".join(str(b.get("content") or "") for b in ev_re)
        assert "V1ANAMETINBIR" in all_ev_re
        assert "V1KOMSUORTABIR" in all_ev_re and "V1SONRAKOMSUBIR" in all_ev_re
        assert all(tok not in all_ev_re for tok in v2_tokens), f"Yeniden açılışta v2 sızdı: {all_ev_re}"
        assert all(tok not in res_re.final_synthesis for tok in v2_tokens)
        assert res_re.sources_cited and all(c.get("version_id") == v1_id for c in res_re.sources_cited), res_re.sources_cited
        assert all(tok not in str(c) for c in res_re.sources_cited for tok in v2_tokens)

        # Faz C: Otomatik toparlanma sonrasında yeni sorgu yalnız v2 komşu paragraflarını ve v2 alıntısını göstermeli
        engine2.vector_store.activate_doc_version = orig_activate2  # type: ignore[method-assign]
        assert _wait_until(
            lambda: (
                (d := client2.get("/api/archive/documents").json()[0])["vector_status"] == "synced"
                and d["searchable_version_id"] == v2_id
                and client2.get("/api/archive/operations").json()["subsystems"]["vector_qdrant"]["vectors_ready"] is True
            ),
            timeout=10.0,
        )

        searchable_profs_v2 = engine2.catalog.get_all_section_profiles()
        assert searchable_profs_v2 and all(p.version_id == v2_id for p in searchable_profs_v2)

        res_v2, ev_v2 = _run_deep_read_with_spy(engine2)
        assert ev_v2 and all(b.get("version_id") == v2_id for b in ev_v2), ev_v2
        all_ev_v2 = "\n".join(str(b.get("content") or "") for b in ev_v2)
        assert "V2ANAMETINIKI" in all_ev_v2
        assert "V2KOMSUORTAIKI" in all_ev_v2 and "V2SONRAKOMSUIKI" in all_ev_v2
        assert all(tok not in all_ev_v2 for tok in v1_tokens), f"Toparlanma sonrası v1 kaldı: {all_ev_v2}"
        assert "V2KOMSUORTAIKI" in res_v2.final_synthesis and "V2SONRAKOMSUIKI" in res_v2.final_synthesis
        assert all(tok not in res_v2.final_synthesis for tok in v1_tokens)
        assert res_v2.sources_cited and all(c.get("version_id") == v2_id for c in res_v2.sources_cited), res_v2.sources_cited
        assert all(tok not in str(c) for c in res_v2.sources_cited for tok in v1_tokens)
    finally:
        vm2.close()


def test_watcher_start_does_not_block_on_initial_root_walk(tmp_path: Path):
    """Sunucu açılışında _attach_watchers tüm arşivi senkron yürütüp HTTP bind'i bloklamamalı."""
    archive = tmp_path / "arsiv_hizli_acilis"
    archive.mkdir()
    (archive / "ornek.txt").write_text("Sondaj SK-1 örnek metin", encoding="utf-8")

    db_path = tmp_path / "work" / "fast_start.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine, dim=8)
    vm = MainViewModel(engine=engine)
    watcher: ArchiveWatcherService = vm.archive_ops_vm.watcher

    def _slow_walk(*args: Any, **kwargs: Any):
        time.sleep(2.5)
        return {}, [], True

    try:
        with patch.object(watcher, "_walk_root_safely", side_effect=_slow_walk):
            t0 = time.monotonic()
            st = vm.start_archive_automation(run_startup_reconcile=False)
            elapsed = time.monotonic() - t0
            assert st["status"] == "running"
            assert elapsed < 1.0
    finally:
        vm.close()






