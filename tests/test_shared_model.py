import json
import io
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from urllib.error import HTTPError

from services import local_model_sharing
from tests.test_auth_and_permissions import _build_env
from views.static import shared_model_worker


def test_shared_model_pairing_and_server_archive_search(tmp_path):
    vm, app, default_model_prompts = _build_env(tmp_path)
    vm.engine.provider.shared_models = vm.engine.shared_models
    try:
        with (
            TestClient(app, base_url="https://testserver") as admin,
            TestClient(app, base_url="https://testserver") as workstation,
            TestClient(app) as http_client,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            registration = {"label": "Test bilgisayarı", "model": "qwen3:8b"}
            assert workstation.post("/api/models/shared", json=registration).status_code == 401
            login = {"email": "admin@istanbulzemin.com", "password": "12345678"}
            assert http_client.post("/api/auth/login", json=login).status_code == 200
            assert http_client.post("/api/models/shared", json=registration).status_code == 403
            assert admin.post("/api/auth/login", json=login).status_code == 200
            created = admin.post("/api/models/shared", json=registration)
            assert created.status_code == 201
            share = created.json()
            root = "/api/models/shared/" + share["id"]
            headers = {"Authorization": "Bearer " + share["token"]}
            assert share["token"] not in admin.get("/api/models/shared").text
            assert "shared_models" not in workstation.get("/api/workspace/models").json()
            assert workstation.post(root + "/poll", json={"model": "qwen3:8b"}).status_code == 401
            assert workstation.post(root + "/poll", headers=headers, json={"model": "other:latest"}).status_code == 409
            assert workstation.post(root + "/poll", headers=headers, json={"model": "qwen3:8b"}).json() == {"job": None}
            models = admin.get("/api/workspace/models").json()["shared_models"]
            assert models[0]["online"]
            choice = models[0]["choice"]
            query = {"question": "İkitelli parsel zemin taşıma gücü nedir?", "local_model": choice}
            assert workstation.post("/api/assistant/stream", json=query).status_code == 401

            sid = admin.post("/api/chats", json={"mode": "assistant"}).json()["id"]
            request = pool.submit(admin.post, "/api/assistant/stream", json={**query, "session_id": sid})

            def next_job(*, after_answer=False):
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline and (after_answer or not request.done()):
                    reply = workstation.post(root + "/poll", headers=headers, json={"model": "qwen3:8b"})
                    assert reply.status_code == 200
                    if reply.json()["job"]:
                        return reply.json()["job"]
                    time.sleep(0.03)
                raise AssertionError("Sohbet isteği paylaşılan modele ulaşmadı.")

            def respond(job, message):
                result = workstation.post(root + "/report", headers=headers, json={
                    "job_id": job["id"], "finished": True,
                    "events": [{"type": "token", "delta": message}],
                })
                assert result.json()["accepted"]

            first = next_job()
            assert query["question"] in first["prompt"]
            respond(first, json.dumps({"tool": "search_archive", "args": {"query": "İkitelli parsel zemin taşıma gücü"}}))
            second = next_job()
            assert "GIZLI_ARSIV_VERISI_XYZ" in second["prompt"]
            respond(second, "İkitelli parsel zemin taşıma gücü 315 kPa.")
            output = request.result(timeout=10)
            events = [json.loads(line) for line in output.text.splitlines()]
            payload = next(event["payload"] for event in events if event["type"] == "done")
            assert "315 kPa" in payload["answer_text"]
            assert any(source.get("file_name") == "gizli_saha_raporu.txt" for source in payload["citations"])
            assert default_model_prompts == []

            # Başlık işi tamamlanmadan asistan yanıtı teslim edilmiş olmalı.
            title_job = next_job(after_answer=True)
            assert "sohbet başlığı" in title_job["prompt"]
            assert query["question"] in title_job["prompt"]
            respond(title_job, "İkitelli Parseli Zemin Taşıma Gücü")
            assert payload["session_id"] == sid
            vm.query_vm.assistant_service.chat_title_service.wait_for_pending(sid)
            session = admin.get(f"/api/chats/{sid}").json()
            assert session["title"] == "İkitelli Parseli Zemin Taşıma Gücü"
            assert session["title_source"] == "auto_llm"
            assert next(item for item in admin.get("/api/chats").json() if item["id"] == sid)["title"] == session["title"]

            assert admin.delete(root).json()["revoked"]
            assert workstation.post(root + "/poll", headers=headers, json={"model": "qwen3:8b"}).status_code == 401
            offline = admin.post("/api/assistant/stream", json=query)
            assert "çevrimdışı" in offline.text
    finally:
        vm.close()


def test_shared_model_foreground_request_replaces_background_title(tmp_path):
    vm, _, _ = _build_env(tmp_path)
    try:
        shared = vm.engine.shared_models
        model = "qwen3:8b"
        share = shared.register("Test PC", model)
        share_id, token = share["id"], share["token"]
        choice = f"shared:{share_id}"
        shared.poll(share_id, token, model)

        def wait_for_job():
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                job = shared.poll(share_id, token, model)
                if job is not None:
                    return job
                time.sleep(0.02)
            raise AssertionError("Model işi kuyruğa ulaşmadı.")

        with ThreadPoolExecutor(max_workers=2) as pool:
            title = pool.submit(lambda: list(shared.stream(choice, "Başlık", background=True)))
            title_job = wait_for_job()
            answer = pool.submit(lambda: list(shared.stream(choice, "Yeni soru")))
            assert title.result(timeout=3)[-1]["type"] == "error"
            answer_job = wait_for_job()
            assert answer_job["prompt"] == "Yeni soru"
            assert not shared.publish(share_id, token, title_job["id"], [], True)
            events = [{"type": "token", "delta": "Yanıt"}]
            assert shared.publish(share_id, token, answer_job["id"], events, True)
            assert answer.result(timeout=3) == events
    finally:
        vm.close()


def test_workstation_starts_pairing_and_admin_claims_code_once(tmp_path):
    vm, app, _ = _build_env(tmp_path)
    try:
        with TestClient(app, base_url="https://testserver") as worker, TestClient(app, base_url="https://testserver") as admin:
            base = "/api/models/shared"
            created = worker.post(base + "/offers", json={"label": "Test PC", "model": "qwen3:8b"})
            assert created.status_code == 201
            offer = created.json()
            code = {"code": offer["code"]}
            bearer = {"Authorization": "Bearer " + offer["token"]}
            assert worker.post(base + "/claim", json=code).status_code == 401
            assert worker.post(base + "/offers/status", json=code).status_code == 401
            assert worker.post(base + "/offers/status", json=code, headers=bearer).json() == {"share_id": None}
            assert admin.post("/api/auth/login", json={
                "email": "admin@istanbulzemin.com", "password": "12345678",
            }).status_code == 200
            bundle = admin.get(base + "/windows")
            assert bundle.status_code == 200
            assert bundle.headers["Content-Disposition"].endswith('.pyw"')
            assert bundle.content.startswith(b"#!/usr/bin/env python3\n")
            with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
                assert set(archive.namelist()) == {"__main__.py", "shared_model_window.py", "shared_model_worker.py"}
                assert b"https://testserver" in archive.read("__main__.py")
            compiler = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
            if compiler.is_file():
                launcher = admin.get(base + "/windows-launcher")
                assert launcher.status_code == 200
                assert launcher.content.startswith(b"MZ")
                assert b"PK" in launcher.content
            linked = admin.post(base + "/claim", json=code).json()
            assert "token" not in linked
            assert linked["model"] == "qwen3:8b"
            assert admin.post(base + "/claim", json=code).status_code == 404
            assert worker.post(base + "/offers/status", json=code, headers=bearer).json() == {"share_id": linked["id"]}
            assert worker.post(base + "/" + linked["id"] + "/poll", json={
                "model": "qwen3:8b",
            }, headers=bearer).json() == {"job": None}
            assert admin.get(base).json()[0]["online"]
            second = worker.post(base + "/offers", json={"label": "Second PC", "model": "qwen3:8b"}).json()
            assert worker.post(base + "/offers/withdraw", json={"code": second["code"]}, headers={
                "Authorization": "Bearer " + second["token"],
            }).json()["ok"]
            assert admin.post(base + "/claim", json={"code": second["code"]}).status_code == 404
    finally:
        vm.close()


def test_shared_model_http_allows_lan_and_packages_real_server_address(tmp_path, monkeypatch):
    monkeypatch.setenv("ISTANBULZEMIN_ALLOWED_HOSTS", "yakup.local")
    vm, app, _ = _build_env(tmp_path)
    login = {"email": "admin@istanbulzemin.com", "password": "12345678"}
    base = "/api/models/shared"
    model = {"label": "Ofis", "model": "qwen3.5:4b"}
    try:
        with (
            TestClient(app, base_url="http://yakup.local", client=("192.168.2.20", 50000)) as office,
            TestClient(app, base_url="http://yakup.local", client=("198.51.100.12", 50000)) as outside,
            TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as localhost,
        ):
            assert office.post("/api/auth/login", json=login).status_code == 200
            assert office.post(base + "/offers", json=model).status_code == 201
            assert outside.post(base + "/offers", json=model).status_code == 403
            assert "shared_models" in office.get("/api/workspace/models").json()
            offer = office.post(base + "/offers", json=model).json()
            pair = office.post(base + "/claim", json={"code": offer["code"]}).json()
            token = {"Authorization": "Bearer " + offer["token"]}
            assert office.post(base + "/" + pair["id"] + "/poll", headers=token,
                               json={"model": model["model"]}).status_code == 200
            assert outside.post(base + "/" + pair["id"] + "/poll", headers=token,
                                 json={"model": model["model"]}).status_code == 403
            assert localhost.post("/api/auth/login", json=login).status_code == 200
            with zipfile.ZipFile(io.BytesIO(office.get(base + "/windows").content)) as archive:
                assert b"main('http://yakup.local')" in archive.read("__main__.py")
            monkeypatch.delenv("ISTANBULZEMIN_SHARED_MODEL_SERVER_URL", raising=False)
            with zipfile.ZipFile(io.BytesIO(localhost.get(base + "/windows").content)) as archive:
                assert b"main('')" in archive.read("__main__.py")
            monkeypatch.setenv("ISTANBULZEMIN_SHARED_MODEL_SERVER_URL", "http://yakup.local")
            with zipfile.ZipFile(io.BytesIO(localhost.get(base + "/windows").content)) as archive:
                assert b"main('http://yakup.local')" in archive.read("__main__.py")
    finally:
        vm.close()


def test_worker_pins_lan_http_to_private_dns_result(monkeypatch):
    import pytest

    monkeypatch.setattr(shared_model_worker.socket, "getaddrinfo", lambda *a, **kw: [
        (23, 1, 6, "", ("fe80::1", 80, 0, 18)),
        (2, 1, 6, "", ("192.168.2.143", 80)),
    ])
    assert shared_model_worker._pin_lan_http("http://Yakup.local/api/models/shared/offers") == (
        "http://192.168.2.143:80/api/models/shared/offers", "Yakup.local",
    )
    monkeypatch.setattr(shared_model_worker.socket, "getaddrinfo", lambda *a, **kw: [
        (2, 1, 6, "", ("8.8.8.8", 80)),
    ])
    with pytest.raises(PermissionError):
        shared_model_worker._pin_lan_http("http://not-local.example/api/models/shared/offers")


def test_workstation_app_shares_model_in_background(tmp_path, monkeypatch):
    monkeypatch.setenv("ISTANBULZEMIN_ALLOWED_HOSTS", "yakup.local")
    monkeypatch.setenv("ISTANBULZEMIN_SHARED_MODEL_SERVER_URL", "http://yakup.local")
    model = "qwen3.5:4b"
    monkeypatch.setattr(shared_model_worker, "local_models", lambda: ["nomic-embed-text", model])
    vm, app, _ = _build_env(tmp_path)
    login = {"email": "admin@istanbulzemin.com", "password": "12345678"}
    sharing = "/api/models/local/share"

    def wait_for(client, expected):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = client.get(sharing).json()
            if status["state"] in {expected, "error"}:
                assert status["state"] == expected, status
                return status
            time.sleep(0.05)
        raise AssertionError(f"Paylaşım {expected} durumuna geçmedi.")

    try:
        with (
            TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as local,
            TestClient(app, base_url="http://yakup.local", client=("192.168.2.20", 50000)) as office,
            TestClient(app, base_url="http://127.0.0.1", client=("192.168.2.20", 50001)) as lan,
        ):
            def exchange(url, body, token=None):
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                reply = office.post(url, json=body, headers=headers)
                if not reply.is_success:
                    raise HTTPError(url, reply.status_code, reply.text, None, None)
                return reply.json()

            monkeypatch.setattr(local_model_sharing, "_exchange", exchange)
            assert local.get(sharing).status_code == 401
            for client in (local, office, lan):
                assert client.post("/api/auth/login", json=login).status_code == 200
            assert local.get(sharing + "?include_models=true").json()["models"] == [model]
            assert office.post(sharing, json={"model": model}).status_code == 403
            assert lan.post(sharing, json={"model": model}).status_code == 403
            assert local.post(sharing, json={"model": model}).status_code == 202
            pending = wait_for(local, "waiting")
            assert pending["server"] == "http://yakup.local"
            assert "token" not in pending
            assert local.post(sharing, json={"model": model}).status_code == 409
            share = office.post("/api/models/shared/claim", json={"code": pending["code"]})
            assert share.status_code == 200
            assert "code" not in wait_for(local, "connected")
            assert office.post(f"/api/models/shared/{share.json()['id']}/disconnect", json={}).status_code == 401
            assert office.get("/api/models/shared").json()[0]["online"]
            assert local.delete(sharing).status_code == 200
            wait_for(local, "idle")
            assert office.get("/api/models/shared").json() == []
    finally:
        vm.close()

def test_deep_analysis_dispatches_only_to_connected_shared_model(tmp_path, monkeypatch):
    from threading import Event

    vm, app, _ = _build_env(tmp_path)
    completed = Event()
    results = []
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}
    model_name = "qwen3.8:4b"

    def run_cycle(**kwargs):
        assert kwargs["model_digest"]
        model = vm.engine.worker.service.model
        results.append(model.generate_structured_json("Derin analiz denemesi", schema))
        completed.set()
        return {}

    monkeypatch.setattr(vm.engine.worker, "run_worker_cycle", run_cycle)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            assert client.post("/api/auth/login", json={
                "email": "admin@istanbulzemin.com", "password": "12345678",
            }).status_code == 200
            assert client.post("/api/jobs/start").status_code == 409
            for direct in (model_name, "gemini-3.5-flash-lite"):
                assert client.post("/api/jobs/start", json={"model": direct}).status_code == 409
            assert client.post("/api/assistant/ask", json={
                "question": "Test", "local_model": model_name,
            }).status_code == 422
            assert client.post("/api/models/local/pull", json={"reference": model_name}).status_code == 404

            share = client.post("/api/models/shared", json={"label": "Analiz PC", "model": model_name}).json()
            root = "/api/models/shared/" + share["id"]
            choice = "shared:" + share["id"]
            assert client.post("/api/jobs/start", json={"model": choice}).status_code == 409

            headers = {"Authorization": "Bearer " + share["token"]}
            assert client.post(root + "/poll", headers=headers, json={"model": model_name}).json() == {"job": None}
            assert client.post("/api/jobs/start", json={"model": choice, "think_enabled": True}).json()["started"]

            job = None
            deadline = time.monotonic() + 6
            while not job and time.monotonic() < deadline:
                job = client.post(root + "/poll", headers=headers, json={"model": model_name}).json()["job"]
                if not job:
                    time.sleep(0.02)
            assert job is not None
            assert job["json_schema"] == schema
            assert job["think"] is True
            assert client.post(root + "/report", headers=headers, json={
                "job_id": job["id"],
                "events": [{"type": "token", "delta": '{"summary":"test"}'}],
                "finished": True,
            }).json()["accepted"]
            assert completed.wait(timeout=6)
            assert results == [{"summary": "test"}]
    finally:
        vm.close()


