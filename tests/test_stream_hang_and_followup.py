"""İstanbulzemin AI — Akış Donması, Oturum Kilidi, İptal ve Devam Turu Regresyon Testleri."""

from __future__ import annotations

import json
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from unittest.mock import MagicMock

import httpx
import uvicorn
from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.conversation_context_service import ConversationContextService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def _run_uvicorn(app) -> Iterator[str]:
    port = _find_free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    thread = threading.Thread(target=server.run, name="iz-test-uvicorn", daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    base_url = f"http://127.0.0.1:{port}"
    while time.monotonic() < deadline:
        if not thread.is_alive():
            raise RuntimeError("Test uvicorn sunucusu erken kapandı.")
        try:
            r = httpx.get(f"{base_url}/api/status", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.05)
    else:
        server.should_exit = True
        thread.join(timeout=2.0)
        raise RuntimeError("Test uvicorn sunucusu zamanında hazır olmadı.")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def _build_main_vm(tmp_path: Path) -> MainViewModel:
    archive = tmp_path / "archive"
    archive.mkdir(exist_ok=True)
    (archive / "ornek_zemin_raporu.md").write_text(
        "# Zemin Etüt Raporu\nProje Kodu: IZM-2026-99\nToplam Tutar: 12000 TL\n",
        encoding="utf-8",
    )
    (archive / "ikinci_sozlesme.md").write_text(
        "# Ek Sözleşme\nProje Kodu: IZM-2026-99\nSüre: 45 gün\n",
        encoding="utf-8",
    )
    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "stream_hang.db",
        allow_cloud_for_internal=False,
        allow_cloud_for_confidential=False,
    )
    vm.scan_vm.run_archive_scan([archive])
    return vm


