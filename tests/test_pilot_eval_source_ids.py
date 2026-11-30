"""Pilot değerlendirmesinde L1/L2 profil kimliği, L3 parça kimliği ve sürüm doğrulama testleri."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from services.retrieval_service import MultiLevelSearchResult
from scripts.evaluate_eg2_pilot import (
    _enrich_cached_item_with_live_catalog,
    _resolve_search_hit_source_and_version,
    evaluate_hit_grounding_details,
    evaluate_profile_questions,
)
from viewmodels.source_viewmodel import SourceViewModel


def _seed_multiversion_catalog(tmp_path: Path) -> tuple[CatalogModel, Path, Path]:
    archive = tmp_path / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    doc7_path = archive / "kazik_sartname.pdf"
    doc7_path.write_text("Sartname icerigi", encoding="utf-8")
    doc9_path = archive / "diger_belge.pdf"
    doc9_path.write_text("Diger belge", encoding="utf-8")

    db_path = tmp_path / "pilot_eval_test.db"
    catalog = CatalogModel(db_path)
    with catalog.atomic():
        catalog._conn.execute(
            """
            INSERT OR IGNORE INTO index_versions (id, version_tag, llm_model, embedding_model, prompt_template_version, chunking_strategy, created_at, is_current)
            VALUES (1, 'v-test-1', 'qwen3.5:4b', 'embeddinggemma-2:270m', 'p1', 'c1', '2026-11-20T00:00:00Z', 1)
            """
        )
        # Belge 7: iki sürüm (v1 pasif -> version_id=1, v2 aktif -> version_id=3)
        catalog._conn.execute(
            """
            INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
            VALUES (7, ?, 'kazik_sartname.pdf', '.pdf', 1024, '2026-11-20T00:00:00Z', 'sha_doc7_v2', 'teknik', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
            """,
            (str(doc7_path),),
        )
        catalog._conn.execute(
            """
            INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
            VALUES
              (1, 7, 1, 'sha_doc7_v1', 900, '2026-11-19T00:00:00Z', 0, '2026-11-19T00:00:00Z'),
              (3, 7, 2, 'sha_doc7_v2', 1024, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
            """
        )
        # Belge 9: ayrı belge ve kart (version_id=4)
        catalog._conn.execute(
            """
            INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
            VALUES (9, ?, 'diger_belge.pdf', '.pdf', 512, '2026-11-20T00:00:00Z', 'sha_doc9_v1', 'finans', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
            """,
            (str(doc9_path),),
        )
        catalog._conn.execute(
            """
            INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
            VALUES (4, 9, 1, 'sha_doc9_v1', 512, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
            """
        )

        # Bölümler
        catalog._conn.execute(
            """
            INSERT INTO sections (id, doc_id, version_id, section_id, title, level, parent_section_id, section_path, element_type, page_start, page_end, char_start, char_end, content)
            VALUES
              (50, 7, 1, 'sec-old', 'ESKİ KAZIK ÖZELLİKLERİ', 1, NULL, 'ESKİ KAZIK ÖZELLİKLERİ', 'section', 1, 1, 0, 80, 'Eski v1 kazık çapı 60 cm dir.'),
              (51, 7, 3, 'sec-donati', 'KAZIK DONATI DETAYI', 1, NULL, 'KAZIK DONATI DETAYI', 'section', 2, 3, 0, 120, 'Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.'),
              (52, 7, 3, 'sec-beton', 'BETON DÖKÜM KOŞULLARI', 1, NULL, 'BETON DÖKÜM KOŞULLARI', 'section', 4, 4, 121, 220, 'Tremi borusu ile su altında kesintisiz döküm yapılır.'),
              (53, 9, 4, 'sec-diger', 'DİĞER BELGE BÖLÜMÜ', 1, NULL, 'DİĞER BELGE BÖLÜMÜ', 'section', 1, 1, 0, 60, 'Alakasız finans notu.')
            """
        )

        # Parçalar (chunks)
        catalog._conn.execute(
            """
            INSERT INTO chunks (id, doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number, section_title, section_id, section_path)
            VALUES
              (101, 7, 1, 0, 'Eski v1 kazık çapı 60 cm dir.', 'eski v1 kazik capi 60 cm dir', 0, 80, 1, 'ESKİ KAZIK ÖZELLİKLERİ', 'sec-old', 'ESKİ KAZIK ÖZELLİKLERİ'),
              (305, 7, 3, 0, 'Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.', 'fore kazik capi 80 cm ve c35 45 beton kullanilacaktir', 0, 120, 2, 'KAZIK DONATI DETAYI', 'sec-donati', 'KAZIK DONATI DETAYI'),
              (306, 7, 3, 1, 'Tremi borusu ile su altında kesintisiz döküm yapılır.', 'tremi borusu ile su altinda kesintisiz dokum yapilir', 121, 220, 4, 'BETON DÖKÜM KOŞULLARI', 'sec-beton', 'BETON DÖKÜM KOŞULLARI'),
              (401, 9, 4, 0, 'Alakasız finans notu.', 'alakasiz finans notu', 0, 60, 1, 'DİĞER BELGE BÖLÜMÜ', 'sec-diger', 'DİĞER BELGE BÖLÜMÜ')
            """
        )

        # L2 section_profiles (id'ler doc_id=7 ile kasıtlı olarak tamamen farklı)
        catalog._conn.execute(
            """
            INSERT INTO section_profiles (id, doc_id, version_id, index_version_id, section_db_id, section_id, section_title, section_path, page_start, page_end, char_start, char_end, summary, normalized_summary, source_chunk_ids_json, created_at)
            VALUES
              (11, 7, 1, 1, 50, 'sec-old', 'ESKİ KAZIK ÖZELLİKLERİ', 'ESKİ KAZIK ÖZELLİKLERİ', 1, 1, 0, 80, 'Eski v1 60 cm kazık özeti.', 'eski v1 60 cm kazik ozeti', '[101]', '2026-11-19T00:00:00Z'),
              (81, 7, 3, 1, 51, 'sec-donati', 'KAZIK DONATI DETAYI', 'KAZIK DONATI DETAYI', 2, 3, 0, 120, 'Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.', 'fore kazik capi 80 cm ve c35 45 beton kullanilacaktir', '[305]', '2026-11-20T00:00:00Z'),
              (82, 7, 3, 1, 52, 'sec-beton', 'BETON DÖKÜM KOŞULLARI', 'BETON DÖKÜM KOŞULLARI', 4, 4, 121, 220, 'Tremi borusu ile döküm özeti.', 'tremi borusu ile dokum ozeti', '[306]', '2026-11-20T00:00:00Z'),
              (91, 9, 4, 1, 53, 'sec-diger', 'DİĞER BELGE BÖLÜMÜ', 'DİĞER BELGE BÖLÜMÜ', 1, 1, 0, 60, 'Diğer belge bölüm özeti.', 'diger belge bolum ozeti', '[401]', '2026-11-20T00:00:00Z')
            """
        )

        # L1 document_profiles (id=10 v1, id=81 v2 -> doc_id=7; id=92 -> doc_id=9)
        catalog._conn.execute(
            """
            INSERT INTO document_profiles (id, doc_id, version_id, index_version_id, document_type, subject, purpose, scope, overall_summary, normalized_summary, section_profile_ids_json, created_at)
            VALUES
              (10, 7, 1, 1, 'teknik', 'Eski Şartname v1', 'Eski sürüm', 'v1', 'Eski v1 belge özeti.', 'eski v1 belge ozeti', '[11]', '2026-11-19T00:00:00Z'),
              (81, 7, 3, 1, 'teknik', 'Kazık Şartnamesi v2', 'Güncel', 'v2', 'Fore kazık çapı 80 cm teknik şartnamesidir.', 'fore kazik capi 80 cm teknik sartnamesidir', '[81, 82]', '2026-11-20T00:00:00Z'),
              (92, 9, 4, 1, 'finans', 'Diğer Belge', 'Finans', 'genel', 'Finans belgesi özeti.', 'finans belgesi ozeti', '[91]', '2026-11-20T00:00:00Z')
            """
        )

    return catalog, archive, db_path


def test_resolve_search_hit_source_and_version_uses_profile_and_chunk_ids() -> None:
    """L1/L2 için metadata.profile_id, L3 için chunk_id kullanılmalı; doc_id yedek yapılmamalıdır."""
    l1_hit = MultiLevelSearchResult(
        level=1,
        doc_id=7,
        score=0.95,
        title="[Belge Kartı] Kazık Şartnamesi",
        content="Konu: Kazık Şartnamesi",
        file_path="archive/kazik_sartname.pdf",
        file_name="kazik_sartname.pdf",
        metadata={"profile_id": 81, "version_id": 3},
    )
    l2_hit = MultiLevelSearchResult(
        level=2,
        doc_id=7,
        score=0.91,
        title="[Bölüm Kartı] KAZIK DONATI DETAYI",
        content="Fore kazık çapı 80 cm",
        file_path="archive/kazik_sartname.pdf",
        file_name="kazik_sartname.pdf",
        section_id="sec-donati",
        page_number=2,
        metadata={"profile_id": 81, "version_id": 3},
    )
    l3_hit = MultiLevelSearchResult(
        level=3,
        doc_id=7,
        score=0.89,
        title="[Orijinal Parça] kazik_sartname.pdf #305",
        content="Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.",
        file_path="archive/kazik_sartname.pdf",
        file_name="kazik_sartname.pdf",
        section_id="sec-donati",
        chunk_id=305,
        page_number=2,
        metadata={"version_id": 3},
    )
    missing_l2 = MultiLevelSearchResult(
        level=2,
        doc_id=7,
        score=0.50,
        title="[Bölüm Kartı] Eksik",
        content="Özet",
        file_path="archive/kazik_sartname.pdf",
        file_name="kazik_sartname.pdf",
        metadata={},
    )
    missing_l3 = MultiLevelSearchResult(
        level=3,
        doc_id=7,
        score=0.40,
        title="[Orijinal Parça] Eksik",
        content="Metin",
        file_path="archive/kazik_sartname.pdf",
        file_name="kazik_sartname.pdf",
        chunk_id=None,
        metadata={},
    )

    r1 = _resolve_search_hit_source_and_version(l1_hit)
    r2 = _resolve_search_hit_source_and_version(l2_hit)
    r3 = _resolve_search_hit_source_and_version(l3_hit)
    r_m2 = _resolve_search_hit_source_and_version(missing_l2)
    r_m3 = _resolve_search_hit_source_and_version(missing_l3)

    assert r1 == {"level": 1, "source_id": 81, "version_id": 3, "source_kind": None}
    assert r2 == {"level": 2, "source_id": 81, "version_id": 3, "source_kind": None}
    assert r3 == {"level": 3, "source_id": 305, "version_id": 3, "source_kind": "chunk"}
    assert r_m2 == {"level": 2, "source_id": None, "version_id": None, "source_kind": None}
    assert r_m3 == {"level": 3, "source_id": None, "version_id": None, "source_kind": None}


def test_catalog_verification_mismatches_multiversion_and_missing_ids(tmp_path: Path) -> None:
    """Çok kartlı/çok sürümlü geçici katalogda doğru eşleşme, çapraz belge/sürüm hatası ve eksik kimlikte unverifiable davranışını doğrular."""
    catalog, archive, _db_path = _seed_multiversion_catalog(tmp_path)

    class _DummyEngine:
        def __init__(self, cat: CatalogModel, allowed: list[Path]) -> None:
            from services.document_profile_service import DocumentProfileService

            class _Sec:
                def is_path_allowed(self, p: Path) -> bool:
                    rp = p.resolve()
                    return any(rp == a.resolve() or a.resolve() in rp.parents for a in allowed)

            self.catalog = cat
            self.security_policy = _Sec()
            self.profile_service = DocumentProfileService(cat)

    source_vm = SourceViewModel(_DummyEngine(catalog, [archive]))
    try:
        q_spec = {
            "id": "Q-MV",
            "expected_doc_ids": [7],
            "expected_file_names": ["kazik_sartname.pdf"],
            "expected_version_id": 3,
            "expected_page": 2,
            "expected_section": "KAZIK DONATI DETAYI",
        }

        # 1) L2 doğru kart (#81, v2 -> version_id=3, doc_id=7) + gerçek SourceViewModel.trace
        item_ok_l2 = _enrich_cached_item_with_live_catalog(
            catalog,
            q_spec,
            {
                "id": "Q-MV",
                "top_results": [
                    {
                        "doc_id": 7,
                        "version_id": 3,
                        "file_name": "kazik_sartname.pdf",
                        "level": 2,
                        "source_id": 81,
                        "page_number": 2,
                        "section_id": "sec-donati",
                        "section_title": "KAZIK DONATI DETAYI",
                        "excerpt": "Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.",
                    }
                ],
            },
            source_vm=source_vm,
        )
        tr_ok = item_ok_l2["top_results"][0]
        assert tr_ok["catalog_record_verified"] is True
        assert item_ok_l2["grounding"]["version_status"] == "passed"
        assert item_ok_l2["grounding"]["location_status"] == "passed"
        assert item_ok_l2["grounding"]["excerpt_status"] == "passed"
        trace_l2 = source_vm.trace(2, 81)
        assert trace_l2["trace"]["doc_id"] == 7
        assert trace_l2["version_id"] == 3

        # 2) L1 başka bir belgenin kartına işaret ediyor (doc_id=7 ama profile_id=92 doc_id=9'a ait!)
        item_wrong_doc = _enrich_cached_item_with_live_catalog(
            catalog,
            {"id": "Q-WD", "expected_doc_ids": [7], "expected_file_names": ["kazik_sartname.pdf"], "expected_version_id": 3},
            {
                "id": "Q-WD",
                "top_results": [
                    {
                        "doc_id": 7,
                        "version_id": 3,
                        "file_name": "kazik_sartname.pdf",
                        "level": 1,
                        "source_id": 92,
                        "excerpt": "Finans belgesi özeti.",
                    }
                ],
            },
            source_vm=source_vm,
        )
        assert item_wrong_doc["top_results"][0]["catalog_record_verified"] is False
        assert "farklı belgeye ait" in item_wrong_doc["top_results"][0]["catalog_mismatch_reason"]
        assert item_wrong_doc["grounding"]["version_status"] == "failed"

        # 3) Eski sürüm kartı (profile_id=11 -> version_id=1) ama atıf v2 (version_id=3) iddia ediyor
        item_wrong_ver = _enrich_cached_item_with_live_catalog(
            catalog,
            q_spec,
            {
                "id": "Q-WV",
                "top_results": [
                    {
                        "doc_id": 7,
                        "version_id": 3,
                        "file_name": "kazik_sartname.pdf",
                        "level": 2,
                        "source_id": 11,
                        "page_number": 1,
                        "section_id": "sec-old",
                        "section_title": "ESKİ KAZIK ÖZELLİKLERİ",
                        "excerpt": "Eski v1 60 cm kazık özeti.",
                    }
                ],
            },
            source_vm=source_vm,
        )
        assert item_wrong_ver["top_results"][0]["catalog_record_verified"] is False
        assert "sürüm uyuşmazlığı" in item_wrong_ver["top_results"][0]["catalog_mismatch_reason"]
        assert item_wrong_ver["grounding"]["version_status"] == "failed"

        # 4) Katalogda olmayan source_id -> failed
        item_missing_row = _enrich_cached_item_with_live_catalog(
            catalog,
            q_spec,
            {
                "id": "Q-MR",
                "top_results": [
                    {
                        "doc_id": 7,
                        "version_id": 3,
                        "file_name": "kazik_sartname.pdf",
                        "level": 3,
                        "source_id": 99999,
                        "source_kind": "chunk",
                        "page_number": 2,
                        "excerpt": "Fore kazık çapı 80 cm",
                    }
                ],
            },
            source_vm=source_vm,
        )
        assert item_missing_row["top_results"][0]["catalog_record_verified"] is False
        assert item_missing_row["grounding"]["version_status"] == "failed"

        # 5) Eksik kimlikler (`source_id=None`, `version_id=None`) -> aktif sürümle doldurulmamalı (`unverifiable`)
        item_unverifiable = _enrich_cached_item_with_live_catalog(
            catalog,
            q_spec,
            {
                "id": "Q-UV",
                "top_results": [
                    {
                        "doc_id": 7,
                        "version_id": None,
                        "file_name": "kazik_sartname.pdf",
                        "level": 2,
                        "source_id": None,
                        "page_number": 2,
                        "section_title": "KAZIK DONATI DETAYI",
                        "excerpt": "Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.",
                    }
                ],
            },
            source_vm=source_vm,
        )
        tr_uv = item_unverifiable["top_results"][0]
        assert tr_uv["source_id"] is None
        assert tr_uv["version_id"] is None
        assert tr_uv["catalog_record_verified"] is None
        assert item_unverifiable["grounding"]["version_status"] == "unverifiable"

        # İddia doğrulama da uyumsuz sürüm/belge kartında reddedilmeli
        claim_reject = evaluate_hit_grounding_details(
            catalog,
            q_spec,
            item_wrong_doc["top_results"],
            answer_text="Fore kazık çapı 80 cm olacaktır.",
            source_vm=source_vm,
        )
        assert claim_reject["version_status"] == "failed"
        assert claim_reject["claim_status"] == "failed"
    finally:
        catalog.close()


def test_evaluate_profile_questions_end_to_end_scoring_and_trace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`evaluate_profile_questions` gerçek geçici katalog, profil JSON'u ve `SourceViewModel.trace` ile L1/L2/L3 puanlamasını uçtan uca doğrular."""
    catalog, archive, db_path = _seed_multiversion_catalog(tmp_path)
    catalog.close()

    qd_path = tmp_path / "pilot_eval.qdrant"
    qd_path.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "profile.json"
    cfg_path.write_text(
        json.dumps(
            {
                "active_profile": "test_eg2",
                "profiles": {
                    "test_eg2": {
                        "db_path": str(db_path),
                        "qdrant_path": str(qd_path),
                        "collection_name": "test_eg2_col",
                        "embedding_model": "embeddinggemma-2:270m",
                        "expected_dim": 768,
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr("models.settings_model.DEFAULT_PROFILE_PATH", cfg_path)
    monkeypatch.setattr("scripts.evaluate_eg2_pilot.archive_roots", lambda: [archive])
    monkeypatch.setattr(
        "scripts.evaluate_eg2_pilot.resolve_runtime_profile",
        lambda profile_name="": {
            "profile_name": profile_name or "test_eg2",
            "db_path": str(db_path),
            "qdrant_path": str(qd_path),
            "collection_name": "test_eg2_col",
            "embedding_model": "embeddinggemma-2:270m",
        },
    )

    l1_hit = MultiLevelSearchResult(
        level=1,
        doc_id=7,
        score=0.95,
        title="[Belge Kartı] Kazık Şartnamesi v2",
        content="Fore kazık çapı 80 cm teknik şartnamesidir.",
        file_path=str(archive / "kazik_sartname.pdf"),
        file_name="kazik_sartname.pdf",
        metadata={"profile_id": 81, "version_id": 3},
    )
    l2_hit = MultiLevelSearchResult(
        level=2,
        doc_id=7,
        score=0.92,
        title="[Bölüm Kartı] KAZIK DONATI DETAYI",
        content="Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.",
        file_path=str(archive / "kazik_sartname.pdf"),
        file_name="kazik_sartname.pdf",
        section_id="sec-donati",
        page_number=2,
        metadata={"profile_id": 81, "version_id": 3},
    )
    l3_hit = MultiLevelSearchResult(
        level=3,
        doc_id=7,
        score=0.90,
        title="[Orijinal Parça] kazik_sartname.pdf #305",
        content="Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.",
        file_path=str(archive / "kazik_sartname.pdf"),
        file_name="kazik_sartname.pdf",
        section_id="sec-donati",
        chunk_id=305,
        page_number=2,
        metadata={"version_id": 3},
    )
    missing_id_hit = MultiLevelSearchResult(
        level=2,
        doc_id=7,
        score=0.70,
        title="[Bölüm Kartı] Kimliksiz",
        content="Fore kazık çapı 80 cm ve C35/45 beton kullanılacaktır.",
        file_path=str(archive / "kazik_sartname.pdf"),
        file_name="kazik_sartname.pdf",
        section_id="sec-donati",
        page_number=2,
        metadata={},
    )

    def _fake_search_multi(_self: EngineModel, query: str, top_k: int = 5, max_per_document: int = 2) -> list[MultiLevelSearchResult]:
        _ = (top_k, max_per_document)
        if "kimliksiz" in query:
            return [missing_id_hit]
        if "belge" in query:
            return [l1_hit]
        if "bolum" in query:
            return [l2_hit]
        return [l3_hit]

    monkeypatch.setattr(EngineModel, "search_multi_level", _fake_search_multi)
    monkeypatch.setattr(EngineModel, "search_vector", lambda _self, query, top_k=5: [l3_hit])

    questions = [
        {
            "id": "Q1-L1",
            "category": "teknik",
            "critical": True,
            "question": "belge ozeti nedir?",
            "expected_doc_ids": [7],
            "expected_file_names": ["kazik_sartname.pdf"],
            "expected_version_id": 3,
        },
        {
            "id": "Q2-L2",
            "category": "teknik",
            "critical": True,
            "question": "bolum kazik donati detayi nedir?",
            "expected_doc_ids": [7],
            "expected_file_names": ["kazik_sartname.pdf"],
            "expected_version_id": 3,
            "expected_page": 2,
            "expected_section": "KAZIK DONATI DETAYI",
        },
        {
            "id": "Q3-L3",
            "category": "teknik",
            "critical": True,
            "question": "parca fore kazik capi nedir?",
            "expected_doc_ids": [7],
            "expected_file_names": ["kazik_sartname.pdf"],
            "expected_version_id": 3,
            "expected_page": 2,
            "expected_section": "KAZIK DONATI DETAYI",
        },
        {
            "id": "Q4-MISSING",
            "category": "teknik",
            "critical": False,
            "question": "kimliksiz sonuc",
            "expected_doc_ids": [7],
            "expected_file_names": ["kazik_sartname.pdf"],
            "expected_version_id": 3,
            "expected_page": 2,
            "expected_section": "KAZIK DONATI DETAYI",
        },
    ]

    report = evaluate_profile_questions("test_eg2", questions=questions, top_k=5)
    by_id: dict[str, dict[str, Any]] = {it["id"]: it for it in report["items"]}

    assert by_id["Q1-L1"]["top_results"][0]["source_id"] == 81
    assert by_id["Q1-L1"]["top_results"][0]["version_id"] == 3
    assert by_id["Q1-L1"]["top_results"][0]["catalog_record_verified"] is True
    assert by_id["Q1-L1"]["grounding"]["version_status"] == "passed"

    assert by_id["Q2-L2"]["top_results"][0]["source_id"] == 81
    assert by_id["Q2-L2"]["top_results"][0]["version_id"] == 3
    assert by_id["Q2-L2"]["top_results"][0]["catalog_record_verified"] is True
    assert by_id["Q2-L2"]["grounding"]["version_status"] == "passed"
    assert by_id["Q2-L2"]["grounding"]["location_status"] == "passed"
    assert by_id["Q2-L2"]["grounding"]["excerpt_status"] == "passed"

    assert by_id["Q3-L3"]["top_results"][0]["source_id"] == 305
    assert by_id["Q3-L3"]["top_results"][0]["source_kind"] == "chunk"
    assert by_id["Q3-L3"]["top_results"][0]["version_id"] == 3
    assert by_id["Q3-L3"]["top_results"][0]["catalog_record_verified"] is True
    assert by_id["Q3-L3"]["grounding"]["version_status"] == "passed"
    assert by_id["Q3-L3"]["grounding"]["excerpt_status"] == "passed"

    # Kimliği eksik L2 sonucunda doc_id=7 veya aktif sürüm yedeklenmemeli!
    assert by_id["Q4-MISSING"]["top_results"][0]["source_id"] is None
    assert by_id["Q4-MISSING"]["top_results"][0]["version_id"] is None
    assert by_id["Q4-MISSING"]["top_results"][0]["catalog_record_verified"] is None
    assert by_id["Q4-MISSING"]["grounding"]["version_status"] == "unverifiable"

    # Özet puanlama: 4 belgenin 4'ü bulundu; 3 sürüm doğrulandı (4.'sü unverifiable payda dışı)
    gran = report["granular_grounding"]
    assert gran["document_hit_count"] == 4
    assert gran["version_match_count"] == 3
    assert gran["version_match_total"] == 3
    assert gran["criteria_breakdown"]["version_accuracy"]["passed"] == 3
    assert gran["criteria_breakdown"]["version_accuracy"]["unverifiable"] == 1
