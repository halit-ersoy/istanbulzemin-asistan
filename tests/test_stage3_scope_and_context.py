from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import openpyxl
from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.provider_model import AnswerPayload
from models.schemas import (
    ResearchPlan,
    ResearchStrategy,
    SecurityPolicy,
)
from services.conversation_context_service import ConversationContextService
from services.general_assistant_service import GeneralAssistantService
from services.response_contract import enrich_citations
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _make_long_contract_text() -> str:
    head = (
        "# İSTANBULZEMİN TEKNİK SÖZLEŞME\n\n"
        "## Madde 1: Taraflar ve Konu\n"
        "Bu sözleşme proje kapsamında zemin etüdü ve fore kazık imalatını düzenler. "
        "Başlangıç teminat bedeli 250.000 TL olarak belirlenmiştir.\n\n"
    )
    filler_blocks: list[str] = []
    for idx in range(2, 29):
        filler_blocks.append(
            f"## Madde {idx}: Standart Uygulama Hükmü {idx}\n"
            + (
                f"Yüklenici şantiye günlüklerini düzenli tutar, iş güvenliği kurallarına uyar ve "
                f"numune kayıtlarını kontrol mühendisine teslim eder (Bölüm {idx} teknik detay). "
            )
            * 6
            + "\n\n"
        )
    tail = (
        "## Madde 29: Fesih ve Ceza İstisnası\n"
        "Ancak idare onayının 30 gün gecikmesi halinde Yüklenici sözleşmeyi cezasız feshedebilir "
        "ve bu durumda gecikme ceza oranı %0 olarak uygulanır.\n"
    )
    text = head + "".join(filler_blocks) + tail
    assert len(text) > 18000
    assert text.index("Madde 29") > 14000
    return text


