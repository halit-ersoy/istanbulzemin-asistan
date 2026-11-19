"""İstanbulzemin AI — Hafta Sonu Derin Anlamlandırma İşçisi (Worker).

Görevleri:
- Arka planda çalışarak `processing_jobs` kuyruğunu adım adım tüketir.
- Bilgisayar kapanması, elektrik kesintisi veya model çökmesi durumunda durur;
  tekrar başlatıldığında tamamlanmış görevlere dokunmadan kaldığı yerden devam eder.
- `max_seconds` veya `max_jobs` parametreleriyle sınırlandırılabilir veya sürekli döngüde çalışabilir.
"""

from __future__ import annotations

import time
import threading
import os
from pathlib import Path
from typing import Any, Optional

from services.deep_index_service import DeepIndexService
from services.vector_store_service import VectorStoreService, sync_catalog_vectors


class IndexingWorker:
    """Hafta sonu derin anlamlandırma arka plan işçisi."""

    def __init__(
        self,
        deep_index_service: DeepIndexService,
        vector_store: Optional[VectorStoreService] = None,
    ) -> None:
        self.service = deep_index_service
        self.vector_store = vector_store
        self.is_running = False
        self._run_lock = threading.Lock()
        self._stop_event = threading.Event()

    def run_worker_cycle(
        self,
        max_jobs: Optional[int] = None,
        max_seconds: Optional[float] = None,
        batch_size: int = 15,
        idle_sleep_sec: float = 0.5,
        model_digest: Optional[str] = None,
    ) -> dict[str, Any]:
        """İşçi döngüsünü çalıştırır; belirlenen süre veya iş limitine kadar kuyruktan görev tüketir."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Derin analiz işçisi zaten çalışıyor.")
        process_lock = None
        try:
            if self.service.catalog.db_path != ":memory:":
                process_lock = open(self.service.catalog.db_path + ".worker.lock", "a+b")
                process_lock.seek(0, 2)
                if process_lock.tell() == 0:
                    process_lock.write(b"0")
                    process_lock.flush()
                process_lock.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(process_lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                # The OS lock is released automatically on crashes. No other worker
                # can be running now, so interrupted tasks can safely resume.
                self.service.catalog._conn.execute(
                    "UPDATE processing_jobs SET status=CASE WHEN attempt_count < max_retries "
                    "THEN 'pending' ELSE 'failed' END, error_message='Kesilen görev kurtarıldı' "
                    "WHERE status='running'"
                )
                self.service.catalog._conn.commit()
        except Exception:
            if process_lock:
                process_lock.close()
            self._run_lock.release()
            raise RuntimeError("Başka bir analiz süreci çalışıyor veya işçi kilidi alınamadı.")
        self.is_running = True
        self._stop_event.clear()
        start_time = time.monotonic()
        total_processed = 0
        total_succeeded = 0
        total_failed = 0
        blocked_reason = None
        vector_sync_error = None
        previous_stop = self.service.should_stop
        self.service.should_stop = lambda: self._stop_event.is_set() or (
            max_seconds is not None and time.monotonic() - start_time >= max_seconds)

        try:
            if model_digest:
                self.service.prepare_model_version(model_digest)
            while not self._stop_event.is_set():
                if max_seconds is not None and (time.monotonic() - start_time) >= max_seconds:
                    break
                if max_jobs is not None and total_processed >= max_jobs:
                    break

                # One job per iteration makes stop/time/job limits effective between jobs.
                batch = self.service.process_pending_jobs(batch_size=1)
                total_processed += batch["processed_count"]
                total_succeeded += batch["succeeded_count"]
                total_failed += batch["failed_count"]

                blocked_reason = batch.get("blocked_reason")
                if blocked_reason or batch["processed_count"] == 0:
                    break

                self._stop_event.wait(idle_sleep_sec)
            if total_succeeded > 0:
                try:
                    sync_catalog_vectors(
                        self.service.catalog,
                        self.service.ollama,
                        vector_store=self.vector_store,
                        reindex_all=False,
                    )
                except Exception as exc:
                    vector_sync_error = str(exc)
                try:
                    from services.relation_service import RelationService
                    RelationService(self.service.catalog).link_all_documents()
                except Exception:
                    pass
        finally:
            self.service.should_stop = previous_stop
            self.is_running = False
            if process_lock:
                if os.name == "nt":
                    process_lock.seek(0)
                    msvcrt.locking(process_lock.fileno(), msvcrt.LK_UNLCK, 1)
                process_lock.close()
            self._run_lock.release()

        duration_sec = round(time.monotonic() - start_time, 2)
        speed = round(total_processed / duration_sec, 2) if duration_sec > 0 else 0.0

        return {
            "blocked_reason": blocked_reason,
            "vector_sync_error": vector_sync_error,
            "duration_sec": duration_sec,
            "total_processed": total_processed,
            "total_succeeded": total_succeeded,
            "total_failed": total_failed,
            "processing_speed_jobs_per_sec": speed,
            "remaining_pending": self.service.catalog.get_job_counts(active_only=True).get("pending", 0),
        }

    def stop(self) -> None:
        self._stop_event.set()