def test_real_uvicorn_followup_after_failed_turn_and_asgi_security_headers(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        turn_calls: list[dict] = []

        def fake_stream_run(**kwargs):
            turn_calls.append(kwargs)
            n = len(turn_calls)
            yield {"type": "status", "stage": "plan", "message": f"Adım {n} başlatılıyor…"}
            if n == 1:
                yield {
                    "type": "done",
                    "payload": {
                        "task_id": "task-turn-1",
                        "answer_text": "Taslak belge üretilemedi.",
                        "provider_used": "local_qwen3",
                        "status": "failed",
                        "warnings": ["Doğrulama reddedildi: 1,145,608"],
                        "citations": [],
                    },
                }
            else:
                yield {"type": "token", "delta": "İmzalanabilir belge "}
                yield {"type": "token", "delta": "hazırlandı."}
                yield {
                    "type": "done",
                    "payload": {
                        "task_id": "task-turn-2",
                        "answer_text": "İmzalanabilir belge hazırlandı.",
                        "provider_used": "local_qwen3",
                        "status": "completed",
                        "warnings": [],
                        "citations": [],
                    },
                }

        vm.query_vm.assistant_service.stream_run = fake_stream_run  # type: ignore[method-assign]
        app = create_app(vm)

        with _run_uvicorn(app) as base_url:
            # 1) ASGI güvenlik başlıkları ve loopback/Origin koruması
            status_resp = httpx.get(f"{base_url}/api/status", timeout=5.0)
            assert status_resp.status_code == 200
            assert status_resp.headers.get("x-content-type-options") == "nosniff"
            assert status_resp.headers.get("referrer-policy") == "same-origin"
            assert "frame-ancestors 'none'" in (status_resp.headers.get("content-security-policy") or "")

            bad_origin = httpx.get(
                f"{base_url}/api/status",
                headers={"Origin": "https://evil.example"},
                timeout=5.0,
            )
            assert bad_origin.status_code == 403

            bad_host = httpx.get(
                f"{base_url}/api/status",
                headers={"Host": "evil.example"},
                timeout=5.0,
            )
            assert bad_host.status_code == 403

            # 2) Oturum oluştur ve 1. turda failed sonucu al
            sess = httpx.post(f"{base_url}/api/chats", json={"mode": "assistant"}, timeout=5.0).json()
            sid = sess["id"]

            events_1: list[dict] = []
            with httpx.stream(
                "POST",
                f"{base_url}/api/assistant/stream",
                json={"question": "İlk taslağı hazırla", "session_id": sid, "prefer_cloud": False},
                timeout=10.0,
            ) as r1:
                assert r1.status_code == 200
                for line in r1.iter_lines():
                    if line.strip():
                        events_1.append(json.loads(line))
            assert any(e.get("type") == "status" and e.get("stage") == "context" for e in events_1)
            assert any(e.get("type") == "done" and e["payload"]["status"] == "failed" for e in events_1)

            # 3) Aynı session_id üzerinde devam sorusu donmadan akmalı ve tamamlanmalı
            events_2: list[dict] = []
            first_event_ms = None
            t0 = time.monotonic()
            with httpx.stream(
                "POST",
                f"{base_url}/api/assistant/stream",
                json={"question": "olmadı. bana imzalanabilir belge turunde yapman lazim.", "session_id": sid, "prefer_cloud": False},
                timeout=10.0,
            ) as r2:
                assert r2.status_code == 200
                for line in r2.iter_lines():
                    if line.strip():
                        if first_event_ms is None:
                            first_event_ms = (time.monotonic() - t0) * 1000.0
                        events_2.append(json.loads(line))

            assert first_event_ms is not None and first_event_ms < 2000.0
            done_2 = [e for e in events_2 if e.get("type") == "done"]
            assert len(done_2) == 1
            assert done_2[0]["payload"]["status"] == "completed"
            assert len(turn_calls) == 2
            assert len(turn_calls[1]["conversation_history"]) >= 2

            chat_detail = httpx.get(f"{base_url}/api/chats/{sid}", timeout=5.0).json()
            assert len(chat_detail["messages"]) == 4
    finally:
        vm.engine.close()


def test_session_lock_contention_emits_queue_and_timeout_or_proceeds(tmp_path: Path, monkeypatch):
    vm = _build_main_vm(tmp_path)
    try:
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]
        lock = vm.query_vm._get_session_lock(sid)
        assert lock is not None

        # Senaryo A: Kilit uzun süre tutulursa asla sonsuza dek asılı kalmamalı, session_busy vermeli
        monkeypatch.setenv("ISTANBULZEMIN_SESSION_LOCK_TIMEOUT_SEC", "0.4")
        held = threading.Event()
        release = threading.Event()

        def _hold_lock() -> None:
            lock.acquire()
            try:
                held.set()
                release.wait(timeout=5.0)
            finally:
                lock.release()

        holder = threading.Thread(target=_hold_lock, daemon=True)
        holder.start()
        assert held.wait(timeout=2.0)

        try:
            client = TestClient(create_app(vm))
            with client.stream(
                "POST",
                "/api/assistant/stream",
                json={"question": "Kilitteyken sorulan soru", "session_id": sid, "prefer_cloud": False},
            ) as resp:
                assert resp.status_code == 200
                events = [json.loads(line) for line in resp.iter_lines() if line.strip()]
            assert events[0]["type"] == "status"
            assert events[0]["stage"] == "queue"
            assert any(e.get("type") == "error" and e.get("error_code") == "session_busy" for e in events)
        finally:
            release.set()
            holder.join(timeout=2.0)

        # Senaryo B: Önceki işlem kısa sürede biterse bekleyen tur kilidi alıp normal tamamlanmalı
        monkeypatch.setenv("ISTANBULZEMIN_SESSION_LOCK_TIMEOUT_SEC", "2.0")
        vm.query_vm.assistant_service.stream_run = lambda **kw: iter(  # type: ignore[method-assign]
            [
                {"type": "token", "delta": "Kilit açıldıktan sonra yanıt."},
                {"type": "done", "payload": {"answer_text": "Kilit açıldıktan sonra yanıt.", "provider_used": "local_qwen3", "status": "completed", "citations": []}},
            ]
        )

        held2 = threading.Event()

        def _brief_lock() -> None:
            lock.acquire()
            try:
                held2.set()
                time.sleep(0.25)
            finally:
                lock.release()

        holder2 = threading.Thread(target=_brief_lock, daemon=True)
        holder2.start()
        assert held2.wait(timeout=2.0)

        client = TestClient(create_app(vm))
        with client.stream(
            "POST",
            "/api/assistant/stream",
            json={"question": "Kısa bekleme sonrası devam", "session_id": sid, "prefer_cloud": False},
        ) as resp:
            events2 = [json.loads(line) for line in resp.iter_lines() if line.strip()]
        holder2.join(timeout=2.0)

        assert events2[0]["stage"] == "queue"
        assert any(e.get("type") == "done" and e["payload"]["status"] == "completed" for e in events2)
    finally:
        vm.engine.close()