def test_b05_long_document_tail_clause_found_by_tools_and_research(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    doc_path = archive / "uzun_sozlesme_b05.md"
    full_text = _make_long_contract_text()
    doc_path.write_text(full_text, encoding="utf-8")

    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=tmp_path / "b05_long.db",
        use_structural_chunking=True,
        build_hierarchical_profiles=False,
    )
    try:
        engine.scan_and_index([archive])
        doc = engine.catalog.get_all_documents()[0]
        doc_id = int(doc["id"])

        canonical_text = engine.catalog.get_document_canonical_text(doc_id)["full_text"]
        canonical_len = len(canonical_text)

        # 1. Sayfalı / imleçli okuma: tam metnin boyutunu ve imleci döndürmeli, kısmiye "Tam belge" dememeli
        p1 = engine.catalog.read_document_range(doc_id=doc_id, offset=0, limit=8000)
        assert p1["found"] is True
        assert p1["total_chars"] == canonical_len
        assert p1["char_start"] == 0
        assert 4000 < p1["char_end"] <= 8000
        assert p1["has_more"] is True
        assert p1["next_cursor"] == f"offset:{p1['char_end']}"
        assert p1["is_complete_document"] is False
        assert "Tam belge" not in p1["coverage_label"]
        assert p1["page_number"] is None

        # İmleçle devam ederek son maddeye (Madde 29) ulaşma
        p2 = engine.catalog.read_document_range(doc_id=doc_id, cursor=p1["next_cursor"], limit=8000)
        assert p2["char_start"] == p1["char_end"]
        assert p2["has_more"] is True
        cur = p2["next_cursor"]
        last_page = p2
        for _ in range(5):
            nxt = engine.catalog.read_document_range(doc_id=doc_id, cursor=cur, limit=8000)
            last_page = nxt
            if not nxt["has_more"]:
                break
            cur = nxt["next_cursor"]
        assert last_page["has_more"] is False
        assert last_page["char_end"] == canonical_len
        assert "Madde 29" in last_page["content"]
        assert "%0" in last_page["content"]

        # 2. Genel Asistan read_archive_document aracı: query ile 14.000 sonrası hükme inebilmeli
        assistant = GeneralAssistantService(engine)
        sources: list[dict] = []
        evidence_entries: list[dict] = []
        tracker: dict = {}

        out_txt, new_srcs, _ = assistant._run_tool(
            "read_archive_document",
            {"doc_id": doc_id, "query": "Madde 29 fesih %0"},
            allow_web_search=False,
            allow_archive_search=True,
            sources=sources,
            seen_source_keys=set(),
            executed_scripts=[],
            created_pdfs=[],
            evidence_entries=evidence_entries,
            calculations=[],
            doc_coverage_tracker=tracker,
        )
        assert "cezasız feshedebilir" in out_txt
        assert "%0" in out_txt
        assert "version_id=" in out_txt
        assert new_srcs and new_srcs[-1]["version_id"] is not None
        assert new_srcs[-1]["sha256"]
        assert new_srcs[-1]["page_number"] is None
        first_vid = new_srcs[-1]["version_id"]
        assert tracker[(doc_id, first_vid)]["is_complete_document"] is False

        # Tam okuma birleştiğinde tracker tüm belgeyi kapsamış olur
        assistant._run_tool(
            "read_archive_document",
            {"doc_id": doc_id, "offset": 0, "limit": 8000},
            allow_web_search=False,
            allow_archive_search=True,
            sources=sources,
            seen_source_keys=set(),
            executed_scripts=[],
            created_pdfs=[],
            evidence_entries=evidence_entries,
            calculations=[],
            doc_coverage_tracker=tracker,
        )
        assert tracker[(doc_id, first_vid)]["covered_ranges"][0][0] == 0

        # 3. ResearchService: SECTION_DEEP_READ 14.000 sonrası maddeyi yakalamalı
        deep_res = engine.plan_and_research("uzun_sozlesme_b05 Madde 29 cezasız fesih oranı nedir?", max_steps=4)
        assert deep_res.sources_cited
        assert deep_res.sources_cited[0]["page_number"] is None
        assert "Madde 29" in deep_res.final_synthesis or "cezasız feshedebilir" in deep_res.final_synthesis

        # 4. ResearchService: DOCUMENT_SUMMARY tam taramada son istisna maddesini korumalı
        sum_res = engine.plan_and_research("uzun_sozlesme_b05 belgesinin tamamını özetle", max_steps=5)
        assert "cezasız feshedebilir" in sum_res.final_synthesis or "Madde 29" in sum_res.final_synthesis
        assert "%0" in sum_res.final_synthesis
        assert sum_res.coverage.get("document_coverage")
        doc_cov = sum_res.coverage["document_coverage"][0]
        assert doc_cov["is_complete_document"] is True
        assert doc_cov["total_chars"] == canonical_len
    finally:
        engine.close()


def test_b05_large_document_batched_summary_budget_and_resume(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    doc_path = archive / "uzun_rapor_b05.md"
    full_text = _make_long_contract_text()
    doc_path.write_text(full_text, encoding="utf-8")

    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=tmp_path / "b05_batch.db",
        use_structural_chunking=True,
        build_hierarchical_profiles=False,
    )
    try:
        engine.scan_and_index([archive])
        doc = engine.catalog.get_all_documents()[0]
        doc_id = int(doc["id"])

        batch_calls: list[list[tuple[int, int]]] = []

        def fake_synth(question, evidence_blocks, strategy_label, doc_confidentialities, **kwargs):
            ranges = [(int(b["char_start"]), int(b["char_end"])) for b in evidence_blocks]
            batch_calls.append(ranges)
            joined = "\n".join(str(b["content"]) for b in evidence_blocks)
            if "cezasız feshedebilir" in joined:
                return f"Son bölüm özeti ({ranges[0][0]}–{ranges[-1][1]}): Madde 29 gereği cezasız feshedebilir (%0).", "local_qwen3", []
            return f"Bölüm aralığı ({ranges[0][0]}–{ranges[-1][1]}) incelendi (teminat 250.000 TL).", "local_qwen3", []

        engine.provider.synthesize_research_blocks = fake_synth

        # Adım bütçesi kısıtlı: planlama(2 adım) + yalnızca 1 yığın (toplam max_steps=3)
        partial_res = engine.plan_and_research("uzun_rapor_b05 belgesinin tamamını özetle", max_steps=3)
        assert partial_res.status == "partial"
        assert partial_res.is_budget_exceeded is True
        resumable = partial_res.coverage.get("resumable_task")
        assert isinstance(resumable, dict)
        assert resumable["doc_id"] == doc_id
        assert resumable["next_cursor"].startswith("offset:")
        assert resumable["covered_until"] < len(full_text)

        # Kaldığı imleçten devam et
        resume_plan = ResearchPlan(
            query="uzun_rapor_b05 belgesinin tamamını özetle",
            strategy=ResearchStrategy.DOCUMENT_SUMMARY,
            target_doc_ids=[doc_id],
            cursor=resumable["next_cursor"],
            max_steps=8,
        )
        resumed = engine.research_service.execute_research(resume_plan)
        assert resumed.status == "completed"
        assert "cezasız feshedebilir" in resumed.final_synthesis
        assert "%0" in resumed.final_synthesis
        canonical_len = len(engine.catalog.get_document_canonical_text(doc_id)["full_text"])
        assert resumed.coverage["document_coverage"][0]["covered_ranges"][0][1] == canonical_len
        assert len(batch_calls) >= 3
    finally:
        engine.close()


