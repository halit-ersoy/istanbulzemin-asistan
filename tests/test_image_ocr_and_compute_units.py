"""Resim OCR desteği ve donanım/işlem birimi (CPU/GPU) seçimi testleri."""

from __future__ import annotations

import json
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.provider_model import ProviderModel
from models.schemas import FileHealthStatus, SecurityPolicy
from services.compute_service import ComputeService
from services.docling_adapter import DoclingAdapter
from services.document_structure_service import DocumentStructureService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _mock_dense_embeddings(engine: EngineModel, dim: int = 8) -> None:
    model_name = getattr(engine.ollama, "embedding_model", "embeddinggemma-2:270m") or "embeddinggemma-2:270m"

    def _fake_embed_texts(texts: list[str], *args: Any, **kwargs: Any) -> tuple[list[list[float]], str]:
        vecs: list[list[float]] = []
        for idx, t in enumerate(texts):
            seed = sum(ord(ch) for ch in str(t)) + idx + 1
            vecs.append([round(((seed + k) % 97) / 97.0 + 0.01, 4) for k in range(dim)])
        engine.ollama.last_embedding_dim = dim
        engine.ollama.last_embed_model_used = model_name
        engine.ollama.last_embed_model_digest = "sha256:testocr001"
        engine.ollama.last_embed_used_fallback = False
        return vecs, model_name

    engine.ollama.embed_texts = _fake_embed_texts  # type: ignore[method-assign]
    engine.ollama.expected_model_digest = "sha256:testocr001"
    engine.ollama.probe = lambda force=False: True  # type: ignore[method-assign]
    engine.ollama.get_live_embedding_digest = lambda: "sha256:testocr001"  # type: ignore[method-assign]
    engine.vector_store.expected_embedding_model = model_name
    engine.vector_store.expected_model_digest = "sha256:testocr001"
    engine.runtime_profile["vector_dim"] = dim


def test_image_ocr_extraction_and_indexing(tmp_path: Path):
    archive = tmp_path / "arsiv_ocr"
    archive.mkdir()
    img_path = archive / "kroki_plan.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nfake_png_bytes")
    txt_path = archive / "notlar.txt"
    txt_path.write_text("Kadıköy şantiyesi temel etüt notları.", encoding="utf-8")

    captured_calls: list[dict[str, Any]] = []

    class FakeAdapter:
        available = True
        python_path = "fake-docling-python"

        def convert_image(self, path: Path, *, device: str | None = None, num_threads: int | None = None):
            captured_calls.append({"path": Path(path), "device": device, "num_threads": num_threads})
            return {
                "status": "success",
                "pages": [(1, "FORE KAZIK KESIT PLANI BH-12")],
                "errors": [],
                "ocr_enabled": True,
                "document": {"ocr_fallback_regions": []},
                "device_used": device or "cpu",
                "device_requested": device or "auto",
            }

    svc = DocumentStructureService(docling_adapter=FakeAdapter(), ocr_device="cpu", ocr_threads=4)
    extracted = svc.extract_structured(img_path)
    assert extracted.extraction_strategy == "docling_image_ocr"
    assert extracted.health_status == FileHealthStatus.PARTIAL_NEEDS_OCR
    assert "FORE KAZIK KESIT PLANI BH-12" in extracted.full_text
    assert extracted.sections[0].page_start == 1
    assert captured_calls[-1]["device"] == "cpu"
    assert captured_calls[-1]["num_threads"] == 4

    # Boş OCR sonucu durumunda da çökmemeli, anlamlı uyarı döndürmeli
    class EmptyAdapter:
        available = True

        def convert_image(self, path: Path, *, device: str | None = None, num_threads: int | None = None):
            return {"status": "success", "pages": [(1, "")], "errors": [], "ocr_enabled": True, "document": {}}

    empty_svc = DocumentStructureService(docling_adapter=EmptyAdapter())
    empty_ext = empty_svc.extract_structured(img_path)
    assert empty_ext.health_status == FileHealthStatus.PARTIAL_NEEDS_OCR
    assert empty_ext.quality_warnings

    # Tam EngineModel taramasında .png dosyası atlanmamalı ve FTS5'te aranabilmeli
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive], allow_unrestricted_paths=True),
        db_path=tmp_path / "ocr.db",
        qdrant_path=tmp_path / "qdrant_ocr",
    )
    try:
        _mock_dense_embeddings(engine)
        engine.structure_service.docling_adapter = FakeAdapter()
        report = engine.scan_and_index([archive])
        assert report.total_files == 2
        assert report.by_health_status.get("unsupported", 0) == 0
        hits = engine.catalog.search_fts5("KESIT")
        assert any(h.file_name == "kroki_plan.png" for h in hits)
    finally:
        engine.close()


