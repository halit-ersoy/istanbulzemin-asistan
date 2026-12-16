"""İstanbulzemin AI — Yetim Kullanıcı Mesajı, Görev Yaşam Döngüsü ve Akış Hata/Kopma Regresyon Testleri."""

from __future__ import annotations

import json
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from services.chat_incident_service import ChatIncidentService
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
    thread = threading.Thread(target=server.run, name="iz-test-orphan-uvicorn", daemon=True)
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
    (archive / "zemin_raporu.md").write_text(
        "# Zemin Etüt Raporu\nProje Kodu: IZM-2026-01\nTaşıma Gücü: 250 kPa\n",
        encoding="utf-8",
    )
    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "orphan_lifecycle.db",
        allow_cloud_for_internal=False,
        allow_cloud_for_confidential=False,
    )
    vm.scan_vm.run_archive_scan([archive])
    return vm


def test_user_message_status_lifecycle_and_update_helper(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]
        direct_user = vm.engine.catalog.append_chat_message(sid, "user", "İlk kontrol sorusu")
        assert direct_user["status"] == "pending"

        assert vm.engine.catalog.update_chat_message_status(int(direct_user["id"]), "completed") is True
        sess = vm.query_vm.get_chat_session(sid)
        assert sess is not None
        assert sess["messages"][0]["status"] == "completed"

        observed_while_running: list[str] = []

        def fake_stream_run(**kwargs):
            cur_sess = vm.query_vm.get_chat_session(sid)
            assert cur_sess is not None
            observed_while_running.append(cur_sess["messages"][-1]["status"])
            yield {"type": "token", "delta": "Tamamlanmış yanıt."}
            yield {
                "type": "done",
                "payload": {
                    "task_id": kwargs.get("task_id") or "task-ok-1",
                    "answer_text": "Tamamlanmış yanıt.",
                    "provider_used": "local_qwen3",
                    "status": "completed",
                    "citations": [],
                },
            }

        vm.query_vm.assistant_service.stream_run = fake_stream_run  # type: ignore[method-assign]
        events = list(vm.query_vm.stream_assistant("İkinci soru", session_id=sid, prefer_cloud=False))
        assert observed_while_running == ["pending"]
        assert any(e.get("type") == "done" for e in events)

        sess_after = vm.query_vm.get_chat_session(sid)
        assert sess_after is not None
        last_user, last_asst = sess_after["messages"][-2], sess_after["messages"][-1]
        assert last_user["role"] == "user" and last_user["status"] == "completed"
        assert last_asst["role"] == "assistant" and last_asst["status"] == "completed"
    finally:
        vm.close()


def test_stream_run_prevalidation_error_and_generator_exit_close_task_runs(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]

        # 1) Doğrudan stream_run ön-doğrulama hatasında (ValueError) task_runs kaydı oluşmalı ve failed kapanmalı
        gen = vm.query_vm.assistant_service.stream_run(
            "Geçersiz yerel model testi",
            prefer_cloud=False,
            local_model="qwen3:8b",
            session_id=sid,
        )
        first_ev = next(gen)
        assert first_ev["type"] == "status"
        pre_tid = first_ev["task_id"]
        assert pre_tid
        with pytest.raises(ValueError, match="bulut veya paylaşılan"):
            next(gen)

        task_row = vm.jobs_vm.get_task(pre_tid)
        assert task_row is not None
        assert task_row["status"] == "failed"
        assert task_row["finished_at"] is not None
        assert task_row["error_message"]

        # 2) HTTP /api/assistant/stream üzerinden ön-doğrulama hatası: yetim kullanıcı mesajı kalmamalı
        client = TestClient(create_app(vm, enforce_auth=False))
        with client.stream(
            "POST",
            "/api/assistant/stream",
            json={
                "question": "Bulut kapalıyken cloud_model hatası",
                "session_id": sid,
                "prefer_cloud": True,
                "cloud_model": "gemini",
            },
        ) as resp:
            assert resp.status_code == 200
            evs = [json.loads(line) for line in resp.iter_lines() if line.strip()]

        err_evs = [e for e in evs if e.get("type") == "error"]
        assert len(err_evs) == 1
        assert err_evs[0].get("task_id")
        assert err_evs[0].get("message_id") is not None

        chat_detail = client.get(f"/api/chats/{sid}").json()
        assert len(chat_detail["messages"]) == 2
        user_msg, asst_msg = chat_detail["messages"][0], chat_detail["messages"][1]
        assert user_msg["role"] == "user" and user_msg["status"] == "failed"
        assert asst_msg["role"] == "assistant" and asst_msg["status"] == "failed"
        assert asst_msg["id"] == err_evs[0]["message_id"]
        assert asst_msg["content"] == err_evs[0]["message"]

        task_http = vm.jobs_vm.get_task(err_evs[0]["task_id"])
        assert task_http is not None
        assert task_http["status"] == "failed"
        assert task_http["finished_at"] is not None

        incidents = ChatIncidentService(vm.engine.catalog).list_incidents("open")["items"]
        assert any(i["kind"] == "stream_failed" and i["message_id"] == asst_msg["id"] for i in incidents)

        # 3) stream_run GeneratorExit (gen.close()) durumunda da task_runs running asılı kalmamalı
        gen_close = vm.query_vm.assistant_service.stream_run("Erken kapatılacak akış", prefer_cloud=False)
        init_ev = next(gen_close)
        close_tid = init_ev["task_id"]
        gen_close.close()
        closed_task = vm.jobs_vm.get_task(close_tid)
        assert closed_task is not None
        assert closed_task["status"] == "cancelled"
        assert closed_task["finished_at"] is not None
        assert closed_task["error_message"]
    finally:
        vm.close()