def test_client_disconnect_propagates_cancel_event_and_unblocks_followup(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]
        captured_cancel: dict[str, threading.Event] = {}
        turn_idx = {"n": 0}
        worker_exited = threading.Event()

        def fake_stream_run(**kwargs):
            turn_idx["n"] += 1
            if turn_idx["n"] == 1:
                ce = kwargs.get("cancel_event")
                assert isinstance(ce, threading.Event)
                captured_cancel["ev"] = ce
                yield {"type": "status", "stage": "plan", "task_id": "task-abort-1", "message": "Uzun görev başladı"}
                ce.wait(timeout=5.0)
                worker_exited.set()
                yield {"type": "cancelled", "message": "Bağlantı kesildiği için durduruldu."}
                return
            yield {
                "type": "done",
                "payload": {
                    "answer_text": "İkinci tur serbestçe çalıştı.",
                    "provider_used": "local_qwen3",
                    "status": "completed",
                    "citations": [],
                },
            }

        vm.query_vm.assistant_service.stream_run = fake_stream_run  # type: ignore[method-assign]
        app = create_app(vm)

        with _run_uvicorn(app) as base_url:
            with httpx.Client(timeout=5.0) as client:
                with client.stream(
                    "POST",
                    f"{base_url}/api/assistant/stream",
                    json={"question": "İlk tur yarıda kesilecek", "session_id": sid, "prefer_cloud": False},
                ) as resp:
                    it = resp.iter_lines()
                    first_lines = []
                    for _ in range(3):
                        line = next(it)
                        if line.strip():
                            first_lines.append(json.loads(line))
                        if any(e.get("task_id") == "task-abort-1" for e in first_lines):
                            break

            # İstemci bağlantıyı kesti; cancel_event hızla tetiklenip oturum kilidini serbest bırakmalı
            assert worker_exited.wait(timeout=3.0), "İstemci kopması cancel_event'i tetiklemedi!"
            assert captured_cancel["ev"].is_set()

            events_2: list[dict] = []
            with httpx.stream(
                "POST",
                f"{base_url}/api/assistant/stream",
                json={"question": "Sonraki soru", "session_id": sid, "prefer_cloud": False},
                timeout=5.0,
            ) as r2:
                for line in r2.iter_lines():
                    if line.strip():
                        events_2.append(json.loads(line))
            assert any(e.get("type") == "done" and e["payload"]["status"] == "completed" for e in events_2)
    finally:
        vm.engine.close()


