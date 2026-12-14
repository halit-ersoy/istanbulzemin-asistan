"""İstanbulzemin AI — Arşiv İşlemlerini İstediğin Zaman Duraklat/Devam Ettir & Eşzamanlı Kaynak Araştırması Testleri."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest

from models.engine_model import EngineModel
from models.ollama_model import OperationPausedError
from models.schemas import SecurityPolicy
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _FakeHttpxResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _wait_until(predicate, timeout: float = 12.0, step: float = 0.04) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def _setup_mock_ollama_http(
    engine: EngineModel,
    monkeypatch,
    *,
    dim: int = 8,
    on_embed_call=None,
) -> None:
    """Gerçek `OllamaModel.embed_texts` akışını (batch + pause + interactive_query_priority) koruyarak HTTP katmanını taklit eder."""
    model_name = getattr(engine.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"
    digest = "sha256:testpause01"

    def _vec_for(text: str, idx: int) -> list[float]:
        # Anahtar kelimeye duyarlı deterministik yoğun vektör üret (vektör + FTS aramaları tutarlı çalışsın)
        vec = [0.02] * dim
        low = text.lower()
        for b in range(dim):
            seed = sum(ord(ch) * (b + 3) for ch in low) + idx
            vec[b] = round(((seed % 89) + 5) / 100.0, 4)
        if "zemin-paused-901" in low or "fore kazık" in low:
            vec[0] = 0.99
            vec[1] = 0.95
        if "kazik-concurrent-777" in low or "inklinometre" in low:
            vec[2] = 0.99
            vec[3] = 0.95
        return vec

    def _fake_httpx_post(url: str, json: dict[str, Any] | None = None, **kwargs: Any):
        payload = json or {}
        if str(url).endswith("/api/embed"):
            items = list(payload.get("input") or [])
            if on_embed_call is not None:
                on_embed_call(items, payload)
            embs = [_vec_for(str(it), idx) for idx, it in enumerate(items)]
            return _FakeHttpxResponse(200, {"embeddings": embs})
        if str(url).endswith("/api/chat"):
            return _FakeHttpxResponse(
                200,
                {
                    "message": {
                        "content": "Doğrulanan arşiv kaynaklarına göre ZEMIN-PAUSED-901 ve KAZIK-CONCURRENT-777 kayıtları hazırdır."
                    }
                },
            )
        if str(url).endswith("/api/generate"):
            return _FakeHttpxResponse(
                200,
                {
                    "done": True,
                    "done_reason": "stop",
                    "response": "Doğrulanan arşiv kaynaklarına göre yanıt hazırdır.",
                },
            )
        return _FakeHttpxResponse(404, {})

    class _FakeStreamCtx:
        def __init__(self, lines: list[str]) -> None:
            self.status_code = 200
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield from self._lines

    def _fake_httpx_stream(method: str, url: str, json: dict[str, Any] | None = None, **kwargs: Any):
        import json as _json

        payload = json or {}
        prompt_txt = str(payload.get("prompt") or "")
        if str(url).endswith("/api/generate"):
            if "00_hazir_kazik.txt" not in prompt_txt and "search_archive" in prompt_txt:
                content = _json.dumps(
                    {
                        "tool": "search_archive",
                        "args": {"query": "KAZIK-CONCURRENT-777 inklinometre", "top_k": 5},
                    },
                    ensure_ascii=False,
                )
            else:
                content = (
                    "00_hazir_kazik.txt belgesine göre KAZIK-CONCURRENT-777 inklinometre ölçümü "
                    "22.5 metre derinlikte stabil bulunmuştur."
                )
            lines = [
                _json.dumps({"response": content, "done": True, "done_reason": "stop"}),
            ]
            return _FakeStreamCtx(lines)
        return _FakeStreamCtx([_json.dumps({"done": True})])

    def _fake_httpx_get(url: str, **kwargs: Any):
        if str(url).endswith("/api/tags"):
            return _FakeHttpxResponse(
                200,
                {"models": [{"name": model_name, "model": model_name, "digest": digest}]},
            )
        return _FakeHttpxResponse(404, {})

    monkeypatch.setattr("models.ollama_model.httpx.post", _fake_httpx_post)
    monkeypatch.setattr("models.ollama_model.httpx.stream", _fake_httpx_stream)
    monkeypatch.setattr("models.ollama_model.httpx.get", _fake_httpx_get)
    engine.ollama.is_available = lambda: True  # type: ignore[method-assign]
    engine.ollama.is_embedding_available = lambda: True  # type: ignore[method-assign]
    engine.ollama.probe = lambda force=False: True  # type: ignore[method-assign]
    engine.ollama.get_live_embedding_digest = lambda *a, **kw: digest  # type: ignore[method-assign]
    engine.ollama.expected_model_digest = digest
    engine.vector_store.expected_embedding_model = model_name
    engine.vector_store.expected_model_digest = digest
    engine.runtime_profile["vector_dim"] = dim


@pytest.mark.parametrize("scheduled", [False, True])
def test_pause_mid_vectorization_preserves_state_allows_search_and_resumes_cleanly(
    tmp_path: Path, monkeypatch, scheduled: bool
):
    """Vektörleme ortasında duraklatma: işlem hızlıca durur, önceki belge aranabilir kalır, devam ettirince yinelenmeden tamamlanır."""
    archive = tmp_path / "arsiv_pause_mid"
    archive.mkdir()

    # Önce hazır olacak ilk belge (arama doğrulanacak)
    pre_doc = archive / "01_onceden_hazir.txt"
    pre_doc.write_text(
        "ZEMIN-PAUSED-901 raporu: Fore kazık beton sınıfı C35/45 ve ankraj boyu 18 metredir.\n",
        encoding="utf-8",
    )

    # Çok parçalı yavaş vektörlenecek ikinci belge + üçüncü belge
    long_body = "\n\n".join(
        f"Bölüm {i}: KESIF-PAUSED-502 saha ölçümü ve zemin etüt deney sonucu #{i}."
        for i in range(1, 24)
    )
    second_doc = archive / "02_vektor_uzun.txt"
    second_doc.write_text(long_body, encoding="utf-8")
    third_doc = archive / "03_sonraki_belge.txt"
    third_doc.write_text(
        "SONRAKI-RESUME-888 belgesi: Devam ettirme sonrasında bu belge de indekslenir.",
        encoding="utf-8",
    )

    db_path = tmp_path / "work" / "pause_mid.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)

    pause_target_entered = threading.Event()
    embed_batches_for_long_doc = {"count": 0}

    def _on_embed(items: list[str], _payload: dict[str, Any]) -> None:
        joined = " ".join(items)
        if "KESIF-PAUSED-502" in joined:
            embed_batches_for_long_doc["count"] += 1
            if embed_batches_for_long_doc["count"] == 1:
                pause_target_entered.set()
            time.sleep(0.12)

    _setup_mock_ollama_http(engine, monkeypatch, on_embed_call=_on_embed)

    # 1. İlk belgeyi önceden indeksle -> 02 ve 03 sonra eklenip tarama başlatılsın
    second_tmp = tmp_path / "02_tmp.txt"
    third_tmp = tmp_path / "03_tmp.txt"
    second_tmp.write_text(second_doc.read_text(encoding="utf-8"), encoding="utf-8")
    third_tmp.write_text(third_doc.read_text(encoding="utf-8"), encoding="utf-8")
    second_doc.unlink()
    third_doc.unlink()

    vm = MainViewModel(engine=engine, archive_indexing_schedule=scheduled)
    watcher = vm.archive_ops_vm.watcher
    now = datetime(2026, 12, 12, 4, 59, tzinfo=timezone.utc)
    watcher._clock = lambda: now
    watcher.stability_window_sec = 0.02
    app = create_app(vm)
    client = TestClient(app)

    try:
        # 01 önceden indekslenmiş olsun
        engine.scan_and_index([archive])
        second_doc.write_text(second_tmp.read_text(encoding="utf-8"), encoding="utf-8")
        third_doc.write_text(third_tmp.read_text(encoding="utf-8"), encoding="utf-8")
        # The long file must have priority over the third file so it is the one paused mid-vectorization.
        stamp = time.time_ns()
        os.utime(second_doc, ns=(stamp, stamp + 1_000_000_000))

        scan_resp = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_resp.status_code == 200
        run_id = scan_resp.json()["run_id"]

        assert pause_target_entered.wait(timeout=8.0), "Uzun belge vektörlemesine girilmedi"

        t0 = time.monotonic()
        if scheduled:
            now = datetime(2026, 12, 12, 5, tzinfo=timezone.utc)
            assert _wait_until(
                lambda: watcher.get_worker_state()["status"] == "paused"
                and engine.catalog._conn.execute(
                    "SELECT 1 FROM archive_index_control WHERE id = 1 AND pause_reason = 'schedule'"
                ).fetchone() is not None,
                timeout=3,
            )
            pause_body = client.get("/api/archive/operations").json()
            assert pause_body["worker"]["pause_reason"] == "schedule"
            pause_body["is_paused"] = pause_body["worker"]["is_paused"]
        else:
            pause_resp = client.post("/api/archive/pause")
            assert pause_resp.status_code == 200
            pause_body = pause_resp.json()
        pause_elapsed = time.monotonic() - t0
        assert pause_elapsed < 3.0
        assert pause_body["is_paused"] is True
        assert pause_body["worker"]["is_paused"] is True
        assert pause_body["paused_run"] is not None
        assert pause_body["paused_run"]["run_id"] == run_id
        assert pause_body["paused_run"]["status"] == "paused"

        # Yarım kalan dosya queue/run_files içinde pending'e dönmüş olmalı ve attempt_count artmamalı
        q_rows = engine.catalog._conn.execute(
            "SELECT file_path, status, stage, attempt_count FROM archive_ingestion_queue ORDER BY file_path"
        ).fetchall()
        q_map = {Path(r["file_path"]).name: dict(r) for r in q_rows}
        assert q_map["02_vektor_uzun.txt"]["status"] == "pending"
        assert int(q_map["02_vektor_uzun.txt"]["attempt_count"] or 0) == 0
        assert q_map["03_sonraki_belge.txt"]["status"] == "pending"

        rf_rows = engine.catalog._conn.execute(
            "SELECT file_path, outcome FROM archive_run_files WHERE run_id = ?",
            (run_id,),
        ).fetchall()
        rf_map = {Path(r["file_path"]).name: r["outcome"] for r in rf_rows}
        assert rf_map["02_vektor_uzun.txt"] == "pending"

        # Duraklatılmış durumdayken kaynak araştırması & /api/query kesintisiz çalışmalı
        ml_resp = client.post("/api/search/multi-level", json={"query": "ZEMIN-PAUSED-901 fore kazık", "top_k": 5})
        assert ml_resp.status_code == 200
        ml_data = ml_resp.json()
        assert isinstance(ml_data, list)
        assert any("01_onceden_hazir.txt" in str(r.get("file_name") or "") for r in ml_data)

        q_resp = client.post("/api/query", json={"question": "ZEMIN-PAUSED-901 ankraj boyu nedir?", "top_k": 5})
        assert q_resp.status_code == 200
        q_data = q_resp.json()
        assert any("01_onceden_hazir.txt" in str(c.get("file_name") or "") for c in q_data.get("citations", []))

        # Durum duraklatılmış kalmalı (otomatik yeniden başlamamalı)
        time.sleep(0.15)
        ops_paused = client.get("/api/archive/operations").json()
        assert ops_paused["worker"]["is_paused"] is True
        assert ops_paused["active_run"] is None
        assert ops_paused["paused_run"]["run_id"] == run_id

        # Devam ettir -> kalan dosyalar tamamlansın ve önceden indeksli dosya yinelenmesin
        if scheduled:
            now = datetime(2026, 12, 12, 19, tzinfo=timezone.utc)
            assert _wait_until(lambda: watcher.get_worker_state()["status"] == "running", timeout=3)
        else:
            resume_resp = client.post("/api/archive/resume")
            assert resume_resp.status_code == 200
            assert resume_resp.json()["is_paused"] is False

        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("status") == "completed",
            timeout=10.0,
        )
        run_final = client.get(f"/api/archive/runs/{run_id}").json()
        assert run_final["total_files"] == 3
        assert run_final["processed_files"] == 3
        assert run_final["failed_files"] == 0
        assert (run_final["succeeded_files"] + run_final["unchanged_files"]) == 3

        all_docs = engine.catalog.get_all_documents()
        doc_names = [d["file_name"] for d in all_docs]
        assert sorted(doc_names) == ["01_onceden_hazir.txt", "02_vektor_uzun.txt", "03_sonraki_belge.txt"]

        ml_after = client.post("/api/search/multi-level", json={"query": "SONRAKI-RESUME-888", "top_k": 5}).json()
        assert any("03_sonraki_belge.txt" in str(r.get("file_name") or "") for r in ml_after)
    finally:
        vm.close()


def test_pause_during_discovery_and_resume_completes_all_files(tmp_path: Path, monkeypatch):
    """Klasör keşfi sürerken (discovery_complete=0) duraklatma ve sonrasında devam ettirme tüm dosyaları eksiksiz taramalı."""
    archive = tmp_path / "arsiv_discovery_pause"
    archive.mkdir()
    for idx in range(4):
        (archive / f"kesif_{idx}.txt").write_text(
            f"KESIF-BELGE-{idx}: İstanbulzemin saha etüt verisi #{idx}.",
            encoding="utf-8",
        )

    db_path = tmp_path / "work" / "disc_pause.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    _setup_mock_ollama_http(engine, monkeypatch)

    vm = MainViewModel(engine=engine)
    watcher = vm.archive_ops_vm.watcher
    watcher.stability_window_sec = 0.02

    entered_walk = threading.Event()
    release_walk = threading.Event()
    walk_calls = {"n": 0}
    orig_walk = watcher._walk_root_safely

    def _slow_first_walk(root, *, protected=None, on_progress=None, cancel_check=None):
        walk_calls["n"] += 1
        if walk_calls["n"] == 1:
            entered_walk.set()
            assert release_walk.wait(timeout=6.0)
            if cancel_check is not None and cancel_check():
                raise OperationPausedError("Keşif duraklatıldı.")
        return orig_walk(root, protected=protected, on_progress=on_progress, cancel_check=cancel_check)

    # noinspection PyUnresolvedReferences
    monkeypatch.setattr(watcher, "_walk_root_safely", _slow_first_walk)

    app = create_app(vm)
    client = TestClient(app)

    try:
        scan_resp = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_resp.status_code == 200
        run_id = scan_resp.json()["run_id"]

        assert entered_walk.wait(timeout=5.0)
        # Keşif bitmeden duraklat isteği gönder ve yürümeyi serbest bırak
        pause_result: dict[str, Any] = {}

        def _do_pause():
            pause_result["resp"] = client.post("/api/archive/pause")

        t = threading.Thread(target=_do_pause, daemon=True)
        t.start()
        time.sleep(0.05)
        release_walk.set()
        t.join(timeout=6.0)

        assert pause_result["resp"].status_code == 200
        body = pause_result["resp"].json()
        assert body["worker"]["is_paused"] is True
        paused_run = client.get(f"/api/archive/runs/{run_id}").json()
        assert paused_run["status"] == "paused"
        assert paused_run["discovery_complete"] in (0, False)

        res_resp = client.post("/api/archive/resume")
        assert res_resp.status_code == 200
        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("status") == "completed",
            timeout=10.0,
        )
        final_run = client.get(f"/api/archive/runs/{run_id}").json()
        assert final_run["discovery_complete"] is True
        assert final_run["total_files"] == 4
        assert final_run["succeeded_files"] == 4
    finally:
        vm.close()


def test_concurrent_source_research_during_active_vectorization_preempts_and_stays_safe(tmp_path: Path, monkeypatch):
    """Vektörleme çalışırken çoklu paralel kaynak araştırması, vektör araması ve asistan sorgusu güvenli ve öncelikli çalışmalı."""
    archive = tmp_path / "arsiv_concurrent"
    archive.mkdir()

    pre_doc = archive / "00_hazir_kazik.txt"
    pre_doc.write_text(
        "KAZIK-CONCURRENT-777 belgesi: İnklinometre ölçümü 22.5 metre derinlikte stabil bulunmuştur.\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "work" / "concurrent.db"
    db_path.parent.mkdir()
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)

    bg_batch_entered = threading.Event()
    bg_batches = {"count": 0}
    interactive_saw_preemption = {"flag": False}

    def _on_embed(items: list[str], _payload: dict[str, Any]) -> None:
        joined = " ".join(items)
        if "VEKTOR-YOGUN-303" in joined:
            bg_batches["count"] += 1
            if bg_batches["count"] == 1:
                bg_batch_entered.set()
            # Etkileşimli sorgu öncelik bağlamı açıkken arka plan batch'i beklemiş olmalı
            if engine.ollama._interactive_query_depth > 0:
                interactive_saw_preemption["flag"] = True
            time.sleep(0.06)

    _setup_mock_ollama_http(engine, monkeypatch, on_embed_call=_on_embed)

    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.02
    app = create_app(vm)
    client = TestClient(app)

    try:
        # Önceden hazır belgeyi indeksle
        engine.scan_and_index([archive])

        # Çok parçalı yoğun vektörleme dosyası ekle (~40+ parça -> birden fazla batch & Qdrant yazımı)
        heavy_text = "\n\n".join(
            f"Parça {i}: VEKTOR-YOGUN-303 tünel destekleme ve shotcrete dayanım kontrolü #{i}. " + ("Ayrıntı " * 30)
            for i in range(1, 36)
        )
        (archive / "01_yogum_vektor.txt").write_text(heavy_text, encoding="utf-8")

        scan_resp = client.post("/api/archive/scans", json={"directories": [str(archive)], "run_kind": "initial_scan"})
        assert scan_resp.status_code == 200
        run_id = scan_resp.json()["run_id"]

        assert bg_batch_entered.wait(timeout=8.0), "Arka plan vektörleme başlamadı"

        # Vektörleme devam ederken aynı anda çoklu thread üzerinden kaynak araştırması + Qdrant vector search + asistan sorusu
        def _run_ml(idx: int) -> list[Any]:
            return engine.search_multi_level(f"KAZIK-CONCURRENT-777 inklinometre {idx}", top_k=5)

        def _run_vec(idx: int) -> list[Any]:
            return engine.search_vector(f"KAZIK-CONCURRENT-777 derinlik {idx}", top_k=5)

        with ThreadPoolExecutor(max_workers=6) as pool:
            ml_futs = [pool.submit(_run_ml, i) for i in range(4)]
            vec_futs = [pool.submit(_run_vec, i) for i in range(4)]

            http_ml = client.post("/api/search/multi-level", json={"query": "KAZIK-CONCURRENT-777 inklinometre", "top_k": 5})
            http_query = client.post("/api/query", json={"question": "KAZIK-CONCURRENT-777 ölçümü nedir?", "top_k": 5})
            http_ask = client.post(
                "/api/assistant/ask",
                json={
                    "question": "KAZIK-CONCURRENT-777 inklinometre sonucunu özetle.",
                    "allow_archive_search": True,
                    "allow_web_search": False,
                },
            )

            ml_results = [f.result(timeout=10.0) for f in ml_futs]
            vec_results = [f.result(timeout=10.0) for f in vec_futs]

        assert http_ml.status_code == 200
        assert isinstance(http_ml.json(), list)
        assert any("00_hazir_kazik.txt" in str(r.get("file_name") or "") for r in http_ml.json())
        assert http_query.status_code == 200
        assert any("00_hazir_kazik.txt" in str(c.get("file_name") or "") for c in http_query.json().get("citations", []))
        assert http_ask.status_code == 200
        assert any("00_hazir_kazik.txt" in str(c.get("file_name") or "") for c in http_ask.json().get("citations", []))

        for res in ml_results:
            assert any("00_hazir_kazik.txt" in str(r.get("file_name") if isinstance(r, dict) else getattr(r, "file_name", "")) for r in res)
        for res in vec_results:
            assert any("00_hazir_kazik.txt" in str(r.get("file_name") if isinstance(r, dict) else getattr(r, "file_name", "")) for r in res)

        assert _wait_until(
            lambda: (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("status") == "completed",
            timeout=12.0,
        )
        assert bg_batches["count"] >= 2
        assert not interactive_saw_preemption["flag"], "Etkileşimli sorgu varken yeni arka plan batch'i başlamamalıydı"
        assert (client.get(f"/api/archive/runs/{run_id}").json() or {}).get("failed_files") == 0
    finally:
        vm.close()


def test_pause_resume_ui_ids_and_styles_consistent():
    html = Path("views/templates/index.html").read_text(encoding="utf-8")
    js = Path("views/static/dashboard.js").read_text(encoding="utf-8")
    css = Path("views/static/dashboard.css").read_text(encoding="utf-8")

    for elem_id in (
        "ops-pause-btn",
        "ops-resume-btn",
        "archive-live-pause-btn",
        "archive-live-resume-btn",
    ):
        assert f'id="{elem_id}"' in html
        assert elem_id in js

    assert "/api/archive/pause" in js
    assert "/api/archive/resume" in js
    assert ".topbar-live-pill.is-paused" in css
    assert ".archive-live-actions" in css
