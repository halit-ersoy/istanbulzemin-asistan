"""İstanbulzemin AI — Arşiv İşlemleri, İlerleme ve Otomatik İzleme ViewModel'i."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from models.engine_model import EngineModel
from models.settings_model import validate_archive_root_isolation
from services.archive_watcher_service import (
    ArchiveWatcherService,
    RUN_KIND_LABELS,
    RUN_RATE_WINDOW_SECONDS,
    _extract_run_summary_dict,
    _parse_utc_iso,
    compute_run_active_timing,
    format_eta_note_tr,
)


def _enrich_run(
    run: Optional[dict[str, Any]], worker: Optional[dict[str, Any]] = None
) -> Optional[dict[str, Any]]:
    if not run:
        return None
    d = dict(run)
    d["run_kind_label"] = RUN_KIND_LABELS.get(str(d.get("run_kind") or ""), str(d.get("run_kind") or "Tarama"))
    succeeded = int(d.get("succeeded_files") or 0)
    unchanged = int(d.get("unchanged_files") or 0)
    skipped = int(d.get("skipped_files") or 0)
    failed = int(d.get("failed_files") or 0)
    d["ready_files"] = succeeded + unchanged
    d["non_ready_files"] = skipped + failed
    c_exp = int(d.get("chunks_expected") or 0)
    c_wr = int(d.get("chunks_written") or 0)
    d["chunks_percent"] = min(100.0, round((c_wr / c_exp) * 100, 1)) if c_exp > 0 else 0.0

    now_dt = datetime.now(timezone.utc)
    elapsed_sec, _, _ = compute_run_active_timing(d, now_dt=now_dt)
    d["elapsed_seconds"] = elapsed_sec

    status_str = str(d.get("status") or "")
    total = int(d.get("total_files") or 0)
    processed = int(d.get("processed_files") or 0)
    if status_str == "running" and d.get("discovery_complete") and total > processed:
        summary = _extract_run_summary_dict(d)
        timing = summary.get("timing") if isinstance(summary.get("timing"), dict) else {}
        stored_spd = float(d.get("speed_files_per_sec") or 0.0)
        stored_eta = d.get("eta_seconds")
        last_prog_dt = _parse_utc_iso(timing.get("last_progress_at"))
        since_last = max(0.0, (now_dt - last_prog_dt).total_seconds()) if last_prog_dt else float("inf")
        job = (worker or {}).get("active_job")
        queued = worker is not None and (
            (job and job.get("run_id") != d.get("run_id"))
            or (not job and (not worker.get("is_running") or since_last > RUN_RATE_WINDOW_SECONDS))
        )
        if queued or since_last > RUN_RATE_WINDOW_SECONDS or stored_spd < 1 / RUN_RATE_WINDOW_SECONDS or stored_eta is None:
            d.update(speed_files_per_sec=None, eta_seconds=None, eta_measured=False)
            d["eta_note"] = "Sırada bekliyor" if queued else "İşlem hızı ölçülüyor…"
            if queued:
                d["queue_state"] = "waiting"
                d["current_file"] = None
        else:
            expected_interval = 1.0 / stored_spd
            if since_last > max(1.5, expected_interval * 1.25):
                live_eta = round(float(stored_eta) + since_last - expected_interval, 1)
                d["speed_files_per_sec"] = 0.5 * (stored_spd + 1.0 / since_last)
                d["eta_seconds"] = live_eta
                d["eta_measured"] = True
                d["eta_note"] = f"{format_eta_note_tr(live_eta)} (ölçülen hıza göre)"
            elif float(stored_eta) > 0:
                live_eta = round(max(1.0, float(stored_eta) * 0.65, float(stored_eta) - since_last), 1)
                d["eta_seconds"] = live_eta
                d["eta_note"] = f"{format_eta_note_tr(live_eta)} (ölçülen hıza göre)"
    elif status_str == "discovering":
        if not d.get("eta_note") or d.get("eta_note") == "Henüz ölçülmedi":
            d["eta_note"] = "Klasörler taranıyor (hız ölçülüyor)"

    if not d.get("eta_note"):
        d["eta_note"] = "Henüz ölçülmedi"
    return d


def _active_archive_run(runs, worker):
    current_id = (worker.get("active_job") or {}).get("run_id")
    active = [run for run in runs if run.get("status") in {"discovering", "running"}]
    return next((run for run in active if run.get("run_id") == current_id), active[0] if active else None)


class ArchiveOpsViewModel:
    """`Arşiv işlemleri` görünümü, arka plan tarama, dosya izleme ve uzlaştırma koordinatörü."""

    def __init__(self, engine: EngineModel, **watcher_kwargs: Any) -> None:
        self.engine = engine
        self.watcher = ArchiveWatcherService(engine, **watcher_kwargs)

    def sync_allowed_roots_to_sources(self) -> list[dict[str, Any]]:
        return self.watcher.sync_allowed_roots_to_sources(self.engine.catalog)

    def register_source(
        self,
        path: str | Path,
        *,
        name: Optional[str] = None,
        source_id: Optional[str] = None,
        watch_enabled: bool = True,
        read_only: bool = True,
    ) -> dict[str, Any]:
        if not read_only:
            raise ValueError("Arşiv kaynakları yalnızca salt okunur (read_only=True) olarak eklenebilir.")
        vs = getattr(self.engine, "vector_store", None)
        qd_loc = getattr(vs, "location", None) if vs is not None else None
        if qd_loc in {":memory:", "remote", None}:
            qd_loc = None
        validated = validate_archive_root_isolation(
            [path],
            db_path=getattr(self.engine.catalog, "db_path", None),
            qdrant_path=qd_loc,
        )
        resolved = validated[0]
        existing_roots = list(getattr(self.engine.security_policy, "allowed_roots", []) or [])
        if not any(Path(r).resolve() == resolved for r in existing_roots):
            existing_roots.append(resolved)
            self.engine.security_policy.allowed_roots = existing_roots
        online, err = self.watcher._is_source_online(str(resolved))
        is_unc = str(path).strip().startswith((r"\\", "//"))
        src = self.engine.catalog.upsert_archive_source(
            root_path=resolved,
            name=name,
            source_id=source_id,
            source_type="unc" if is_unc else "local",
            read_only=True,
            watch_enabled=watch_enabled,
            watch_mode="polling" if is_unc else "read_directory_changes",
            max_detection_interval_sec=(
                round(self.watcher.unc_poll_interval_sec + self.watcher.stability_window_sec, 2)
                if is_unc
                else round(self.watcher.stability_window_sec + 1.0, 2)
            ),
            status="online" if online else "offline",
            last_error=err,
        )
        if self.watcher.is_running:
            self.watcher._attach_watchers()
        return src

    def start_automation(self, *, run_startup_reconcile: bool = True) -> dict[str, Any]:
        return self.watcher.start(run_startup_reconcile=run_startup_reconcile)

    def stop(self, timeout: Optional[float] = None) -> dict[str, Any]:
        return self.watcher.stop(timeout=timeout)

    def pause_operations(self, *, wait: bool = True, timeout: float = 2.5) -> dict[str, Any]:
        st = self.watcher.pause(wait=wait, timeout=timeout)
        ov = self.get_operations_overview()
        return {
            **ov,
            "status": st.get("status"),
            "is_paused": st.get("is_paused"),
            "pause_requested": st.get("pause_requested"),
        }

    def resume_operations(self) -> dict[str, Any]:
        st = self.watcher.resume()
        ov = self.get_operations_overview()
        return {
            **ov,
            "status": st.get("status"),
            "is_paused": st.get("is_paused"),
            "resumed_runs": st.get("resumed_runs", []),
            **({"message": st["message"]} if st.get("message") else {}),
        }

    def start_background_scan(
        self,
        directories: Optional[list[str | Path]] = None,
        *,
        run_kind: str = "initial_scan",
        wait_for_discovery: bool = False,
    ) -> dict[str, Any]:
        run = self.watcher.start_background_scan(
            directories=directories,
            run_kind=run_kind,
            wait_for_discovery=wait_for_discovery,
        )
        return _enrich_run(run) or run

    def reconcile_sources(self, source_id: Optional[str] = None) -> dict[str, Any]:
        return self.watcher.reconcile_sources(source_id=source_id, create_run=True)

    def _mark_retry_run(self, run_id: str) -> None:
        cat = self.engine.catalog
        if self.watcher.indexing_schedule and self.watcher._is_pause_requested():
            run = cat.get_archive_run(run_id)
            cat.update_archive_run(
                run_id, status="paused", current_stage="paused", finished_at=None,
                eta_note=self.watcher._pause_note(),
                summary_json=self.watcher._paused_summary_json(cat, run_id, run),
            )
        else:
            cat.update_archive_run(run_id, status="running", finished_at=None, current_stage="queued")
        cat.recalculate_archive_run_counters(run_id)

    def retry_queue_item(self, item_id: int) -> dict[str, Any]:
        cat = self.engine.catalog
        row = cat._conn.execute(
            "SELECT * FROM archive_ingestion_queue WHERE id = ?",
            (int(item_id),),
        ).fetchone()
        if not row:
            raise LookupError(f"Kuyruk öğesi bulunamadı: #{item_id}")
        updated = cat.retry_ingestion_queue_item(int(item_id))
        if row["run_id"]:
            cat.upsert_archive_run_file(
                run_id=str(row["run_id"]),
                file_path=str(row["file_path"]),
                source_id=str(row["source_id"]),
                outcome="pending",
                stage="queued",
                wait_reason="Kullanıcı tarafından yeniden deneme istendi.",
            )
            self._mark_retry_run(str(row["run_id"]))
        self.watcher._bump_progress()
        if self.watcher.is_running:
            self.watcher._wake_event.set()
        return {"retried": updated, "item_id": int(item_id)}

    def retry_failed_items(self) -> dict[str, Any]:
        cat = self.engine.catalog
        failed_rows = cat._conn.execute(
            "SELECT id, run_id, source_id, file_path FROM archive_ingestion_queue WHERE status IN ('failed', 'retry_wait')"
        ).fetchall()
        updated = cat.retry_ingestion_queue_item(None)
        touched_runs: set[str] = set()
        for r in failed_rows:
            if r["run_id"]:
                touched_runs.add(str(r["run_id"]))
                cat.upsert_archive_run_file(
                    run_id=str(r["run_id"]),
                    file_path=str(r["file_path"]),
                    source_id=str(r["source_id"]),
                    outcome="pending",
                    stage="queued",
                    wait_reason="Toplu yeniden deneme istendi.",
                )
        for rid in touched_runs:
            self._mark_retry_run(rid)
        self.watcher._bump_progress()
        if self.watcher.is_running:
            self.watcher._wake_event.set()
        return {"retried": updated}

    def get_run_detail(self, run_id: str) -> Optional[dict[str, Any]]:
        run = self.engine.catalog.get_archive_run(run_id, include_files=True)
        return _enrich_run(run, self.watcher.get_worker_state())

    def get_progress_summary(self) -> dict[str, Any]:
        cat = self.engine.catalog
        recent_runs = cat.list_archive_runs(limit=15)
        worker = self.watcher.get_worker_state()
        active_run = _active_archive_run(recent_runs, worker)
        paused_run = next((run for run in recent_runs if run.get("status") == "paused"), None)
        queued = cat._conn.execute(
            "SELECT COUNT(*) FROM archive_ingestion_queue WHERE status IN ('pending', 'waiting_stable', 'processing', 'retry_wait')"
        ).fetchone()
        return {
            "worker": worker,
            "active_run": _enrich_run(active_run, worker),
            "paused_run": _enrich_run(paused_run),
            "has_queued": bool(queued[0]),
            "queue_count": int(queued[0]),
        }

    def get_document_progress_counts(self) -> dict[str, int]:
        row = self.engine.catalog._conn.execute(
            "SELECT COUNT(*) AS total_documents, COUNT(CASE WHEN is_indexed = 1 THEN 1 END) "
            "AS indexed_documents FROM documents WHERE is_deleted = 0"
        ).fetchone()
        return dict(row)

    def get_operations_overview(self) -> dict[str, Any]:
        cat = self.engine.catalog
        sources = self.watcher.build_readonly_sources_snapshot(cat)

        vs = getattr(self.engine, "vector_store", None)
        prof = dict(getattr(self.engine, "runtime_profile", {}) or {})
        expected_model = getattr(self.engine.ollama, "embedding_model", None)
        expected_digest = getattr(self.engine.ollama, "expected_model_digest", None)
        expected_dim = prof.get("vector_dim")
        q_enabled = bool(vs and vs.enabled)
        vec_summary = cat.get_vector_verification_summary(
            expected_model=expected_model,
            expected_dim=expected_dim,
            expected_digest=expected_digest,
            qdrant_enabled=q_enabled,
            qdrant_points=vs.total_points() if q_enabled else 0,
            qdrant_model=vs.collection_embedding_model() if q_enabled else None,
            qdrant_dim=vs.collection_dim() if q_enabled else None,
            qdrant_digest=vs.collection_model_digest() if q_enabled else None,
        )
        cat_stats = cat.get_catalog_stats()

        # Derin analiz özeti (yalnız aggregated sayılar)
        job_rows = cat._conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM processing_jobs GROUP BY status"
        ).fetchall()
        job_counts = {str(r["status"]): int(r["cnt"]) for r in job_rows}
        deep_pending = job_counts.get("pending", 0) + job_counts.get("running", 0)
        deep_done = job_counts.get("completed", 0)
        deep_failed = job_counts.get("failed", 0)
        deep_running = bool(getattr(getattr(self.engine, "worker", None), "is_running", False))
        deep_total = deep_pending + deep_done + deep_failed
        if deep_running:
            deep_label = f"Çalışıyor ({deep_done}/{deep_total})"
        elif deep_total == 0:
            deep_label = "İsteğe bağlı · Kuyrukta görev yok"
        elif deep_pending > 0:
            deep_label = f"Beklemede ({deep_pending} görev bekliyor)"
        elif deep_failed > 0:
            deep_label = f"Kısmen tamamlandı ({deep_failed} hatalı)"
        else:
            deep_label = f"Tamamlandı ({deep_done} görev)"

        # Kaynak başına sayılar (queue + documents) — salt-okunur sorgular
        q_by_source: dict[str, dict[str, int]] = {}
        in_flight_by_source: dict[str, dict[str, Any]] = {}
        for qr in cat._conn.execute(
            "SELECT source_id, status, COUNT(*) AS cnt FROM archive_ingestion_queue GROUP BY source_id, status"
        ).fetchall():
            sid = str(qr["source_id"])
            q_by_source.setdefault(sid, {})[str(qr["status"])] = int(qr["cnt"])
        for pr in cat._conn.execute(
            "SELECT source_id, file_name, file_path, stage, chunks_written, chunks_expected FROM archive_ingestion_queue WHERE status = 'processing' ORDER BY updated_at DESC"
        ).fetchall():
            sid = str(pr["source_id"])
            if sid not in in_flight_by_source:
                in_flight_by_source[sid] = dict(pr)

        docs_by_source: dict[str, dict[str, int]] = {}
        for dr in cat._conn.execute(
            """
            SELECT COALESCE(source_id, '') AS sid, health_status, is_indexed, COUNT(*) AS cnt
            FROM documents WHERE is_deleted = 0
            GROUP BY sid, health_status, is_indexed
            """
        ).fetchall():
            sid = str(dr["sid"])
            b = docs_by_source.setdefault(sid, {"total": 0, "indexed": 0, "failed": 0, "skipped": 0, "healthy": 0})
            cnt = int(dr["cnt"])
            b["total"] += cnt
            if int(dr["is_indexed"] or 0) == 1:
                b["indexed"] += cnt
            hs = str(dr["health_status"] or "")
            if hs in {"healthy", "partial_ocr"}:
                b["healthy"] += cnt
            elif hs in {"unsupported", "empty"}:
                b["skipped"] += cnt
            elif hs in {"corrupted", "encrypted", "access_denied"}:
                b["failed"] += cnt

        enriched_sources: list[dict[str, Any]] = []
        for s in sources:
            sid = str(s["source_id"])
            qb = q_by_source.get(sid, {})
            db = docs_by_source.get(sid, {"total": 0, "indexed": 0, "failed": 0, "skipped": 0, "healthy": 0})
            infl = in_flight_by_source.get(sid)
            enriched_sources.append({
                **s,
                "read_only": bool(s.get("read_only", 1)),
                "watch_enabled": bool(s.get("watch_enabled", 1)),
                "pending_count": qb.get("pending", 0) + qb.get("waiting_stable", 0),
                "processing_count": qb.get("processing", 0),
                "retry_queued_count": qb.get("retry_wait", 0),
                "failed_count": max(qb.get("failed", 0), db["failed"]),
                "unchanged_count": qb.get("unchanged", 0),
                "skipped_count": max(qb.get("skipped", 0), db["skipped"]),
                "succeeded_count": db["indexed"],
                "catalog_docs_total": db["total"],
                "in_flight_file": infl["file_name"] if infl else None,
                "in_flight_stage": infl["stage"] if infl else None,
                "in_flight_chunks_written": infl["chunks_written"] if infl else 0,
                "in_flight_chunks_expected": infl["chunks_expected"] if infl else 0,
            })

        raw_runs = cat.list_archive_runs(limit=15)
        worker = self.watcher.get_worker_state()
        recent_runs = [_enrich_run(r, worker) for r in raw_runs if r]
        active_run = _active_archive_run(recent_runs, worker)
        paused_run = next(
            (r for r in recent_runs if r and r.get("status") == "paused"),
            None,
        )
        focus_run = active_run or paused_run or (recent_runs[0] if recent_runs else None)
        run_files: list[dict[str, Any]] = []
        if focus_run:
            frows = cat._conn.execute(
                """
                SELECT * FROM archive_run_files
                WHERE run_id = ?
                ORDER BY CASE outcome
                    WHEN 'processing' THEN 0
                    WHEN 'retry_queued' THEN 1
                    WHEN 'failed' THEN 2
                    WHEN 'pending' THEN 3
                    ELSE 4 END, id DESC
                LIMIT 150
                """,
                (focus_run["run_id"],),
            ).fetchall()
            run_files = [dict(fr) for fr in frows]

        queue_rows = cat.list_ingestion_queue(limit=100)
        queue_items = []
        for qr in queue_rows:
            q_stat = str(qr.get("status") or "")
            queue_items.append({
                **qr,
                "can_retry": q_stat in {"failed", "retry_wait", "skipped", "waiting_stable"},
            })

        search_ready_row = cat._conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM documents
            WHERE is_deleted = 0 AND is_indexed = 1
              AND (
                  searchable_version_id IS NOT NULL
                  OR COALESCE(vector_status, 'unmeasured') != 'activation_pending'
              )
            """
        ).fetchone()
        search_ready_docs = int(search_ready_row["cnt"]) if search_ready_row else 0
        act_pending_cnt = int((vec_summary.get("counts") or {}).get("activation_pending") or 0)
        cat_indexed_docs = int(cat_stats.get("indexed_documents") or 0)
        if search_ready_docs > 0:
            cat_ready = True
            cat_status_label = f"Hazır ({search_ready_docs} belge · {cat_stats.get('total_chunks', 0)} parça)"
        elif cat_indexed_docs > 0 and act_pending_cnt > 0:
            cat_ready = False
            cat_status_label = f"Etkinleştirme bekleniyor ({cat_indexed_docs} belge)"
        else:
            cat_ready = False
            cat_status_label = "Henüz indekslenmiş belge yok"

        telemetry_fn = getattr(cat, "get_write_lock_telemetry", None)
        write_lock_telemetry = telemetry_fn() if callable(telemetry_fn) else {}
        queue_count = sum(
            counts.get(status, 0)
            for counts in q_by_source.values()
            for status in ("pending", "waiting_stable", "processing", "retry_wait")
        )

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "worker": worker,
            "has_queued": bool(queue_count),
            "queue_count": queue_count,
            "write_lock_telemetry": write_lock_telemetry,
            "subsystems": {
                "catalog_fts": {
                    "ready": cat_ready,
                    "total_documents": int(cat_stats.get("total_documents") or 0),
                    "indexed_documents": cat_indexed_docs,
                    "search_ready_documents": search_ready_docs,
                    "total_chunks": int(cat_stats.get("total_chunks") or 0),
                    "total_cells": int(cat_stats.get("total_cells") or 0),
                    "status_label": cat_status_label,
                },
                "vector_qdrant": vec_summary,
                "deep_analysis": {
                    "is_running": deep_running,
                    "pending_count": deep_pending,
                    "completed_count": deep_done,
                    "failed_count": deep_failed,
                    "deep_model": self.engine.deep_model.llm_model,
                    "status_label": deep_label,
                },
            },
            "sources": enriched_sources,
            "active_run": active_run,
            "paused_run": paused_run,
            "focus_run": focus_run,
            "recent_runs": recent_runs,
            "run_files": run_files,
            "queue_items": queue_items,
            "run_kind_labels": RUN_KIND_LABELS,
        }
