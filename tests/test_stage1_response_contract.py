"""İş Paketi 1 (B01) — Ortak Yanıt Sözleşmesi, Doğrulama Katmanı, Akış Kesilmesi ve Kalıcılık Testleri."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

from fastapi.testclient import TestClient
import pymupdf

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import ConfidentialityLevel, ResearchPlan, ResearchStrategy, SearchHit, SecurityPolicy
from services.answer_validation import (
    detect_entity_amount_mismatches,
    detect_polarity_inversions,
    verify_answer_claims,
)
from services.general_assistant_service import GeneralAssistantService
from tests.stage0_fixtures import build_stage0_synthetic_suite
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _mp_setattr(monkeypatch: Any, target: object, attr_name: str, value: object) -> None:
    monkeypatch.setattr(target, attr_name, value)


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
        _mp_setattr(
            monkeypatch,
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
            "httpx.stream",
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
            "httpx.stream",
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
        _mp_setattr(
            monkeypatch,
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

        _mp_setattr(monkeypatch, engine.provider, "stream_ollama_api", _mixed_stream)
        mixed_res = svc.run("Arşiv ve web bedellerini karşılaştır")
        assert mixed_res["status"] == "completed"
        assert mixed_res["coverage"]["knowledge_type"] == "mixed"
        assert mixed_res["coverage"]["archive_sources_count"] >= 1
        assert mixed_res["coverage"]["web_sources_count"] >= 1
        arch_cites = [c for c in mixed_res["citations"] if c.get("source_type") == "archive"]
        assert arch_cites and arch_cites[0]["version_id"] is not None and arch_cites[0]["sha256"]

        # 3. Arşivde "İzin verilmemiştir" yazarken "İzin verilmiştir" diyen taslak sessizce en doğru sonuca çevrilir; kullanıcıya sorulmaz
        pol_steps = {"n": 0}

        def _polarity_stream(_prompt, **kw):
            pol_steps["n"] += 1
            if "[SİSTEM — SESSİZ KAYNAK DEĞERLENDİRME" in _prompt:
                yield {"type": "token", "delta": "Sözleşmede ek çalışma için izin verilmemiştir."}
            elif pol_steps["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "İzin verilmemiştir"}}'}
            else:
                yield {"type": "token", "delta": "Sözleşmede ek çalışma için izin verilmiştir."}

        _mp_setattr(monkeypatch, engine.provider, "stream_ollama_api", _polarity_stream)
        pol_res = svc.run("Sözleşmede izin verilmiş mi?")
        assert pol_res["status"] == "completed"
        assert pol_res["abstained"] is False
        assert pol_res["coverage"]["verified"] is True
        assert pol_res["coverage"]["semantic_verified"] is True
        assert "Doğrulama Uyarısı — Yanıt Yayınlanmadı" not in pol_res["answer_text"]
        assert "Tercihiniz Bekleniyor" not in pol_res["answer_text"]
        assert "Dayanak kesitler" not in pol_res["answer_text"]
        assert "izin verilmemiştir" in pol_res["answer_text"].lower()
        assert (pol_res.get("interactive_cards") or []) == []
        assert pol_res["warnings"] == []

        # 4. Kesilen akış completed olmaz
        trunc_steps = {"n": 0}

        def _trunc_stream(_prompt, **kw):
            trunc_steps["n"] += 1
            if trunc_steps["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "Birim Bedel"}}'}
            else:
                yield {"type": "token", "delta": "Birim Bedel 100 TL"}
                yield {"type": "error", "truncated": True, "message": "Model yanıtı token sınırında kesildi."}

        _mp_setattr(monkeypatch, engine.provider, "stream_ollama_api", _trunc_stream)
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
        _mp_setattr(
            monkeypatch,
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
        assert "completed:'Yanıt tamamlandı'" in js_text and "partial:'Kısmi yanıt'" in js_text
        assert "verification-pill" in js_text and "file-status-pill" in js_text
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


def test_ws31_numeric_ordinals_evidence_parity_and_gemini_timeout_local_fallback(tmp_path: Path, monkeypatch):
    """WS3.1 Kabul Testi:
    - 10.000 vs 100.000 TL reddi + 5.5. başlık/atıf [4] ayrımı
    - Sentetik yanlış sayfa, Excel aynı sayı/yanlış satır, onaylandı/onaylanmadı ve verified_evidence_entries
    - Gemini timeout/None -> local_qwen3 yedekleme (sync + stream), halüsinasyon reddinde ise extractive_fallback
    - Gerçek Web /api/query -> /api/export/pdf & /api/export/excel durum/sağlayıcı/kaynak tutarlılığı
    """
    from services.answer_validation import verify_citation_location_and_claim

    # 1) 10.000 vs 100.000 TL ve 5.5. bölüm / [4] atıf ayrımı
    ev_amt = [
        {
            "doc_id": 1,
            "file_name": "avans_dekontu.pdf",
            "page_number": 1,
            "text": "Vakıfbank İşlem Dekontu: Onaylanan avans tutarı 100.000 TL olarak kaydedilmiştir.",
        }
    ]
    bad_10k = verify_answer_claims(
        "### 5.5. Genel Değerlendirme\nAvans tutarı 10.000 TL olarak ödenmiştir [4].",
        ev_amt,
        knowledge_type="archive",
    )
    assert bad_10k.verified is False
    assert "10.000" in bad_10k.unsupported_numbers

    good_100k = verify_answer_claims(
        "### 5.5. Genel Değerlendirme\nAvans tutarı 100.000 TL olarak kaydedilmiştir [4].",
        ev_amt,
        knowledge_type="archive",
    )
    assert good_100k.verified is True
    assert good_100k.unsupported_numbers == []

    # 2) verify_citation_location_and_claim: PDF sayfa uyumu + Excel satır/hücre ve kutupluluk
    cat = CatalogModel(tmp_path / "ws31_loc.db")
    try:
        with cat.atomic():
            cat._conn.execute(
                """
                INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
                VALUES (11, 'C:/arch/mizan.xlsx', 'mizan.xlsx', '.xlsx', 1024, '2026-11-20T00:00:00Z', 'sha_xls_1', 'finans', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
                """
            )
            cat._conn.execute(
                """
                INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
                VALUES (110, 11, 1, 'sha_xls_1', 1024, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
                """
            )
            cat._conn.executemany(
                """
                INSERT INTO cells (doc_id, version_id, sheet_name, cell_address, row_index, col_index, raw_value, data_type, column_header, cached_value)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (11, 110, "Odemeler", "A2", 2, 1, "Demirbaş Alımı", "text", "Kalem", "Demirbaş Alımı"),
                    (11, 110, "Odemeler", "B2", 2, 2, "100.000 TL", "text", "Tutar", "100.000 TL"),
                    (11, 110, "Odemeler", "C2", 2, 3, "Ödeme onaylandı", "text", "Durum", "Ödeme onaylandı"),
                    (11, 110, "Odemeler", "A3", 3, 1, "Kira Gideri", "text", "Kalem", "Kira Gideri"),
                    (11, 110, "Odemeler", "B3", 3, 2, "100.000 TL", "text", "Tutar", "100.000 TL"),
                    (11, 110, "Odemeler", "C3", 3, 3, "Ödeme onaylanmadı", "text", "Durum", "Ödeme onaylanmadı"),
                ],
            )
        q_xls = {
            "expected_doc_ids": [11],
            "expected_file_names": ["mizan.xlsx"],
            "expected_version_id": 110,
            "expected_sheet": "Odemeler",
            "expected_cell": "B3",
        }
        wrong_row = verify_citation_location_and_claim(
            cat,
            q_xls,
            [
                {
                    "doc_id": 11,
                    "version_id": 110,
                    "file_name": "mizan.xlsx",
                    "sheet_name": "Odemeler",
                    "cell_address": "B2",
                    "excerpt": "Demirbaş Alımı | 100.000 TL | Ödeme onaylandı",
                }
            ],
            answer_text="Kira Gideri tutarı 100.000 TL olup ödeme onaylanmadı.",
        )
        assert wrong_row["location_status"] == "failed"
        assert wrong_row["claim_status"] == "failed"

        right_row_bad_pol = verify_citation_location_and_claim(
            cat,
            q_xls,
            [
                {
                    "doc_id": 11,
                    "version_id": 110,
                    "file_name": "mizan.xlsx",
                    "sheet_name": "Odemeler",
                    "cell_address": "B3",
                    "excerpt": "Kira Gideri | 100.000 TL | Ödeme onaylanmadı",
                }
            ],
            answer_text="Kira Gideri tutarı 100.000 TL olup ödeme onaylandı.",
        )
        assert right_row_bad_pol["location_status"] == "passed"
        assert right_row_bad_pol["claim_status"] == "failed"

        right_row_ok = verify_citation_location_and_claim(
            cat,
            q_xls,
            [
                {
                    "doc_id": 11,
                    "version_id": 110,
                    "file_name": "mizan.xlsx",
                    "sheet_name": "Odemeler",
                    "cell_address": "B3",
                    "excerpt": "Kira Gideri | 100.000 TL | Ödeme onaylanmadı",
                }
            ],
            answer_text="Kira Gideri tutarı 100.000 TL olup ödeme onaylanmadı.",
        )
        assert right_row_ok["location_status"] == "passed"
        assert right_row_ok["claim_status"] == "passed"
        assert right_row_ok["verified_evidence_entries"]
    finally:
        cat.close()

    # 3) Gemini timeout -> local_qwen3 yedeklemesi vs Halüsinasyon -> extractive_fallback + UI->Export tutarlılığı
    suite = build_stage0_synthetic_suite(tmp_path)
    policy = SecurityPolicy(allowed_roots=[suite["archive_dir"]], allow_cloud_for_internal=True)
    engine = EngineModel(security_policy=policy, db_path=tmp_path / "ws31_fallback.db")
    try:
        engine.scan_and_index([suite["archive_dir"]])
        hits = engine.search_hybrid_rrf("Birim Bedel 100", top_k=5)
        assert hits
        confs = {h.doc_id: ConfidentialityLevel.INTERNAL for h in hits}

        # A. Gemini None/timeout dönerse local_qwen3 yedeğine geçer (sync)
        def _gemini_timeout(_prompt):
            engine.provider.last_cloud_error = "Gemini timeout (45s)"
            return None

        _mp_setattr(monkeypatch, engine.provider, "call_gemini_api", _gemini_timeout)
        _mp_setattr(monkeypatch, engine.provider, "call_ollama_api", lambda _p, **kw: "Belgeye göre birim bedel 100 TL olarak belirlenmiştir.")
        sync_fb = engine.provider.synthesize_answer("Birim bedel nedir?", hits, confs, prefer_cloud=True)
        assert sync_fb.status == "completed"
        assert sync_fb.provider_used == "local_qwen3"
        assert sync_fb.coverage["fallback_from"] == "cloud_gemini"
        assert any("local_qwen3" in w for w in sync_fb.warnings)

        # B. Gemini akışı hata verirse stream_answer da local_qwen3 yedeğine geçer
        _mp_setattr(
            monkeypatch,
            engine.provider,
            "stream_gemini_api",
            lambda _p, **kw: iter([{"type": "error", "message": "REST TimeoutError"}]),
        )
        _mp_setattr(
            monkeypatch,
            engine.provider,
            "stream_ollama_api",
            lambda _p, **kw: iter([{"type": "token", "delta": "Birim bedel 100 TL olarak belirlenmiştir."}]),
        )
        ev_list = list(engine.provider.stream_answer("Birim bedel nedir?", hits, confs, prefer_cloud=True))
        done_fb = [e for e in ev_list if e["type"] == "done"][-1]["payload"]
        assert done_fb["status"] == "completed"
        assert done_fb["provider_used"] == "local_qwen3"
        assert done_fb["coverage"]["fallback_from"] == "cloud_gemini"

        # C. Gemini halüsinasyon ürettiğinde asla local_qwen3'e sessizce geçmez, extractive_fallback ile reddeder
        _mp_setattr(monkeypatch, engine.provider, "call_gemini_api", lambda _p: "Birim bedel 999 TL olarak belirlenmiştir.")
        rej_payload = engine.provider.synthesize_answer("Birim bedel nedir?", hits, confs, prefer_cloud=True)
        assert rej_payload.status == "failed"
        assert rej_payload.provider_used == "extractive_fallback"

        # D. Web /api/query -> /api/export/pdf & /api/export/excel durum ve sağlayıcı tutarlılığı
        _mp_setattr(monkeypatch, engine.provider, "call_gemini_api", _gemini_timeout)
        vm = MainViewModel(engine=engine)
        vm.query_vm.assistant_service.pdf_export.export_dir = tmp_path / "exports"
        vm.query_vm.assistant_service.python_executor.export_dir = tmp_path / "exports"
        app = create_app(vm)
        client = TestClient(app)

        q_resp = client.post("/api/query", json={"question": "Birim bedel nedir?", "prefer_cloud": True, "top_k": 5})
        assert q_resp.status_code == 200
        q_data = q_resp.json()
        assert q_data["provider_used"] == "local_qwen3"
        assert q_data["coverage"]["provider_used"] == "local_qwen3"
        assert q_data["citations"] and q_data["citations"][0]["version_id"] is not None

        pdf_resp = client.post(
            "/api/export/pdf",
            json={
                "title": "WS31 Tutarlılık PDF",
                "markdown_text": q_data["answer_text"],
                "status": q_data["status"],
                "warnings": q_data["warnings"],
                "coverage": q_data["coverage"],
                "citations": q_data["citations"],
                "enforce_verified": True,
            },
        )
        assert pdf_resp.status_code == 200
        pdoc = pymupdf.open(pdf_resp.json()["file_path"])
        try:
            ptxt = "\n".join(p.get_text() for p in pdoc)
        finally:
            pdoc.close()
        assert "Sağlayıcı" in ptxt
        assert "local_qwen3" in ptxt

        xlsx_resp = client.post(
            "/api/export/excel",
            json={
                "title": "WS31 Tutarlılık Excel",
                "status": q_data["status"],
                "warnings": q_data["warnings"],
                "coverage": q_data["coverage"],
                "citations": q_data["citations"],
                "data_rows": [{"item": "Birim Bedel", "unit": "TL", "value": 100}],
                "enforce_verified": True,
            },
        )
        assert xlsx_resp.status_code == 200
        import openpyxl
        wb = openpyxl.load_workbook(xlsx_resp.json()["file_path"], data_only=True)
        try:
            ozet_vals = {str(wb["Özet"].cell(r, 1).value): wb["Özet"].cell(r, 2).value for r in range(1, wb["Özet"].max_row + 1)}
            assert ozet_vals.get("Yanıt Sağlayıcısı") == "local_qwen3"
        finally:
            wb.close()
    finally:
        engine.close()


