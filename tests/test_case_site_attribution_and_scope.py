"""Kişi/dava/şantiye aidiyet doğrulaması, klasör metaverisi, kapsam uyarısı ve sıra referansı regresyon testleri."""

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
)
from services.answer_validation import (
    answer_indicates_missing_info,
    detect_polarity_inversions,
    prune_supporting_citations,
    verify_answer_claims,
    verify_question_grounding,
)
from services.archive_review_service import LookupBudget
from services.conversation_context_service import ConversationContextService
from services.response_contract import finalize_contract_fields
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
    text: str,
    category: FileCategory = FileCategory.PDF,
    page_count: int = 1,
) -> tuple[int, int, str]:
    fp = (root_dir / rel_path).resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(text, encoding="utf-8")
    sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    rec = FileInventoryRecord(
        path=str(fp),
        name=fp.name,
        extension=fp.suffix.lower() or ".pdf",
        category=category,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 11, 26, 10, 0, 0).isoformat(),
        sha256=sha,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="test",
        page_or_sheet_count=page_count,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text=text,
        char_start=0,
        char_end=len(text),
        page_number=1,
        section_title="Sayfa 1",
    )
    doc_id = vm.engine.catalog.upsert_document(rec, [chunk], [])
    ver = vm.engine.catalog.get_searchable_document_version(doc_id)
    ver_id = int(ver["id"]) if ver else 0
    return doc_id, ver_id, sha


def _make_vm(tmp_path: Path, handler=None) -> tuple[MainViewModel, Path]:
    archive_dir = (tmp_path / "archive").resolve()
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=(tmp_path / "test_case_site.db").resolve(),
        defer_vector_connect=True,
    )
    if handler is not None:
        vm.engine.provider = _ScriptedLocalProvider(handler)
    return vm, archive_dir


