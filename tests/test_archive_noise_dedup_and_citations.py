"""Arşiv arama gürültüsü, HQ adresi, SHA-256 tekilleştirme, e-posta/alan uyumu, fatura parçalama ve eksik tarama regresyon testleri."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    SearchHit,
    StructuralElementType,
)
from services.answer_validation import (
    detect_contradicted_missing_info_claims,
    prune_supporting_citations,
    verify_answer_claims,
)
from services.archive_review_service import LookupBudget
from services.document_structure_service import DocumentStructureService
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
    doc_id = vm.engine.catalog.upsert_document(rec, extracted_chunks, [])
    ver = vm.engine.catalog.get_searchable_document_version(doc_id)
    ver_id = int(ver["id"]) if ver else 0
    return doc_id, ver_id, sha


def _make_vm(tmp_path: Path, handler=None) -> tuple[MainViewModel, Path]:
    archive_dir = (tmp_path / "archive").resolve()
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=(tmp_path / "test_noise_dedup.db").resolve(),
        defer_vector_connect=True,
    )
    if handler is not None:
        vm.engine.provider = _ScriptedLocalProvider(handler)
    return vm, archive_dir


def test_sha256_dedup_across_retrieval_tools_pruning_and_enrich(tmp_path: Path):
    vm, archive_dir = _make_vm(tmp_path)
    try:
        dup_text = "EB-Teknik Şartname Bölüm 1: Zemin iyileştirme ve fore kazık uygulama esasları."
        d1, v1, sha_dup = _seed_doc(
            vm,
            archive_dir,
            rel_path="KlasorA/EB-Teknik Şartname_Bölüm-1.pdf",
            chunks_text=[dup_text],
        )
        d2, v2, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="KlasorB/EB-Teknik Şartname_Bölüm-1.pdf",
            chunks_text=[dup_text],
        )
        d3, v3, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="KlasorC/EB-Teknik Şartname_Bölüm-1.pdf",
            chunks_text=[dup_text],
        )
        d_other, v_other, sha_other = _seed_doc(
            vm,
            archive_dir,
            rel_path="KlasorD/Farkli_Sartname.pdf",
            chunks_text=["Farklı teknik şartname belgesi zemin iyileştirme detayları."],
        )
        assert sha_dup != sha_other

        # 1. RetrievalService._rank_multi_level_candidates SHA-256 bazlı tekilleştirme ve duplicate_locations
        ret = vm.engine.retrieval_service
        cand_items = {
            f"L3_{d1}_0": MultiLevelSearchResult(
                level=3, doc_id=d1, score=0.95, title="d1", content=dup_text,
                file_path=str(archive_dir / "KlasorA/EB-Teknik Şartname_Bölüm-1.pdf"),
                file_name="EB-Teknik Şartname_Bölüm-1.pdf", chunk_id=1, page_number=1, version_id=v1,
            ),
            f"L3_{d2}_0": MultiLevelSearchResult(
                level=3, doc_id=d2, score=0.94, title="d2", content=dup_text,
                file_path=str(archive_dir / "KlasorB/EB-Teknik Şartname_Bölüm-1.pdf"),
                file_name="EB-Teknik Şartname_Bölüm-1.pdf", chunk_id=2, page_number=1, version_id=v2,
            ),
            f"L3_{d3}_0": MultiLevelSearchResult(
                level=3, doc_id=d3, score=0.93, title="d3", content=dup_text,
                file_path=str(archive_dir / "KlasorC/EB-Teknik Şartname_Bölüm-1.pdf"),
                file_name="EB-Teknik Şartname_Bölüm-1.pdf", chunk_id=3, page_number=1, version_id=v3,
            ),
            f"L3_{d_other}_0": MultiLevelSearchResult(
                level=3, doc_id=d_other, score=0.80, title="other", content="Farklı teknik şartname.",
                file_path=str(archive_dir / "KlasorD/Farkli_Sartname.pdf"),
                file_name="Farkli_Sartname.pdf", chunk_id=4, page_number=1, version_id=v_other,
            ),
        }
        cand_scores = {k: item.score for k, item in cand_items.items()}
        ranked = ret._rank_multi_level_candidates("zemin iyileştirme şartname", cand_scores, cand_items, top_k=2, max_per_document=1)
        assert [r.doc_id for r in ranked] == [d1, d_other]
        dup_locs = ranked[0].metadata.get("duplicate_locations") or []
        assert {dl["doc_id"] for dl in dup_locs} == {d2, d3}

        # 2. enrich_citations ve prune_supporting_citations aynı (sha256, chunk_index) kopyalarını tekilleştirmeli
        dup_cits = [
            {"doc_id": d1, "version_id": v1, "chunk_index": 0, "file_name": "EB-Teknik Şartname_Bölüm-1.pdf", "source_type": "archive"},
            {"doc_id": d2, "version_id": v2, "chunk_index": 0, "file_name": "EB-Teknik Şartname_Bölüm-1.pdf", "source_type": "archive"},
            {"doc_id": d3, "version_id": v3, "chunk_index": 0, "file_name": "EB-Teknik Şartname_Bölüm-1.pdf", "source_type": "archive"},
        ]
        enriched = enrich_citations(dup_cits, catalog=vm.engine.catalog)
        assert len(enriched) == 1
        assert enriched[0]["doc_id"] == d1
        assert {dl["doc_id"] for dl in enriched[0]["duplicate_locations"]} == {d2, d3}

        pruned = prune_supporting_citations(
            "zemin iyileştirme şartnamesi nedir",
            "EB-Teknik Şartname_Bölüm-1.pdf zemin iyileştirme ve fore kazık esaslarını içerir.",
            [
                {**c, "sha256": sha_dup, "snippet": dup_text}
                for c in dup_cits
            ],
            [{"doc_id": d1, "sha256": sha_dup, "chunk_index": 0, "text": dup_text}],
        )
        assert len(pruned) == 1
        assert {dl["doc_id"] for dl in pruned[0]["duplicate_locations"]} == {d2, d3}

        # 3. find_archive_documents ve read_archive_document arası ortak SHA-256 tekilleştirme
        asst = vm.query_vm.assistant_service
        srcs: list[dict[str, Any]] = []
        evs: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        shared_sha_docs: dict[str, int] = {}
        shared_sha_chunks: set[tuple[str, str]] = set()
        find_out, _, _ = asst._run_tool(
            "find_archive_documents",
            {"query": "EB-Teknik Şartname"},
            False, True, srcs, seen_keys, [], [],
            evidence_entries=evs,
            seen_sha256_docs=shared_sha_docs,
            seen_sha256_chunks=shared_sha_chunks,
        )
        assert find_out.count("EB-Teknik Şartname_Bölüm-1.pdf") == 1
        assert "kopyalar=2" in find_out
        assert f"doc_id={d2}" in find_out
        assert f"doc_id={d3}" in find_out
        assert "Farkli_Sartname.pdf" in find_out
        assert find_out.count("[Belge ") == 2

        asst._run_tool(
            "read_archive_document",
            {"doc_id": d1},
            False, True, srcs, seen_keys, [], [],
            evidence_entries=evs,
            seen_sha256_docs=shared_sha_docs,
            seen_sha256_chunks=shared_sha_chunks,
        )
        asst._run_tool(
            "read_archive_document",
            {"doc_id": d2},
            False, True, srcs, seen_keys, [], [],
            evidence_entries=evs,
            seen_sha256_docs=shared_sha_docs,
            seen_sha256_chunks=shared_sha_chunks,
        )
        assert len(srcs) == 1
        assert len(evs) == 1
        assert any(d["doc_id"] == d2 for d in srcs[0].get("duplicate_locations", []))
    finally:
        vm.close()


def test_hq_address_variants_filtered_before_search_budget_and_pruning(tmp_path: Path):
    vm, archive_dir = _make_vm(tmp_path)
    try:
        multiline_hq_offer = (
            "Vadi İstanbul Konut Projesi Zemin İyileştirme Teklifi\n"
            "İstanbul Zemin Mühendislik Ltd. Şti.\n"
            "Mahmutbey Mh. 2471 Sk. No:18\n"
            "Tel: (212) 471 55 44 (pbx)  Fax: (212) 471 55 45\n"
            "Bağcılar / İSTANBUL"
        )
        spaceless_sgk_hq = (
            "Göktürk - İnter Yapı Şantiyesi SGK İşyeri Bildirgesi\n"
            "İŞVEREN ADRESİ: MAHMUTBEY2471. Dış kapı no:18 Posta kodu:34218 İSTANBULBAĞCILAR\n"
            "Kapanış tarihi: 15.04.2025"
        )
        real_bagcilar = (
            "Bağcılar - Talu Tekstil Şantiyesi Zemin Etüt ve Saha Teslim Tutanağı\n"
            "Bağcılar ilçesi Mahmutbey 2201 Ada 12 Parsel şantiye alanı."
        )
        vadi_id, vadi_ver, _ = _seed_doc(vm, archive_dir, rel_path="Teklifler/Vadi_Istanbul_Teklif.pdf", chunks_text=[multiline_hq_offer])
        sgk_id, sgk_ver, _ = _seed_doc(vm, archive_dir, rel_path="Projeler/Göktürk - İnter Yapı/SGK_Bildirge.pdf", chunks_text=[spaceless_sgk_hq])
        talu_id, talu_ver, _ = _seed_doc(vm, archive_dir, rel_path="Projeler/Bağcılar - Talu Tekstil/Saha_Teslim.pdf", chunks_text=[real_bagcilar])

        # 1. RetrievalService._search_level3_chunks HQ-only adayları elemeli
        l3_hits = vm.engine.retrieval_service._search_level3_chunks(
            "Bağcılar şantiyeleri",
            vm.engine.ollama.embed_text("Bağcılar şantiyeleri"),
            limit=10,
        )
        l3_dids = {h.doc_id for h in l3_hits}
        assert vadi_id not in l3_dids
        assert sgk_id not in l3_dids
        assert talu_id in l3_dids

        # 2. general_assistant_service.search_archive: HQ-only adaylar shown_hits, LLM metni, evidence_entries ve sources'a girmemeli
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(
                doc_id=vadi_id,
                file_path=str(archive_dir / "Teklifler/Vadi_Istanbul_Teklif.pdf"),
                file_name="Vadi_Istanbul_Teklif.pdf",
                chunk_id=1, chunk_index=0, score=0.95, search_source="fts5",
                snippet=multiline_hq_offer, page_number=1, version_id=vadi_ver,
            ),
            SearchHit(
                doc_id=sgk_id,
                file_path=str(archive_dir / "Projeler/Göktürk - İnter Yapı/SGK_Bildirge.pdf"),
                file_name="SGK_Bildirge.pdf",
                chunk_id=2, chunk_index=0, score=0.92, search_source="fts5",
                snippet=spaceless_sgk_hq, page_number=1, version_id=sgk_ver,
            ),
            SearchHit(
                doc_id=talu_id,
                file_path=str(archive_dir / "Projeler/Bağcılar - Talu Tekstil/Saha_Teslim.pdf"),
                file_name="Saha_Teslim.pdf",
                chunk_id=3, chunk_index=0, score=0.85, search_source="fts5",
                snippet=real_bagcilar, page_number=1, version_id=talu_ver,
            ),
        ]
        budget = LookupBudget(max_calls=8, max_seconds=60)
        evs: list[dict[str, Any]] = []
        srcs: list[dict[str, Any]] = []
        out, _, _ = vm.query_vm.assistant_service._run_tool(
            "search_archive",
            {"query": "Bağcılar şantiye"},
            False, True, srcs, set(), [], [],
            evidence_entries=evs,
            question="Bağcılar'daki şantiyeleri listele",
            archive_budget=budget,
        )
        assert "Vadi_Istanbul_Teklif.pdf" not in out
        assert "SGK_Bildirge.pdf" not in out
        assert "Saha_Teslim.pdf" in out
        assert len(budget.shown_hits) == 1
        assert [e["doc_id"] for e in evs] == [talu_id]
        assert [s["doc_id"] for s in srcs] == [talu_id]

        # 3. prune_supporting_citations toplu listeleme sorgusunda ('listele') bile HQ-only atıfları budamalı
        cits_for_prune = [
            {"doc_id": vadi_id, "file_name": "Vadi_Istanbul_Teklif.pdf", "file_path": "Teklifler/Vadi_Istanbul_Teklif.pdf", "snippet": multiline_hq_offer, "source_type": "archive"},
            {"doc_id": sgk_id, "file_name": "SGK_Bildirge.pdf", "file_path": "Projeler/Göktürk - İnter Yapı/SGK_Bildirge.pdf", "snippet": spaceless_sgk_hq, "source_type": "archive"},
            {"doc_id": talu_id, "file_name": "Saha_Teslim.pdf", "file_path": "Projeler/Bağcılar - Talu Tekstil/Saha_Teslim.pdf", "snippet": real_bagcilar, "source_type": "archive"},
        ]
        pruned = prune_supporting_citations(
            "Bağcılar'daki şantiyeleri listele",
            "Bağcılar'da Talu Tekstil şantiyesi bulunmaktadır.",
            cits_for_prune,
            [
                {"doc_id": vadi_id, "file_name": "Vadi_Istanbul_Teklif.pdf", "file_path": "Teklifler/Vadi_Istanbul_Teklif.pdf", "text": multiline_hq_offer},
                {"doc_id": sgk_id, "file_name": "SGK_Bildirge.pdf", "file_path": "Projeler/Göktürk - İnter Yapı/SGK_Bildirge.pdf", "text": spaceless_sgk_hq},
                {"doc_id": talu_id, "file_name": "Saha_Teslim.pdf", "file_path": "Projeler/Bağcılar - Talu Tekstil/Saha_Teslim.pdf", "text": real_bagcilar},
            ],
        )
        assert [c["doc_id"] for c in pruned] == [talu_id]
    finally:
        vm.close()


def test_email_domain_hr_geotech_and_phrase_pruning(tmp_path: Path):
    vm, archive_dir = _make_vm(tmp_path)
    try:
        # 1. E-posta araması ve atıf budama: TSS sağlık sigortasında araç plakalı trafik/kasko ve inşaat teklifleri elenmeli
        mail_svc = vm.mail_vm.service
        acc_id = "acc-tss-1"
        conn = vm.engine.catalog._conn
        now_iso = datetime(2026, 12, 1, 9, 0, 0).isoformat()
        conn.execute(
            """
            INSERT INTO email_accounts (id, owner_user_id, display_name, email_address, provider_type, automation_mode, enabled, is_shared, created_at, updated_at)
            VALUES (?, '__legacy__', 'Ofis', 'ofis@istanbulzemin.com', 'imap_smtp', 'draft_approval', 1, 1, ?, ?)
            """,
            (acc_id, now_iso, now_iso),
        )
        emails = [
            ("Kuveyt Türk", "sigorta@kuveytturk.com", "Kuveyt Türk Bilgilendirme - 34FRC797 Trafik Sigortası Teklifi", "34FRC797 plakalı aracın zorunlu trafik sigortası ve kasko teklifi ektedir.", 100.0),
            ("SF İnşaat", "teklif@sfinsaat.com", "Fore Kazık Uygulama Teklifi", "Şantiyeniz için fore kazık ve iksa işleri teklifimiz ektedir.", 110.0),
            ("Sigorta Borsam", "destek@sigortaborsam.com", "Sigorta Borsam TSS Tamamlayıcı Sağlık Sigortası Poliçesi", "Personel TSS tamamlayıcı sağlık sigortası teklif ve poliçe şartları ektedir.", 120.0),
        ]
        for idx, (s_name, s_mail, subj, body, ts) in enumerate(emails, start=1):
            conn.execute(
                """
                INSERT INTO email_messages (
                    account_id, owner_user_id, folder_role, external_uid, message_id_header, sender_name, sender_email,
                    recipient_emails_json, subject, snippet, body_text, sent_at, sent_at_ts, is_read, created_at
                ) VALUES (?, '__legacy__', 'inbox', ?, ?, ?, ?, '["ofis@istanbulzemin.com"]', ?, ?, ?, ?, ?, 1, ?)
                """,
                (acc_id, f"uid-{idx}", f"<m{idx}@test>", s_name, s_mail, subj, body[:120], body, now_iso, ts, now_iso),
            )
        conn.commit()

        mail_res = mail_svc.search_messages_for_assistant(
            "__legacy__",
            query="Sigorta Borsam TSS sağlık sigortası teklif",
            is_admin=True,
        )
        assert len(mail_res["items"]) == 1
        assert "TSS" in mail_res["items"][0]["subject"]

        email_cits = [
            {"email_message_id": 1, "source_type": "email", "file_name": "Kuveyt Türk — 34FRC797 Trafik Sigortası", "snippet": "34FRC797 trafik sigortası ve kasko teklifi."},
            {"email_message_id": 2, "source_type": "email", "file_name": "SF İnşaat — Fore Kazık Teklifi", "snippet": "Fore kazık ve iksa teklifi."},
            {"email_message_id": 3, "source_type": "email", "file_name": "Sigorta Borsam — TSS Sağlık Sigortası", "snippet": "TSS tamamlayıcı sağlık sigortası poliçesi."},
        ]
        pruned_emails = prune_supporting_citations(
            "Sigorta Borsam TSS sağlık sigortası tekliflerini listele",
            "Sigorta Borsam tarafından TSS tamamlayıcı sağlık sigortası poliçesi iletilmiştir.",
            email_cits,
            [{"email_message_id": c["email_message_id"], "source_type": "email", "file_name": c["file_name"], "text": c["snippet"]} for c in email_cits],
        )
        assert [c["email_message_id"] for c in pruned_emails] == [3]

        # 2. Personel/İGB sorgusunda sondaj/geoteknik raporları budanmalı; çok kelimeli 'Artı Beton' ayrışması elenmeli
        hr_cits = [
            {"doc_id": 501, "file_name": "7304_Ayazaga_Sondaj_Raporu_V02.pdf", "file_path": "Projeler/RAMS Ayazağa/7304_Ayazaga_Sondaj_Raporu_V02.pdf", "snippet": "Sondaj logu ve zemin etüdü taşıma gücü.", "source_type": "archive"},
            {"doc_id": 502, "file_name": "RAMS_Ayazaga_IGB_Personel_Listesi.pdf", "file_path": "Projeler/RAMS Ayazağa/İSG/RAMS_Ayazaga_IGB_Personel_Listesi.pdf", "snippet": "RAMS Ayazağa İGB personel özlük ve işe giriş listesi.", "source_type": "archive"},
        ]
        pruned_hr = prune_supporting_citations(
            "RAMS Ayazağa İGB ve personel dosyalarını listele",
            "RAMS Ayazağa İGB personel listesi dosyası RAMS_Ayazaga_IGB_Personel_Listesi.pdf içinde yer almaktadır.",
            hr_cits,
            [{"doc_id": c["doc_id"], "file_name": c["file_name"], "file_path": c["file_path"], "text": c["snippet"]} for c in hr_cits],
        )
        assert [c["doc_id"] for c in pruned_hr] == [502]

        beton_cits = [
            {"doc_id": 601, "file_name": "EB-Teknik Şartname_Bölüm-1.pdf", "file_path": "Şartnameler/EB-Teknik Şartname_Bölüm-1.pdf", "snippet": "C30/37 beton sınıfı artı katkı oranları teknik şartnamesi.", "source_type": "archive"},
            {"doc_id": 602, "file_name": "Arti_Beton_Cari_Ekstre.pdf", "file_path": "Muhasebe/Arti_Beton_Cari_Ekstre.pdf", "snippet": "Artı Beton Sanayi A.Ş. 2026 cari hesap ekstresi ve faturaları.", "source_type": "archive"},
        ]
        pruned_beton = prune_supporting_citations(
            "Artı Beton fatura ve kayıtlarını listele",
            "Artı Beton kayıtları Arti_Beton_Cari_Ekstre.pdf belgesinde yer almaktadır.",
            beton_cits,
            [{"doc_id": c["doc_id"], "file_name": c["file_name"], "file_path": c["file_path"], "text": c["snippet"]} for c in beton_cits],
        )
        assert [c["doc_id"] for c in pruned_beton] == [602]
    finally:
        vm.close()


def test_invoice_chunking_chunk_level_pruning_and_derived_calculations(tmp_path: Path):
    # 1. DocumentStructureService faturalarda adres/ünvan/vergi/toplam satırlarını ayrı HEADING olarak parçalamamalı
    dss = DocumentStructureService()
    assert dss.classify_line("MAHMUTBEY MAHALLESİ 2471 SOKAK NO 18")[0] == StructuralElementType.PARAGRAPH
    assert dss.classify_line("KOÇASLAN İNŞAAT SANAYİ VE TİCARET AŞ")[0] == StructuralElementType.PARAGRAPH
    assert dss.classify_line("GÜNEŞLİ VERGİ DAİRESİ")[0] == StructuralElementType.PARAGRAPH
    assert dss.classify_line("HESAPLANAN KDV")[0] == StructuralElementType.PARAGRAPH

    # 2. prune_supporting_citations parça düzeyinde adres parçasını eleyip tutar parçasını korumalı, geoteknik raporu elemeli
    inv1_addr = "Mahmutbey Mahallesi 2471.Sokak No:"
    inv1_amt = "Bilce Tekstil Hakediş Faturası GIB2021000000002 — Matrah: 363.606,50 TL, KDV: 65.449,17 TL, Ödenecek Tutar: 429.055,67 TL"
    inv2_amt = "Bilce Tekstil Hakediş Faturası GIB2021000000004 — Ödenecek Tutar: 77.230,02 TL"
    geo_txt = "01_RAPOR_BİLcE_ Geoteknik Rapor — İksa deplasman 12,4 mm ve eğilme momenti 145 kNm."

    cits = [
        {"doc_id": 2613, "chunk_index": 0, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "snippet": inv1_addr, "source_type": "archive"},
        {"doc_id": 2613, "chunk_index": 3, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "snippet": inv1_amt, "source_type": "archive"},
        {"doc_id": 2616, "chunk_index": 2, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "snippet": inv2_amt, "source_type": "archive"},
        {"doc_id": 2593, "chunk_index": 4, "file_name": "01_RAPOR_BİLcE_.pdf", "snippet": geo_txt, "source_type": "archive"},
    ]
    evs = [
        {"doc_id": 2613, "chunk_index": 0, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "text": inv1_addr},
        {"doc_id": 2613, "chunk_index": 3, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "text": inv1_amt},
        {"doc_id": 2616, "chunk_index": 2, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "text": inv2_amt},
        {"doc_id": 2593, "chunk_index": 4, "file_name": "01_RAPOR_BİLcE_.pdf", "text": geo_txt},
    ]
    answer_txt = (
        "Bilce Tekstil hakediş faturaları:\n"
        "- `GIB2021000000002 29.03.21 Koçaslan.pdf`: 429.055,67 TL\n"
        "- `GIB2021000000004 12.04.21 Koçaslan.pdf`: 77.230,02 TL\n"
        "Toplam hakediş tutarı 506.285,69 TL'dir. Bu iki fatura dışında başka bir hakediş faturası bulunmamaktadır."
    )
    pruned = prune_supporting_citations(
        "Bilce Tekstil hakediş toplamı nedir?",
        answer_txt,
        cits,
        evs,
    )
    kept_pairs = {(c["doc_id"], c["chunk_index"]) for c in pruned}
    assert (2613, 0) not in kept_pairs
    assert (2593, 4) not in kept_pairs
    assert kept_pairs == {(2613, 3), (2616, 2)}

    # 3. 'Bu iki fatura dışında başka bir hakediş faturası bulunmamaktadır' sahte çelişki üretmemeli
    assert detect_contradicted_missing_info_claims(answer_txt, evs, "Bilce Tekstil hakediş toplamı nedir?") == []

    # 4. stream_run içinde türetilen toplam (506.285,69 TL) calculations kaydına yazılmalı ve numeric_verified=True olmalı
    holder: dict[str, int] = {}

    def _inv_handler(prompt: str, step_no: int) -> str:
        if step_no == 1:
            return json.dumps({"tool": "read_archive_document", "args": {"doc_id": holder["d1"]}}, ensure_ascii=False)
        if step_no == 2:
            return json.dumps({"tool": "read_archive_document", "args": {"doc_id": holder["d2"]}}, ensure_ascii=False)
        return answer_txt

    vm, archive_dir = _make_vm(tmp_path, handler=_inv_handler)
    try:
        d1, _, _ = _seed_doc(vm, archive_dir, rel_path="Bilce/GIB2021000000002 29.03.21 Koçaslan.pdf", chunks_text=[inv1_amt])
        d2, _, _ = _seed_doc(vm, archive_dir, rel_path="Bilce/GIB2021000000004 12.04.21 Koçaslan.pdf", chunks_text=[inv2_amt])
        holder["d1"] = d1
        holder["d2"] = d2
        events = list(
            vm.query_vm.assistant_service.stream_run(
                question="Bilce Tekstil hakediş toplamı nedir?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        assert done["coverage"]["numeric_verified"] is True
        assert any("506285.69" in str(c.get("result") or "") for c in done["calculations"])
        assert not any("kayıt bulunamadığını" in w.lower() for w in done["warnings"])
    finally:
        vm.close()


def test_incomplete_scan_and_offtopic_guard_blocks_verified_absence(tmp_path: Path):
    # 1. verify_answer_claims(search_incomplete=True) mutlak yokluk ifadesini yakalamalı
    rep_inc = verify_answer_claims(
        "İstenen belge arşivde bulunmamaktadır.",
        [{"source_type": "archive", "doc_id": 1, "file_name": "ornek.pdf", "text": "Farklı proje içeriği."}],
        question="Artı Beton faturası var mı?",
        search_incomplete=True,
    )
    assert rep_inc.verified is False
    assert rep_inc.semantic_verified is False
    assert rep_inc.warnings

    # 2. find_archive_documents limit kesmesinde (len == limit) mutlak yokluk yanıtı partial + verified=False olmalı
    def _find_limit_handler(prompt: str, step_no: int) -> str:
        if step_no == 1:
            return json.dumps({"tool": "find_archive_documents", "args": {"query": "Ayazağa", "limit": 2}}, ensure_ascii=False)
        return "RAMS Ayazağa İGB ve personel dosyaları arşiv kayıtlarında bulunmamaktadır."

    vm, archive_dir = _make_vm(tmp_path, handler=_find_limit_handler)
    try:
        _seed_doc(vm, archive_dir, rel_path="RAMS/7304_Ayazaga_Sondaj_Raporu_V01.pdf", chunks_text=["Ayazağa sondaj raporu V01."])
        _seed_doc(vm, archive_dir, rel_path="RAMS/7304_Ayazaga_Sondaj_Raporu_V02.pdf", chunks_text=["Ayazağa sondaj raporu V02."])
        _seed_doc(vm, archive_dir, rel_path="RAMS/7304_Ayazaga_Veri_Raporu_V03.pdf", chunks_text=["Ayazağa veri raporu V03."])

        events = list(
            vm.query_vm.assistant_service.stream_run(
                question="RAMS Ayazağa İGB ve personel dosyaları var mı?",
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
        assert any("mutlak yokluk" in w.lower() or "sınırlı" in w.lower() for w in done["warnings"])

        # 3. Konu dışı sondaj kanıtıyla limit kesilmeden bile mutlak yokluk verified=True dönememeli
        def _offtopic_only_handler(prompt: str, step_no: int) -> str:
            if step_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Ayazağa sondaj"}}, ensure_ascii=False)
            return "RAMS Ayazağa İGB ve personel dosyaları arşivde bulunmamaktadır."

        vm.engine.provider = _ScriptedLocalProvider(_offtopic_only_handler)
        events_ot = list(
            vm.query_vm.assistant_service.stream_run(
                question="RAMS Ayazağa İGB ve personel dosyaları var mı?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_ot = next(e["payload"] for e in events_ot if e["type"] == "done")
        assert done_ot["status"] == "partial"
        assert done_ot["coverage"]["verified"] is False
    finally:
        vm.close()
