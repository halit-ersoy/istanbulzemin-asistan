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
        allowed_job_types: Optional[list[str]] = None,
        queue_budgets: Optional[dict[str, int]] = None,
        min_free_disk_mb: Optional[float] = None,
        max_memory_mb: Optional[float] = None,
        disk_check_path: Optional[Path | str] = None,
        sync_vectors: bool = True,
    ) -> dict[str, Any]:
        """İşçi döngüsünü çalıştırır; belirlenen süre, iş ve donanım sınırlarına kadar kuyruktan görev tüketir."""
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
        processed_by_type: dict[str, int] = {}
        succeeded_by_type: dict[str, int] = {}
        peak_rss_mb: Optional[float] = None
        min_free_seen_mb: Optional[float] = None
        blocked_reason = None
        vector_sync_error = None
        previous_stop = self.service.should_stop
        self.service.should_stop = lambda: self._stop_event.is_set() or (
            max_seconds is not None and time.monotonic() - start_time >= max_seconds)

        from services.migration_scale_service import collect_hardware_snapshot
        try:
            from services.profile_switch_service import is_db_write_gated, wait_or_reject_if_write_gated
        except ImportError:
            is_db_write_gated = lambda _p: False
            wait_or_reject_if_write_gated = lambda _p: None

        probe_target = disk_check_path or (
            self.service.catalog.db_path if self.service.catalog.db_path != ":memory:" else None
        )

        try:
            if probe_target:
                try:
                    wait_or_reject_if_write_gated(probe_target)
                except Exception as gate_exc:
                    if is_db_write_gated(probe_target):
                        blocked_reason = f"profile_switch_in_progress: {gate_exc}"
                    else:
                        raise
            if not blocked_reason and model_digest:
                self.service.prepare_model_version(model_digest)
            while not blocked_reason and not self._stop_event.is_set():
                if probe_target and is_db_write_gated(probe_target):
                    blocked_reason = "profile_switch_in_progress: Profil geçişi başladı; işçi güvenli şekilde duraklatıldı."
                    break
                if max_seconds is not None and (time.monotonic() - start_time) >= max_seconds:
                    break
                if max_jobs is not None and total_processed >= max_jobs:
                    break

                hw = collect_hardware_snapshot(probe_target)
                free_mb = hw.get("disk_free_mb")
                rss_mb = hw.get("process_rss_mb")
                if free_mb is not None:
                    min_free_seen_mb = float(free_mb) if min_free_seen_mb is None else min(min_free_seen_mb, float(free_mb))
                if rss_mb is not None:
                    peak_rss_mb = float(rss_mb) if peak_rss_mb is None else max(peak_rss_mb, float(rss_mb))

                if min_free_disk_mb is not None and free_mb is not None and float(free_mb) < float(min_free_disk_mb):
                    blocked_reason = (
                        f"insufficient_disk_space: Boş disk {float(free_mb):.1f} MB < alt sınır {float(min_free_disk_mb):.1f} MB"
                    )
                    break
                if max_memory_mb is not None and rss_mb is not None and float(rss_mb) > float(max_memory_mb):
                    blocked_reason = (
                        f"memory_budget_exceeded: Süreç belleği {float(rss_mb):.1f} MB > sınır {float(max_memory_mb):.1f} MB"
                    )
                    break

                effective_types = list(allowed_job_types) if allowed_job_types is not None else None
                if queue_budgets:
                    within_budget = [
                        jt for jt, cap in queue_budgets.items()
                        if processed_by_type.get(jt, 0) < int(cap)
                    ]
                    if effective_types is not None:
                        effective_types = [jt for jt in effective_types if jt in within_budget]
                    else:
                        effective_types = within_budget
                    if not effective_types:
                        break

                # One job per iteration makes stop/time/job/resource limits effective between jobs.
                batch = self.service.process_pending_jobs(batch_size=1, job_types=effective_types)
                total_processed += batch["processed_count"]
                total_succeeded += batch["succeeded_count"]
                total_failed += batch["failed_count"]
                for jt, cnt in (batch.get("processed_by_type") or {}).items():
                    processed_by_type[jt] = processed_by_type.get(jt, 0) + int(cnt)
                for jt, cnt in (batch.get("succeeded_by_type") or {}).items():
                    succeeded_by_type[jt] = succeeded_by_type.get(jt, 0) + int(cnt)

                blocked_reason = batch.get("blocked_reason")
                if blocked_reason or batch["processed_count"] == 0:
                    break

                self._stop_event.wait(idle_sleep_sec)
            if total_succeeded > 0 and sync_vectors:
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
            "processed_by_type": processed_by_type,
            "succeeded_by_type": succeeded_by_type,
            "peak_process_rss_mb": peak_rss_mb,
            "min_free_disk_mb_seen": min_free_seen_mb,
            "processing_speed_jobs_per_sec": speed,
            "remaining_pending": self.service.catalog.get_job_counts(active_only=True).get("pending", 0),
        }

    def stop(self) -> None:
        self._stop_event.set()
