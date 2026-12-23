"""Grounding doğrulama, yapısal sayı temizliği, çelişki tespiti ve alan-uyumlu kesit seçimi regresyon testleri."""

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
)
from services.answer_validation import (
    _extract_significant_numbers,
    _strip_citation_and_section_ordinals,
    _strip_structural_ordinals_and_dates,
    detect_contradicted_missing_info_claims,
    detect_entity_amount_mismatches,
    verify_answer_claims,
    verify_question_grounding,
)
from services.general_assistant_service import _select_conflict_evidence_entries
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
) -> tuple[int, int]:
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
    return doc_id, ver_id


def _make_vm(tmp_path: Path, handler=None) -> tuple[MainViewModel, Path]:
    archive_dir = (tmp_path / "archive").resolve()
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=(tmp_path / "test_grounding_regressions.db").resolve(),
        defer_vector_connect=True,
    )
    if handler is not None:
        vm.engine.provider = _ScriptedLocalProvider(handler)
    return vm, archive_dir


def test_structural_and_legal_number_stripping_regressions() -> None:
    """Noktasız madde başlığı, bölüm sonu, kanun/madde, saat, yazılı tarih ve ekli ada/parsel sayıları ayıklanmalı."""
    assert _extract_significant_numbers("33.05 Mali Sigortalar ve Teminatlar") == []
    assert _extract_significant_numbers("BETONARME DEMİR İŞLERİ > 1.2.") == []
    assert _extract_significant_numbers("193 sayılı Gelir Vergisi Kanunu'nun 103. maddesinde") == []
    assert _extract_significant_numbers("Gönderildi: 20 Temmuz 2026 Pazartesi 12:25") == []
    assert _extract_significant_numbers("2086 Ada 25 parselde BİLCE TEKSTİL A.Ş.") == []

    # Gerçek para birimi ve tutar değerleri korunmalı
    assert _extract_significant_numbers("33.05 TL ödeme tutarı") == ["33.05"]
    assert _extract_significant_numbers("Ödenecek Tutar: 145.479,00 TL") == ["145479"]

    cleaned_ord = _strip_citation_and_section_ordinals("33.05 Mali Sigortalar > 1.2.")
    assert "33.05" not in cleaned_ord
    assert "1.2." not in cleaned_ord

    cleaned_law = _strip_structural_ordinals_and_dates(
        "20 Temmuz 2026 Pazartesi 12:25 — 193 sayılı Kanun 103. maddesinde, 2086 Ada 25 parselde"
    )
    for token in ("20", "2026", "12", "25", "193", "103", "2086"):
        assert token not in cleaned_law