def test_read_and_search_archive_expose_folder_path_scope_and_dedup_sha256(tmp_path: Path):
    vm, archive_dir = _make_vm(tmp_path)
    try:
        tender_text = (
            "Form No.2 - Teklif Sahibinin Dava Geçmişi Beyanı: "
            "Davacı Hasan Yazar hakkında Bakırköy 3. İş Mahkemesi nezdinde devam eden iş davası bildirimi."
        )
        assert len(tender_text) < 1000
        tender_id, tender_ver, tender_sha = _seed_doc(
            vm,
            archive_dir,
            rel_path="İhale/Dilovası Antrepo/teklif sahibinin dava geçmişi.docx",
            text=tender_text,
            category=FileCategory.WORD,
            page_count=1,
        )

        sgk_text = (
            "İŞVEREN ADRESİ: MAHMUTBEY MAH. 2471. SK. No:18/11 BAĞCILAR/İSTANBUL\n"
            "Çatalca SGM Hizmet Fişi — Göktürk İnter Yapı Merkez Şantiyesi kapanış tarihi 15.04.2025."
        )
        sgk1_id, sgk1_ver, sgk_sha = _seed_doc(
            vm,
            archive_dir,
            rel_path="Güncel Projeler/1 AAPASİF/Göktürk - İnter Yapı/SGK/Merkez/hizmet_1.pdf",
            text=sgk_text,
        )
        sgk2_id, sgk2_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Güncel Projeler/1 AAPASİF/Göktürk - İnter Yapı/SGK/Mika/hizmet_2.pdf",
            text=sgk_text,
        )
        sgk3_id, sgk3_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Güncel Projeler/1 AAPASİF/Göktürk - İnter Yapı/SGK/Taşkınlar/hizmet_3.pdf",
            text=sgk_text,
        )

        asst = vm.query_vm.assistant_service
        ev_entries: list[dict[str, Any]] = []
        srcs: list[dict[str, Any]] = []
        seen: set[str] = set()
        read_out, _, _ = asst._run_tool(
            "read_archive_document",
            {"doc_id": tender_id},
            False,
            True,
            srcs,
            seen,
            [],
            [],
            evidence_entries=ev_entries,
            question="hasan yazar dava dosyasını özetlermisin",
        )
        assert "klasör=" in read_out
        assert "Dilovası Antrepo" in read_out
        assert "karakter" in read_out
        assert "kısa" in read_out.lower()
        assert ev_entries[0].get("file_path")
        assert ev_entries[0].get("sha256") == tender_sha

        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(
                doc_id=sgk1_id,
                file_path=str((archive_dir / "Güncel Projeler/1 AAPASİF/Göktürk - İnter Yapı/SGK/Merkez/hizmet_1.pdf").resolve()),
                file_name="hizmet_1.pdf",
                chunk_id=1,
                chunk_index=0,
                score=0.9,
                search_source="fts5",
                snippet=sgk_text,
                page_number=1,
                version_id=sgk1_ver,
            ),
            SearchHit(
                doc_id=sgk2_id,
                file_path=str((archive_dir / "Güncel Projeler/1 AAPASİF/Göktürk - İnter Yapı/SGK/Mika/hizmet_2.pdf").resolve()),
                file_name="hizmet_2.pdf",
                chunk_id=2,
                chunk_index=0,
                score=0.88,
                search_source="fts5",
                snippet=sgk_text,
                page_number=1,
                version_id=sgk2_ver,
            ),
            SearchHit(
                doc_id=sgk3_id,
                file_path=str((archive_dir / "Güncel Projeler/1 AAPASİF/Göktürk - İnter Yapı/SGK/Taşkınlar/hizmet_3.pdf").resolve()),
                file_name="hizmet_3.pdf",
                chunk_id=3,
                chunk_index=0,
                score=0.86,
                search_source="fts5",
                snippet=sgk_text,
                page_number=1,
                version_id=sgk3_ver,
            ),
        ]

        search_ev: list[dict[str, Any]] = []
        search_srcs: list[dict[str, Any]] = []
        budget = LookupBudget(max_calls=12, max_seconds=120)
        search_out, _, _ = asst._run_tool(
            "search_archive",
            {"query": "Bağcılar Mahmutbey sgk"},
            False,
            True,
            search_srcs,
            set(),
            [],
            [],
            evidence_entries=search_ev,
            question="Bağcılar - Talu Tekstil şantiyesinde sgk dosyası hangi tarihte kapandı",
            archive_budget=budget,
        )
        assert "Göktürk - İnter Yapı" in search_out
        assert "Kopya konumları" in search_out
        assert sgk_sha[:12] in search_out
        assert len(budget.shown_hits) == 1
        assert len(search_ev) == 1
        assert search_ev[0].get("file_path")
        assert search_ev[0].get("sha256") == sgk_sha
    finally:
        vm.close()