def test_docling_adapter_passes_device_and_threads_via_env(tmp_path: Path, monkeypatch):
    fake_py = tmp_path / "python.exe"
    fake_py.write_text("", encoding="utf-8")
    img_path = tmp_path / "sample.jpg"
    img_path.write_bytes(b"\xff\xd8\xff\xe0fake")

    seen_runs: list[dict[str, Any]] = []

    def _fake_run(args, *, timeout=None, env=None, **kwargs):
        seen_runs.append({"cmd": args, "env": dict(env or {})})
        out_file = Path(args[3])
        out_file.write_text(
            json.dumps(
                {
                    "status": "success",
                    "pages": [(1, "Deneme JPG OCR")],
                    "ocr_enabled": True,
                    "device_requested": (env or {}).get("ISTANBULZEMIN_OCR_DEVICE"),
                    "device_used": "cpu",
                    "errors": [],
                    "document": {},
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("services.local_process.run_local_process", _fake_run)
    adapter = DoclingAdapter(python_path=fake_py, device="gpu", num_threads=6)
    res = adapter.convert_image(img_path)
    assert res["pages"] == [[1, "Deneme JPG OCR"]]
    assert seen_runs[-1]["cmd"][4] == "image"
    assert seen_runs[-1]["env"]["ISTANBULZEMIN_OCR_DEVICE"] == "gpu"
    assert seen_runs[-1]["env"]["ISTANBULZEMIN_OCR_THREADS"] == "6"


def test_ollama_and_provider_num_gpu_options(monkeypatch):
    assert OllamaModel.device_to_num_gpu("cpu") == 0
    assert OllamaModel.device_to_num_gpu("gpu") == 999
    assert OllamaModel.device_to_num_gpu("cuda") == 999
    assert OllamaModel.device_to_num_gpu("auto") is None

    posts: list[dict[str, Any]] = []

    class FakeResp:
        def __init__(self, payload: dict[str, Any]):
            self.status_code = 200
            self.text = json.dumps(payload)
            self._payload = payload

        def json(self):
            return self._payload

        def raise_for_status(self):
            return None

    def _fake_post(url: str, *, json: dict[str, Any] | None = None, **kwargs):
        body = json or {}
        posts.append({"url": url, "json": body})
        if url.endswith("/api/embed"):
            return FakeResp({"embeddings": [[0.1, 0.2, 0.3]]})
        if url.endswith("/api/generate"):
            return FakeResp({"response": '{"summary": "tamam"}'})
        return FakeResp({})

    monkeypatch.setattr("models.ollama_model.httpx.post", _fake_post)

    ol = OllamaModel()
    ol.is_available = lambda: True  # type: ignore[method-assign]
    ol.embedding_device = "cpu"
    ol.llm_device = "gpu"
    ol.embed_texts(["test metin"])
    assert posts[-1]["json"]["options"] == {"num_gpu": 0}

    ol.embedding_device = "auto"
    ol.embed_texts(["test auto"])
    assert "options" not in posts[-1]["json"]

    ol.generate_structured_json(
        "Basit JSON don",
        {"type": "object", "properties": {"summary": {"type": "string"}}},
        min_predict=64,
    )
    assert posts[-1]["json"]["options"]["num_gpu"] == 999

    prov = ProviderModel(SecurityPolicy(allowed_roots=[]))
    assert prov._build_ollama_options(4096, 128, False, num_gpu=0)["num_gpu"] == 0
    assert prov._build_ollama_options(4096, 128, False, num_gpu=999)["num_gpu"] == 999
    assert "num_gpu" not in prov._build_ollama_options(4096, 128, False, num_gpu=None)

    prov_posts: list[dict[str, Any]] = []

    def _fake_prov_post(url: str, *, json: dict[str, Any] | None = None, **kwargs):
        prov_posts.append(json or {})
        return FakeResp({"response": "yanit", "thinking": ""})

    monkeypatch.setattr("models.provider_model.httpx.post", _fake_prov_post)
    prov.ollama_device = "cpu"
    prov._post_ollama_generate("soru", model="qwen3.5:4b")
    assert prov_posts[-1]["options"]["num_gpu"] == 0
    prov.ollama_device = "gpu"
    prov._post_ollama_generate("soru", model="qwen3.5:4b")
    assert prov_posts[-1]["options"]["num_gpu"] == 999
    prov.ollama_device = "auto"
    prov._post_ollama_generate("soru", model="qwen3.5:4b")
    assert "num_gpu" not in prov_posts[-1]["options"]


def test_compute_service_endpoints_persistence_and_scan_override(tmp_path: Path):
    archive = tmp_path / "docs"
    archive.mkdir()
    (archive / "rapor.txt").write_text("Sondaj derinliği 25 metre.\n", encoding="utf-8")

    db_path = tmp_path / "compute.db"
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive], allow_unrestricted_paths=True),
        db_path=db_path,
        qdrant_path=tmp_path / "qdrant_compute",
    )
    _mock_dense_embeddings(engine)
    vm = MainViewModel(engine=engine)
    vm.archive_ops_vm.watcher.stability_window_sec = 0.05
    client = TestClient(create_app(vm))

    try:
        hw_resp = client.get("/api/system/hardware")
        assert hw_resp.status_code == 200
        hw_data = hw_resp.json()
        assert "cpu" in hw_data["hardware"]
        assert "memory" in hw_data["hardware"]
        assert "gpus" in hw_data["hardware"]
        assert "docling_env" in hw_data["hardware"]
        assert "ollama" in hw_data["hardware"]
        assert "qdrant" in hw_data["hardware"]
        workload_keys = {w["key"] for w in hw_data["workloads"]}
        assert {
            "ocr_device",
            "pdf_backend",
            "ocr_threads",
            "embedding_device",
            "deep_analysis_device",
            "chat_device",
            "qdrant_mode",
        }.issubset(workload_keys)

        scan_hw_resp = client.post("/api/system/hardware/scan")
        assert scan_hw_resp.status_code == 200
        assert scan_hw_resp.json()["hardware"]["scanned_at"]

        put_resp = client.put(
            "/api/system/compute",
            json={
                "ocr_device": "cpu",
                "ocr_threads": 4,
                "pdf_backend": "native",
                "embedding_device": "cpu",
                "deep_analysis_device": "gpu",
                "chat_device": "cpu",
            },
        )
        assert put_resp.status_code == 200, put_resp.text
        prefs = put_resp.json()["preferences"]
        assert prefs["ocr_device"] == "cpu"
        assert prefs["ocr_threads"] == 4
        assert prefs["pdf_backend"] == "native"
        assert prefs["embedding_device"] == "cpu"
        assert prefs["deep_analysis_device"] == "gpu"
        assert prefs["chat_device"] == "cpu"

        assert engine.structure_service.ocr_device == "cpu"
        assert engine.structure_service.ocr_threads == 4
        assert engine.structure_service.pdf_backend == "native"
        assert engine.ollama.embedding_device == "cpu"
        assert engine.ollama.llm_device == "gpu"
        assert engine.provider.ollama_device == "cpu"

        # Test izole compute-settings.json yüklemesi
        saved_path = tmp_path / "compute-settings.json"
        assert saved_path.is_file()
        reloaded = ComputeService(engine, settings_path=saved_path)
        assert reloaded.preferences.ocr_threads == 4
        assert reloaded.preferences.deep_analysis_device == "gpu"

        # Güvensiz harici Qdrant adresi reddedilmeli
        bad_q = client.put(
            "/api/system/compute",
            json={"qdrant_mode": "server_cpu", "qdrant_url": "https://example.com:6333"},
        )
        assert bad_q.status_code == 400

        # Tarama başlatma isteği gönderilen geçici CPU/GPU tercihini uygulamalı
        scan_req = client.post(
            "/api/archive/scans",
            json={
                "directories": [str(archive)],
                "run_kind": "initial_scan",
                "ocr_device": "auto",
                "embedding_device": "gpu",
                "pdf_backend": "auto",
            },
        )
        assert scan_req.status_code == 200, scan_req.text
        assert engine.structure_service.ocr_device == "auto"
        assert engine.ollama.embedding_device == "gpu"
        assert engine.structure_service.pdf_backend == "auto"

        # processed_success_percent ayrımı
        run_id = scan_req.json()["run_id"]
        engine.catalog.update_archive_run(
            run_id,
            total_files=100,
            processed_files=20,
            succeeded_files=18,
            unchanged_files=2,
            skipped_files=0,
            failed_files=0,
        )
        run_info = engine.catalog.get_archive_run(run_id)
        assert run_info is not None
        assert run_info["completion_percent"] == 20.0
        assert run_info["success_percent"] == 20.0
        assert run_info["processed_success_percent"] == 100.0
    finally:
        vm.close()


