
import json
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from models.provider_model import ProviderModel
from models.schemas import SecurityPolicy
from services import cloud_model_api
from services.mail_assistant_service import MailAssistantService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


@pytest.mark.parametrize("choice", cloud_model_api.MODELS)
def test_cloud_model_uses_documented_endpoint_and_text_protocol(choice, monkeypatch):
    name, model, _ = cloud_model_api.MODELS[choice]
    endpoint = cloud_model_api.ENDPOINTS[name]
    workspace = "ws-test" if name == "qwen" else ""
    expected_url = "https://ws-test.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions" if workspace else endpoint.url

    if endpoint.protocol == "responses":
        events = [{"type": "response.output_text.delta", "delta": "test"}, {"type": "response.completed"}]
    elif endpoint.protocol == "anthropic":
        events = [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": "test"}}, {"type": "message_stop"}]
    else:
        events = [{"choices": [{"delta": {"content": "test"}}]}, {"choices": [{"finish_reason": "stop"}]}]

    @contextmanager
    def fake_stream(method: str, url: str, *, headers: dict[str, str], json: dict[str, Any], **kwargs: Any):
        assert method == "POST"
        assert url == expected_url
        assert json["model"] == model
        assert kwargs["follow_redirects"] is False
        if name == "anthropic":
            assert headers["x-api-key"] == "test-key"
        else:
            assert headers["Authorization"] == "Bearer test-key"
        if name == "openai":
            assert json["store"] is False
        body = "".join(f"data: {event}\n\n" for event in lines)
        yield httpx.Response(200, text=body)

    lines = [json.dumps(event) for event in events]
    monkeypatch.setattr("httpx.stream", fake_stream)
    assert list(cloud_model_api.stream_text(choice, "sentetik istem", "test-key", workspace=workspace)) == [
        {"type": "token", "delta": "test"}
    ]


def test_cloud_model_configuration_and_routing(tmp_path, monkeypatch):
    vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / 'cloud_test.db', allow_cloud_for_internal=True, allow_cloud_for_confidential=True)
    app = create_app(vm, enforce_auth=True)
    choice = "api:claude-sonnet-5-5"
    seen = []

    def fake_stream(model, prompt, key, **kwargs):
        seen.append((model, prompt, key))
        title = "Şirket Bilgisi İncelemesi"
        yield {"type": "token", "delta": title if "sohbet başlığı" in prompt else "Deneme yanıtı."}

    monkeypatch.setattr(cloud_model_api, "stream_text", fake_stream)
    try:
        with TestClient(app, base_url="https://testserver") as admin, TestClient(app, base_url="https://testserver") as anon:
            assert anon.get("/api/models/cloud/providers").status_code == 401
            login = {"email": "admin@istanbulzemin.com", "password": "12345678"}
            assert admin.post("/api/auth/login", json=login).status_code == 200
            assert admin.put("/api/models/cloud/providers", json={"qwen_workspace": "bad.example"}).status_code == 422
            configured = admin.put("/api/models/cloud/providers", json={
                "provider": "anthropic", "api_key": "test-key", "default_model": choice,
            })
            assert configured.status_code == 200
            assert "test-key" not in configured.text
            reloaded = ProviderModel(SecurityPolicy(), cloud_settings_path=vm.engine.provider.cloud_settings_path)
            assert reloaded.api_model_settings()["default_model"] == choice
            assert reloaded.api_model_settings()["providers"]["anthropic"]["ready"]

            tested = admin.post("/api/models/cloud/providers/test", json={"model": choice})
            assert tested.status_code == 200 and tested.json()["ok"]
            assert seen[-1][1] == "Reply with OK only."
            assert anon.post("/api/assistant/ask", json={"question": "Test", "prefer_cloud": True, "cloud_model": choice}).status_code == 401
            sid = admin.post("/api/chats", json={"mode": "assistant"}).json()["id"]
            answer = admin.post("/api/assistant/ask", json={
                "session_id": sid,
                "question": "Gizli şirket bilgisi. Test isteği.", "prefer_cloud": True,
                "cloud_model": choice, "allow_archive_search": False, "allow_web_search": False,
            })
            assert answer.status_code == 200
            assert seen[-1][0] == choice
            assert "Gizli şirket bilgisi" in seen[-1][1]
            vm.query_vm.assistant_service.chat_title_service.wait_for_pending(sid)
            session = admin.get(f"/api/chats/{sid}").json()
            assert session["title"] == "Şirket Bilgisi İncelemesi"
            assert session["title_source"] == "auto_llm"
            title_calls = [call for call in seen if "sohbet başlığı" in call[1]]
            assert len(title_calls) == 1
            assert title_calls[0][0] == choice
            assert "Deneme yanıtı." not in title_calls[0][1]

            def generate(prompt, model=None):
                seen.append((model, prompt, "fake"))
                return '{"needs_reply":false}'
            monkeypatch.setattr(vm.engine.provider, "call_gemini_api", generate)
            mail = MailAssistantService(vm.engine)
            assert mail._invoke_model_for_draft("E-posta eki", force_local=True, preferred_model=choice)[1:] == (
                "Claude Sonnet 5.5", "cloud_api",
            )
            assert seen[-1][:2] == (choice, "E-posta eki")
    finally:
        vm.close()


