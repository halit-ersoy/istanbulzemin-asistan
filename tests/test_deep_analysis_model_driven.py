"""Model-güdümlü derin analiz kabul deneyleri ve sözleşme testleri."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    JobStatus,
    JobType,
    ProcessingJobRecord,
    SecurityPolicy,
)
from services.deep_index_service import AnalysisPaused, DeepIndexService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _make_engine(tmp_path: Path, arch_dir: Path, name: str = "cat.db") -> EngineModel:
    return EngineModel(
        SecurityPolicy(allowed_roots=[arch_dir]),
        tmp_path / name,
        use_structural_chunking=True,
        build_hierarchical_profiles=True,
        qdrant_path=tmp_path / f"qdrant_{name}",
    )


def test_exp1_toc_unpaid_allcaps_and_heading_only_all_reach_model(tmp_path: Path):
    """Deney 1: İçindekiler+teklif, TÜMÜ BÜYÜK saha notu ve yalnız başlık ölçümünün modele ulaşması."""
    arch = tmp_path / "arch1"
    arch.mkdir()
    (arch / "saha_teklif.md").write_text(
        "# İmalat Boyu 28 m\n\n"
        "# 4.2. Teklif ve Odeme\n"
        "Icindekiler ........................................... 13\n"
        "Yüklenici Ali Kaya tarafından verilen 12.500 TL teklif henüz ödenmemiştir.\n\n"
        "# SAHA NOTU\n"
        "KAZI DERİNLİĞİ 14 METRE OLUP YERALTI SUYU GÖRÜLMÜŞTÜR.\n",
        encoding="utf-8",
    )
    e = _make_engine(tmp_path, arch, "exp1.db")
    try:
        e.scan_and_index([arch])
        seen_prompts: list[str] = []

        def _mock_llm(prompt, json_schema, fallback_data=None, **_kw):
            seen_prompts.append(prompt)
            if "sections" in json_schema.get("properties", {}):
                raise AssertionError("Single mode should not invoke grouped schema")
            if "document_type" in json_schema.get("properties", {}):
                return {
                    "document_type": "Saha Notu ve Teklif",
                    "subject": "Teklif, Kazı ve İmalat Boyu",
                    "purpose": "Teklif durumu ile saha imalat/kazı ölçümlerinin kayıt altına alınması.",
                    "scope": "28 m imalat boyu, Ali Kaya 12.500 TL ödenmemiş teklifi ve 14 m kazı derinliği.",
                    "overall_summary": "28 m imalat boyu, Ali Kaya'nın 12.500 TL ödenmemiş teklifi ve 14 m kazıda yeraltı suyu tespit edilmiştir.",
                    "key_entities": ["Ali Kaya"],
                }
            if "28 m" in prompt and "12.500" not in prompt and "KAZI" not in prompt:
                return {
                    "summary": "Başlıkta imalat boyunun 28 m olduğu belirtilmektedir.",
                    "key_concepts": ["imalat boyu"],
                    "key_amounts": ["28 m"],
                    "key_dates": [],
                    "exceptions_and_notes": [],
                    "has_index_or_findings": True,
                    "facts": [
                        {
                            "kind": "technical_spec",
                            "value": "28 m",
                            "evidence_quote": "İmalat Boyu 28 m",
                        }
                    ],
                }
            if "12.500" in prompt:
                return {
                    "summary": "Ali Kaya tarafından sunulan 12.500 TL teklif henüz ödenmemiştir.",
                    "key_concepts": ["teklif", "ödeme"],
                    "key_amounts": ["12.500 TL"],
                    "key_dates": [],
                    "exceptions_and_notes": ["Teklif henüz ödenmemiştir."],
                    "has_index_or_findings": True,
                    "facts": [
                        {
                            "kind": "monetary_amount",
                            "value": "12.500 TL",
                            "entity": "Ali Kaya",
                            "event": "teklif",
                            "status": "ödenmemiştir",
                            "evidence_quote": "Yüklenici Ali Kaya tarafından verilen 12.500 TL teklif henüz ödenmemiştir...",
                        }
                    ],
                }
            return {
                "summary": "Kazı derinliği 14 metre olup yeraltı suyu görülmüştür.",
                "key_concepts": ["kazı derinliği", "yeraltı suyu"],
                "key_amounts": ["14 metre"],
                "key_dates": [],
                "exceptions_and_notes": [],
                "has_index_or_findings": False,
                "facts": [
                    {
                        "kind": "technical_spec",
                        "value": "14 m",
                        "evidence_quote": "kazı derinliği 14 metre olup yeraltı suyu görülmüştür.",
                    }
                ],
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_mock_llm)
        stats = e.deep_index_service.process_pending_jobs(batch_size=30, allow_grouped=False)
        assert stats["failed_count"] == 0
        assert stats["llm_processed_sections"] == 3
        assert stats["empty_verified_sections"] == 0
        assert stats["grounded_facts_accepted"] == 3
        assert stats["grounded_facts_rejected"] == 0
        assert any("28 m" in p for p in seen_prompts)
        assert any("12.500 TL" in p for p in seen_prompts)
        assert any("KAZI DERİNLİĞİ 14 METRE" in p for p in seen_prompts)
    finally:
        e.close()


def test_exp2_empty_vs_numeric_only_vs_ocr_failure_coverage(tmp_path: Path):
    """Deney 2: Gerçek boşlukta 0 çağrı, salt rakamlı hücrede model çağrısı, OCR eksikliğinde tam kapsama yok."""
    arch = tmp_path / "arch2"
    arch.mkdir()
    (arch / "sayisal_kod.md").write_text("# 649. Hesap\n60.010,00\n", encoding="utf-8")
    (arch / "bos_ve_ocr.md").write_text("# Baslik\nIcerik\n", encoding="utf-8")
    e = _make_engine(tmp_path, arch, "exp2.db")
    try:
        e.scan_and_index([arch])
        c = e.catalog._conn
        # 1) Truly empty section on healthy doc
        d_num = c.execute("SELECT id FROM documents WHERE file_name='sayisal_kod.md'").fetchone()["id"]
        v_num = e.catalog.get_active_document_version(d_num)["id"]
        c.execute(
            "INSERT INTO sections (doc_id, version_id, section_id, section_path, title, element_type, content, level, page_start, page_end, char_start, char_end) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (d_num, v_num, "sec-truly-empty", "", "", "section", "   \n  ", 1, 1, 1, 0, 0),
        )
        # 2) Mark second doc as ocr_required
        c.execute("UPDATE documents SET health_status='ocr_required' WHERE file_name='bos_ve_ocr.md'")
        c.commit()
        e.deep_index_service.prepare_model_version("digest-exp2")

        calls: list[str] = []

        def _mock(prompt, json_schema, fallback_data=None, **_kw):
            calls.append(prompt)
            if "document_type" in json_schema.get("properties", {}):
                is_first = "sayisal_kod" in prompt or "649" in prompt
                return {
                    "document_type": "Muhasebe" if is_first else "Not",
                    "subject": "649 Hesap" if is_first else "Baslik",
                    "purpose": "Hesap bakiyesi gösterimi." if is_first else "Örnek içerik notu.",
                    "scope": "60.010,00" if is_first else "Icerik",
                    "overall_summary": "649 hesapta 60.010,00 kaydı mevcuttur." if is_first else "Baslik ve Icerik mevcuttur.",
                    "key_entities": [],
                }
            if "60.010,00" in prompt:
                return {
                    "summary": "649 kodlu hesapta 60.010,00 tutar/sayı yer almaktadır.",
                    "key_concepts": ["hesap kodu"],
                    "key_amounts": ["60.010,00"],
                    "key_dates": [],
                    "exceptions_and_notes": ["N/A", "Yok"],
                    "facts": [],
                }
            return {
                "summary": "Baslik altında Icerik metni bulunmaktadır.",
                "key_concepts": ["icerik"],
                "key_amounts": [],
                "key_dates": [],
                "exceptions_and_notes": [],
                "facts": [],
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_mock)
        stats = e.deep_index_service.process_pending_jobs(batch_size=30, allow_grouped=False)
        assert stats["failed_count"] == 0
        assert stats["empty_verified_sections"] == 1
        assert any("60.010,00" in p for p in calls)
        # Placeholder strings stripped
        sp_notes = c.execute(
            "SELECT exceptions_notes_json FROM section_profiles WHERE section_id != 'sec-truly-empty' AND doc_id=?",
            (d_num,),
        ).fetchone()[0]
        assert sp_notes == "[]"
        cov = e.catalog.get_deep_analysis_coverage()
        assert cov["ocr_pending_documents"] == 1
        assert cov["full_coverage_achieved"] is False
    finally:
        e.close()


def test_exp3_date_plus_unpaid_status_retry_and_partial_preservation(tmp_path: Path):
    """Deney 3: key_dates içine düşen ödeme durumu yeniden denenir; düzelmezse ayıklanıp kısmi korunur."""
    arch = tmp_path / "arch3"
    arch.mkdir()
    (arch / "hakedis.md").write_text(
        "# Ölçüm ve Hakediş\n15.03.2026 tarihinde temel ölçümü yapıldı. Ödeme henüz yapılmamıştır.\n",
        encoding="utf-8",
    )
    e = _make_engine(tmp_path, arch, "exp3.db")
    try:
        e.scan_and_index([arch])
        attempts = {"sec": 0}

        def _bad_then_bad_dates(prompt, json_schema, fallback_data=None, **_kw):
            if "document_type" in json_schema.get("properties", {}):
                return {
                    "document_type": "Hakediş Notu",
                    "subject": "Ölçüm",
                    "purpose": "Temel ölçümünün ve ödeme durumunun izlenmesi.",
                    "scope": "15.03.2026 ölçümü",
                    "overall_summary": "15.03.2026 tarihinde temel ölçümü yapılmış, ödeme henüz yapılmamıştır.",
                    "key_entities": [],
                }
            attempts["sec"] += 1
            return {
                "summary": "15.03.2026 tarihinde temel ölçümü yapıldı ancak ödeme henüz yapılmamıştır.",
                "key_concepts": ["temel ölçümü"],
                "key_amounts": [],
                "key_dates": ["15.03.2026", "Ödeme henüz yapılmamıştır"],
                "exceptions_and_notes": ["Ödeme henüz yapılmamıştır"],
                "facts": [],
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_bad_then_bad_dates)
        stats = e.deep_index_service.process_pending_jobs(batch_size=10, allow_grouped=False)
        assert stats["failed_count"] == 0
        assert stats["partial_sections"] == 1
        assert attempts["sec"] == 3  # 1 initial + MAX_VALIDATION_RETRIES=2
        sp = e.catalog._conn.execute("SELECT analysis_state, key_dates_json, failure_reason FROM section_profiles").fetchone()
        assert sp["analysis_state"] == "partial"
        assert json.loads(sp["key_dates_json"]) == ["15.03.2026"]
        assert "key_dates" in (sp["failure_reason"] or "")
    finally:
        e.close()


def test_exp4_grouped_attribution_and_missing_duplicate_id_recovery(tmp_path: Path):
    """Deney 4: Aynı grupta iki kişi/olay + eksik/tekrarlı/yabancı ID ve çapraz aidiyet kurtarma."""
    arch = tmp_path / "arch4"
    arch.mkdir()
    (arch / "iki_kisi.md").write_text(
        "# Teklif Kaydı\nAhmet Yılmaz tarafından 12.500 TL teklif verildi.\n\n"
        "# Ödeme Kaydı\nMehmet Demir adına 12.500 TL kesin ödeme yapıldı.\n",
        encoding="utf-8",
    )
    e = _make_engine(tmp_path, arch, "exp4.db")
    try:
        e.scan_and_index([arch])
        secs = e.catalog.get_sections_by_doc_id(1)
        assert len(secs) == 2
        s1_id, s2_id = secs[0]["section_id"], secs[1]["section_id"]

        def _grouped_with_contamination(prompt, json_schema, fallback_data=None, **_kw):
            if "sections" in json_schema.get("properties", {}):
                # s1 valid, s2 contaminated with Ahmet Yılmaz + duplicate foreign ID
                return {
                    "sections": [
                        {
                            "section_id": s1_id,
                            "summary": "Ahmet Yılmaz 12.500 TL teklif vermiştir.",
                            "key_concepts": ["teklif"],
                            "key_amounts": ["12.500 TL"],
                            "key_dates": [],
                            "exceptions_and_notes": [],
                            "facts": [
                                {
                                    "kind": "monetary_amount",
                                    "value": "12.500 TL",
                                    "entity": "Ahmet Yılmaz",
                                    "event": "teklif",
                                    "evidence_quote": "Ahmet Yılmaz tarafından 12.500 TL teklif verildi.",
                                }
                            ],
                        },
                        {
                            "section_id": s2_id,
                            "summary": "Ahmet Yılmaz adına 12.500 TL kesin ödeme yapıldı.",  # Cross-section leak!
                            "key_concepts": ["ödeme"],
                            "key_amounts": ["12.500 TL"],
                            "key_dates": [],
                            "exceptions_and_notes": [],
                            "facts": [],
                        },
                        {
                            "section_id": "SEC-FOREIGN-999",
                            "summary": "Yabancı bölüm.",
                            "key_concepts": [],
                            "key_amounts": [],
                            "key_dates": [],
                        },
                    ]
                }
            if "document_type" in json_schema.get("properties", {}):
                return {
                    "document_type": "Kayıt",
                    "subject": "Teklif ve Ödeme",
                    "purpose": "Ahmet Yılmaz teklifi ile Mehmet Demir ödemesinin ayrıştırılması.",
                    "scope": "İki ayrı bölüm",
                    "overall_summary": "Ahmet Yılmaz 12.500 TL teklif vermiş; Mehmet Demir adına 12.500 TL ödeme yapılmıştır.",
                    "key_entities": ["Ahmet Yılmaz", "Mehmet Demir"],
                }
            # Single retry for s2 succeeds cleanly with Mehmet Demir
            return {
                "summary": "Mehmet Demir adına 12.500 TL kesin ödeme yapıldı.",
                "key_concepts": ["ödeme"],
                "key_amounts": ["12.500 TL"],
                "key_dates": [],
                "exceptions_and_notes": [],
                "facts": [
                    {
                        "kind": "monetary_amount",
                        "value": "12.500 TL",
                        "entity": "Mehmet Demir",
                        "event": "ödeme",
                        "evidence_quote": "Mehmet Demir adına 12.500 TL kesin ödeme yapıldı.",
                    }
                ],
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_grouped_with_contamination)
        stats = e.deep_index_service.process_pending_jobs(batch_size=10, allow_grouped=True)
        assert stats["failed_count"] == 0
        assert stats["retries_count"] >= 1
        methods = {
            r["section_id"]: r["production_method"]
            for r in e.catalog._conn.execute("SELECT section_id, production_method FROM section_profiles").fetchall()
        }
        assert methods[s1_id] == "llm_grouped"
        assert methods[s2_id] == "llm_single"
        facts = e.catalog._conn.execute(
            "SELECT entity_name, event_name, char_start, char_end FROM extracted_facts WHERE run_id IS NOT NULL ORDER BY id"
        ).fetchall()
        assert [(f["entity_name"], f["event_name"]) for f in facts] == [
            ("Ahmet Yılmaz", "teklif"),
            ("Mehmet Demir", "ödeme"),
        ]
        assert facts[0]["char_end"] < facts[1]["char_start"]
    finally:
        e.close()


def test_exp5_long_document_tail_finding_never_silently_truncated(tmp_path: Path):
    """Deney 5: 6000 karakteri aşan bölümün son segmentindeki kritik bulgunun modele ulaşması ve kanıtlanması."""
    arch = tmp_path / "arch5"
    arch.mkdir()
    body = ("Zemin etüt sondaj çalışması günlük takip cetveli.\n" * 140) + "Son satır: 94.500 TL nakit teminat iade edildi.\n"
    (arch / "uzun_rapor.md").write_text(f"# Ana Rapor\n{body}", encoding="utf-8")
    e = _make_engine(tmp_path, arch, "exp5.db")
    try:
        e.scan_and_index([arch])

        def _seg_mock(prompt, json_schema, fallback_data=None, **_kw):
            if "document_type" in json_schema.get("properties", {}):
                return {
                    "document_type": "Takip Raporu",
                    "subject": "Sondaj ve Teminat",
                    "purpose": "Sondaj takibi ve 94.500 TL teminat iadesinin kaydı.",
                    "scope": "Tam rapor",
                    "overall_summary": "Raporda 94.500 TL nakit teminat iadesi yer almaktadır.",
                    "key_entities": [],
                }
            if "94.500 TL" in prompt:
                return {
                    "summary": "Son kısımda 94.500 TL nakit teminat iade edildiği belirtilmiştir.",
                    "key_concepts": ["teminat iadesi"],
                    "key_amounts": ["94.500 TL"],
                    "key_dates": [],
                    "exceptions_and_notes": [],
                    "facts": [
                        {
                            "kind": "monetary_amount",
                            "value": "94.500 TL",
                            "event": "teminat iadesi",
                            "evidence_quote": "Son satır: 94.500 TL nakit teminat iade edildi.",
                        }
                    ],
                }
            return {
                "summary": "Zemin etüt sondaj çalışması günlük takip cetveli bölümüdür.",
                "key_concepts": ["sondaj"],
                "key_amounts": [],
                "key_dates": [],
                "exceptions_and_notes": [],
                "facts": [],
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_seg_mock)
        stats = e.deep_index_service.process_pending_jobs(batch_size=10, allow_grouped=False)
        assert stats["failed_count"] == 0
        fact = e.catalog._conn.execute("SELECT fact_value, char_start, char_end FROM extracted_facts").fetchone()
        assert fact["fact_value"] == "94.500 TL"
        assert fact["char_start"] > 6000
    finally:
        e.close()


def test_exp6_chat_model_decoupled_stop_resume_and_idempotency(tmp_path: Path, monkeypatch):
    """Deney 6: Sohbet modeli değişikliği analiz modelini bozmaz; durdurma/yeniden başlatma kayıp/çift üretmez."""
    arch = tmp_path / "arch6"
    arch.mkdir()
    (arch / "belge.md").write_text("# B1\nSüre 30 gün.\n\n# B2\nBedel 45.000 TL.\n", encoding="utf-8")
    vm = MainViewModel(allowed_roots=[arch], db_path=tmp_path / "exp6.db")
    try:
        vm.scan_vm.run_archive_scan([arch])
        default_deep = vm.jobs_vm.get_model_settings()["active_model"]
        assert default_deep == "qwen3.5:4b"

        # Changing chat model must NOT alter deep analysis model
        vm.engine.provider.ollama_model = "gemma3:12b"
        assert vm.jobs_vm.get_model_settings()["active_model"] == "qwen3.5:4b"
        assert vm.engine.ollama.llm_model == "qwen3.5:4b"

        calls = {"n": 0}

        def _pause_on_second(prompt, json_schema, fallback_data=None, **_kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise AnalysisPaused("Kullanıcı isteğiyle durduruldu")
            if "document_type" in json_schema.get("properties", {}):
                return {
                    "document_type": "Not",
                    "subject": "Süre ve Bedel",
                    "purpose": "Belge süresini ve bedelini kaydetmek.",
                    "scope": "B1 ve B2",
                    "overall_summary": "Süre 30 gün, bedel 45.000 TL.",
                    "key_entities": [],
                }
            if "30 gün" in prompt:
                return {"summary": "Süre 30 gün.", "key_concepts": [], "key_amounts": [], "key_dates": ["30 gün"], "facts": []}
            return {"summary": "Bedel 45.000 TL.", "key_concepts": [], "key_amounts": ["45.000 TL"], "key_dates": [], "facts": []}

        vm.engine.ollama.generate_structured_json = MagicMock(side_effect=_pause_on_second)
        r1 = vm.engine.deep_index_service.process_pending_jobs(batch_size=10, allow_grouped=False)
        assert r1["blocked_reason"]
        assert r1["succeeded_count"] == 1

        # Resume -> finishes remaining without duplicating completed first job
        r2 = vm.engine.deep_index_service.process_pending_jobs(batch_size=10, allow_grouped=False)
        assert r2["failed_count"] == 0
        assert r2["succeeded_count"] == 2
        assert vm.engine.catalog.get_job_counts(active_only=True)["pending"] == 0

        # Running again does zero LLM calls
        calls_before = calls["n"]
        r3 = vm.engine.deep_index_service.process_pending_jobs(batch_size=10, allow_grouped=False)
        assert r3["processed_count"] == 0
        assert calls["n"] == calls_before
    finally:
        vm.close()


def test_exp7_cli_check_utf8_on_windows():
    """Windows redirected stdout altında `scripts/run_deep_index.py --check` geçerli UTF-8 JSON üretmelidir."""
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, str(root / "scripts" / "run_deep_index.py"), "--check", "--profile", "pilot_eg2"],
        cwd=str(root),
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode in (0, 1), proc.stderr.decode("utf-8", errors="replace")
    parsed = json.loads(proc.stdout.decode("utf-8"))
    assert parsed["runtime_profile"]["profile_name"] == "pilot_eg2"
    assert parsed["readiness"]["model"] == "qwen3.5:4b"
    assert "ready" in parsed["readiness"]
    expected_code = 0 if parsed["readiness"]["ready"] else 1
    assert proc.returncode == expected_code