def test_b05_snapshot_first_and_chunk_overlap_deduplication(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    doc_path = archive / "overlap_test.md"
    doc_path.write_text("# Başlık\nİlk cümle devam ediyor. İkinci cümle burada biter.", encoding="utf-8")

    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=tmp_path / "b05_overlap.db",
        use_structural_chunking=True,
        build_hierarchical_profiles=False,
    )
    try:
        engine.scan_and_index([archive])
        doc = engine.catalog.get_all_documents()[0]
        doc_id = int(doc["id"])
        ver = engine.catalog.get_active_document_version(doc_id)
        vid = int(ver["id"])

        snap_res = engine.catalog.get_document_canonical_text(doc_id, version_id=vid)
        assert snap_res["has_snapshot"] is True
        assert "İlk cümle devam ediyor." in snap_res["full_text"]

        # Snapshot kaydını kaldır ve örtüşen parçalar yaz -> yineleme temizlenmeli
        engine.catalog._conn.execute("DELETE FROM source_extractions WHERE version_id = ?", (vid,))
        engine.catalog._conn.execute("DELETE FROM chunks WHERE version_id = ?", (vid,))
        engine.catalog._conn.execute(
            "INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end) VALUES (?, ?, 0, ?, ?, 0, 12)",
            (doc_id, vid, "AAAAABBBBBCC", "aaaaabbbbbcc"),
        )
        engine.catalog._conn.execute(
            "INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end) VALUES (?, ?, 1, ?, ?, 5, 17)",
            (doc_id, vid, "BBBBBCCDDDDD", "bbbbbccddddd"),
        )
        engine.catalog._conn.commit()

        fallback_res = engine.catalog.get_document_canonical_text(doc_id, version_id=vid)
        assert fallback_res["has_snapshot"] is False
        assert fallback_res["full_text"] == "AAAAABBBBBCCDDDDD"
    finally:
        engine.close()