def test_stream_endpoints_emit_error_event_on_pre_yield_and_mid_stream_exceptions(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        app = create_app(vm)
        client = TestClient(app)

        # 1) /api/query/stream: pre-yield exception
        vm.query_vm.stream_ask = MagicMock(side_effect=RuntimeError("Sorgu başlatma hatası"))  # type: ignore[method-assign]
        with client.stream("POST", "/api/query/stream", json={"question": "Test", "prefer_cloud": False}) as r:
            assert r.status_code == 200
            evs = [json.loads(line) for line in r.iter_lines() if line.strip()]
        assert any(e.get("type") == "error" and "Sorgu başlatma hatası" in e.get("message", "") for e in evs)

        # 2) /api/assistant/stream: mid-stream exception
        def failing_assistant_gen(**_kwargs):
            yield {"type": "status", "stage": "init", "message": "Başladı"}
            raise ValueError("Ara adımda çökme")

        vm.query_vm.stream_assistant = failing_assistant_gen  # type: ignore[method-assign]
        with client.stream("POST", "/api/assistant/stream", json={"question": "Test", "prefer_cloud": False}) as r:
            assert r.status_code == 200
            evs = [json.loads(line) for line in r.iter_lines() if line.strip()]
        assert evs[0]["type"] == "status"
        assert any(e.get("type") == "error" and e.get("error_code") == "ValueError" for e in evs)

        # 3) /api/research/stream: exception inside research()
        vm.query_vm.research = MagicMock(side_effect=RuntimeError("Araştırma çöktü"))  # type: ignore[method-assign]
        with client.stream("POST", "/api/research/stream", json={"query": "Test", "prefer_cloud": False}) as r:
            assert r.status_code == 200
            evs = [json.loads(line) for line in r.iter_lines() if line.strip()]
        assert evs[0]["type"] == "status"
        assert any(e.get("type") == "error" and "Araştırma çöktü" in e.get("message", "") for e in evs)
    finally:
        vm.engine.close()


def test_conversation_context_prepare_fetches_catalog_once_across_history(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "belge_alfa.md").write_text("# Alfa\nProje Kodu: IZM-2026-01\n", encoding="utf-8")
    (archive / "belge_beta.md").write_text("# Beta\nProje Kodu: IZM-2026-01\n", encoding="utf-8")
    (archive / "belge_gama.md").write_text("# Gama\nProje Kodu: IZM-2025-10\n", encoding="utf-8")

    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=tmp_path / "ctx_cache.db",
    )
    try:
        engine.scan_and_index([archive])
        original_get_all = engine.catalog.get_all_documents
        call_count = {"n": 0}

        def counted_get_all():
            call_count["n"] += 1
            return original_get_all()

        engine.catalog.get_all_documents = counted_get_all  # type: ignore[method-assign]
        ctx_svc = ConversationContextService(engine.catalog)

        prior_messages = [
            {"role": "user", "content": "belge_alfa dosyasında durum nedir?", "citations": [{"doc_id": 1, "file_name": "belge_alfa.md"}]},
            {"role": "assistant", "content": "Alfa özeti", "citations": [{"doc_id": 1, "file_name": "belge_alfa.md"}]},
            {"role": "user", "content": "IZM-2026-01 kapsamında 2026 yılı kayıtları?", "citations": []},
            {"role": "assistant", "content": "2026 özeti", "citations": []},
            {"role": "user", "content": "belge_beta belgesine de bak", "citations": [{"doc_id": 2, "file_name": "belge_beta.md"}]},
        ]
        prepared = ctx_svc.prepare(
            session_id="sess-cache-1",
            current_query="diğer belge hakkında özet ver",
            prior_messages=prior_messages,
        )
        assert call_count["n"] <= 1
        assert prepared.session_id == "sess-cache-1"
    finally:
        engine.close()


