"""İstanbulzemin AI — Derin Analiz Canlı İlerleme, Sıralı İşleme ve Güvenli Durdurma Testleri."""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

import httpx
from fastapi.testclient import TestClient

from models.ollama_model import OllamaModel
from models.schemas import JobType
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _connect_shared_model(vm):
    shares = vm.engine.shared_models
    item = shares.register("Analiz test bilgisayarı", "qwen3.5:4b")
    shares.poll(item["id"], item["token"], "qwen3.5:4b")
    vm.jobs_vm.update_model_settings(model="shared:" + item["id"])


def _jobs_client(vm):
    client = TestClient(create_app(vm, enforce_auth=True), base_url="https://testserver")
    assert client.post("/api/auth/login", json={
        "email": "admin@istanbulzemin.com", "password": "12345678",
    }).status_code == 200
    return client


def _mock_share_stream(vm, monkeypatch, mock):
    def stream(choice, prompt, *, cancel_event, json_schema, **kwargs):
        payload = {"prompt": prompt, "format": json_schema}
        with mock("POST", "", json=payload) as response:
            for line in response.iter_lines():
                if cancel_event.is_set():
                    yield {"type": "cancelled", "message": "Analiz durduruldu."}
                    return
                event = json.loads(line)
                if event.get("thinking"):
                    yield {"type": "thinking", "delta": event["thinking"]}
                if event.get("response"):
                    yield {"type": "token", "delta": event["response"]}

    monkeypatch.setattr(vm.engine.shared_models, "stream", stream)


def _make_section_out(summary: str) -> dict:
    return {
        "summary": summary,
        "key_concepts": ["Temel analiz"],
        "key_amounts": [],
        "key_dates": [],
        "exceptions_and_notes": [],
        "facts": [],
    }


def _make_doc_out(summary: str) -> dict:
    return {
        "document_type": "Teknik Rapor",
        "subject": "Zemin Analizi",
        "purpose": "Arşiv özetleme",
        "scope": "Tüm bölümler",
        "overall_summary": summary,
        "key_entities": ["İstanbulzemin"],
    }


def test_sequential_document_processing_and_queue_order(tmp_path: Path):
    """Belgeler sırayla işlenmeli; ilk belgenin bölümleri ve belge kartı bitmeden ikinci belgeye geçilmemelidir."""
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "alpha.md").write_text(
        "# Alpha Başlık\n\n## A1\nBirinci belge birinci bölüm.\n\n## A2\nBirinci belge ikinci bölüm.\n",
        encoding="utf-8",
    )
    (archive / "beta.md").write_text(
        "# Beta Başlık\n\n## B1\nİkinci belge birinci bölüm.\n",
        encoding="utf-8",
    )

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "seq_order.db")
    try:
        vm.engine.scan_and_index([archive])
        docs = sorted(vm.engine.catalog.get_all_documents(), key=lambda d: int(d["id"]))
        assert len(docs) == 2
        doc1_id, doc2_id = int(docs[0]["id"]), int(docs[1]["id"])

        executed_order: list[tuple[int, str]] = []

        def _on_prog(payload: dict):
            if payload.get("event") == "job_started":
                executed_order.append((int(payload["doc_id"]), str(payload["job_type"])))

        vm.engine.deep_index_service.on_progress = _on_prog

        def _fake_json(prompt, json_schema, fallback_data=None):
            if "summary" in json_schema["properties"]:
                return _make_section_out("Bölüm özeti.")
            return _make_doc_out("Belge özeti.")

        vm.engine.deep_model.generate_structured_json = MagicMock(side_effect=_fake_json)

        stats = vm.engine.worker.run_worker_cycle(max_jobs=20, idle_sleep_sec=0, sync_vectors=False)
        assert stats["total_failed"] == 0
        assert stats["remaining_pending"] == 0

        doc1_indices = [idx for idx, (did, _) in enumerate(executed_order) if did == doc1_id]
        doc2_indices = [idx for idx, (did, _) in enumerate(executed_order) if did == doc2_id]
        assert doc1_indices and doc2_indices
        assert max(doc1_indices) < min(doc2_indices)
        assert executed_order[max(doc1_indices)][1] == JobType.DOCUMENT_PROFILE.value
        assert executed_order[max(doc2_indices)][1] == JobType.DOCUMENT_PROFILE.value

        q_all = vm.engine.catalog.get_deep_analysis_document_queue(limit=50)
        assert q_all["summary"]["total_docs"] == 2
        assert q_all["summary"]["completed_docs"] == 2
        assert [d["order_index"] for d in q_all["documents"]] == [1, 2]
        assert all(d["doc_status"] == "completed" for d in q_all["documents"])
        assert vm.engine.catalog.get_deep_analysis_document_queue(status_filter="active")["documents"] == []
    finally:
        vm.close()


