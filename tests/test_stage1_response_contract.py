"""İş Paketi 1 (B01) — Ortak Yanıt Sözleşmesi, Doğrulama Katmanı, Akış Kesilmesi ve Kalıcılık Testleri."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import httpx
import pymupdf

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.provider_model import ProviderModel
from models.schemas import ConfidentialityLevel, ResearchPlan, ResearchStrategy, SearchHit, SecurityPolicy
from services.answer_validation import (
    detect_entity_amount_mismatches,
    detect_polarity_inversions,
    verify_answer_claims,
)
from services.general_assistant_service import GeneralAssistantService
from services.pdf_export_service import PdfExportService
from tests.stage0_fixtures import build_stage0_synthetic_suite
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _FakeHttpxStreamResp:
    def __init__(self, lines: list[str], status_code: int = 200) -> None:
        self._lines = lines
        self.status_code = status_code

    def __enter__(self) -> "_FakeHttpxStreamResp":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def iter_lines(self):
        for ln in self._lines:
            yield ln


def test_b01_validation_rejects_ungrounded_swap_and_polarity_and_accepts_calc():
    evidence = [
        {
            "doc_id": 1,
            "file_name": "personel_odemeleri.md",
            "text": (
                "Ödeme Listesi:\n"
                "Kişi Alpha: 5000 TL.\n"
                "Kişi Beta: 1000 TL.\n"
                "Ek Not: İzin verilmemiştir."
            ),
        }
    ]

    # 1. Kaynak 100/5000/1000 iken 999 TL reddedilir
    bad_num = verify_answer_claims("Toplam ödeme 999 TL olarak belirlendi.", evidence, knowledge_type="archive")
    assert bad_num.verified is False
    assert bad_num.numeric_verified is False
    assert "999" in bad_num.unsupported_numbers

    # 2. Doğru hesaplama kaydı varsa 5000 + 1000 = 6000 kabul edilir
    calcs = [
        {
            "operation": "SUM",
            "expression": "5000 + 1000",
            "operands": ["5000", "1000"],
            "result": "6000",
            "verified": True,
        }
    ]
    good_calc = verify_answer_claims(
        "Kişi Alpha ve Kişi Beta toplam tutarı 6000 TL olarak hesaplanmıştır.",
        evidence,
        calculations=calcs,
        knowledge_type="archive",
    )
    assert good_calc.verified is True
    assert good_calc.numeric_verified is True
    assert good_calc.semantic_verified is True

    # 3. Kaynaktaki tutarın yanlış kişiye bağlanması (swap) yakalanır
    swapped = verify_answer_claims(
        "Kişi Alpha: 1000 TL, Kişi Beta: 5000 TL ödeme almıştır.",
        evidence,
        knowledge_type="archive",
    )
    assert swapped.verified is False
    assert swapped.semantic_verified is False
    assert swapped.attribution_errors

    # 4. Koşul/kutupluluk tersine çevrilmesi yakalanır ("İzin verilmemiştir" -> "İzin verilmiştir")
    inverted = verify_answer_claims(
        "Kişi Alpha için ek izin verilmiştir.",
        evidence,
        knowledge_type="archive",
    )
    assert inverted.verified is False
    assert inverted.semantic_verified is False
    assert inverted.polarity_errors

    # 5. Aynı cümlede iki farklı kişinin kendi gerçek kimlik numaralarının anılması yanlış pozitif üretmemeli
    multi_ev = [
        {
            "doc_id": 2,
            "file_name": "kimlikler.txt",
            "text": "Halit Ersoy T.C. Kimlik Numarası: 11537478422\nAli Yoldaş T.C. Kimlik Numarası: 22446688002",
        }
    ]
    multi_ans = "Halit Ersoy T.C. Kimlik Numarası 11537478422, Ali Yoldaş T.C. Kimlik Numarası 22446688002 olarak kayıtlıdır."
    assert detect_entity_amount_mismatches(multi_ans, multi_ev) == []
    assert detect_polarity_inversions("İzin verilmemiştir.", "İzin verilmemiştir.") == []


def test_b01_provider_stream_truncation_and_answer_contract(tmp_path: Path, monkeypatch):
    suite = build_stage0_synthetic_suite(tmp_path)
    policy = SecurityPolicy(allowed_roots=[suite["archive_dir"]], allow_cloud_for_internal=True)
    engine = EngineModel(security_policy=policy, db_path=tmp_path / "stage1_provider.db")
    try:
        engine.scan_and_index([suite["archive_dir"]])
        hits = engine.search_hybrid_rrf("Birim Bedel 100", top_k=5)
        assert hits

        # A. Genel bilgi modunda verify_answer_claims reddetmez
        gen_report = verify_answer_claims("Türkiye'nin başkenti Ankara'dır.", [], knowledge_type="general")
        assert gen_report.verified is True

        # B. Kaynak 100 TL iken 999 TL üreten model yanıtı ProviderModel.synthesize_answer tarafından reddedilir
        monkeypatch.setattr(
            engine.provider,
            "call_gemini_api",
            lambda _p: "Hizmet bedeli 999 TL olarak belirlenmiştir.",
        )
        bad_payload = engine.answer_question("Birim bedel nedir?", top_k=5, prefer_cloud=True)
        assert bad_payload.status == "failed"
        assert bad_payload.provider_used == "extractive_fallback"
        assert bad_payload.warnings
        assert bad_payload.coverage["verified"] is False
        assert bad_payload.citations
        assert bad_payload.citations[0]["version_id"] is not None
        assert bad_payload.citations[0]["sha256"]

        # C. Ollama akışında done_reason="length" kesilmesi asla completed dönemez
        ollama_lines = [
            json.dumps({"response": "Birim Bedel: 100 TL", "done": False}),
            json.dumps({"response": "", "done": True, "done_reason": "length"}),
        ]
        monkeypatch.setattr(
            httpx,
            "stream",
            lambda *a, **k: _FakeHttpxStreamResp(ollama_lines),
        )
        stream_events = list(
            engine.provider.stream_answer(
                question="Birim bedel nedir?",
                hits=hits,
                doc_confidentialities={h.doc_id: ConfidentialityLevel.INTERNAL for h in hits},
                prefer_cloud=False,
            )
        )
        done_ev = [e for e in stream_events if e["type"] == "done"][-1]["payload"]
        assert done_ev["status"] == "partial"
        assert done_ev["status"] != "completed"
        assert done_ev["coverage"]["truncated"] is True
        assert any("token" in w.lower() or "kesil" in w.lower() for w in done_ev["warnings"])

        # D. Gemini SSE akışında finishReason=MAX_TOKENS yakalanır
        gemini_lines = [
            "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "Birim Bedel 100 TL"}]}}]}),
            "data: " + json.dumps({"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]}),
        ]
        monkeypatch.setattr(
            httpx,
            "stream",
            lambda *a, **k: _FakeHttpxStreamResp(gemini_lines),
        )
        gem_events = list(engine.provider.stream_gemini_api("test", api_key="dummy-key"))
        assert any(e["type"] == "error" and e.get("truncated") is True for e in gem_events)

        # E. Kanıt olmayan arşiv sorusu abstained=True ve partial döner
        empty_payload = engine.provider.synthesize_answer("Olmayan belge XZQ-999?", [], {})
        assert empty_payload.abstained is True
        assert empty_payload.status == "partial"
        assert empty_payload.coverage["missing_evidence"] is True
    finally:
        engine.close()


def test_b01_general_assistant_contract_mixed_polarity_and_truncation(tmp_path: Path, monkeypatch):
    suite = build_stage0_synthetic_suite(tmp_path)
    policy = SecurityPolicy(allowed_roots=[suite["archive_dir"]], allow_cloud_for_internal=True)
    engine = EngineModel(security_policy=policy, db_path=tmp_path / "stage1_assistant.db")
    try:
        engine.scan_and_index([suite["archive_dir"]])
        svc = GeneralAssistantService(engine=engine)
        svc.web_search.search_and_extract = lambda queries, **kw: [
            {"title": "Resmi Tarife", "url": "https://example.org/tarife", "excerpt": "Standart tarife bedeli 250 TL."}
        ]

        # 1. Genel bilgi yanıtı kaynak olmadan da completed kalır
        monkeypatch.setattr(
            engine.provider,
            "stream_ollama_api",
            lambda _p, **kw: iter([{"type": "token", "delta": "Merhaba, size nasıl yardımcı olabilirim?"}]),
        )
        gen_res = svc.run("Merhaba nasılsın?", allow_web_search=False, allow_archive_search=False)
        assert gen_res["status"] == "completed"
        assert gen_res["abstained"] is False
        assert gen_res["coverage"]["knowledge_type"] == "general"

        # 2. Arşiv + web karışık akış doğru etiketlenir ve zenginleştirilmiş citation döner
        steps = {"n": 0}

        def _mixed_stream(_prompt, **kw):
            steps["n"] += 1
            if steps["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "Birim Bedel"}}'}
            elif steps["n"] == 2:
                yield {"type": "token", "delta": '{"tool": "web_search", "args": {"query": "tarife"}}'}
            else:
                yield {"type": "token", "delta": "Arşiv birim bedeli 100 TL [1], web tarife bedeli 250 TL [2]."}

        monkeypatch.setattr(engine.provider, "stream_ollama_api", _mixed_stream)
        mixed_res = svc.run("Arşiv ve web bedellerini karşılaştır")
        assert mixed_res["status"] == "completed"
        assert mixed_res["coverage"]["knowledge_type"] == "mixed"
        assert mixed_res["coverage"]["archive_sources_count"] >= 1
        assert mixed_res["coverage"]["web_sources_count"] >= 1
        arch_cites = [c for c in mixed_res["citations"] if c.get("source_type") == "archive"]
        assert arch_cites and arch_cites[0]["version_id"] is not None and arch_cites[0]["sha256"]

        # 3. Arşivde "İzin verilmemiştir" yazarken "İzin verilmiştir" diyen taslak reddedilir
        pol_steps = {"n": 0}

        def _polarity_stream(_prompt, **kw):
            pol_steps["n"] += 1
            if pol_steps["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "İzin verilmemiştir"}}'}
            else:
                yield {"type": "token", "delta": "Sözleşmede ek çalışma için izin verilmiştir."}

        monkeypatch.setattr(engine.provider, "stream_ollama_api", _polarity_stream)
        pol_res = svc.run("Sözleşmede izin verilmiş mi?")
        assert pol_res["status"] == "failed"
        assert pol_res["abstained"] is True
        assert pol_res["coverage"]["semantic_verified"] is False
        assert any("kutupluluk" in w.lower() or "izin" in w.lower() for w in pol_res["warnings"])

        # 4. Kesilen akış completed olmaz
        trunc_steps = {"n": 0}

        def _trunc_stream(_prompt, **kw):
            trunc_steps["n"] += 1
            if trunc_steps["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "Birim Bedel"}}'}
            else:
                yield {"type": "token", "delta": "Birim Bedel 100 TL"}
                yield {"type": "error", "truncated": True, "message": "Model yanıtı token sınırında kesildi."}

        monkeypatch.setattr(engine.provider, "stream_ollama_api", _trunc_stream)
        trunc_res = svc.run("Birim bedel nedir?")
        assert trunc_res["status"] == "partial"
        assert trunc_res["coverage"]["truncated"] is True
    finally:
        engine.close()


def test_b01_research_budget_and_chat_persistence_and_pdf_and_ui(tmp_path: Path, monkeypatch):
    suite = build_stage0_synthetic_suite(tmp_path)
    db_path = tmp_path / "stage1_web.db"

    # 1. Eski şemadaki (status/coverage_json eksik) DB'nin otomatik göçünü doğrula
    legacy_conn = sqlite3.connect(db_path)
    legacy_conn.executescript(
        """
        CREATE TABLE chat_sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'assistant',
            model_name TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            mode TEXT,
            meta TEXT,
            provider_used TEXT,
            thinking TEXT,
            citations_json TEXT NOT NULL DEFAULT '[]',
            notes_json TEXT NOT NULL DEFAULT '[]',
            executed_scripts_json TEXT NOT NULL DEFAULT '[]',
            file_exports_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );
        """
    )
    legacy_conn.commit()
    legacy_conn.close()

    policy = SecurityPolicy(allowed_roots=[suite["archive_dir"]], allow_cloud_for_internal=True)
    engine = EngineModel(security_policy=policy, db_path=db_path)
    try:
        cols = {r[1] for r in engine.catalog._conn.execute("PRAGMA table_info(chat_messages)")}
        assert {"status", "coverage_json", "calculations_json", "warnings_json"}.issubset(cols)

        engine.scan_and_index([suite["archive_dir"]])

        # ResearchService bütçe yetersizliği failed dönmeli
        plan = ResearchPlan(query="Formüllü maliyet özeti", strategy=ResearchStrategy.DOCUMENT_SUMMARY, max_steps=1)
        budget_res = engine.research_service.execute_research(plan)
        assert budget_res.status == "failed"
        assert budget_res.is_budget_exceeded is True

        vm = MainViewModel(engine=engine)
        app = create_app(vm)
        client = TestClient(app)

        # Sohbet oturumu üzerinden kesilmiş akış çalıştır, DB'de ve PDF export'ta aynı durumu gör
        monkeypatch.setattr(
            engine.provider,
            "stream_ollama_api",
            lambda _p, **kw: iter([
                {"type": "token", "delta": "Kısmi özet yanıtı."},
                {"type": "error", "truncated": True, "message": "Token sınırı doldu."},
            ]),
        )
        sess_res = client.post("/api/chats", json={"title": "B01 Test", "mode": "assistant"})
        assert sess_res.status_code == 200
        sid = sess_res.json()["id"]

        stream_resp = client.post(
            "/api/assistant/stream",
            json={"question": "Kısmi özet ver", "session_id": sid, "allow_web_search": False, "allow_archive_search": False},
        )
        assert stream_resp.status_code == 200
        events = [json.loads(line) for line in stream_resp.text.splitlines() if line.strip()]
        done_payload = [e for e in events if e["type"] == "done"][-1]["payload"]
        assert done_payload["status"] == "partial"

        loaded = client.get(f"/api/chats/{sid}").json()
        asst_msg = [m for m in loaded["messages"] if m["role"] == "assistant"][-1]
        assert asst_msg["status"] == "partial"
        assert asst_msg["coverage"]["truncated"] is True
        assert any("Token sınırı" in w for w in asst_msg["warnings"])

        # PDF çıktısı da status ve uyarıları görünür olarak basmalı
        pdf_resp = client.post(
            "/api/export/pdf",
            json={
                "title": "B01 Uyarı Raporu",
                "markdown_text": asst_msg["content"],
                "save_to_desktop": False,
                "status": asst_msg["status"],
                "warnings": asst_msg["warnings"],
                "coverage": asst_msg["coverage"],
                "calculations": [{"operation": "SUM", "expression": "100+200", "result": "300"}],
            },
        )
        assert pdf_resp.status_code == 200
        pdf_data = pdf_resp.json()
        assert pdf_data["status"] == "partial"
        pdf_doc = pymupdf.open(pdf_data["file_path"])
        try:
            pdf_text = "\n".join(page.get_text() for page in pdf_doc)
        finally:
            pdf_doc.close()
        assert "Kısmi / Eksik Kanıt" in pdf_text
        assert "Token sınırı" in pdf_text
        assert "300" in pdf_text

        # UI taslak etiketi ve durum rozetleri mevcut olmalı
        js_text = Path("views/static/dashboard.js").read_text(encoding="utf-8")
        css_text = Path("views/static/dashboard.css").read_text(encoding="utf-8")
        assert "Taslak yanıt üretiliyor (henüz doğrulanmadı)" in js_text
        assert "status-${statusMap[normStatus]?normStatus:'partial'}" in js_text
        assert "completed:'Doğrulandı'" in js_text and "partial:'Kısmi / Eksik'" in js_text and "failed:'Başarısız / Hata'" in js_text
        assert ".draft-badge" in css_text and ".warning-banner" in css_text
        assert ".status-completed" in css_text and ".status-partial" in css_text and ".status-failed" in css_text

        # Sistem istemlerinde gerçek kişi adları veya T.C. kimlikleri yer almamalı
        pm_text = Path("models/provider_model.py").read_text(encoding="utf-8")
        ga_text = Path("services/general_assistant_service.py").read_text(encoding="utf-8")
        for sensitive in ("Halit Ersoy", "Ali Yoldaş", "11537478422", "48286100830"):
            assert sensitive not in pm_text
            assert sensitive not in ga_text
    finally:
        engine.close()