def test_frontend_stream_cancel_and_timeout_contract():
    root = Path(__file__).resolve().parent.parent
    html_text = (root / "views" / "templates" / "index.html").read_text(encoding="utf-8")
    js_text = (root / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")
    css_text = (root / "views" / "static" / "dashboard.css").read_text(encoding="utf-8")

    assert 'id="query-cancel-btn"' in html_text
    assert ".composer-submit-group" in css_text
    assert ".button.danger-ghost" in css_text

    for required_token in (
        "firstEventTimeoutMs",
        "idleTimeoutMs",
        "new AbortController()",
        "ev.type==='error'",
        "ev.type==='cancelled'",
        "/api/tasks/${encodeURIComponent(state.activeTaskId)}/cancel",
        "window.addEventListener('pagehide'",
        "signal:abortController.signal",
    ):
        assert required_token in js_text, f"dashboard.js içinde eksik sözleşme parçası: {required_token}"


def test_lan_host_security_middleware(tmp_path: Path, monkeypatch):
    from views.web_view import _is_allowed_request_host

    monkeypatch.delenv("ISTANBULZEMIN_ALLOW_LAN", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_BIND_HOST", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_HOST", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_ALLOWED_HOSTS", raising=False)

    assert _is_allowed_request_host("127.0.0.1") is True
    assert _is_allowed_request_host("192.168.1.50") is False
    assert _is_allowed_request_host("evil.example") is False

    monkeypatch.setenv("ISTANBULZEMIN_HOST", "0.0.0.0")
    assert _is_allowed_request_host("192.168.1.50") is True
    assert _is_allowed_request_host("10.0.0.12") is True
    assert _is_allowed_request_host("asistan.istanbulzemin.com") is True
    assert _is_allowed_request_host("evil.example") is False

    monkeypatch.setenv("ISTANBULZEMIN_ALLOWED_HOSTS", "asistan.ofis.internal")
    assert _is_allowed_request_host("asistan.ofis.internal") is True

    vm = MainViewModel(
        allowed_roots=[tmp_path],
        db_path=tmp_path / "lan_sec.db",
        qdrant_path=tmp_path / "lan_sec.qdrant",
    )
    try:
        app = create_app(vm)
        with _run_uvicorn(app) as base_url:
            ok_lan_ip = httpx.get(
                f"{base_url}/api/status",
                headers={"Host": "192.168.1.50:8000", "Origin": "http://192.168.1.50:8000"},
                timeout=5.0,
            )
            assert ok_lan_ip.status_code == 200

            ok_domain = httpx.get(
                f"{base_url}/api/status",
                headers={"Host": "asistan.istanbulzemin.com", "Origin": "https://asistan.istanbulzemin.com:443"},
                timeout=5.0,
            )
            assert ok_domain.status_code == 200

            bad_origin = httpx.get(
                f"{base_url}/api/status",
                headers={"Host": "192.168.1.50:8000", "Origin": "https://evil.example"},
                timeout=5.0,
            )
            assert bad_origin.status_code == 403

            bad_host = httpx.get(
                f"{base_url}/api/status",
                headers={"Host": "evil.example"},
                timeout=5.0,
            )
            assert bad_host.status_code == 403
    finally:
        vm.close()


def test_local_tls_cert_generation_when_openssl_available(tmp_path: Path):
    from main import _ensure_local_tls_cert, _find_openssl_exe

    if _find_openssl_exe() is None:
        return
    pair = _ensure_local_tls_cert(ssl_dir=tmp_path / "ssl", lan_ip="192.168.1.50")
    assert pair is not None
    cert_file, key_file = pair
    assert cert_file.is_file() and cert_file.stat().st_size > 100
    assert key_file.is_file() and key_file.stat().st_size > 100


def test_gemini_blocked_stream_closes_immediately_on_cancel(monkeypatch):
    from models.provider_model import ProviderModel
    from models.schemas import SecurityPolicy

    provider = ProviderModel(SecurityPolicy(allowed_roots=[]), gemini_api_key="test-key", gemini_model="gemini-3.8-flash")
    cancel_ev = threading.Event()
    closed_ev = threading.Event()

    class BlockingResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def close(self):
            closed_ev.set()

        def iter_lines(self):
            # Sunucu henüz hiç token göndermeden (thinking fazında) bloke olur
            closed_ev.wait(timeout=5.0)
            if not closed_ev.is_set():
                yield 'data: {"candidates":[{"content":{"parts":[{"text":"gecikmis"}]}}]}'

    monkeypatch.setattr("models.provider_model.httpx.stream", lambda *a, **kw: BlockingResp())

    timer = threading.Timer(0.15, cancel_ev.set)
    timer.start()
    started = time.monotonic()
    try:
        events = list(provider.stream_gemini_api("Uzun düşünülecek soru", cancel_event=cancel_ev))
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert closed_ev.is_set()
    assert elapsed < 1.5
    assert events[-1]["type"] == "cancelled"


def test_session_cancel_endpoint_and_cancel_previous_unblock_new_request(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]
        old_started = threading.Event()
        old_cancelled = threading.Event()
        call_no = {"n": 0}

        def fake_stream_run(**kwargs):
            call_no["n"] += 1
            if call_no["n"] == 1:
                ce = kwargs["cancel_event"]
                old_started.set()
                if ce.wait(timeout=5.0):
                    old_cancelled.set()
                    yield {"type": "cancelled", "message": "Yeni istek veya durdurma ile iptal edildi."}
                    return
                yield {"type": "done", "payload": {"answer_text": "Eski işlem tamamlandı", "status": "completed", "citations": []}}
                return
            yield {"type": "token", "delta": "Yeni istek yanıtı"}
            yield {"type": "done", "payload": {"answer_text": "Yeni istek yanıtı", "status": "completed", "citations": [], "provider_used": "local_qwen3"}}

        vm.query_vm.assistant_service.stream_run = fake_stream_run  # type: ignore[method-assign]
        app = create_app(vm)

        with _run_uvicorn(app) as base_url:
            t1_done = threading.Event()

            def _run_slow_first():
                with httpx.stream(
                    "POST",
                    f"{base_url}/api/assistant/stream",
                    json={"question": "İlk yavaş istek", "session_id": sid, "prefer_cloud": False},
                    timeout=10.0,
                ) as resp:
                    list(resp.iter_lines())
                t1_done.set()

            th = threading.Thread(target=_run_slow_first, daemon=True)
            th.start()
            assert old_started.wait(timeout=3.0)

            # 1) Yeni istek cancel_previous=True ile geldiğinde önceki görevi anında iptal edip çalışmalı
            with httpx.stream(
                "POST",
                f"{base_url}/api/assistant/stream",
                json={"question": "Yeni hızlı istek", "session_id": sid, "prefer_cloud": False, "cancel_previous": True},
                timeout=10.0,
            ) as resp2:
                assert resp2.status_code == 200
                events2 = [json.loads(ln) for ln in resp2.iter_lines() if ln.strip()]

            assert old_cancelled.wait(timeout=2.0)
            assert t1_done.wait(timeout=2.0)
            assert any(e.get("type") == "done" and e["payload"]["answer_text"] == "Yeni istek yanıtı" for e in events2)

            # 2) Doğrudan POST /api/chats/{sid}/cancel uç noktası da çalışan görevi durdurmalı
            old_cancelled.clear()
            old_started.clear()
            call_no["n"] = 0
            th2 = threading.Thread(target=_run_slow_first, daemon=True)
            th2.start()
            assert old_started.wait(timeout=3.0)
            r_cancel = httpx.post(f"{base_url}/api/chats/{sid}/cancel", timeout=5.0)
            assert r_cancel.status_code == 200
            assert r_cancel.json()["cancelled_events"] >= 1
            assert old_cancelled.wait(timeout=2.0)
            th2.join(timeout=2.0)

        root = Path(__file__).resolve().parent.parent
        js_text = (root / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")
        assert "cancelServerActiveWork" in js_text
        assert "payload.cancel_previous=true" in js_text
        assert "/api/chats/${encodeURIComponent(" in js_text
    finally:
        vm.engine.close()