def test_live_progress_speed_eta_stages_and_segments_during_execution(tmp_path: Path, monkeypatch):
    """Analiz sürerken canlı hız, kalan süre, aşamalar, etkin belge ve parça ilerlemesi görünmelidir."""
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "doc1.md").write_text("# Doc 1\nİlk belge içeriği 100 TL.\n", encoding="utf-8")
    (archive / "doc2.md").write_text("# Doc 2\n" + ("Uzun metin bloğu. " * 900), encoding="utf-8")

    release_doc2_seg2 = threading.Event()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "live_prog.db")
    try:
        vm.engine.scan_and_index([archive])
        entered_doc2_seg2 = threading.Event()
        call_counter = {"n": 0}

        def _fake_json(prompt, json_schema, fallback_data=None):
            call_counter["n"] += 1
            if "summary" in json_schema["properties"]:
                # doc1 section (1) -> doc1 doc_profile (1) -> doc2 seg1 -> doc2 seg2 (pause here)
                if "Parça: 2/" in prompt:
                    entered_doc2_seg2.set()
                    assert release_doc2_seg2.wait(timeout=8.0)
                else:
                    time.sleep(0.12)
                return _make_section_out("Bölüm özeti.")
            time.sleep(0.12)
            return _make_doc_out("Belge özeti.")

        ollama: OllamaModel = vm.engine.ollama
        vm.engine.deep_model.generate_structured_json = MagicMock(side_effect=_fake_json)
        monkeypatch.setattr(ollama, "is_available", lambda: False)

        _connect_shared_model(vm)
        client = _jobs_client(vm)

        start_res = client.post("/api/jobs/start")
        assert start_res.status_code == 200
        assert start_res.json()["started"] is True

        assert entered_doc2_seg2.wait(timeout=8.0), "Worker did not reach multi-segment job on doc2"

        live_overview = client.get("/api/jobs/overview").json()
        assert live_overview["is_running"] is True
        assert live_overview["stop_requested"] is False
        assert live_overview["last_speed_jobs_per_sec"] is not None
        assert live_overview["last_speed_jobs_per_sec"] > 0
        assert live_overview["speed_is_live"] is True
        assert live_overview["estimated_remaining_seconds"] is not None

        cur_job = live_overview["live_status"]["current_job"]
        assert cur_job is not None
        assert cur_job["file_name"] == "doc2.md"
        assert cur_job["segment_index"] == 2
        assert cur_job["segment_total"] >= 2
        assert len(live_overview["live_status"]["recent_events"]) >= 2

        stages = {s["key"]: s for s in live_overview["stages"]}
        assert stages["prepare"]["status"] == "completed"
        assert stages["section_profile"]["status"] == "active"

        q_docs = {d["file_name"]: d for d in live_overview["document_queue"]}
        assert q_docs["doc1.md"]["doc_status"] == "completed"
        assert q_docs["doc2.md"]["doc_status"] == "running"

        release_doc2_seg2.set()
        vm.jobs_vm._thread.join(timeout=8.0)

        done_overview = client.get("/api/jobs/overview").json()
        assert done_overview["is_running"] is False
        assert done_overview["last_error"] is None
        assert done_overview["document_summary"]["completed_docs"] == 2
        assert done_overview["stages"][4]["status"] == "completed"
    finally:
        release_doc2_seg2.set()
        vm.close()


