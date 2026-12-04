"""Tam erişim izni ve gerçek zamanlı canlı ilerleme testleri."""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from viewmodels.archive_ops_viewmodel import _enrich_run
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _mock_dense_embeddings(engine: EngineModel, dim: int = 8, hook: Callable[[list[str]], Any] | None = None) -> None:
    model_name = getattr(engine.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"

    def _fake_embed_texts(texts: list[str], *args: Any, **kwargs: Any) -> tuple[list[list[float]], str]:
        if hook is not None:
            hook(texts)
        vecs: list[list[float]] = []
        for idx, t in enumerate(texts):
            seed = sum(ord(ch) for ch in str(t)) + idx + 1
            vecs.append([round(((seed + k) % 97) / 97.0 + 0.01, 4) for k in range(dim)])
        engine.ollama.last_embedding_dim = dim
        engine.ollama.last_embed_model_used = model_name
        engine.ollama.last_embed_model_digest = "sha256:testlive001"
        engine.ollama.last_embed_used_fallback = False
        return vecs, model_name

    engine.ollama.embed_texts = _fake_embed_texts  # type: ignore[method-assign]
    engine.ollama.expected_model_digest = "sha256:testlive001"
    engine.ollama.probe = lambda force=False: True  # type: ignore[method-assign]
    engine.ollama.get_live_embedding_digest = lambda: "sha256:testlive001"  # type: ignore[method-assign]
    engine.vector_store.expected_embedding_model = model_name
    engine.vector_store.expected_model_digest = "sha256:testlive001"
    engine.runtime_profile["vector_dim"] = dim


def _wait_until(predicate, timeout: float = 10.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def test_unrestricted_paths_scans_external_dir_and_registers_watched_source(tmp_path: Path):
    default_root = tmp_path / "default_root"
    default_root.mkdir()
    external_docs = tmp_path / "D_Desktop_Documents"
    external_docs.mkdir()
    (external_docs / "rapor_a.txt").write_text(
        "Kadıköy zemin etüt raporu ve fore kazık uygulama detayları.\n",
        encoding="utf-8",
    )
    external_sync = tmp_path / "External_Sync_Folder"
    external_sync.mkdir()
    (external_sync / "ihale_notu.txt").write_text(
        "Maltepe temel iksa projesi statik hesap özeti.\n",
        encoding="utf-8",
    )
    external_backup = tmp_path / "External_Backups"
    external_backup.mkdir()

    db_path = tmp_path / "work" / "unrestricted.db"
    db_path.parent.mkdir()
    engine = EngineModel(
        security_policy=SecurityPolicy(
            allowed_roots=[default_root],
            allow_cloud_for_internal=True,
            allow_cloud_for_confidential=True,
            allow_unrestricted_paths=True,
        ),
        db_path=db_path,
        qdrant_path=tmp_path / "qdrant_unrestricted",
    )
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05
    client = TestClient(create_app(vm))

    try:
        st = client.get("/api/status")
        assert st.status_code == 200
        assert st.json()["allow_unrestricted_paths"] is True

        # İzin verilen kökler dışında kalan harici klasör taraması hata vermemeli
        resp = client.post(
            "/api/archive/scans",
            json={"directories": [str(external_docs)], "run_kind": "initial_scan"},
        )
        assert resp.status_code == 200, resp.text
        run_id = resp.json()["run_id"]
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("status")
            in {"completed", "completed_with_errors"},
            timeout=10.0,
        )
        run = client.get(f"/api/archive/runs/{run_id}").json()
        assert run["status"] == "completed"
        assert run["succeeded_files"] == 1

        # Taranan yeni klasör otomatik olarak izlenen kaynaklara eklenmiş olmalı
        ops = client.get("/api/archive/operations").json()
        roots_registered = {Path(s["root_path"]).resolve() for s in ops["sources"]}
        assert external_docs.resolve() in roots_registered

        # Senkron /api/scan yolu da harici klasörde 403 vermemeli ve kaynakları eklemeli
        sync_resp = client.post("/api/scan", json={"directories": [str(external_sync)]})
        assert sync_resp.status_code == 200, sync_resp.text
        assert sync_resp.json()["total_files"] == 1

        # Kaynak belge görüntüleme ve harici klasöre yedekleme de serbest olmalı
        docs = client.get("/api/archive/documents").json()
        assert len(docs) == 2
        doc_id = docs[0]["id"]
        vers = client.get(f"/api/archive/documents/{doc_id}/versions").json()
        src_resp = client.get(f"/api/archive/documents/{doc_id}/versions/{vers[0]['id']}/source")
        assert src_resp.status_code == 200

        bak_resp = client.post("/api/backup/create", json={"backup_dir": str(external_backup)})
        assert bak_resp.status_code == 200, bak_resp.text
        manifest_path = external_backup / bak_resp.json()["snapshot_id"] / "manifest.json"
        ver_resp = client.post("/api/backup/verify", json={"manifest_path": str(manifest_path)})
        assert ver_resp.status_code == 200
        assert ver_resp.json()["valid"] is True
    finally:
        vm.close()


def test_restricted_security_policy_still_blocks_outside_roots(tmp_path: Path):
    root_a = tmp_path / "root_a"
    root_a.mkdir()
    outside = tmp_path / "outside_docs"
    outside.mkdir()
    (outside / "gizli.txt").write_text("Sadece kök içi izinli test.", encoding="utf-8")

    db_path = tmp_path / "work" / "restricted.db"
    db_path.parent.mkdir()
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[root_a], allow_unrestricted_paths=False),
        db_path=db_path,
        qdrant_path=tmp_path / "qdrant_restricted",
    )
    vm = MainViewModel(engine=engine)
    client = TestClient(create_app(vm))
    try:
        r_bg = client.post("/api/archive/scans", json={"directories": [str(outside)], "run_kind": "initial_scan"})
        assert r_bg.status_code == 403
        assert "Güvenlik politikası ihlali" in r_bg.json()["detail"]

        r_sync = client.post("/api/scan", json={"directories": [str(outside)]})
        assert r_sync.status_code == 403
        assert "Güvenlik politikası ihlali" in r_sync.json()["detail"]
    finally:
        vm.close()


