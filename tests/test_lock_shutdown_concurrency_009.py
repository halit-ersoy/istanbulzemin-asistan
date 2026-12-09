"""İstanbulzemin AI — 009 Eşzamanlılık, SQLite Kilit Süresi, Sohbet Silme ve Güvenli Kapanış Testleri."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.archive_watcher_service import WorkerLockConflictError
from services.task_registry_service import TaskRegistryService
from services.vector_store_service import VectorStoreService
from viewmodels.main_viewmodel import MainViewModel
from viewmodels.query_viewmodel import QueryViewModel
from views.web_view import create_app


def _mock_dense_embeddings(engine: EngineModel, dim: int = 8, delay_sec: float = 0.0) -> None:
    model_name = getattr(engine.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"

    def _fake_embed_texts(texts: list[str], *args: Any, **kwargs: Any) -> tuple[list[list[float]], str]:
        if delay_sec > 0:
            time.sleep(delay_sec)
        vecs: list[list[float]] = []
        for idx, t in enumerate(texts):
            seed = sum(ord(ch) for ch in str(t)) + idx + 1
            vecs.append([round(((seed + k) % 97) / 97.0 + 0.01, 4) for k in range(dim)])
        engine.ollama.last_embedding_dim = dim
        engine.ollama.last_embed_model_used = model_name
        engine.ollama.last_embed_model_digest = "sha256:testdigest009"
        engine.ollama.last_embed_used_fallback = False
        return vecs, model_name

    engine.ollama.embed_texts = _fake_embed_texts  # type: ignore[method-assign]
    engine.ollama.expected_model_digest = "sha256:testdigest009"
    engine.ollama.probe = lambda force=False: True  # type: ignore[method-assign]
    engine.ollama.get_live_embedding_digest = lambda: "sha256:testdigest009"  # type: ignore[method-assign]
    engine.vector_store.expected_embedding_model = model_name
    engine.vector_store.expected_model_digest = "sha256:testdigest009"
    engine.runtime_profile["vector_dim"] = dim


def _wait_until(predicate, timeout: float = 10.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _write_sql_statements(statements: list[str]) -> list[str]:
    write_prefixes = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER", "BEGIN IMMEDIATE")
    hits: list[str] = []
    for stmt in statements:
        norm = " ".join(str(stmt or "").strip().split()).upper()
        if any(norm.startswith(p) for p in write_prefixes):
            hits.append(stmt.strip())
    return hits


# ---------------------------------------------------------------------------
# Bölüm 1: Salt okunur arşiv durum sorguları ve arayüz korumaları
# ---------------------------------------------------------------------------


def test_009_part1_readonly_status_endpoints_zero_writes_under_external_lock(tmp_path: Path):
    archive = tmp_path / "arsiv_ro"
    archive.mkdir()
    unpersisted = tmp_path / "arsiv_yeni_kok"
    unpersisted.mkdir()
    db_path = tmp_path / "work" / "ro_test.db"
    db_path.parent.mkdir()

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    app = create_app(vm)
    client = TestClient(app)

    # Henüz DB'ye kaydedilmemiş yeni bir kök ekle — GET sırasında yazılmadan görünmeli
    engine.security_policy.allowed_roots.append(unpersisted)

    traced_sql: list[str] = []
    engine.catalog._conn.set_trace_callback(traced_sql.append)
    ext_conn = sqlite3.connect(str(db_path), timeout=30, isolation_level=None)
    try:
        ext_conn.execute("BEGIN IMMEDIATE")

        for path in ("/api/archive/operations", "/api/archive/sources", "/api/status"):
            traced_sql.clear()
            resp = client.get(path)
            assert resp.status_code == 200, f"{path} kilit altında 200 dönmeliydi: {resp.text}"
            writes = _write_sql_statements(traced_sql)
            assert writes == [], f"{path} salt okunur olmalıydı, yazma görüldü: {writes}"

        ops = client.get("/api/archive/operations").json()
        assert "write_lock_telemetry" in ops
        assert any(s.get("unpersisted_root") for s in ops["sources"])
        assert vm.archive_ops_vm.watcher.is_running is False
    finally:
        engine.catalog._conn.set_trace_callback(None)
        try:
            ext_conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        ext_conn.close()
        vm.close()


def test_009_part1_frontend_poll_and_delete_invariants():
    root = Path(__file__).resolve().parents[1]
    js_text = (root / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")
    html_text = (root / "views" / "templates" / "index.html").read_text(encoding="utf-8")

    assert 'id="ops-refresh-meta"' in html_text
    assert "opsState" in js_text
    assert "queuedRefresh" in js_text
    assert "Son başarılı ölçüm" in js_text
    assert "deletingChatIds" in js_text
    assert "error.status===503||error.code==='database_busy'" in js_text
    assert "retryAfter" in js_text


# ---------------------------------------------------------------------------
# Bölüm 2: İndeksleme yazma kilidi süresinin düşürülmesi ve iki aşamalı yayın
# ---------------------------------------------------------------------------


def test_009_part2_lock_hold_reduced_and_concurrent_chat_delete_succeeds(tmp_path: Path):
    archive = tmp_path / "arsiv_lock"
    archive.mkdir()
    doc_file = archive / "uzun_rapor.txt"
    doc_file.write_text(
        "Başlık 1: Zemin İncelemesi\n"
        + ("Kadıköy zemin taşıma gücü 320 kPa olarak ölçüldü. " * 25)
        + "\nBaşlık 2: Sonuçlar\n"
        + ("Fore kazık soket boyu 6 metre belirlendi. " * 25),
        encoding="utf-8",
    )
    db_path = tmp_path / "work" / "lock_perf.db"
    db_path.parent.mkdir()

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine, dim=8, delay_sec=0.35)
    vm = MainViewModel(engine=engine)
    app = create_app(vm)
    client = TestClient(app)

    sess = vm.query_vm.create_chat_session(title="Kilitle Test Sohbeti")
    sid = sess["id"]

    orig_upsert = engine.vector_store.upsert_points
    qdrant_started = threading.Event()

    def _slow_upsert(points, batch_size=32, progress_callback=None):
        qdrant_started.set()
        time.sleep(0.55)
        return orig_upsert(points, batch_size=batch_size, progress_callback=progress_callback)

    engine.vector_store.upsert_points = _slow_upsert  # type: ignore[method-assign]

    ingest_res: dict[str, Any] = {}
    ingest_err: list[BaseException] = []

    def _run_ingest() -> None:
        try:
            ingest_res["out"] = engine.ingestion_service.ingest_file(doc_file)
        except BaseException as exc:  # pragma: no cover
            ingest_err.append(exc)

    t = threading.Thread(target=_run_ingest, name="test-slow-ingest")
    t.start()
    try:
        assert _wait_until(
            lambda: qdrant_started.is_set() or bool(ingest_err),
            timeout=10.0,
        ), "Qdrant upsert aşamasına ulaşılamadı"
        assert not ingest_err, f"İndeksleme hatası: {ingest_err}"
        del_t0 = time.perf_counter()
        del_resp = client.delete(f"/api/chats/{sid}")
        del_ms = (time.perf_counter() - del_t0) * 1000.0
        assert del_resp.status_code == 200, f"Aktif indeksleme sırasında silme 200 olmalıydı: {del_resp.text}"
        assert del_ms < 450.0, f"Sohbet silme bloklandı ({del_ms:.1f} ms)"

        t.join(timeout=15.0)
        assert not ingest_err, f"İndeksleme hatası: {ingest_err}"
        assert ingest_res["out"]["doc_id"] > 0
        assert ingest_res["out"]["vector"]["vector_status"] == "synced"

        tel = engine.catalog.get_write_lock_telemetry()
        assert tel["max_hold_ms"] < 250.0, (
            f"SQLite yazma kilidi hala gömme/Qdrant bekliyor olabilir: max_hold_ms={tel['max_hold_ms']}"
        )
    finally:
        t.join(timeout=2.0)
        vm.close()


def test_009_part2_multipoll_operations_progress_during_slow_qdrant_scan(tmp_path: Path):
    """Yavaş vektör yazımı sürerken birden fazla durum GET yoklamasının 0 yazmayla 200 döndüğünü ve işin ilerlediğini doğrular."""
    archive = tmp_path / "arsiv_multipoll"
    archive.mkdir()
    for i in range(3):
        (archive / f"etut_{i}.txt").write_text(
            f"Beşiktaş Zemin Sondaj Raporu #{i}: Taşıma gücü {220 + i * 25} kPa.",
            encoding="utf-8",
        )
    db_path = tmp_path / "work" / "multipoll.db"
    db_path.parent.mkdir()

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine, dim=8, delay_sec=0.05)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05
    app = create_app(vm)
    client = TestClient(app)

    orig_upsert = engine.vector_store.upsert_points

    def _slow_batch_upsert(points, batch_size=32, progress_callback=None):
        time.sleep(0.25)
        return orig_upsert(points, batch_size=batch_size, progress_callback=progress_callback)

    engine.vector_store.upsert_points = _slow_batch_upsert  # type: ignore[method-assign]
    traced_sql: list[str] = []

    try:
        scan_resp = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_resp.status_code == 200
        run_id = scan_resp.json()["run_id"]

        seen_counts: list[int] = []
        engine.catalog._conn.set_trace_callback(traced_sql.append)
        deadline = time.monotonic() + 15.0
        completed = False
        while time.monotonic() < deadline:
            traced_sql.clear()
            ops_resp = client.get("/api/archive/operations")
            assert ops_resp.status_code == 200
            assert _write_sql_statements(traced_sql) == []
            payload = ops_resp.json()
            run_obj = next((r for r in payload.get("recent_runs", []) if r.get("run_id") == run_id), None)
            if run_obj is not None:
                seen_counts.append(int(run_obj.get("processed_files") or 0))
                if run_obj.get("status") in {"completed", "completed_with_errors"}:
                    completed = True
                    break
            time.sleep(0.12)
        engine.catalog._conn.set_trace_callback(None)
        assert completed is True, f"Tarama zamanında tamamlanmadı, görülen sayılar: {seen_counts}"
        assert len(seen_counts) >= 2
        assert seen_counts[-1] == 3
        assert max(seen_counts) >= min(seen_counts)
    finally:
        engine.catalog._conn.set_trace_callback(None)
        vm.close()


def test_009_part2_failed_v2_staging_preserves_v1_and_recovery_cleans_staging(tmp_path: Path):
    archive = tmp_path / "arsiv_stage"
    archive.mkdir()
    doc_file = archive / "revizyonlu.txt"
    doc_file.write_text("Sürüm 1 zemin taşıma gücü 210 kPa.", encoding="utf-8")

    db_path = tmp_path / "work" / "stage_test.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)

    try:
        res1 = engine.ingestion_service.ingest_file(doc_file)
        assert res1["vector"]["vector_status"] == "synced"
        doc_id = int(res1["doc_id"])
        v1 = engine.catalog.get_active_document_version(doc_id)
        assert v1 is not None
        v1_id = int(v1["id"])
        doc_before = engine.catalog.get_document_by_id(doc_id)
        assert int(doc_before["searchable_version_id"]) == v1_id

        # Sürüm 2 sırasında Qdrant yazımı hata fırlatsın -> v1 korunmalı ve staging satırı temizlenmeli
        doc_file.write_text("Sürüm 2 güncellenmiş içerik 440 kPa.", encoding="utf-8")
        vector_store: VectorStoreService = engine.vector_store
        with patch.object(vector_store, "upsert_points", side_effect=RuntimeError("Simüle Qdrant hatası")):
            with pytest.raises(RuntimeError, match="Simüle Qdrant hatası"):
                engine.ingestion_service.ingest_file(doc_file)

        doc_after = engine.catalog.get_document_by_id(doc_id)
        assert int(doc_after["searchable_version_id"]) == v1_id
        active_after = engine.catalog.get_active_document_version(doc_id)
        assert int(active_after["id"]) == v1_id
        staging_left = engine.catalog._conn.execute(
            "SELECT COUNT(*) FROM document_versions WHERE doc_id = ? AND vector_status = 'staging'",
            (doc_id,),
        ).fetchone()[0]
        assert int(staging_left) == 0

        # Manuel yetim staging satırı ekleyip restart recovery temizliğini doğrula
        rec = engine.catalog.get_document_by_id(doc_id)
        assert rec is not None
        from models.schemas import ConfidentialityLevel, ExtractedChunk, FileCategory, FileHealthStatus, FileInventoryRecord
        orphan_rec = FileInventoryRecord(
            path=str(doc_file.resolve()),
            name=doc_file.name,
            extension=doc_file.suffix,
            category=FileCategory.TEXT,
            size_bytes=64,
            modified_at="2026-11-25T12:00:00Z",
            sha256="orphan_sha_009",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
        )
        stage_info = engine.catalog.stage_document_version(
            record=orphan_rec,
            chunks=[ExtractedChunk(chunk_index=0, text="Yetim parça", char_start=0, char_end=11)],
            cells=[],
        )
        assert int(stage_info["version_id"]) > 0
        rec_summary = engine.catalog.recover_interrupted_archive_runs_and_queue()
        assert rec_summary["cleaned_staging_versions"] >= 1
        assert int(engine.catalog.get_document_by_id(doc_id)["searchable_version_id"]) == v1_id
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# Bölüm 3: Sohbet silme, kilitte 503, 500 ayrımı, görev iptali ve tombstone
# ---------------------------------------------------------------------------


def test_009_part3_chat_delete_lock_503_404_500_and_tombstone_cancellation(tmp_path: Path):
    archive = tmp_path / "arsiv_chat"
    archive.mkdir()
    db_path = tmp_path / "work" / "chat_lock.db"
    db_path.parent.mkdir()

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    app = create_app(vm)
    client = TestClient(app)

    try:
        # 0) Kısa geçici kilit (~0.22s < 0.8s retry bütçesi): yeniden denemeyle 200 dönmeli
        s_short = vm.query_vm.create_chat_session(title="Kısa Kilit Sohbeti")
        sid_short = s_short["id"]
        short_conn = sqlite3.connect(str(db_path), timeout=30, isolation_level=None, check_same_thread=False)
        short_conn.execute("BEGIN IMMEDIATE")
        def _release_soon() -> None:
            time.sleep(0.22)
            try:
                short_conn.execute("ROLLBACK")
            finally:
                short_conn.close()
        rt_short = threading.Thread(target=_release_soon, daemon=True)
        rt_short.start()
        resp_short = client.delete(f"/api/chats/{sid_short}")
        rt_short.join(timeout=2.0)
        assert resp_short.status_code == 200

        # 1) Dış SQLite yazma kilidi >0.8s tutulduğunda 503 + Retry-After ve oturumun korunması
        s_busy = vm.query_vm.create_chat_session(title="Kilitte Kalan Sohbet")
        sid_busy = s_busy["id"]
        ext_conn = sqlite3.connect(str(db_path), timeout=30, isolation_level=None)
        try:
            ext_conn.execute("BEGIN IMMEDIATE")
            resp_busy = client.delete(f"/api/chats/{sid_busy}")
            assert resp_busy.status_code == 503
            assert resp_busy.headers.get("retry-after") == "2"
            body = resp_busy.json()
            assert body["error_code"] == "database_busy"
            assert body["retryable"] is True
            assert vm.query_vm.get_chat_session(sid_busy) is not None
        finally:
            ext_conn.execute("ROLLBACK")
            ext_conn.close()

        # Kilit bırakılınca ilk silme 200, ikinci sekmeden gelen yinelenen silme 404
        resp_ok = client.delete(f"/api/chats/{sid_busy}")
        assert resp_ok.status_code == 200
        resp_dup = client.delete(f"/api/chats/{sid_busy}")
        assert resp_dup.status_code == 404

        # 2) Kilit dışı SQLite hatasında sahte 503 yerine 500 dönmeli
        query_vm: QueryViewModel = vm.query_vm
        with patch.object(query_vm, "delete_chat_session", side_effect=sqlite3.DatabaseError("disk image malformed")):
            resp_err = client.delete("/api/chats/herhangi")
            assert resp_err.status_code == 500

        # 3) Aktif görev + akış iptal olayı + gecikmiş yazmanın tombstone ile engellenmesi
        s_live = vm.query_vm.create_chat_session(title="Canlı Akış Sohbeti")
        sid_live = s_live["id"]
        task_reg = TaskRegistryService(engine.catalog)
        task_id = task_reg.create_task(
            task_type="assistant",
            query="Deneme",
            session_id=sid_live,
            initial_status="running",
        )
        stream_cancel = threading.Event()
        TaskRegistryService.register_session_cancel_event(sid_live, stream_cancel)
        try:
            del_live = client.delete(f"/api/chats/{sid_live}")
            assert del_live.status_code == 200
            assert stream_cancel.is_set() is True
            task_row = task_reg.get_task(task_id)
            assert task_row is not None and task_row["status"] == "cancelled"

            # Gecikmiş stream sonu yazması silinen sohbeti geri diriltmemeli
            vm.query_vm._finalize_chat_turn(
                sid_live,
                {"answer": "Geç kalan yanıt"},
                mode="assistant",
                meta_label="test",
            )
            late = engine.catalog.append_chat_message(
                sid_live,
                role="assistant",
                content="Geç kalan yanıt",
                mode="assistant",
                meta="test",
            )
            assert late.get("ignored_deleted") is True
            assert vm.query_vm.get_chat_session(sid_live) is None
        finally:
            TaskRegistryService.unregister_session_cancel_event(sid_live, stream_cancel)
    finally:
        vm.close()


# ---------------------------------------------------------------------------
# Bölüm 4: Güvenli Kapanış (Ctrl+C), İşçi Bariyeri ve Yeniden Başlatma Toparlama
# ---------------------------------------------------------------------------


def test_009_part4_watcher_request_stop_barrier_refuses_new_work_until_writer_exits(tmp_path: Path):
    archive = tmp_path / "arsiv_barrier"
    archive.mkdir()
    f1 = archive / "yavas_belge.txt"
    f1.write_text("Zemin etüt barrier testi.", encoding="utf-8")
    db_path = tmp_path / "work" / "barrier.db"
    db_path.parent.mkdir()

    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05

    entered_writer = threading.Event()
    release_writer = threading.Event()
    from services.ingestion_service import IngestionService
    orig_ingest = IngestionService.ingest_file

    def _blocking_ingest(self_ing, path, **kwargs):
        entered_writer.set()
        release_writer.wait(timeout=8.0)
        return orig_ingest(self_ing, path, **kwargs)

    try:
        watcher.start(run_startup_reconcile=False)
        src = watcher.sync_allowed_roots_to_sources()[0]
        with patch.object(IngestionService, "ingest_file", _blocking_ingest):
            engine.catalog.enqueue_ingestion_item(
                source_id=src["source_id"],
                file_path=str(f1.resolve()),
                status="pending",
            )
            watcher._wake_event.set()
            assert entered_writer.wait(timeout=6.0), "İşçi aktif yazım aşamasına girmedi"

            watcher.request_stop()
            assert "yavas_belge.txt" in watcher.describe_active_work()
            # Kapanış isteği varken yeni tarama / uzlaştırma kabul edilmemeli
            with pytest.raises(WorkerLockConflictError):
                watcher.start_background_scan([archive])
            with pytest.raises(WorkerLockConflictError):
                watcher.reconcile_sources()
            # Etkin yazıcı bitmeden OS kilidi bırakılmamış olmalı
            assert watcher._os_lock_handle is not None

            release_writer.set()
            stopped = watcher.stop(timeout=10.0)
            assert stopped["is_running"] is False
            assert stopped["status"] == "stopped"
            assert watcher._os_lock_handle is None
    finally:
        release_writer.set()
        vm.close()


@pytest.mark.skipif(os.name != "nt", reason="Gerçek Windows Ctrl+C / SIGBREAK alt süreç doğrulaması")
def test_009_part4_windows_subprocess_single_double_ctrl_c_and_restart_recovery(tmp_path: Path):
    """Gerçek Windows alt sürecinde tek ve çift kapanış sinyali + restart toparlama doğrular."""
    root = Path(__file__).resolve().parents[1]
    py_exe = sys.executable
    archive = tmp_path / "arsiv_subproc"
    archive.mkdir()
    doc1 = archive / "alt_surec_belge.txt"
    doc1.write_text("Alibeyköy zemin sondaj raporu SP-101.", encoding="utf-8")

    db_path = tmp_path / "work" / "subproc.db"
    db_path.parent.mkdir()
    qdrant_path = tmp_path / "work" / "subproc.qdrant"

    port = _free_port()
    base_env = os.environ.copy()
    base_env.pop("PYTEST_CURRENT_TEST", None)
    base_env.update(
        {
            "ISTANBULZEMIN_SKIP_VENV_REEXEC": "1",
            "ISTANBULZEMIN_NO_BROWSER": "1",
            "ISTANBULZEMIN_AUTO_START_OLLAMA": "0",
            "ISTANBULZEMIN_VALIDATE_ROOT_ISOLATION": "0",
            "ISTANBULZEMIN_DB_PATH": str(db_path),
            "ISTANBULZEMIN_QDRANT_PATH": str(qdrant_path),
            "ISTANBULZEMIN_QDRANT_COLLECTION": "custom_subproc_009",
            "ISTANBULZEMIN_ARCHIVE_ROOTS": str(archive),
            "PYTHONUNBUFFERED": "1",
        }
    )

    # 1) Tek SIGBREAK / Ctrl+Break ile canlı main.py sürecini zarifçe kapat
    proc = subprocess.Popen(
        [py_exe, str(root / "main.py"), "--host", "127.0.0.1", "--port", str(port), "--no-browser", "--no-ollama", "--no-watcher"],
        cwd=str(root),
        env=base_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    try:
        assert _wait_until(lambda: _port_status_ok(port) or proc.poll() is not None, timeout=25.0), "main.py alt süreci hazır olmadı"
        assert proc.poll() is None, f"main.py erken kapandı ({proc.returncode}):\n{proc.stdout.read() if proc.stdout else ''}"
        proc.send_signal(signal.CTRL_BREAK_EVENT)
        out, _ = proc.communicate(timeout=20.0)
        assert proc.returncode == 0, f"Beklenmeyen çıkış kodu ({proc.returncode}):\n{out}"
        assert "Kapatma sinyali (#1" in out
        assert "Güvenli kapanış tamamlandı" in out
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5.0)

    # OS kilit dosyası temizce bırakılmış olmalı -> yeniden başlatma kilide takılmamalı
    # 2) Etkin yazıcı sürerken arka arkaya 2 kez kapanış sinyali gönderildiğinde aktif iş yarım kesilmemeli
    port2 = _free_port()
    harness = tmp_path / "double_signal_harness.py"
    harness.write_text(
        """