def test_b05_historical_citation_version_and_source_viewer(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    target = archive / "fiyat_listesi.md"
    target.write_text("# Teklif Sürüm 1\nBirim bedel 425.000 TL olarak onaylandı.\n", encoding="utf-8")

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "b05_versions.db")
    try:
        vm.engine.scan_and_index([archive])
        doc = vm.engine.catalog.get_all_documents()[0]
        doc_id = int(doc["id"])
        v1 = vm.engine.catalog.get_active_document_version(doc_id)
        v1_id = int(v1["id"])
        v1_sha = str(v1["sha256"])

        cited_v1 = enrich_citations(
            [{"doc_id": doc_id, "file_name": "fiyat_listesi.md", "version_id": v1_id}],
            catalog=vm.engine.catalog,
        )
        assert cited_v1[0]["version_id"] == v1_id
        assert cited_v1[0]["sha256"] == v1_sha

        # Belgeyi v2 olarak güncelle ve yeniden indeksle
        target.write_text("# Teklif Sürüm 2\nGüncel bedel 990.000 TL oldu.\n", encoding="utf-8")
        vm.engine.scan_and_index([archive])
        v2 = vm.engine.catalog.get_active_document_version(doc_id)
        v2_id = int(v2["id"])
        assert v2_id != v1_id

        # Eski sürüm atfı v1 SHA ve v1 metnini korumalı (v2'ye kaymamalı!)
        cited_v1_after = enrich_citations(cited_v1, catalog=vm.engine.catalog)
        assert cited_v1_after[0]["version_id"] == v1_id
        assert cited_v1_after[0]["sha256"] == v1_sha

        # Snapshot silinmiş olsa bile parçalardan v1 tam metni açılabilmeli
        vm.engine.catalog._conn.execute("DELETE FROM source_extractions WHERE version_id = ?", (v1_id,))
        vm.engine.catalog._conn.commit()

        client = TestClient(create_app(vm))
        resp_v1 = client.get(f"/api/archive/documents/{doc_id}/versions/{v1_id}/source")
        assert resp_v1.status_code == 200
        body_v1 = resp_v1.json()
        assert body_v1["version"]["id"] == v1_id
        assert body_v1["source_kind"] == "reconstructed_from_chunks"
        assert "425.000 TL" in body_v1["extraction"]["full_text"]
        assert "990.000 TL" not in body_v1["extraction"]["full_text"]
    finally:
        vm.close()