def test_stream_assistant_error_event_exception_and_early_eof_never_orphan(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        app = create_app(vm, enforce_auth=False)
        client = TestClient(app)

        def scripted_stream(**kwargs):
            q = kwargs["question"]
            tid = kwargs.get("task_id") or f"task-{q}"
            yield {"type": "status", "stage": "plan", "task_id": tid, "message": "Planlandı"}
            if q == "error_event":
                yield {"type": "error", "error_code": "provider_error", "message": "Sağlayıcı yanıt veremedi."}
                return
            if q == "mid_exception":
                yield {"type": "token", "delta": "Kısmi içerik "}
                raise RuntimeError("private internal traceback detail")
            if q == "early_eof":
                yield {"type": "token", "delta": "Yarım kalan çıktı"}
                return

        vm.query_vm.assistant_service.stream_run = scripted_stream  # type: ignore[method-assign]

        for q_name, expected_kind in (
            ("error_event", "stream_failed"),
            ("mid_exception", "stream_failed"),
            ("early_eof", "stream_interrupted"),
        ):
            sid = client.post("/api/chats", json={"mode": "assistant"}).json()["id"]
            with client.stream(
                "POST",
                "/api/assistant/stream",
                json={"question": q_name, "session_id": sid, "prefer_cloud": False},
            ) as resp:
                assert resp.status_code == 200
                evs = [json.loads(ln) for ln in resp.iter_lines() if ln.strip()]

            err_evs = [e for e in evs if e.get("type") == "error"]
            assert len(err_evs) == 1, f"{q_name} için error olayı üretilmedi: {evs}"
            assert err_evs[0].get("task_id")
            assert err_evs[0].get("message_id") is not None

            detail = client.get(f"/api/chats/{sid}").json()
            assert len(detail["messages"]) == 2
            u_msg, a_msg = detail["messages"][0], detail["messages"][1]
            assert u_msg["role"] == "user" and u_msg["status"] == "failed"
            assert a_msg["role"] == "assistant" and a_msg["status"] == "failed"
            assert a_msg["id"] == err_evs[0]["message_id"]
            assert a_msg["content"].strip()

            task_row = vm.jobs_vm.get_task(err_evs[0]["task_id"])
            assert task_row is not None
            assert task_row["status"] == "failed"
            assert task_row["finished_at"] is not None

            inc_rows = [
                i for i in ChatIncidentService(vm.engine.catalog).list_incidents("all")["items"]
                if i["session_id"] == sid
            ]
            assert any(i["kind"] == expected_kind and i["message_id"] == a_msg["id"] for i in inc_rows)
            assert all("private" not in json.dumps(i) for i in inc_rows)
    finally:
        vm.close()


def test_ndjson_client_disconnect_vs_explicit_user_cancel(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        # 1) İstemci bağlantısı beklenmedik şekilde kesilirse (iptal uç noktası çağrılmadan):
        #    assistant status='failed', user status='failed', incident='stream_interrupted' olmalı
        sid_disc = vm.query_vm.create_chat_session(mode="assistant")["id"]
        started_disc = threading.Event()
        exited_disc = threading.Event()
        started_cancel = threading.Event()

        def fake_stream_run(**kwargs):
            ce = kwargs["cancel_event"]
            if kwargs["session_id"] == sid_disc:
                started_disc.set()
                yield {"type": "status", "stage": "plan", "task_id": kwargs["task_id"], "message": "Çalışıyor…"}
                try:
                    ce.wait(timeout=5.0)
                    yield {"type": "token", "delta": "Geç kalan parça"}
                finally:
                    exited_disc.set()
            else:
                started_cancel.set()
                yield {"type": "status", "stage": "plan", "task_id": kwargs["task_id"], "message": "Çalışıyor…"}
                if ce.wait(timeout=5.0):
                    yield {"type": "cancelled", "message": "Görev kullanıcı isteğiyle durduruldu."}
                    return

        vm.query_vm.assistant_service.stream_run = fake_stream_run  # type: ignore[method-assign]
        app = create_app(vm, enforce_auth=False)

        with _run_uvicorn(app) as base_url:
            with httpx.Client(timeout=5.0) as client:
                with client.stream(
                    "POST",
                    f"{base_url}/api/assistant/stream",
                    json={"question": "Kopacak akış", "session_id": sid_disc, "prefer_cloud": False},
                ) as resp:
                    for ln in resp.iter_lines():
                        if ln.strip() and '"init"' not in ln and '"context"' not in ln and '"session"' not in ln:
                            break
            assert started_disc.wait(timeout=2.0)
            assert exited_disc.wait(timeout=3.0)
            # Arka plan işçi finally bloğunun DB'yi kapatması için kısa bekleme
            deadline = time.monotonic() + 2.0
            detail_disc = None
            while time.monotonic() < deadline:
                detail_disc = httpx.get(f"{base_url}/api/chats/{sid_disc}", timeout=2.0).json()
                if len(detail_disc["messages"]) >= 2:
                    break
                time.sleep(0.05)

            assert detail_disc is not None and len(detail_disc["messages"]) == 2
            assert detail_disc["messages"][0]["status"] == "failed"
            assert detail_disc["messages"][1]["role"] == "assistant"
            assert detail_disc["messages"][1]["status"] == "failed"

            disc_incidents = [
                i for i in ChatIncidentService(vm.engine.catalog).list_incidents("all")["items"]
                if i["session_id"] == sid_disc
            ]
            assert any(i["kind"] == "stream_interrupted" and i["message_id"] == detail_disc["messages"][1]["id"] for i in disc_incidents)

            running_tasks = vm.jobs_vm.list_tasks(status="running")
            assert all(t.get("session_id") != sid_disc for t in running_tasks)

            # 2) Açık kullanıcı iptali (POST /api/chats/{sid}/cancel):
            #    cancelled mesajı kalıcı yazılmalı, ancak stream_interrupted/failed incident üretilmemeli
            sid_cancel = vm.query_vm.create_chat_session(mode="assistant")["id"]
            events_cancel: list[dict] = []

            def _trigger_cancel() -> None:
                assert started_cancel.wait(timeout=3.0)
                r = httpx.post(f"{base_url}/api/chats/{sid_cancel}/cancel", timeout=3.0)
                assert r.status_code == 200

            canceller = threading.Thread(target=_trigger_cancel, daemon=True)
            canceller.start()
            with httpx.stream(
                "POST",
                f"{base_url}/api/assistant/stream",
                json={"question": "Kullanıcı iptal edecek", "session_id": sid_cancel, "prefer_cloud": False},
                timeout=5.0,
            ) as r_can:
                for ln in r_can.iter_lines():
                    if ln.strip():
                        events_cancel.append(json.loads(ln))
            canceller.join(timeout=3.0)

            cancel_evs = [e for e in events_cancel if e.get("type") == "cancelled"]
            assert len(cancel_evs) == 1
            assert cancel_evs[0].get("message_id") is not None
            assert cancel_evs[0].get("task_id")

            detail_cancel = httpx.get(f"{base_url}/api/chats/{sid_cancel}", timeout=2.0).json()
            assert len(detail_cancel["messages"]) == 2
            assert detail_cancel["messages"][0]["status"] == "cancelled"
            assert detail_cancel["messages"][1]["role"] == "assistant"
            assert detail_cancel["messages"][1]["status"] == "cancelled"
            assert detail_cancel["messages"][1]["id"] == cancel_evs[0]["message_id"]

            cancel_incidents = [
                i for i in ChatIncidentService(vm.engine.catalog).list_incidents("all")["items"]
                if i["session_id"] == sid_cancel
            ]
            assert cancel_incidents == []
    finally:
        vm.close()


def test_stream_ask_and_ask_assistant_never_leave_orphan_user_messages(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        # 1) stream_ask: error eventi, istisna, erken EOF ve GeneratorExit
        def fake_stream_answer(**kwargs):
            q = kwargs["question"]
            yield {"type": "status", "stage": "plan", "message": "Plan"}
            if q == "ask_error":
                yield {"type": "error", "message": "Arama modeli hata verdi."}
                return
            if q == "ask_exc":
                raise RuntimeError("Arama motoru beklenmeyen hata")
            if q == "ask_eof":
                return
            if q == "ask_close":
                yield {"type": "token", "delta": "Beklemede"}
                time.sleep(0.1)

        vm.engine.stream_answer_question = fake_stream_answer  # type: ignore[method-assign]
        client = TestClient(create_app(vm, enforce_auth=False))

        for q_text, exp_kind in (
            ("ask_error", "stream_failed"),
            ("ask_exc", "stream_failed"),
            ("ask_eof", "stream_interrupted"),
        ):
            sid = vm.query_vm.create_chat_session(mode="local")["id"]
            with client.stream(
                "POST",
                "/api/query/stream",
                json={"question": q_text, "session_id": sid, "prefer_cloud": False},
            ) as resp:
                assert resp.status_code == 200
                evs = [json.loads(ln) for ln in resp.iter_lines() if ln.strip()]
            assert any(e.get("type") == "error" and e.get("message_id") is not None for e in evs)
            sess = vm.query_vm.get_chat_session(sid)
            assert sess is not None and len(sess["messages"]) == 2
            assert sess["messages"][0]["status"] == "failed"
            assert sess["messages"][1]["role"] == "assistant" and sess["messages"][1]["status"] == "failed"
            incs = [i for i in ChatIncidentService(vm.engine.catalog).list_incidents("all")["items"] if i["session_id"] == sid]
            assert any(i["kind"] == exp_kind for i in incs)

        sid_close = vm.query_vm.create_chat_session(mode="local")["id"]
        it_close = vm.query_vm.stream_ask("ask_close", session_id=sid_close, prefer_cloud=False)
        for ev in it_close:
            if ev.get("type") == "token":
                it_close.close()
                break
        sess_close = vm.query_vm.get_chat_session(sid_close)
        assert sess_close is not None and len(sess_close["messages"]) == 2
        assert sess_close["messages"][0]["status"] == "failed"
        assert sess_close["messages"][1]["role"] == "assistant" and sess_close["messages"][1]["status"] == "failed"

        # 2) ask_assistant: istisna ve boş payload durumunda yetim kullanıcı mesajı kalmamalı
        sid_ask_err = vm.query_vm.create_chat_session(mode="assistant")["id"]
        vm.query_vm.assistant_service.run = lambda **kw: (_ for _ in ()).throw(ValueError("Model seçimi geçersiz"))  # type: ignore[method-assign]
        with pytest.raises(ValueError, match="Model seçimi geçersiz"):
            vm.query_vm.ask_assistant("Hatalı istek", session_id=sid_ask_err, prefer_cloud=False)
        sess_ask_err = vm.query_vm.get_chat_session(sid_ask_err)
        assert sess_ask_err is not None and len(sess_ask_err["messages"]) == 2
        assert sess_ask_err["messages"][0]["status"] == "failed"
        assert sess_ask_err["messages"][1]["role"] == "assistant" and sess_ask_err["messages"][1]["status"] == "failed"

        sid_ask_empty = vm.query_vm.create_chat_session(mode="assistant")["id"]
        vm.query_vm.assistant_service.run = lambda **kw: {}  # type: ignore[method-assign]
        res_empty = vm.query_vm.ask_assistant("Boş dönen istek", session_id=sid_ask_empty, prefer_cloud=False)
        assert res_empty["status"] == "failed"
        sess_ask_empty = vm.query_vm.get_chat_session(sid_ask_empty)
        assert sess_ask_empty is not None and len(sess_ask_empty["messages"]) == 2
        assert sess_ask_empty["messages"][0]["status"] == "failed"
        assert sess_ask_empty["messages"][1]["role"] == "assistant" and sess_ask_empty["messages"][1]["status"] == "failed"

        assert vm.jobs_vm.list_tasks(status="running") == []
    finally:
        vm.close()


def test_deleted_session_during_stream_does_not_revive_and_closes_task(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]
        captured_tid: list[str] = []

        def fake_stream_run(**kwargs):
            captured_tid.append(str(kwargs.get("task_id") or ""))
            yield {"type": "status", "stage": "plan", "task_id": kwargs.get("task_id"), "message": "Plan"}
            vm.query_vm.delete_chat_session(sid)
            yield {"type": "token", "delta": "Geç kalan yanıt"}

        vm.query_vm.assistant_service.stream_run = fake_stream_run  # type: ignore[method-assign]
        events = list(vm.query_vm.stream_assistant("Silinecek sohbet", session_id=sid, prefer_cloud=False))
        assert any(e.get("type") == "cancelled" for e in events)
        assert vm.query_vm.get_chat_session(sid) is None
        assert captured_tid and captured_tid[0]
        t_row = vm.jobs_vm.get_task(captured_tid[0])
        assert t_row is not None and t_row["status"] in {"cancelled", "failed"}
        assert t_row["finished_at"] is not None
    finally:
        vm.close()
