"""Gemini REST API, Antigravity CLI (agy.exe) ve /api/research bulut destek testleri."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Iterator
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.provider_model import ProviderModel
from models.schemas import ConfidentialityLevel, SearchHit, SecurityPolicy
from viewmodels.main_viewmodel import MainViewModel
from views import cli_view
from views.web_view import create_app


@pytest.fixture
def cloud_engine(tmp_path: Path) -> Iterator[EngineModel]:
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "kadikoy_rapor.md").write_text(
        "# Kadıköy Geoteknik Raporu\n\n## Temel Tasarımı\n"
        "IZM-2024-310 sahasında taşıma gücü 240 kPa, yeraltı su seviyesi 4.2 m olarak ölçülmüştür.\n",
        encoding="utf-8",
    )
    (archive / "personel_bordro_gizli.md").write_text(
        "# 2025 Personel Bordro\n\n## Özlük\n"
        "Mühendis net maaş tutarı 85.000 TL gizli özlük bilgisidir.\n",
        encoding="utf-8",
    )
    policy = SecurityPolicy(allowed_roots=[archive], allow_cloud_for_internal=True)
    engine = EngineModel(security_policy=policy, db_path=tmp_path / "cloud_test.db")
    engine.scan_and_index([archive])
    yield engine
    engine.close()


def test_dispatch_auto_prefers_rest_when_key_present_else_antigravity_cli(tmp_path: Path, monkeypatch):
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("stub", encoding="utf-8")

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    provider = ProviderModel(SecurityPolicy(), agy_cli_path=str(fake_agy))

    # 1) Key yok -> Antigravity CLI seçilir
    readiness = provider.cloud_readiness()
    assert readiness["ready"] is True
    assert readiness["active_backend"] == "antigravity_cli"

    def fake_run(cmd, input=None, cwd=None, **kwargs):
        assert str(fake_agy) == cmd[0]
        assert "--disable-slash-commands" in cmd
        assert "--input-format" in cmd and "stream-json" in cmd
        assert Path(cwd).exists()
        assert Path(cwd) != Path.cwd()
        parsed_in = json.loads(input.strip())
        assert parsed_in["event"] == "user"
        assert "Test promptu" in parsed_in["message"]["content"]
        out = "\n".join([
            json.dumps({"event": "init", "conversation_id": "c1"}),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Antigravity CLI yaniti", "finished_reason": "stop"}}),
        ])
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert provider._dispatch_gemini("Test promptu") == "Antigravity CLI yaniti"
    assert provider.last_cloud_backend == "antigravity_cli"

    # 2) Key var -> REST API seçilir
    def fake_post(url, json=None, timeout=None, trust_env=None):
        assert "generativelanguage.googleapis.com" in url
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            request=req,
            json={"candidates": [{"content": {"parts": [{"text": "Gemini REST yaniti"}]}}]},
        )

    monkeypatch.setattr("httpx.post", fake_post)
    assert provider._dispatch_gemini("Test promptu", api_key="dummy-key") == "Gemini REST yaniti"
    assert provider.last_cloud_backend == "gemini_rest_api"


def test_antigravity_cli_rejects_error_and_length_truncation(tmp_path: Path, monkeypatch):
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("stub", encoding="utf-8")
    provider = ProviderModel(SecurityPolicy(), gemini_backend="antigravity_cli", agy_cli_path=str(fake_agy))

    truncated = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Yarım", "finished_reason": "length"}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=truncated, stderr=""))
    assert provider._call_antigravity_cli("soru") is None
    assert "kesildi" in (provider.last_cloud_error or "")

    errored = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "auth_failed"}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 1, stdout=errored, stderr=""))
    assert provider._call_antigravity_cli("soru") is None
    assert "auth_failed" in (provider.last_cloud_error or "") or "çıkış=1" in (provider.last_cloud_error or "")

    def fake_timeout(*a, **k):
        raise subprocess.TimeoutExpired(cmd=a[0], timeout=90)
    monkeypatch.setattr(subprocess, "run", fake_timeout)
    monkeypatch.setattr(provider, "call_gemini_api", lambda prompt, api_key=None: provider._dispatch_gemini(prompt, api_key=api_key))
    payload = provider.synthesize_answer(
        "soru?",
        [SearchHit(doc_id=1, file_path="a.md", file_name="a.md", chunk_id=1, chunk_index=0, score=0.5, search_source="fts5", snippet="veri")],
        {1: ConfidentialityLevel.PUBLIC},
        prefer_cloud=True,
    )
    assert payload.provider_used == "extractive_fallback"
    assert any("zaman aşımı" in n for n in payload.security_notes)


def test_cloud_numeric_guard_blocks_gemini_hallucination(cloud_engine: EngineModel):
    hits = cloud_engine.catalog.search_fts5("taşıma gücü 240 kPa")
    # Valid citation containing doc_id must pass numeric guard
    doc_id = hits[0].doc_id
    cloud_engine.provider.call_gemini_api = MagicMock(
        return_value=f'Taşıma gücü 240 kPa dir (Kaynak: doc_id="{doc_id}", kadikoy_rapor.md#page=1).'
    )
    ok_payload = cloud_engine.provider.synthesize_answer("Taşıma gücü nedir?", hits, {}, min_score_threshold=0, prefer_cloud=True)
    assert ok_payload.provider_used == "cloud_gemini"

    # Unsupported number must still be rejected
    cloud_engine.provider.call_gemini_api = MagicMock(return_value="Taşıma gücü %18 artışla 999 kPa oldu.")
    payload = cloud_engine.provider.synthesize_answer("Taşıma gücü nedir?", hits, {}, min_score_threshold=0, prefer_cloud=True)
    assert payload.provider_used == "extractive_fallback"
    assert any("sayı" in n for n in payload.security_notes)


def test_api_research_and_query_support_prefer_cloud_with_confidential_guard(cloud_engine: EngineModel):
    cloud_engine.provider.call_gemini_api = MagicMock(
        return_value="IZM-2024-310 sahasında taşıma gücü 240 kPa ve yeraltı su seviyesi 4.2 m dir [kadikoy_rapor.md, s.1]."
    )
    cloud_engine.provider.call_ollama_api = MagicMock(return_value="Yerel bordro yanıtı [personel_bordro_gizli.md, s.1].")

    vm = MainViewModel(engine=cloud_engine)
    client = TestClient(create_app(vm))

    # /api/status bulut bilgisini döner
    status_res = client.get("/api/status")
    assert status_res.status_code == 200
    assert "cloud_provider" in status_res.json()

    # /api/research prefer_cloud=True ile kurum içi teknik belgede cloud_gemini çağırır
    res_tech = client.post("/api/research", json={"query": "IZM-2024-310 taşıma gücü nedir?", "max_steps": 5, "prefer_cloud": True})
    assert res_tech.status_code == 200
    body = res_tech.json()
    assert "240 kPa" in body["final_synthesis"]
    assert any("cloud_gemini" in s["action"] for s in body["steps_executed"])
    cloud_engine.provider.call_gemini_api.assert_called_once()

    # Gizli (bordro) sorgusu prefer_cloud=True olsa bile ASLA buluta gitmez
    cloud_engine.provider.call_gemini_api.reset_mock()
    res_conf = client.post("/api/research", json={"query": "2025 bordro özlük maaş nedir?", "max_steps": 5, "prefer_cloud": True})
    assert res_conf.status_code == 200
    conf_body = res_conf.json()
    assert "local_qwen3" in conf_body["final_synthesis"]
    cloud_engine.provider.call_gemini_api.assert_not_called()


def test_cli_ask_and_research_cloud_support(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "teknik.md").write_text("# Zemin\nTemel derinliği 3.5 m olarak belirlenmiştir.\n", encoding="utf-8")
    db_path = tmp_path / "cli_cloud.db"

    eng = EngineModel(SecurityPolicy(allowed_roots=[archive], allow_cloud_for_internal=True), db_path=db_path)
    eng.scan_and_index([archive])
    eng.close()

    monkeypatch.setattr("models.settings_model.archive_roots", lambda: [archive])
    monkeypatch.setattr(ProviderModel, "call_gemini_api", lambda self, prompt, api_key=None: "Temel derinliği 3.5 m dir [teknik.md, s.1].")

    cli_view.cli_ask("Temel derinliği nedir?", provider="cloud", db_path=str(db_path), allow_cloud=True)
    out_ask = capsys.readouterr().out
    assert isinstance(out_ask, str)
    assert "cloud_gemini" in out_ask
    assert "3.5 m" in out_ask

    cli_view.cli_research("Temel derinliği nedir?", provider="cloud", db_path=str(db_path), allow_cloud=True)
    out_res = capsys.readouterr().out
    assert isinstance(out_res, str)
    assert "cloud_gemini" in out_res
    assert "3.5 m" in out_res


def test_ollama_think_mode_strips_trace_and_rejects_length(monkeypatch):
    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_THINK", "1")
    provider = ProviderModel(SecurityPolicy())

    captured: dict = {}

    def fake_post_stop(url, json=None, timeout=None, trust_env=None):
        captured["json"] = json
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            request=req,
            json={
                "done": True,
                "done_reason": "stop",
                "response": "<think>İç muhakeme satırları...</think>\n\nTapu ve vergi ödemeleri mevcuttur.",
            },
        )

    monkeypatch.setattr("httpx.post", fake_post_stop)
    out = provider._post_ollama_generate("Test")
    assert out == "Tapu ve vergi ödemeleri mevcuttur."
    assert captured["json"]["think"] is True
    assert captured["json"]["options"]["num_predict"] == 8192
    assert captured["json"]["options"]["num_ctx"] == 16384

    def fake_post_length(url, json=None, timeout=None, trust_env=None):
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            request=req,
            json={
                "done": True,
                "done_reason": "length",
                "response": "<think>Kesilen düşünce",
            },
        )

    monkeypatch.setattr("httpx.post", fake_post_length)
    assert provider._post_ollama_generate("Test") is None


def test_numeric_guard_allows_markdown_heading_ordinals_and_iso_date_reformat():
    from services.answer_validation import unsupported_numbers
    src = "Tarih: 2022-07-27 00:00:00 | VERGİ TAHSİLATI: 22000 TL"
    ans = "### 2. Vergi İşlemleri\n- 27.07.2022 tarihinde 22.000 TL ödeme yapılmıştır."
    assert unsupported_numbers(ans, src) == []


def test_confidential_and_pii_can_route_to_cloud_when_enabled(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "personel_bordro_gizli.md").write_text(
        "# 2025 Personel Bordro\n\n## Özlük\n"
        "TC 10758432640 net maaş tutarı 85.000 TL gizli özlük bilgisidir.\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "conf_cloud.db"

    policy = SecurityPolicy(
        allowed_roots=[archive],
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    eng = EngineModel(policy, db_path=db_path)
    eng.scan_and_index([archive])
    eng.provider.call_gemini_api = MagicMock(
        return_value="TC 10758432640 net maaş tutarı 85.000 TL olarak kayıtlıdır [personel_bordro_gizli.md, s.1]."
    )

    payload = eng.answer_question("2025 bordro TC 10758432640 maaş nedir?", top_k=5, prefer_cloud=True)
    assert payload.provider_used == "cloud_gemini"
    assert "85.000 TL" in payload.answer_text
    eng.provider.call_gemini_api.assert_called_once()
    eng.close()

    monkeypatch.setattr("models.settings_model.archive_roots", lambda: [archive])
    monkeypatch.setattr(
        ProviderModel,
        "call_gemini_api",
        lambda self, prompt, api_key=None: "Net maaş 85.000 TL dir [personel_bordro_gizli.md, s.1].",
    )
    cli_view.cli_ask(
        "2025 bordro maaş nedir?",
        provider="cloud",
        db_path=str(db_path),
        allow_cloud=True,
        allow_confidential_cloud=True,
    )
    out = capsys.readouterr().out
    assert isinstance(out, str)
    assert "cloud_gemini" in out
    assert "85.000 TL" in out


def test_cloud_model_settings_persist_mask_and_refresh_readiness(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_AGY_PATH", raising=False)
    monkeypatch.setattr(ProviderModel, "_resolve_antigravity_cli", lambda self: None)

    db_path = tmp_path / "cloud_cfg.db"
    policy = SecurityPolicy(allowed_roots=[], allow_cloud_for_internal=True)
    eng = EngineModel(policy, db_path=db_path)
    try:
        vm = MainViewModel(engine=eng)
        client = TestClient(create_app(vm))

        init_res = client.get("/api/models/cloud")
        assert init_res.status_code == 200
        init_body = init_res.json()
        assert init_body["ready"] is False
        assert init_body["rest_api_configured"] is False
        assert init_body["rest_api_key_masked"] is None

        secret_key = "AIzaSyTestSecretKey987654"
        save_res = client.post(
            "/api/models/cloud",
            json={
                "gemini_api_key": secret_key,
                "gemini_backend": "rest",
                "gemini_model": "gemini-2.5-pro",
            },
        )
        assert save_res.status_code == 200
        saved = save_res.json()
        assert saved["ready"] is True
        assert saved["active_backend"] == "gemini_rest_api"
        assert saved["model"] == "gemini-2.5-pro"
        assert saved["rest_api_configured"] is True
        assert saved["rest_api_key_source"] == "config"
        assert saved["rest_api_key_masked"] == "AIza••••7654"
        assert secret_key not in json.dumps(saved)

        # /api/models/local de güncel cloud_provider bilgisini taşır
        local_res = client.get("/api/models/local")
        assert local_res.status_code == 200
        assert local_res.json()["cloud_provider"]["ready"] is True

        # Bağlantı testi
        def fake_post(url, json=None, timeout=None, trust_env=None):
            assert "gemini-2.5-pro:generateContent" in url
            req = httpx.Request("POST", url)
            return httpx.Response(
                200,
                request=req,
                json={"candidates": [{"content": {"parts": [{"text": "OK"}]}}]},
            )

        monkeypatch.setattr("httpx.post", fake_post)
        test_res = client.post("/api/models/cloud/test")
        assert test_res.status_code == 200
        assert test_res.json()["ok"] is True
        assert test_res.json()["active_backend"] == "gemini_rest_api"
    finally:
        eng.close()

    # Yeniden başlatma sonrasında ayarlar korunur
    eng2 = EngineModel(policy, db_path=db_path)
    try:
        vm2 = MainViewModel(engine=eng2)
        client2 = TestClient(create_app(vm2))
        reloaded = client2.get("/api/models/cloud").json()
        assert reloaded["ready"] is True
        assert reloaded["model"] == "gemini-2.5-pro"
        assert reloaded["rest_api_key_masked"] == "AIza••••7654"

        cleared = client2.post("/api/models/cloud", json={"clear_api_key": True}).json()
        assert cleared["ready"] is False
        assert cleared["rest_api_configured"] is False
    finally:
        eng2.close()


def test_cloud_install_antigravity_cli_endpoint_and_ui_presence(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_AGY_PATH", raising=False)

    fake_local_app = tmp_path / "local_app"
    fake_local_app.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_app))
    monkeypatch.setattr("shutil.which", lambda name: "powershell.exe" if "powershell" in name else None)

    installed_bin = fake_local_app / "agy" / "bin" / "agy.exe"

    # İlk yoklamada kurulu değil; install sonrası kurulu kabul et
    def fake_resolve(self):
        return installed_bin if installed_bin.is_file() else None

    monkeypatch.setattr(ProviderModel, "_resolve_antigravity_cli", fake_resolve)

    def fake_get(url, timeout=None, follow_redirects=None):
        assert "antigravity.google/cli/install.ps1" in url
        req = httpx.Request("GET", url)
        return httpx.Response(200, request=req, text="Write-Host 'installed'")

    auth_mode = {"authenticated": True}

    def fake_run(cmd, **kwargs):
        if str(cmd[0]).lower().endswith("powershell.exe") or str(cmd[0]).lower() == "powershell.exe":
            installed_bin.parent.mkdir(parents=True, exist_ok=True)
            installed_bin.write_text("stub agy", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="Installed", stderr="")
        if Path(cmd[0]) == installed_bin and len(cmd) > 1 and cmd[1] == "models":
            if auth_mode["authenticated"]:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout="gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr="Authentication required: please run agy to login.",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("httpx.get", fake_get)
    monkeypatch.setattr("subprocess.run", fake_run)

    db_path = tmp_path / "cli_install.db"
    eng = EngineModel(SecurityPolicy(allowed_roots=[], allow_cloud_for_internal=True), db_path=db_path)
    try:
        vm = MainViewModel(engine=eng)
        client = TestClient(create_app(vm))

        install_res = client.post("/api/models/cloud/install-cli", json={"force_update": False})
        assert install_res.status_code == 200
        body = install_res.json()
        assert body["installed"] is True
        assert body["authenticated"] is True
        assert body["ready"] is True
        assert body["active_backend"] == "antigravity_cli"
        assert Path(body["agy_path"]) == installed_bin

        # Oturum açılmamışsa login_required=True ve açıklayıcı uyarı döner
        auth_mode["authenticated"] = False
        recheck = client.post("/api/models/cloud/install-cli", json={"force_update": False})
        assert recheck.status_code == 200
        re_body = recheck.json()
        assert re_body["already_installed"] is True
        assert re_body["authenticated"] is False
        assert re_body["login_required"] is True
        assert "Google" in re_body["message"]

        html = client.get("/").text
        assert 'id="cloud-settings-form"' in html
        assert 'id="cloud-api-key-input"' in html
        assert 'id="cloud-install-cli-btn"' in html
        assert 'id="cloud-test-btn"' in html
        assert 'gemini-3.5-flash-lite' in html
        assert 'gemma-4-26b-a4b-it' in html
    finally:
        eng.close()


def test_gemini_rest_defaults_gemma4_normalization_and_404_diagnostics(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_GEMINI_MODEL", raising=False)
    monkeypatch.setattr(ProviderModel, "_resolve_antigravity_cli", lambda self: None)

    # Eski anahtarsız cloud-settings.json (gemini-2.5-flash) otomatik gemini-3.5-flash-lite olur
    legacy_cfg = tmp_path / "cloud-settings.json"
    legacy_cfg.write_text(
        json.dumps({"gemini_backend": "auto", "gemini_model": "gemini-2.5-flash", "agy_model": "Gemini 4 Hydrogen (Low)"}),
        encoding="utf-8",
    )

    provider = ProviderModel(SecurityPolicy(), cloud_settings_path=legacy_cfg)
    assert provider.gemini_model == "gemini-3.5-flash-lite"

    settings = provider.get_cloud_settings(probe_cli=False)
    for expected in (
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-3.6-flash",
        "gemini-3-flash-preview",
        "gemini-2.5-flash-lite",
        "gemma-4-26b-a4b-it",
        "gemma-4-31b-it",
    ):
        assert expected in settings["rest_models"]

    # models/ öneki çiftlenerek 404 üretmemeli
    captured_urls: list[str] = []

    def fake_post_ok(url, json=None, timeout=None, trust_env=None):
        captured_urls.append(url)
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            request=req,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "İç düşünce adımı"},
                                {"text": "Gerçek yanıt"},
                            ]
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr("httpx.post", fake_post_ok)
    out = provider._dispatch_gemini("Merhaba", api_key="AIzaTest123456", model="models/gemma-4-26b-a4b-it")
    assert out == "Gerçek yanıt"
    assert "/v1beta/models/gemma-4-26b-a4b-it:generateContent" in captured_urls[-1]
    assert "/models/models/" not in captured_urls[-1]

    # 404 yanıtında Google hata detayı ve yönlendirme mesajı yakalanmalı
    def fake_post_404(url, json=None, timeout=None, trust_env=None):
        req = httpx.Request("POST", url)
        return httpx.Response(
            404,
            request=req,
            json={"error": {"code": 404, "message": "models/gemini-2.5-flash is not found for API version v1beta."}},
        )

    monkeypatch.setattr("httpx.post", fake_post_404)
    res_404 = provider.test_cloud_connection(
        gemini_api_key="AIzaDirectFormKey",
        gemini_backend="rest",
        gemini_model="gemini-2.5-flash",
    )
    assert res_404["ok"] is False
    assert "404" in res_404["error"]
    assert "is not found" in res_404["error"]
    assert "gemini-3.5-flash-lite" in res_404["message"]


def test_stream_gemini_api_gemma4_thought_parts_and_test_endpoint_overrides(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(ProviderModel, "_resolve_antigravity_cli", lambda self: None)

    provider = ProviderModel(SecurityPolicy(), gemini_api_key="AIzaStreamKey", gemini_backend="rest", gemini_model="gemma-4-31b-it")

    class _FakeStreamResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self):
            yield "data: " + json.dumps({"candidates": [{"content": {"parts": [{"thought": True, "text": "Düşünce"}]}}]})
            yield "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "Sonuç "}]}}]})
            yield "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "tamam."}], "role": "model"}, "finishReason": "STOP"}]})

    monkeypatch.setattr("httpx.stream", lambda *a, **k: _FakeStreamResp())
    events = list(provider.stream_gemini_api("Test"))
    assert events[0] == {"type": "meta", "model": "gemma-4-31b-it", "num_ctx": 262144}
    assert {"type": "thinking", "delta": "Düşünce"} in events
    tokens = "".join(e["delta"] for e in events if e.get("type") == "token")
    assert tokens == "Sonuç tamam."

    # /api/models/cloud/test formdan gelen anahtar/model ile kaydetmeden de doğrulama yapabilmeli
    db_path = tmp_path / "override_test.db"
    eng = EngineModel(SecurityPolicy(allowed_roots=[], allow_cloud_for_internal=True), db_path=db_path)
    try:
        vm = MainViewModel(engine=eng)
        client = TestClient(create_app(vm))

        def fake_post(url, json=None, timeout=None, trust_env=None):
            assert "gemini-3.5-flash-lite:generateContent?key=AIzaUnsavedKey99" in url
            req = httpx.Request("POST", url)
            return httpx.Response(200, request=req, json={"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})

        monkeypatch.setattr("httpx.post", fake_post)
        res = client.post(
            "/api/models/cloud/test",
            json={
                "gemini_api_key": "AIzaUnsavedKey99",
                "gemini_backend": "rest",
                "gemini_model": "models/gemini-3.5-flash-lite",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert "gemini-3.5-flash-lite" in body["message"]
    finally:
        eng.close()