def test_safe_stop_aborts_streaming_ollama_and_preserves_segments_and_retries(tmp_path: Path, monkeypatch):
    """Güvenli durdur akış halindeki Ollama çağrısını hemen kesmeli, parçaları ve deneme hakkını korumalıdır."""
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "uzun_rapor.md").write_text("# Büyük Bölüm\n" + ("Kaya mekaniği verisi. " * 700), encoding="utf-8")

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "stream_stop.db")
    try:
        vm.engine.scan_and_index([archive])
        sec_row = vm.engine.catalog._conn.execute("SELECT id, content FROM sections LIMIT 1").fetchone()
        assert len(sec_row["content"]) > 6000  # Multi-segment

        ollama: OllamaModel = vm.engine.ollama
        monkeypatch.setattr(ollama, "is_available", lambda: True)
        monkeypatch.setattr(ollama, "_fetch_tags", lambda timeout=2.0: [])
        monkeypatch.setattr("workers.indexing_worker.sync_catalog_vectors", lambda *a, **kw: None)
        monkeypatch.setattr(
            ollama,
            "readiness",
            lambda: {"ready": True, "service_available": True, "model_digest": None},
        )

        seg2_started = threading.Event()
        seg2_allow_chunk = threading.Event()
        stream_calls = {"count": 0}

        class _FakeStreamResp:
            def __init__(self, lines):
                self._lines = lines

            def raise_for_status(self):
                return None

            def iter_lines(self):
                for idx, ln in enumerate(self._lines):
                    if idx == 1 and stream_calls["count"] == 2:
                        seg2_started.set()
                        seg2_allow_chunk.wait(timeout=6.0)
                    yield ln

        @contextmanager
        def _fake_stream(method, url, json=None, timeout=None, trust_env=False):
            stream_calls["count"] += 1
            if stream_calls["count"] == 1:
                payload_json = {
                    "summary": "Kaya mekaniği ilk parça özeti.",
                    "key_concepts": ["Kaya"],
                    "key_amounts": [],
                    "key_dates": [],
                    "exceptions_and_notes": [],
                    "facts": [],
                }
                lines = [
                    '{"response": ' + __import__("json").dumps(__import__("json").dumps(payload_json, ensure_ascii=False)) + ', "done": true}'
                ]
            else:
                lines = [
                    '{"response": "{\\"summary\\": ", "done": false}',
                    '{"response": "\\"İkinci parça\\"}", "done": true}',
                ]
            yield _FakeStreamResp(lines)

        _mock_share_stream(vm, monkeypatch, _fake_stream)

        _connect_shared_model(vm)
        client = _jobs_client(vm)

        start_res = client.post("/api/jobs/start")
        assert start_res.status_code == 200
        assert start_res.json()["started"] is True

        assert seg2_started.wait(timeout=6.0), "Second segment did not start streaming"

        stop_res = client.post("/api/jobs/stop")
        assert stop_res.status_code == 200
        stop_body = stop_res.json()
        assert stop_body["stop_requested"] is True
        assert stop_body["stopping"] is True

        seg2_allow_chunk.set()
        vm.jobs_vm._thread.join(timeout=6.0)

        overview = client.get("/api/jobs/overview").json()
        assert overview["is_running"] is False
        assert overview["stop_requested"] is False
        assert overview["last_error"] is None
        assert overview["last_stop_message"]
        assert overview["live_status"]["phase"] == "paused"

        # Segment 1 saved & retry budget untouched
        seg_count = vm.engine.catalog._conn.execute("SELECT COUNT(*) FROM analysis_segments").fetchone()[0]
        assert seg_count == 1
        attempt_sum = vm.engine.catalog._conn.execute("SELECT SUM(attempt_count) FROM processing_jobs").fetchone()[0]
        assert attempt_sum == 0

        # Resuming reuses segment 1 without recalling stream for segment 1
        stream_calls["count"] = 10  # marker > 2 so next calls complete cleanly

        @contextmanager
        def _resume_stream(method, url, json=None, timeout=None, trust_env=False):
            stream_calls["count"] += 1
            prompt_txt = (json or {}).get("prompt", "")
            if "summary" in ((json or {}).get("format") or {}).get("properties", {}):
                assert "parça 1/" not in prompt_txt, "Segment 1 should have been loaded from checkpoint!"
                out = _make_section_out("Kaya mekaniği ikinci parça özeti.")
            else:
                out = _make_doc_out("Uzun rapor tam özeti.")
            yield _FakeStreamResp([
                '{"response": ' + __import__("json").dumps(__import__("json").dumps(out, ensure_ascii=False)) + ', "done": true}'
            ])

        _mock_share_stream(vm, monkeypatch, _resume_stream)
        res_start2 = client.post("/api/jobs/start")
        assert res_start2.status_code == 200
        vm.jobs_vm._thread.join(timeout=6.0)

        final_overview = client.get("/api/jobs/overview").json()
        assert final_overview["pending_count"] == 0
        assert final_overview["failed_count"] == 0
        assert final_overview["last_error"] is None
        assert final_overview["last_stop_message"] is None
        assert final_overview["document_summary"]["completed_docs"] == 1
    finally:
        vm.close()


