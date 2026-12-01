"""YZ güdümlü araştırma, ek kaynak genişletme, Excel/FTS5 hızlı okuma ve Qdrant/doğrulama testleri.

Tüm testler yalnızca geçici `tmp_path` SQLite/Qdrant dizinlerinde çalışır;
canlı `work/iz-test-eg2.db` veya `work/iz-test-eg2.qdrant` dosyalarına dokunmaz.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from models.schemas import (
    ConfidentialityLevel,
    ExtractedCell,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.answer_validation import detect_person_profile_attribution_errors
from services.vector_store_service import VectorStoreService
from tests.test_general_research_routing_011 import (
    _ScriptedAssistantProvider,
    _stream_assistant_http,
)
from tests.test_multi_person_profile_010 import (
    _build_temp_app,
    _seed_excel_doc,
    _seed_text_doc,
)


def test_agent_prompt_hides_prefab_person_tool_and_exposes_pagination_and_table_tools(tmp_path: Path) -> None:
    _, main_vm, _ = _build_temp_app(tmp_path, db_name="prompt_tools.db")
    asst = main_vm.query_vm.assistant_service

    prompt_normal = asst._build_agent_prompt(
        question="Enes Alkan kimdir?",
        history=[],
        allow_web_search=True,
        allow_archive_search=True,
    )
    assert "research_person_profiles" not in prompt_normal
    assert "search_archive" in prompt_normal
    assert "per_doc" in prompt_normal
    assert "offset" in prompt_normal
    assert "search_archive_tables" in prompt_normal
    assert "read_archive_document" in prompt_normal
    assert "12000" in prompt_normal
    assert "36000" in prompt_normal
    assert "Belgede sorulan niceliğin doğrudan değeri veya açık karşılığı" in prompt_normal
    assert "[SON ADIM — ARAÇ ÇAĞIRMA, NİHAİ YANITI YAZ]" not in prompt_normal

    prompt_final = asst._build_agent_prompt(
        question="Enes Alkan kimdir?",
        history=[{"role": "ARAÇ SONUCU (search_archive)", "content": "1 sonuç"}],
        allow_web_search=False,
        allow_archive_search=True,
        final_synthesis_only=True,
    )
    assert "[SON ADIM — ARAÇ ÇAĞIRMA, NİHAİ YANITI YAZ]" in prompt_final


def test_yz_self_orchestrates_enes_alkan_tc_expansion_across_steps(tmp_path: Path) -> None:
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="enes_orch.db")
    arch_dir = (tmp_path / "archive").resolve()

    # 1. belgede sadece ad ve ünvan var (T.C. yok)
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="saha_ekip_listesi.txt",
        pages=[(1, "Saha Ekip Listesi\nEnes Alkan — Jeofizik Mühendisi\nBirim: Zemin Etüt")],
        sha_tag="sha-enes-1",
        category=FileCategory.TEXT,
    )
    # 2. Excel tablosunda ise T.C. ve telefon bilgisi var
    _seed_excel_doc(
        catalog,
        arch_dir,
        file_name="personel_kimlik_rehberi.xlsx",
        sheet_name="Personel",
        rows=[
            [
                ("Ad Soyad", "Enes Alkan"),
                ("Görevi", "Jeofizik Mühendisi"),
                ("T.C. Kimlik No", "12345678902"),
                ("Telefon", "0532 111 22 33"),
            ]
        ],
        sha_tag="sha-enes-xlsx",
    )

    asst = main_vm.query_vm.assistant_service

    def _handler(prompt: str, call_no: int) -> str:
        assert "research_person_profiles" not in prompt
        if call_no == 1:
            return json.dumps(
                {"tool": "search_archive", "args": {"query": "Enes Alkan", "top_k": 24, "per_doc": 1}},
                ensure_ascii=False,
            )
        if call_no == 2:
            return json.dumps(
                {"tool": "search_archive_tables", "args": {"query": "Enes Alkan", "limit": 20}},
                ensure_ascii=False,
            )
        return (
            "### Enes Alkan Hakkında Bilgiler\n\n"
            "- **Ad Soyad:** Enes Alkan\n"
            "- **Görevi:** Jeofizik Mühendisi (`saha_ekip_listesi.txt`)\n"
            "- **T.C. Kimlik No:** 12345678902 (`personel_kimlik_rehberi.xlsx`)\n"
            "- **Telefon:** 0532 111 22 33 (`personel_kimlik_rehberi.xlsx`)"
        )

    provider = _ScriptedAssistantProvider(_handler)
    main_vm.engine.provider = provider
    asst.official_doc_service.set_llm_provider(provider, main_vm.engine.ollama)

    payload = _stream_assistant_http(
        client,
        question="Enes Alkan kimdir? T.C. ve telefon bilgilerini getir.",
        allow_web_search=False,
        allow_archive_search=True,
    )
    ans = payload["answer_text"]
    assert "12345678902" in ans
    assert "0532 111 22 33" in ans
    assert "Jeofizik Mühendisi" in ans
    assert payload.get("status") == "completed"
    assert (payload.get("coverage") or {}).get("verified") is True
    exec_tools = ((payload.get("coverage") or {}).get("execution_plan") or {}).get("executed_tools") or []
    assert "search_archive" in exec_tools
    assert "search_archive_tables" in exec_tools
    assert "research_person_profiles" not in exec_tools


def test_search_archive_respects_top_k_up_to_24_and_larger_snippet_budget(tmp_path: Path) -> None:
    _, main_vm, catalog = _build_temp_app(tmp_path, db_name="archive_expand.db")
    asst = main_vm.query_vm.assistant_service
    arch_dir = (tmp_path / "archive").resolve()

    pad = "İstanbulZemin proje teknik arşiv kayıt detayı ve saha kontrol notu. " * 10
    for i in range(1, 17):
        content = f"Enes Alkan proje görev kaydı #{i:02d}. {pad[:560]} OZEL_ISARET_{i:02d} tamamlandı."
        _seed_text_doc(
            catalog,
            arch_dir,
            file_name=f"enes_kayit_{i:02d}.txt",
            pages=[(1, content)],
            sha_tag=f"sha-exp-{i:02d}",
            category=FileCategory.TEXT,
        )

    sources: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    ev_entries: list[dict[str, Any]] = []
    meta_out: dict[str, Any] = {}

    res_text, new_srcs, _ = asst._run_tool(
        tool_name="search_archive",
        args={"query": "Enes Alkan", "top_k": 24, "per_doc": 1},
        allow_web_search=False,
        allow_archive_search=True,
        sources=sources,
        seen_source_keys=seen_keys,
        executed_scripts=[],
        created_pdfs=[],
        created_outputs=[],
        evidence_entries=ev_entries,
        tool_meta_out=meta_out,
    )
    assert len(new_srcs) == 16
    assert any("OZEL_ISARET_" in e["text"] for e in ev_entries), "Snippet 416 karakterde kesilmemeli"
    assert "gösterilen=16" in res_text

    # Sayfalama (offset) testi: ilk 8 ve sonraki 8 belge farklı olmalı
    res_p1, srcs_p1, _ = asst._run_tool(
        tool_name="search_archive",
        args={"query": "Enes Alkan", "top_k": 8, "per_doc": 1, "offset": 0},
        allow_web_search=False,
        allow_archive_search=True,
        sources=[],
        seen_source_keys=set(),
        executed_scripts=[],
        created_pdfs=[],
        created_outputs=[],
        evidence_entries=[],
    )
    res_p2, srcs_p2, _ = asst._run_tool(
        tool_name="search_archive",
        args={"query": "Enes Alkan", "top_k": 8, "per_doc": 1, "offset": 8},
        allow_web_search=False,
        allow_archive_search=True,
        sources=[],
        seen_source_keys=set(),
        executed_scripts=[],
        created_pdfs=[],
        created_outputs=[],
        evidence_entries=[],
    )
    assert len(srcs_p1) == 8
    assert len(srcs_p2) == 8
    ids_p1 = {s["doc_id"] for s in srcs_p1}
    ids_p2 = {s["doc_id"] for s in srcs_p2}
    assert ids_p1.isdisjoint(ids_p2)
    assert "offset=8" in res_p1 and "next_offset" in res_p1
    assert "offset=8" in res_p2 and "gösterilen=8" in res_p2


def test_qualifier_inspection_does_not_reject_person_queries_or_fake_ilce_namesakes(tmp_path: Path) -> None:
    _, main_vm, catalog = _build_temp_app(tmp_path, db_name="qualifier_fix.db")
    asst = main_vm.query_vm.assistant_service
    arch_dir = (tmp_path / "archive").resolve()

    doc_id, _ = _seed_text_doc(
        catalog,
        arch_dir,
        file_name="istanbulzemin_enes_alkan_sozlesme.txt",
        pages=[
            (
                1,
                "İstanbulZemin Personel Formu\n"
                "Ad Soyad: Enes Alkan\n"
                "İlçe: Beşiktaş\n"
                "Görev: Sondaj Mühendisi\n",
            )
        ],
        sha_tag="sha-qual-enes",
        category=FileCategory.TEXT,
    )
    doc_id_2, _ = _seed_text_doc(
        catalog,
        arch_dir,
        file_name="istanbulzemin_enes_alkan_puantaj.txt",
        pages=[
            (
                1,
                "İstanbulZemin Puantaj\n"
                "Ad Soyad: Enes Alkan\n"
                "İlçe: Kadıköy\n"
                "Görev: Sondaj Mühendisi\n",
            )
        ],
        sha_tag="sha-qual-enes-2",
        category=FileCategory.TEXT,
    )
    hits_enes = [
        SimpleNamespace(
            doc_id=doc_id,
            file_name="istanbulzemin_enes_alkan_sozlesme.txt",
            section_title="Sayfa 1",
            snippet="Ad Soyad: Enes Alkan\nİlçe: Beşiktaş\nGörev: Sondaj Mühendisi",
        ),
        SimpleNamespace(
            doc_id=doc_id_2,
            file_name="istanbulzemin_enes_alkan_puantaj.txt",
            section_title="Sayfa 1",
            snippet="Ad Soyad: Enes Alkan\nİlçe: Kadıköy\nGörev: Sondaj Mühendisi",
        ),
    ]
    for q in (
        "Enes Alkan kimdir?",
        "Enes Alkan TC kimlik no",
        "İstanbulZemin Enes Alkan iletişim bilgileri",
    ):
        kept, rejected_namesakes, ambiguous_candidates = asst._inspect_archive_hits_for_qualifier(
            hits_enes,
            query=q,
        )
        assert len(kept) == 2
        assert rejected_namesakes == [], f"Beklenmeyen red: {q} -> {rejected_namesakes}"
        assert ambiguous_candidates == [], f"Sahte adaş adayı: {q} -> {ambiguous_candidates}"

    # Adaş yapı ayrımı (Bayrampaşa Yeşil Cami vs Fatih Yeşil Cami) korunmaya devam etmeli
    yc_b, _ = _seed_text_doc(
        catalog,
        arch_dir,
        file_name="bayrampasa_yesil_cami.txt",
        pages=[(1, "Bayrampaşa Yeşil Cami — İlçe: Bayrampaşa. Güçlendirme raporu.")],
        sha_tag="sha-yc-b",
        category=FileCategory.TEXT,
    )
    yc_f, _ = _seed_text_doc(
        catalog,
        arch_dir,
        file_name="fatih_yesil_cami.txt",
        pages=[(1, "Fatih Yeşil Cami — İlçe: Fatih. Rölöve çalışması.")],
        sha_tag="sha-yc-f",
        category=FileCategory.TEXT,
    )
    yc_hits = [
        SimpleNamespace(
            doc_id=yc_b,
            file_name="bayrampasa_yesil_cami.txt",
            section_title="Sayfa 1",
            snippet="Bayrampaşa Yeşil Cami — İlçe: Bayrampaşa. Güçlendirme raporu.",
        ),
        SimpleNamespace(
            doc_id=yc_f,
            file_name="fatih_yesil_cami.txt",
            section_title="Sayfa 1",
            snippet="Fatih Yeşil Cami — İlçe: Fatih. Rölöve çalışması.",
        ),
    ]
    _, _, ambig_yc = asst._inspect_archive_hits_for_qualifier(yc_hits, query="Yeşil Cami hakkında bilgi ver")
    assert len(ambig_yc) == 2
    kept_b, rej_f, _ = asst._inspect_archive_hits_for_qualifier(yc_hits, query="Bayrampaşa Yeşil Cami raporu")
    assert len(kept_b) == 1
    assert rej_f == ["fatih_yesil_cami.txt"]


def test_catalog_search_cells_rows_and_fast_large_excel_read_document_range(tmp_path: Path) -> None:
    _, _, catalog = _build_temp_app(tmp_path, db_name="cells_fast.db")
    arch_dir = (tmp_path / "archive").resolve()
    fp = (arch_dir / "buyuk_personel_listesi.xlsx").resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text("xlsx_large_synthetic", encoding="utf-8")

    rec = FileInventoryRecord(
        path=str(fp),
        name=fp.name,
        extension=".xlsx",
        category=FileCategory.EXCEL,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 5, 3, 12, 0, 0).isoformat(),
        sha256=hashlib.sha256(fp.read_bytes()).hexdigest(),
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Büyük Excel FTS testi",
        page_or_sheet_count=1,
    )

    chunks: list[ExtractedChunk] = []
    cells: list[ExtractedCell] = []
    cursor = 0
    for r in range(2, 260):
        name = "Enes Alkan" if r in (185, 220) else f"Personel Kaydı {r}"
        tc = "12345678902" if r == 220 else ("" if r == 185 else f"9990000{r:04d}")
        tel = "0532 999 88 77" if r == 220 else f"0500 000 {r:04d}"
        row_line = f"Satır {r} | Ad Soyad: {name} | T.C. Kimlik No: {tc or '-'} | Telefon: {tel} | Açıklama: Kurumsal teknik personel özlük satırı ve saha görev kaydı numarası #{r}\n"
        chunks.append(
            ExtractedChunk(
                chunk_index=r - 2,
                text=row_line,
                char_start=cursor,
                char_end=cursor + len(row_line),
                page_number=1,
                section_title="Sayfa 1",
            )
        )
        cursor += len(row_line)
        cells.extend(
            [
                ExtractedCell(
                    sheet_name="Personel",
                    cell_address=f"A{r}",
                    row_index=r,
                    col_index=1,
                    raw_value=name,
                    data_type="string",
                    column_header="Ad Soyad",
                ),
                ExtractedCell(
                    sheet_name="Personel",
                    cell_address=f"B{r}",
                    row_index=r,
                    col_index=2,
                    raw_value=tc,
                    data_type="string",
                    column_header="T.C. Kimlik No",
                ),
                ExtractedCell(
                    sheet_name="Personel",
                    cell_address=f"C{r}",
                    row_index=r,
                    col_index=3,
                    raw_value=tel,
                    data_type="string",
                    column_header="Telefon",
                ),
            ]
        )

    assert cursor > 30000
    doc_id = catalog.upsert_document(rec, chunks, cells)

    tbl_res = catalog.search_cells_rows("Enes Alkan 12345678902", limit=1, offset=0, doc_id=doc_id)
    assert tbl_res["total_matched"] >= 2
    assert tbl_res["has_more"] is True
    assert tbl_res["next_offset"] == 1
    assert any("12345678902" in r["text"] and "T.C. Kimlik No" in r["text"] for r in tbl_res["rows"])

    tbl_res_p2 = catalog.search_cells_rows("Enes Alkan 12345678902", limit=5, offset=1, doc_id=doc_id)
    assert len(tbl_res_p2["rows"]) >= 1

    rng = catalog.read_document_range(doc_id, query="Enes Alkan", limit=12000)
    assert rng is not None
    assert rng["total_chars"] > 30000
    assert "Enes Alkan" in rng["text"]
    assert "12345678902" in rng["text"]


def test_vector_store_total_points_cache_invalidation(tmp_path: Path) -> None:
    vs = VectorStoreService(
        qdrant_path=tmp_path / "vs_cache.qdrant",
        collection_name="test_cache_col",
    )
    try:
        assert vs.enabled is True
        vs.ensure_collection(vector_dim=4)
        assert vs.total_points() == 0

        pts = [
            {
                "level": 3,
                "record_id": 101,
                "doc_id": 10,
                "version_id": 1,
                "is_active": True,
                "vector": [1.0, 0.0, 0.0, 0.0],
                "payload": {"text": "ilk kayıt"},
            },
            {
                "level": 2,
                "record_id": 102,
                "doc_id": 11,
                "version_id": 1,
                "is_active": True,
                "vector": [0.0, 1.0, 0.0, 0.0],
                "payload": {"text": "ikinci kayıt"},
            },
        ]
        vs.upsert_points(pts)
        assert vs.total_points() == 2

        vs.delete_level_records(level=2, record_ids=[102])
        assert vs.total_points() == 1

        vs.delete_by_doc(10)
        assert vs.total_points() == 0

        vs.upsert_points(pts)
        assert vs.total_points() == 2

        vs.ensure_collection(vector_dim=4, recreate=True)
        assert vs.total_points() == 0
    finally:
        vs.close()


def test_answer_validation_allows_honest_missing_tc_while_catching_invalid_numeric_tc() -> None:
    evidence = [
        {
            "file_name": "ekip.txt",
            "text": "Enes Alkan — Jeofizik Mühendisi. İletişim bilgisi: 0532 111 22 33.",
            "source_type": "archive",
        }
    ]

    honest_answer = (
        "### Enes Alkan\n"
        "- Görev: Jeofizik Mühendisi\n"
        "- T.C. Kimlik No: İncelenen belgelerde bulunamadı.\n"
        "- Telefon: 0532 111 22 33"
    )
    assert detect_person_profile_attribution_errors(honest_answer, evidence) == []

    bad_numeric_answer = (
        "### Enes Alkan\n"
        "- T.C. Kimlik No: 12345\n"
    )
    errs = detect_person_profile_attribution_errors(bad_numeric_answer, evidence)
    assert errs, "Geçersiz sayısal T.C. numarası hâlâ yakalanmalı"
    assert any("geçerli 11 hane değil" in e for e in errs)


def test_stream_run_final_synthesis_only_prevents_code_budget_fallback(tmp_path: Path) -> None:
    _, main_vm, catalog = _build_temp_app(tmp_path, db_name="final_synth_only.db")
    arch_dir = (tmp_path / "archive").resolve()
    doc_id, _ = _seed_text_doc(
        catalog,
        arch_dir,
        file_name="enes_alkan_not.txt",
        pages=[(1, "Enes Alkan — Saha Şefi\nTelefon: 0533 222 44 55\nT.C. Kimlik No: 23456789012")],
        sha_tag="sha-synth-1",
        category=FileCategory.TEXT,
    )
    asst = main_vm.query_vm.assistant_service
    saw_final_flag: list[bool] = []

    def _handler(prompt: str, call_no: int) -> str:
        saw_final_flag.append("[SON ADIM — ARAÇ ÇAĞIRMA, NİHAİ YANITI YAZ]" in prompt)
        if call_no == 1:
            return json.dumps({"tool": "search_archive", "args": {"query": "Enes Alkan"}}, ensure_ascii=False)
        if call_no == 2:
            return json.dumps({"tool": "read_archive_document", "args": {"doc_id": doc_id, "limit": 12000}}, ensure_ascii=False)
        return (
            "### Enes Alkan Bilgileri\n\n"
            "- **Görev:** Saha Şefi (`enes_alkan_not.txt`)\n"
            "- **T.C. Kimlik No:** 23456789012\n"
            "- **Telefon:** 0533 222 44 55"
        )

    provider = _ScriptedAssistantProvider(_handler)
    main_vm.engine.provider = provider
    asst.official_doc_service.set_llm_provider(provider, main_vm.engine.ollama)

    events = list(
        asst.stream_run(
            question="Enes Alkan kimdir?",
            allow_web_search=False,
            allow_archive_search=True,
            max_steps=2,
        )
    )
    done = [e["payload"] for e in events if e.get("type") == "done"][-1]
    assert saw_final_flag == [False, True, True]
    assert "Kısmi Araştırma Özeti" not in done["answer_text"]
    assert "23456789012" in done["answer_text"]
    assert done["status"] == "completed"
    assert (done.get("coverage") or {}).get("verified") is True


def test_detect_entity_amount_mismatches_allows_multiparty_transfer_and_catches_swap() -> None:
    from services.answer_validation import detect_entity_amount_mismatches

    evidence = [
        {
            "doc_id": 1009,
            "file_name": "Kitap1.xlsx",
            "text": (
                "Hesap (A986): 2023-11-09 00:00:00 | 91122038 - 1 TL (B986): "
                "Düğün hediyesi, tekrar tebrik ederim. - Gönderen:ZEYNEP ERDOĞAN, "
                "Alıcı:Enes Halim Alkan, FAST Para Transferi | C (C986): -3000 | D (D986): 3002.08"
            ),
        },
        {
            "doc_id": 1010,
            "file_name": "tum.xlsx",
            "text": "Ad Soyad: Enes Halim Alkan | Net Maaş: 15000 TL | Brüt: 19326.84 TL",
        },
    ]
    ans_ok = (
        "09.11.2023 tarihinde Zeynep Erdoğan tarafından Enes Halim Alkan'a "
        "3.000 TL FAST transferi yapılmıştır.\n"
        "Enes Halim Alkan'ın net maaşı 15.000 TL'dir."
    )
    assert detect_entity_amount_mismatches(ans_ok, evidence) == []

    # Ayrı cümleciklerde farklı kişilere ait tutarlar yer değiştirirse hâlâ yakalanmalı
    swap_ev = [
        {
            "doc_id": 1,
            "file_name": "bordro.txt",
            "text": "Ahmet Yılmaz 11111111110, Mehmet Demir 22222222220",
        }
    ]
    ans_swap = "Ahmet Yılmaz T.C. 22222222220, Mehmet Demir T.C. 11111111110."
    errs = detect_entity_amount_mismatches(ans_swap, swap_ev)
    assert errs, "Ayrı cümlecikteki sahip değişimi yakalanmalı"


def test_conflict_excerpt_filtering_and_nbsp_cleanup() -> None:
    from services.general_assistant_service import (
        _clean_conflict_excerpt_text,
        _select_conflict_evidence_entries,
    )

    entries = [
        {
            "doc_id": 1,
            "file_name": "Yakup Alkan nufus.pdf",
            "text": "[Bölüm: AÇIKLAMALAR]\n2-)\u00a0İŞBU\u00a0NÜFUS\u00a0KAYIT\u00a0ÖRNEĞİ\n\nBAŞKA AMAÇLA KULLANILAMAZ.",
        },
        {
            "doc_id": 2,
            "file_name": "Fişler 2018-2023.xlsx",
            "text": "[Bölüm: Çalışma Sayfası: kk2]\n[Tablo Sütunları: SIRA NO | YAKUP ALKAN]\nSIRA NO: 9",
        },
        {
            "doc_id": 3,
            "file_name": "Kitap1.xlsx",
            "text": "[Bölüm: Sayfa1]\nGönderen: ZEYNEP ERDOĞAN, Alıcı: Enes Halim Alkan, Tutar: -3000 TL",
        },
    ]
    selected = _select_conflict_evidence_entries(
        entries,
        ["Varlık-tutar uyuşmazlığı: 'Zeynep Erdoğan' ile eşleştirilen '3.000' değeri kaynakta 'ENES HALİM ALKAN' kaydına ait."],
        [],
        max_items=2,
    )
    assert selected and selected[0]["file_name"] == "Kitap1.xlsx"
    assert all(e["file_name"] != "Fişler 2018-2023.xlsx" for e in selected)

    cleaned_nbsp = _clean_conflict_excerpt_text(entries[0]["text"], limit=120)
    assert "\u00a0" not in cleaned_nbsp
    assert "\n" not in cleaned_nbsp
    assert "[Bölüm:" not in cleaned_nbsp
    assert "İŞBU NÜFUS KAYIT ÖRNEĞİ" in cleaned_nbsp


def test_ui_answer_overflow_clearance_and_markdown_link_rendering() -> None:
    css_txt = Path("views/static/dashboard.css").read_text(encoding="utf-8")
    js_txt = Path("views/static/dashboard.js").read_text(encoding="utf-8")

    assert "overflow-x: clip;" in css_txt
    assert "overflow-wrap: anywhere;" in css_txt
    assert "scroll-padding-bottom: 140px;" in css_txt
    assert ".inline-source-tag" in css_txt
    assert "clamp(44px, 7vh, 72px)" in css_txt

    assert "function renderAnswer(value,sources=[])" in js_txt
    assert "replace(/[\\u00a0\\u202f]/g,' ')" in js_txt
    assert "file:\\/\\/" in js_txt
    assert "listStack" in js_txt
    assert "olul.start=startNum" in js_txt
