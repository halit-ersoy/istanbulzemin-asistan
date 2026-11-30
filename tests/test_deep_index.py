"""İstanbulzemin AI — Faz 2 Hiyerarşik Veri Modeli ve RAPTOR Doğrulama Testleri.

Doğrulanan Faz 2 Gereksinimleri:
1. 3 Seviyeli Temsil:
   - Seviye 1: Belge Anlam Kartı (`document_profiles`)
   - Seviye 2: Bölüm Anlam Kartları (`section_profiles`)
   - Seviye 3: Orijinal İçerik (`chunks`, `cells`, `extracted_facts`)
2. Veritabanı Yeni Tabloları:
   - `document_versions` (Dosya sürümleri ve SHA-256)
   - `index_versions` (Model ve şablon sürümleri)
   - `sections` (Başlık ve madde hiyerarşisi)
   - `section_profiles` (Bölüm özetleri ve anahtar kavramlar)
   - `document_profiles` (Belge anlam kartları)
   - `extracted_facts` (Kaynaklı bilgi ve varlıklar)
   - `processing_jobs` (İşlem kuyruğu)
3. Faz 2 Tamamlanma Kriteri:
   - Her anlam kartından orijinal dosyaya, sayfaya ve ilgili parçaya (`chunks`) tam geri dönüş yapılabilmesi (`SourceTraceabilityChain`).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

import pytest

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.document_profile_service import DocumentProfileService
from services.faz0_benchmark_service import build_pilot_archive


class _Faz2Env(TypedDict):
    root_dir: Path
    db_file: Path
    engine: EngineModel
    catalog: CatalogModel
    profile_service: DocumentProfileService


@pytest.fixture(scope="module")
def faz2_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Faz2Env]:
    root_dir = tmp_path_factory.mktemp("faz2_archive")
    db_file = tmp_path_factory.mktemp("faz2_db") / "catalog_faz2.sqlite"
    build_pilot_archive(root_dir)

    policy = SecurityPolicy(allowed_roots=[root_dir])
    engine = EngineModel(
        security_policy=policy,
        db_path=db_file,
        use_structural_chunking=True,
        build_hierarchical_profiles=True,
    )
    engine.scan_and_index([root_dir])
    yield _Faz2Env(
        root_dir=root_dir,
        db_file=db_file,
        engine=engine,
        catalog=engine.catalog,
        profile_service=engine.profile_service,
    )
    engine.close()


def test_faz2_01_all_seven_tables_populated(faz2_env):
    """Faz 2 gereksinimi: 7 yeni tablonun eksiksiz oluşturulup doldurulması."""
    catalog: CatalogModel = faz2_env["catalog"]
    stats = catalog.get_catalog_stats()

    assert stats["total_documents"] == 19
    assert stats["total_document_versions"] == 19
    assert stats["total_sections"] >= 50
    assert stats["total_section_profiles"] >= 50
    assert stats["total_document_profiles"] == 14  # 14 sağlıklı belgenin anlam kartları
    assert stats["total_extracted_facts"] >= 15
    assert stats["total_processing_jobs"] >= 60


def test_faz2_02_document_versions_active_and_sha256(faz2_env):
    catalog: CatalogModel = faz2_env["catalog"]
    doc = catalog._conn.execute("SELECT id FROM documents WHERE is_indexed = 1 LIMIT 1").fetchone()
    doc_id = doc["id"]

    ver = catalog.get_active_document_version(doc_id)
    assert ver is not None
    assert ver["version_number"] == 1
    assert len(ver["sha256"]) == 64
    assert ver["is_active"] == 1


def test_faz2_03_section_profiles_contain_summaries_and_concepts(faz2_env):
    catalog: CatalogModel = faz2_env["catalog"]
    sp_row = catalog._conn.execute(
        "SELECT * FROM section_profiles WHERE section_title LIKE '%MADDE%' LIMIT 1"
    ).fetchone()
    assert sp_row is not None
    assert len(sp_row["summary"]) > 10
    assert "source_chunk_ids_json" in sp_row.keys()


def test_faz2_04_traceability_from_section_profile_to_source_chunks(faz2_env):
    """Faz 2 Tamamlanma Kriteri: Bölüm anlam kartından orijinal dosya, sayfa ve chunk'a geri dönüş."""
    profile_service: DocumentProfileService = faz2_env["profile_service"]
    catalog: CatalogModel = faz2_env["catalog"]

    sp_row = catalog._conn.execute("SELECT id FROM section_profiles LIMIT 1").fetchone()
    sp_id = sp_row["id"]

    chain = profile_service.trace(level=2, item_id=sp_id)
    assert chain is not None
    assert chain.level == 2
    assert chain.file_name != ""
    assert Path(chain.file_path).exists()
    # Word and Excel have no reliable physical page number; 0 means unknown.
    assert chain.page_start >= 0
    assert len(chain.source_chunks) >= 1
    assert "text" in chain.source_chunks[0]


def test_faz2_05_traceability_from_document_profile_to_root(faz2_env):
    """Faz 2 Tamamlanma Kriteri: Belge anlam kartından orijinal belgeye ve tüm alt parçalara geri dönüş."""
    profile_service: DocumentProfileService = faz2_env["profile_service"]
    catalog: CatalogModel = faz2_env["catalog"]

    dp_row = catalog._conn.execute("SELECT id FROM document_profiles LIMIT 1").fetchone()
    dp_id = dp_row["id"]

    chain = profile_service.trace(level=1, item_id=dp_id)
    assert chain is not None
    assert chain.level == 1
    assert chain.file_name != ""
    assert len(chain.source_chunks) >= 1
    assert chain.char_end > 0


def test_faz2_06_traceability_from_extracted_fact_to_chunk(faz2_env):
    """Faz 2 Tamamlanma Kriteri: Çıkarılan olgudan (fact) orijinal parçaya geri dönüş."""
    profile_service: DocumentProfileService = faz2_env["profile_service"]
    catalog: CatalogModel = faz2_env["catalog"]

    fact_row = catalog._conn.execute("SELECT id FROM extracted_facts LIMIT 1").fetchone()
    assert fact_row is not None
    fact_id = fact_row["id"]

    chain = profile_service.trace(level=3, item_id=fact_id)
    assert chain is not None
    assert chain.level == 3
    assert chain.file_name != ""
    assert len(chain.source_chunks) == 1


def test_faz2_07_processing_jobs_status_and_idempotency(faz2_env):
    catalog: CatalogModel = faz2_env["catalog"]
    completed_jobs = catalog._conn.execute(
        "SELECT COUNT(*) FROM processing_jobs WHERE status = 'pending'"
    ).fetchone()[0]
    assert completed_jobs >= 60

    # Rescan durumunda aynı görevlerin tekrar sıfırlanmadığını doğrula
    engine: EngineModel = faz2_env["engine"]
    engine.scan_and_index([faz2_env["root_dir"]])
    after_jobs = catalog._conn.execute("SELECT COUNT(*) FROM processing_jobs").fetchone()[0]
    assert after_jobs == completed_jobs