def test_case_and_person_attribution_rejects_wrong_davalar_folder_and_court(tmp_path: Path):
    vm, archive_dir = _make_vm(tmp_path)
    try:
        ali_text = (
            "T.C. BAKIRKÖY 12. İŞ MAHKEMESİ 2026/149 Esas.\n"
            "Davacı vekili geldi. Davacı işyerinde operatör olarak çalışmıştır.\n"
            "Bilirkişi raporu henüz düzenlenmemiştir."
        )
        ali_id, ali_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="DAVALAR/Ali Beyazit/1. duruşma 26.11.2026/evrak_15141518760 (1).udf.pdf",
            text=ali_text,
        )

        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(
                doc_id=ali_id,
                file_path=str((archive_dir / "DAVALAR/Ali Beyazit/1. duruşma 26.11.2026/evrak_15141518760 (1).udf.pdf").resolve()),
                file_name="evrak_15141518760 (1).udf.pdf",
                chunk_id=10,
                chunk_index=0,
                score=0.95,
                search_source="fts5",
                snippet=ali_text,
                page_number=1,
                version_id=ali_ver,
            )
        ]

        asst = vm.query_vm.assistant_service
        ev_list: list[dict[str, Any]] = []
        src_list: list[dict[str, Any]] = []
        s_out, _, _ = asst._run_tool(
            "search_archive",
            {"query": "bilirkişi raporu"},
            False,
            True,
            src_list,
            set(),
            [],
            [],
            evidence_entries=ev_list,
            question="hasan yazar davasında bilirkişi raporu düzenlendi mi",
        )
        assert "FARKLI TARAF" in s_out.upper() or "DAVALAR" in s_out.upper()
        assert src_list == []
        assert ev_list == []

        r_out, r_new, _ = asst._run_tool(
            "read_archive_document",
            {"doc_id": ali_id},
            False,
            True,
            src_list,
            set(),
            [],
            [],
            evidence_entries=ev_list,
            question="hasan yazar davasında bilirkişi raporu düzenlendi mi",
        )
        assert "REDDEDİLDİ" in r_out.upper()
        assert r_new == []
        assert ev_list == []

        wrong_ev = [
            {
                "source_type": "archive",
                "doc_id": ali_id,
                "file_name": "evrak_15141518760 (1).udf.pdf",
                "file_path": r"D:\GENEL-İZ\iz\DAVALAR\Ali Beyazit\1. duruşma 26.11.2026\evrak_15141518760 (1).udf.pdf",
                "text": ali_text,
            },
            {
                "source_type": "archive",
                "doc_id": 8267,
                "file_name": "teklif sahibinin dava geçmişi.docx",
                "file_path": r"D:\İhale\teklif sahibinin dava geçmişi.docx",
                "text": "Form No.2: Hasan Yazar, Bakırköy 3. İş Mahkemesi davası.",
            },
        ]
        bad_report = verify_answer_claims(
            "Hasan Yazar'ın Bakırköy 12. İş Mahkemesi 2026/149 Esas davasında bilirkişi raporu düzenlenmemiştir.",
            wrong_ev,
            knowledge_type="archive",
            question="daavada bilir kişi raporu düzenlendimi",
        )
        assert bad_report.verified is False
        assert bad_report.semantic_verified is False
        assert bad_report.attribution_errors

        grounding_bad = verify_question_grounding(
            "hasan yazar davasında davalıları listele",
            "Hasan Yazar'ın Bakırköy 12. İş Mahkemesi davasında davalı RYS ve SONAR firmalarıdır.",
            wrong_ev,
            knowledge_type="archive",
        )
        assert grounding_bad["applicable"] is True
        assert grounding_bad["all_verified"] is False

        honest_report = verify_answer_claims(
            "evrak_15141518760 (1).udf.pdf belgesi Ali Beyazit'e ait olup Hasan Yazar'a ait değildir; "
            "Hasan Yazar'ın Bakırköy 3. İş Mahkemesi dosyası arşivde bulunmamaktadır.",
            wrong_ev,
            knowledge_type="archive",
            question="hasan yazar davasında bilirkişi raporu düzenlendi mi",
        )
        assert honest_report.attribution_errors == []

        noisy_cits = [
            {"doc_id": ali_id, "file_name": "evrak_15141518760 (1).udf.pdf", "file_path": r"D:\GENEL-İZ\iz\DAVALAR\Ali Beyazit\evrak.pdf", "source_type": "archive"},
            {"doc_id": 8579, "file_name": "Bakırköy Geoteknik Raporu.pdf", "file_path": r"D:\Projeler\Bakırköy Geoteknik Raporu.pdf", "source_type": "archive"},
            {"doc_id": 779, "file_name": "Alibeyköy_Mazot_Metraj.xlsx", "file_path": r"D:\Projeler\Alibeyköy\Alibeyköy_Mazot_Metraj.xlsx", "source_type": "archive"},
            {"doc_id": 3468, "file_name": "2015_Beykoz_Maas_Dekontu.pdf", "file_path": r"D:\Muhasebe\2015_Beykoz_Maas_Dekontu.pdf", "source_type": "archive"},
            {"doc_id": 8267, "file_name": "teklif sahibinin dava geçmişi.docx", "file_path": r"D:\İhale\teklif sahibinin dava geçmişi.docx", "source_type": "archive"},
        ]
        pruned = prune_supporting_citations(
            "hasan yazar davasında davalıları listele",
            "Hasan Yazar'ın Bakırköy 3. İş Mahkemesi dosyası teklif sahibinin dava geçmişi.docx içinde yalnızca özet olarak yer almaktadır.",
            noisy_cits,
            wrong_ev,
        )
        kept_ids = {c["doc_id"] for c in pruned}
        assert ali_id not in kept_ids
        assert 8579 not in kept_ids
        assert 779 not in kept_ids
        assert 3468 not in kept_ids
        assert 8267 in kept_ids
    finally:
        vm.close()


