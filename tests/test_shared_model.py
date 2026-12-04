import json
import time
from concurrent.futures import ThreadPoolExecutor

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