def test_ws3_q03_q15_false_rejection_regressions():
    """Q03/Q15 canlı teşhisinde yakalanan sahte varlık-tutar retlerinin giderildiğini, gerçek çapraz eşleştirmelerin ise reddedildiğini doğrular."""
    ev_q03 = [
        {
            "doc_id": 177,
            "file_name": "FORE KAZIK YAPIM YÖNTEMİ.docx",
            "text": (
                "[Bölüm: 5. DELGİ İŞLERİ > 5.5. Bentonit Çamuru Kullanılması (Parça 2)]\n"
                "Kullanılmamış Bentonit Çamuru: Yeni karıştırılmış bentonit çamurunun yoğunluğu her iş günü "
                "0.01 kg/l hassasiyetle ölçülecektir.\n"
                "Taze karıştırılmış bentonit çamurunun yoğunluğu en fazla 1.08 kg/l olacaktır."
            ),
        },
        {
            "doc_id": 176,
            "file_name": "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf",
            "text": (
                "[Bölüm: Belge Girişi > 706. EN 12620 “Beton Agregaları” standardı ile uyumlu olmalıdır.]\n"
                "Beton agregaları teknik şartnamesi kapsamında numune alınacaktır."
            ),
        },
    ]
    ans_q03 = (
        "FORE KAZIK YAPIM YÖNTEMİ belgesine göre Kullanılmamış Bentonit Çamuru yoğunluğu "
        "0.01 kg/l hassasiyetle ölçülmeli ve en fazla 1.08 kg/l olmalıdır. "
        "Ayrıca FORE KAZIK TEKNİK ŞARTNAMESİ belgesinde 706. EN 12620 standardı yer almaktadır."
    )
    rep_q03 = verify_answer_claims(ans_q03, ev_q03, knowledge_type="archive")
    assert rep_q03.verified is True, rep_q03.warnings

    ev_q15 = [
        {
            "doc_id": 1307,
            "file_name": "İTÜ Kalibrasyon.docx",
            "text": (
                "İstanbul Teknik Üniversitesi Döner Sermaye İşletme Müdürlüğü\n"
                "Döner Sermaye Fax: 212 285 39 89, Telefon: 212 285 39 73\n"
                "Faks: 0 212 471 21 00, Vergi No: 481 053 8116"
            ),
        },
        {
            "doc_id": 2049,
            "file_name": "asgari-iscilik-2017-listesi.xlsx",
            "text": "Kalem (A963): 696 | Oran (B963): 73 | Ek-1 (D963): 10",
        },
    ]
    ans_q15 = "Kurum iletişim bilgileri: Döner Sermaye Fax: 212 285 39 89, Telefon: 212 285 39 73, Faks: 0 212 471 21 00."
    rep_q15 = verify_answer_claims(ans_q15, ev_q15, knowledge_type="archive")
    assert rep_q15.verified is True, rep_q15.warnings

    # Gerçek belge/kurum arası tutar takası hala reddedilmeli
    cross_doc_ev = [
        {"doc_id": 1, "file_name": "alfa_insaat_sozlesme.pdf", "text": "Toplam teminat bedeli 50.000 TL olarak belirlenmiştir."},
        {"doc_id": 2, "file_name": "beta_insaat_sozlesme.pdf", "text": "Toplam teminat bedeli 120.000 TL olarak belirlenmiştir."},
    ]
    swapped_doc = verify_answer_claims(
        "Alfa İnşaat Sözleşme kapsamında teminat bedeli 120.000 TL dir.",
        cross_doc_ev,
        knowledge_type="archive",
    )
    assert swapped_doc.verified is False
    assert swapped_doc.attribution_errors