import os, sys, time, signal, threading
from pathlib import Path
sys.path.insert(0, r"{root}")
import main as app_main
from services.ingestion_service import IngestionService

orig_ingest = IngestionService.ingest_file
def slow_ingest(self_ing, path, **kw):
    print("WRITER_STARTED", flush=True)
    time.sleep(1.8)
    try:
        res = orig_ingest(self_ing, path, **kw)
    except BaseException as exc:
        print("WRITER_ERROR:", repr(exc), flush=True)
        raise
    print("WRITER_FINISHED", flush=True)
    return res
IngestionService.ingest_file = slow_ingest

orig_build = app_main.build_app
def patched_build_app(**kwargs):
    vm, app = orig_build(start_watcher=False, validate_roots=False)
    mdl = getattr(vm.engine.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"
    def fake_embed(texts, *a, **kw):
        vm.engine.ollama.last_embedding_dim = 8
        vm.engine.ollama.last_embed_model_used = mdl
        vm.engine.ollama.last_embed_model_digest = "sha256:testdigest009"
        vm.engine.ollama.last_embed_used_fallback = False
        return ([[0.1]*8 for _ in texts], mdl)
    vm.engine.ollama.embed_texts = fake_embed
    vm.engine.ollama.expected_model_digest = "sha256:testdigest009"
    vm.engine.ollama.probe = lambda force=False: True
    vm.engine.ollama.get_live_embedding_digest = lambda: "sha256:testdigest009"
    vm.engine.vector_store.expected_embedding_model = mdl
    vm.engine.vector_store.expected_model_digest = "sha256:testdigest009"
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.05
    watcher.start(run_startup_reconcile=False)
    src = watcher.sync_allowed_roots_to_sources()[0]
    doc_p = Path(os.environ["ISTANBULZEMIN_ARCHIVE_ROOTS"]) / "alt_surec_belge.txt"
    vm.engine.catalog.enqueue_ingestion_item(source_id=src["source_id"], file_path=str(doc_p.resolve()), status="pending")
    watcher._wake_event.set()
    return vm, app

app_main.build_app = patched_build_app
raise SystemExit(app_main.main(["--host", "127.0.0.1", "--port", str({port2}), "--no-browser", "--no-ollama", "--no-watcher"]))
""".format(root=str(root).replace("\\", "\\\\"), port2=port2),
        encoding="utf-8",
    )
    proc2 = subprocess.Popen(
        [py_exe, str(harness)],
        cwd=str(root),
        env=base_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    lines: list[str] = []
    writer_started = threading.Event()

    def _reader() -> None:
        assert proc2.stdout is not None
        for ln in proc2.stdout:
            lines.append(ln.rstrip("\r\n"))
            if "WRITER_STARTED" in ln:
                writer_started.set()

    rt = threading.Thread(target=_reader, daemon=True)
    rt.start()
    try:
        assert _wait_until(
            lambda: (writer_started.is_set() and _port_status_ok(port2)) or proc2.poll() is not None,
            timeout=25.0,
        ), "Yazıcı ve sunucu birlikte hazır olmadı:\n" + "\n".join(lines)
        assert proc2.poll() is None, f"Alt süreç erken kapandı ({proc2.returncode}):\n" + "\n".join(lines)
        proc2.send_signal(signal.CTRL_BREAK_EVENT)
        time.sleep(0.2)
        proc2.send_signal(signal.CTRL_BREAK_EVENT)
        rc2 = proc2.wait(timeout=25.0)
        rt.join(timeout=5.0)
        joined = "\n".join(lines)
        assert rc2 == 0, f"Çift sinyal çıkışı hatalı ({rc2}):\n{joined}"
        assert "Kapatma sinyali (#1" in joined
        assert "İkinci kapatma sinyali (#2" in joined
        assert "zorla kesme uygulanmıyor" in joined
        assert "WRITER_FINISHED" in joined
        assert "Güvenli kapanış tamamlandı" in joined
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.communicate(timeout=5.0)

    # 3) Kapanış sonrası aynı DB üzerinde yarım kalmış iş/staging bırakılırsa yeniden başlatma toparlamalı
    cat = CatalogModel(db_path=db_path)
    try:
        cat._conn.execute(
            """
            INSERT INTO archive_runs (run_id, run_kind, status, discovery_complete, started_at, updated_at)
            VALUES ('run_crash_009', 'reconcile', 'discovering', 0, '2026-11-25T10:00:00Z', '2026-11-25T10:00:00Z')
            """
        )
        cat._conn.commit()
    finally:
        cat.close()

    vm_restart = MainViewModel(allowed_roots=[archive], db_path=db_path, qdrant_path=qdrant_path, collection_name="custom_subproc_009")
    try:
        rec = vm_restart.archive_ops_vm.watcher.start(run_startup_reconcile=False)
        assert rec["is_running"] is True
        run_row = vm_restart.engine.catalog.get_archive_run("run_crash_009")
        assert run_row is not None and run_row["status"] == "interrupted"
    finally:
        vm_restart.close()


def _port_status_ok(port: int) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1.0) as r:
            return r.status == 200
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Bölüm 5: İsteğe bağlı harici Qdrant URL modu
# ---------------------------------------------------------------------------


def test_009_part5_vector_store_supports_external_qdrant_url_and_rejects_unsafe_url(tmp_path: Path):
    with pytest.raises(ValueError):
        VectorStoreService(db_path=tmp_path / "u.db", qdrant_url="https://user:pass@example.com:6333")

    class _FakeRemoteQdrant:
        def __init__(self, url: str, timeout: float = 10.0) -> None:
            self.url = url
        def get_collections(self):
            class _Resp:
                collections = []
            return _Resp()

    with patch("services.vector_store_service.QdrantClient", _FakeRemoteQdrant):
        vs = VectorStoreService(db_path=tmp_path / "r.db", qdrant_url="http://127.0.0.1:6333")
        assert vs.enabled is True
        assert vs.mode == "remote"
        assert vs.qdrant_url == "http://127.0.0.1:6333"


# ---------------------------------------------------------------------------
# Bölüm 6: İki bağımsız SQLite bağlantısında silme ve gecikmiş yazma çakışması
# ---------------------------------------------------------------------------


def test_009_part6_two_connection_deleted_chat_resurrection_prevented_both_orderings(tmp_path: Path):
    db_path = tmp_path / "chat_two_conn.db"
    conn_a = CatalogModel(db_path=db_path)
    conn_b = CatalogModel(db_path=db_path)
    try:
        other = conn_a.create_chat_session(title="Aktif Diğer Sohbet")
        other_id = other["id"]

        # Sıralama 1: append_chat_message BEGIN IMMEDIATE öncesinde beklerken conn_b delete tamamlanır
        s1 = conn_a.create_chat_session(title="Sıralama 1 Sohbet")
        sid1 = s1["id"]
        conn_a.append_chat_message(sid1, "user", "İlk mesaj")

        orig_atomic = conn_a.atomic
        entered_atomic = threading.Event()
        allow_atomic = threading.Event()

        def _paused_atomic(label: str = "tx"):
            if label == "append_chat_message" and not entered_atomic.is_set():
                entered_atomic.set()
                allow_atomic.wait(timeout=5.0)
            return orig_atomic(label=label)

        conn_a.atomic = _paused_atomic  # type: ignore[method-assign]
        res1: dict[str, Any] = {}
        t1 = threading.Thread(
            target=lambda: res1.setdefault("out", conn_a.append_chat_message(sid1, "assistant", "Geciken mesaj")),
            name="test-chat-order1",
        )
        t1.start()
        assert entered_atomic.wait(timeout=5.0)
        assert conn_b.delete_chat_session(sid1, retry_budget_sec=0.8) is True
        allow_atomic.set()
        t1.join(timeout=5.0)
        conn_a.atomic = orig_atomic  # type: ignore[method-assign]
        assert res1["out"].get("ignored_deleted") is True

        # Sıralama 2: append_chat_message BEGIN IMMEDIATE alıp transaction içinde beklerken delete yarışır
        s2 = conn_a.create_chat_session(title="Sıralama 2 Sohbet")
        sid2 = s2["id"]
        conn_a.append_chat_message(sid2, "user", "İlk mesaj 2")

        trace_hit = threading.Event()
        release_trace = threading.Event()

        def _trace_inside_tx(sql: str) -> None:
            if "FROM chat_sessions" in sql and not trace_hit.is_set():
                trace_hit.set()
                release_trace.wait(timeout=0.35)

        conn_a._conn.set_trace_callback(_trace_inside_tx)
        del_result: dict[str, Any] = {}
        t2_write = threading.Thread(
            target=lambda: conn_a.append_chat_message(sid2, "assistant", "Kilidi kısa tutan yazma"),
            name="test-chat-order2-write",
        )
        t2_write.start()
        assert trace_hit.wait(timeout=5.0)
        t2_del = threading.Thread(
            target=lambda: del_result.setdefault("ok", conn_b.delete_chat_session(sid2, retry_budget_sec=1.2)),
            name="test-chat-order2-del",
        )
        t2_del.start()
        time.sleep(0.15)
        release_trace.set()
        t2_write.join(timeout=5.0)
        t2_del.join(timeout=5.0)
        conn_a._conn.set_trace_callback(None)
        assert del_result.get("ok") is True

        # Açık session_id ile create_chat_session iki bağlantıda yarışsa bile silinmiş oturum dirilmemeli
        s3 = conn_a.create_chat_session(title="Sıralama 3 Explicit Create")
        sid3 = s3["id"]
        hit_create = threading.Event()
        rel_create = threading.Event()

        def _paused_create_atomic(label: str = "tx"):
            if label == "create_chat_session" and not hit_create.is_set():
                hit_create.set()
                rel_create.wait(timeout=5.0)
            return orig_atomic(label=label)

        conn_a.atomic = _paused_create_atomic  # type: ignore[method-assign]
        res3: dict[str, Any] = {}
        t3 = threading.Thread(
            target=lambda: res3.setdefault("out", conn_a.create_chat_session(session_id=sid3, title="Diriltme")),
            name="test-chat-order3-create",
        )
        t3.start()
        assert hit_create.wait(timeout=5.0)
        assert conn_b.delete_chat_session(sid3, retry_budget_sec=0.8) is True
        rel_create.set()
        t3.join(timeout=5.0)
        conn_a.atomic = orig_atomic  # type: ignore[method-assign]
        assert res3["out"].get("ignored_deleted") is True

        # Veritabanı düzeyi trigger doğrudan ham INSERT denemelerini de engellemeli
        raw = sqlite3.connect(str(db_path), timeout=10)
        try:
            for sid in (sid1, sid2, sid3):
                assert raw.execute("SELECT COUNT(*) FROM deleted_chat_sessions WHERE session_id = ?", (sid,)).fetchone()[0] == 1
                assert raw.execute("SELECT COUNT(*) FROM chat_sessions WHERE id = ?", (sid,)).fetchone()[0] == 0
                assert raw.execute("SELECT COUNT(*) FROM chat_messages WHERE session_id = ?", (sid,)).fetchone()[0] == 0

            with pytest.raises(sqlite3.IntegrityError, match="deleted_chat_session_tombstone"):
                raw.execute(
                    "INSERT INTO chat_sessions (id, title, title_source, title_locked, mode, created_at, updated_at) VALUES (?, 'X', 'user', 1, 'assistant', '2026-01-01', '2026-01-01')",
                    (sid1,),
                )
            with pytest.raises(sqlite3.IntegrityError, match="deleted_chat_session_tombstone"):
                raw.execute(
                    "INSERT INTO chat_messages (session_id, role, content, created_at) VALUES (?, 'assistant', 'Y', '2026-01-01')",
                    (sid1,),
                )
        finally:
            raw.close()

        # Diğer sohbetler etkilenmeden yazılabilmeli
        ok_msg = conn_a.append_chat_message(other_id, "user", "Diğer oturuma normal mesaj")
        assert ok_msg.get("id") and ok_msg.get("ignored_deleted") is None
        assert len(conn_b.get_chat_session(other_id)["messages"]) == 1
    finally:
        conn_a.close()
        conn_b.close()


# ---------------------------------------------------------------------------
# Bölüm 7: Qdrant staging yazımı sonrası süreç kesintisi ve ertelenmiş kurtarma
# ---------------------------------------------------------------------------


def test_009_part7_subprocess_qdrant_staging_crash_recovery_initial_and_revision(tmp_path: Path):
    root = Path(__file__).resolve().parents[1]
    py_exe = sys.executable

    helper_script = tmp_path / "qdrant_crash_driver.py"
    helper_script.write_text(
        """
import json
import os
import sqlite3
import sys
from pathlib import Path

root = Path({root!r})
if str(root) not in sys.path:
    sys.path.insert(0, str(root))

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy


def build_engine(db_path: Path, qdrant_path: Path, archive: Path, *, qdrant_url: str | None = None):
    if qdrant_url:
        os.environ["ISTANBULZEMIN_QDRANT_URL"] = qdrant_url
    else:
        os.environ.pop("ISTANBULZEMIN_QDRANT_URL", None)
    eng = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_path,
    )
    mdl = getattr(eng.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"

    def _embed(texts, *a, **kw):
        vecs = [[0.15 + ((i + k) % 7) * 0.05 for k in range(8)] for i, _ in enumerate(texts)]
        eng.ollama.last_embedding_dim = 8
        eng.ollama.last_embed_model_used = mdl
        eng.ollama.last_embed_model_digest = "sha256:crash009"
        eng.ollama.last_embed_used_fallback = False
        return vecs, mdl

    eng.ollama.embed_texts = _embed
    eng.ollama.expected_model_digest = "sha256:crash009"
    eng.ollama.probe = lambda force=False: True
    eng.ollama.get_live_embedding_digest = lambda: "sha256:crash009"
    eng.vector_store.expected_embedding_model = mdl
    eng.vector_store.expected_model_digest = "sha256:crash009"
    eng.runtime_profile["vector_dim"] = 8
    return eng


mode = sys.argv[1]
db_p = Path(sys.argv[2])
qd_p = Path(sys.argv[3])
arch_p = Path(sys.argv[4])
doc_p = Path(sys.argv[5])

if mode == "publish":
    eng = build_engine(db_p, qd_p, arch_p)
    res = eng.ingestion_service.ingest_file(doc_p)
    print(json.dumps({{"doc_id": res["doc_id"], "version_id": res["version_id"], "points": res["vector"]["written_points"]}}))
    eng.catalog.close()
elif mode == "stage_then_crash":
    eng = build_engine(db_p, qd_p, arch_p)
    orig_stage = eng.ingestion_service._stage_doc_to_vector_store

    def _crash(*a, **kw):
        orig_stage(*a, **kw)
        os._exit(42)

    eng.ingestion_service._stage_doc_to_vector_store = _crash
    eng.ingestion_service.ingest_file(doc_p)
elif mode == "recover_qdrant_down":
    dead_port = int(sys.argv[6])
    eng = build_engine(db_p, qd_p, arch_p, qdrant_url=f"http://127.0.0.1:{{dead_port}}")
    assert eng.vector_store.enabled is False
    rec = eng.catalog.recover_interrupted_archive_runs_and_queue()
    pending = eng.catalog.list_pending_staged_vector_cleanups()
    vers = [dict(r) for r in eng.catalog._conn.execute("SELECT id, version_number, is_active, vector_status FROM document_versions ORDER BY id").fetchall()]
    docs = [dict(r) for r in eng.catalog._conn.execute("SELECT id, is_indexed, searchable_version_id, vector_status FROM documents").fetchall()]
    eng.catalog.close()
    print(json.dumps({{"rec": rec, "pending": pending, "versions": vers, "docs": docs}}))
elif mode == "reopen_qdrant_up":
    eng = build_engine(db_p, qd_p, arch_p)
    assert eng.vector_store.enabled is True
    rec = eng.catalog.recover_interrupted_archive_runs_and_queue()
    cleanup_pass = eng.ingestion_service.run_pending_vector_cleanups()
    pending = eng.catalog.list_pending_staged_vector_cleanups()
    all_jobs = [dict(r) for r in eng.catalog._conn.execute("SELECT doc_id, version_id, collection_name, status FROM staged_vector_cleanups ORDER BY id").fetchall()]
    v1_pts = eng.vector_store.count_doc_version_points(1, 1)
    v2_pts = eng.vector_store.count_doc_version_points(1, 2)
    tot_pts = eng.vector_store.total_points()
    vers = [dict(r) for r in eng.catalog._conn.execute("SELECT id, version_number, is_active, vector_status FROM document_versions ORDER BY id").fetchall()]
    eng.catalog.close()
    print(json.dumps({{
        "rec": rec,
        "cleanup_pass": cleanup_pass,
        "pending": pending,
        "jobs": all_jobs,
        "v1_pts": v1_pts,
        "v2_pts": v2_pts,
        "total_pts": tot_pts,
        "versions": vers,
    }}))
""".format(root=str(root)),
        encoding="utf-8",
    )

    def _run_step(args: list[str], expected_rc: int = 0) -> dict[str, Any]:
        proc = subprocess.run(
            [py_exe, str(helper_script), *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        assert proc.returncode == expected_rc, f"rc={proc.returncode} != {expected_rc}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        if expected_rc != 0:
            return {}
        last_line = [ln for ln in proc.stdout.splitlines() if ln.strip()][-1]
        return json.loads(last_line)

    dead_port = _free_port()

    # Senaryo A: İlk belge (v1) staging Qdrant yazımı sonrası os._exit(42)
    arch_a = tmp_path / "arch_initial"
    arch_a.mkdir()
    doc_a = arch_a / "ilk_belge.txt"
    doc_a.write_text("Bölüm 1\nTemel derinliği 3.5 m olarak belirlendi.\n", encoding="utf-8")
    db_a = tmp_path / "initial_crash.db"
    qd_a = tmp_path / "initial_crash.qdrant"

    _run_step(["stage_then_crash", str(db_a), str(qd_a), str(arch_a), str(doc_a)], expected_rc=42)

    # Açılış 1: Qdrant erişilemiyorken kurtarma -> SQLite temizlenmeli ama silinecek sürüm+koleksiyon kalıcı kalmalı
    step_a1 = _run_step(["recover_qdrant_down", str(db_a), str(qd_a), str(arch_a), str(doc_a), str(dead_port)])
    assert step_a1["rec"]["cleaned_staging_versions"] == 1
    assert step_a1["rec"]["pending_staged_vector_cleanups"] == 1
    assert step_a1["versions"] == []
    assert step_a1["docs"] == []
    assert len(step_a1["pending"]) == 1
    assert step_a1["pending"][0]["doc_id"] == 1
    assert step_a1["pending"][0]["version_id"] == 1
    assert step_a1["pending"][0]["collection_name"].endswith("_d8")

    # Dosyayı hiç yeniden indekslemeden (hatta silinse bile) 2. açılışta Qdrant erişilebilir olunca temizlenmeli
    doc_a.unlink()
    step_a2 = _run_step(["reopen_qdrant_up", str(db_a), str(qd_a), str(arch_a), str(doc_a)])
    assert step_a2["v1_pts"] == 0
    assert step_a2["total_pts"] == 0
    assert step_a2["pending"] == []
    assert step_a2["jobs"][0]["status"] == "completed"

    # 3. açılış idempotent olmalı
    step_a3 = _run_step(["reopen_qdrant_up", str(db_a), str(qd_a), str(arch_a), str(doc_a)])
    assert step_a3["rec"]["cleaned_staging_versions"] == 0
    assert step_a3["rec"]["cleaned_staged_vectors"] == 0
    assert step_a3["cleanup_pass"]["cleaned"] == 0
    assert step_a3["total_pts"] == 0

    # Senaryo B: Yayımlanmış v1 varken revizyon v2 staging Qdrant yazımı sonrası os._exit(42)
    arch_b = tmp_path / "arch_rev"
    arch_b.mkdir()
    doc_b = arch_b / "revizyon_belge.txt"
    doc_b.write_text("Bölüm 1\nTaşıma gücü 280 kPa.\n", encoding="utf-8")
    db_b = tmp_path / "rev_crash.db"
    qd_b = tmp_path / "rev_crash.qdrant"

    pub_b = _run_step(["publish", str(db_b), str(qd_b), str(arch_b), str(doc_b)])
    assert pub_b["version_id"] == 1 and pub_b["points"] == 3

    doc_b.write_text("Bölüm 1\nTaşıma gücü 395 kPa olarak revize edildi.\n", encoding="utf-8")
    _run_step(["stage_then_crash", str(db_b), str(qd_b), str(arch_b), str(doc_b)], expected_rc=42)

    # Açılış 1: Qdrant erişilemiyorken kurtarma -> SQLite v2 silinir, v1 korunur, v2 Qdrant temizlik kaydı saklanır
    step_b1 = _run_step(["recover_qdrant_down", str(db_b), str(qd_b), str(arch_b), str(doc_b), str(dead_port)])
    assert step_b1["rec"]["cleaned_staging_versions"] == 1
    assert step_b1["rec"]["pending_staged_vector_cleanups"] == 1
    assert len(step_b1["versions"]) == 1 and step_b1["versions"][0]["id"] == 1 and step_b1["versions"][0]["is_active"] == 1
    assert step_b1["pending"][0]["doc_id"] == 1 and step_b1["pending"][0]["version_id"] == 2

    # Açılış 2: Qdrant tekrar erişilebilir olunca yalnızca v2 temizlenir, yayımlanmış v1 (3 nokta) korunur
    step_b2 = _run_step(["reopen_qdrant_up", str(db_b), str(qd_b), str(arch_b), str(doc_b)])
    assert step_b2["v1_pts"] == 3
    assert step_b2["v2_pts"] == 0
    assert step_b2["total_pts"] == 3
    assert step_b2["pending"] == []
    assert step_b2["jobs"][0]["status"] == "completed"
    assert len(step_b2["versions"]) == 1 and step_b2["versions"][0]["id"] == 1

    # Açılış 3: Idempotent kontrol
    step_b3 = _run_step(["reopen_qdrant_up", str(db_b), str(qd_b), str(arch_b), str(doc_b)])
    assert step_b3["rec"]["cleaned_staging_versions"] == 0
    assert step_b3["rec"]["cleaned_staged_vectors"] == 0
    assert step_b3["cleanup_pass"]["cleaned"] == 0
    assert step_b3["v1_pts"] == 3
    assert step_b3["v2_pts"] == 0
    assert step_b3["total_pts"] == 3


def test_009_part8_staging_cleanup_foreign_key_indexes_and_speed(tmp_path: Path):
    """Yarım kalmış staging temizliğinde FK alt sütunlarının indekslenmiş ve hızlı olduğunu doğrular."""
    from types import SimpleNamespace
    from services.deep_index_service import DeepIndexService

    db_path = tmp_path / "fk_perf.db"
    catalog = CatalogModel(db_path)
    DeepIndexService._init_storage_tables(SimpleNamespace(catalog=catalog))

    expected_indexed_fks = {
        ("document_versions", "doc_id"),
        ("sections", "doc_id"),
        ("section_profiles", "section_db_id"),
        ("document_profiles", "doc_id"),
        ("extracted_facts", "chunk_id"),
        ("extracted_facts", "section_db_id"),
        ("processing_jobs", "section_db_id"),
        ("analysis_runs", "job_id"),
        ("analysis_evidence", "run_id"),
        ("analysis_evidence", "fact_id"),
        ("email_drafts", "account_id"),
    }
    for table_name, col_name in expected_indexed_fks:
        leading_cols: set[str] = set()
        for idx_row in catalog._conn.execute(f'PRAGMA index_list("{table_name}")').fetchall():
            idx_name = idx_row[1]
            info_rows = catalog._conn.execute(f'PRAGMA index_info("{idx_name}")').fetchall()
            if info_rows:
                leading_cols.add(str(info_rows[0][2]))
        assert col_name in leading_cols, f"{table_name}.{col_name} FK sütunu indekslenmemiş!"

    # 10.000+ satırlı arka plan verisi + 600 bölümlü yarım kalmış staging sürümü oluştur
    conn = catalog._conn
    now_iso = "2026-12-09T10:00:00+00:00"
    with catalog.atomic(label="seed_fk_perf"):
        conn.execute(
            "INSERT INTO documents(id, file_path, file_name, extension, category, size_bytes, health_status, is_indexed, vector_status) "
            "VALUES (1, 'ok.pdf', 'ok.pdf', '.pdf', 'geoteknik', 100, 'healthy', 1, 'synced'), "
            "(2, 'staging.pdf', 'staging.pdf', '.pdf', 'geoteknik', 200, 'healthy', 0, 'staging')"
        )
        conn.execute(
            "INSERT INTO document_versions(id, doc_id, version_number, sha256, size_bytes, modified_at, recorded_at, is_active, vector_status) "
            "VALUES (1, 1, 1, 'h1', 100, ?, ?, 1, 'synced'), "
            "(2, 2, 1, 'h2', 200, ?, ?, 0, 'staging')",
            (now_iso, now_iso, now_iso, now_iso),
        )
        conn.execute(
            "INSERT OR IGNORE INTO index_versions(id, version_tag, llm_model, embedding_model, prompt_template_version, chunking_strategy, created_at, is_current) "
            "VALUES (1, 'v1', 'm1', 'e1', 'p1', 'c1', ?, 1)",
            (now_iso,),
        )
        conn.execute(
            "INSERT INTO sections(id, doc_id, version_id, section_id, title, level, section_path, element_type, page_start, page_end, char_start, char_end, content) "
            "VALUES (1, 1, 1, 's1', 'S1', 1, 'S1', 'section', 1, 1, 0, 10, 'content')"
        )
        conn.execute(
            "INSERT INTO chunks(id, doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, section_id) "
            "VALUES (1, 1, 1, 0, 'txt', 'txt', 0, 3, 's1')"
        )
        conn.executemany(
            "INSERT INTO section_profiles(doc_id, version_id, index_version_id, section_db_id, section_id, section_title, section_path, page_start, page_end, char_start, char_end, summary, normalized_summary, created_at) "
            "VALUES (1, 1, 1, 1, 's1', 'S1', 'S1', 1, 1, 0, 10, 's', 's', ?)",
            [(now_iso,) for _ in range(10000)],
        )
        conn.executemany(
            "INSERT INTO processing_jobs(doc_id, version_id, index_version_id, section_db_id, job_type, status) VALUES (1, 1, 1, 1, 'deep', 'completed')",
            [() for _ in range(10000)],
        )
        conn.executemany(
            "INSERT INTO extracted_facts(doc_id, version_id, chunk_id, section_db_id, fact_type, fact_key, fact_value, evidence_quote, created_at) "
            "VALUES (1, 1, 1, 1, 'note', 'k', 'v', 'q', ?)",
            [(now_iso,) for _ in range(4000)],
        )
        conn.executemany(
            "INSERT INTO sections(id, doc_id, version_id, section_id, title, level, section_path, element_type, page_start, page_end, char_start, char_end, content) "
            "VALUES (?, 2, 2, ?, 'Sec', 1, 'Sec', 'section', 1, 1, 0, 10, 'stg')",
            [(1000 + i, f"stg_{i}") for i in range(600)],
        )
        conn.executemany(
            "INSERT INTO chunks(id, doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, section_id) "
            "VALUES (?, 2, 2, ?, 'stg_txt', 'stg_txt', 0, 7, ?)",
            [(1000 + i, i, f"stg_{i}") for i in range(600)],
        )

    t0 = time.perf_counter()
    rec = catalog.recover_interrupted_archive_runs_and_queue()
    elapsed = time.perf_counter() - t0

    assert rec["cleaned_staging_versions"] == 1
    assert conn.execute("SELECT COUNT(*) FROM document_versions WHERE doc_id = 2").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE id = 2").fetchone()[0] == 0
    assert elapsed < 1.0, f"Staging temizliği çok yavaş sürdü ({elapsed:.3f}s)"