def test_main_build_app_uses_unrestricted_paths(tmp_path: Path, monkeypatch):
    import main as app_main
    from models import settings_model

    root_dir = tmp_path / "archive_root"
    root_dir.mkdir()
    db_file = tmp_path / "work" / "main_app.db"
    db_file.parent.mkdir()
    qdrant_dir = tmp_path / "qdrant_data"
    qdrant_dir.mkdir()

    monkeypatch.delenv("ISTANBULZEMIN_UNRESTRICTED_PATHS", raising=False)
    monkeypatch.setenv("ISTANBULZEMIN_QDRANT_PATH", str(qdrant_dir))
    monkeypatch.setattr(
        settings_model,
        "resolve_runtime_profile",
        lambda *a, **kw: {
            "profile_name": "test",
            "db_path": str(db_file),
            "qdrant_path": str(qdrant_dir),
            "collection_name": "test_chunks",
            "embedding_model": "embeddinggemma-2:270m",
        },
    )
    monkeypatch.setattr(settings_model, "archive_roots", lambda validate_isolation=True: [root_dir])

    vm, app = app_main.build_app(start_watcher=False, validate_roots=False)
    try:
        assert vm.security_policy.allow_unrestricted_paths is True
        client = TestClient(app)
        res = client.get("/api/status").json()
        assert res["allow_unrestricted_paths"] is True
        assert res["allow_cloud_for_internal"] is True
        assert res["allow_cloud_for_confidential"] is True
    finally:
        vm.close()


def test_live_progress_chunks_elapsed_and_ndjson_stream(tmp_path: Path):
    # 1. _enrich_run süre ve vektör yüzdesini hesaplamalı
    enriched = _enrich_run({
        "run_kind": "initial_scan",
        "started_at": "2026-01-01T10:00:00+00:00",
        "finished_at": "2026-01-01T10:01:15+00:00",
        "chunks_expected": 40,
        "chunks_written": 10,
    })
    assert enriched is not None
    assert enriched["elapsed_seconds"] == 75.0
    assert enriched["chunks_percent"] == 25.0

    archive = tmp_path / "arsiv_live"
    archive.mkdir()
    big_text = "\n\n".join(f"Bölüm {i}: Fore kazık derinlik ve beton dayanımı verisi {i * 10} kN." for i in range(60))
    (archive / "uzun_rapor.txt").write_text(big_text, encoding="utf-8")

    db_path = tmp_path / "work" / "live_prog.db"
    db_path.parent.mkdir()
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive], allow_unrestricted_paths=True),
        db_path=db_path,
        qdrant_path=tmp_path / "qdrant_live",
    )
    mid_flight_snapshots: list[dict[str, Any]] = []
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05

    def _capture_mid_flight(_texts: list[str]) -> None:
        # Dosya henüz bitmeden önce archive_runs.chunks_expected canlı görünmeli
        ov = vm.archive_ops_vm.get_operations_overview()
        if ov.get("focus_run"):
            mid_flight_snapshots.append(dict(ov["focus_run"]))

    _mock_dense_embeddings(engine, hook=_capture_mid_flight)
    client = TestClient(create_app(vm))

    try:
        # 2. Akış uç noktası bağlanınca anında ilk ilerleme olayını ve tetiklenince ikincisini vermeli
        def _trigger_bump() -> None:
            time.sleep(0.08)
            vm.archive_ops_vm.watcher._bump_progress()

        t = threading.Thread(target=_trigger_bump, daemon=True)
        t.start()
        stream_resp = client.get("/api/live/progress/stream?max_events=2")
        t.join(timeout=2.0)
        assert stream_resp.status_code == 200
        events = [json.loads(line) for line in stream_resp.text.splitlines() if line.strip()]
        assert len(events) == 2
        assert events[0]["type"] == "progress"
        assert "archive_ops" in events[0]
        assert "jobs" in events[0]
        assert "catalog" in events[0]

        # 3. Tarama sırasında chunks_expected/chunks_written dosya bitmeden run'a yazılmalı
        scan_resp = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_resp.status_code == 200
        run_id = scan_resp.json()["run_id"]
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("status") == "completed",
            timeout=10.0,
        )
        assert any(int(snap.get("chunks_expected") or 0) > 0 for snap in mid_flight_snapshots)
        final_run = client.get(f"/api/archive/runs/{run_id}").json()
        assert int(final_run.get("chunks_expected") or 0) > 0
        assert int(final_run.get("chunks_written") or 0) == int(final_run.get("chunks_expected") or 0)
        assert final_run.get("chunks_percent") == 100.0
        assert final_run.get("elapsed_seconds") is not None
    finally:
        vm.close()


