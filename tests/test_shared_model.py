import json
import io
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_auth_and_permissions import _build_env


def test_shared_model_pairing_and_server_archive_search(tmp_path):
    vm, app, default_model_prompts = _build_env(tmp_path)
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

            request = pool.submit(admin.post, "/api/assistant/stream", json=query)

            def next_job():
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline and not request.done():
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

            assert admin.delete(root).json()["revoked"]
            assert workstation.post(root + "/poll", headers=headers, json={"model": "qwen3:8b"}).status_code == 401
            offline = admin.post("/api/assistant/stream", json=query)
            assert "çevrimdışı" in offline.text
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
