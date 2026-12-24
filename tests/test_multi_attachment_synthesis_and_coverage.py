"""Çoklu ekli belge sentez bütçesi, kırpılma takibi, sağlık uyarıları,
sessiz çakışma koruması ve attached/archive kaynak türü ayrımı testleri.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

import services.chat_attachment_service as chat_att_mod
from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.answer_validation import derive_verified_evidence_calculations, verify_answer_claims
from services.chat_attachment_service import ChatAttachmentService, MAX_STORED_TEXT_CHARS
from services.general_assistant_service import GeneralAssistantService
from services.pdf_export_service import PdfExportService
from services.python_executor_service import PythonExecutorService
from services.response_contract import build_coverage, finalize_contract_fields
from services.tool_schema_validator import TOOL_JSON_SCHEMAS, validate_tool_call


class _DummyEngine:
    def __init__(self, catalog: CatalogModel, provider: Any, *, allow_cloud: bool = True) -> None:
        self.catalog = catalog
        self.provider = provider
        self.security_policy = SecurityPolicy(
            allow_cloud_for_internal=allow_cloud,
            allow_cloud_for_confidential=allow_cloud,
        )


class _ScriptedProvider:
    ollama_model = "qwen3:8b"
    gemini_model = "gemini-4-hydrogen"
    default_api_model = "gemini-4-hydrogen"

    def __init__(self, handler: Any, *, cloud_num_ctx: int = 1_000_000) -> None:
        self._handler = handler
        self.cloud_num_ctx = cloud_num_ctx
        self.prompts: list[str] = []

    def get_think_enabled(self) -> bool:
        return False

    def cloud_readiness(self) -> dict[str, Any]:
        return {"ready": True, "model": self.gemini_model}

    def cloud_model_label(self, choice: str = "") -> str:
        return choice or self.gemini_model

    @staticmethod
    def _strip_thinking_trace(text: str) -> str:
        return (text or "").strip()

    def stream_ollama_api(self, prompt: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
        self.prompts.append(prompt)
        out = self._handler(prompt, len(self.prompts))
        if isinstance(out, list):
            for ev in out:
                yield ev
        elif isinstance(out, dict):
            yield out
        elif out:
            yield {"type": "token", "delta": str(out)}

    def stream_gemini_api(self, prompt: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
        self.prompts.append(prompt)
        yield {"type": "meta", "model": self.gemini_model, "num_ctx": self.cloud_num_ctx}
        out = self._handler(prompt, len(self.prompts))
        if isinstance(out, list):
            for ev in out:
                yield ev
        elif isinstance(out, dict):
            yield out
        elif out:
            yield {"type": "token", "delta": str(out)}


def _build_assistant(
    tmp_path: Path,
    provider: Any,
    *,
    db_name: str = "test_multi_att.db",
    allow_cloud: bool = True,
) -> tuple[CatalogModel, GeneralAssistantService]:
    catalog = CatalogModel(tmp_path / db_name)
    pdf_export = PdfExportService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
    )
    python_executor = PythonExecutorService(
        export_dir=pdf_export.export_dir,
        desktop_dir=pdf_export.desktop_dir,
        work_root=tmp_path / "py_runs",
    )
    engine = _DummyEngine(catalog=catalog, provider=provider, allow_cloud=allow_cloud)
    assistant = GeneralAssistantService(
        engine=engine,  # type: ignore[arg-type]
        pdf_export=pdf_export,
        python_executor=python_executor,
    )
    return catalog, assistant


def _make_group17_attachments(tmp_path: Path) -> list[dict[str, Any]]:
    """Grup 17 benzeri 8 ekli (4 aile poliçesi + 4 makbuz, ~438.040 kr.) sentetik ek seti kurar."""
    specs = [
        (
            "att_0017",
            "file-0017.pdf",
            "healthy",
            (
                "Sigortalı: Enes Halim Alkan (1 kişi)\n"
                "Poliçe No: 1002\n"
                "Poliçe Prim Tutarı: 15.572,87 TL\n"
                "İstisna ve Limit: Kalp hastalıkları için yıllık 6.000 TL limit istisnası uygulanır.\n"
                "İstisna ve Limit: Lumbosakral omur disk hastalıkları için yıllık 6.000 TL limit istisnası uygulanır.\n"
            ),
            90_000,
        ),
        (
            "att_0018",
            "file-0018.pdf",
            "healthy",
            (
                "Sigortalı Aile: Ayhan Alkan ve Ailesi (5 kişi)\n"
                "Poliçe No: 1001\n"
                "Poliçe Prim Tutarı: 25.544,29 TL\n"
                "Teminat: Yatarak ve ayakta tedavi kapsamlı.\n"
            ),
            95_000,
        ),
        (
            "att_0019",
            "file-0019.pdf",
            "healthy",
            (
                "Tahsilat Makbuzu — Enes Halim Alkan\n"
                "Makbuz No: 2002\n"
                "Ödenen Tutar: 15.572,87 TL\n"
            ),
            9_510,
        ),
        (
            "att_0020",
            "file-0020.pdf",
            "partial_ocr",
            (
                "Sigortalı Aile: Paşa Bilek ve Ailesi (4 kişi)\n"
                "Poliçe No: 1003\n"
                "Poliçe Prim Tutarı: 28.116,94 TL\n"
                "Kapsam: Standart TSS aile poliçesi.\n"
            ),
            105_000,
        ),
        (
            "att_0021",
            "file-0021.pdf",
            "healthy",
            (
                "Sigortalı Aile: Yakup Alkan ve Ailesi (3 kişi)\n"
                "Poliçe No: 1004\n"
                "Poliçe Prim Tutarı: 21.704,35 TL\n"
                "Yenileme Garantisi: Yok (Yaş nedeniyle verilmemiştir).\n"
            ),
            110_000,
        ),
        (
            "att_0022",
            "file-0022.pdf",
            "healthy",
            (
                "Tahsilat Makbuzu — Ayhan Alkan\n"
                "Makbuz No: 2001\n"
                "Ödenen Tutar: 25.544,29 TL\n"
            ),
            9_510,
        ),
        (
            "att_0023",
            "file-0023.pdf",
            "healthy",
            (
                "Tahsilat Makbuzu — Paşa Bilek\n"
                "Makbuz No: 2003\n"
                "Ödenen Tutar: 28.116,94 TL\n"
            ),
            9_510,
        ),
        (
            "att_0024",
            "file-0024.pdf",
            "healthy",
            (
                "Tahsilat Makbuzu — Yakup Alkan\n"
                "Makbuz No: 2004\n"
                "Ödenen Tutar: 21.704,35 TL\n"
            ),
            9_510,
        ),
    ]
    out: list[dict[str, Any]] = []
    for aid, fname, health, head_txt, target_len in specs:
        filler = (" Poliçe genel şartları ve teminat açıklamaları metni." * ((target_len // 52) + 2))
        full_txt = (head_txt + "\n" + filler)[:target_len]
        p = tmp_path / fname
        p.write_text(full_txt, encoding="utf-8")
        out.append(
            {
                "attachment_id": aid,
                "id": aid,
                "file_name": fname,
                "extension": ".pdf",
                "stored_path": str(p),
                "size_bytes": len(full_txt.encode("utf-8")),
                "sha256": f"sha-{aid}",
                "health_status": health,
                "extracted_text": full_txt,
                "preview": head_txt[:150],
                "total_extracted_chars": len(full_txt),
                "stored_chars": len(full_txt),
                "text_truncated": False,
            }
        )
    return out


def test_chat_attachment_storage_truncation_metadata_and_read_tool(tmp_path: Path, monkeypatch: Any) -> None:
    assert MAX_STORED_TEXT_CHARS >= 100_000
    monkeypatch.setattr(chat_att_mod, "MAX_STORED_TEXT_CHARS", 1200)

    catalog = CatalogModel(tmp_path / "att_storage.db")
    try:
        svc = ChatAttachmentService(catalog, upload_dir=tmp_path / "uploads")
        long_body = ("Baslangic verisi 111. " * 60) + " SON_KRITIK_KOD_987654"
        dto = svc.save_uploaded_file(
            file_name="uzun_not.txt",
            data=long_body.encode("utf-8"),
            session_id="sess-stor",
        )
        assert dto["health_status"] == "healthy"
        assert dto["text_truncated"] is True
        assert dto["total_extracted_chars"] == len(long_body)
        assert dto["stored_chars"] <= 1200
        assert dto["stored_chars"] < dto["total_extracted_chars"]

        stored = catalog.get_chat_attachments_by_ids([dto["attachment_id"]])[0]
        assert stored["text_truncated"] is True
        assert stored["total_extracted_chars"] == len(long_body)
        assert stored["stored_chars"] <= 1200

        # Yeni read_chat_attachment aracı şeması mevcut olmalı ve geçerli sayılmalı
        assert "read_chat_attachment" in TOOL_JSON_SCHEMAS
        val = validate_tool_call(
            "read_chat_attachment",
            {"attachment_id": dto["attachment_id"], "offset": 1000, "limit": 1000},
        )
        assert val["ok"] is True

        # Depolama sınırı (MAX_STORED_TEXT_CHARS) sonrasındaki içerik diskten tam okunabilmeli
        read_res = svc.read_attachment_content(stored, offset=1200, limit=5000)
        assert read_res["total_chars"] == len(long_body)
        assert "SON_KRITIK_KOD_987654" in read_res["text"]
    finally:
        catalog.close()


def test_dynamic_prompt_budget_and_truncation_contract(tmp_path: Path, monkeypatch: Any) -> None:
    atts = _make_group17_attachments(tmp_path)
    total_chars = sum(a["total_extracted_chars"] for a in atts)
    assert total_chars >= 430_000

    # A) Bulut Gemini (num_ctx=1_000_000) tüm 8 ek (~438k kr.) tek seferde kırpmadan isteme almalı
    def _cloud_complete_handler(prompt: str, step: int) -> str:
        return (
            "1. Ayhan Alkan ve Ailesi (5 kişi): 25.544,29 TL\n"
            "2. Enes Halim Alkan (1 kişi): 15.572,87 TL; Kalp hastalıkları 6.000 TL ve lumbosakral omur disk hastalıkları 6.000 TL limit istisnası.\n"
            "3. Paşa Bilek ve Ailesi (4 kişi): 28.116,94 TL (file-0020.pdf partial_ocr uyarısı: kısmi okuma/boş sayfa riski).\n"
            "4. Yakup Alkan ve Ailesi (3 kişi): 21.704,35 TL; Yenileme Garantisi: Yok (Yaş nedeniyle verilmemiştir).\n"
            "Genel Toplam: 13 sigortalı, 90.938,45 TL."
        )

    prov_cloud = _ScriptedProvider(_cloud_complete_handler, cloud_num_ctx=1_000_000)
    cat_cloud, asst_cloud = _build_assistant(tmp_path, prov_cloud, db_name="cloud_8att.db", allow_cloud=True)
    try:
        res_cloud = asst_cloud.run(
            "Ekli dosyaları incele ve özetle.",
            prefer_cloud=True,
            allow_web_search=False,
            allow_archive_search=False,
            attachments=atts,
        )
        assert prov_cloud.prompts, "Model istemi oluşturulmalı"
        first_prompt = prov_cloud.prompts[0]
        assert len(first_prompt) > 400_000
        for a in atts:
            assert a["file_name"] in first_prompt
        assert "[... Dosyanın ilk" not in first_prompt
        assert res_cloud["status"] == "completed"
        assert res_cloud["coverage"]["truncated"] is False
        assert res_cloud["coverage"]["response_sections"]["scope_and_gaps"]["truncated"] is False
        doc_cov = res_cloud["coverage"]["document_coverage"]
        assert len(doc_cov) == 8
        for dc in doc_cov:
            assert dc["total_chars"] > 0
            assert dc["covered_chars"] == dc["total_chars"]
            assert dc["coverage_ratio"] == 1.0
            assert dc["truncated"] is False
    finally:
        cat_cloud.close()

    # B) Küçük yerel bağlam bütçesi kırpılma ürettiğinde truncated=True, status='partial', verified=False ve dosya adı uyarısı zorunlu
    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_NUM_CTX", "8192")
    small_att_path = tmp_path / "kisa_baglam_ek.txt"
    long_txt = ("Sigorta poliçesi detayı 12.500 TL. " * 900) + " SON KRITIK DEGER 44556"
    small_att_path.write_text(long_txt, encoding="utf-8")

    prov_local_trunc = _ScriptedProvider(
        lambda _p, _s: "Poliçe tutarı 12.500 TL olarak görüldü."
    )
    cat_loc, asst_loc = _build_assistant(tmp_path, prov_local_trunc, db_name="loc_trunc.db", allow_cloud=False)
    try:
        res_trunc = asst_loc.run(
            "Ekli dosyayı özetle.",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=False,
            attachments=[
                {
                    "attachment_id": "att_trunc_1",
                    "file_name": "kisa_baglam_ek.txt",
                    "extension": ".txt",
                    "stored_path": str(small_att_path),
                    "size_bytes": len(long_txt.encode("utf-8")),
                    "sha256": "sha-trunc-1",
                    "health_status": "healthy",
                    "extracted_text": long_txt,
                    "total_extracted_chars": len(long_txt),
                    "stored_chars": len(long_txt),
                    "text_truncated": False,
                }
            ],
        )
        assert res_trunc["status"] == "partial"
        assert res_trunc["coverage"]["verified"] is False
        assert res_trunc["coverage"]["truncated"] is True
        assert res_trunc["coverage"]["response_sections"]["scope_and_gaps"]["truncated"] is True
        dc_list = res_trunc["coverage"]["document_coverage"]
        assert len(dc_list) == 1
        assert dc_list[0]["file_name"] == "kisa_baglam_ek.txt"
        assert dc_list[0]["total_chars"] == len(long_txt)
        assert dc_list[0]["covered_chars"] < len(long_txt)
        assert 0.0 < dc_list[0]["coverage_ratio"] < 1.0
        assert dc_list[0]["truncated"] is True
        assert any("kisa_baglam_ek.txt" in w for w in res_trunc["warnings"])
        assert "kisa_baglam_ek.txt" in res_trunc["answer_text"]
    finally:
        cat_loc.close()

    # C) Model read_chat_attachment ile kalan kısmı okuyup tamamladığında truncated=False olmalı
    def _read_to_end_handler(prompt: str, step: int) -> str:
        if "[ARAÇ SONUCU (read_chat_attachment)]" not in prompt:
            return json.dumps(
                {
                    "tool": "read_chat_attachment",
                    "args": {
                        "attachment_id": "att_trunc_2",
                        "offset": 0,
                        "limit": 45_000,
                    },
                },
                ensure_ascii=False,
            )
        return "Ekli dosya tam okundu; tutar 12.500 TL ve son kritik değer 44556."

    prov_read_full = _ScriptedProvider(_read_to_end_handler)
    cat_read, asst_read = _build_assistant(tmp_path, prov_read_full, db_name="loc_read_full.db", allow_cloud=False)
    try:
        res_full = asst_read.run(
            "Ekli dosyayı tam oku ve özetle.",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=False,
            attachments=[
                {
                    "attachment_id": "att_trunc_2",
                    "file_name": "kisa_baglam_ek.txt",
                    "extension": ".txt",
                    "stored_path": str(small_att_path),
                    "size_bytes": len(long_txt.encode("utf-8")),
                    "sha256": "sha-trunc-2",
                    "health_status": "healthy",
                    "extracted_text": long_txt,
                    "total_extracted_chars": len(long_txt),
                    "stored_chars": len(long_txt),
                    "text_truncated": False,
                }
            ],
        )
        assert res_full["status"] == "completed"
        assert res_full["coverage"]["truncated"] is False
        assert res_full["coverage"]["document_coverage"][0]["covered_chars"] == len(long_txt)
        assert res_full["coverage"]["document_coverage"][0]["truncated"] is False
    finally:
        cat_read.close()


def test_non_healthy_chat_attachments_partial_ocr_and_unreadable_warnings(tmp_path: Path) -> None:
    # Model kasıtlı olarak health_status uyarısını atladığında bile sistem warnings, coverage ve yanıta eklemeli
    prov = _ScriptedProvider(
        lambda _p, _s: "Paşa Bilek poliçe primi 28.116,94 TL olarak özetlenmiştir."
    )
    cat, asst = _build_assistant(tmp_path, prov, db_name="health_warn.db", allow_cloud=False)
    try:
        pocr_txt = "Paşa Bilek ve Ailesi prim: 28.116,94 TL"
        empty_txt = "Dosya eklendi (bos_ek.pdf, 0 bayt). İçerik boş."
        corrupt_txt = "Dosya eklendi (bozuk_ek.pdf, 200 bayt) ancak içerik ayrıştırılırken hata oluştu."
        atts = [
            {
                "attachment_id": "att_pocr",
                "file_name": "pasa_bilek_partial.pdf",
                "extension": ".pdf",
                "stored_path": str(tmp_path / "pasa_bilek_partial.pdf"),
                "size_bytes": 1000,
                "sha256": "sha-pocr",
                "health_status": "partial_ocr",
                "extracted_text": pocr_txt,
                "total_extracted_chars": len(pocr_txt),
                "stored_chars": len(pocr_txt),
                "text_truncated": False,
            },
            {
                "attachment_id": "att_empty",
                "file_name": "bos_ek.pdf",
                "extension": ".pdf",
                "stored_path": str(tmp_path / "bos_ek.pdf"),
                "size_bytes": 0,
                "sha256": "sha-empty",
                "health_status": "empty",
                "extracted_text": empty_txt,
                "total_extracted_chars": len(empty_txt),
                "stored_chars": len(empty_txt),
                "text_truncated": False,
            },
            {
                "attachment_id": "att_corrupt",
                "file_name": "bozuk_ek.pdf",
                "extension": ".pdf",
                "stored_path": str(tmp_path / "bozuk_ek.pdf"),
                "size_bytes": 200,
                "sha256": "sha-corrupt",
                "health_status": "corrupted",
                "extracted_text": corrupt_txt,
                "total_extracted_chars": len(corrupt_txt),
                "stored_chars": len(corrupt_txt),
                "text_truncated": False,
            },
        ]
        res = asst.run(
            "Ekli dosyaları özetle.",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=False,
            attachments=atts,
        )
        cov = res["coverage"]
        assert cov["truncated"] is False
        assert cov["verified"] is False
        assert res["status"] == "partial"
        assert any(x["file_name"] == "pasa_bilek_partial.pdf" and x["health_status"] == "partial_ocr" for x in cov["partial_attachments"])
        unr_names = {x["file_name"]: x["health_status"] for x in cov["unreadable_attachments"]}
        assert unr_names == {"bos_ek.pdf": "empty", "bozuk_ek.pdf": "corrupted"}
        joined_warns = " | ".join(res["warnings"])
        assert "pasa_bilek_partial.pdf" in joined_warns
        assert "bos_ek.pdf" in joined_warns
        assert "bozuk_ek.pdf" in joined_warns
        assert "pasa_bilek_partial.pdf" in res["answer_text"]
        assert "bos_ek.pdf" in res["answer_text"]
        assert "bozuk_ek.pdf" in res["answer_text"]
    finally:
        cat.close()


def test_attached_vs_archive_knowledge_type_and_prompt_isolation(tmp_path: Path) -> None:
    # 1) build_coverage attached tipini archive_sources_count içine saymamalı
    cov_only_att = build_coverage(
        mode="assistant",
        knowledge_type="attached",
        citations=[
            {"source_type": "attached", "attachment_id": "a1", "file_name": "ek1.pdf"},
            {"source_type": "attached", "attachment_id": "a2", "file_name": "ek2.pdf"},
        ],
        verified=True,
    )
    assert cov_only_att["knowledge_type"] == "attached"
    assert cov_only_att["attached_sources_count"] == 2
    assert cov_only_att["archive_sources_count"] == 0

    # 2) Yeni ek yüklendiğinde önceki arşiv oturum bağlamı ek özetine sızmamalı ve knowledge_type='attached' olmalı
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / "eski_arsiv_belgesi.txt").write_text(
        "Eski kurum arşivi kaydı: Proje Bedeli 777.000 TL.",
        encoding="utf-8",
    )
    policy = SecurityPolicy(allowed_roots=[archive_dir], allow_cloud_for_internal=True)
    engine = EngineModel(security_policy=policy, db_path=tmp_path / "att_vs_arch.db")
    try:
        engine.scan_and_index([archive_dir])
        seen_prompts: list[str] = []

        def _att_only_stream(prompt: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
            seen_prompts.append(prompt)
            yield {"type": "token", "delta": "Ekli dosya olan ek_teklif.pdf içinde tutar 15.572,87 TL yer almaktadır."}

        engine.provider.stream_ollama_api = _att_only_stream  # type: ignore[method-assign]
        asst = GeneralAssistantService(engine=engine)
        fake_ctx = SimpleNamespace(
            session_id="s-arch-leak",
            original_query="Ekli dosyaları incele",
            resolved_query="Ekli dosyaları incele",
            target_doc_ids=[1],
            target_file_names=["eski_arsiv_belgesi.txt"],
            excluded_doc_ids=[],
            active_filters={"file_hints": ["eski_arsiv_belgesi.txt"]},
            context_used={"applied": True, "topic_shifted": False},
            needs_clarification=False,
            clarification_question=None,
            clarification_options=[],
            sanitized_history=[],
            session_summary={
                "read_documents": [{"doc_id": 1, "file_name": "eski_arsiv_belgesi.txt"}],
            },
            referenced_messages=[],
            draft_versions=[],
            target_draft=None,
            session_attachments=[],
        )
        res = asst.run(
            "Ekli dosyaları incele ve özetle.",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=True,
            prepared_context=fake_ctx,
            attachments=[
                {
                    "attachment_id": "att_new_1",
                    "file_name": "ek_teklif.pdf",
                    "extension": ".pdf",
                    "stored_path": str(tmp_path / "ek_teklif.pdf"),
                    "size_bytes": 120,
                    "sha256": "sha-new-1",
                    "health_status": "healthy",
                    "extracted_text": "Ekli teklif tutarı: 15.572,87 TL.",
                    "total_extracted_chars": 32,
                    "stored_chars": 32,
                    "text_truncated": False,
                }
            ],
        )
        assert seen_prompts
        assert "kurum arşivi taraması" in seen_prompts[0].lower()
        assert "ZATEN TAM OKUNMUŞ BELGELER" not in seen_prompts[0]
        assert "Hedef belgeler: eski_arsiv_belgesi.txt" not in seen_prompts[0]
        assert res["coverage"]["knowledge_type"] == "attached"
        assert res["coverage"]["attached_sources_count"] == 1
        assert res["coverage"]["archive_sources_count"] == 0

        # 3) Ekli dosya + search_archive birlikte çağrılırsa knowledge_type='mixed' olmalı
        mix_step = {"n": 0}

        def _mixed_stream(prompt: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
            mix_step["n"] += 1
            if mix_step["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "Proje Bedeli"}}'}
            else:
                yield {"type": "token", "delta": "Ekli dosya ek_teklif.pdf tutarı 15.572,87 TL, arşiv belgesi bedeli 777.000 TL."}

        engine.provider.stream_ollama_api = _mixed_stream  # type: ignore[method-assign]
        res_mix = asst.run(
            "Ekli dosyayı ve arşivdeki eski kaydı karşılaştır.",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=True,
            attachments=[
                {
                    "attachment_id": "att_new_2",
                    "file_name": "ek_teklif.pdf",
                    "extension": ".pdf",
                    "stored_path": str(tmp_path / "ek_teklif.pdf"),
                    "size_bytes": 120,
                    "sha256": "sha-new-2",
                    "health_status": "healthy",
                    "extracted_text": "Ekli teklif tutarı: 15.572,87 TL.",
                    "total_extracted_chars": 32,
                    "stored_chars": 32,
                    "text_truncated": False,
                }
            ],
        )
        assert res_mix["coverage"]["knowledge_type"] == "mixed"
        assert res_mix["coverage"]["attached_sources_count"] == 1
        assert res_mix["coverage"]["archive_sources_count"] >= 1
    finally:
        engine.close()


def test_group17_eight_attachments_synthesis_and_silent_conflict_preservation(tmp_path: Path) -> None:
    atts = _make_group17_attachments(tmp_path)

    # A) 12'den fazla sayı içeren 8 ekli yanıtta 90.938,45 TL türetilmiş toplamı doğrulanabilmeli
    ev_entries = [
        {"source_type": "attached", "attachment_id": a["attachment_id"], "file_name": a["file_name"], "text": a["extracted_text"]}
        for a in atts
    ]
    full_g17_answer = (
        "### Aile Poliçeleri Özeti\n"
        "- **Ayhan Alkan ve Ailesi** (5 kişi, Poliçe No 1001, Makbuz No 2001): 25.544,29 TL (file-0018.pdf, file-0022.pdf)\n"
        "- **Enes Halim Alkan** (1 kişi, Poliçe No 1002, Makbuz No 2002): 15.572,87 TL; Kalp hastalıkları 6.000 TL ve lumbosakral omur disk hastalıkları 6.000 TL limit istisnası (file-0017.pdf, file-0019.pdf)\n"
        "- **Paşa Bilek ve Ailesi** (4 kişi, Poliçe No 1003, Makbuz No 2003): 28.116,94 TL; file-0020.pdf partial_ocr uyarısı (kısmi okuma/boş sayfa riski) (file-0020.pdf, file-0023.pdf)\n"
        "- **Yakup Alkan ve Ailesi** (3 kişi, Poliçe No 1004, Makbuz No 2004): 21.704,35 TL; Yenileme Garantisi: Yok (Yaş nedeniyle verilmemiştir) (file-0021.pdf, file-0024.pdf)\n"
        "- **Genel Toplam**: 13 sigortalı için toplam prim 90.938,45 TL."
    )
    derived = derive_verified_evidence_calculations(full_g17_answer, ev_entries)
    assert any(
        "90.938,45" in str(c.get("formatted_result") or "")
        or str(c.get("result") or "") == "90938.45"
        for c in derived
    )

    # B) Çakışma çözümleme tetiklendiğinde 8 ekin tamamı (1.200 kr sınırı olmadan) isteme alınmalı
    conflict_prompts: list[str] = []

    def _conflict_preserve_handler(prompt: str, step: int) -> str:
        if "[SİSTEM — SESSİZ KAYNAK DEĞERLENDİRME" in prompt:
            conflict_prompts.append(prompt)
            return full_g17_answer
        # İlk taslakta kasıtlı desteklenmeyen tek bir ekstra sayı (99.999 TL) üretip sessiz doğrulamayı tetikle
        return full_g17_answer + " (Taslak kontrol notu: 99.999 TL)"

    prov_pres = _ScriptedProvider(_conflict_preserve_handler, cloud_num_ctx=1_000_000)
    cat_pres, asst_pres = _build_assistant(tmp_path, prov_pres, db_name="g17_preserve.db", allow_cloud=True)
    try:
        res_pres = asst_pres.run(
            "Ekli dosyaları incele ve özetle.",
            prefer_cloud=True,
            allow_web_search=False,
            allow_archive_search=False,
            attachments=atts,
        )
        assert conflict_prompts, "Sessiz çözümleme çağrılmalı"
        cp = conflict_prompts[0]
        for a in atts:
            assert a["file_name"] in cp, f"{a['file_name']} sessiz çözümleme isteminden dışlanmamalı"
        assert "en uygun, en doğru ve en güvenilir tek sonucu seçerek" not in cp
        assert "Ayhan Alkan" in res_pres["answer_text"]
        assert "Enes Halim Alkan" in res_pres["answer_text"]
        assert "Paşa Bilek" in res_pres["answer_text"]
        assert "Yakup Alkan" in res_pres["answer_text"]
        assert "90.938,45" in res_pres["answer_text"]
        assert "6.000" in res_pres["answer_text"]
        assert "Yenileme Garantisi: Yok" in res_pres["answer_text"]
        assert res_pres["status"] == "completed"
        assert res_pres["coverage"]["verified"] is True
        assert res_pres["coverage"]["knowledge_type"] == "attached"
        assert res_pres["coverage"]["attached_sources_count"] == 8
        assert res_pres["coverage"]["archive_sources_count"] == 0
        assert res_pres["coverage"]["truncated"] is False
        assert any("file-0020.pdf" in w for w in res_pres["warnings"])
    finally:
        cat_pres.close()

    # C) Sessiz çözümleme yanıtı 4 aileden 1 aileye daraltırsa reddedilmeli ve verified=False, status='partial' dönmeli
    def _conflict_narrow_handler(prompt: str, step: int) -> str:
        if "[SİSTEM — SESSİZ KAYNAK DEĞERLENDİRME" in prompt:
            return "Yakup Alkan ve Ailesi poliçesi: 3 kişi, 21.704,35 TL. Yenileme Garantisi: Yok."
        return full_g17_answer + " (Taslak kontrol notu: 99.999 TL)"

    prov_nar = _ScriptedProvider(_conflict_narrow_handler, cloud_num_ctx=1_000_000)
    cat_nar, asst_nar = _build_assistant(tmp_path, prov_nar, db_name="g17_narrow.db", allow_cloud=True)
    try:
        res_nar = asst_nar.run(
            "Ekli dosyaları incele ve özetle.",
            prefer_cloud=True,
            allow_web_search=False,
            allow_archive_search=False,
            attachments=atts,
        )
        assert res_nar["status"] == "partial"
        assert res_nar["coverage"]["verified"] is False
        # İlk taslaktaki 4 aile korunmuş olmalı, tek aileye düşürülmemeli
        assert "Ayhan Alkan" in res_nar["answer_text"]
        assert "Enes Halim Alkan" in res_nar["answer_text"]
        assert "Paşa Bilek" in res_nar["answer_text"]
        assert "Yakup Alkan" in res_nar["answer_text"]
        assert any("kapsam" in w.lower() for w in res_nar["warnings"])
    finally:
        cat_nar.close()