def test_short_tender_form_scope_warning_even_when_whole_abstained_and_no_web_false_positive(tmp_path: Path):
    tender_text = (
        "Form No.2 Teklif Sahibinin Dava Geçmişi: Hasan Yazar — Bakırköy 3. İş Mahkemesi."
    )
    assert len(tender_text) < 1000
    seeded_holder = {"doc_id": 1}

    def _honest_handler(prompt: str, step_no: int) -> str:
        if step_no == 1:
            return json.dumps(
                {"tool": "read_archive_document", "args": {"doc_id": seeded_holder["doc_id"]}},
                ensure_ascii=False,
            )
        return (
            "Hasan Yazar hakkında yalnızca kısa ihale beyanı (Form No.2) bulundu. "
            "Bakırköy 3. İş Mahkemesi tam dava dosyası arşivde bulunmamaktadır."
        )

    vm, archive_dir = _make_vm(tmp_path, handler=_honest_handler)
    try:
        seeded_id, _, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="İhale/teklif sahibinin dava geçmişi.docx",
            text=tender_text,
            category=FileCategory.WORD,
        )
        seeded_holder["doc_id"] = seeded_id
        honest_ans = (
            "Hasan Yazar hakkında yalnızca kısa ihale beyanı (Form No.2) bulundu. "
            "Bakırköy 3. İş Mahkemesi tam dava dosyası arşivde bulunmamaktadır."
        )
        assert answer_indicates_missing_info(honest_ans) is True

        events = list(
            vm.query_vm.assistant_service.stream_run(
                question="hasan yazar dava dosyasını özetlermisin",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done = [e["payload"] for e in events if e.get("type") == "done"][-1]
        assert any("kısa ihale/dava özeti formu" in w.lower() for w in done["warnings"])
        assert done["coverage"]["missing_evidence"] is True
        assert done["coverage"]["verified"] is False
        assert done["coverage"]["response_tier"] in {"partial", "failed"}

        # Yalnız Form No.2 varken kapsam abartısı, kaynaksız 'formen' notu ve citations dışı belge/doc_id reddedilmeli
        tender_only_ev = [
            {
                "source_type": "archive",
                "doc_id": 8267,
                "file_name": "teklif sahibinin dava geçmişi.docx",
                "file_path": r"D:\İhale\Dilovası Antrepo\teklif sahibinin dava geçmişi.docx",
                "text": tender_text,
            }
        ]
        tender_cits = [
            {
                "source_type": "archive",
                "doc_id": 8267,
                "file_name": "teklif sahibinin dava geçmişi.docx",
                "file_path": r"D:\İhale\Dilovası Antrepo\teklif sahibinin dava geçmişi.docx",
            }
        ]
        exag_rep = verify_answer_claims(
            "Hasan Yazar Dava Dosyası Özeti: Dava dosyasına ulaşılmıştır. Davacı şantiyede formen olarak çalışmıştır.",
            tender_only_ev,
            knowledge_type="archive",
            question="hasan yazar dava dosyasını özetlermisin",
            citations=tender_cits,
        )
        assert exag_rep.verified is False
        assert exag_rep.attribution_errors
        assert any("kapsam" in e.lower() or "form no.2" in e.lower() for e in exag_rep.attribution_errors)
        assert any("formen" in e.lower() for e in exag_rep.attribution_errors)

        uncited_rep = verify_answer_claims(
            "Hasan Yazar Dava Dosyası Özeti (doc_id=3946, gizli_tutanak.pdf): Dava dosyasına ulaşılmıştır.",
            tender_only_ev,
            knowledge_type="archive",
            question="hasan yazar dava dosyasını özetlermisin",
            citations=tender_cits,
        )
        assert uncited_rep.verified is False
        assert uncited_rep.attribution_errors
        assert any("3946" in e for e in uncited_rep.attribution_errors)
        assert any("gizli_tutanak.pdf" in e for e in uncited_rep.attribution_errors)

        honest_form_rep = verify_answer_claims(
            "Hasan Yazar hakkında yalnızca teklif sahibinin dava geçmişi.docx (Form No.2, doc_id=8267) ihale özet formu bulundu; "
            "tam dava dosyası arşivde bulunmamaktadır.",
            tender_only_ev,
            knowledge_type="archive",
            question="hasan yazar dava dosyasını özetlermisin",
            citations=tender_cits,
        )
        assert honest_form_rep.attribution_errors == []

        # Dava/davalı/bilirkişi sorusunda maaş dekontu, hakediş veya metraj/mazot belgesinden dolaylı çıkarım reddedilmeli
        indirect_ev = [
            {
                "source_type": "archive",
                "doc_id": 3468,
                "file_name": "2015_Beykoz_Maas_Dekontu.pdf",
                "file_path": r"D:\Muhasebe\2015_Beykoz_Maas_Dekontu.pdf",
                "text": "2015 Beykoz şantiyesi RYS İnşaat maaş ödeme dekontu.",
            },
            {
                "source_type": "archive",
                "doc_id": 1220,
                "file_name": "2016_Atakoy_SONAR_Hakedis.xlsx",
                "file_path": r"D:\Hakediş\2016_Atakoy_SONAR_Hakedis.xlsx",
                "text": "Ataköy SONAR Mühendislik hakediş icmali.",
            },
            {
                "source_type": "archive",
                "doc_id": 779,
                "file_name": "Alibeykoy_Mazot_Metraj.xlsx",
                "file_path": r"D:\Şantiyeler\Alibeyköy\Alibeykoy_Mazot_Metraj.xlsx",
                "text": "Alibeyköy Zambak şantiyesi mazot ve metraj takip tablosu.",
            },
        ]
        rep_dekont = verify_answer_claims(
            "Hasan Yazar davasında 2015 Beykoz maaş dekontu ve hakediş kayıtlarına göre davalılar RYS ve SONAR'dır.",
            indirect_ev,
            knowledge_type="archive",
            question="hasan yazar davasında davalıları listele",
        )
        assert rep_dekont.verified is False
        assert rep_dekont.attribution_errors

        rep_hidden_indirect = verify_answer_claims(
            "Hasan Yazar davasında davalılar RYS İnşaat ve SONAR Mühendislik firmalarıdır.",
            indirect_ev,
            knowledge_type="archive",
            question="hasan yazar davasında davalıları listele",
        )
        assert rep_hidden_indirect.verified is False
        assert rep_hidden_indirect.attribution_errors

        rep_mazot = verify_answer_claims(
            "Bilirkişi incelemesine göre Alibeyköy Zambak şantiyesi mazot ve metraj tablosu üzerinden tespit yapılmıştır.",
            indirect_ev,
            knowledge_type="archive",
            question="daavada bilir kişi raporu düzenlendimi",
        )
        assert rep_mazot.verified is False
        assert rep_mazot.attribution_errors
    finally:
        vm.close()

    # Yalnız web kanıtlı (arşiv kanıtı boş) dava sorusunda kısa form uyarısı yanlış pozitifi olmamalı
    def _web_only_handler(prompt: str, step_no: int) -> str:
        if step_no == 1:
            return json.dumps({"tool": "web_search", "args": {"query": "iş mahkemesi dava süreci"}}, ensure_ascii=False)
        return "İş mahkemesi dava sürecinde ön inceleme ve tahkikat aşamaları uygulanır."

    vm_web, _ = _make_vm(tmp_path / "web_case", handler=_web_only_handler)
    try:
        vm_web.query_vm.assistant_service.web_search.search_and_extract_with_status = lambda queries, **kw: {
            "status": "ok",
            "items": [
                {
                    "title": "İş Mahkemesi Rehberi",
                    "url": "https://example.test/is-mahkemesi",
                    "excerpt": "İş mahkemesi dava sürecinde ön inceleme ve tahkikat aşamaları uygulanır.",
                    "source_type": "web",
                }
            ],
            "error": "",
        }
        web_events = list(
            vm_web.query_vm.assistant_service.stream_run(
                question="internetten iş mahkemesi dava süreci nedir",
                prefer_cloud=False,
                allow_web_search=True,
                allow_archive_search=False,
            )
        )
        web_done = [e["payload"] for e in web_events if e.get("type") == "done"][-1]
        assert not any("kısa ihale/dava özeti formu" in w.lower() for w in web_done["warnings"])
    finally:
        vm_web.close()


def test_procedural_completion_contradictions_and_negation_guard():
    minute_text = (
        "Davacı tanığı İBRAHİM ÇAPAR'ın beyanını alınması Osmaniye'ye yazılan tailmata cevap yok. "
        "UYAP'tan yapılan kontrolde 27/01/2027 tarihine bırakıldığı görüldü.\n"
        "GEREĞİ DÜŞÜNÜLDÜ: 1-Talimatın dönüşünün beklenmesine karar verildi."
    )
    ev = [
        {
            "source_type": "archive",
            "doc_id": 3946,
            "file_name": "tutanak.pdf",
            "file_path": r"D:\GENEL-İZ\iz\DAVALAR\Ali Beyazit\tutanak.pdf",
            "text": minute_text,
        }
    ]

    pol_errs = detect_polarity_inversions("Tanık Dinlemeleri Tamamlandı.", minute_text)
    assert pol_errs

    bad_rep = verify_answer_claims(
        "Son duruşma kararları:\n- **Tanık Dinlemeleri Tamamlandı:** Tanık dinleme aşaması sonuçlandı.",
        ev,
        knowledge_type="archive",
        question="Ali Beyazit davada son duruşmada hangi kararlar alındı",
    )
    assert bad_rep.verified is False
    assert bad_rep.polarity_errors

    good_rep = verify_answer_claims(
        "Son duruşmada:\n- Tanık dinlemeleri tamamlanmadı; Osmaniye'ye yazılan talimata cevap beklenmektedir ve duruşma 27/01/2027 tarihine bırakılmıştır.",
        ev,
        knowledge_type="archive",
        question="Ali Beyazit davada son duruşmada hangi kararlar alındı",
    )
    assert good_rep.polarity_errors == []


def test_context_service_lowercase_person_numbered_list_and_unverified_carryover(tmp_path: Path):
    vm, archive_dir = _make_vm(tmp_path)
    try:
        talu_id, talu_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Projeler/Bağcılar - Talu Tekstil/Zemin_Etud.pdf",
            text="Bağcılar - Talu Tekstil (Mahmutbey Mah. 2201 Ada 12 Parsel) zemin etüt raporu.",
        )
        ali_id, ali_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="DAVALAR/Ali Beyazit/evrak.pdf",
            text="Bakırköy 12. İş Mahkemesi 2026/149 Esas.",
        )

        ctx_svc = ConversationContextService(vm.engine.catalog)

        # 1. Küçük harfli kişi ve başarısız/yanlış taraf atıflarının sonraki tura devredilmemesi
        case_history_msgs = [
            {"id": 1, "role": "user", "content": "hasan yazar dava dosyasını özetlermisin"},
            {
                "id": 2,
                "role": "assistant",
                "content": "Teklif sahibinin dava geçmişi formunda Bakırköy 3. İş Mahkemesi belirtilmiştir.",
                "status": "partial",
                "coverage": {"verified": False, "response_tier": "partial"},
                "citations": [
                    {"doc_id": ali_id, "file_name": "evrak.pdf", "file_path": str((archive_dir / "DAVALAR/Ali Beyazit/evrak.pdf").resolve()), "version_id": ali_ver},
                    {"doc_id": 8267, "file_name": "teklif.docx", "file_path": r"D:\İhale\teklif.docx"},
                ],
            },
        ]
        prep_case = ctx_svc.prepare(
            session_id="sess-case",
            current_query="daavada bilir kişi raporu düzenlendimi",
            prior_messages=case_history_msgs,
            resolve_archive_names=False,
        )
        ents = prep_case.session_summary["entities"]
        assert any("Hasan Yazar" in p["value"] for p in ents["person_history"])
        assert "Hasan Yazar" in prep_case.context_used["resolved_persons"]
        assert ali_id in prep_case.excluded_doc_ids
        assert 8267 not in prep_case.prior_doc_ids
        asst_san = [m for m in prep_case.sanitized_history if m["role"] == "assistant"][0]["content"]
        assert "klasör=" in asst_san

        # 2. Numaralı liste referansı ("5. maddedeki şantiyede...") -> Bağcılar - Talu Tekstil + doc_id
        site_msgs = [
            {"id": 10, "role": "user", "content": "bana bağcılardaki şantiyeleri listele."},
            {
                "id": 11,
                "role": "assistant",
                "content": (
                    "Bağcılar'daki şantiyeler:\n"
                    "1. Bağcılar - Örnek A\n"
                    "2. Bağcılar - Örnek B\n"
                    "3. Bağcılar - Örnek C\n"
                    "4. Bağcılar - Örnek D\n"
                    "5. **Bağcılar - Talu Tekstil** (Mahmutbey Mah. 2201 Ada 12 Parsel)"
                ),
                "status": "completed",
                "coverage": {"verified": True, "response_tier": "verified"},
                "citations": [
                    {
                        "doc_id": talu_id,
                        "file_name": "Zemin_Etud.pdf",
                        "file_path": str((archive_dir / "Projeler/Bağcılar - Talu Tekstil/Zemin_Etud.pdf").resolve()),
                        "version_id": talu_ver,
                    }
                ],
            },
        ]
        prep_site = ctx_svc.prepare(
            session_id="sess-site",
            current_query="5. maddedeki şantiyede sgk dosyası hangi tarihrte kapandı",
            prior_messages=site_msgs,
            resolve_archive_names=False,
        )
        assert prep_site.context_used["applied"] is True
        assert "Talu Tekstil" in prep_site.resolved_query
        assert prep_site.context_used["active_place"] == "Bağcılar - Talu Tekstil"
        assert talu_id in prep_site.target_doc_ids

        # Küçük harfli şantiye/SGK sorgusunda (prepared_context ile) verify_question_grounding applicable=True ve yanlış atıfta all_verified=False dönmeli
        wrong_sgk_ev = [
            {
                "source_type": "archive",
                "doc_id": 9352,
                "file_name": "VergiBorcuYoktur.pdf",
                "file_path": r"D:\Güncel Projeler\1 AAPASİF\Göktürk - İnter Yapı\SGK\Merkez\VergiBorcuYoktur.pdf",
                "text": (
                    "İŞVEREN ADRESİ: MAHMUTBEY MAH. 2471. SK. No:18/11 BAĞCILAR/İSTANBUL\n"
                    "Göktürk - İnter Yapı Merkez Şantiyesi SGK kapanış tarihi: 15.04.2025."
                ),
            }
        ]
        grounding_site = verify_question_grounding(
            "5. maddedeki şantiyede sgk dosyası hangi tarihrte kapandı",
            "Bağcılar - Talu Tekstil şantiyesinde SGK dosyası 15.04.2025 tarihinde kapanmıştır.",
            wrong_sgk_ev,
            knowledge_type="archive",
            prepared_context=prep_site,
        )
        assert grounding_site["applicable"] is True
        assert grounding_site["all_verified"] is False

        # Arşiv aramasının Talu Tekstil terimini içerdiğini doğrula
        captured_queries: list[str] = []

        def _capture_search(q: str, top_k: int = 10, rrf_k: int = 60):
            captured_queries.append(q)
            return []

        vm.engine.search_hybrid_rrf = _capture_search
        vm.query_vm.assistant_service._run_tool(
            "search_archive",
            {"query": "Bağcılar Mahmutbey sgk"},
            False,
            True,
            [],
            set(),
            [],
            [],
            question="5. maddedeki şantiyede sgk dosyası hangi tarihrte kapandı",
            prepared_context=prep_site,
        )
        assert captured_queries
        assert "Talu Tekstil" in captured_queries[0]
    finally:
        vm.close()