def test_mail_legacy_model_and_cloud_policy_do_not_trigger_cloud_fallback(tmp_path, monkeypatch):
    from services.mail_assistant_service import MailAssistantService

    vm, _, _ = _build_env(tmp_path)
    calls = []
    try:
        service = MailAssistantService(vm.engine)
        vm.engine.security_policy.allow_cloud_for_confidential = False
        monkeypatch.setattr(vm.engine.provider, "call_gemini_api", lambda *a, **k: calls.append("cloud") or "ok")

        assert service._invoke_model_for_draft("Hassas", force_local=True)[0] is None
        assert service._invoke_model_for_draft("Eski", force_local=False, preferred_model="local:qwen3:8b")[0] is None
        assert calls == []
        assert service._invoke_model_for_draft("Genel", force_local=False)[2] == "cloud_gemini"

        worker = vm.engine.shared_models.register("E-posta PC", "qwen3:8b")
        vm.engine.shared_models.poll(worker["id"], worker["token"], "qwen3:8b")
        choice = "shared:" + worker["id"]
        monkeypatch.setattr(vm.engine.provider, "call_ollama_api", lambda prompt, model, **kw: "ok" if model == choice else None)
        assert service._invoke_model_for_draft("Hassas", force_local=True, preferred_model=choice) == (
            "ok", "E-posta PC", "shared_model",
        )
        assert calls == ["cloud"]
    finally:
        vm.close()