def test_hardware_ui_elements_and_no_innerhtml():
    root = Path(__file__).resolve().parent.parent
    html = (root / "views" / "templates" / "index.html").read_text(encoding="utf-8")
    js = (root / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")

    required_js_ids = [
        "scan-ocr-device",
        "scan-embedding-device",
        "scan-pdf-backend",
        "hw-scan-btn",
        "hw-scan-meta",
        "hw-cpu-val",
        "hw-ram-val",
        "hw-gpu-val",
        "hw-docling-val",
        "hw-ollama-val",
        "hw-qdrant-val",
        "compute-settings-form",
        "compute-workloads-list",
        "compute-qdrant-url",
        "compute-save-btn",
    ]
    for el_id in required_js_ids:
        assert f'id="{el_id}"' in html, f"{el_id} index.html icinde eksik"
        assert el_id in js, f"{el_id} dashboard.js icinde eksik"

    assert 'id="scan-open-hardware-btn"' in html
    assert 'data-go="hardware"' in html
    assert 'data-view="hardware"' in html
    assert 'data-panel="hardware"' in html
    assert re.search(r"\.innerHTML\b", js) is None


def test_resolve_compute_settings_path_isolated_from_git_root(tmp_path: Path, monkeypatch):
    from services.compute_service import PROJECT_ROOT, resolve_compute_settings_path

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_COMPUTE_SETTINGS_PATH", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_WORK_DIR", raising=False)

    assert resolve_compute_settings_path() == PROJECT_ROOT / "work" / "compute-settings.json"

    idx_db = tmp_path / "index" / "main-archive.db"
    assert resolve_compute_settings_path(idx_db) == tmp_path / "config" / "compute-settings.json"

    work_dir = tmp_path / "work"
    monkeypatch.setenv("ISTANBULZEMIN_WORK_DIR", str(work_dir))
    assert resolve_compute_settings_path(idx_db) == work_dir.resolve() / "compute-settings.json"