def test_pre_start_stop_race_condition_does_not_clear_stop_signal(tmp_path: Path, monkeypatch):
    """Başlatmadan hemen sonra readiness aşamasında durdurma basılırsa işçi göreve başlamadan durmalıdır."""
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "tek.md").write_text("# Tek\nKısa içerik.\n", encoding="utf-8")

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "pre_stop.db")
    try:
        vm.engine.scan_and_index([archive])
        entered_readiness = threading.Event()
        release_readiness = threading.Event()

        ollama: OllamaModel = vm.engine.ollama
        monkeypatch.setattr(ollama, "is_available", lambda: True)

        def _slow_readiness(model_name=None):
            entered_readiness.set()
            release_readiness.wait(timeout=6.0)
            return "digest"

        _connect_shared_model(vm)
        monkeypatch.setattr(vm.engine.deep_model, "get_model_digest", _slow_readiness)
        model_mock = MagicMock(side_effect=AssertionError("Model must not be called after pre-start stop"))
        vm.engine.deep_model.generate_structured_json = model_mock
        client = _jobs_client(vm)

        assert client.post("/api/jobs/start").json()["started"] is True
        assert entered_readiness.wait(timeout=5.0)

        stop_res = client.post("/api/jobs/stop").json()
        assert stop_res["stop_requested"] is True

        release_readiness.set()
        vm.jobs_vm._thread.join(timeout=5.0)

        overview = client.get("/api/jobs/overview").json()
        assert overview["is_running"] is False
        assert overview["last_error"] is None
        assert overview["last_stop_message"]
        assert overview["live_status"]["phase"] == "paused"
        assert overview["completed_count"] == 0
        assert model_mock.call_count == 0
    finally:
        vm.close()


def test_offline_share_does_not_consume_queue_retries(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "belge.md").write_text("# Başlık\nİçerik.\n", encoding="utf-8")

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "missing_model.db")
    try:
        vm.engine.scan_and_index([archive])
        share = vm.engine.shared_models.register("Çevrimdışı bilgisayar", "qwen3.5:4b")
        client = _jobs_client(vm)
        response = client.post("/api/jobs/start", json={"model": "shared:" + share["id"]})
        assert response.status_code == 409
        assert not client.get("/api/jobs/overview").json()["is_running"]
        attempts = vm.engine.catalog._conn.execute("SELECT SUM(attempt_count) FROM processing_jobs").fetchone()[0]
        assert attempts == 0
    finally:
        vm.close()


