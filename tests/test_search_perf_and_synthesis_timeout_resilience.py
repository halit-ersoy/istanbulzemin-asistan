"""Hızlı arama indeksleme, kanıt birleştirme/sınırlandırma ve son model zaman aşımı dayanıklılık testleri."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from models.catalog_model import CatalogModel
from models.ollama_model import OllamaModel
from models.schemas import ConfidentialityLevel, SearchHit, SecurityPolicy
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_multi_person_profile_010 import _DummyProvider, _build_temp_app, _seed_excel_doc, _seed_text_doc


class _TimeoutThenFallbackProvider(_DummyProvider):
    """İlk aramadan sonra son sentezde zaman aşımı simüle eder; varsa tek yedek model çağrısını kaydeder."""

    def __init__(
        self,
        *,
        external_models: list[dict[str, Any]] | None = None,
        fallback_response: str | None = None,
        fallback_error: str | None = None,
    ) -> None:
        self._external_models = list(external_models or [])
        self._fallback_response = fallback_response
        self._fallback_error = fallback_error
        self.primary_calls: list[str] = []
        self.fallback_calls: list[tuple[str, str]] = []
        self.last_cloud_backend: str | None = "antigravity_cli"
        self.gemini_backend: str = "antigravity_cli"
        self.gemini_api_key: str | None = None
        self.agy_model: str = "Gemini 4 Hydrogen (Low)"

    def api_model_settings(self) -> dict[str, Any]:
        return {"providers": {}, "models": list(self._external_models), "default_model": ""}

    def _select_provider(
        self,
        question: str,
        raw_texts: Any,
        doc_ids_and_names: Any,
        doc_confidentialities: dict[int, Any],
        prefer_cloud: bool = True,
        explicit_confidential: bool = False,
    ) -> tuple[str, list[str]]:
        for did, _ in doc_ids_and_names:
            if doc_confidentialities.get(did) == ConfidentialityLevel.CONFIDENTIAL:
                return "local_qwen3", ["confidential"]
        return ("cloud_gemini" if prefer_cloud else "local_qwen3"), []

    def stream_gemini_api(self, prompt: str, **kwargs: Any):
        model_arg = str(kwargs.get("model") or "")
        if model_arg.startswith("api:") or kwargs.get("backend_override") == "rest":
            self.fallback_calls.append((model_arg or str(kwargs.get("backend_override")), prompt))
            if self._fallback_error:
                yield {"type": "error", "message": self._fallback_error}
                return
            if self._fallback_response:
                yield {"type": "token", "delta": self._fallback_response}
                return
            yield {"type": "error", "message": "Yedek yanıt tanımlı değil."}
            return

        self.primary_calls.append(prompt)
        if len(self.primary_calls) == 1:
            yield {
                "type": "token",
                "delta": json.dumps(
                    {
                        "tool": "search_archive",
                        "args": {"query": "Beykoz 1541 parsel jetgrout zemin iyileştirme"},
                        "status_note": "Beykoz 1541 parsel kayıtları aranıyor.",
                    },
                    ensure_ascii=False,
                ),
            }
            return
        yield {"type": "error", "message": "Antigravity CLI zaman aşımı (73s)"}

    stream_ollama_api = stream_gemini_api


class _Step1FailProvider(_DummyProvider):
    """İlk adımda sıfır araç ve sıfır kanıt ile başarısız olan sağlayıcı."""

    def __init__(self, *, external_models: list[dict[str, Any]] | None = None) -> None:
        self._external_models = list(external_models or [])
        self.calls: list[str] = []

    def api_model_settings(self) -> dict[str, Any]:
        return {"providers": {}, "models": list(self._external_models), "default_model": ""}

    def stream_gemini_api(self, prompt: str, **kwargs: Any):
        self.calls.append(prompt)
        yield {"type": "error", "message": "Antigravity CLI zaman aşımı (73s)"}

    stream_ollama_api = stream_gemini_api


class _FakeSharedModels:
    def __init__(self, models: list[dict[str, Any]], *, response: str | None = None, error: str | None = None) -> None:
        self._models = list(models)
        self._response = response
        self._error = error
        self.stream_calls: list[tuple[str, str]] = []

    def list_models(self) -> list[dict[str, Any]]:
        return list(self._models)

    def stream(self, choice: str, prompt: str, **kwargs: Any):
        self.stream_calls.append((choice, prompt))
        if self._error:
            yield {"type": "error", "message": self._error}
            return
        if self._response:
            yield {"type": "token", "delta": self._response}


def test_chitchat_never_triggers_archive_or_catalog_scan(tmp_path: Path, monkeypatch) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="chitchat_perf.db")
    _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="Beykoz_Rapor.pdf",
        pages=[(1, "Beykoz 1541 parsel jetgrout önerisi.")],
        sha_tag="chitchat-doc",
    )

    def _forbid_bulk_scan(*args, **kwargs):
        raise AssertionError("Basit sohbette katalog veya arşiv taraması tetiklenmemeli")

    monkeypatch.setattr(catalog, "get_all_documents", _forbid_bulk_scan)
    monkeypatch.setattr(catalog, "search_fts5", _forbid_bulk_scan)

    def _reply(prompt: str, call: int) -> str:
        if "Ne işe yarıyorsun" in prompt:
            return "Kurum arşivini arayabilir, belgeleri özetleyebilir ve tablo analizleri yapabilirim."
        return "Ben İstanbulzemin Asistanıyım."

    vm.engine.provider = _ScriptedAssistantProvider(_reply)
    sid = "sess-chitchat-perf"
    catalog.create_chat_session(session_id=sid, title="Tanışma")

    ev1 = list(vm.query_vm.assistant_service.stream_run("Sen kimsin?", session_id=sid, prefer_cloud=False))
    done1 = next(e["payload"] for e in ev1 if e["type"] == "done")
    assert done1["status"] == "completed"
    assert done1["coverage"]["execution_plan"]["executed_tools"] == []
    timings = done1["coverage"]["phase_timings_ms"]
    assert "archive_search" not in timings and "document_read" not in timings
    assert timings["answer_generation"] >= 0

    history_turn = [
        {"role": "user", "content": "Sen kimsin?"},
        {"role": "assistant", "content": done1["answer_text"]},
    ]
    ev2 = list(
        vm.query_vm.assistant_service.stream_run(
            "Ne işe yarıyorsun?",
            session_id=sid,
            conversation_history=history_turn,
            prefer_cloud=False,
        )
    )
    done2 = next(e["payload"] for e in ev2 if e["type"] == "done")
    assert done2["status"] == "completed"
    assert done2["coverage"]["execution_plan"]["executed_tools"] == []
    assert done2["citations"] == []


def test_single_project_query_returns_exact_doc_and_page_and_merges_page_chunks(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="single_project.db")
    doc_id, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="BEYKOZ_1541_6_JETGROUT_HESAP_RAPORU.pdf",
        pages=[
            (1, "İstanbul İli Beykoz İlçesi Çengeldere Mahallesi saha ön bilgisi."),
            (4, "Beykoz 1541 parsel temel zemin iyileştirme önerisi: 80 cm çaplı jetgrout kolonları 12 m derinlikte uygulanmalıdır."),
        ],
        sha_tag="beykoz-1541",
    )

    def _respond(prompt: str, call: int) -> str:
        if call == 1:
            return json.dumps(
                {"tool": "search_archive", "args": {"query": "Beykoz 1541 parsel jetgrout önerisi", "per_doc": 2}},
                ensure_ascii=False,
            )
        return "BEYKOZ_1541_6_JETGROUT_HESAP_RAPORU.pdf belgesine göre 80 cm çaplı jetgrout kolonları 12 m derinlikte uygulanmalıdır."

    vm.engine.provider = _ScriptedAssistantProvider(_respond)
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Beykoz 1541 parsel jetgrout hesap raporunda zemin iyileştirme önerisi nedir?",
            allow_web_search=False,
            prefer_cloud=False,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert done["status"] == "completed"
    assert any(c.get("doc_id") == doc_id and c.get("page_number") == 4 for c in done["citations"])
    assert "synthesis_input" in done["coverage"]
    assert done["coverage"]["synthesis_input"]["unique_docs"] >= 1
    assert done["coverage"]["synthesis_input"]["prompt_chars"] > 0


def test_merge_hits_and_find_document_by_name_without_bulk_scan(tmp_path: Path, monkeypatch) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="merge_lookup.db")
    doc_id, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive" / "Beykoz_1459_50",
        file_name="Zemin_Etudu_Raporu.pdf",
        pages=[(7, "Beykoz 1459 ada 50 parsel için radye temel önerilmektedir.")],
        sha_tag="beykoz-1459",
    )

    service = vm.query_vm.assistant_service
    hits = [
        SearchHit(doc_id=doc_id, file_path="archive/Beykoz_1459_50/Zemin_Etudu_Raporu.pdf", file_name="Zemin_Etudu_Raporu.pdf", chunk_id=101, chunk_index=1, score=0.91, search_source="fts5", snippet="Beykoz 1459 ada 50 parsel radye temel.", page_number=7, section_title="Öneri", version_id=1),
        SearchHit(doc_id=doc_id, file_path="archive/Beykoz_1459_50/Zemin_Etudu_Raporu.pdf", file_name="Zemin_Etudu_Raporu.pdf", chunk_id=102, chunk_index=2, score=0.84, search_source="fts5", snippet="Radye kalınlığı 80 cm öngörülmüştür.", page_number=7, section_title="Öneri", version_id=1),
        SearchHit(doc_id=doc_id, file_path="archive/Beykoz_1459_50/Zemin_Etudu_Raporu.pdf", file_name="Zemin_Etudu_Raporu.pdf", chunk_id=103, chunk_index=3, score=0.70, search_source="fts5", snippet="Beykoz 1459 ada 50 parsel radye temel.", page_number=7, section_title="Öneri", version_id=1),
    ]
    merged = service._merge_and_curate_archive_hits(hits, query="Beykoz 1459 radye temel")
    assert len(merged) == 1
    assert merged[0].page_number == 7
    assert "80 cm" in merged[0].snippet

    def _forbid_all_docs():
        raise AssertionError("read_archive_document dosya adı ararken get_all_documents çağırmamalı")

    monkeypatch.setattr(catalog, "get_all_documents", _forbid_all_docs)

    def _respond(prompt: str, call: int) -> str:
        if call == 1:
            return json.dumps({"tool": "read_archive_document", "args": {"file_name": "Zemin_Etudu_Raporu.pdf"}})
        return "Zemin_Etudu_Raporu.pdf (Sayfa 7) belgesinde radye temel önerildiği görülmektedir."

    vm.engine.provider = _ScriptedAssistantProvider(_respond)
    events = list(
        service.stream_run("Zemin_Etudu_Raporu.pdf belgesinde ne öneriliyor?", allow_web_search=False, prefer_cloud=False)
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert done["status"] == "completed"
    assert any(c.get("doc_id") == doc_id for c in done["citations"])


def test_table_search_and_multiword_non_namesake_preserves_coverage(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="tables_and_qualifier.db")
    doc_id, _ = _seed_excel_doc(
        catalog,
        tmp_path / "archive",
        file_name="Adapazari_Hakedis_Metraj.xlsx",
        sheet_name="Metraj",
        rows=[
            [("İş Kalemi", "Temel Kazısı"), ("Birim", "m3"), ("Tutar", "145000")],
            [("İş Kalemi", "Betonarme Temel"), ("Birim", "m3"), ("Tutar", "320000")],
        ],
        sha_tag="adapazari-xls",
    )
    pdf_docs = []
    for i in range(5):
        did, _ = _seed_text_doc(
            catalog,
            tmp_path / "archive",
            file_name=f"Proje_Metraj_{i}.pdf",
            pages=[(1, f"Adapazarı hakediş metraj tablo temel kalemler raporu #{i} toplam metraj 500 m3.")],
            sha_tag=f"adapazari-pdf-{i}",
        )
        pdf_docs.append(did)

    # Global ve doc_id bazlı cells FTS aramaları doğru satırı bulur
    res_global = catalog.search_cells_rows("Adapazarı hakediş metraj temel", limit=10)
    assert res_global["total_matched"] >= 1
    assert any(r["doc_id"] == doc_id for r in res_global["rows"])

    res_doc = catalog.search_cells_rows("Betonarme Temel", limit=10, doc_id=doc_id)
    assert res_doc["total_matched"] >= 1
    assert res_doc["rows"][0]["sheet_name"] == "Metraj"

    # Çok kelimeli sorgu adaş olmayan belgeleri yanlışlıkla elemez
    service = vm.query_vm.assistant_service
    raw_hits = vm.engine.search_hybrid_rrf("Adapazarı hakediş metraj tablo temel kalemler", top_k=24)
    kept, rejected, ambig = service._inspect_archive_hits_for_qualifier(
        raw_hits, query="Adapazarı hakediş metraj tablo temel kalemler"
    )
    assert len(kept) >= 4
    assert rejected == []
    assert ambig == []


def test_final_synthesis_timeout_tries_single_fallback_and_succeeds(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="fallback_ok.db")
    doc_id, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="BEYKOZ_1541_6_JETGROUT.pdf",
        pages=[(3, "Beykoz 1541 parselde jetgrout iyileştirme önerilmiştir.")],
        sha_tag="fb-ok-doc",
    )
    provider = _TimeoutThenFallbackProvider(
        external_models=[{"choice": "api:openai/gpt-5.4", "provider": "openai", "id": "gpt-5.4", "label": "OpenAI GPT-5.4", "ready": True}],
        fallback_response="BEYKOZ_1541_6_JETGROUT.pdf (Sayfa 3) belgesine göre jetgrout zemin iyileştirme önerilmiştir.",
    )
    vm.engine.provider = provider
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Beykoz 1541 parsel jetgrout zemin iyileştirme önerisi nedir?",
            allow_web_search=False,
            prefer_cloud=True,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert len(provider.fallback_calls) == 1
    assert "ARAÇLAR: Bu son sentez adımında yeni araç çağrısı devre dışıdır" in provider.fallback_calls[0][1]
    assert done["status"] == "completed"
    assert done["coverage"]["synthesis_fallback"]["succeeded"] is True
    assert any(c.get("doc_id") == doc_id for c in done["citations"])


def test_final_synthesis_timeout_without_fallback_preserves_sources_as_partial(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="timeout_partial.db")
    d1, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="BEYKOZ_1541_6_RAPOR.pdf",
        pages=[(2, "Beykoz 1541 parsel zemin iyileştirme jetgrout hesabı.")],
        sha_tag="to-doc-1",
    )
    d2, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="BEYKOZ_1541_EK_RAPOR.pdf",
        pages=[(5, "Jetgrout kolon aralığı 1.50 m seçilmiştir.")],
        sha_tag="to-doc-2",
    )
    provider = _TimeoutThenFallbackProvider(external_models=[])
    vm.engine.provider = provider
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Beykoz 1541 parsel jetgrout zemin iyileştirme önerisi nedir?",
            allow_web_search=False,
            prefer_cloud=True,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert len(provider.fallback_calls) == 0
    assert done["status"] == "partial"
    assert done["abstained"] is False
    assert done["coverage"]["verified"] is False
    assert done["coverage"]["sources_preserved_on_timeout"] is True
    assert "Kısmi Yanıt — Doğrulanabilen Arşiv Bulguları" in done["answer_text"]
    cit_ids = {c.get("doc_id") for c in done["citations"]}
    assert {d1, d2}.issubset(cit_ids)

    # Gizli veya mevcut tek yedek de hata verirse yine partial ve kaynaklar korunur (en fazla 1 yedek denemesi)
    shared_fake = _FakeSharedModels(
        [{"id": "qwen3-8b", "name": "Qwen3 8B", "online": True}],
        error="Shared model zaman aşımı",
    )
    vm.engine.shared_models = shared_fake
    provider2 = _TimeoutThenFallbackProvider(external_models=[])
    vm.engine.provider = provider2
    events2 = list(
        vm.query_vm.assistant_service.stream_run(
            "Beykoz 1541 parsel jetgrout zemin iyileştirme önerisi nedir?",
            allow_web_search=False,
            prefer_cloud=True,
        )
    )
    done2 = next(e["payload"] for e in events2 if e["type"] == "done")
    assert len(shared_fake.stream_calls) == 1
    assert done2["status"] == "partial"
    assert {d1, d2}.issubset({c.get("doc_id") for c in done2["citations"]})


def test_step1_timeout_without_evidence_stays_failed_without_fallback(tmp_path: Path) -> None:
    _, vm, _ = _build_temp_app(tmp_path, db_name="step1_fail.db")
    provider = _Step1FailProvider(
        external_models=[{"choice": "api:openai/gpt-5.4", "provider": "openai", "id": "gpt-5.4", "label": "OpenAI GPT-5.4", "ready": True}]
    )
    vm.engine.provider = provider
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Beykoz projesi hakkında bilgi ver",
            allow_web_search=False,
            prefer_cloud=True,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert len(provider.calls) == 1
    assert done["status"] == "failed"
    assert done["coverage"]["execution_plan"]["executed_tools"] == []
    assert "synthesis_fallback" not in done["coverage"]


def test_query_embedding_ttl_cache_avoids_duplicate_remote_calls() -> None:
    calls: list[tuple[str, str]] = []

    class _CachedProbeOllama(OllamaModel):
        def embed_texts(
            self,
            texts: list[str],
            use_remote_if_available: bool = True,
            batch_size: int = 64,
            input_role: str = "document",
            titles: Any = None,
            cancel_check: Any = None,
        ) -> tuple[list[list[float]], str]:
            calls.append((str(input_role), str(texts[0])))
            return [[0.1, 0.2, 0.3] for _ in texts], self.embedding_model

    model = _CachedProbeOllama(embedding_model="embeddinggemma-2:270m")
    v1 = model.embed_text("Beykoz 1541 parsel jetgrout", input_role="query")
    v2 = model.embed_text("Beykoz 1541 parsel jetgrout", input_role="query")
    assert v1 == [0.1, 0.2, 0.3]
    assert v2 == v1
    assert len(calls) == 1

    # Belge/chunk rolü önbelleğe alınmaz
    model.embed_text("Beykoz 1541 parsel jetgrout", input_role="document")
    assert len(calls) == 2


def _attach_real_gemini_provider(vm: Any, tmp_path: Path, name: str) -> Any:
    from models.provider_model import ProviderModel

    real_provider = ProviderModel(
        SecurityPolicy(allow_cloud_for_internal=True),
        gemini_api_key="dummy-key",
        gemini_backend="rest",
        cloud_settings_path=tmp_path / f"{name}_cloud.json",
    )
    vm.engine.provider = real_provider
    return real_provider


def test_gemini_sse_high_demand_error_not_marked_length_truncated(tmp_path: Path, monkeypatch) -> None:
    _, vm, _ = _build_temp_app(tmp_path, db_name="high_demand_trunc.db")
    _attach_real_gemini_provider(vm, tmp_path, "high_demand_trunc")

    class _FakeSSEResp:
        def __init__(self, status_code: int, lines: list[str]) -> None:
            self.status_code = status_code
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def iter_lines(self):
            return iter(self._lines)

        def read(self):
            return b""

    lines = [
        "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "Excel Dosyasının Sayfa Yapısı ve İç"}]}}]}),
        "data: " + json.dumps({"error": {"message": "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later."}}),
    ]
    monkeypatch.setattr("models.provider_model.httpx.stream", lambda *a, **k: _FakeSSEResp(200, lines))

    raw_events = list(vm.engine.provider.stream_gemini_api("test"))
    err_ev = next(e for e in raw_events if e["type"] == "error")
    assert err_ev.get("truncated") is False
    assert err_ev.get("retryable") is True

    events = list(
        vm.query_vm.assistant_service.stream_run(
            "daha ayrintili olsun. sayfa sayfa olsun.",
            allow_archive_search=False,
            allow_web_search=False,
            prefer_cloud=True,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert done["status"] == "partial"
    assert done["coverage"]["truncated"] is True
    assert not any("uzunluk/bağlam" in w.lower() for w in done["warnings"])
    assert any("high demand" in w.lower() for w in done["warnings"])


def test_gemini_sse_pre_token_high_demand_retries_once_and_succeeds(tmp_path: Path, monkeypatch) -> None:
    _, vm, _ = _build_temp_app(tmp_path, db_name="high_demand_retry.db")
    _attach_real_gemini_provider(vm, tmp_path, "high_demand_retry")
    calls = {"n": 0}

    class _FakeSSEResp:
        def __init__(self, status_code: int, lines: list[str]) -> None:
            self.status_code = status_code
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def iter_lines(self):
            return iter(self._lines)

        def read(self):
            return b""

    def _fake_stream(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return _FakeSSEResp(200, [
                "data: " + json.dumps({"error": {"message": "This model is currently experiencing high demand. Please try again later."}}),
            ])
        return _FakeSSEResp(200, [
            "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "Başarıyla tamamlandı."}]}, "finishReason": "STOP"}]}),
        ])

    monkeypatch.setattr("models.provider_model.httpx.stream", _fake_stream)

    raw_events = list(vm.engine.provider.stream_gemini_api("test"))
    assert calls["n"] == 2
    assert not any(e["type"] == "error" for e in raw_events)
    assert "".join(e["delta"] for e in raw_events if e["type"] == "token") == "Başarıyla tamamlandı."


def test_gemini_sse_max_tokens_still_marks_length_truncated(tmp_path: Path, monkeypatch) -> None:
    _, vm, _ = _build_temp_app(tmp_path, db_name="max_tokens_trunc.db")
    _attach_real_gemini_provider(vm, tmp_path, "max_tokens_trunc")

    class _FakeSSEResp:
        def __init__(self, status_code: int, lines: list[str]) -> None:
            self.status_code = status_code
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def iter_lines(self):
            return iter(self._lines)

        def read(self):
            return b""

    lines = [
        "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "Kısmi çıktı"}]}, "finishReason": "MAX_TOKENS"}]}),
    ]
    monkeypatch.setattr("models.provider_model.httpx.stream", lambda *a, **k: _FakeSSEResp(200, lines))

    events = list(
        vm.query_vm.assistant_service.stream_run(
            "uzun bir rapor yaz",
            allow_archive_search=False,
            allow_web_search=False,
            prefer_cloud=True,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert done["status"] == "partial"
    assert any("uzunluk/bağlam sınırında kesildi" in w.lower() for w in done["warnings"])


def test_looks_like_truncated_prose_and_stitch_continuation_unit_cases() -> None:
    from services.general_assistant_service import GeneralAssistantService

    # Kısa/tam cümleler yanlış pozitif vermemeli
    assert GeneralAssistantService._looks_like_truncated_prose("Kısmi özet yanıtı.") is False
    assert GeneralAssistantService._looks_like_truncated_prose("315 kPa.") is False
    assert (
        GeneralAssistantService._looks_like_truncated_prose(
            "Enes Halim Alkan'ın doğum yeri Bahçelievler ve baba adı Yakup'tur."
        )
        is False
    )

    # Yarım kesilen cümle/ek/kod bloğu/tablo yakalanmalı
    assert (
        GeneralAssistantService._looks_like_truncated_prose(
            "Kurum arşivinde bulunan SGK işe giriş bildirgesine dayanarak Enes Halim Alkan'"
        )
        is True
    )
    assert (
        GeneralAssistantService._looks_like_truncated_prose(
            "Aşağıdaki Python betiği ile özet hazırlanmıştır:\n```python\nprint(123)"
        )
        is True
    )
    assert (
        GeneralAssistantService._looks_like_truncated_prose(
            "Kurum arşivindeki belgelere göre Enes Halim Alkan ile"
        )
        is True
    )
    assert (
        GeneralAssistantService._looks_like_truncated_prose(
            "| Ad | Değer |\n| --- | --- |\n| Enes Alkan | 1997"
        )
        is True
    )

    # Kesme işareti sonrası ek ekleme (boşluk bırakmadan)
    stitched_apostrophe = GeneralAssistantService._stitch_continuation(
        "Kayıtlara dayanarak Enes Halim Alkan'",
        "'ın doğum yeri Bahçelievler'dir.",
    )
    assert stitched_apostrophe == "Kayıtlara dayanarak Enes Halim Alkan'ın doğum yeri Bahçelievler'dir."

    # Kesme işaretli yarım kelimenin model tarafından baştan yazılması
    stitched_overlap = GeneralAssistantService._stitch_continuation(
        "Kayıtlara dayanarak Enes Halim Alkan'",
        "Alkan'ın baba adı Yakup'tur.",
    )
    assert stitched_overlap == "Kayıtlara dayanarak Enes Halim Alkan'ın baba adı Yakup'tur."

    # Aynı parçanın tekrarı çoğaltma yapmaz
    assert (
        GeneralAssistantService._stitch_continuation("Birim Bedel 100 TL", "Birim Bedel 100 TL")
        == "Birim Bedel 100 TL"
    )

    # Tam yeniden yazım desteği
    rewritten = GeneralAssistantService._stitch_continuation(
        "Kurum arşivinde bulunan SGK sigortalı bildirge kayıtlarına göre Enes Halim Alkan'",
        "Kurum arşivinde bulunan SGK sigortalı bildirge kayıtlarına göre Enes Halim Alkan'ın doğum yeri Bahçelievler'dir.",
    )
    assert rewritten == "Kurum arşivinde bulunan SGK sigortalı bildirge kayıtlarına göre Enes Halim Alkan'ın doğum yeri Bahçelievler'dir."


def test_mid_word_apostrophe_cutoff_with_error_auto_continues_to_completed(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="auto_cont_err.db")
    doc_id, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="Enes_Halim_Alkan_IGB.pdf",
        pages=[
            (
                1,
                "SGK Sigortalı İşe Giriş Bildirgesi — Adı Soyadı: Enes Halim Alkan, Doğum Tarihi: 29.07.1997, "
                "Doğum Yeri: Bahçelievler, Baba Adı: Yakup, Ana Adı: Güler Ay.",
            )
        ],
        sha_tag="enes-igb-cont-1",
    )

    class _CutoffThenContinueProvider(_DummyProvider):
        def __init__(self) -> None:
            self.calls: list[str] = []

        def stream_ollama_api(self, prompt: str, **kwargs: Any):
            self.calls.append(prompt)
            if "ASİSTAN YARIM KALAN YANIT" in prompt:
                yield {"type": "token", "delta": "'ın doğum yeri Bahçelievler, baba adı Yakup ve ana adı Güler Ay'dır."}
                return
            if "ARAÇ SONUCU" not in prompt:
                yield {
                    "type": "token",
                    "delta": json.dumps(
                        {"tool": "read_archive_document", "args": {"doc_id": doc_id}},
                        ensure_ascii=False,
                    ),
                }
                return
            yield {
                "type": "token",
                "delta": (
                    f"Kurum arşivinde bulunan Enes_Halim_Alkan_IGB.pdf (doc_id={doc_id}) "
                    "kaydına dayanarak Enes Halim Alkan'"
                ),
            }
            yield {
                "type": "error",
                "truncated": True,
                "retryable": True,
                "message": "Model yanıtı uzunluk sınırında kesildi.",
            }

        stream_gemini_api = stream_ollama_api

    vm.engine.provider = _CutoffThenContinueProvider()
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Enes Alkan bilgilerini listele, ailesini söyle.",
            allow_web_search=False,
            prefer_cloud=False,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert any(e.get("type") == "status" and e.get("stage") == "auto_continue" for e in events)
    assert done["status"] == "completed"
    assert done["coverage"]["truncated"] is False
    assert done["coverage"]["verified"] is True
    assert "Enes Halim Alkan'ın doğum yeri Bahçelievler" in done["answer_text"]
    assert "Yakup" in done["answer_text"] and "Güler Ay" in done["answer_text"]
    assert not any("uzunluk/bağlam" in w.lower() for w in done["warnings"])


def test_silent_mid_word_cutoff_without_error_auto_continues_to_completed(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="auto_cont_silent.db")
    doc_id, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="Enes_Halim_Alkan_IGB.pdf",
        pages=[
            (
                1,
                "Adı Soyadı: Enes Halim Alkan | Doğum Tarihi: 29.07.1997 | Doğum Yeri: Bahçelievler | Baba Adı: Yakup",
            )
        ],
        sha_tag="enes-igb-silent-1",
    )

    class _SilentCutoffProvider(_DummyProvider):
        def stream_ollama_api(self, prompt: str, **kwargs: Any):
            if "ASİSTAN YARIM KALAN YANIT" in prompt:
                yield {"type": "token", "delta": "Alkan'ın doğum tarihi 29.07.1997, baba adı ise Yakup'tur."}
                return
            if "ARAÇ SONUCU" not in prompt:
                yield {
                    "type": "token",
                    "delta": json.dumps({"tool": "read_archive_document", "args": {"doc_id": doc_id}}),
                }
                return
            # Hata eventi olmadan tam kelime+kesme işareti sonunda akış kapanıyor
            yield {
                "type": "token",
                "delta": f"Kurum arşivindeki Enes_Halim_Alkan_IGB.pdf belgesine dayanarak Enes Halim Alkan'",
            }

        stream_gemini_api = stream_ollama_api

    vm.engine.provider = _SilentCutoffProvider()
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Enes Alkan bilgilerini listele.",
            allow_web_search=False,
            prefer_cloud=False,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert any(e.get("type") == "status" and e.get("stage") == "auto_continue" for e in events)
    assert done["status"] == "completed"
    assert "Enes Halim Alkan'ın doğum tarihi 29.07.1997" in done["answer_text"]
    assert "AlkanAlkan" not in done["answer_text"]
    assert done["warnings"] == []


def test_retryable_empty_error_auto_retries_within_step_and_completes(tmp_path: Path) -> None:
    _, vm, _ = _build_temp_app(tmp_path, db_name="auto_retry_step.db")

    class _TransientThenOkProvider(_DummyProvider):
        def __init__(self) -> None:
            self.n = 0

        def stream_ollama_api(self, prompt: str, **kwargs: Any):
            self.n += 1
            if self.n == 1:
                yield {"type": "error", "truncated": False, "retryable": True, "message": "Geçici 503 ağ kesintisi"}
                return
            yield {"type": "token", "delta": "Merhaba, isteğiniz için yardımcı olabilirim."}

        stream_gemini_api = stream_ollama_api

    provider = _TransientThenOkProvider()
    vm.engine.provider = provider
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Merhaba",
            allow_web_search=False,
            allow_archive_search=False,
            prefer_cloud=False,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert provider.n == 2
    assert any(e.get("type") == "status" and e.get("stage") == "auto_retry" for e in events)
    assert done["status"] == "completed"
    assert done["answer_text"] == "Merhaba, isteğiniz için yardımcı olabilirim."
    assert done["warnings"] == []


def test_max_steps_final_synthesis_auto_continues_on_truncation(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="max_steps_cont.db")
    doc_id, _ = _seed_text_doc(
        catalog,
        tmp_path / "archive",
        file_name="Beykoz_Sonuc.pdf",
        pages=[(1, "Beykoz 1541 parsel için 80 cm çaplı jetgrout kolonları önerilmiştir.")],
        sha_tag="beykoz-max-step-cont",
    )

    class _MaxStepTruncProvider(_DummyProvider):
        def stream_ollama_api(self, prompt: str, **kwargs: Any):
            if "ASİSTAN YARIM KALAN YANIT" in prompt:
                yield {"type": "token", "delta": "80 cm çaplı jetgrout kolonları önerilmiştir."}
                return
            if "ARAÇ SONUCU" not in prompt:
                yield {
                    "type": "token",
                    "delta": json.dumps({"tool": "read_archive_document", "args": {"doc_id": doc_id}}),
                }
                return
            yield {
                "type": "token",
                "delta": "Beykoz_Sonuc.pdf belgesine göre 1541 parsel için",
            }
            yield {"type": "error", "truncated": True, "retryable": True, "message": "Uzunluk sınırı"}

        stream_gemini_api = stream_ollama_api

    vm.engine.provider = _MaxStepTruncProvider()
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Beykoz 1541 parsel önerisi nedir?",
            allow_web_search=False,
            prefer_cloud=False,
            max_steps=1,
        )
    )
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert done["status"] == "completed"
    assert "80 cm çaplı jetgrout kolonları önerilmiştir." in done["answer_text"]
    assert done["coverage"]["truncated"] is False