def test_shared_model_length_truncation_marks_truncated_and_retryable(tmp_path):
    vm, app, _ = _build_env(tmp_path)
    try:
        with (
            TestClient(app, base_url="https://testserver") as admin,
            TestClient(app, base_url="https://testserver") as workstation,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            assert admin.post("/api/auth/login", json={
                "email": "admin@istanbulzemin.com", "password": "12345678",
            }).status_code == 200
            share = admin.post("/api/models/shared", json={"label": "Uzunluk Test PC", "model": "qwen3:8b"}).json()
            root = "/api/models/shared/" + share["id"]
            headers = {"Authorization": "Bearer " + share["token"]}
            workstation.post(root + "/poll", headers=headers, json={"model": "qwen3:8b"})

            fut = pool.submit(lambda: list(vm.engine.shared_models.stream("shared:" + share["id"], "Merhaba")))
            deadline = time.monotonic() + 5
            job = None
            while time.monotonic() < deadline:
                poll_res = workstation.post(root + "/poll", headers=headers, json={"model": "qwen3:8b"}).json()
                if poll_res["job"]:
                    job = poll_res["job"]
                    break
                time.sleep(0.02)
            assert job is not None
            rep = workstation.post(root + "/report", headers=headers, json={
                "job_id": job["id"],
                "finished": True,
                "events": [
                    {"type": "token", "delta": "Enes Halim Alkan'"},
                    {"type": "error", "truncated": True, "retryable": True, "message": "Bilgisayardaki Ollama yanıtı uzunluk sınırında kesildi."},
                ],
            })
            assert rep.json()["accepted"]
            evs = fut.result(timeout=5)
            err = next(e for e in evs if e["type"] == "error")
            assert err["truncated"] is True
            assert err["retryable"] is True
    finally:
        vm.close()