def test_deep_analysis_redesigned_ui_and_overview_filters(tmp_path: Path):
    """Web arayüzü yeni aşama/sıralı kuyruk bileşenlerini içermeli ve /api/jobs/overview filtrelemeyi desteklemelidir."""
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "birinci.md").write_text("# B1\nBirinci.\n", encoding="utf-8")
    (archive / "ikinci.md").write_text("# B2\nİkinci.\n", encoding="utf-8")

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "ui_filter.db")
    try:
        vm.engine.scan_and_index([archive])
        docs = sorted(vm.engine.catalog.get_all_documents(), key=lambda d: int(d["id"]))
        vm.engine.catalog._conn.execute(
            "UPDATE processing_jobs SET status='completed', attempt_count=1 WHERE doc_id=?",
            (docs[0]["id"],),
        )
        vm.engine.catalog._conn.commit()

        app = create_app(vm)
        client = TestClient(app)

        html = client.get("/").text
        css = client.get("/static/dashboard.css").text
        js = client.get("/static/dashboard.js").text

        for marker in (
            'id="job-state"',
            'id="jobs-stages"',
            'id="jobs-live-box"',
            'id="jobs-doc-queue-body"',
            'id="jobs-doc-filters"',
            'id="jobs-events-list"',
            'id="job-status-banner"',
        ):
            assert marker in html
        assert ".jobs-stepper" in css
        assert ".jobs-live-box" in css
        assert "DURDURULUYOR" in js
        assert "formatDurationTr" in js
        assert "doc_filter" in js

        completed_only = client.get("/api/jobs/overview", params={"doc_filter": "completed"}).json()
        assert completed_only["document_summary"]["total_docs"] == 2
        assert completed_only["document_summary"]["completed_docs"] == 1
        assert len(completed_only["document_queue"]) == 1
        assert completed_only["document_queue"][0]["doc_status"] == "completed"

        active_only = client.get("/api/jobs/overview", params={"doc_filter": "active"}).json()
        assert len(active_only["document_queue"]) == 1
        assert active_only["document_queue"][0]["doc_status"] == "pending"
    finally:
        vm.close()


def test_live_stream_thinking_and_generating_progress_and_fast_prepare(tmp_path: Path, monkeypatch):
    """Akışlı model çağrısında düşünme/üretim karakter sayacı canlı görünmeli ve sürüm hazırlığı hızlı tamamlanmalıdır."""
    archive = tmp_path / "archive"
    archive.mkdir()
    for i in range(1, 6):
        (archive / f"dosya_{i}.md").write_text(f"# Başlık {i}\nKısa metin bloğu.\n", encoding="utf-8")

    saw_thinking = threading.Event()
    release_gen = threading.Event()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "stream_tele.db")
    try:
        vm.engine.scan_and_index([archive])
        t0 = time.perf_counter()
        v_id = vm.engine.deep_index_service.prepare_model_version("fast-digest-1")
        assert (time.perf_counter() - t0) < 2.0
        assert vm.engine.catalog.get_current_index_version_id() == v_id

        ollama: OllamaModel = vm.engine.ollama
        monkeypatch.setattr(ollama, "is_available", lambda: True)
        monkeypatch.setattr(ollama, "_fetch_tags", lambda timeout=2.0: [])
        monkeypatch.setattr("workers.indexing_worker.sync_catalog_vectors", lambda *a, **kw: None)
        monkeypatch.setattr(
            ollama,
            "readiness",
            lambda: {"ready": True, "service_available": True, "model_digest": "fast-digest-1"},
        )

        call_idx = {"n": 0}

        class _StreamResp:
            def raise_for_status(self):
                return None

            def iter_lines(self):
                call_idx["n"] += 1
                if call_idx["n"] == 1:
                    yield json.dumps({"thinking": "Analiz ediliyor... ", "done": False}, ensure_ascii=False)
                    saw_thinking.set()
                    release_gen.wait(timeout=6.0)
                    out = _make_section_out("Kısa özet.")
                    yield json.dumps({"response": json.dumps(out, ensure_ascii=False), "done": True}, ensure_ascii=False)
                else:
                    # Remaining calls finish immediately
                    if call_idx["n"] % 2 == 1:
                        out = _make_section_out("Kısa özet.")
                    else:
                        out = _make_doc_out("Belge özeti.")
                    yield json.dumps({"response": json.dumps(out, ensure_ascii=False), "done": True}, ensure_ascii=False)

        @contextmanager
        def _fake_stream(method, url, json=None, timeout=None, trust_env=False):
            yield _StreamResp()

        _mock_share_stream(vm, monkeypatch, _fake_stream)
        _connect_shared_model(vm)
        monkeypatch.setattr(vm.engine.deep_model, "get_model_digest", lambda name=None: "fast-digest-1")
        client = _jobs_client(vm)

        assert client.post("/api/jobs/start").json()["started"] is True
        assert saw_thinking.wait(timeout=5.0), "Worker did not emit thinking chunk"

        ov = client.get("/api/jobs/overview").json()
        cur = ov["live_status"]["current_job"]
        assert cur is not None
        assert cur["stream_phase"] == "thinking"
        assert cur["thinking_chars"] > 0
        assert "Düşünme sürüyor" in ov["live_status"]["detail"]

        release_gen.set()
        vm.jobs_vm._thread.join(timeout=8.0)

        done_ov = client.get("/api/jobs/overview").json()
        assert done_ov["is_running"] is False
        assert done_ov["last_error"] is None
        assert done_ov["document_summary"]["completed_docs"] == 5
    finally:
        release_gen.set()
        vm.close()