def test_site_hq_address_separation_and_response_tier_sync(tmp_path: Path, monkeypatch):
    vm, archive_dir = _make_vm(tmp_path)
    try:
        wrong_site_ev = [
            {
                "source_type": "archive",
                "doc_id": 9352,
                "file_name": "VergiBorcuYoktur.pdf",
                "file_path": r"D:\Güncel Projeler\1 AAPASİF\Göktürk - İnter Yapı\SGK\Merkez\VergiBorcuYoktur.pdf",
                "text": (
                    "İŞVEREN ADRESİ: MAHMUTBEY MAH. 2471. SK. No:18/11 BAĞCILAR/İSTANBUL\n"
                    "Göktürk - İnter Yapı Merkez Şantiyesi SGK kapanış tarihi: 15.04.2025."
                ),
            }
        ]
        rep = verify_answer_claims(
            "Bağcılar - Talu Tekstil şantiyesinde SGK dosyası 15.04.2025 tarihinde kapanmıştır.",
            wrong_site_ev,
            knowledge_type="archive",
            question="Bağcılar - Talu Tekstil şantiyesinde sgk dosyası hangi tarihte kapandı",
        )
        assert rep.verified is False
        assert rep.semantic_verified is False
        assert rep.attribution_errors

        cits = [
            {
                "doc_id": 9352,
                "file_name": "VergiBorcuYoktur.pdf",
                "file_path": r"D:\Güncel Projeler\1 AAPASİF\Göktürk - İnter Yapı\SGK\Merkez\VergiBorcuYoktur.pdf",
                "source_type": "archive",
            }
        ]
        pruned = prune_supporting_citations(
            "Bağcılar - Talu Tekstil şantiyesinde sgk dosyası hangi tarihte kapandı",
            "Talu Tekstil şantiyesi için SGK kapanış belgesi bulunamadı.",
            cits,
            wrong_site_ev,
        )
        assert pruned == []

        # response_tier senkronizasyonu: contract["status"] / verified düşürülünce response_tier != "verified"
        contract = finalize_contract_fields(
            mode="assistant",
            knowledge_type="archive",
            answer_text="Örnek yanıt.",
            citations=[],
            verified=True,
        )
        contract["status"] = "partial"
        contract["coverage"]["verified"] = False
        vm.query_vm.assistant_service._sync_contract_response_tier(contract)
        assert contract["coverage"]["response_tier"] == "partial"

        talu_id, talu_ver, _ = _seed_doc(
            vm,
            archive_dir,
            rel_path="Projeler/Bağcılar - Talu Tekstil/ozet.pdf",
            text="Bağcılar - Talu Tekstil şantiyesi bilgi özeti.",
        )

        monkeypatch.setattr("services.general_assistant_service.LOOKUP_HITS", 36)
        # Gerçek stream_run içinde archive_budget.hits_limited simülasyonu (LOOKUP_HITS=36 üzeri sayfa)
        many_hits = [
            SearchHit(
                doc_id=talu_id,
                file_path=str((archive_dir / "Projeler/Bağcılar - Talu Tekstil/ozet.pdf").resolve()),
                file_name="ozet.pdf",
                chunk_id=100 + i,
                chunk_index=i,
                score=0.9 - i * 0.01,
                search_source="fts5",
                snippet=f"Bağcılar - Talu Tekstil kesit {i}",
                page_number=i + 1,
                version_id=talu_ver,
            )
            for i in range(42)
        ]
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: many_hits

        def _budget_handler(prompt: str, step_no: int) -> str:
            if step_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Talu Tekstil", "top_k": 24, "per_doc": 24}}, ensure_ascii=False)
            if step_no == 2:
                return json.dumps({"tool": "search_archive", "args": {"query": "Talu Tekstil", "top_k": 24, "per_doc": 24, "offset": 24}}, ensure_ascii=False)
            if step_no == 3:
                return json.dumps({"tool": "search_archive", "args": {"query": "Talu Tekstil devam"}}, ensure_ascii=False)
            return "Bağcılar - Talu Tekstil şantiyesi bilgi özeti."

        vm.engine.provider = _ScriptedLocalProvider(_budget_handler)
        ev_stream = list(
            vm.query_vm.assistant_service.stream_run(
                question="Bağcılar - Talu Tekstil şantiyesi hakkında özet bilgi ver",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_payload = [e["payload"] for e in ev_stream if e.get("type") == "done"][-1]
        assert done_payload["status"] == "partial"
        assert done_payload["coverage"]["verified"] is False
        assert done_payload["coverage"]["response_tier"] in {"partial", "failed"}
    finally:
        vm.close()
