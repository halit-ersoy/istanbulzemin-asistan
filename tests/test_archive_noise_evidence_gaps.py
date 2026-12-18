"""Grup 16 (Hasan Yazar davası), Grup 26 (Tersane İstanbul motorin / tablo SHA-256 / bütçe reddi) ve Grup 1 fatura excerpt regresyon testleri."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from models.schemas import (
    ConfidentialityLevel,
    ExtractedCell,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    SearchHit,
)
from services.answer_validation import (
    prune_supporting_citations,
    verify_answer_claims,
)
from services.response_contract import enrich_citations
from services.retrieval_service import MultiLevelSearchResult
from viewmodels.main_viewmodel import MainViewModel


class _ScriptedLocalProvider:
    ollama_model = "qwen3:8b"
    gemini_model = "gemini-2.5-flash"
    default_api_model = "gemini"
    think_enabled = False

    def __init__(self, handler) -> None:
        self._handler = handler
        self.prompts: list[str] = []

    def get_think_enabled(self) -> bool:
        return False

    def cloud_readiness(self) -> dict[str, Any]:
        return {"ready": False, "model": self.gemini_model}

    def _strip_thinking_trace(self, text: str) -> str:
        return str(text or "")

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        self.prompts.append(prompt)
        out = self._handler(prompt, len(self.prompts))
        if out:
            yield {"type": "token", "delta": out}

    stream_gemini_api = stream_ollama_api


def _seed_doc(
    vm: MainViewModel,
    root_dir: Path,
    *,
    rel_path: str,
    chunks_text: list[str],
    category: FileCategory = FileCategory.PDF,
    page_count: int = 1,
    cells: list[ExtractedCell] | None = None,
) -> tuple[int, int, str]:
    fp = (root_dir / rel_path).resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    full_text = "\n\n".join(chunks_text)
    fp.write_text(full_text, encoding="utf-8")
    sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    rec = FileInventoryRecord(
        path=str(fp),
        name=fp.name,
        extension=fp.suffix.lower() or ".pdf",
        category=category,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 12, 1, 10, 0, 0).isoformat(),
        sha256=sha,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="test",
        page_or_sheet_count=page_count,
    )
    extracted_chunks: list[ExtractedChunk] = []
    cursor = 0
    for idx, c_txt in enumerate(chunks_text):
        extracted_chunks.append(
            ExtractedChunk(
                chunk_index=idx,
                text=c_txt,
                char_start=cursor,
                char_end=cursor + len(c_txt),
                page_number=idx + 1,
                section_title=f"Bölüm {idx + 1}",
                section_id=f"SEC-{idx + 1:03d}",
            )
        )
        cursor += len(c_txt) + 2
    doc_id = vm.engine.catalog.upsert_document(rec, extracted_chunks, list(cells or ()))
    ver = vm.engine.catalog.get_searchable_document_version(doc_id)
    ver_id = int(ver["id"]) if ver else 0
    return doc_id, ver_id, sha


def _make_vm(tmp_path: Path, handler=None) -> tuple[MainViewModel, Path]:
    archive_dir = (tmp_path / "archive").resolve()
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=(tmp_path / "test_evidence_gaps.db").resolve(),
        defer_vector_connect=True,
    )
    if handler is not None:
        vm.engine.provider = _ScriptedLocalProvider(handler)
    return vm, archive_dir


def test_group16_hasan_yazar_lawsuit_noise_and_short_form_absence(tmp_path: Path):
    """Grup 16: Farklı taraf DAVALAR/Ali Beyazit ve Bakırköy jeoteknik/metraj gürültüsü elenmeli; kısa ihale formu ile mutlak yokluk verified=False olmalı."""
    vm, archive_dir = _make_vm(tmp_path)
    try:
        ali_txt = (
            "T.C. BAKIRKÖY 12. İŞ MAHKEMESİ 2026/149 Esas.\n"
            "Davacı Ali Beyazit vekili geldi. Bilirkişi raporu henüz düzenlenmemiştir."
        )
        geo_txt = "Bakırköy Konut Projesi Geoteknik Raporu — İksa deplasman 14,2 mm ve taşıma gücü."
        metraj_txt = "Bakırköy Konut Projesi Metraj ve Hakediş İcmali."
        form_txt = "Form No.2: Teklif sahibinin dava geçmişi — Hasan Yazar, Bakırköy 3. İş Mahkemesi."

        ali_id, ali_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="DAVALAR/Ali Beyazit/1. duruşma 26.11.2026/evrak_15141518760 (1).udf.pdf",
            chunks_text=[ali_txt],
        )
        geo_id, geo_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Projeler/Bakırköy - Konut/Geoteknik_Rapor.pdf",
            chunks_text=[geo_txt],
        )
        metraj_id, metraj_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Projeler/Bakırköy - Konut/Metraj_Hakedis.xlsx",
            chunks_text=[metraj_txt],
            category=FileCategory.EXCEL,
        )
        form_id, form_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="İhale/teklif sahibinin dava geçmişi.docx",
            chunks_text=[form_txt],
            category=FileCategory.WORD,
        )

        # 1. _rank_multi_level_candidates: DAVALAR/Ali Beyazit tamamen dışlanmalı, jeoteknik rapor cezalandırılmalı
        cand_items = {
            f"L3_{ali_id}_0": MultiLevelSearchResult(
                level=3, doc_id=ali_id, score=0.98, title="ali", content=ali_txt,
                file_path=str(archive_dir / "DAVALAR/Ali Beyazit/1. duruşma 26.11.2026/evrak_15141518760 (1).udf.pdf"),
                file_name="evrak_15141518760 (1).udf.pdf", chunk_id=1, page_number=1, version_id=ali_ver,
            ),
            f"L3_{geo_id}_0": MultiLevelSearchResult(
                level=3, doc_id=geo_id, score=0.90, title="geo", content=geo_txt,
                file_path=str(archive_dir / "Projeler/Bakırköy - Konut/Geoteknik_Rapor.pdf"),
                file_name="Geoteknik_Rapor.pdf", chunk_id=2, page_number=1, version_id=geo_ver,
            ),
            f"L3_{form_id}_0": MultiLevelSearchResult(
                level=3, doc_id=form_id, score=0.60, title="form", content=form_txt,
                file_path=str(archive_dir / "İhale/teklif sahibinin dava geçmişi.docx"),
                file_name="teklif sahibinin dava geçmişi.docx", chunk_id=3, page_number=1, version_id=form_ver,
            ),
        }
        cand_scores = {k: item.score for k, item in cand_items.items()}
        ranked = vm.engine.retrieval_service._rank_multi_level_candidates(
            "Hasan Yazar davasında bilirkişi raporu düzenlendi mi",
            cand_scores,
            cand_items,
            top_k=5,
            max_per_document=1,
        )
        ranked_dids = [r.doc_id for r in ranked]
        assert ali_id not in ranked_dids
        assert ranked_dids[0] == form_id

        # 2. search_archive: Ali Beyazit, Bakırköy geoteknik ve metraj gürültüsü elenmeli
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(
                doc_id=ali_id,
                file_path=str(archive_dir / "DAVALAR/Ali Beyazit/1. duruşma 26.11.2026/evrak_15141518760 (1).udf.pdf"),
                file_name="evrak_15141518760 (1).udf.pdf",
                chunk_id=1, chunk_index=0, score=0.95, search_source="fts5",
                snippet=ali_txt, page_number=1, version_id=ali_ver,
            ),
            SearchHit(
                doc_id=geo_id,
                file_path=str(archive_dir / "Projeler/Bakırköy - Konut/Geoteknik_Rapor.pdf"),
                file_name="Geoteknik_Rapor.pdf",
                chunk_id=2, chunk_index=0, score=0.90, search_source="fts5",
                snippet=geo_txt, page_number=1, version_id=geo_ver,
            ),
            SearchHit(
                doc_id=metraj_id,
                file_path=str(archive_dir / "Projeler/Bakırköy - Konut/Metraj_Hakedis.xlsx"),
                file_name="Metraj_Hakedis.xlsx",
                chunk_id=3, chunk_index=0, score=0.88, search_source="fts5",
                snippet=metraj_txt, page_number=1, version_id=metraj_ver,
            ),
            SearchHit(
                doc_id=form_id,
                file_path=str(archive_dir / "İhale/teklif sahibinin dava geçmişi.docx"),
                file_name="teklif sahibinin dava geçmişi.docx",
                chunk_id=4, chunk_index=0, score=0.75, search_source="fts5",
                snippet=form_txt, page_number=1, version_id=form_ver,
            ),
        ]
        srcs: list[dict[str, Any]] = []
        evs: list[dict[str, Any]] = []
        asst = vm.query_vm.assistant_service
        sa_out, _, _ = asst._run_tool(
            "search_archive",
            {"query": "Bakırköy bilirkişi raporu"},
            False, True, srcs, set(), [], [],
            evidence_entries=evs,
            question="Hasan Yazar davasında bilirkişi raporu düzenlendi mi",
        )
        assert [s["doc_id"] for s in srcs] == [form_id]
        assert [e["doc_id"] for e in evs] == [form_id]
        assert "Ali Beyazit" in sa_out  # FARKLI TARAF uyarısında anılabilir ama kanıta/kaynağa girmez

        # 3. prune_supporting_citations: farklı taraf, geoteknik ve metraj atıfları 0'a inmeli
        pruned = prune_supporting_citations(
            "Hasan Yazar davasında bilirkişi raporu ve davalıları listele",
            "Teklif sahibinin dava geçmişi formunda Hasan Yazar kaydı yer almaktadır.",
            [
                {"doc_id": ali_id, "file_name": "evrak_15141518760 (1).udf.pdf", "file_path": "DAVALAR/Ali Beyazit/1. duruşma 26.11.2026/evrak_15141518760 (1).udf.pdf", "snippet": ali_txt, "source_type": "archive"},
                {"doc_id": geo_id, "file_name": "Geoteknik_Rapor.pdf", "file_path": "Projeler/Bakırköy - Konut/Geoteknik_Rapor.pdf", "snippet": geo_txt, "source_type": "archive"},
                {"doc_id": metraj_id, "file_name": "Metraj_Hakedis.xlsx", "file_path": "Projeler/Bakırköy - Konut/Metraj_Hakedis.xlsx", "snippet": metraj_txt, "source_type": "archive"},
                {"doc_id": form_id, "file_name": "teklif sahibinin dava geçmişi.docx", "file_path": "İhale/teklif sahibinin dava geçmişi.docx", "snippet": form_txt, "source_type": "archive"},
            ],
            [
                {"doc_id": ali_id, "file_name": "evrak_15141518760 (1).udf.pdf", "file_path": "DAVALAR/Ali Beyazit/1. duruşma 26.11.2026/evrak_15141518760 (1).udf.pdf", "text": ali_txt},
                {"doc_id": geo_id, "file_name": "Geoteknik_Rapor.pdf", "file_path": "Projeler/Bakırköy - Konut/Geoteknik_Rapor.pdf", "text": geo_txt},
                {"doc_id": metraj_id, "file_name": "Metraj_Hakedis.xlsx", "file_path": "Projeler/Bakırköy - Konut/Metraj_Hakedis.xlsx", "text": metraj_txt},
                {"doc_id": form_id, "file_name": "teklif sahibinin dava geçmişi.docx", "file_path": "İhale/teklif sahibinin dava geçmişi.docx", "text": form_txt},
            ],
        )
        assert [c["doc_id"] for c in pruned] == [form_id]

        # 4. Kısa ihale formu kanıtıyla mutlak yokluk verified=False ve status="partial" dönmeli
        rep_short = verify_answer_claims(
            "Hasan Yazar davasına ait bilirkişi raporu arşivde bulunmamaktadır.",
            [{"source_type": "archive", "doc_id": form_id, "file_name": "teklif sahibinin dava geçmişi.docx", "file_path": "İhale/teklif sahibinin dava geçmişi.docx", "text": form_txt}],
            question="Hasan Yazar davasında bilirkişi raporu düzenlendi mi?",
        )
        assert rep_short.verified is False
        assert rep_short.semantic_verified is False

        def _short_form_handler(prompt: str, step_no: int) -> str:
            if step_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Hasan Yazar"}}, ensure_ascii=False)
            return "Hasan Yazar davasına ilişkin bilirkişi raporu arşivde bulunmamaktadır."

        vm.engine.provider = _ScriptedLocalProvider(_short_form_handler)
        events = list(
            asst.stream_run(
                question="Hasan Yazar davasında bilirkişi raporu düzenlendi mi?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        assert done["status"] == "partial"
        assert done["coverage"]["verified"] is False
        assert "tarama kapsamı" in done["answer_text"].lower()
    finally:
        vm.close()


def test_group26_tersane_motorin_table_sha256_dedup_and_budget_rejection(tmp_path: Path, monkeypatch):
    """Grup 26: Tersane motorin filtrelemesi, search_archive_tables SHA-256 tekilleştirme ve rejected_tool_calls/limited=True engeli."""
    vm, archive_dir = _make_vm(tmp_path)
    try:
        tersane_txt = "Tersane İstanbul Şantiyesi 2026 motorin ikmal ve yakıt giderleri: 4200 litre, 185.000 TL."
        beykoz_txt = "Beykoz şantiyesi mazot takip tablosu: 1200 litre."
        vadi_txt = "Vadi İstanbul şantiyesi mazot giderleri: 900 litre."
        gokturk_txt = "Göktürk İnter Yapı şantiyesi motorin harcaması: 700 litre."

        cells_dup = [
            ExtractedCell(sheet_name="Motorin", cell_address="A2", row_index=2, col_index=1, raw_value="Tersane İstanbul 4200 lt motorin", data_type="string", column_header="Açıklama"),
            ExtractedCell(sheet_name="Motorin", cell_address="B2", row_index=2, col_index=2, raw_value="185000", data_type="number", column_header="Tutar", cached_value="185000"),
        ]
        t1_id, t1_ver, sha_t = _seed_doc(
            vm, archive_dir,
            rel_path="Projeler/Tersane İstanbul/Motorin/Tersane_Motorin_2026.xlsx",
            chunks_text=[tersane_txt], category=FileCategory.EXCEL, cells=cells_dup,
        )
        t2_id, t2_ver, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Yedek1/Tersane İstanbul/Tersane_Motorin_2026.xlsx",
            chunks_text=[tersane_txt], category=FileCategory.EXCEL, cells=cells_dup,
        )
        t3_id, t3_ver, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Yedek2/Tersane İstanbul/Tersane_Motorin_2026.xlsx",
            chunks_text=[tersane_txt], category=FileCategory.EXCEL, cells=cells_dup,
        )
        bey_id, bey_ver, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Projeler/Beykoz/Mazot/Beykoz_Mazot.xlsx",
            chunks_text=[beykoz_txt], category=FileCategory.EXCEL,
        )
        vadi_id, vadi_ver, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Projeler/Vadi İstanbul/Vadi_Mazot.xlsx",
            chunks_text=[vadi_txt], category=FileCategory.EXCEL,
        )
        gok_id, gok_ver, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Güncel Projeler/Göktürk - İnter Yapı/Gokturk_Motorin.xlsx",
            chunks_text=[gokturk_txt], category=FileCategory.EXCEL,
        )

        # 1. Farklı şantiye mazot dosyalarının search_archive ve prune_supporting_citations ile elenmesi
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(doc_id=bey_id, file_path=str(archive_dir / "Projeler/Beykoz/Mazot/Beykoz_Mazot.xlsx"), file_name="Beykoz_Mazot.xlsx", chunk_id=11, chunk_index=0, score=0.92, search_source="fts5", snippet=beykoz_txt, page_number=1, version_id=bey_ver),
            SearchHit(doc_id=vadi_id, file_path=str(archive_dir / "Projeler/Vadi İstanbul/Vadi_Mazot.xlsx"), file_name="Vadi_Mazot.xlsx", chunk_id=12, chunk_index=0, score=0.91, search_source="fts5", snippet=vadi_txt, page_number=1, version_id=vadi_ver),
            SearchHit(doc_id=gok_id, file_path=str(archive_dir / "Güncel Projeler/Göktürk - İnter Yapı/Gokturk_Motorin.xlsx"), file_name="Gokturk_Motorin.xlsx", chunk_id=13, chunk_index=0, score=0.90, search_source="fts5", snippet=gokturk_txt, page_number=1, version_id=gok_ver),
            SearchHit(doc_id=t1_id, file_path=str(archive_dir / "Projeler/Tersane İstanbul/Motorin/Tersane_Motorin_2026.xlsx"), file_name="Tersane_Motorin_2026.xlsx", chunk_id=14, chunk_index=0, score=0.88, search_source="fts5", snippet=tersane_txt, page_number=1, version_id=t1_ver),
        ]
        asst = vm.query_vm.assistant_service
        srcs_sa: list[dict[str, Any]] = []
        evs_sa: list[dict[str, Any]] = []
        asst._run_tool(
            "search_archive",
            {"query": "motorin"},
            False, True, srcs_sa, set(), [], [],
            evidence_entries=evs_sa,
            question="Tersane İstanbul motorin kayıtlarını listele",
        )
        assert [s["doc_id"] for s in srcs_sa] == [t1_id]
        assert [e["doc_id"] for e in evs_sa] == [t1_id]

        pruned_fuel = prune_supporting_citations(
            "Tersane İstanbul motorin kayıtlarını listele",
            "Tersane İstanbul şantiyesi için 4200 litre motorin (185.000 TL) kaydı bulunmaktadır.",
            [
                {"doc_id": bey_id, "file_name": "Beykoz_Mazot.xlsx", "file_path": "Projeler/Beykoz/Mazot/Beykoz_Mazot.xlsx", "snippet": beykoz_txt, "source_type": "archive"},
                {"doc_id": vadi_id, "file_name": "Vadi_Mazot.xlsx", "file_path": "Projeler/Vadi İstanbul/Vadi_Mazot.xlsx", "snippet": vadi_txt, "source_type": "archive"},
                {"doc_id": gok_id, "file_name": "Gokturk_Motorin.xlsx", "file_path": "Güncel Projeler/Göktürk - İnter Yapı/Gokturk_Motorin.xlsx", "snippet": gokturk_txt, "source_type": "archive"},
                {"doc_id": t1_id, "file_name": "Tersane_Motorin_2026.xlsx", "file_path": "Projeler/Tersane İstanbul/Motorin/Tersane_Motorin_2026.xlsx", "snippet": tersane_txt, "source_type": "archive"},
            ],
            [
                {"doc_id": bey_id, "file_name": "Beykoz_Mazot.xlsx", "file_path": "Projeler/Beykoz/Mazot/Beykoz_Mazot.xlsx", "text": beykoz_txt},
                {"doc_id": vadi_id, "file_name": "Vadi_Mazot.xlsx", "file_path": "Projeler/Vadi İstanbul/Vadi_Mazot.xlsx", "text": vadi_txt},
                {"doc_id": gok_id, "file_name": "Gokturk_Motorin.xlsx", "file_path": "Güncel Projeler/Göktürk - İnter Yapı/Gokturk_Motorin.xlsx", "text": gokturk_txt},
                {"doc_id": t1_id, "file_name": "Tersane_Motorin_2026.xlsx", "file_path": "Projeler/Tersane İstanbul/Motorin/Tersane_Motorin_2026.xlsx", "text": tersane_txt},
            ],
        )
        assert [c["doc_id"] for c in pruned_fuel] == [t1_id]

        # 2. search_archive_tables SHA-256 tekilleştirmesi (normal sıra ve kopya-önce-kanonik sırası)
        tbl_srcs: list[dict[str, Any]] = []
        tbl_evs: list[dict[str, Any]] = []
        tbl_out, _, _ = asst._run_tool(
            "search_archive_tables",
            {"query": "Tersane motorin"},
            False, True, tbl_srcs, set(), [], [],
            evidence_entries=tbl_evs,
        )
        assert tbl_out.count("[Tablo ") == 1
        assert len(tbl_srcs) == 1
        assert len(tbl_evs) == 1
        assert {d["doc_id"] for d in tbl_srcs[0].get("duplicate_locations", [])} == {t2_id, t3_id}

        # Kopya doc_id kanonik doc_id'den önce geldiğinde de satır iki kez eklenmemeli
        rev_srcs: list[dict[str, Any]] = [
            {
                "doc_id": t2_id,
                "file_name": "Tersane_Motorin_2026.xlsx",
                "file_path": str(archive_dir / "Yedek1/Tersane İstanbul/Tersane_Motorin_2026.xlsx"),
                "sha256": sha_t,
                "source_type": "archive",
            }
        ]
        rev_evs: list[dict[str, Any]] = []
        rev_out, _, _ = asst._run_tool(
            "search_archive_tables",
            {"query": "Tersane motorin"},
            False, True, rev_srcs, set(), [], [],
            evidence_entries=rev_evs,
            seen_sha256_docs={sha_t: t2_id},
            seen_sha256_chunks=set(),
        )
        assert rev_out.count("[Tablo ") == 1
        assert len(rev_evs) == 1
        assert any(d["doc_id"] == t1_id for d in rev_srcs[0].get("duplicate_locations", []))

        # 3. rejected_tool_calls + archive_budget.limited=True durumunda search_incomplete=True ve verified=False
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: (
            [
                SearchHit(
                    doc_id=t1_id,
                    file_path=str(archive_dir / "Projeler/Tersane İstanbul/Motorin/Tersane_Motorin_2026.xlsx"),
                    file_name="Tersane_Motorin_2026.xlsx",
                    chunk_id=14, chunk_index=0, score=0.95, search_source="fts5",
                    snippet=tersane_txt, page_number=1, version_id=t1_ver,
                )
            ]
            if query.endswith(" 1")
            else []
        )

        from services.archive_review_service import LookupBudget
        monkeypatch.setattr("services.general_assistant_service.LookupBudget", lambda: LookupBudget(max_calls=12))
        def _budget_exhaust_handler(prompt: str, step_no: int) -> str:
            if step_no <= 12:
                return json.dumps({"tool": "search_archive", "args": {"query": f"Tersane motorin {step_no}"}}, ensure_ascii=False)
            if step_no == 13:
                return json.dumps({"tool": "search_archive_tables", "args": {"query": "Tersane motorin"}}, ensure_ascii=False)
            return "Tersane İstanbul motorin tutarı 185.000 TL'dir. Bu kayıtlar dışında başka bir motorin kaydı bulunmamaktadır."

        vm.engine.provider = _ScriptedLocalProvider(_budget_exhaust_handler)
        events = list(
            asst.stream_run(
                question="Tersane İstanbul motorin fatura ve kayıtları nelerdir?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        assert done["status"] == "partial"
        assert done["coverage"]["verified"] is False
        assert done["coverage"].get("search_incomplete") is True
        assert "tarama kapsamı" in done["answer_text"].lower()
    finally:
        vm.close()


def test_group1_invoice_enrich_citations_preserves_item_vat_and_grand_total_excerpt(tmp_path: Path):
    """Grup 1: Fatura budama sonrası enrich_citations çıkışında kalem, KDV ve genel toplam tutarları excerpt içinde korunmalı."""
    vm, archive_dir = _make_vm(tmp_path)
    try:
        inv1_addr = "Mahmutbey Mahallesi 2471.Sokak No:"
        inv1_body = (
            "Bilce Tekstil Hakediş Faturası GIB2021000000002 — "
            "Mal Hizmet: İksa İmalatı 1. Hakediş | Matrah: 363.606,50 TL | "
            "Hesaplanan KDV %18: 65.449,17 TL | Ödenecek Tutar (Genel Toplam): 429.055,67 TL"
        )
        inv2_addr = "KOÇASLAN İNŞAAT SANAYİ VE TİCARET AŞ\nGÜNEŞLİ VERGİ DAİRESİ"
        inv2_body = (
            "Bilce Tekstil Hakediş Faturası GIB2021000000004 — "
            "Mal Hizmet: İksa İmalatı 2. Hakediş | Matrah: 65.449,17 TL | "
            "Hesaplanan KDV %18: 11.780,85 TL | Ödenecek Tutar (Genel Toplam): 77.230,02 TL"
        )
        geo_body = "01_RAPOR_BİLcE_ Geoteknik Rapor — İksa deplasman 12,4 mm ve eğilme momenti 145 kNm."

        d1, v1, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Bilce/GIB2021000000002 29.03.21 Koçaslan.pdf",
            chunks_text=[inv1_addr, inv1_body], page_count=2,
        )
        d2, v2, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Bilce/GIB2021000000004 12.04.21 Koçaslan.pdf",
            chunks_text=[inv2_addr, inv2_body], page_count=2,
        )
        dg, vg, _ = _seed_doc(
            vm, archive_dir,
            rel_path="Bilce/01_RAPOR_BİLcE_.pdf",
            chunks_text=[geo_body],
        )

        raw_cits = [
            {"doc_id": d1, "version_id": v1, "chunk_index": 0, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "source_type": "archive"},
            {"doc_id": d1, "version_id": v1, "chunk_index": 1, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "source_type": "archive"},
            {"doc_id": d2, "version_id": v2, "chunk_index": 0, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "source_type": "archive"},
            {"doc_id": d2, "version_id": v2, "chunk_index": 1, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "source_type": "archive"},
            {"doc_id": dg, "version_id": vg, "chunk_index": 0, "file_name": "01_RAPOR_BİLcE_.pdf", "source_type": "archive"},
        ]
        evs = [
            {"doc_id": d1, "chunk_index": 0, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "text": inv1_addr},
            {"doc_id": d1, "chunk_index": 1, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "text": inv1_body},
            {"doc_id": d2, "chunk_index": 0, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "text": inv2_addr},
            {"doc_id": d2, "chunk_index": 1, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "text": inv2_body},
            {"doc_id": dg, "chunk_index": 0, "file_name": "01_RAPOR_BİLcE_.pdf", "text": geo_body},
        ]
        answer = (
            "Bilce Tekstil hakediş faturaları:\n"
            "- GIB2021000000002: Matrah 363.606,50 TL, KDV 65.449,17 TL, Genel Toplam 429.055,67 TL.\n"
            "- GIB2021000000004: Matrah 65.449,17 TL, KDV 11.780,85 TL, Genel Toplam 77.230,02 TL."
        )
        pruned = prune_supporting_citations("Bilce Tekstil hakediş toplamı nedir?", answer, raw_cits, evs)
        enriched = enrich_citations(pruned, catalog=vm.engine.catalog)

        assert {(c["doc_id"], c["chunk_index"]) for c in enriched} == {(d1, 1), (d2, 1)}
        by_doc = {c["doc_id"]: c for c in enriched}

        ex1 = by_doc[d1]["excerpt"]
        assert "İksa İmalatı 1. Hakediş" in ex1
        assert "363.606,50" in ex1
        assert "65.449,17" in ex1
        assert "429.055,67" in ex1

        ex2 = by_doc[d2]["excerpt"]
        assert "İksa İmalatı 2. Hakediş" in ex2
        assert "65.449,17" in ex2
        assert "11.780,85" in ex2
        assert "77.230,02" in ex2
    finally:
        vm.close()