def test_cloud_model_pre_token_transient_retry_and_length_truncation(monkeypatch):
    calls = {"n": 0}
    lines = [
        json.dumps({"choices": [{"delta": {"content": "İlk deneme sonrası tam yanıt."}}]}),
        json.dumps({"choices": [{"finish_reason": "stop"}]}),
    ]

    @contextmanager
    def fake_retry_stream(method: str, url: str, *, headers: dict[str, str], json: dict[str, Any], **kwargs: Any):
        calls["n"] += 1
        if calls["n"] == 1:
            yield httpx.Response(503, text="unavailable")
            return
        body = "".join(f"data: {event}\n\n" for event in lines)
        yield httpx.Response(200, text=body)

    monkeypatch.setattr("httpx.stream", fake_retry_stream)
    events = list(cloud_model_api.stream_text("api:qwen3.8-flash", "test", "test-key"))
    assert calls["n"] == 2
    assert events == [{"type": "token", "delta": "İlk deneme sonrası tam yanıt."}]

    len_lines = [
        json.dumps({"choices": [{"delta": {"content": "Yarım kalan yanıt Alkan'"}}]}),
        json.dumps({"choices": [{"finish_reason": "length"}]}),
    ]

    @contextmanager
    def fake_length_stream(method: str, url: str, *, headers: dict[str, str], json: dict[str, Any], **kwargs: Any):
        body = "".join(f"data: {event}\n\n" for event in len_lines)
        yield httpx.Response(200, text=body)

    monkeypatch.setattr("httpx.stream", fake_length_stream)
    trunc_events = list(cloud_model_api.stream_text("api:qwen3.8-flash", "test", "test-key"))
    err = next(e for e in trunc_events if e["type"] == "error")
    assert err["truncated"] is True
    assert err["retryable"] is True
    assert err["finish_reason"] == "length"

    resp_lines = [
        json.dumps({"type": "response.output_text.delta", "delta": "Yarım kalan responses"}),
        json.dumps({"type": "response.incomplete"}),
    ]

    @contextmanager
    def fake_resp_incomplete(method: str, url: str, *, headers: dict[str, str], json: dict[str, Any], **kwargs: Any):
        body = "".join(f"data: {event}\n\n" for event in resp_lines)
        yield httpx.Response(200, text=body)

    monkeypatch.setattr("httpx.stream", fake_resp_incomplete)
    resp_events = list(cloud_model_api.stream_text("api:gpt-6-luna", "test", "test-key"))
    resp_err = next(e for e in resp_events if e["type"] == "error")
    assert resp_err["truncated"] is True
    assert resp_err["retryable"] is True
    assert resp_err["finish_reason"] == "length"