def test_b07_followup_consistency_across_all_modes(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()

    (archive / "sozlesme_alfa.md").write_text(
        "# Alfa Projesi Sözleşmesi\nYıl: 2024. Toplam sözleşme tutarı 150.000 TL dir.\n",
        encoding="utf-8",
    )
    (archive / "rapor_beta.md").write_text(
        "# Beta Zemin Raporu\nYıl: 2024. Etüt hizmet bedeli 320.000 TL dir.\n",
        encoding="utf-8",
    )

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bordro"
    ws.append(["Ad_Soyad", "Gorev", "Donem", "Maas"])
    ws.append(["Ali Yilmaz", "Muhendis", "2024-03", 100000])
    ws.append(["Veli Demir", "Tekniker", "2024-03", 50000])
    wb.save(archive / "bordro_2024.xlsx")
    wb.close()

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "b07_modes.db")
    try:
        vm.engine.scan_and_index([archive])
        docs = {d["file_name"]: int(d["id"]) for d in vm.engine.catalog.get_all_documents()}
        alfa_id = docs["sozlesme_alfa.md"]
        beta_id = docs["rapor_beta.md"]

        # 1. ask() modu: "diğer belge" ve "aynı yıl" çözümlemesi
        s_ask = vm.query_vm.create_chat_session(mode="local")["id"]
        vm.engine.catalog.append_chat_message(
            session_id=s_ask,
            role="user",
            content="sozlesme_alfa.md 2024 yılı tutarı nedir?",
            mode="local",
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_ask,
            role="assistant",
            content="150.000 TL",
            mode="local",
            citations=[{"doc_id": alfa_id, "file_name": "sozlesme_alfa.md"}],
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_ask,
            role="user",
            content="rapor_beta.md hakkında bilgi ver",
            mode="local",
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_ask,
            role="assistant",
            content="320.000 TL",
            mode="local",
            citations=[{"doc_id": beta_id, "file_name": "rapor_beta.md"}],
        )

        captured_ask_prompts: list[str] = []

        def fake_ask_synth(**kwargs):
            captured_ask_prompts.append(kwargs["question"])
            hits = kwargs["hits"]
            return AnswerPayload(
                question=kwargs["question"],
                answer_text="sozlesme_alfa.md 2024 tutarı 150.000 TL dir.",
                provider_used="local_qwen3",
                abstained=False,
                citations=[{"doc_id": h.doc_id, "file_name": h.file_name, "file_path": h.file_path} for h in hits],
                security_notes=[],
            )

        vm.engine.provider.synthesize_answer = fake_ask_synth
        res_other = vm.query_vm.ask("diğer belge aynı yıl tutarı nedir?", prefer_cloud=False, session_id=s_ask)
        assert res_other["coverage"]["context_used"]["target_doc_ids"] == [alfa_id]
        assert res_other["coverage"]["context_used"]["active_filters"]["year"] == "2024"
        assert res_other["citations"][0]["doc_id"] == alfa_id
        assert "sozlesme_alfa.md" in captured_ask_prompts[0]
        assert "2024" in captured_ask_prompts[0]

        # 2. research() modu: bordro takip ("sadece mühendisler") -> kesin 100.000 TL
        s_res = vm.query_vm.create_chat_session(mode="research")["id"]
        r1 = vm.query_vm.research("bordro_2024.xlsx içinde 2024 toplam maaş nedir?", prefer_cloud=False, session_id=s_res)
        assert "150.000" in r1["final_synthesis"]
        r2 = vm.query_vm.research("sadece mühendisler", prefer_cloud=False, session_id=s_res)
        assert r2["status"] == "completed"
        assert "100.000" in r2["final_synthesis"]
        assert "150.000" not in r2["final_synthesis"]
        assert r2["coverage"]["context_used"]["applied"] is True
        assert "muhendis" in r2["coverage"]["context_used"]["active_filters"]["role"]

        # 3. ask_assistant() modu: özdeş geçmişten aynı "diğer belge aynı yıl" bağlamını taşır
        s_asst = vm.query_vm.create_chat_session(mode="assistant")["id"]
        vm.engine.catalog.append_chat_message(
            session_id=s_asst,
            role="user",
            content="sozlesme_alfa.md 2024 yılı tutarı nedir?",
            mode="assistant",
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_asst,
            role="assistant",
            content="150.000 TL",
            mode="assistant",
            citations=[{"doc_id": alfa_id, "file_name": "sozlesme_alfa.md"}],
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_asst,
            role="user",
            content="rapor_beta.md hakkında bilgi ver",
            mode="assistant",
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_asst,
            role="assistant",
            content="320.000 TL",
            mode="assistant",
            citations=[{"doc_id": beta_id, "file_name": "rapor_beta.md"}],
        )

        captured_assistant_prompts: list[str] = []

        def fake_assistant_stream_ollama(prompt: str, **kwargs):
            captured_assistant_prompts.append(prompt)
            if len(captured_assistant_prompts) == 1:
                tool_json = json.dumps({"tool": "read_archive_document", "args": {"doc_id": alfa_id}})
                yield {"type": "token", "delta": tool_json}
            else:
                yield {"type": "token", "delta": "sozlesme_alfa.md 2024 tutarı arşiv belgesinde 150.000 TL olarak geçmektedir."}

        vm.engine.provider.stream_ollama_api = fake_assistant_stream_ollama
        a_res = vm.query_vm.ask_assistant(
            "diğer belge aynı yıl tutarı nedir?",
            prefer_cloud=False,
            allow_web_search=False,
            session_id=s_asst,
        )
        assert "sozlesme_alfa.md" in captured_assistant_prompts[0]
        assert "2024" in captured_assistant_prompts[0]
        assert a_res["coverage"]["context_used"]["target_doc_ids"] == [alfa_id]
        assert a_res["coverage"]["context_used"]["active_filters"]["year"] == "2024"
        assert a_res["citations"][0]["doc_id"] == alfa_id
    finally:
        vm.close()


