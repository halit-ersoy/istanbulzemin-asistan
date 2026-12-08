"""İstanbulzemin AI — Faz 3 Hafta Sonu Derin Anlamlandırma Motoru Testleri.

Doğrulanan Faz 3 Kriterleri:
1. Qwen JSON Şemalı Yapılandırılmış Çıktı:
   - Bölüm özetleri şeması (`summary`, `key_concepts`, `key_amounts`, `key_dates`)
   - Belge anlam kartı şeması (`document_type`, `subject`, `purpose`, `scope`, `overall_summary`, `key_entities`)
2. Kesintiye Dayanıklılık (Fault Tolerance & Resumption):
   - Her bölüm ayrı bir görev (`processing_jobs`) olarak çalışır.
   - Başarılı görevler tekrar işlenmez (`completed` korunur).
   - Hatalı görevler `max_retries` sınırıyla yeniden denenir.
   - Bilgisayar kapanması / model çökmesi simülasyonu sonrasında işçi kaldığı yerden devam eder.
3. Arka Plan İşçisi (`IndexingWorker`):
   - `run_worker_cycle` ile işleme hızı, süre ve kalan iş miktarını hatasız raporlar.
"""

from __future__ import annotations

from pathlib import Path
from typing import TypedDict
from unittest.mock import MagicMock

import pytest

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import JobStatus, JobType, ProcessingJobRecord, SecurityPolicy
from services.deep_index_service import (
    DOCUMENT_PROFILE_JSON_SCHEMA,
    SECTION_SUMMARY_JSON_SCHEMA,
    DeepIndexService,
)
from services.faz0_benchmark_service import build_pilot_archive
from workers.indexing_worker import IndexingWorker


class _Faz3Env(TypedDict):
    root_dir: Path
    db_file: Path
    engine: EngineModel
    catalog: CatalogModel
    service: DeepIndexService
    worker: IndexingWorker


@pytest.fixture
def faz3_env(tmp_path: Path) -> _Faz3Env:
    root_dir = tmp_path / "archive"
    db_file = tmp_path / "catalog_faz3.sqlite"
    build_pilot_archive(root_dir)

    policy = SecurityPolicy(allowed_roots=[root_dir])
    engine = EngineModel(
        security_policy=policy,
        db_path=db_file,
        use_structural_chunking=True,
        build_hierarchical_profiles=True,
    )
    engine.scan_and_index([root_dir])
    def model_result(prompt, json_schema, fallback_data=None):
        return {key: ([] if spec['type'] == 'array' else (False if spec['type'] == 'boolean' else 'Test modelinin kaynak özeti'))
                for key, spec in json_schema['properties'].items()}
    engine.deep_model.generate_structured_json = MagicMock(side_effect=model_result)
    model_name = "qwen3.5:4b"
    share = engine.shared_models.register("Test worker", model_name)
    engine.shared_models.poll(share["id"], share["token"], model_name)
    engine.deep_model.llm_model = "shared:" + share["id"]
    # Complete real queued jobs with an explicit model double before testing resumption.
    engine.run_deep_index_cycle(max_jobs=200)

    return {
        "root_dir": root_dir,
        "db_file": db_file,
        "engine": engine,
        "catalog": engine.catalog,
        "service": engine.deep_index_service,
        "worker": engine.worker,
    }


def test_faz3_01_json_schemas_contain_required_fields():
    """Faz 3 Kriteri: Ollama/Qwen yapılandırılmış JSON şemalarının doğrulanması."""
    assert "summary" in SECTION_SUMMARY_JSON_SCHEMA["properties"]
    assert "key_concepts" in SECTION_SUMMARY_JSON_SCHEMA["properties"]
    assert "key_amounts" in SECTION_SUMMARY_JSON_SCHEMA["properties"]
    assert "key_dates" in SECTION_SUMMARY_JSON_SCHEMA["properties"]

    assert "document_type" in DOCUMENT_PROFILE_JSON_SCHEMA["properties"]
    assert "subject" in DOCUMENT_PROFILE_JSON_SCHEMA["properties"]
    assert "overall_summary" in DOCUMENT_PROFILE_JSON_SCHEMA["properties"]


def test_faz3_02_deep_index_resumes_from_pending_jobs(faz3_env):
    """Faz 3 Tamamlanma Kriteri: Kesintiden sonra kaldığı yerden devam edebilme."""
    catalog = faz3_env["catalog"]
    service: DeepIndexService = faz3_env["service"]

    # Simülasyon: 5 görevi 'pending' durumuna çekerek kesinti anını taklit et
    catalog._conn.execute(
        "UPDATE processing_jobs SET status = 'pending' WHERE id IN "
        "(SELECT id FROM processing_jobs WHERE index_version_id = ? ORDER BY id LIMIT 5)",
        (catalog.get_current_index_version_id(),),
    )
    catalog._conn.commit()

    pending_before = catalog.get_job_counts()["pending"]
    assert pending_before == 5

    # İşçiyi çalıştır ve bu görevlerin tamamlanmasını sağla
    result = service.process_pending_jobs(batch_size=10)
    assert result["processed_count"] == 5
    assert result["succeeded_count"] == 5
    assert result["failed_count"] == 0

    pending_after = catalog.get_job_counts()["pending"]
    assert pending_after == 0