def test_deterministic_noise_toc_and_schema_min_length(tmp_path: Path):
    """Boş olmayan tüm bölümler (İçindekiler, URL, sayısal, büyük harf dahil) modele ulaşmalı; yalnızca gerçek boş kaynak atlanmalıdır."""
    from services.deep_index_service import DOCUMENT_PROFILE_JSON_SCHEMA, SECTION_SUMMARY_JSON_SCHEMA

    assert SECTION_SUMMARY_JSON_SCHEMA["properties"]["summary"].get("minLength") == 1
    assert DOCUMENT_PROFILE_JSON_SCHEMA["properties"]["overall_summary"].get("minLength") == 1

    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "karma.md").write_text(
        "# Belge Girişi\nwww.turmob.org.tr\nM\nm\n\n"
        "# NİSAN 2025\nwww.turmob.org.tr\nII\nTÜRKİYE SERBEST MUHASEBECİ MALİ MÜŞAVİRLER\n\n"
        "# 4.2. Kamu İdareleri\ntedavi etmek amacıyla işletilen kuruluşlar ...........................................13\n"
        "4.3. Sosyal amaçlı kuruluşlar .......................................................14\n\n"
        "# 649. Diğer Olağan Gelir ve Karlar\n60.010,00\n\n"
        "# Ayırıcı\n:----------------:\n\n"
        "# Gerçek Hüküm\nTemel inşaatı 45 gün sürer. Bedel 12500 TL.\n",
        encoding="utf-8",
    )

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "det_noise.db")
    try:
        vm.engine.scan_and_index([archive])
        doc = vm.engine.catalog.get_all_documents()[0]
        ver = vm.engine.catalog.get_active_document_version(int(doc["id"]))
        vm.engine.catalog._conn.execute(
            "INSERT INTO sections (doc_id, version_id, section_id, section_path, title, element_type, content, level, page_start, page_end, char_start, char_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(doc["id"]), int(ver["id"]), "sec-empty-only", "", "", "section", "   \n  ", 1, 1, 1, 0, 0),
        )
        vm.engine.catalog._conn.commit()
        vm.engine.deep_index_service.prepare_model_version("mock-digest")

        llm_prompts: list[str] = []

        def _fake_json(prompt, json_schema, fallback_data=None):
            llm_prompts.append(prompt)
            if "summary" in json_schema["properties"]:
                out = _make_section_out("Bölüm içeriği analiz edildi.")
                out["has_index_or_findings"] = True
                if "12500 TL" in prompt:
                    out["summary"] = "Temel inşaatı 45 gün sürer ve bedel 12500 TL'dir."
                return out
            return _make_doc_out("Belge kapsamındaki 12500 TL bedel ve 45 gün süre özetlenmiştir.")

        vm.engine.deep_model.generate_structured_json = MagicMock(side_effect=_fake_json)
        res = vm.engine.deep_index_service.process_pending_jobs(batch_size=30, allow_grouped=False)
        assert res["failed_count"] == 0
        assert res["remaining_pending"] == 0

        # 7 dolu bölüm + 1 belge kartı = 8 LLM çağrısı; gerçek boş bölüm (sec-empty-only) empty_verified olarak atlanmalı
        assert len(llm_prompts) == 8
        assert any("12500 TL" in p for p in llm_prompts)
        assert any("60.010,00" in p for p in llm_prompts)
        assert any("4.2. Kamu İdareleri" in p for p in llm_prompts)

        active_idx_id = vm.engine.catalog.get_current_index_version_id()
        empty_prof = vm.engine.catalog._conn.execute(
            "SELECT analysis_state, production_method FROM section_profiles WHERE section_id='sec-empty-only' AND index_version_id=?",
            (active_idx_id,),
        ).fetchone()
        assert empty_prof["analysis_state"] == "empty_verified"
        assert empty_prof["production_method"] == "empty_verified"

        doc_prof = vm.engine.catalog._conn.execute(
            "SELECT analysis_state FROM document_profiles WHERE index_version_id=?",
            (active_idx_id,),
        ).fetchone()
        assert doc_prof["analysis_state"] == "model_generated"
    finally:
        vm.close()


