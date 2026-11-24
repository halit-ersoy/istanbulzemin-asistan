"""İstanbulzemin AI — Hafta Sonu Derin Analiz ve İş Kuyruğu ViewModel'i (Faz 9).

MVVM Sorumlulukları:
- Kalıcı iş kuyruğu (`processing_jobs`) durumunun takibi (Bekleyen, Çalışan, Tamamlanan, Başarısız).
- Arka plan işçisini (`IndexingWorker`) başlatma, durdurma ve hız ölçümü.
- Kalan iş miktarı ve tahmini tamamlanma süresi hesaplama.
- Başarısız görevleri yeniden deneme kuyruğuna alma (`retry_failed_jobs`).
"""

from __future__ import annotations

from typing import Any, Optional
import threading

from models.engine_model import EngineModel
from models.schemas import JobStatus, JobType, ProcessingJobRecord
from services.deep_index_service import DeepIndexService
from services.task_registry_service import TaskRegistryService
from workers.indexing_worker import IndexingWorker


class JobsViewModel:
    """Derin analiz kuyruğu ve işçi yönetimi MVVM koordinatörü."""

    def __init__(self, engine: EngineModel) -> None:
        self.engine = engine
        self.deep_index_service = engine.deep_index_service
        self.worker = engine.worker
        self.task_registry = TaskRegistryService(engine.catalog)
        self.last_run_stats: dict[str, Any] = {}
        self._thread = None
        self._start_lock = threading.Lock()
        self.last_error = None

    def get_queue_overview(self) -> dict[str, Any]:
        """Kuyruk durumunu, ilerleme yüzdesini ve kalan tahmini süreyi döndürür."""
        counts = self.engine.catalog.get_job_counts(active_only=True)
        legacy_count = self.engine.catalog._conn.execute(
            "SELECT COUNT(*) FROM processing_jobs WHERE status='completed' AND attempt_count=0"
        ).fetchone()[0]
        pending = counts.get("pending", 0)
        running = counts.get("running", 0)
        completed = counts.get("completed", 0)
        failed = counts.get("failed", 0)
        skipped = counts.get("skipped", 0)
        total = pending + running + completed + failed + skipped

        progress_percent = round((completed / total * 100), 1) if total > 0 else 0.0

        # Ölçülen hız varsa tahmini kalan süreyi hesapla; ölçüm yoksa açıkça belirt
        speed = self.last_run_stats.get("processing_speed_jobs_per_sec")
        remaining_jobs = pending + running
        if remaining_jobs == 0 and total > 0 and failed == 0:
            est_seconds: Optional[float] = 0.0
            eta_measured = True
            eta_note = "Etkin kuyruktaki tüm işler tamamlandı."
        elif speed and speed > 0:
            est_seconds = round(remaining_jobs / speed, 1)
            eta_measured = True
            eta_note = f"Ölçülen işleme hızına ({speed:.2f} iş/sn) göre hesaplandı."
        else:
            est_seconds = None
            eta_measured = False
            eta_note = "Henüz ölçülmüş işleme hızı yok; tahmini kalan süre hesaplanamadı."

        card_counts = {"model_generated": 0, "draft": 0, "legacy_unverified": 0}
        for table in ("document_profiles", "section_profiles"):
            for row in self.engine.catalog._conn.execute(f"""
                SELECT p.analysis_state, COUNT(*) FROM {table} p
                JOIN document_versions v ON v.id=p.version_id JOIN documents d ON d.id=p.doc_id
                WHERE v.is_active=1 AND d.is_deleted=0 GROUP BY p.analysis_state
            """).fetchall():
                card_counts[row[0]] = card_counts.get(row[0], 0) + row[1]
        analysis_complete = (total > 0 and completed == total and card_counts["model_generated"] > 0
                             and sum(n for state, n in card_counts.items() if state != "model_generated") == 0)
        return {
            "analysis_complete": analysis_complete,
            "active_card_states": card_counts,
            "is_running": bool(self._thread and self._thread.is_alive()) or self.worker.is_running,
            "deep_model": self.engine.ollama.llm_model,
            "deep_think_enabled": bool(getattr(self.engine.ollama, "deep_think_enabled", False)),
            "local_models": self.engine.ollama.list_local_llm_models(),
            "skipped_count": skipped,
            "last_error": self.last_error,
            "legacy_unverified_count": legacy_count,
            "total_jobs": total,
            "pending_count": pending,
            "running_count": running,
            "completed_count": completed,
            "failed_count": failed,
            "progress_percent": progress_percent,
            "estimated_remaining_seconds": est_seconds,
            "eta_measured": eta_measured,
            "eta_note": eta_note,
            "last_speed_jobs_per_sec": speed,
            "last_run_stats": self.last_run_stats,
            "queue_by_type": self.engine.catalog.get_job_counts_by_type(active_only=True),
        }

    def get_model_settings(self) -> dict[str, Any]:
        """Derin analiz işçisinin aktif yerel modelini, düşünme tercihini ve kurulu modelleri döner."""
        return {
            "active_model": self.engine.ollama.llm_model,
            "think_enabled": bool(getattr(self.engine.ollama, "deep_think_enabled", False)),
            "ollama_online": self.engine.ollama.is_available(),
            "is_running": bool(self._thread and self._thread.is_alive()) or self.worker.is_running,
            "models": self.engine.ollama.list_local_llm_models(),
        }

    def update_model_settings(
        self,
        model: Optional[str] = None,
        think_enabled: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Derin analiz için kullanılacak yerel modeli ve düşünme ayarını çalışma zamanında günceller."""
        if (self._thread and self._thread.is_alive()) or self.worker.is_running:
            raise ValueError("Derin analiz çalışırken model değiştirilemez; önce güvenli durdurma yapın.")
        if model is not None:
            clean_model = model.strip()
            if not clean_model:
                raise ValueError("Derin analiz model adı boş olamaz.")
            if "cloud" in clean_model.lower():
                raise ValueError("Derin analiz için yalnızca yerel Ollama modelleri seçilebilir.")
            self.engine.ollama.llm_model = clean_model
        if think_enabled is not None:
            self.engine.ollama.deep_think_enabled = bool(think_enabled)
        state = self.get_model_settings()
        state["message"] = (
            f"Derin analiz modeli: {state['active_model']} · "
            f"Düşünme: {'Açık' if state['think_enabled'] else 'Kapalı'}"
        )
        return state

    def start_worker_cycle(
        self,
        max_jobs: Optional[int] = 50,
        max_seconds: Optional[float] = 10.0,
    ) -> dict[str, Any]:
        """İşçiyi bir döngü için çalıştırır ve sonuçları raporlar."""
        stats = self.worker.run_worker_cycle(
            max_jobs=max_jobs,
            max_seconds=max_seconds,
        )
        self.last_run_stats = stats
        return stats

    def start_background(
        self,
        model: Optional[str] = None,
        think_enabled: Optional[bool] = None,
    ) -> dict[str, Any]:
        with self._start_lock:
            if (self._thread and self._thread.is_alive()) or self.worker.is_running:
                return {"started": False, "message": "Derin analiz zaten çalışıyor."}
            if model is not None:
                clean_model = model.strip()
                if not clean_model:
                    raise ValueError("Derin analiz model adı boş olamaz.")
                if "cloud" in clean_model.lower():
                    raise ValueError("Derin analiz için yalnızca yerel Ollama modelleri seçilebilir.")
                self.engine.ollama.llm_model = clean_model
            if think_enabled is not None:
                self.engine.ollama.deep_think_enabled = bool(think_enabled)
            self.last_error = None
            active_model = self.engine.ollama.llm_model
            active_think = bool(getattr(self.engine.ollama, "deep_think_enabled", False))
            def run():
                # A separate connection avoids sharing transactions with request threads.
                from models.catalog_model import CatalogModel
                catalog = None
                original = self.worker.service
                try:
                    if self.engine.catalog.db_path != ":memory:":
                        catalog = CatalogModel(self.engine.catalog.db_path)
                        self.worker.service = DeepIndexService(catalog, self.engine.ollama)
                    readiness = self.engine.ollama.readiness() if self.engine.ollama.is_available() else {}
                    self.last_run_stats = self.worker.run_worker_cycle(
                        idle_sleep_sec=0.05, model_digest=readiness.get('model_digest'))
                    self.last_error = self.last_run_stats.get("blocked_reason") or self.last_run_stats.get("vector_sync_error")
                except Exception as exc:
                    self.last_error = str(exc)
                finally:
                    self.worker.service = original
                    if catalog:
                        catalog.close()
            self._thread = threading.Thread(target=run, name="deep-index-worker", daemon=True)
            self._thread.start()
            return {
                "started": True,
                "model": active_model,
                "think_enabled": active_think,
                "message": f"Derin analiz arka planda başlatıldı ({active_model}).",
            }

    def close(self) -> None:
        self.worker.stop()
        if self._thread:
            self._thread.join(timeout=180)

    def stop_worker(self) -> dict[str, Any]:
        """Çalışan işçiyi güvenli şekilde durdurur."""
        self.worker.stop()
        return {"is_running": self.worker.is_running, "message": "Durdurma istendi; etkin model çağrısı bitince duracak, tamamlanan parçalar korunacak."}

    def retry_failed_jobs(self) -> dict[str, Any]:
        """Hata almış işleri tekrar kuyruğa ('pending') alır."""
        cur = self.engine.catalog._conn.cursor()
        cur.execute(
            """
            UPDATE processing_jobs
            SET status = 'pending', attempt_count = 0, error_message = NULL
            WHERE status = 'failed'
            """
        )
        affected = cur.rowcount
        self.engine.catalog._conn.commit()
        return {"retried_count": affected, "message": f"{affected} adet başarısız iş kuyruğa geri alındı."}

    def enqueue_unindexed_documents(self) -> dict[str, Any]:
        """Henüz derin analizi yapılmamış belgeleri ve bölümlerini analiz kuyruğuna ekler."""
        docs = self.engine.catalog.get_all_documents()
        index_version_id = self.engine.catalog.ensure_default_index_version()
        before = sum(self.engine.catalog.get_job_counts().values())
        # Earlier builds marked rule-based drafts as completed without any model attempt.
        # Only an explicit enqueue request reopens these; never silently redo real analyses.
        legacy = self.engine.catalog._conn.execute(
            "UPDATE processing_jobs SET status='pending', completed_at=NULL "
            "WHERE status='completed' AND attempt_count=0 "
            "AND version_id IN (SELECT id FROM document_versions WHERE is_active=1)"
        ).rowcount
        self.engine.catalog._conn.commit()
        enqueued_total = 0

        for doc in docs:
            if doc.get("is_indexed") == 1:
                doc_id = int(doc["id"])
                version_info = self.engine.catalog.get_active_document_version(doc_id)
                if not version_info:
                    continue
                version_id = version_info["id"]

                # 1. Belge profili görevi
                doc_job = ProcessingJobRecord(
                    doc_id=doc_id,
                    version_id=version_id,
                    index_version_id=index_version_id,
                    section_db_id=None,
                    job_type=JobType.DOCUMENT_PROFILE,
                    status=JobStatus.PENDING,
                )
                self.engine.catalog.enqueue_processing_job(doc_job)
                enqueued_total += 1

                # 2. Bölüm profili görevleri
                sections = self.engine.catalog.get_sections_by_doc_id(doc_id)
                for sec in sections:
                    sec_job = ProcessingJobRecord(
                        doc_id=doc_id,
                        version_id=version_id,
                        index_version_id=index_version_id,
                        section_db_id=int(sec["id"]),
                        job_type=JobType.SECTION_PROFILE,
                        status=JobStatus.PENDING,
                    )
                    self.engine.catalog.enqueue_processing_job(sec_job)
                    enqueued_total += 1

        enqueued_total = sum(self.engine.catalog.get_job_counts().values()) - before + legacy
        return {
            "enqueued_jobs": enqueued_total,
            "message": f"{enqueued_total} yeni derin analiz görevi kuyruğa eklendi.",
        }

    def list_tasks(
        self,
        limit: int = 50,
        status: Optional[str] = None,
        task_type: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        return self.task_registry.list_tasks(limit=limit, status=status, task_type=task_type)

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        task = self.task_registry.get_task(task_id)
        bulk_plan = self.engine.catalog.get_bulk_research_plan(task_id)
        if task is None and bulk_plan is None:
            return None
        if task is None and bulk_plan is not None:
            task = {
                "task_id": task_id,
                "task_type": "bulk_research",
                "status": bulk_plan.get("status"),
                "query": bulk_plan.get("user_request"),
            }
        if isinstance(task, dict) and bulk_plan is not None:
            ds = bulk_plan.get("dataset") if isinstance(bulk_plan.get("dataset"), dict) else {}
            task = dict(task)
            task["bulk_progress"] = {
                "task_id": task_id,
                "entity_type": bulk_plan.get("entity_type"),
                "inclusion_criterion": bulk_plan.get("inclusion_criterion"),
                "status": bulk_plan.get("status"),
                "phase": bulk_plan.get("phase"),
                "total_accessible_docs": int(bulk_plan.get("total_accessible_docs") or 0),
                "candidate_docs_total": int(bulk_plan.get("candidate_docs_total") or 0),
                "scanned_docs_count": int(bulk_plan.get("scanned_docs_count") or 0),
                "unreadable_docs_count": int(bulk_plan.get("unreadable_docs_count") or 0),
                "inspected_records_count": int(bulk_plan.get("inspected_records_count") or 0),
                "re_search_count": int(bulk_plan.get("re_search_count") or 0),
                "dataset_version": int(bulk_plan.get("dataset_version") or 0),
                "dataset_summary": ds.get("summary") if isinstance(ds, dict) else None,
                "output_file": bulk_plan.get("output_file"),
                "error_message": bulk_plan.get("error_message"),
            }
        return task

    def cancel_task(self, task_id: str, reason: str = "Kullanıcı isteğiyle iptal edildi.") -> Optional[dict[str, Any]]:
        return self.task_registry.request_cancel(task_id, reason=reason)

    def prepare_resume_task(self, task_id: str) -> dict[str, Any]:
        return self.task_registry.prepare_resume(task_id)

    def get_migration_readiness(self) -> dict[str, Any]:
        """§13: Donanım telemetrisi, ayrı kuyruk durumları ve geçiş defteri özetini döner."""
        from services.migration_scale_service import collect_hardware_snapshot

        db_path = getattr(self.engine.catalog, "db_path", ":memory:")
        hw = collect_hardware_snapshot(db_path if db_path != ":memory:" else None)
        return {
            "hardware": hw,
            "catalog_stats": self.engine.catalog.get_catalog_stats(),
            "queue_overview": self.get_queue_overview(),
            "ledger_entries": self.engine.catalog.list_migration_ledger(limit=20),
        }