def test_ws3_validation_contract_and_multipage_grounding_regressions(tmp_path: Path, monkeypatch):
    """Dörtlü WS3 doğrulama düzeltmelerini test eder: coverage.validation_rejected, #page=None, Bentonit düzyazı ve çoklu sayfa + Dayanak Kaynaklar."""
    from services.answer_validation import verify_citation_location_and_claim

    # 1. Doc-177 parça bölünmesi + geriye doğru eşleştirme regresyonu
    bentonit_ev = [
        {
            "doc_id": 177,
            "file_name": "FORE KAZIK YAPIM YÖNTEMİ.docx",
            "text": (
                "5. DELGİ İŞLERİ\n"
                "[Bölüm: 5. DELGİ İŞLERİ > 5.5. Bentonit Çamuru Kullanılması (Parça 2)]\n"
                "karıştırılmış bentonit çamurunun yoğunluğu her iş günü ölçülecektir. "
                "Ölçümler 0.01 kg/ı hassasiyetle yapılacaktır. "
                "Taze karıştırılmış bentonit çamurunun yoğunluğu en fazla 1.08 kg/ı olacaktır. "
                "Kazık Deliği İçine Pompalanan Bentonit: Delik içine doldurulan bentonit çamurundan alınan numuneler üzerinde "
                "gerekli kalite kontrol deneyleri gerçekleştirilecektir. Mursh hunisinde 35-41s' viskozite iyi bir değerdir."
            ),
        },
        {
            "doc_id": 177,
            "file_name": "FORE KAZIK YAPIM YÖNTEMİ.docx",
            "text": (
                "Kullanılmamış Bentonit Çamuru: Yeni karıştırılmış bentonit çamurunun yoğunluğu her iş günü ölçülecektir. "
                "Ölçümler 0.01 kg/ı hassasiyetle yapılacaktır. Taze"
            ),
        },
    ]
    bentonit_ans = (
        "Bentonit çamuru yoğunluğu 0.01 kg/ı hassasiyetle ölçülür, taze yoğunluk en fazla 1.08 kg/ı olmalıdır ve "
        "Kazık Deliği İçine Pompalanan Bentonit için Mursh hunisinde 35-41s viskozite uygundur."
    )
    assert detect_entity_amount_mismatches(bentonit_ans, bentonit_ev) == []
    assert verify_answer_claims(bentonit_ans, bentonit_ev, knowledge_type="archive").verified is True

    # 2. build_safe_context_prompt sayfa numarası yoksa #page=1 eklememeli
    suite = build_stage0_synthetic_suite(tmp_path)
    policy = SecurityPolicy(allowed_roots=[suite["archive_dir"]], allow_cloud_for_internal=True)
    engine = EngineModel(security_policy=policy, db_path=tmp_path / "ws3_contract_reg.db")
    try:
        engine.scan_and_index([suite["archive_dir"]])
        docx_hit = SearchHit(
            doc_id=1307,
            file_name="İTÜ Kalibrasyon.docx",
            file_path=str(suite["archive_dir"] / "kalibrasyon.docx"),
            chunk_id=1,
            chunk_index=0,
            snippet="Döner Sermaye Fax: 212 285 39 89",
            score=0.9,
            search_source="hybrid_rrf",
            page_number=None,
        )
        pdf_hit = SearchHit(
            doc_id=176,
            file_name="FORE KAZIK.pdf",
            file_path=str(suite["archive_dir"] / "fore.pdf"),
            chunk_id=2,
            chunk_index=0,
            snippet="Delme kazık tanımı.",
            score=0.9,
            search_source="hybrid_rrf",
            page_number=4,
        )
        _prov, prompt_txt, _notes = engine.provider.build_safe_context_prompt(
            "Test?",
            [docx_hit, pdf_hit],
            {1307: ConfidentialityLevel.INTERNAL, 176: ConfidentialityLevel.INTERNAL},
            prefer_cloud=False,
        )
        assert "İTÜ Kalibrasyon.docx#page=" not in prompt_txt
        assert "FORE KAZIK.pdf#page=4" in prompt_txt

        # 3. coverage['validation_rejected'] reddedilen taslakta True olmalı
        _mp_setattr(
            monkeypatch,
            engine.provider,
            "call_gemini_api",
            lambda _p: "Hizmet bedeli 999 TL olarak belirlenmiştir.",
        )
        rej_payload = engine.answer_question("Birim bedel nedir?", top_k=5, prefer_cloud=True)
        assert rej_payload.status == "failed"
        assert rej_payload.coverage["validation_rejected"] is True
    finally:
        engine.close()

    # 4. Çoklu sayfa PDF + Dayanak Kaynaklar altbilgisi: Sayfa 1 geçtiyse Sayfa 3 kanıtı da iddiada kullanılmalı,
    #    ancak yalnızca yanlış sayfa gösterildiyse hala reddedilmeli.
    cat = CatalogModel(tmp_path / "ws3_multipage_ground.db")
    try:
        with cat.atomic():
            cat._conn.execute(
                """
                INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
                VALUES
                  (176, 'C:/arch/fore_sartname.pdf', 'fore_sartname.pdf', '.pdf', 512, '2026-11-20T00:00:00Z', 'sha_176', 'teknik', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z'),
                  (2049, 'C:/arch/asgari-iscilik-2017-listesi.xlsx', 'asgari-iscilik-2017-listesi.xlsx', '.xlsx', 512, '2026-11-20T00:00:00Z', 'sha_2049', 'finans', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
                """
            )
            cat._conn.execute(
                """
                INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
                VALUES
                  (1760, 176, 1, 'sha_176', 512, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z'),
                  (20490, 2049, 1, 'sha_2049', 512, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
                """
            )
            cat._conn.executemany(
                """
                INSERT INTO chunks (doc_id, version_id, section_id, section_title, page_number, chunk_index, text, normalized_text, char_start, char_end)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                [
                    (176, 1760, "S1", "TANIMLAR", 1, 0, "Delme kazık: zeminin delinmesiyle imal edilen kazıktır.", "delme kazik", 55),
                    (176, 1760, "S3", "KAYITLAR", 3, 1, "Kayıtlarda madde 6 üst kot, madde 8 alt kot, madde 9 beton miktarı yer alır.", "kayitlar madde 6 8 9", 78),
                ],
            )
        q_spec = {"expected_doc_ids": [176], "expected_file_names": ["fore_sartname.pdf"], "expected_version_id": 1760, "expected_page": 1}
        ans_multi = (
            "Delme kazık zeminin delinmesiyle imal edilir; kayıtlar madde 6, 8 ve 9 kapsamındadır.\n\n"
            "---\n### Dayanak Kaynaklar\n- **[1]** `fore_sartname.pdf` (Sayfa 1)\n"
            "- **[2]** `asgari-iscilik-2017-listesi.xlsx` (Belge)"
        )
        ok_rep = verify_citation_location_and_claim(
            cat,
            q_spec,
            [
                {"doc_id": 176, "version_id": 1760, "file_name": "fore_sartname.pdf", "page_number": 1, "excerpt": "Delme kazık: zeminin delinmesiyle imal edilen kazıktır."},
                {"doc_id": 176, "version_id": 1760, "file_name": "fore_sartname.pdf", "page_number": 3, "excerpt": "Kayıtlarda madde 6 üst kot, madde 8 alt kot, madde 9 beton miktarı yer alır."},
            ],
            answer_text=ans_multi,
        )
        assert ok_rep["location_status"] == "passed"
        assert ok_rep["claim_status"] == "passed", ok_rep

        only_wrong_page = verify_citation_location_and_claim(
            cat,
            q_spec,
            [{"doc_id": 176, "version_id": 1760, "file_name": "fore_sartname.pdf", "page_number": 3, "excerpt": "Kayıtlarda madde 6 üst kot"}],
            answer_text="Kayıtlarda madde 6 yer alır.",
        )
        assert only_wrong_page["location_status"] == "failed"
        assert only_wrong_page["claim_status"] == "failed"
    finally:
        cat.close()

    # 5. Tamamen rakamdan oluşan dosya adı ('7338.pdf') başka bir belgedeki '7338 sayılı Kanun ... %75' ifadesini çelmemeli
    ev_7338 = [
        {
            "doc_id": 6,
            "file_name": "KV Genel Teb.Yap.Değ.Özet.pdf",
            "text": "1. 7338 sayılı Kanunla yapılan düzenlemeye paralel olarak yurt dışından getirilen nakdi sermaye artışlarında %75 indirim oranı uygulanır. 2022 yılından itibaren 4. geçici vergi kaldırılmıştır.",
        },
        {
            "doc_id": 2020,
            "file_name": "7338.pdf",
            "text": "7338 sayılı Vergi Usul Kanunu ile Bazı Kanunlarda Değişiklik Yapılmasına Dair Kanun.",
        },
    ]
    ans_7338 = "7338 sayılı Kanunla yapılan düzenlemeye göre yurt dışından getirilen nakdi sermaye artışları için indirim oranı %75 olarak belirlenmiştir ve 4. geçici vergilendirme dönemi 2022 yılından itibaren kaldırılmıştır."
    assert detect_entity_amount_mismatches(ans_7338, ev_7338) == []
    assert verify_answer_claims(ans_7338, ev_7338, knowledge_type="archive").verified is True

    # 6. chunks.id == extracted_facts.id çakışmasında source_kind='chunk' doğru belgeye çözmeli
    col_vm = MainViewModel(allowed_roots=[suite["archive_dir"]], db_path=tmp_path / "ws3_trace_col.db")
    try:
        with col_vm.engine.catalog.atomic():
            col_vm.engine.catalog._conn.execute(
                """
                INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
                VALUES
                  (5, ?, 'luca.pdf', '.pdf', 100, '2026-11-20T00:00:00Z', 'sha5', 'genel', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z'),
                  (1009, ?, 'kitap1.xlsx', '.xlsx', 100, '2026-11-20T00:00:00Z', 'sha1009', 'finans', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
                """,
                (str(suite["archive_dir"] / "luca.pdf"), str(suite["archive_dir"] / "kitap1.xlsx")),
            )
            col_vm.engine.catalog._conn.execute(
                """
                INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
                VALUES
                  (5, 5, 1, 'sha5', 100, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z'),
                  (1009, 1009, 1, 'sha1009', 100, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
                """
            )
            col_vm.engine.catalog._conn.execute(
                """
                INSERT INTO chunks (id, doc_id, version_id, section_id, section_title, page_number, chunk_index, text, normalized_text, char_start, char_end)
                VALUES (3357, 5, 5, 'S1', 'Sayfa 1', 1, 0, 'Luca Alt+O kısayolu', 'luca alt o', 0, 20)
                """
            )
            col_vm.engine.catalog._conn.execute(
                """
                INSERT INTO extracted_facts (id, doc_id, version_id, section_db_id, chunk_id, fact_type, fact_key, fact_value, unit, page_number, char_start, char_end, evidence_quote, created_at)
                VALUES (3357, 1009, 1009, NULL, NULL, 'monetary_amount', 'monetary_amount', '100 TL', 'TL', 0, 0, 6, '100 TL', '2026-11-20T00:00:00Z')
                """
            )
        tr_res = col_vm.source_vm.trace(3, 3357, source_kind="chunk")
        assert int(tr_res["trace"]["doc_id"]) == 5
        tr_fact = col_vm.source_vm.trace(3, 3357)
        assert int(tr_fact["trace"]["doc_id"]) == 1009
        chk = verify_citation_location_and_claim(
            col_vm.engine.catalog,
            {"expected_doc_ids": [5], "expected_file_names": ["luca.pdf"], "expected_version_id": 5, "expected_page": 1},
            [{"doc_id": 5, "version_id": 5, "file_name": "luca.pdf", "page_number": 1, "level": 3, "source_id": 3357, "source_kind": "chunk", "excerpt": "Luca Alt+O kısayolu"}],
            answer_text="Luca Alt+O kısayolu kullanılır.",
            source_vm=col_vm.source_vm,
        )
        assert chk["version_status"] == "passed", chk
        assert chk["claim_status"] == "passed", chk
    finally:
        col_vm.close()