def test_b07_user_override_clarification_untrusted_prose_and_isolation(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()

    (archive / "belge_bir.md").write_text("PRO-101 2024 yılı tutarı 150.000 TL dir.", encoding="utf-8")
    (archive / "belge_iki.md").write_text("PRO-102 2024 yılı tutarı 250.000 TL dir.", encoding="utf-8")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bordro"
    ws.append(["Ad_Soyad", "Gorev", "Tarih", "Maas"])
    ws.append(["Ali", "Muhendis", "2024-05", 100000])
    ws.append(["Veli", "Muhendis", "2025-05", 140000])
    wb.save(archive / "yillik_bordro.xlsx")
    wb.close()

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "b07_rules.db")
    try:
        vm.engine.scan_and_index([archive])
        docs = {d["file_name"]: int(d["id"]) for d in vm.engine.catalog.get_all_documents()}
        b1_id = docs["belge_bir.md"]

        # A. Yeni yıl filtresi eski yılı ezmez (2024 -> 2025)
        s_override = vm.query_vm.create_chat_session(mode="research")["id"]
        r1 = vm.query_vm.research("yillik_bordro.xlsx 2024 toplam maaş nedir?", session_id=s_override)
        assert "100.000" in r1["final_synthesis"]
        r2 = vm.query_vm.research("2025 yılı için?", session_id=s_override)
        assert "140.000" in r2["final_synthesis"]
        assert r2["coverage"]["context_used"]["active_filters"]["year"] == "2025"
        assert r2["coverage"]["context_used"]["overridden_filters"]["year"] == {"from": "2024", "to": "2025"}

        # B. Önceki asistan metnindeki uydurma sayısal değer özgün kanıt olarak kullanılmaz
        s_untrusted = vm.query_vm.create_chat_session(mode="assistant")["id"]
        vm.engine.catalog.append_chat_message(
            session_id=s_untrusted,
            role="user",
            content="belge_bir.md tutarı nedir?",
            mode="assistant",
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_untrusted,
            role="assistant",
            content="Uydurma tutar 999.999 TL olabilir.",
            mode="assistant",
            citations=[{"doc_id": b1_id, "file_name": "belge_bir.md"}],
        )
        ctx_svc = ConversationContextService(vm.engine.catalog)
        prep = ctx_svc.prepare(session_id=s_untrusted, current_query="bu belge tutarını doğrula")
        assert prep.target_doc_ids == [b1_id]
        assistant_hist = [h for h in prep.sanitized_history if h["role"] == "assistant"]
        assert assistant_hist
        assert "999.999" not in assistant_hist[0]["content"]
        assert "kanıt değildir" in assistant_hist[0]["content"].lower()

        # C. Belirsiz referans ("diğer belge" önceki 2 belge yokken) -> tahmin yerine kısa netleştirme
        s_ambig = vm.query_vm.create_chat_session(mode="local")["id"]
        vm.engine.catalog.append_chat_message(
            session_id=s_ambig,
            role="user",
            content="belge_bir.md nedir?",
            mode="local",
        )
        vm.engine.catalog.append_chat_message(
            session_id=s_ambig,
            role="assistant",
            content="PRO-101 belgesi.",
            mode="local",
            citations=[{"doc_id": b1_id, "file_name": "belge_bir.md"}],
        )
        clar_ask = vm.query_vm.ask("diğer belge tutarı nedir?", prefer_cloud=False, session_id=s_ambig)
        assert clar_ask["status"] == "needs_clarification"
        assert clar_ask["abstained"] is True

        clar_res = vm.query_vm.research("diğer belge tutarı nedir?", prefer_cloud=False, session_id=s_ambig)
        assert clar_res["status"] == "needs_clarification"

        from tests._mock_model_helpers import install_offline_mock_provider

        install_offline_mock_provider(vm)
        clar_asst = vm.query_vm.ask_assistant("diğer belge tutarı nedir?", prefer_cloud=False, session_id=s_ambig)
        assert clar_asst["status"] == "needs_clarification"
        assert clar_asst["abstained"] is True

        # D. Sohbetler arası izolasyon: Session A bilgisi Session B'ye sızmaz
        s_a = vm.query_vm.create_chat_session(mode="local")["id"]
        vm.engine.catalog.append_chat_message(
            session_id=s_a,
            role="user",
            content="belge_bir.md 2024 yılı tutarı nedir?",
            mode="local",
        )
        s_b = vm.query_vm.create_chat_session(mode="local")["id"]
        leak_res = vm.query_vm.ask("bu belge aynı yıl tutarı nedir?", prefer_cloud=False, session_id=s_b)
        assert leak_res["status"] == "needs_clarification"
        assert leak_res["abstained"] is True
    finally:
        vm.close()