def test_group1_bilce_tekstil_grounding_and_domain_conflict_selection(tmp_path: Path) -> None:
    """Grup 1: Kısmi/ek-kayıt-yokluğu notu çekimserlik veya çelişki üretmemeli; geoteknik rapor kesiti elenmeli."""
    question = "Bilce Tekstil hakediş toplamı nedir?"
    answer = (
        "Bilce Tekstil hakediş faturaları:\n"
        "- `GIB2021000000002 29.03.21 Koçaslan.pdf`: 429.055,67 TL\n"
        "- `GIB2021000000004 12.04.21 Koçaslan.pdf`: 77.230,02 TL\n"
        "Toplam hakediş tutarı 506.285,69 TL'dir. Arşivde bu iki fatura dışında Bilce Tekstil'e ait "
        "başka bir hakediş faturası bulunmamaktadır."
    )
    inv1 = {
        "source_type": "archive",
        "doc_id": 2613,
        "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf",
        "text": "Bilce Tekstil Hakediş Faturası GIB2021000000002 — Ödenecek Tutar: 429.055,67 TL",
    }
    inv2 = {
        "source_type": "archive",
        "doc_id": 2616,
        "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf",
        "text": "Bilce Tekstil Hakediş Faturası GIB2021000000004 — Ödenecek Tutar: 77.230,02 TL",
    }
    addr_cell = {
        "source_type": "archive",
        "doc_id": 2617,
        "file_name": "Cari_Adres_Ozet.xlsx",
        "text": "C (C9): Mahmutbey Mah. 2086 Ada 25 parselde mukim BİLCE TEKSTİL A.Ş. hakediş cari kaydı",
    }
    geotech_entry = {
        "source_type": "archive",
        "doc_id": 2593,
        "file_name": "01_RAPOR_BİLcE_.pdf",
        "text": "Disp. min Disp. max Shear force Bending moment Axial force Plaxis iksa analizi: 429,05 kNm",
    }
    evs = [geotech_entry, addr_cell, inv1, inv2]

    assert detect_contradicted_missing_info_claims(answer, evs, question) == []
    gc = verify_question_grounding(
        question,
        answer,
        evs,
        knowledge_type="archive",
        executed_tools=["read_archive_document"],
    )
    assert gc["applicable"] is True
    assert gc["all_verified"] is True
    assert gc["missing_targets"] == []
    assert not any(tc.get("kind") == "claim_contradiction" for tc in gc["target_checks"])

    selected = _select_conflict_evidence_entries(
        evs,
        ["Ödenecek tutar '429.055,67' kontrolü"],
        ["429.055,67"],
        max_items=2,
        question=question,
    )
    assert selected
    assert all(e["file_name"] != "01_RAPOR_BİLcE_.pdf" for e in selected)
    assert any(e["doc_id"] == 2613 for e in selected)

    # Uçtan uca stream_run: status == "completed" ve response_tier == "verified" olmalı
    holder: dict[str, int] = {}

    def _handler(_prompt: str, step_no: int) -> str:
        if step_no == 1:
            return json.dumps({"tool": "read_archive_document", "args": {"doc_id": holder["d1"]}}, ensure_ascii=False)
        if step_no == 2:
            return json.dumps({"tool": "read_archive_document", "args": {"doc_id": holder["d2"]}}, ensure_ascii=False)
        if step_no == 3:
            return json.dumps({"tool": "read_archive_document", "args": {"doc_id": holder["d_geo"]}}, ensure_ascii=False)
        return answer

    vm, arch_dir = _make_vm(tmp_path, handler=_handler)
    try:
        d1, _ = _seed_doc(vm, arch_dir, rel_path="Bilce/GIB2021000000002 29.03.21 Koçaslan.pdf", chunks_text=[inv1["text"]])
        d2, _ = _seed_doc(vm, arch_dir, rel_path="Bilce/GIB2021000000004 12.04.21 Koçaslan.pdf", chunks_text=[inv2["text"]])
        d_geo, _ = _seed_doc(vm, arch_dir, rel_path="Bilce/01_RAPOR_BİLcE_.pdf", chunks_text=[geotech_entry["text"]])
        holder.update({"d1": d1, "d2": d2, "d_geo": d_geo})

        events = list(
            vm.query_vm.assistant_service.stream_run(
                question=question,
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done = next(e["payload"] for e in events if e.get("type") == "done")
        assert done["status"] == "completed"
        assert done["coverage"]["verified"] is True
        assert done["coverage"]["response_tier"] == "verified"
        assert done["coverage"]["execution_plan"]["grounding_check"]["missing_targets"] == []
        assert not any(
            tc.get("kind") == "claim_contradiction"
            for tc in done["coverage"]["execution_plan"]["grounding_check"]["target_checks"]
        )
    finally:
        vm.close()


def test_group17_tss_email_timestamp_and_construction_clause_no_false_contradiction() -> None:
    """Grup 17 (msg 291 & 293): E-posta başlık saati/tarihi ve 33.05 madde numarası çelişki üretmemeli."""
    q_mail = "Tema Sigorta TSS teklifi var mı?"
    ans_mail = "Arşivdeki e-postalarda Tema Sigorta'ya ait bir TSS teklifi bulunmamaktadır."
    ev_mail = [
        {
            "source_type": "email",
            "doc_id": 291,
            "file_name": "Tema Sigorta Mail.eml",
            "text": (
                "Gönderen: bilgi@temasigorta.example\n"
                "Gönderildi: 20 Temmuz 2026 Pazartesi 12:25\n"
                "Kime: ik@istanbulzemin.example\n"
                "Konu: Tema Sigorta Teklif Görüşmesi\n"
                "Merhaba, poliçe yenileme teklifi hakkında ön görüşme talebimizi iletiriz."
            ),
        }
    ]
    assert detect_contradicted_missing_info_claims(ans_mail, ev_mail, q_mail) == []

    q_tss = "TSS tamamlayıcı sağlık sigortası poliçesi veya teklifi var mı?"
    ans_tss = "Mevcut kayıtlarda tamamlayıcı sağlık sigortası (TSS) teklifi bulunmamaktadır."
    ev_contract = [
        {
            "source_type": "archive",
            "doc_id": 293,
            "file_name": "BÖLÜM-1 İHALE DOSYASI VE İKSA İŞLERİ SÖZLEŞMESİ.docx",
            "text": "33.05 Mali Sigortalar: Yüklenici işbu sözleşme kapsamında mali sorumluluk sigortası yaptıracaktır.",
        }
    ]
    assert detect_contradicted_missing_info_claims(ans_tss, ev_contract, q_tss) == []


def test_group20_kitap1_filename_and_tax_law_entity_amount_mismatch() -> None:
    """Grup 20: Kitap1.xlsx referansı varlık, 193 sayılı / 103. madde sayıları tutar sanılmamalı."""
    evs = [
        {
            "doc_id": 1009,
            "file_name": "Kitap1.xlsx",
            "text": "Hesap (A986): 2023-11-09 | Alıcı: Enes Halim Alkan | Tutar: -3000 TL | Bakiye: 3002.08",
        },
        {
            "doc_id": 2050,
            "file_name": "gelir_vergisi_ozet.pdf",
            "text": "193 sayılı Gelir Vergisi Kanunu'nun 103. maddesinde ücret gelirleri tarifesi düzenlenmiştir.",
        },
        {
            "doc_id": 2051,
            "file_name": "vergi_notu.pdf",
            "text": "Gelir Vergisi Kanunu referans kodu 193 ve dilim oranı %15 olarak uygulanır.",
        },
    ]
    answer = (
        "`Kitap1.xlsx` kaydında Enes Halim Alkan hesabına -3.000 TL işlem görülmektedir. "
        "Ücret tarifesi ise 193 sayılı Gelir Vergisi Kanunu'nun 103. maddesinde %15 dilimiyle düzenlenmiştir."
    )
    assert detect_entity_amount_mismatches(answer, evs) == []
    rep = verify_answer_claims(answer, evs, knowledge_type="archive", question="Gelir vergisi oranı nedir?")
    assert rep.semantic_verified is True
    assert rep.verified is True


def test_group26_arti_beton_section_heading_and_generic_token_guard() -> None:
    """Grup 26: [Bölüm: ... > 1.2. Tarifler] başlığı ve tekil 'beton' kelimesi sahte çelişki üretmemeli."""
    question = "Artı Beton ile ilgili fatura veya teklif kaydı var mı?"
    answer = "Arşivde Artı Beton firmasına ait fatura veya teklif kaydı bulunmamaktadır."
    evs = [
        {
            "source_type": "archive",
            "doc_id": 443,
            "file_name": "GENEL_TEKNIK_SARTNAME.pdf",
            "text": (
                "[Bölüm: İhale Teknik Şartnamesi > 1. BETONARME DEMİR İŞLERİ > 1.2. Tarifler]\n"
                "Beton işleri teknik şartname esaslarına göre yürütülür ve numune alınır."
            ),
        }
    ]
    assert detect_contradicted_missing_info_claims(answer, evs, question) == []
    gc = verify_question_grounding(
        question,
        answer,
        evs,
        knowledge_type="archive",
        executed_tools=["search_archive"],
    )
    assert not any(tc.get("kind") == "claim_contradiction" for tc in gc["target_checks"])


def test_true_positive_contradictions_and_mismatches_preserved() -> None:
    """Gerçek pozitif çelişkiler, tutar takasları ve ilgili alan kesit seçimi korunmalı."""
    # 1. Ek-kayıt-yokluğu notunda aynı alanda gerçek parasal tutar (145.479,00 TL) unutulduysa çelişki yakalanmalı
    q_inv = "Bilce Tekstil hakediş toplamı nedir?"
    ans_incomplete = (
        "Bilce Tekstil hakediş faturası `GIB2021000000002`: 429.055,67 TL'dir. "
        "Bu fatura dışında başka bir hakediş faturası bulunmamaktadır."
    )
    evs_with_missed = [
        {
            "source_type": "archive",
            "doc_id": 2613,
            "file_name": "GIB2021000000002.pdf",
            "text": "Bilce Tekstil Hakediş Faturası GIB2021000000002 — Ödenecek Tutar: 429.055,67 TL",
        },
        {
            "source_type": "archive",
            "doc_id": 2619,
            "file_name": "GIB2021000000009.pdf",
            "text": "Bilce Tekstil Hakediş Faturası GIB2021000000009 — Ödenecek Tutar: 145.479,00 TL",
        },
    ]
    tp_msgs = detect_contradicted_missing_info_claims(ans_incomplete, evs_with_missed, q_inv)
    assert tp_msgs
    assert "145.479,00" in tp_msgs[0]

    # 2. Farklı varlıkların gerçek tutarları karıştırıldığında uyuşmazlık üretilmeli
    swap_evs = [
        {"doc_id": 1, "file_name": "alfa_insaat.pdf", "text": "Alfa İnşaat sözleşme bedeli: 50.000 TL"},
        {"doc_id": 2, "file_name": "beta_insaat.pdf", "text": "Beta İnşaat sözleşme bedeli: 120.000 TL"},
    ]
    swap_errs = detect_entity_amount_mismatches(
        "Alfa İnşaat sözleşme bedeli 120.000 TL olarak kaydedilmiştir.",
        swap_evs,
    )
    assert swap_errs

    # 3. _select_conflict_evidence_entries yalnızca soru alanıyla uyumlu kesiti seçmeli
    mixed_pool = [
        {
            "source_type": "archive",
            "doc_id": 2593,
            "file_name": "01_RAPOR_BİLcE_.pdf",
            "text": "Disp. min Disp. max Shear force Bending moment 145.479,00 kNm",
        },
        evs_with_missed[1],
    ]
    inv_sel = _select_conflict_evidence_entries(
        mixed_pool,
        tp_msgs,
        ["145.479,00"],
        max_items=2,
        question=q_inv,
    )
    assert [e["doc_id"] for e in inv_sel] == [2619]

    geo_sel = _select_conflict_evidence_entries(
        mixed_pool,
        ["'145.479,00' değer kontrolü"],
        ["145.479,00"],
        max_items=2,
        question="Bilce iksa shear force ve bending moment değeri nedir?",
    )
    assert geo_sel and geo_sel[0]["doc_id"] == 2593