def test_workspace_models_and_summary_avoid_expensive_dashboard_work(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(
        allowed_roots=[archive], db_path=tmp_path / "startup.db", qdrant_path=tmp_path / "qdrant",
    )
    tags_calls = []

    def list_tags(timeout):
        tags_calls.append(timeout)
        return [{"name": "qwen3:8b", "details": {"family": "qwen3"}}]

    def unexpected(*args, **kwargs):
        raise AssertionError("Hafif açılış ayrıntılı sistem sorgusu yaptı.")

    monkeypatch.setattr(vm.engine.ollama, "_fetch_tags", list_tags)
    monkeypatch.setattr(vm.engine.ollama, "get_model_max_context", unexpected)
    monkeypatch.setattr(vm.engine.catalog, "get_catalog_stats", unexpected)
    monkeypatch.setattr(vm.archive_ops_vm, "get_operations_overview", unexpected)
    monkeypatch.setattr(vm.engine.catalog, "get_deep_analysis_document_queue", unexpected)
    try:
        with TestClient(create_app(vm)) as client:
            response = client.get("/api/workspace/models")
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert response.json()["ollama_online"]
            assert any(model["name"] == "qwen3:8b" for model in response.json()["models"])
            assert tags_calls == [1.5]
            assert "antigravity_cli_path" not in response.json()["cloud_provider"]

            response = client.get("/api/live/progress/stream?scope=summary&max_events=1")
            assert response.status_code == 200
            event = json.loads(response.text)
            assert event["type"] == "progress"
            assert event["scope"] == "summary"
            assert event["catalog"] == {}
            assert "queue_items" not in event["archive_ops"]
            assert "documents" not in event["jobs"]
            assert tags_calls == [1.5]
    finally:
        vm.close()


def test_active_timing_excludes_pause_and_live_eta_degrades_on_slow_file():
    from datetime import datetime, timedelta, timezone
    from services.archive_watcher_service import compute_run_active_timing

    now = datetime.now(timezone.utc)
    # 120s önce başlamış ama 45s duraklatılmış bir çalışma -> toplam etkin süre ~75s olmalı
    started = (now - timedelta(seconds=120)).isoformat()
    proc_started = (now - timedelta(seconds=90)).isoformat()
    paused_since = (now - timedelta(seconds=15)).isoformat()
    paused_run = {
        "status": "paused",
        "started_at": started,
        "summary": {
            "timing": {
                "paused_total_sec": 45.0,
                "paused_since": paused_since,
                "processing_started_at": proc_started,
                "paused_before_proc_sec": 10.0,
            }
        },
    }
    tot_el, proc_el, eff_paused = compute_run_active_timing(paused_run, now_dt=now)
    # ref_dt paused_since (now-15s) olarak sabitlenmeli -> 105s - 45s = 60s
    assert tot_el == 60.0
    assert proc_el == 40.0
    assert eff_paused == 45.0

    paused_enriched = _enrich_run(paused_run)
    assert paused_enriched is not None
    assert paused_enriched["elapsed_seconds"] == 60.0

    # Aktif çalışmada son dosya çok uzun sürdüğünde (stored_spd=2.0 dosya/sn iken son ilerlemeden beri 12s geçmiş)
    # _enrich_run hızı aşağı çekip kalan süreyi dinamik olarak büyütmeli
    running_slow = {
        "status": "running",
        "discovery_complete": True,
        "started_at": (now - timedelta(seconds=20)).isoformat(),
        "total_files": 20,
        "processed_files": 10,
        "speed_files_per_sec": 2.0,
        "eta_seconds": 5.0,
        "eta_measured": True,
        "eta_note": "~5 sn (ölçülen hıza göre)",
        "summary": {
            "timing": {
                "processing_started_at": (now - timedelta(seconds=17)).isoformat(),
                "last_progress_at": (now - timedelta(seconds=12)).isoformat(),
            }
        },
    }
    slow_enriched = _enrich_run(running_slow)
    assert slow_enriched is not None
    assert slow_enriched["speed_files_per_sec"] < 2.0
    assert slow_enriched["eta_seconds"] > 5.0
    assert slow_enriched["eta_measured"] is True
    assert "ölçülen hıza göre" in slow_enriched["eta_note"]


def test_archive_queued_run_suppresses_old_eta_while_worker_processes_another_file():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    waiting = {
        "run_id": "waiting-run",
        "status": "running",
        "discovery_complete": True,
        "started_at": (now - timedelta(days=4)).isoformat(),
        "current_file": "old.pdf",
        "total_files": 942,
        "processed_files": 5,
        "chunks_written": 27,
        "chunks_expected": 27,
        "speed_files_per_sec": 0.00001,
        "eta_seconds": 87_400_000,
        "eta_measured": True,
        "summary": {"timing": {"last_progress_at": (now - timedelta(hours=2)).isoformat()}},
    }
    queued = _enrich_run(waiting, {"is_running": True, "active_job": {"run_id": None}})
    assert queued["queue_state"] == "waiting"
    assert queued["eta_note"] == "Sırada bekliyor"
    assert queued["current_file"] is None
    assert queued["eta_seconds"] is None
    assert queued["speed_files_per_sec"] is None
    assert (queued["processed_files"], queued["chunks_written"]) == (5, 27)

    working = _enrich_run(waiting, {"is_running": True, "active_job": {"run_id": "waiting-run"}})
    assert "queue_state" not in working
    assert working["current_file"] == "old.pdf"
    assert working["eta_measured"] is False
    assert working["eta_seconds"] is None


def test_dashboard_static_ids_and_live_elements_consistent():
    html = Path("views/templates/index.html").read_text(encoding="utf-8")
    js = Path("views/static/dashboard.js").read_text(encoding="utf-8")
    required_ids = [
        "live-activity-banner",
        "live-activity-title",
        "live-activity-badge",
        "live-activity-detail",
        "live-activity-file-label",
        "live-activity-pct",
        "live-activity-progress",
        "live-activity-sub-wrap",
        "live-activity-sub-label",
        "live-activity-sub-pct",
        "live-activity-sub-progress",
        "live-activity-open-btn",
        "archive-live-card",
        "archive-live-telemetry",
        "archive-live-title",
        "archive-live-badge",
        "archive-live-meta",
        "archive-live-file-label",
        "archive-live-pct",
        "archive-live-progress",
        "archive-live-vec-wrap",
        "archive-live-vec-label",
        "archive-live-vec-pct",
        "archive-live-vec-progress",
        "archive-live-inflight",
        "ops-run-telemetry",
        "topbar-live-progress",
        "topbar-live-fill",
        "topbar-live-label",
        "topbar-live-pct",
        "topbar-live-meta",
        "allowed-roots-note",
        "scan-path-note",
        "voice-tts-title",
        "voice-tts-meta",
        "settings-voice-gender-sub",
    ]
    for elem_id in required_ids:
        assert f'id="{elem_id}"' in html, f"index.html içinde eksik id: {elem_id}"
        assert elem_id in js, f"dashboard.js içinde kullanılmayan canlı ilerleme id'si: {elem_id}"

    # dashboard.js temel söz dizimi dengesi (parantez ve süslü parantez)
    assert "/api/live/progress/stream" in js
    assert len(re.findall(r"\bstartLiveProgressStream\b", js)) >= 2
    assert "if(banner)banner.hidden=true;" in js
    assert "function formatModelOption(m){\n return String(m&&m.name?m.name:m||'');" in js.replace("\r\n", "\n")

    css = Path("views/static/dashboard.css").read_text(encoding="utf-8")
    assert "color-scheme: dark;" in css
    assert ".topbar-live-pill" in css
    assert ".topbar-live-meta" in css
    assert ".archive-live-telemetry" in css
    assert ".voice-gender-toggle" in css
    assert "@keyframes panel-enter" in css
    assert ".composer-send-btn" in css
    assert ".composer-stop-btn" in css
    assert ".answer-icon-btn" in css
    assert "Ctrl + Enter" not in html
    assert "Bir soru sorun, birlikte araştıralım." not in html
    assert "e.key==='Enter'&&!e.shiftKey" in js.replace(" ", "")

