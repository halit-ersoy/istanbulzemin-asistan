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
        self._stop_requested = False
        self._bg_stop_event: Optional[threading.Event] = None
        self.last_error: Optional[str] = None
        self.last_stop_message: Optional[str] = None

    def _build_pipeline_stages(
        self,
        *,
        is_running: bool,
        stop_requested: bool,
        live_status: dict[str, Any],
        queue_by_type: dict[str, dict[str, int]],
        pending: int,
        completed: int,
        failed: int,
        total: int,
        analysis_complete: bool,
    ) -> list[dict[str, Any]]:
        phase = str(live_status.get("phase") or "idle")
        sec_q = queue_by_type.get("section_profile") or {}
        doc_q = queue_by_type.get("document_profile") or {}

        sec_done = int(sec_q.get("completed", 0)) + int(sec_q.get("skipped", 0))
        sec_total = sum(int(sec_q.get(k, 0)) for k in ("pending", "running", "completed", "failed", "skipped"))
        sec_running = int(sec_q.get("running", 0))
        sec_failed = int(sec_q.get("failed", 0))
        sec_pending = int(sec_q.get("pending", 0))

        doc_done = int(doc_q.get("completed", 0)) + int(doc_q.get("skipped", 0))
        doc_total = sum(int(doc_q.get(k, 0)) for k in ("pending", "running", "completed", "failed", "skipped"))
        doc_running = int(doc_q.get("running", 0))
        doc_failed = int(doc_q.get("failed", 0))
        doc_pending = int(doc_q.get("pending", 0))

        # 1) Hazırlık
        if self.last_error and not is_running and phase == "blocked" and int(live_status.get("run_processed") or 0) == 0:
            prep_status = "blocked"
            prep_detail = self.last_error
        elif is_running and phase == "preparing":
            prep_status = "active"
            prep_detail = str(live_status.get("detail") or "Model bağlantısı doğrulanıyor…")
        elif is_running or completed > 0 or phase in ("section_profile", "document_profile", "vector_sync", "paused", "completed"):
            prep_status = "completed"
            prep_detail = f"Model hazır ({self.engine.ollama.llm_model})"
        else:
            prep_status = "pending"
            prep_detail = f"Seçili model: {self.engine.ollama.llm_model}"

        # 2) Bölüm Analizi
        if sec_total == 0:
            sec_status = "pending"
            sec_detail = "Kuyrukta bölüm görevi yok"
        elif is_running and (phase == "section_profile" or sec_running > 0):
            sec_status = "paused" if stop_requested else "active"
            sec_detail = f"{sec_done}/{sec_total} bölüm tamamlandı"
        elif sec_pending == 0 and sec_failed == 0:
            sec_status = "completed"
            sec_detail = f"{sec_done}/{sec_total} bölüm tamamlandı"
        elif stop_requested or (not is_running and self.last_stop_message and sec_pending > 0):
            sec_status = "paused"
            sec_detail = f"{sec_done}/{sec_total} bölüm · Duraklatıldı"
        elif sec_failed > 0 and sec_pending == 0:
            sec_status = "blocked"
            sec_detail = f"{sec_done}/{sec_total} · {sec_failed} hatalı"
        else:
            sec_status = "pending"
            sec_detail = f"{sec_done}/{sec_total} bölüm tamamlandı"

        # 3) Belge Anlam Kartı
        if doc_total == 0:
            doc_status = "pending"
            doc_detail = "Kuyrukta belge özeti yok"
        elif is_running and (phase == "document_profile" or doc_running > 0):
            doc_status = "paused" if stop_requested else "active"
            doc_detail = f"{doc_done}/{doc_total} belge tamamlandı"
        elif doc_pending == 0 and doc_failed == 0:
            doc_status = "completed"
            doc_detail = f"{doc_done}/{doc_total} belge tamamlandı"
        elif stop_requested or (not is_running and self.last_stop_message and doc_pending > 0 and sec_done > 0):
            doc_status = "paused"
            doc_detail = f"{doc_done}/{doc_total} belge · Sıradaki belge bekliyor"
        elif doc_failed > 0 and doc_pending == 0:
            doc_status = "blocked"
            doc_detail = f"{doc_done}/{doc_total} · {doc_failed} hatalı"
        else:
            doc_status = "pending"
            doc_detail = f"{doc_done}/{doc_total} belge tamamlandı"

        # 4) Vektör ve İlişki Güncellemesi
        if is_running and phase == "vector_sync":
            vec_status = "active"
            vec_detail = str(live_status.get("detail") or "Vektör dizini güncelleniyor…")
        elif analysis_complete or (total > 0 and pending == 0 and failed == 0):
            vec_status = "completed"
            vec_detail = "Vektör ve belge ilişkileri güncel"
        elif phase == "blocked" and self.last_run_stats.get("vector_sync_error"):
            vec_status = "blocked"
            vec_detail = str(self.last_run_stats.get("vector_sync_error"))
        else:
            vec_status = "pending"
            vec_detail = "Her analiz döngüsü sonunda otomatik çalışır"

        # 5) Sonuç
        if is_running and stop_requested:
            end_status = "paused"
            end_detail = "Güvenli durdurma bekleniyor"
        elif is_running:
            end_status = "pending"
            end_detail = f"{pending + int(live_status.get('current_job') is not None)} görev kaldı"
        elif analysis_complete or (total > 0 and pending == 0 and failed == 0):
            end_status = "completed"
            end_detail = "Tüm kartlar model tarafından doğrulandı"
        elif self.last_stop_message and not self.last_error:
            end_status = "paused"
            end_detail = "Kullanıcı isteğiyle durduruldu; kaldığı yerden sürer"
        elif self.last_error or failed > 0:
            end_status = "blocked"
            end_detail = self.last_error or f"{failed} hatalı görev inceleme bekliyor"
        else:
            end_status = "pending"
            end_detail = "Analiz başlatılmayı bekliyor"

        return [
            {"order": 1, "key": "prepare", "title": "Model ve Sürüm", "status": prep_status, "detail": prep_detail},
            {"order": 2, "key": "section_profile", "title": "Bölüm Analizi", "status": sec_status, "detail": sec_detail, "done": sec_done, "total": sec_total, "running": sec_running, "failed": sec_failed},
            {"order": 3, "key": "document_profile", "title": "Belge Kartı", "status": doc_status, "detail": doc_detail, "done": doc_done, "total": doc_total, "running": doc_running, "failed": doc_failed},
            {"order": 4, "key": "vector_sync", "title": "Vektör & İlişki", "status": vec_status, "detail": vec_detail},
            {"order": 5, "key": "complete", "title": "Tamamlanma", "status": end_status, "detail": end_detail},
        ]

    def get_queue_overview(
        self,
        doc_limit: int = 120,
        doc_filter: Optional[str] = None,
        summary_only: bool = False,
        include_models: bool = True,
    ) -> dict[str, Any]:
        """Kuyruk durumunu, canlı ilerlemeyi, aşamaları, belge sırasını ve kalan tahmini süreyi döndürür."""
        is_running = bool(self._thread and self._thread.is_alive()) or self.worker.is_running
        if summary_only and not is_running:
            return {"is_running": False, "stop_requested": False}
        counts = self.engine.catalog.get_job_counts(active_only=True)
        pending = counts.get("pending", 0)
        running = counts.get("running", 0)
        completed = counts.get("completed", 0)
        failed = counts.get("failed", 0)
        skipped = counts.get("skipped", 0)
        total = pending + running + completed + failed + skipped

        progress_percent = round((completed / total * 100), 1) if total > 0 else 0.0
        live_status: dict[str, Any] = (
            self.worker.get_live_status()
            if hasattr(self.worker, "get_live_status")
            else {"phase": "idle", "recent_events": []}
        )
        stop_requested = bool(
            is_running and (
                self._stop_requested
                or (self._bg_stop_event is not None and self._bg_stop_event.is_set())
                or live_status.get("stop_requested")
            )
        )
        if summary_only:
            current_job = live_status.get("current_job") or {}
            return {
                "is_running": is_running,
                "stop_requested": stop_requested,
                "total_jobs": total,
                "pending_count": pending,
                "completed_count": completed,
                "failed_count": failed,
                "progress_percent": progress_percent,
                "live_status": {
                    "phase_label": live_status.get("phase_label"),
                    "current_job": {key: current_job[key] for key in ("id", "stage", "file_name") if key in current_job},
                },
            }
        legacy_count = self.engine.catalog._conn.execute(
            "SELECT COUNT(*) FROM processing_jobs WHERE status='completed' AND attempt_count=0"
        ).fetchone()[0]

        # Çalışırken canlı hızı, bitince son döngü hızını kullan; ölçüm yoksa açıkça belirt
        queue_by_type = self.engine.catalog.get_job_counts_by_type(active_only=True)
        raw_live_speed = live_status.get("live_speed_jobs_per_sec")
        raw_last_speed = self.last_run_stats.get("processing_speed_jobs_per_sec")
        live_speed = float(raw_live_speed) if isinstance(raw_live_speed, (int, float)) else 0.0
        last_speed = float(raw_last_speed) if isinstance(raw_last_speed, (int, float)) else 0.0
        if is_running and live_speed > 0:
            speed: Optional[float] = round(live_speed, 4 if live_speed < 0.1 else 2)
            speed_is_live = True
        elif last_speed > 0:
            speed = round(last_speed, 4 if last_speed < 0.1 else 2)
            speed_is_live = False
        elif live_speed > 0:
            speed = round(live_speed, 4 if live_speed < 0.1 else 2)
            speed_is_live = True
        else:
            speed = None
            speed_is_live = False

        sec_q = queue_by_type.get("section_profile") or {}
        doc_q = queue_by_type.get("document_profile") or {}
        sec_rem = int(sec_q.get("pending", 0)) + int(sec_q.get("running", 0))
        doc_rem = int(doc_q.get("pending", 0)) + int(doc_q.get("running", 0))
        avg_by_type = live_status.get("avg_sec_by_type") or {}
        remaining_jobs = pending + running
        if remaining_jobs == 0 and total > 0 and failed == 0:
            est_seconds: Optional[float] = 0.0
            eta_measured = True
            eta_note = "Etkin kuyruktaki tüm işler tamamlandı."
        elif speed and speed > 0:
            fallback_per_job = 1.0 / speed
            if avg_by_type:
                sec_dur = float(avg_by_type.get("section_profile") or fallback_per_job)
                doc_dur = float(avg_by_type.get("document_profile") or sec_dur)
                other_rem = max(0, remaining_jobs - sec_rem - doc_rem)
                est_seconds = round((sec_rem * sec_dur) + (doc_rem * doc_dur) + (other_rem * fallback_per_job), 1)
                eta_note = (
                    f"İş türü süreleri ve canlı hızla ({speed:.4f} iş/sn) hesaplandı."
                    if speed < 0.1
                    else f"İş türü süreleri ve canlı hızla ({speed:.2f} iş/sn) hesaplandı."
                )
            else:
                est_seconds = round(remaining_jobs / speed, 1)
                sp_txt = f"{speed:.4f}" if speed < 0.1 else f"{speed:.2f}"
                eta_note = (
                    f"Canlı işleme hızına ({sp_txt} iş/sn) göre hesaplandı."
                    if speed_is_live
                    else f"Ölçülen işleme hızına ({sp_txt} iş/sn) göre hesaplandı."
                )
            eta_measured = True
        elif is_running:
            est_seconds = None
            eta_measured = False
            eta_note = "Yeterli örnek (en az 2 görev) birikince canlı hız ve tahmini süre hesaplanacak."
        else:
            est_seconds = None
            eta_measured = False
            eta_note = "Henüz ölçülmüş işleme hızı yok; tahmini kalan süre hesaplanamadı."

        coverage = (
            self.engine.catalog.get_deep_analysis_coverage()
            if hasattr(self.engine.catalog, "get_deep_analysis_coverage")
            else {}
        )
        card_counts = dict(coverage.get("active_card_states") or {}) if coverage else {}
        if not card_counts:
            card_counts = {"model_generated": 0, "partial": 0, "empty_verified": 0, "draft": 0, "legacy_unverified": 0}
            active_idx = self.engine.catalog.get_current_index_version_id()
            for table in ("document_profiles", "section_profiles"):
                for row in self.engine.catalog._conn.execute(
                    f"""
                    SELECT p.analysis_state, COUNT(*) FROM {table} p
                    JOIN document_versions v ON v.id=p.version_id JOIN documents d ON d.id=p.doc_id
                    WHERE v.is_active=1 AND d.is_deleted=0 AND p.index_version_id=?
                    GROUP BY p.analysis_state
                    """,
                    (active_idx,),
                ).fetchall():
                    card_counts[row[0]] = card_counts.get(row[0], 0) + row[1]
        else:
            for k in ("model_generated", "partial", "empty_verified", "draft", "legacy_unverified"):
                card_counts.setdefault(k, 0)

        method_labels = {
            "llm_single": "tekil model analizi",
            "llm_grouped": "gruplu model analizi",
            "llm_doc_synthesis": "belge sentezi",
            "empty_verified": "doğrulanmış boş kaynak",
            "draft": "taslak (henüz işlenmedi)",
            "legacy_unknown": "eski yöntem belirsiz",
            "legacy_unverified": "eski yöntem belirsiz",
        }
        raw_methods = dict(coverage.get("production_methods") or {}) if coverage else {}
        production_method_details = [
            {
                "method": m_key,
                "label": method_labels.get(m_key, m_key),
                "count": int(m_cnt),
            }
            for m_key, m_cnt in raw_methods.items()
            if int(m_cnt) > 0
        ]

        non_ready_cards = sum(
            int(n) for st, n in card_counts.items()
            if st not in ("model_generated", "empty_verified")
        )
        analysis_complete = (
            total > 0
            and completed == total
            and failed == 0
            and (int(card_counts.get("model_generated", 0)) + int(card_counts.get("empty_verified", 0))) > 0
            and non_ready_cards == 0
        )

        doc_queue_data = (
            self.engine.catalog.get_deep_analysis_document_queue(
                limit=max(1, min(int(doc_limit or 120), 500)),
                status_filter=doc_filter,
            )
            if hasattr(self.engine.catalog, "get_deep_analysis_document_queue")
            else {"summary": {"total_docs": 0, "completed_docs": 0, "in_progress_docs": 0, "pending_docs": 0, "failed_docs": 0}, "documents": []}
        )
        stages = self._build_pipeline_stages(
            is_running=is_running,
            stop_requested=stop_requested,
            live_status=live_status,
            queue_by_type=queue_by_type,
            pending=pending,
            completed=completed,
            failed=failed,
            total=total,
            analysis_complete=analysis_complete,
        )

        return {
            "analysis_complete": analysis_complete,
            "active_card_states": card_counts,
            "production_methods": raw_methods,
            "production_method_details": production_method_details,
            "coverage": coverage,
            "is_running": is_running,
            "stop_requested": stop_requested,
            "deep_model": self.engine.ollama.llm_model,
            "deep_think_enabled": bool(getattr(self.engine.ollama, "deep_think_enabled", False)),
            **({"local_models": self.engine.ollama.list_local_llm_models()} if include_models else {}),
            "skipped_count": skipped,
            "last_error": self.last_error,
            "last_stop_message": self.last_stop_message,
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
            "speed_is_live": speed_is_live,
            "last_run_stats": self.last_run_stats,
            "queue_by_type": queue_by_type,
            "live_status": live_status,
            "stages": stages,
            "document_summary": doc_queue_data.get("summary") or {},
            "document_queue": doc_queue_data.get("documents") or [],
        }

    def preview_model_transition(self, target_model: Optional[str] = None) -> dict[str, Any]:
        """Yazma yapmadan derin analiz model/istem sürüm geçişinin etkisini önizler."""
        return self.deep_index_service.preview_model_transition(target_model=target_model)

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
        model_digest: Optional[str] = None,
    ) -> dict[str, Any]:
        """İşçiyi bir döngü için çalıştırır ve sonuçları raporlar."""
        resolved_digest = model_digest
        if resolved_digest is None and self.engine.ollama.is_available():
            try:
                resolved_digest = self.engine.ollama.readiness().get("model_digest")
            except Exception:
                resolved_digest = None
        stats = self.worker.run_worker_cycle(
            max_jobs=max_jobs,
            max_seconds=max_seconds,
            model_digest=resolved_digest,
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
            self.last_stop_message = None
            self._stop_requested = False
            bg_stop_event = threading.Event()
            self._bg_stop_event = bg_stop_event
            self.worker._external_stop_event = bg_stop_event

            active_model = self.engine.ollama.llm_model
            active_think = bool(getattr(self.engine.ollama, "deep_think_enabled", False))
            if hasattr(self.worker, "set_preparing_stage"):
                self.worker.set_preparing_stage(
                    active_model,
                    f"Yerel model ({active_model}) ve analiz kuyruğu hazırlanıyor…",
                )

            def run():
                # A separate connection avoids sharing transactions with request threads.
                from models.catalog_model import CatalogModel
                catalog = None
                original = self.worker.service
                try:
                    if bg_stop_event.is_set():
                        msg = "Derin analiz başlatılmadan durduruldu; kuyruk korundu."
                        self.last_stop_message = msg
                        if hasattr(self.worker, "mark_paused"):
                            self.worker.mark_paused(msg)
                        return
                    if self.engine.catalog.db_path != ":memory:":
                        catalog = CatalogModel(self.engine.catalog.db_path)
                        self.worker.service = DeepIndexService(catalog, self.engine.ollama)
                    readiness = self.engine.ollama.readiness() if self.engine.ollama.is_available() else {}
                    if bg_stop_event.is_set():
                        msg = "Derin analiz başlatılmadan durduruldu; kuyruk korundu."
                        self.last_stop_message = msg
                        if hasattr(self.worker, "mark_paused"):
                            self.worker.mark_paused(msg)
                        return
                    if readiness.get("service_available") is True and readiness.get("ready") is False:
                        msg = (
                            f"Seçili model yerelde yüklü değil ({active_model}). "
                            "Lütfen Modelleri Yönet üzerinden modeli indirin veya kurulu bir model seçin."
                        )
                        self.last_error = msg
                        if hasattr(self.worker, "reset_live_state_for_error"):
                            self.worker.reset_live_state_for_error(msg)
                        return

                    stats = self.worker.run_worker_cycle(
                        idle_sleep_sec=0.05,
                        model_digest=readiness.get("model_digest"),
                    )
                    self.last_run_stats = stats
                    if stats.get("stopped_by_user"):
                        self.last_error = None
                        self.last_stop_message = (
                            stats.get("blocked_reason")
                            or "Derin analiz kullanıcı tarafından güvenli şekilde durduruldu; tamamlanan parçalar korundu."
                        )
                    else:
                        self.last_stop_message = None
                        self.last_error = stats.get("blocked_reason") or stats.get("vector_sync_error")
                except Exception as exc:
                    self.last_error = str(exc)
                    if hasattr(self.worker, "reset_live_state_for_error"):
                        self.worker.reset_live_state_for_error(str(exc))
                finally:
                    self._stop_requested = False
                    if self._bg_stop_event is bg_stop_event:
                        self._bg_stop_event = None
                    if getattr(self.worker, "_external_stop_event", None) is bg_stop_event:
                        self.worker._external_stop_event = None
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
        self._stop_requested = True
        if self._bg_stop_event is not None:
            self._bg_stop_event.set()
        self.worker.stop()
        if self._thread:
            self._thread.join(timeout=180)

    def stop_worker(self) -> dict[str, Any]:
        """Çalışan işçiyi güvenli şekilde durdurur."""
        was_running = bool(self._thread and self._thread.is_alive()) or self.worker.is_running
        if was_running:
            self._stop_requested = True
            if self._bg_stop_event is not None:
                self._bg_stop_event.set()
        self.worker.stop()
        still_running = bool(self._thread and self._thread.is_alive()) or self.worker.is_running
        return {
            "is_running": still_running,
            "stop_requested": bool(still_running and self._stop_requested),
            "stopping": bool(still_running),
            "message": (
                "Durdurma istendi; etkin model çağrısı kesiliyor ve tamamlanan parçalar korunacak."
                if still_running
                else "Derin analiz işçisi durduruldu."
            ),
        }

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
        if affected > 0:
            self.last_error = None
        return {"retried_count": affected, "message": f"{affected} adet başarısız iş kuyruğa geri alındı."}

    def enqueue_unindexed_documents(self) -> dict[str, Any]:
        """Henüz derin analizi yapılmamış belgeleri ve bölümlerini analiz kuyruğuna ekler."""
        docs = self.engine.catalog.get_all_documents()
        index_version_id = (
            self.engine.catalog.get_current_index_version_id()
            if hasattr(self.engine.catalog, "get_current_index_version_id")
            else self.engine.catalog.ensure_default_index_version()
        )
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
                sections = self.engine.catalog.get_sections_by_doc_id(doc_id, version_id=version_id)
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
