"""Merkezi yerel yapay zeka model dizini (D:\\SourceFiles\\models) çözümleme ve başlatıcı testleri."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import main as app_main
from models import settings_model
from services.docling_adapter import DoclingAdapter


def test_resolve_ollama_and_docling_dirs_defaults_and_overrides(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_MODELS_DIR", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_DOCLING_CACHE_DIR", raising=False)

    assert settings_model.DEFAULT_MODELS_DIR == Path(r"D:\SourceFiles\models")

    # 1. Ortam değişkeni yokken ve DEFAULT_MODELS_DIR mevcutken varsayılan yol kullanılır
    default_dir = tmp_path / "default_models"
    default_dir.mkdir()
    legacy_models = tmp_path / "legacy_ollama"
    legacy_models.mkdir()
    legacy_docling = tmp_path / "legacy_docling"
    legacy_docling.mkdir()

    monkeypatch.setattr(settings_model, "DEFAULT_MODELS_DIR", default_dir)
    monkeypatch.setattr(settings_model, "LEGACY_OLLAMA_MODELS_DIR", legacy_models)
    monkeypatch.setattr(settings_model, "LEGACY_DOCLING_CACHE_DIR", legacy_docling)

    assert settings_model.resolve_ollama_models_dir() == default_dir
    assert settings_model.resolve_docling_cache_dir() == default_dir / "docling-cache"

    # 2. DEFAULT_MODELS_DIR mevcut değilse eski proje içi dizinlere geri dönüş (fallback) yapılır
    missing_default = tmp_path / "missing_default"
    monkeypatch.setattr(settings_model, "DEFAULT_MODELS_DIR", missing_default)
    assert settings_model.resolve_ollama_models_dir() == legacy_models
    assert settings_model.resolve_docling_cache_dir() == legacy_docling

    # 3. İkisi de yoksa varsayılan olarak DEFAULT_MODELS_DIR döndürülür
    missing_legacy_models = tmp_path / "missing_legacy_models"
    missing_legacy_docling = tmp_path / "missing_legacy_docling"
    monkeypatch.setattr(settings_model, "LEGACY_OLLAMA_MODELS_DIR", missing_legacy_models)
    monkeypatch.setattr(settings_model, "LEGACY_DOCLING_CACHE_DIR", missing_legacy_docling)
    assert settings_model.resolve_ollama_models_dir() == missing_default
    assert settings_model.resolve_docling_cache_dir() == missing_default / "docling-cache"

    # 4. Ortam değişkeni öncelik sırası: OLLAMA_MODELS > ISTANBULZEMIN_MODELS_DIR
    custom_env_dir = tmp_path / "env_models"
    custom_iz_dir = tmp_path / "iz_models"
    monkeypatch.setenv("ISTANBULZEMIN_MODELS_DIR", str(custom_iz_dir))
    assert settings_model.resolve_ollama_models_dir() == custom_iz_dir
    assert settings_model.resolve_docling_cache_dir() == custom_iz_dir / "docling-cache"

    monkeypatch.setenv("OLLAMA_MODELS", str(custom_env_dir))
    assert settings_model.resolve_ollama_models_dir() == custom_env_dir
    assert settings_model.resolve_docling_cache_dir() == custom_env_dir / "docling-cache"

    # 5. ISTANBULZEMIN_DOCLING_CACHE_DIR açıkça verilmişse doğrudan o kullanılır
    custom_docling = tmp_path / "explicit_docling"
    monkeypatch.setenv("ISTANBULZEMIN_DOCLING_CACHE_DIR", str(custom_docling))
    assert settings_model.resolve_docling_cache_dir() == custom_docling


def test_main_ensure_local_ollama_uses_resolved_models_dir(tmp_path: Path, monkeypatch):
    root_dir = tmp_path / "proj"
    ollama_exe = root_dir / "work" / "phase3" / "ollama" / ("ollama.exe" if app_main.os.name == "nt" else "ollama")
    ollama_exe.parent.mkdir(parents=True)
    ollama_exe.write_bytes(b"stub")

    models_dir = tmp_path / "SourceFiles" / "models"
    models_dir.mkdir(parents=True)

    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_MODELS_DIR", raising=False)
    monkeypatch.setenv("ISTANBULZEMIN_AUTO_START_OLLAMA", "1")
    monkeypatch.setattr(app_main, "ROOT_DIR", root_dir)
    monkeypatch.setattr(settings_model, "DEFAULT_MODELS_DIR", models_dir)

    http_calls = {"n": 0}

    def fake_http_ok(url: str, timeout: float = 1.5, contains_text=None) -> bool:
        http_calls["n"] += 1
        # İlk kontrolde kapalı, Popen sonrası hazır döner
        return http_calls["n"] > 1

    captured: dict = {}

    class _FakeProc:
        pid = 12345

        def poll(self):
            return None

    def fake_popen(cmd, cwd=None, env=None, stdout=None, stderr=None, creationflags=0):
        captured["cmd"] = cmd
        captured["env"] = dict(env or {})
        return _FakeProc()

    monkeypatch.setattr(app_main, "_http_get_ok", fake_http_ok)
    monkeypatch.setattr(app_main.subprocess, "Popen", fake_popen)

    proc = app_main._ensure_local_ollama(timeout_sec=3.0)
    assert proc is not None
    assert captured["cmd"] == [str(ollama_exe), "serve"]
    assert captured["env"]["OLLAMA_MODELS"] == str(models_dir)


def test_docling_adapter_uses_resolved_docling_cache_dir(tmp_path: Path, monkeypatch):
    fake_py = tmp_path / "docling_py.exe"
    fake_py.write_text("stub", encoding="utf-8")
    pdf_file = tmp_path / "sample.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n")

    models_dir = tmp_path / "SourceFiles" / "models"
    models_dir.mkdir(parents=True)
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_MODELS_DIR", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_DOCLING_CACHE_DIR", raising=False)
    monkeypatch.setattr(settings_model, "DEFAULT_MODELS_DIR", models_dir)

    captured: dict = {}

    def fake_run_local_process(args, timeout=300, env=None):
        captured["args"] = list(args)
        captured["env"] = dict(env or {})
        out_json = Path(args[3])
        out_json.write_text(json.dumps({"pages": [{"page": 1, "text": "ok"}]}), encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr("services.local_process.run_local_process", fake_run_local_process)

    adapter = DoclingAdapter(python_path=str(fake_py))
    res = adapter.convert(pdf_file)
    assert res == {"pages": [{"page": 1, "text": "ok"}]}

    expected_cache = models_dir / "docling-cache"
    assert captured["env"]["HF_HOME"] == str(expected_cache / "huggingface")
    assert captured["env"]["TORCH_HOME"] == str(expected_cache / "torch")


def test_launcher_scripts_point_to_external_models_dir():
    bat_text = Path("antigravity.bat").read_text(encoding="utf-8")
    ps1_text = Path("scripts/start_local_ollama.ps1").read_text(encoding="utf-8")
    runner_text = Path("scripts/run_ws2_ws3_acceptance.py").read_text(encoding="utf-8")

    assert r'set "OLLAMA_MODELS=D:\SourceFiles\models"' in bat_text
    assert r"work\phase3\ollama-models" not in bat_text

    assert r"'D:\SourceFiles\models'" in ps1_text
    assert r"work\phase3\ollama-models" not in ps1_text

    assert "resolve_ollama_models_dir()" in runner_text
    assert '"ollama-models"' not in runner_text


def _mp_setattr(monkeypatch, target: object, attr_name: str, value: object) -> None:
    monkeypatch.setattr(target, attr_name, value)


def test_normalize_model_pull_reference_formats_and_cloud_guard():
    import pytest
    from models.ollama_model import OllamaModel

    assert (
        OllamaModel.normalize_model_pull_reference("https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M")
        == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M"
    )
    assert (
        OllamaModel.normalize_model_pull_reference("https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF")
        == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF"
    )
    assert (
        OllamaModel.normalize_model_pull_reference(
            "https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF/blob/main/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf"
        )
        == "hf.co/unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q4_K_XL"
    )
    assert (
        OllamaModel.normalize_model_pull_reference(
            "https://huggingface.co/org/Repo-GGUF/resolve/main/model-Q8_0-00001-of-00002.gguf?download=true"
        )
        == "hf.co/org/Repo-GGUF:Q8_0"
    )
    assert OllamaModel.normalize_model_pull_reference("hf.co/kullanici/repo:Q4_K_M") == "hf.co/kullanici/repo:Q4_K_M"
    assert (
        OllamaModel.normalize_model_pull_reference("ollama run hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M")
        == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M"
    )
    assert (
        OllamaModel.normalize_model_pull_reference("llama-server -hf ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M --ctx-size 65536")
        == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M"
    )
    assert OllamaModel.normalize_model_pull_reference("qwen3.5:9b") == "qwen3.5:9b"

    for invalid in (
        "",
        "   ",
        "qwen3:32b-cloud",
        "https://huggingface.co/org/some-cloud-model:Q4_K_M",
        "https://example.com/user/repo",
    ):
        with pytest.raises(ValueError):
            OllamaModel.normalize_model_pull_reference(invalid)


def test_model_max_context_show_cache_and_auto_expansion_up_to_256k(monkeypatch):
    import httpx
    from models.ollama_model import OllamaModel
    from models.provider_model import ProviderModel
    from models.schemas import SecurityPolicy

    monkeypatch.delenv("ISTANBULZEMIN_OLLAMA_NUM_CTX", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_OLLAMA_NUM_PREDICT", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_OLLAMA_TIMEOUT_SEC", raising=False)
    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_THINK", "0")

    show_calls = {"n": 0}

    def fake_show_post(url, json=None, timeout=None, trust_env=None):
        show_calls["n"] += 1
        req = httpx.Request("POST", url)
        model = str((json or {}).get("model") or "")
        if "qwen3:8b" in model:
            return httpx.Response(200, request=req, json={"model_info": {"qwen3.context_length": 40960}})
        if "Qwen3.6" in model or "35b-a3b" in model:
            return httpx.Response(200, request=req, json={"model_info": {"qwen35moe.context_length": 262144}})
        return httpx.Response(500, request=req, json={"error": "offline"})

    monkeypatch.setattr("httpx.post", fake_show_post)

    ollama = OllamaModel()
    assert ollama.get_model_max_context("hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M") == 262144
    assert ollama.get_model_max_context("hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M") == 262144
    assert show_calls["n"] == 1  # Bellek önbelleğinden okunmalı
    assert ollama.get_model_max_context("qwen3:8b") == 40960
    assert ollama.get_model_max_context("custom-offline:7b") == 65536
    assert OllamaModel.infer_family_max_context("qwen3.5:9b") == 131072
    assert OllamaModel.infer_family_max_context("qwen3.6:35b-a3b") == 262144

    # ProviderModel: qwen3.6 tabanı 65536, uzun istemde 131072 ve 262144 kademelerine genişlemeli
    provider = ProviderModel(SecurityPolicy())
    _, _, ctx_moe_base, pred_moe_base, _, _ = provider._resolve_ollama_runtime(
        model="qwen3.6:35b-a3b",
        prompt_chars=500,
    )
    assert ctx_moe_base == 65536
    assert pred_moe_base >= 8192

    _, _, ctx_128k, pred_128k, tout_128k, _ = provider._resolve_ollama_runtime(
        model="qwen3.6:35b-a3b",
        prompt_chars=260000,
    )
    assert ctx_128k == 131072
    assert pred_128k >= 12288
    assert tout_128k >= 420.0

    _, _, ctx_256k, pred_256k, tout_256k, _ = provider._resolve_ollama_runtime(
        model="qwen3.6:35b-a3b",
        prompt_chars=500000,
    )
    assert ctx_256k == 262144
    assert pred_256k >= 12288
    assert tout_256k >= 600.0

    # Önbellekli HuggingFace modeli de doğal kapasitesine kadar otomatik büyümeli
    provider._model_ctx_cache["hf.co/org/custom-256k:q4_k_m"] = 262144
    _, _, ctx_hf_256k, _, _, _ = provider._resolve_ollama_runtime(
        model="hf.co/org/custom-256k:Q4_K_M",
        prompt_chars=480000,
    )
    assert ctx_hf_256k == 262144

    # OllamaModel.generate_structured_json sabit 16384 yerine büyük istemde bağlamı büyütmeli
    captured_gen: list[dict] = []

    def fake_generate_post(url, json=None, timeout=None, trust_env=None):
        captured_gen.append(json or {})
        req = httpx.Request("POST", url)
        return httpx.Response(200, request=req, json={"done": True, "response": '{"ok": true}'})

    monkeypatch.setattr("httpx.post", fake_generate_post)
    _mp_setattr(monkeypatch, ollama, "is_available", lambda: True)
    # Varsayılan qwen3.5:4b modeli 131072 tavanıyla 90k istemde 65536 bağlama büyümeli
    res_q35 = ollama.generate_structured_json("A" * 90000, {"type": "object"})
    assert res_q35 == {"ok": True}
    assert captured_gen[0]["options"]["num_ctx"] == 65536

    _mp_setattr(monkeypatch, ollama, "llm_model", "qwen3:8b")
    res_q8 = ollama.generate_structured_json("A" * 90000, {"type": "object"})
    assert res_q8 == {"ok": True}
    assert captured_gen[1]["options"]["num_ctx"] == 40960

    _mp_setattr(monkeypatch, ollama, "llm_model", "qwen3.6:35b-a3b")
    res_json = ollama.generate_structured_json("A" * 180000, {"type": "object"})
    assert res_json == {"ok": True}
    assert captured_gen[2]["options"]["num_ctx"] >= 65536


def test_model_pull_stream_cli_fallback_and_delete_endpoints(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from viewmodels.main_viewmodel import MainViewModel
    from views.web_view import create_app

    archive = tmp_path / "archive"
    archive.mkdir()
    main_vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "model_mgr.db")
    try:
        installed: list[dict[str, Any]] = [
            {
                "name": "qwen3:8b",
                "size": 5225388164,
                "details": {"parameter_size": "8.2B", "quantization_level": "Q4_K_M", "family": "qwen3"},
                "capabilities": ["completion", "tools"],
            },
            {
                "name": "qwen3:4b-instruct",
                "size": 2497293803,
                "details": {"parameter_size": "4.0B", "quantization_level": "Q4_K_M", "family": "qwen3"},
                "capabilities": ["completion", "tools"],
            },
        ]
        _mp_setattr(monkeypatch, main_vm.engine.ollama, "_fetch_tags", lambda timeout=2.5: list(installed))
        _mp_setattr(monkeypatch, main_vm.engine.ollama, "is_available", lambda: True)

        app = create_app(main_vm)
        client = TestClient(app)

        # UI elemanları HTML/CSS/JS içinde mevcut olmalı
        html = client.get("/").text
        assert 'id="model-manager-dialog"' in html
        assert 'id="hf-model-input"' in html
        assert "data-open-model-manager" in html
        assert ".model-manager-dialog" in client.get("/static/dashboard.css").text
        js_text = client.get("/static/dashboard.js").text
        assert "/api/models/local/pull/stream" in js_text
        assert "/api/models/local/delete" in js_text

        # GET /api/models/local max_context bilgisi içermeli
        list_res = client.get("/api/models/local")
        assert list_res.status_code == 200
        list_data = list_res.json()
        assert all((m.get("max_context") or 0) >= 65536 for m in list_data["models"])

        # Bulut referansı 422 ile reddedilmeli
        bad_pull = client.post("/api/models/local/pull/stream", json={"reference": "qwen3:32b-cloud"})
        assert bad_pull.status_code == 422

        # 1) /api/pull akışlı model indirme doğrulaması
        seen_pull_payloads: list[dict] = []

        class _FakePullStream:
            status_code = 200

            def __init__(self, payload):
                seen_pull_payloads.append(payload)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_lines(self):
                yield json.dumps({"status": "pulling manifest"})
                yield json.dumps({"status": "downloading", "completed": 500, "total": 1000})
                yield json.dumps({"status": "success"})

        def fake_stream_pull(method, url, json=None, **kwargs):
            installed.append(
                {
                    "name": (json or {}).get("model"),
                    "size": 1000,
                    "details": {"parameter_size": "35B-A3B", "quantization_level": "Q4_K_M", "family": "qwen35moe"},
                    "capabilities": ["completion"],
                }
            )
            return _FakePullStream(json or {})

        monkeypatch.setattr("httpx.stream", fake_stream_pull)
        stream_res = client.post(
            "/api/models/local/pull/stream",
            json={"reference": "https://huggingface.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M"},
        )
        assert stream_res.status_code == 200
        assert seen_pull_payloads[0]["model"] == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M"
        events = [json.loads(line) for line in stream_res.text.splitlines() if line.strip()]
        assert any(e.get("type") == "progress" and e.get("percent") == 50.0 for e in events)
        done_ev = next(e for e in events if e.get("type") == "done")
        assert done_ev["model"] == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M"
        assert any(m["name"] == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M" for m in done_ev["models"])

        # 2) OLLAMA_NO_CLOUD hatasında CLI fallback (`OLLAMA_NO_CLOUD=0` + resolved models dir) doğrulaması
        fake_exe = tmp_path / "ollama.exe"
        fake_exe.write_bytes(b"stub")
        models_dir = tmp_path / "custom_models"
        models_dir.mkdir()
        monkeypatch.setenv("OLLAMA_MODELS", str(models_dir))
        _mp_setattr(monkeypatch, main_vm.engine.ollama, "_resolve_ollama_executable", lambda: fake_exe)

        class _NoCloudPullStream:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_lines(self):
                yield json.dumps({"error": "cloud models disabled by OLLAMA_NO_CLOUD"})

        cli_captured: dict = {}

        class _FakeCliStdout:
            def __init__(self, content: str):
                self._content = content
                self._idx = 0

            def read(self, n: int = 1) -> str:
                if self._idx >= len(self._content):
                    return ""
                ch = self._content[self._idx : self._idx + n]
                self._idx += len(ch)
                return ch

        class _FakeCliPopen:
            def __init__(self, cmd, stdout=None, stderr=None, text=None, encoding=None, errors=None, env=None, creationflags=0):
                cli_captured["cmd"] = list(cmd)
                cli_captured["env"] = dict(env or {})
                self.stdout = _FakeCliStdout("pulling 45%\nsuccess\n")

            def poll(self):
                return 0

            def wait(self):
                return 0

        monkeypatch.setattr("httpx.stream", lambda *a, **kw: _NoCloudPullStream())
        monkeypatch.setattr("models.ollama_model.subprocess.Popen", _FakeCliPopen)
        pull_sync_res = client.post("/api/models/local/pull", json={"reference": "qwen3.5:9b"})
        assert pull_sync_res.status_code == 200
        assert cli_captured["cmd"][1:] == ["pull", "qwen3.5:9b"]
        assert cli_captured["env"]["OLLAMA_NO_CLOUD"] == "0"
        assert cli_captured["env"]["OLLAMA_MODELS"] == str(models_dir)

        # 3) Model silme ve aktif modelin otomatik kalan modele geçmesi
        deleted_calls: list[str] = []

        def fake_httpx_request(method, url, json=None, **kwargs):
            import httpx

            target = str((json or {}).get("model") or "")
            deleted_calls.append(target)
            installed[:] = [m for m in installed if m["name"] != target]
            return httpx.Response(200, request=httpx.Request(method, url), json={"status": "deleted"})

        monkeypatch.setattr("httpx.request", fake_httpx_request)
        main_vm.engine.provider.ollama_model = "qwen3:8b"
        main_vm.engine.ollama.llm_model = "qwen3:8b"

        del_res = client.post("/api/models/local/delete", json={"model": "qwen3:8b"})
        assert del_res.status_code == 200
        del_body = del_res.json()
        assert del_body["deleted"] is True
        assert del_body["switched_active"] is True
        assert del_body["active_model"] == "hf.co/ggml-org/Qwen3.6-35B-A3B-GGUF:Q4_K_M"
        actual_active_model = str(getattr(main_vm.engine.provider, "ollama_model", "") or "")
        assert actual_active_model != "qwen3:8b"

        del_path_res = client.delete("/api/models/local/qwen3:4b-instruct")
        assert del_path_res.status_code == 200
        assert "qwen3:4b-instruct" in deleted_calls
    finally:
        main_vm.close()