def test_faz3_03_completed_jobs_never_reprocessed(faz3_env):
    """Faz 3 İlkesi: Başarılı görevler tekrar işlenmez."""
    service: DeepIndexService = faz3_env["service"]
    catalog = faz3_env["catalog"]

    completed_before = catalog.get_job_counts()["completed"]
    assert completed_before > 0

    # Kuyrukta hiç pending yokken işçi çağrıldığında 0 iş işlemelidir
    res = service.process_pending_jobs(batch_size=50)
    assert res["processed_count"] == 0
    assert res["remaining_pending"] == 0


def test_faz3_04_failed_job_retries_up_to_max_retries(faz3_env):
    """Faz 3 Dayanıklılığı: Hatalı görevler sınırlı sayıda (max_retries) yeniden denenir."""
    catalog = faz3_env["catalog"]
    service: DeepIndexService = faz3_env["service"]

    # Var olan geçerli bir doc ve section al (Foreign Key hatası almamak için)
    sec_row = catalog._conn.execute("SELECT id, doc_id FROM sections LIMIT 1").fetchone()
    doc_id = sec_row["doc_id"]
    sec_id = sec_row["id"]
    ver = catalog.get_active_document_version(doc_id)

    # Simüle edilmiş arıza görevi ekle (max_retries = 2)
    bad_job = ProcessingJobRecord(
        doc_id=doc_id,
        version_id=ver["id"],
        index_version_id=catalog.get_current_index_version_id(),
        section_db_id=sec_id,
        job_type=JobType.SECTION_PROFILE,
        status=JobStatus.PENDING,
        attempt_count=0,
        max_retries=2,
    )
    # Clear the checkpoint for this job so a fresh model call can fail.
    catalog._conn.execute(
        "DELETE FROM analysis_segments WHERE job_id IN (SELECT id FROM processing_jobs "
        "WHERE doc_id = ? AND section_db_id = ? AND index_version_id = ?)",
        (doc_id, sec_id, bad_job.index_version_id),
    )
    catalog._conn.execute(
        "DELETE FROM processing_jobs WHERE doc_id = ? AND section_db_id = ? AND index_version_id = ?",
        (doc_id, sec_id, bad_job.index_version_id),
    )
    job_id = catalog.enqueue_processing_job(bad_job)

    # 1. Deneme: Model arızası fırlat
    orig_generate = service.model.generate_structured_json
    service.model.generate_structured_json = MagicMock(side_effect=RuntimeError("GPU OOM / Model Hatası"))

    try:
        service.process_pending_jobs(batch_size=1)
        j1 = catalog._conn.execute("SELECT attempt_count, status FROM processing_jobs WHERE id = ?", (job_id,)).fetchone()
        assert j1["attempt_count"] == 1
        assert j1["status"] == JobStatus.PENDING.value  # Yeniden denenmek üzere pending kalır

        # 2. Deneme: max_retries sınırına ulaşır ve 'failed' olur
        service.process_pending_jobs(batch_size=1)
        j2 = catalog._conn.execute("SELECT attempt_count, status FROM processing_jobs WHERE id = ?", (job_id,)).fetchone()
        assert j2["attempt_count"] >= 2
        assert j2["status"] == JobStatus.FAILED.value  # Max retries aşıldı, failed olarak işaretlenir
    finally:
        service.model.generate_structured_json = orig_generate


def test_faz3_05_indexing_worker_cycle_and_speed_measurement(faz3_env):
    """Faz 3 Worker: İşleme süresi, hızı ve durum raporunun doğrulanması."""
    engine: EngineModel = faz3_env["engine"]
    catalog = faz3_env["catalog"]

    # 3 görevi pending yap
    catalog._conn.execute(
        "UPDATE processing_jobs SET status = 'pending' WHERE id IN "
        "(SELECT id FROM processing_jobs WHERE index_version_id = ? ORDER BY id LIMIT 3)",
        (catalog.get_current_index_version_id(),),
    )
    catalog._conn.commit()

    cycle_stats = engine.run_deep_index_cycle(max_jobs=10, max_seconds=5.0, batch_size=5)
    assert cycle_stats["total_processed"] == 3
    assert cycle_stats["total_succeeded"] == 3
    assert cycle_stats["duration_sec"] >= 0.0
    assert "processing_speed_jobs_per_sec" in cycle_stats
    assert cycle_stats["remaining_pending"] == 0