def test_b07_concurrent_same_session_message_ordering(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "siparis.md").write_text("Sözleşme bedeli 85.000 TL olarak kaydedilmiştir.", encoding="utf-8")

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "b07_concurrency.db")
    try:
        vm.engine.scan_and_index([archive])
        sid = vm.query_vm.create_chat_session(mode="local")["id"]

        def slow_synth(**kwargs):
            q = kwargs["question"]
            time.sleep(0.08)
            return AnswerPayload(
                question=q,
                answer_text=f"Yanıt -> {q}",
                provider_used="local_qwen3",
                abstained=False,
                citations=[],
                security_notes=[],
            )

        vm.engine.provider.synthesize_answer = slow_synth

        errors: list[Exception] = []

        def run_turn(q: str) -> None:
            try:
                vm.query_vm.ask(q, prefer_cloud=False, session_id=sid)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=run_turn, args=("Soru Bir",))
        t2 = threading.Thread(target=run_turn, args=("Soru İki",))
        t1.start()
        time.sleep(0.01)
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        assert not errors
        sess = vm.query_vm.get_chat_session(sid)
        assert sess is not None
        msgs = sess["messages"]
        assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
        # Her kullanıcı sorusunun hemen ardından kendi asistan yanıtı gelmeli (araya karışmamalı)
        assert msgs[1]["content"] == f"Yanıt -> {msgs[0]['content']}"
        assert msgs[3]["content"] == f"Yanıt -> {msgs[2]['content']}"
        assert {msgs[0]["content"], msgs[2]["content"]} == {"Soru Bir", "Soru İki"}
    finally:
        vm.close()


def test_b07_natural_question_not_hijacked_by_shared_filename_words(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf.txt").write_text("placeholder", encoding="utf-8")
    (archive / "Gelir İdaresi Sözleşmesi Araç Satış Düzeni - 2015-08-04.md").write_text(
        "Vergi özelgesi metni.", encoding="utf-8"
    )
    (archive / "Görev Tanımı.md").write_text("Personel görev tanımı metni.", encoding="utf-8")
    (archive / "FORE KAZIK TEKNİK ŞARTNAMESİ.md").write_text(
        "Delme kazık tanımı ve tutulması zorunlu kayıtlar (kazık numarası, üst/alt kot, çap) bu belgededir.",
        encoding="utf-8",
    )

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "b07_no_hijack.db")
    try:
        vm.engine.scan_and_index([archive])
        svc = ConversationContextService(vm.engine.catalog)
        q_nat = (
            "Sondaj veya kazı ile açılan kazık yuvasının betonla doldurulmasıyla yapılan delme kazık tanımı "
            "ve her kazık için tutulması zorunlu kayıtlar (kazık numarası, üst/alt kot, çap) hangi teknik şartnamededir?"
        )
        prep = svc.prepare(session_id="sess-nat-1", current_query=q_nat, prior_messages=[])
        assert prep.target_doc_ids == []
        assert prep.resolved_query == q_nat

        # Açıkça dosya adı yazıldığında yine hedeflenmeli
        prep_explicit = svc.prepare(
            session_id="sess-nat-2",
            current_query="FORE KAZIK TEKNİK ŞARTNAMESİ.md içindeki kazık tanımı nedir?",
            prior_messages=[],
        )
        assert len(prep_explicit.target_doc_ids) == 1
        assert prep_explicit.target_file_names == ["FORE KAZIK TEKNİK ŞARTNAMESİ.md"]

        # ISO tarihler proje kodu sayılmamalı
        assert vm.engine.query_planner._extract_project_codes("Belge 2015-08-04 ve IZM-2024-101") == ["IZM-2024-101"]
    finally:
        vm.close()