def test_pdf_micro_section_coalescing_and_heading_filters():
    """PDF ayrıştırma tek kelimelik form etiketlerini, yıl satırlarını ve İçindekiler nokta satırlarını bölmemeli ve ofsetleri korumalıdır."""
    from models.schemas import ExtractionResult, FileHealthStatus, StructuralElementType
    from services.document_structure_service import DocumentStructureService

    svc = DocumentStructureService()
    assert svc.classify_line("4.2. Kuruluşlar ...................................... 13")[0] == StructuralElementType.LIST_ITEM
    assert svc.classify_line("2024. YILINDA")[0] == StructuralElementType.PARAGRAPH
    assert svc.classify_line("RIZA")[0] == StructuralElementType.PARAGRAPH
    assert svc.classify_line("GİRİŞ")[0] == StructuralElementType.HEADING

    base = ExtractionResult("ornek.pdf", FileHealthStatus.HEALTHY, "", page_or_sheet_count=3)
    page_blocks = [
        (1, "TÜRKİYE SERBEST MUHASEBECİLER\nVE YEMİNLİ ODALARI BİRLİĞİ\n2024. YILINDA\nELDE EDİLEN\nKURUM KAZANÇLARI\nNİSAN 2025\nwww.turmob.org.tr"),
        (2, "İÇİNDEKİLER\n4.2. Kamu İdareleri ........................ 13\n4.3. Sosyal Kurumlar ........................ 14"),
        (3, "1. PROJE KAPSAMI\nBu bölümde 50000 TL tutarlı iş kalemi ve teknik şartlar ayrıntılı olarak açıklanmaktadır. " * 3),
    ]
    res = svc._parse_text_or_markdown_structured(base, page_blocks=page_blocks, coalesce_micro_sections=True)
    # Kapağın/içindekilerin onlarca mikro bölüme bölünmesi engellenmiş olmalı
    assert len(res.sections) <= 3
    for s in res.sections:
        assert res.full_text[s.char_start:s.char_end] == s.content
    for ch in res.chunks:
        assert res.full_text[ch.char_start:ch.char_end] in ch.text


def test_rolling_speed_excludes_preparing_delay(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    for i in range(1, 5):
        (archive / f"d{i}.md").write_text(f"# Başlık {i}\nMetin {i} içeriği.\n", encoding="utf-8")

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "rolling_speed.db")
    try:
        vm.engine.scan_and_index([archive])
        vm.engine.worker.set_preparing_stage("qwen3.5:4b", "Hazırlık")
        time.sleep(0.55)  # Hazırlık gecikmesi simülasyonu

        def _fast_json(prompt, json_schema, fallback_data=None):
            time.sleep(0.08)
            if "summary" in json_schema["properties"]:
                return _make_section_out("Hızlı bölüm özeti.")
            return _make_doc_out("Hızlı belge özeti.")

        vm.engine.deep_model.generate_structured_json = MagicMock(side_effect=_fast_json)
        stats = vm.engine.worker.run_worker_cycle(max_jobs=10, idle_sleep_sec=0, sync_vectors=False)
        live = vm.engine.worker.get_live_status()

        assert stats["total_succeeded"] == 8
        # Aktif işlem ~0.65s sürdüğü için hız hazırlık (0.55s) yüzünden yarıya düşmemeli
        assert live["live_speed_jobs_per_sec"] is not None
        assert live["live_speed_jobs_per_sec"] >= 4.0
        assert stats["processing_speed_jobs_per_sec"] >= 4.0
    finally:
        vm.close()


