"""İstanbulzemin AI — Hafta Sonu Derin Anlamlandırma İşçisi (Worker).

Görevleri:
- Arka planda çalışarak `processing_jobs` kuyruğunu adım adım tüketir.
- Bilgisayar kapanması, elektrik kesintisi veya model çökmesi durumunda durur;
  tekrar başlatıldığında tamamlanmış görevlere dokunmadan kaldığı yerden devam eder.
- `max_seconds` veya `max_jobs` parametreleriyle sınırlandırılabilir veya sürekli döngüde çalışabilir.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import time
import threading
import os
from pathlib import Path
from typing import Any, Callable, Optional

from services.deep_index_service import DeepIndexService
from services.vector_store_service import VectorStoreService, sync_catalog_vectors


_PHASE_LABELS = {
    "idle": "Beklemede",
    "preparing": "Model ve sürüm hazırlanıyor",
    "section_profile": "Bölüm anlam kartı analizi",
    "document_profile": "Belge anlam kartı sentezleme",
    "vector_sync": "Vektör ve ilişki güncellemesi",
    "paused": "Güvenli şekilde durduruldu",
    "completed": "Kuyruk tamamlandı",
    "blocked": "Engellendi / Duraklatıldı",
}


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
        self._external_stop_event: Optional[threading.Event] = None
        self._progress_lock = threading.Lock()
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=35)
        self._completion_samples: deque[tuple[float, float, bool, str]] = deque(maxlen=25)
        self._type_durations: dict[str, deque[float]] = {}
        self._current_job_start_mono: Optional[float] = None
        self._live_state: dict[str, Any] = self._build_initial_live_state()

    @staticmethod
    def _build_initial_live_state() -> dict[str, Any]:
        return {
            "phase": "idle",
            "phase_label": _PHASE_LABELS["idle"],
            "detail": "Derin analiz başlatılmaya hazır.",
            "model": None,
            "started_at_mono": None,
            "processing_started_at_mono": None,
            "finished_at_mono": None,
            "elapsed_sec": 0.0,
            "run_processed": 0,
            "run_succeeded": 0,
            "run_failed": 0,
            "stop_requested": False,
            "stopped_by_user": False,
            "current_job": None,
        }

    def _is_stop_requested(self) -> bool:
        ext = self._external_stop_event
        return self._stop_event.is_set() or (ext is not None and ext.is_set())

    def set_preparing_stage(
        self,
        model_name: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        with self._progress_lock:
            self._recent_events.clear()
            self._completion_samples.clear()
            self._type_durations.clear()
            self._current_job_start_mono = None
            self._live_state = {
                "phase": "preparing",
                "phase_label": _PHASE_LABELS["preparing"],
                "detail": detail or "Paylaşılan model bağlantısı ve sürüm etiketi doğrulanıyor…",
                "model": model_name,
                "started_at_mono": time.monotonic(),
                "processing_started_at_mono": None,
                "finished_at_mono": None,
                "elapsed_sec": 0.0,
                "run_processed": 0,
                "run_succeeded": 0,
                "run_failed": 0,
                "stop_requested": self._is_stop_requested(),
                "stopped_by_user": False,
                "current_job": None,
            }

    def reset_live_state_for_error(self, message: str) -> None:
        with self._progress_lock:
            now = time.monotonic()
            started = self._live_state.get("started_at_mono")
            self._live_state["phase"] = "blocked"
            self._live_state["phase_label"] = _PHASE_LABELS["blocked"]
            self._live_state["detail"] = message
            self._live_state["finished_at_mono"] = now
            self._live_state["stop_requested"] = False
            if started is not None:
                self._live_state["elapsed_sec"] = round(max(0.0, now - started), 2)
            self._live_state["current_job"] = None
            self._current_job_start_mono = None

    def mark_paused(self, message: str) -> None:
        with self._progress_lock:
            now = time.monotonic()
            started = self._live_state.get("started_at_mono")
            self._live_state["phase"] = "paused"
            self._live_state["phase_label"] = _PHASE_LABELS["paused"]
            self._live_state["detail"] = message
            self._live_state["finished_at_mono"] = now
            self._live_state["stopped_by_user"] = True
            self._live_state["stop_requested"] = False
            if started is not None:
                self._live_state["elapsed_sec"] = round(max(0.0, now - started), 2)
            self._live_state["current_job"] = None
            self._current_job_start_mono = None

    def _append_recent_event_locked(self, event_item: dict[str, Any]) -> None:
        item = dict(event_item)
        item.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        self._recent_events.appendleft(item)

    def _handle_service_progress(self, payload: dict[str, Any]) -> None:
        ev = str(payload.get("event") or "")
        job_type = str(payload.get("job_type") or "")
        doc_id = payload.get("doc_id")
        file_name = payload.get("file_name") or (f"Belge #{doc_id}" if doc_id is not None else "Belge")
        section_title = payload.get("section_title")
        now = time.monotonic()

        with self._progress_lock:
            if ev == "job_started":
                if self._live_state.get("processing_started_at_mono") is None:
                    self._live_state["processing_started_at_mono"] = now
                self._current_job_start_mono = now
                phase = "document_profile" if job_type == "document_profile" else "section_profile"
                self._live_state["phase"] = phase
                self._live_state["phase_label"] = _PHASE_LABELS.get(phase, phase)
                self._live_state["detail"] = (
                    f"{file_name} · Belge anlam kartı sentezleniyor"
                    if phase == "document_profile"
                    else f"{file_name} · {section_title or 'Bölüm analiz ediliyor'}"
                )
                self._live_state["current_job"] = {
                    "job_id": payload.get("job_id"),
                    "job_type": job_type,
                    "doc_id": doc_id,
                    "file_name": file_name,
                    "section_db_id": payload.get("section_db_id"),
                    "section_title": section_title,
                    "segment_index": None,
                    "segment_total": None,
                    "stream_phase": None,
                    "thinking_chars": 0,
                    "response_chars": 0,
                    "chunk_count": 0,
                    "started_at_mono": now,
                    "last_activity_mono": now,
                }
            elif ev in ("segment_started", "doc_synthesis_started"):
                cur = self._live_state.get("current_job") or {
                    "job_id": payload.get("job_id"),
                    "job_type": job_type,
                    "doc_id": doc_id,
                    "file_name": file_name,
                    "section_db_id": payload.get("section_db_id"),
                    "section_title": section_title,
                    "started_at_mono": now,
                }
                if section_title:
                    cur["section_title"] = section_title
                cur["segment_index"] = payload.get("segment_index")
                cur["segment_total"] = payload.get("segment_total")
                cur["stream_phase"] = None
                cur["thinking_chars"] = 0
                cur["response_chars"] = 0
                cur["chunk_count"] = 0
                cur["last_activity_mono"] = now
                self._live_state["current_job"] = cur
                seg_idx = cur.get("segment_index")
                seg_tot = cur.get("segment_total")
                seg_txt = f" (Parça {seg_idx}/{seg_tot})" if seg_idx and seg_tot else ""
                self._live_state["detail"] = f"{file_name} · {cur.get('section_title') or 'İşleniyor'}{seg_txt}"
            elif ev == "model_stream_progress":
                cur = self._live_state.get("current_job")
                if isinstance(cur, dict):
                    s_phase = str(payload.get("stream_phase") or "")
                    t_chars = int(payload.get("thinking_chars") or 0)
                    r_chars = int(payload.get("response_chars") or 0)
                    c_cnt = int(payload.get("chunk_count") or 0)
                    cur["stream_phase"] = s_phase
                    cur["thinking_chars"] = t_chars
                    cur["response_chars"] = r_chars
                    cur["chunk_count"] = c_cnt
                    cur["last_activity_mono"] = now
                    seg_idx = cur.get("segment_index")
                    seg_tot = cur.get("segment_total")
                    seg_txt = f" (Parça {seg_idx}/{seg_tot})" if seg_idx and seg_tot else ""
                    if s_phase == "generating":
                        stream_txt = f"JSON üretiliyor ({r_chars} krk)"
                    elif s_phase == "thinking":
                        stream_txt = f"Düşünme sürüyor ({t_chars} krk)"
                    elif s_phase == "waiting_first_token":
                        stream_txt = "Model bağlamı okuyor / ilk token bekleniyor"
                    else:
                        stream_txt = "Model çağrısı başlatılıyor"
                    self._live_state["detail"] = f"{file_name} · {cur.get('section_title') or 'İşleniyor'}{seg_txt} · {stream_txt}"
            elif ev == "segment_completed":
                cur = self._live_state.get("current_job")
                if isinstance(cur, dict):
                    cur["segment_index"] = payload.get("segment_index")
                    cur["segment_total"] = payload.get("segment_total")
                    cur["last_activity_mono"] = now
                seg_tot = int(payload.get("segment_total") or 0)
                if seg_tot > 1:
                    self._append_recent_event_locked({
                        "event": "segment_completed",
                        "doc_id": doc_id,
                        "file_name": file_name,
                        "job_type": job_type,
                        "section_title": section_title,
                        "segment_index": payload.get("segment_index"),
                        "segment_total": seg_tot,
                        "status": "completed",
                        "message": f"Parça {payload.get('segment_index')}/{seg_tot} kaydedildi"
                        + (" (önbellek)" if payload.get("cached") else ""),
                    })
            elif ev == "job_completed":
                self._live_state["run_processed"] = int(self._live_state.get("run_processed") or 0) + 1
                self._live_state["run_succeeded"] = int(self._live_state.get("run_succeeded") or 0) + 1
                job_t0 = self._current_job_start_mono
                if job_t0 is None:
                    cur = self._live_state.get("current_job")
                    if isinstance(cur, dict):
                        job_t0 = cur.get("started_at_mono")
                if job_t0 is None:
                    job_t0 = max(0.0, now - float(payload.get("duration_sec") or 0.0))
                is_llm_call = bool(payload.get("llm_called", not bool(payload.get("deterministic"))))
                dur_val = max(0.01, float(payload.get("duration_sec") or (now - float(job_t0))))
                self._completion_samples.append((float(job_t0), now, is_llm_call, job_type))
                if is_llm_call and job_type:
                    bucket = self._type_durations.setdefault(job_type, deque(maxlen=20))
                    bucket.append(dur_val)
                self._current_job_start_mono = None
                self._live_state["current_job"] = None
                self._append_recent_event_locked({
                    "event": "job_completed",
                    "job_id": payload.get("job_id"),
                    "doc_id": doc_id,
                    "file_name": file_name,
                    "job_type": job_type,
                    "section_title": section_title,
                    "duration_sec": payload.get("duration_sec"),
                    "status": "completed",
                    "message": "Belge anlam kartı tamamlandı" if job_type == "document_profile" else "Bölüm kartı tamamlandı",
                })
            elif ev in ("job_paused", "job_blocked", "job_failed"):
                self._live_state["run_processed"] = int(self._live_state.get("run_processed") or 0) + 1
                if ev in ("job_failed", "job_blocked"):
                    self._live_state["run_failed"] = int(self._live_state.get("run_failed") or 0) + 1
                self._current_job_start_mono = None
                self._live_state["current_job"] = None
                self._append_recent_event_locked({
                    "event": ev,
                    "job_id": payload.get("job_id"),
                    "doc_id": doc_id,
                    "file_name": file_name,
                    "job_type": job_type,
                    "section_title": section_title,
                    "duration_sec": payload.get("duration_sec"),
                    "status": "paused" if ev == "job_paused" else ("blocked" if ev == "job_blocked" else "failed"),
                    "message": payload.get("message") or payload.get("error_message") or ev,
                })

    def get_live_status(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._progress_lock:
            snap = dict(self._live_state)
            started = snap.pop("started_at_mono", None)
            proc_started = snap.pop("processing_started_at_mono", None)
            finished = snap.pop("finished_at_mono", None)
            if started is not None:
                end_t = finished if finished is not None else now
                elapsed = round(max(0.0, end_t - started), 2)
            else:
                end_t = finished if finished is not None else now
                elapsed = float(snap.get("elapsed_sec") or 0.0)
            snap["elapsed_sec"] = elapsed
            active_elapsed = (
                round(max(0.0, end_t - proc_started), 2)
                if proc_started is not None
                else elapsed
            )
            snap["active_elapsed_sec"] = active_elapsed

            cur = snap.get("current_job")
            if isinstance(cur, dict):
                cur_copy = dict(cur)
                cur_t0 = cur_copy.pop("started_at_mono", None)
                act_t0 = cur_copy.pop("last_activity_mono", None) or cur_t0
                cur_copy["elapsed_sec"] = round(max(0.0, now - cur_t0), 1) if cur_t0 is not None else 0.0
                cur_copy["heartbeat_age_sec"] = round(max(0.0, now - act_t0), 1) if act_t0 is not None else 0.0
                snap["current_job"] = cur_copy

            samples = list(self._completion_samples)
            llm_samples = [s for s in samples if s[2]]
            snap["llm_sample_count"] = len(llm_samples)
            snap["avg_sec_by_type"] = {
                jt: round(sum(vals) / len(vals), 3)
                for jt, vals in self._type_durations.items()
                if vals
            }
            if len(samples) >= 2:
                span_start = samples[0][0]
                last_done = samples[-1][1]
                span_end = max(last_done, now) if (cur is not None and finished is None) else last_done
                window_span = max(0.25, span_end - span_start)
                raw_rate = len(samples) / window_span
                snap["live_speed_jobs_per_sec"] = round(raw_rate, 4 if raw_rate < 0.1 else 3)
            else:
                snap["live_speed_jobs_per_sec"] = None

            snap["stop_requested"] = bool(snap.get("stop_requested") or self._is_stop_requested())
            snap["recent_events"] = list(self._recent_events)
            return snap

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
        msvcrt_mod: Any = None
        if os.name == "nt":
            import msvcrt as _msvcrt
            msvcrt_mod = _msvcrt
        process_lock = None
        try:
            if self.service.catalog.db_path != ":memory:":
                process_lock = open(self.service.catalog.db_path + ".worker.lock", "a+b")
                process_lock.seek(0, 2)
                if process_lock.tell() == 0:
                    process_lock.write(b"0")
                    process_lock.flush()
                process_lock.seek(0)
                if msvcrt_mod is not None:
                    msvcrt_mod.locking(process_lock.fileno(), msvcrt_mod.LK_NBLCK, 1)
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
        stopped_by_user = False

        with self._progress_lock:
            self._live_state["model"] = getattr(self.service.model, "llm_model", None)
            if self._live_state.get("started_at_mono") is None or self._live_state.get("phase") not in ("preparing",):
                self._recent_events.clear()
                self._completion_samples.clear()
                self._type_durations.clear()
                self._live_state["started_at_mono"] = start_time
            self._live_state["processing_started_at_mono"] = None
            self._current_job_start_mono = None
            self._live_state["finished_at_mono"] = None
            self._live_state["run_processed"] = 0
            self._live_state["run_succeeded"] = 0
            self._live_state["run_failed"] = 0
            self._live_state["stopped_by_user"] = False
            self._live_state["stop_requested"] = self._is_stop_requested()

        previous_stop = self.service.should_stop
        previous_progress: Any = getattr(self.service, "on_progress", None)
        self.service.should_stop = lambda: self._is_stop_requested() or (
            max_seconds is not None and time.monotonic() - start_time >= max_seconds
        )
        if callable(previous_progress) and previous_progress is not self._handle_service_progress:
            _cb: Callable[[dict[str, Any]], Any] = previous_progress

            def _chained_progress(
                payload: dict[str, Any],
                _prev: Callable[[dict[str, Any]], Any] = _cb,
            ) -> None:
                self._handle_service_progress(payload)
                _prev(payload)

            self.service.on_progress = _chained_progress
        else:
            self.service.on_progress = self._handle_service_progress

        from services.migration_scale_service import collect_hardware_snapshot
        try:
            from services.profile_switch_service import is_db_write_gated, wait_or_reject_if_write_gated
        except ImportError:
            is_db_write_gated = lambda _p: False
            wait_or_reject_if_write_gated = lambda _p: None

        probe_target = disk_check_path or (
            self.service.catalog.db_path if self.service.catalog.db_path != ":memory:" else None
        )
        last_hw_probe = 0.0
        strict_hw_guards = (min_free_disk_mb is not None) or (max_memory_mb is not None)

        try:
            if self._is_stop_requested():
                stopped_by_user = True
                blocked_reason = "Analiz durduruldu; tamamlanan parçalar korundu."
            if not blocked_reason and probe_target:
                try:
                    wait_or_reject_if_write_gated(probe_target)
                except Exception as gate_exc:
                    if is_db_write_gated(probe_target):
                        blocked_reason = f"profile_switch_in_progress: {gate_exc}"
                    else:
                        raise
            if not blocked_reason and model_digest and not self._is_stop_requested():
                with self._progress_lock:
                    self._live_state["phase"] = "preparing"
                    self._live_state["phase_label"] = _PHASE_LABELS["preparing"]
                    self._live_state["detail"] = f"Model sürümü doğrulanıyor ({getattr(self.service.model, 'llm_model', '')})…"
                self.service.prepare_model_version(model_digest)

            while not blocked_reason and not self._is_stop_requested():
                if probe_target and is_db_write_gated(probe_target):
                    blocked_reason = "profile_switch_in_progress: Profil geçişi başladı; işçi güvenli şekilde duraklatıldı."
                    break
                now_loop = time.monotonic()
                if max_seconds is not None and (now_loop - start_time) >= max_seconds:
                    break
                if max_jobs is not None and total_processed >= max_jobs:
                    break

                if strict_hw_guards or (now_loop - last_hw_probe) >= 2.0:
                    last_hw_probe = now_loop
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
                iter_t0 = time.monotonic()
                batch = self.service.process_pending_jobs(batch_size=1, job_types=effective_types)
                batch_elapsed = time.monotonic() - iter_t0
                total_processed += batch["processed_count"]
                total_succeeded += batch["succeeded_count"]
                total_failed += batch["failed_count"]
                for jt, cnt in (batch.get("processed_by_type") or {}).items():
                    processed_by_type[jt] = processed_by_type.get(jt, 0) + int(cnt)
                for jt, cnt in (batch.get("succeeded_by_type") or {}).items():
                    succeeded_by_type[jt] = succeeded_by_type.get(jt, 0) + int(cnt)

                with self._progress_lock:
                    self._live_state["run_processed"] = total_processed
                    self._live_state["run_succeeded"] = total_succeeded
                    self._live_state["run_failed"] = total_failed

                blocked_reason = batch.get("blocked_reason")
                if self._is_stop_requested():
                    stopped_by_user = True
                    if not blocked_reason:
                        blocked_reason = "Analiz durduruldu; tamamlanan parçalar korundu."
                    break
                if blocked_reason or batch["processed_count"] == 0:
                    break

                if idle_sleep_sec and idle_sleep_sec > 0 and batch_elapsed >= 0.03:
                    deadline = time.monotonic() + float(idle_sleep_sec)
                    while not self._is_stop_requested():
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            break
                        self._stop_event.wait(min(0.05, rem))

            if self._is_stop_requested() and not stopped_by_user:
                stopped_by_user = True
                if not blocked_reason:
                    blocked_reason = "Analiz durduruldu; tamamlanan parçalar korundu."

            if total_succeeded > 0 and sync_vectors and not stopped_by_user:
                with self._progress_lock:
                    self._live_state["phase"] = "vector_sync"
                    self._live_state["phase_label"] = _PHASE_LABELS["vector_sync"]
                    self._live_state["detail"] = "Tamamlanan anlam kartları vektör ve ilişki dizinine aktarılıyor…"
                    self._live_state["current_job"] = None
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
            self.service.on_progress = previous_progress
            self.is_running = False
            finish_mono = time.monotonic()
            with self._progress_lock:
                self._live_state["current_job"] = None
                self._current_job_start_mono = None
                self._live_state["finished_at_mono"] = finish_mono
                started_m = self._live_state.get("started_at_mono") or start_time
                proc_started_m = self._live_state.get("processing_started_at_mono")
                self._live_state["elapsed_sec"] = round(max(0.0, finish_mono - started_m), 2)
                self._live_state["stopped_by_user"] = bool(stopped_by_user)
                self._live_state["stop_requested"] = False
                if stopped_by_user:
                    self._live_state["phase"] = "paused"
                    self._live_state["phase_label"] = _PHASE_LABELS["paused"]
                    self._live_state["detail"] = blocked_reason or "Analiz güvenli şekilde durduruldu; tamamlanan parçalar korundu."
                elif blocked_reason or vector_sync_error:
                    self._live_state["phase"] = "blocked"
                    self._live_state["phase_label"] = _PHASE_LABELS["blocked"]
                    self._live_state["detail"] = blocked_reason or vector_sync_error or "İşçi duraklatıldı."
                else:
                    self._live_state["phase"] = "completed"
                    self._live_state["phase_label"] = _PHASE_LABELS["completed"]
                    self._live_state["detail"] = (
                        f"Bu döngüde {total_succeeded} görev tamamlandı."
                        if total_succeeded > 0
                        else "Kuyrukta işlenecek bekleyen görev kalmadı."
                    )
            if process_lock:
                if msvcrt_mod is not None:
                    process_lock.seek(0)
                    msvcrt_mod.locking(process_lock.fileno(), msvcrt_mod.LK_UNLCK, 1)
                process_lock.close()
            self._run_lock.release()

        duration_sec = round(finish_mono - start_time, 2)
        active_dur = round(max(0.0, finish_mono - proc_started_m), 2) if proc_started_m is not None else duration_sec
        raw_speed = (total_processed / active_dur) if active_dur > 0 else 0.0
        speed = round(raw_speed, 4 if raw_speed < 0.1 else 2)

        return {
            "blocked_reason": blocked_reason,
            "vector_sync_error": vector_sync_error,
            "stopped_by_user": stopped_by_user,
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
        ext = self._external_stop_event
        if ext is not None:
            ext.set()
        with self._progress_lock:
            self._live_state["stop_requested"] = True
            if self.is_running or self._live_state.get("phase") == "preparing":
                self._live_state["detail"] = "Durdurma istendi; etkin model çağrısı kesiliyor ve tamamlanan parçalar korunuyor…"
