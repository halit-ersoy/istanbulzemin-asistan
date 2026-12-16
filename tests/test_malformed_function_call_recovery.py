"""Araç çağrısı şema doğrulama, thinking+MALFORMED_FUNCTION_CALL kurtarma ve hata sınıfına özel raporlama testleri."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from typing import Any

from docx import Document
import httpx
import pytest

from models.provider_model import ProviderModel
from models.schemas import SecurityPolicy
from services.general_assistant_service import GeneralAssistantService
from tests.test_multi_person_profile_010 import _DummyProvider, _build_temp_app, _seed_text_doc
from tests.test_workbook_chat_edit import _make_auth_headers, _parse_ndjson


def test_centralized_tool_schema_validation_rejects_invalid_calls_before_execution(tmp_path: Path) -> None:
    from services.tool_schema_validator import TOOL_JSON_SCHEMAS, validate_tool_call

    expected_tools = {
        "search_archive",
        "find_archive_documents",
        "search_archive_tables",
        "read_archive_document",
        "web_search",
        "run_python",
        "edit_uploaded_word",
        "edit_uploaded_workbook",
        "render_pdf",
    }
    assert expected_tools.issubset(set(TOOL_JSON_SCHEMAS.keys()))

    # Bilinmeyen araç adı, eksik zorunlu parametre ve yanlış tip doğrulamadan geçmemeli
    res_unknown = validate_tool_call("nonexistent_tool_xyz", {"query": "test"})
    assert res_unknown["ok"] is False
    assert "ARAÇ DOĞRULAMA HATASI" in res_unknown["feedback"]

    res_missing = validate_tool_call("search_archive", {})
    assert res_missing["ok"] is False
    assert "ARAÇ DOĞRULAMA HATASI" in res_missing["feedback"]

    res_type = validate_tool_call("read_archive_document", {"doc_id": "abc"})
    assert res_type["ok"] is False
    assert "ARAÇ DOĞRULAMA HATASI" in res_type["feedback"]

    res_enum = validate_tool_call(
        "calculate_archive_table",
        {"doc_id": 1, "column": "Tutar", "operation": "MEDIAN"},
    )
    assert res_enum["ok"] is False

    res_ok = validate_tool_call("search_archive", {"query": "motorin", "top_k": 10})
    assert res_ok["ok"] is True

    # Uçtan uca orkestratör testi: geçersiz çağrılar çalıştırılmadan modele geri bildirilmeli
    client, vm, catalog = _build_temp_app(tmp_path, db_name="schema_val_e2e.db")
    try:
        doc_id, _ = _seed_text_doc(
            catalog,
            tmp_path / "archive",
            file_name="Tershane_Motorin_Raporu.pdf",
            pages=[(1, "Tershane İstanbul şantiyesi motorin maliyeti 125.000 TL olarak gerçekleşmiştir.")],
            sha_tag="schema-e2e-1",
        )
        executed_calls: list[tuple[str, dict[str, Any]]] = []
        orig_run_tool = vm.query_vm.assistant_service._run_tool

        def _spy_run_tool(tool_name: str, args: dict[str, Any], *a: Any, **kw: Any):
            executed_calls.append((tool_name, dict(args)))
            return orig_run_tool(tool_name, args, *a, **kw)

        vm.query_vm.assistant_service._run_tool = _spy_run_tool  # type: ignore[method-assign]
        vm.engine.security_policy.allow_cloud_for_internal = True
        vm.engine.security_policy.allow_cloud_for_confidential = True

        class _SchemaRepairProvider(_DummyProvider):
            def __init__(self) -> None:
                self.prompts: list[str] = []

            def cloud_readiness(self) -> dict[str, Any]:
                return {"ready": True, "model": "gemini-4-hydrogen"}

            def stream_gemini_api(self, prompt: str, **kwargs: Any):
                self.prompts.append(prompt)
                n = len(self.prompts)
                if n == 1:
                    yield {"type": "token", "delta": json.dumps({"tool": "hayali_arac", "args": {"x": 1}})}
                elif n == 2:
                    assert "ARAÇ DOĞRULAMA HATASI" in prompt
                    yield {"type": "token", "delta": json.dumps({"tool": "search_archive", "args": {}})}
                elif n == 3:
                    assert "ARAÇ DOĞRULAMA HATASI" in prompt
                    yield {"type": "token", "delta": json.dumps({"tool": "read_archive_document", "args": {"doc_id": "gecersiz"}})}
                elif n == 4:
                    assert "ARAÇ DOĞRULAMA HATASI" in prompt
                    yield {"type": "token", "delta": json.dumps({"tool": "read_archive_document", "args": {"doc_id": doc_id}})}
                else:
                    yield {"type": "token", "delta": "Tershane İstanbul şantiyesinin motorin maliyeti 125.000 TL'dir."}

            stream_ollama_api = stream_gemini_api

        vm.engine.provider = _SchemaRepairProvider()
        events = list(
            vm.query_vm.assistant_service.stream_run(
                "Tershane İstanbul motorin maliyeti nedir?",
                allow_web_search=False,
                prefer_cloud=True,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        assert done["status"] == "completed"
        assert [t for t, _ in executed_calls] == ["read_archive_document"]
        assert len(done["coverage"]["execution_plan"]["rejected_tool_calls"]) == 3
        assert "125.000 TL" in done["answer_text"]
    finally:
        vm.close()


def test_stream_gemini_api_thinking_then_malformed_function_call_auto_retries_and_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    provider = ProviderModel(
        SecurityPolicy(),
        gemini_api_key="AIzaTestKey",
        gemini_model="gemini-4-hydrogen",
        cloud_settings_path=tmp_path / "cloud_thinking_malformed.json",
    )

    stream_calls: list[dict[str, Any]] = []

    class _FakeSSEResp:
        def __init__(self, lines: list[str]) -> None:
            self.status_code = 200
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def iter_lines(self):
            return iter(self._lines)

        def read(self) -> bytes:
            return b""

    def _fake_stream(method: str, url: str, json: dict[str, Any] | None = None, **kwargs: Any):
        stream_calls.append(dict(json or {}))
        if len(stream_calls) == 1:
            return _FakeSSEResp(
                [
                    'data: {"candidates":[{"content":{"parts":[{"thought":true,"text":"Önce aracı planlıyorum..."}]}}]}',
                    'data: {"candidates":[{"content":{"parts":[]},"finishReason":"MALFORMED_FUNCTION_CALL"}]}',
                ]
            )
        return _FakeSSEResp(
            [
                'data: {"candidates":[{"content":{"parts":[{"thought":true,"text":"Düz metin JSON döndürüyorum."}]}}]}',
                'data: {"candidates":[{"content":{"parts":[{"text":"Geçerli yanıt tamamlandı."}]},"finishReason":"STOP"}]}',
            ]
        )

    monkeypatch.setattr("models.provider_model.httpx.stream", _fake_stream)
    events = list(provider.stream_gemini_api("Tershane raporunu incele"))

    assert len(stream_calls) == 2
    assert stream_calls[0]["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"
    assert "systemInstruction" in stream_calls[0]
    assert "functionCall" in stream_calls[1]["contents"][0]["parts"][0]["text"]
    assert "functionCall" in stream_calls[1]["systemInstruction"]["parts"][0]["text"]
    assert any(ev.get("type") == "thinking" for ev in events)
    assert "".join(ev["delta"] for ev in events if ev.get("type") == "token") == "Geçerli yanıt tamamlandı."
    assert not any(ev.get("type") == "error" for ev in events)

    # _call_gemini_rest da MALFORMED_FUNCTION_CALL durumunda tek seferlik düzeltici yeniden deneme yapmalı
    rest_calls: list[dict[str, Any]] = []

    def _fake_post(url: str, json: dict[str, Any] | None = None, **kwargs: Any):
        rest_calls.append(dict(json or {}))
        req = httpx.Request("POST", url)
        if len(rest_calls) == 1:
            return httpx.Response(
                200,
                request=req,
                json={"candidates": [{"content": {"parts": [{"thought": True, "text": "Düşünce"}]}, "finishReason": "MALFORMED_FUNCTION_CALL"}]},
            )
        return httpx.Response(
            200,
            request=req,
            json={"candidates": [{"content": {"parts": [{"text": "REST düzeltildi."}]}, "finishReason": "STOP"}]},
        )

    monkeypatch.setattr("models.provider_model.httpx.post", _fake_post)
    rest_out = provider._call_gemini_rest("Soru", key="AIzaTestKey")
    assert len(rest_calls) == 2
    assert rest_out == "REST düzeltildi."


def test_group26_multi_tool_then_malformed_function_call_recovers_to_completed(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="group26_malformed.db")
    try:
        doc_id, _ = _seed_text_doc(
            catalog,
            tmp_path / "archive",
            file_name="Tershane_Istanbul_Motorin.pdf",
            pages=[(2, "Tershane İstanbul şantiyesi motorin maliyeti 3.400.000 TL (USD/TRY=34,00 ile 100.000 USD).")],
            sha_tag="grp26-1",
        )
        vm.engine.security_policy.allow_cloud_for_internal = True
        vm.engine.security_policy.allow_cloud_for_confidential = True

        class _Group26Provider(_DummyProvider):
            def __init__(self) -> None:
                self.prompts: list[str] = []

            def cloud_readiness(self) -> dict[str, Any]:
                return {"ready": True, "model": "gemini-4-hydrogen"}

            def stream_gemini_api(self, prompt: str, **kwargs: Any):
                self.prompts.append(prompt)
                n = len(self.prompts)
                if n == 1:
                    yield {
                        "type": "token",
                        "delta": json.dumps(
                            [
                                {"tool": "find_archive_documents", "args": {"query": "Tershane"}},
                                {"tool": "search_archive", "args": {"query": "Tershane İstanbul motorin"}},
                            ],
                            ensure_ascii=False,
                        ),
                    }
                    return
                if n == 2:
                    yield {"type": "thinking", "delta": "Kaynaklar toplandı, sentez yapılıyor..."}
                    yield {
                        "type": "error",
                        "truncated": False,
                        "retryable": True,
                        "finish_reason": "MALFORMED_FUNCTION_CALL",
                        "message": "Bulut akışı tamamlanamadan kesildi (MALFORMED_FUNCTION_CALL).",
                    }
                    return
                # Kurtarma denemesi araçsız final_synthesis_only istemi ile çağrılmış olmalı
                assert "ARAÇLAR: Bu son sentez adımında yeni araç çağrısı devre dışıdır" in prompt
                assert "MALFORMED_FUNCTION_CALL" in prompt
                yield {
                    "type": "token",
                    "delta": (
                        f"Tershane_Istanbul_Motorin.pdf (doc_id={doc_id}, Sayfa 2) belgesine göre "
                        "motorin maliyeti 3.400.000 TL (100.000 USD) olarak kayıtlıdır."
                    ),
                }

            stream_ollama_api = stream_gemini_api

        vm.engine.provider = _Group26Provider()
        events = list(
            vm.query_vm.assistant_service.stream_run(
                "bana tershane istanbul şantiyesinin motorin maliyetini dolar cinsinden yaz.",
                allow_web_search=False,
                prefer_cloud=True,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        assert done["status"] == "completed"
        assert "3.400.000 TL" in done["answer_text"]
        assert done["coverage"]["execution_plan"]["finish_reason"] == "MALFORMED_FUNCTION_CALL"
        assert done["coverage"]["execution_plan"]["malformed_recovery_attempts"] == 1
        assert not any("süre/bağlantı" in w.lower() for w in done["warnings"])
    finally:
        vm.close()


def test_group34_word_edit_inspect_then_malformed_recovers_with_apply_plan(tmp_path: Path) -> None:
    doc = Document()
    doc.add_heading("Özet", level=1)
    doc.add_paragraph("Deneyimli mühendis.")
    doc.add_heading("Beceriler", level=1)
    doc.add_paragraph("Python, SQL")
    buf = BytesIO()
    doc.save(buf)

    client, vm, _ = _build_temp_app(tmp_path, db_name="group34_malformed.db")
    try:
        vm.engine.security_policy.allow_cloud_for_internal = True
        vm.engine.security_policy.allow_cloud_for_confidential = True

        class _Group34WordProvider(_DummyProvider):
            def __init__(self) -> None:
                self.prompts: list[str] = []

            def cloud_readiness(self) -> dict[str, Any]:
                return {"ready": True, "model": "gemini-3.8-flash"}

            def stream_gemini_api(self, prompt: str, **kwargs: Any):
                self.prompts.append(prompt)
                n = len(self.prompts)
                if n == 1:
                    yield {
                        "type": "token",
                        "delta": json.dumps(
                            {"tool": "edit_uploaded_word", "args": {"operation": "inspect", "view": "headings"}},
                            ensure_ascii=False,
                        ),
                    }
                    return
                if n == 2:
                    yield {
                        "type": "error",
                        "truncated": False,
                        "retryable": True,
                        "finish_reason": "MALFORMED_FUNCTION_CALL",
                        "message": "Bulut akışı tamamlanamadan kesildi (MALFORMED_FUNCTION_CALL).",
                    }
                    return
                # Kurtarma denemesinde araç çağrısı hala gerekli olduğu için edit_uploaded_word düzeltme yönergesi verilmeli
                assert "MALFORMED_FUNCTION_CALL" in prompt
                assert "edit_uploaded_word" in prompt
                yield {
                    "type": "token",
                    "delta": json.dumps(
                        {
                            "tool": "edit_uploaded_word",
                            "args": {
                                "operation": "apply_plan",
                                "operations": [{"action": "delete_section", "heading_text": "Beceriler"}],
                            },
                        },
                        ensure_ascii=False,
                    ),
                }

            stream_ollama_api = stream_gemini_api

        vm.engine.provider = _Group34WordProvider()
        _make_auth_headers(vm, client)
        sid = "group34-word-recovery"
        up = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "CV.docx"},
            content=buf.getvalue(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert up.status_code == 200, up.text
        att_id = up.json()["attachment_id"]

        resp = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "belgemdeki beceriler kismini sil.",
                "attachment_ids": [att_id],
                "prefer_cloud": True,
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert resp.status_code == 200, resp.text
        done = next(ev["payload"] for ev in _parse_ndjson(resp.text) if ev["type"] == "done")
        assert done["status"] == "completed"
        assert len(done["file_exports"]) == 1
        assert done["coverage"]["execution_plan"]["malformed_recovery_attempts"] >= 1
    finally:
        vm.close()


def test_group44_long_python_after_early_error_recovers_beyond_180s_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, vm, _ = _build_temp_app(tmp_path, db_name="group44_long_py.db")
    try:
        vm.engine.security_policy.allow_cloud_for_internal = True
        vm.engine.security_policy.allow_cloud_for_confidential = True
        svc = vm.query_vm.assistant_service

        fake_clock = {"t": 1000.0}

        def _fake_perf_counter() -> float:
            fake_clock["t"] += 0.001
            return fake_clock["t"]

        monkeypatch.setattr("services.general_assistant_service.time.perf_counter", _fake_perf_counter)

        exec_calls = {"n": 0}

        def _fake_py_execute(code: str, **kwargs: Any) -> dict[str, Any]:
            exec_calls["n"] += 1
            if exec_calls["n"] == 1:
                return {
                    "ok": False,
                    "status": "failed",
                    "returncode": 1,
                    "stdout": "",
                    "stderr": "KeyError: 'path'",
                    "created_pdfs": [],
                    "created_outputs": [],
                    "rejected_outputs": [],
                    "warnings": ["KeyError: 'path'"],
                }
            # 2. Python adımı uzun analiz simüle eder (toplam süre > 180 sn üzerine çıkar)
            fake_clock["t"] += 210.0
            return {
                "ok": True,
                "status": "completed",
                "returncode": 0,
                "stdout": "Toplam Mazot: 12.500 L | Tutar: 510.000 TL",
                "stderr": "",
                "created_pdfs": [],
                "created_outputs": [],
                "rejected_outputs": [],
                "warnings": [],
            }

        monkeypatch.setattr(svc.python_executor, "execute", _fake_py_execute)

        # Senaryo A: 1. run_python hatalı, 2. run_python başarılı (>210 sn), 3. adımda MALFORMED_FUNCTION_CALL -> yedek sentez / kurtarma engellenmeden tamamlanmalı
        class _Group44Provider(_DummyProvider):
            def __init__(self) -> None:
                self.calls: list[str] = []

            def cloud_readiness(self) -> dict[str, Any]:
                return {"ready": True, "model": "gemini-4-hydrogen"}

            def api_model_settings(self) -> dict[str, Any]:
                return {
                    "providers": {},
                    "models": [
                        {
                            "choice": "api:openai/gpt-5.4",
                            "provider": "openai",
                            "id": "gpt-5.4",
                            "label": "OpenAI GPT-5.4",
                            "ready": True,
                        }
                    ],
                    "default_model": "",
                }

            def _select_provider(self, *a: Any, **kw: Any) -> tuple[str, list[str]]:
                return "cloud_gemini", []

            def stream_gemini_api(self, prompt: str, **kwargs: Any):
                if str(kwargs.get("model") or "").startswith("api:"):
                    yield {
                        "type": "token",
                        "delta": "Yedek model özeti: Toplam Mazot 12.500 L, Tutar 510.000 TL.",
                    }
                    return
                self.calls.append(prompt)
                n = len(self.calls)
                if n == 1:
                    yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": "print(att['path'])"}})}
                    return
                if n == 2:
                    yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": "print('12.500 L')"}})}
                    return
                # 3. çağrı ve adım içi kurtarma denemeleri hep MALFORMED_FUNCTION_CALL üretirse bile yedek senteze (>180 sn & early_python_failed=False) düşebilmeli!
                yield {
                    "type": "error",
                    "truncated": False,
                    "retryable": True,
                    "finish_reason": "MALFORMED_FUNCTION_CALL",
                    "message": "Bulut akışı tamamlanamadan kesildi (MALFORMED_FUNCTION_CALL).",
                }

            stream_ollama_api = stream_gemini_api

        prov = _Group44Provider()
        vm.engine.provider = prov
        events = list(
            svc.stream_run(
                "bu belgeyi analiz et ve özetle.",
                allow_web_search=False,
                allow_archive_search=False,
                prefer_cloud=True,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        # Hem adım içi kurtarma denemesi >180 sn sınırına takılmadan çalışmış olmalı (calls >= 4),
        # hem de erken KeyError sonrası başarılı Python adımı olduğu için yedek sentez engellenmeden completed dönmeli!
        assert len(prov.calls) >= 4
        assert done["coverage"]["execution_plan"]["malformed_recovery_attempts"] >= 1
        assert done["status"] == "completed"
        assert "12.500 L" in done["answer_text"]
    finally:
        vm.close()


def test_unrecoverable_malformed_function_call_partial_has_accurate_non_timeout_messages(
    tmp_path: Path,
) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="malformed_partial_msg.db")
    try:
        doc_id, _ = _seed_text_doc(
            catalog,
            tmp_path / "archive",
            file_name="Tershane_Motorin_Fatura.pdf",
            pages=[(1, "Tershane şantiyesi motorin toplamı 92.400 TL'dir.")],
            sha_tag="mal-part-1",
        )
        vm.engine.security_policy.allow_cloud_for_internal = True
        vm.engine.security_policy.allow_cloud_for_confidential = True

        class _AlwaysMalformedAfterSearchProvider(_DummyProvider):
            def __init__(self) -> None:
                self.calls = 0

            def cloud_readiness(self) -> dict[str, Any]:
                return {"ready": True, "model": "gemini-4-hydrogen"}

            def api_model_settings(self) -> dict[str, Any]:
                return {"providers": {}, "models": [], "default_model": ""}

            def stream_gemini_api(self, prompt: str, **kwargs: Any):
                self.calls += 1
                if self.calls == 1:
                    yield {
                        "type": "token",
                        "delta": json.dumps({"tool": "search_archive", "args": {"query": "Tershane motorin"}}),
                    }
                    return
                yield {
                    "type": "error",
                    "truncated": False,
                    "retryable": True,
                    "finish_reason": "MALFORMED_FUNCTION_CALL",
                    "message": "Bulut akışı tamamlanamadan kesildi (MALFORMED_FUNCTION_CALL).",
                }

            stream_ollama_api = stream_gemini_api

        prov = _AlwaysMalformedAfterSearchProvider()
        vm.engine.provider = prov
        events = list(
            vm.query_vm.assistant_service.stream_run(
                "Tershane motorin toplamı nedir?",
                allow_web_search=False,
                prefer_cloud=True,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        assert done["status"] == "partial"
        assert done["coverage"]["verified"] is False
        assert any(c.get("doc_id") == doc_id for c in done["citations"])

        # Yanıltıcı süre/bağlantı/zaman aşımı metinleri ve bayrakları YER ALMAMALI
        assert "süre/bağlantı sınırı" not in done["answer_text"].lower()
        assert "zaman aşımı" not in done["answer_text"].lower()
        assert "MALFORMED_FUNCTION_CALL" in done["answer_text"]

        notes_joined = " ".join(done.get("security_notes") or [])
        assert "zaman aşımı" not in notes_joined.lower()
        assert "süre/bağlantı" not in notes_joined.lower()
        assert "MALFORMED_FUNCTION_CALL" in notes_joined

        act_texts = " ".join(str(a.get("text") or "") for a in (done["coverage"].get("activity_log") or []))
        assert "zaman aşımı" not in act_texts.lower()
        assert "MALFORMED_FUNCTION_CALL" in act_texts

        assert done["coverage"].get("sources_preserved_on_timeout") is not True
        assert done["coverage"].get("sources_preserved_on_malformed_call") is True
        assert done["coverage"].get("finish_reason") == "MALFORMED_FUNCTION_CALL"
        assert done["coverage"]["execution_plan"]["finish_reason"] == "MALFORMED_FUNCTION_CALL"
        assert 1 <= done["coverage"]["execution_plan"]["malformed_recovery_attempts"] <= 3
        assert prov.calls <= 5
    finally:
        vm.close()
