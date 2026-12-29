"""İstanbulzemin AI — Kalıcı Görev Kaydı, Alt Adım İzleme, İptal ve Devam Servisi (B09).

Özellikler:
- Her araştırma/asistan/çıktı görevi için `task_id`, durum, başlangıç/bitiş, model, kaynak sürümleri ve hata bilgisini SQLite'ta kalıcı saklar.
- Alt adımları (`search`, `read`, `calculate`, `produce`, `validate`, `publish`) ayrı kaydeder.
- Tamamlanan alt adımları ve ara çıktılarını koruyarak yeniden deneme ve kaldığı yerden devam etme sağlar.
- Kullanıcı iptalinde çalışan model akışına / Python alt sürecine canlı iptal sinyali (`threading.Event`) iletir ve nihai durumu `cancelled` olarak günceller.
- Ölçülen süre ve kaynak tüketiminden ilerleme tahmini yapar; ölçüm yoksa tahminin ölçülmediğini açıkça bildirir.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import threading
from typing import Any, Optional, Sequence
import uuid
import weakref

from models.catalog_model import CatalogModel

STANDARD_TASK_STEPS: tuple[str, ...] = (
    "search",
    "read",
    "calculate",
    "produce",
    "validate",
    "publish",
)

TASK_STATUSES = {"pending", "running", "completed", "partial", "failed", "cancelled"}
STEP_STATUSES = {"pending", "running", "completed", "skipped", "failed", "cancelled"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_iso(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        clean = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(clean).timestamp()
    except ValueError:
        return None


def _merge_source_versions(
    existing: Sequence[Any],
    new_items: Optional[Sequence[Any]],
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in list(existing or []) + list(new_items or []):
        if not isinstance(item, dict):
            continue
        doc_id = item.get("doc_id")
        ver_id = item.get("version_id")
        url = item.get("url")
        if doc_id is not None:
            none_key = f"doc:{doc_id}:ver:None"
            key = f"doc:{doc_id}:ver:{ver_id}"
            if ver_id is not None and none_key in merged and key not in merged:
                prev = merged.pop(none_key)
                idx = order.index(none_key)
                order[idx] = key
                merged[key] = {
                    "doc_id": doc_id,
                    "version_id": ver_id,
                    "sha256": item.get("sha256") or prev.get("sha256"),
                    "file_name": item.get("file_name") or prev.get("file_name"),
                    "source_type": item.get("source_type") or prev.get("source_type") or "archive",
                    "url": url or prev.get("url"),
                    "accessed_at": item.get("accessed_at") or prev.get("accessed_at"),
                }
                continue
        elif url:
            key = f"web:{url}"
        else:
            key = f"other:{item.get('file_name') or len(order)}"
        if key not in merged:
            merged[key] = {
                "doc_id": doc_id,
                "version_id": ver_id,
                "sha256": item.get("sha256"),
                "file_name": item.get("file_name"),
                "source_type": item.get("source_type") or ("web" if url and doc_id is None else "archive"),
                "url": url,
                "accessed_at": item.get("accessed_at"),
            }
            order.append(key)
        else:
            for k in ("version_id", "sha256", "file_name", "accessed_at"):
                if merged[key].get(k) is None and item.get(k) is not None:
                    merged[key][k] = item.get(k)
    return [merged[k] for k in order]


class TaskRegistryService:
    """Araştırma, asistan ve dosya üretim görevleri için kalıcı SQLite görev kaydı."""

    _GLOBAL_LOCK = threading.RLock()
    _CANCEL_EVENTS: dict[str, threading.Event] = {}
    _SESSION_CANCEL_EVENTS: dict[str, set[threading.Event]] = {}
    _CANCEL_REASONS: "weakref.WeakKeyDictionary[threading.Event, str]" = weakref.WeakKeyDictionary()

    def __init__(self, catalog: CatalogModel) -> None:
        self.catalog = catalog
        self._lock = threading.RLock()

    @classmethod
    def mark_cancel_reason(cls, event: Optional[threading.Event], reason: str) -> None:
        if event is None or not reason:
            return
        with cls._GLOBAL_LOCK:
            existing = cls._CANCEL_REASONS.get(event)
            if reason == "user_cancelled":
                cls._CANCEL_REASONS[event] = "user_cancelled"
            elif existing != "user_cancelled" and not event.is_set():
                cls._CANCEL_REASONS[event] = reason

    @classmethod
    def get_cancel_reason(cls, event: Optional[threading.Event]) -> Optional[str]:
        if event is None:
            return None
        with cls._GLOBAL_LOCK:
            return cls._CANCEL_REASONS.get(event)

    @classmethod
    def register_session_cancel_event(cls, session_id: Optional[str], event: threading.Event) -> None:
        sid = (session_id or "").strip()
        if not sid or event is None:
            return
        with cls._GLOBAL_LOCK:
            cls._SESSION_CANCEL_EVENTS.setdefault(sid, set()).add(event)

    @classmethod
    def unregister_session_cancel_event(cls, session_id: Optional[str], event: threading.Event) -> None:
        sid = (session_id or "").strip()
        if not sid or event is None:
            return
        with cls._GLOBAL_LOCK:
            bucket = cls._SESSION_CANCEL_EVENTS.get(sid)
            if not bucket:
                return
            bucket.discard(event)
            if not bucket:
                cls._SESSION_CANCEL_EVENTS.pop(sid, None)

    @classmethod
    def cancel_session_events(cls, session_id: Optional[str], *, reason: str = "user_cancelled") -> int:
        sid = (session_id or "").strip()
        if not sid:
            return 0
        with cls._GLOBAL_LOCK:
            events = list(cls._SESSION_CANCEL_EVENTS.get(sid) or ())
            for ev in events:
                if reason == "user_cancelled":
                    cls._CANCEL_REASONS[ev] = "user_cancelled"
                elif cls._CANCEL_REASONS.get(ev) != "user_cancelled" and not ev.is_set():
                    cls._CANCEL_REASONS[ev] = reason
        for ev in events:
            ev.set()
        return len(events)

    @classmethod
    def get_cancel_event(cls, task_id: str) -> threading.Event:
        with cls._GLOBAL_LOCK:
            ev = cls._CANCEL_EVENTS.get(task_id)
            if ev is None:
                ev = threading.Event()
                cls._CANCEL_EVENTS[task_id] = ev
            return ev

    @classmethod
    def clear_cancel_event(cls, task_id: str) -> threading.Event:
        with cls._GLOBAL_LOCK:
            ev = cls._CANCEL_EVENTS.get(task_id)
            if ev is None:
                ev = threading.Event()
                cls._CANCEL_EVENTS[task_id] = ev
            else:
                ev.clear()
            cls._CANCEL_REASONS.pop(ev, None)
            return ev

    def create_task(
        self,
        task_type: str,
        query: str,
        *,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
        model_name: Optional[str] = None,
        model_digest: Optional[str] = None,
        source_versions: Optional[Sequence[dict[str, Any]]] = None,
        steps: Optional[Sequence[str]] = None,
        initial_status: str = "running",
        metrics: Optional[dict[str, Any]] = None,
    ) -> str:
        tid = task_id or f"task_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        now = _utc_now()
        step_list = list(steps or STANDARD_TASK_STEPS)
        clean_status = initial_status if initial_status in TASK_STATUSES else "running"
        src_versions = _merge_source_versions([], source_versions)
        ev = self.clear_cancel_event(tid)
        if session_id:
            self.register_session_cancel_event(session_id, ev)

        with self.catalog.atomic():
            self.catalog._conn.execute(
                """
                INSERT INTO task_runs (
                    task_id, task_type, session_id, query, status, model_name, model_digest,
                    source_versions_json, error_message, payload_json, metrics_json,
                    attempt_count, cancel_requested, started_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, '{}', ?, 1, 0, ?, ?, NULL)
                """,
                (
                    tid,
                    task_type,
                    session_id,
                    query,
                    clean_status,
                    model_name,
                    model_digest,
                    json.dumps(src_versions, ensure_ascii=False),
                    json.dumps(metrics or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            for idx, step_name in enumerate(step_list):
                self.catalog._conn.execute(
                    """
                    INSERT OR IGNORE INTO task_steps (
                        task_id, step_name, step_order, status, started_at, finished_at,
                        duration_ms, input_json, output_json, error_message, metrics_json
                    ) VALUES (?, ?, ?, 'pending', NULL, NULL, NULL, '{}', '{}', NULL, '{}')
                    """,
                    (tid, step_name, idx),
                )
        return tid

    def _ensure_step_row(self, task_id: str, step_name: str) -> None:
        row = self.catalog._conn.execute(
            "SELECT 1 FROM task_steps WHERE task_id = ? AND step_name = ?",
            (task_id, step_name),
        ).fetchone()
        if row is not None:
            return
        max_ord = self.catalog._conn.execute(
            "SELECT COALESCE(MAX(step_order), -1) FROM task_steps WHERE task_id = ?",
            (task_id,),
        ).fetchone()[0]
        self.catalog._conn.execute(
            """
            INSERT OR IGNORE INTO task_steps (
                task_id, step_name, step_order, status, started_at, finished_at,
                duration_ms, input_json, output_json, error_message, metrics_json
            ) VALUES (?, ?, ?, 'pending', NULL, NULL, NULL, '{}', '{}', NULL, '{}')
            """,
            (task_id, step_name, int(max_ord) + 1),
        )

    def start_step(
        self,
        task_id: str,
        step_name: str,
        *,
        input_data: Optional[dict[str, Any]] = None,
        metrics: Optional[dict[str, Any]] = None,
    ) -> None:
        now = _utc_now()
        with self.catalog.atomic():
            self._ensure_step_row(task_id, step_name)
            self.catalog._conn.execute(
                """
                UPDATE task_steps
                SET status = 'running',
                    started_at = COALESCE(started_at, ?),
                    finished_at = NULL,
                    error_message = NULL,
                    input_json = ?,
                    metrics_json = ?
                WHERE task_id = ? AND step_name = ?
                """,
                (
                    now,
                    json.dumps(input_data or {}, ensure_ascii=False),
                    json.dumps(metrics or {}, ensure_ascii=False),
                    task_id,
                    step_name,
                ),
            )
            self.catalog._conn.execute(
                "UPDATE task_runs SET updated_at = ? WHERE task_id = ?",
                (now, task_id),
            )

    def complete_step(
        self,
        task_id: str,
        step_name: str,
        *,
        output_data: Optional[dict[str, Any]] = None,
        metrics: Optional[dict[str, Any]] = None,
        source_versions: Optional[Sequence[dict[str, Any]]] = None,
        duration_ms: Optional[float] = None,
        accumulate_duration: bool = False,
    ) -> None:
        now = _utc_now()
        with self.catalog.atomic():
            self._ensure_step_row(task_id, step_name)
            row = self.catalog._conn.execute(
                "SELECT started_at, duration_ms FROM task_steps WHERE task_id = ? AND step_name = ?",
                (task_id, step_name),
            ).fetchone()
            existing_dur = float(row["duration_ms"]) if (row and row["duration_ms"] is not None) else None
            eff_dur: Optional[float] = None
            if duration_ms is not None:
                step_dur = max(0.0, round(float(duration_ms), 2))
                if accumulate_duration and existing_dur is not None:
                    eff_dur = round(existing_dur + step_dur, 2)
                else:
                    eff_dur = step_dur
            elif row and row["started_at"]:
                t0 = _parse_iso(row["started_at"])
                t1 = _parse_iso(now)
                if t0 is not None and t1 is not None:
                    eff_dur = max(0.0, round((t1 - t0) * 1000.0, 2))
                    if accumulate_duration and existing_dur is not None:
                        eff_dur = max(round(existing_dur, 2), eff_dur)
            self.catalog._conn.execute(
                """
                UPDATE task_steps
                SET status = 'completed',
                    started_at = COALESCE(started_at, ?),
                    finished_at = ?,
                    duration_ms = ?,
                    output_json = ?,
                    error_message = NULL,
                    metrics_json = ?
                WHERE task_id = ? AND step_name = ?
                """,
                (
                    now,
                    now,
                    eff_dur,
                    json.dumps(output_data or {}, ensure_ascii=False),
                    json.dumps(metrics or {}, ensure_ascii=False),
                    task_id,
                    step_name,
                ),
            )
            if source_versions:
                run_row = self.catalog._conn.execute(
                    "SELECT source_versions_json FROM task_runs WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                existing_sv = json.loads(run_row["source_versions_json"] or "[]") if run_row else []
                merged_sv = _merge_source_versions(existing_sv, source_versions)
                self.catalog._conn.execute(
                    "UPDATE task_runs SET source_versions_json = ?, updated_at = ? WHERE task_id = ?",
                    (json.dumps(merged_sv, ensure_ascii=False), now, task_id),
                )
            else:
                self.catalog._conn.execute(
                    "UPDATE task_runs SET updated_at = ? WHERE task_id = ?",
                    (now, task_id),
                )

    def skip_step(self, task_id: str, step_name: str, *, reason: str = "") -> None:
        now = _utc_now()
        with self.catalog.atomic():
            self._ensure_step_row(task_id, step_name)
            self.catalog._conn.execute(
                """
                UPDATE task_steps
                SET status = 'skipped',
                    finished_at = ?,
                    duration_ms = COALESCE(duration_ms, 0.0),
                    error_message = ?
                WHERE task_id = ? AND step_name = ? AND status = 'pending'
                """,
                (now, reason or None, task_id, step_name),
            )

    def fail_step(
        self,
        task_id: str,
        step_name: str,
        error_message: str,
        *,
        output_data: Optional[dict[str, Any]] = None,
        metrics: Optional[dict[str, Any]] = None,
        cancelled: bool = False,
        duration_ms: Optional[float] = None,
        accumulate_duration: bool = False,
    ) -> None:
        now = _utc_now()
        step_status = "cancelled" if cancelled else "failed"
        with self.catalog.atomic():
            self._ensure_step_row(task_id, step_name)
            row = self.catalog._conn.execute(
                "SELECT started_at, duration_ms FROM task_steps WHERE task_id = ? AND step_name = ?",
                (task_id, step_name),
            ).fetchone()
            existing_dur = float(row["duration_ms"]) if (row and row["duration_ms"] is not None) else None
            eff_dur: Optional[float] = None
            if duration_ms is not None:
                step_dur = max(0.0, round(float(duration_ms), 2))
                if accumulate_duration and existing_dur is not None:
                    eff_dur = round(existing_dur + step_dur, 2)
                else:
                    eff_dur = step_dur
            elif row and row["started_at"]:
                t0 = _parse_iso(row["started_at"])
                t1 = _parse_iso(now)
                if t0 is not None and t1 is not None:
                    eff_dur = max(0.0, round((t1 - t0) * 1000.0, 2))
                    if accumulate_duration and existing_dur is not None:
                        eff_dur = max(round(existing_dur, 2), eff_dur)
            self.catalog._conn.execute(
                """
                UPDATE task_steps
                SET status = ?,
                    started_at = COALESCE(started_at, ?),
                    finished_at = ?,
                    duration_ms = ?,
                    output_json = ?,
                    error_message = ?,
                    metrics_json = ?
                WHERE task_id = ? AND step_name = ?
                """,
                (
                    step_status,
                    now,
                    now,
                    eff_dur,
                    json.dumps(output_data or {}, ensure_ascii=False),
                    error_message,
                    json.dumps(metrics or {}, ensure_ascii=False),
                    task_id,
                    step_name,
                ),
            )
            self.catalog._conn.execute(
                "UPDATE task_runs SET updated_at = ? WHERE task_id = ?",
                (now, task_id),
            )

    def finish_task(
        self,
        task_id: str,
        status: str,
        *,
        error_message: Optional[str] = None,
        payload: Optional[dict[str, Any]] = None,
        source_versions: Optional[Sequence[dict[str, Any]]] = None,
        metrics: Optional[dict[str, Any]] = None,
        model_name: Optional[str] = None,
        model_digest: Optional[str] = None,
    ) -> None:
        now = _utc_now()
        clean_status = status if status in TASK_STATUSES else "partial"
        with self.catalog.atomic():
            row = self.catalog._conn.execute(
                "SELECT source_versions_json, payload_json, metrics_json, model_name, model_digest FROM task_runs WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                return
            existing_sv = json.loads(row["source_versions_json"] or "[]")
            merged_sv = _merge_source_versions(existing_sv, source_versions)
            existing_payload = json.loads(row["payload_json"] or "{}")
            if payload:
                existing_payload.update(payload)
            existing_metrics = json.loads(row["metrics_json"] or "{}")
            if metrics:
                existing_metrics.update(metrics)
            self.catalog._conn.execute(
                """
                UPDATE task_runs
                SET status = ?,
                    model_name = COALESCE(?, model_name),
                    model_digest = COALESCE(?, model_digest),
                    source_versions_json = ?,
                    error_message = ?,
                    payload_json = ?,
                    metrics_json = ?,
                    updated_at = ?,
                    finished_at = ?
                WHERE task_id = ?
                """,
                (
                    clean_status,
                    model_name,
                    model_digest,
                    json.dumps(merged_sv, ensure_ascii=False),
                    error_message,
                    json.dumps(existing_payload, ensure_ascii=False),
                    json.dumps(existing_metrics, ensure_ascii=False),
                    now,
                    now,
                    task_id,
                ),
            )

    def prepare_resume(self, task_id: str) -> dict[str, Any]:
        """Tamamlanan alt adımları koruyarak yarım/başarısız/iptal edilmiş görevi yeniden başlatır."""
        now = _utc_now()
        with self.catalog.atomic():
            row = self.catalog._conn.execute(
                "SELECT * FROM task_runs WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise LookupError(f"Görev bulunamadı: {task_id}")
            steps_rows = self.catalog._conn.execute(
                "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_order ASC, id ASC",
                (task_id,),
            ).fetchall()

            completed_steps: dict[str, dict[str, Any]] = {}
            pending_steps: list[str] = []
            for s in steps_rows:
                sname = str(s["step_name"])
                if s["status"] == "completed":
                    completed_steps[sname] = json.loads(s["output_json"] or "{}")
                else:
                    pending_steps.append(sname)
                    self.catalog._conn.execute(
                        """
                        UPDATE task_steps
                        SET status = 'pending', finished_at = NULL, error_message = NULL
                        WHERE id = ?
                        """,
                        (s["id"],),
                    )

            new_attempt = int(row["attempt_count"] or 1) + 1
            self.catalog._conn.execute(
                """
                UPDATE task_runs
                SET status = 'running',
                    attempt_count = ?,
                    cancel_requested = 0,
                    error_message = NULL,
                    updated_at = ?,
                    finished_at = NULL
                WHERE task_id = ?
                """,
                (new_attempt, now, task_id),
            )

        self.clear_cancel_event(task_id)
        return {
            "task_id": task_id,
            "task_type": row["task_type"],
            "query": row["query"],
            "attempt_count": new_attempt,
            "completed_steps": completed_steps,
            "pending_steps": pending_steps,
            "next_step": pending_steps[0] if pending_steps else None,
            "source_versions": json.loads(row["source_versions_json"] or "[]"),
            "payload": json.loads(row["payload_json"] or "{}"),
        }

    def request_cancel(self, task_id: str, reason: str = "Kullanıcı isteğiyle iptal edildi.") -> Optional[dict[str, Any]]:
        """Çalışan görev için iptal sinyali gönderir; model akışını ve Python alt sürecini durdurur."""
        ev = self.get_cancel_event(task_id)
        self.mark_cancel_reason(ev, "user_cancelled")
        ev.set()
        now = _utc_now()
        with self.catalog.atomic():
            row = self.catalog._conn.execute(
                "SELECT status, session_id FROM task_runs WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                return None
            sid = str(row["session_id"] or "").strip()
            if sid:
                with self._GLOBAL_LOCK:
                    for sev in list(self._SESSION_CANCEL_EVENTS.get(sid) or ()):
                        self._CANCEL_REASONS[sev] = "user_cancelled"
            self.catalog._conn.execute(
                """
                UPDATE task_runs
                SET cancel_requested = 1,
                    status = CASE WHEN status IN ('pending', 'running') THEN 'cancelled' ELSE status END,
                    error_message = CASE WHEN status IN ('pending', 'running') THEN ? ELSE error_message END,
                    updated_at = ?,
                    finished_at = CASE WHEN status IN ('pending', 'running') THEN ? ELSE finished_at END
                WHERE task_id = ?
                """,
                (reason, now, now, task_id),
            )
            self.catalog._conn.execute(
                """
                UPDATE task_steps
                SET status = 'cancelled',
                    finished_at = ?,
                    error_message = ?
                WHERE task_id = ? AND status = 'running'
                """,
                (now, reason, task_id),
            )
        return self.get_task(task_id)

    def request_cancel_session(
        self,
        session_id: Optional[str],
        reason: str = "Kullanıcı isteğiyle iptal edildi.",
    ) -> dict[str, Any]:
        """Oturuma bağlı tüm etkin akış olaylarını ve çalışan görev kayıtlarını anında iptal eder."""
        sid = (session_id or "").strip()
        if not sid:
            return {"session_id": "", "cancelled_events": 0, "cancelled_task_ids": []}
        ev_cnt = self.cancel_session_events(sid)
        cancelled_ids: list[str] = []
        now = _utc_now()
        with self.catalog.atomic():
            rows = self.catalog._conn.execute(
                "SELECT task_id FROM task_runs WHERE session_id = ? AND status IN ('pending', 'running')",
                (sid,),
            ).fetchall()
            for row in rows:
                tid = str(row["task_id"] or "")
                if tid:
                    cancelled_ids.append(tid)
                    tev = self.get_cancel_event(tid)
                    self.mark_cancel_reason(tev, "user_cancelled")
                    tev.set()
            if cancelled_ids:
                self.catalog._conn.execute(
                    """
                    UPDATE task_runs
                    SET cancel_requested = 1,
                        status = 'cancelled',
                        error_message = ?,
                        updated_at = ?,
                        finished_at = ?
                    WHERE session_id = ? AND status IN ('pending', 'running')
                    """,
                    (reason, now, now, sid),
                )
                placeholders = ",".join("?" for _ in cancelled_ids)
                self.catalog._conn.execute(
                    f"""
                    UPDATE task_steps
                    SET status = 'cancelled',
                        finished_at = ?,
                        error_message = ?
                    WHERE task_id IN ({placeholders}) AND status = 'running'
                    """,
                    (now, reason, *cancelled_ids),
                )
        return {
            "session_id": sid,
            "cancelled_events": ev_cnt,
            "cancelled_task_ids": cancelled_ids,
        }

    def is_task_cancel_requested(self, task_id: Optional[str]) -> bool:
        if not task_id:
            return False
        row = self.catalog._conn.execute(
            "SELECT cancel_requested FROM task_runs WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return bool(row is not None and int(row["cancel_requested"] or 0) == 1)

    def is_cancelled(self, task_id: Optional[str]) -> bool:
        if not task_id:
            return False
        if self.get_cancel_event(task_id).is_set():
            return True
        row = self.catalog._conn.execute(
            "SELECT cancel_requested, status FROM task_runs WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return False
        if int(row["cancel_requested"] or 0) == 1 or row["status"] == "cancelled":
            self.get_cancel_event(task_id).set()
            return True
        return False

    def estimate_progress(
        self,
        task_id: Optional[str] = None,
        *,
        task_type: Optional[str] = None,
    ) -> dict[str, Any]:
        """Ölçülen adım süreleri ve geçmiş hızdan ilerleme tahmini üretir; ölçüm yoksa belirtir."""
        if task_id is None:
            return {
                "progress_percent": 0.0,
                "eta_seconds": None,
                "eta_measured": False,
                "eta_note": "Ölçülmüş hız/süre verisi yok; kalan süre hesaplanamadı.",
            }

        row = self.catalog._conn.execute(
            "SELECT task_type, status, metrics_json, started_at, finished_at, updated_at FROM task_runs WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return {
                "progress_percent": 0.0,
                "eta_seconds": None,
                "eta_measured": False,
                "eta_note": "Görev bulunamadı; ölçüm yok.",
            }

        steps = self.catalog._conn.execute(
            "SELECT step_name, status, duration_ms FROM task_steps WHERE task_id = ? ORDER BY step_order ASC",
            (task_id,),
        ).fetchall()
        active_steps = [s for s in steps if s["status"] != "skipped"]
        done_steps = [s for s in active_steps if s["status"] == "completed"]
        total_n = len(active_steps)
        done_n = len(done_steps)
        progress_pct = round((done_n / total_n) * 100.0, 1) if total_n > 0 else 0.0

        try:
            run_metrics = json.loads(row["metrics_json"] or "{}") if row["metrics_json"] else {}
        except (TypeError, ValueError):
            run_metrics = {}
        measured_run_ms: Optional[float] = None
        if isinstance(run_metrics, dict) and run_metrics.get("elapsed_ms") is not None:
            try:
                val = float(run_metrics["elapsed_ms"])
                if val > 0.0:
                    measured_run_ms = round(val, 2)
            except (TypeError, ValueError):
                measured_run_ms = None

        if measured_run_ms is not None:
            elapsed_ms = measured_run_ms
        else:
            step_sum_ms = round(sum(float(s["duration_ms"] or 0.0) for s in steps if s["duration_ms"] is not None), 2)
            wall_ms = 0.0
            t_start = _parse_iso(row["started_at"])
            t_end = _parse_iso(row["finished_at"])
            if t_end is None and row["status"] in {"pending", "running"}:
                t_end = _parse_iso(_utc_now())
            elif t_end is None:
                t_end = _parse_iso(row["updated_at"])
            if t_start is not None and t_end is not None:
                wall_ms = max(0.0, round((t_end - t_start) * 1000.0, 2))
            elapsed_ms = round(max(step_sum_ms, wall_ms), 2)

        if row["status"] in {"completed", "failed", "cancelled"} and done_n == total_n:
            return {
                "progress_percent": progress_pct,
                "completed_steps": done_n,
                "total_steps": total_n,
                "elapsed_ms": elapsed_ms,
                "eta_seconds": 0.0 if row["status"] == "completed" else None,
                "eta_measured": row["status"] == "completed",
                "eta_note": "Görev tamamlandı." if row["status"] == "completed" else f"Görev {row['status']} durumunda sonlandı.",
            }

        remaining_names = [s["step_name"] for s in active_steps if s["status"] in {"pending", "running"}]
        if not remaining_names:
            return {
                "progress_percent": progress_pct,
                "completed_steps": done_n,
                "total_steps": total_n,
                "elapsed_ms": elapsed_ms,
                "eta_seconds": 0.0,
                "eta_measured": True,
                "eta_note": "Tüm etkin adımlar tamamlandı.",
            }

        # Ölçülmüş geçmiş adım süreleri (aynı görev türü veya mevcut görev adımları)
        eff_type = task_type or row["task_type"]
        hist_rows = self.catalog._conn.execute(
            """
            SELECT ts.step_name, AVG(ts.duration_ms) AS avg_ms, COUNT(*) AS cnt
            FROM task_steps ts
            JOIN task_runs tr ON tr.task_id = ts.task_id
            WHERE tr.task_type = ? AND ts.status = 'completed' AND ts.duration_ms IS NOT NULL
            GROUP BY ts.step_name
            """,
            (eff_type,),
        ).fetchall()
        step_avg_ms = {r["step_name"]: float(r["avg_ms"]) for r in hist_rows if int(r["cnt"] or 0) > 0}
        measured_remaining = [step_avg_ms[name] for name in remaining_names if name in step_avg_ms]

        if len(measured_remaining) == len(remaining_names) and measured_remaining:
            eta_sec = round(sum(measured_remaining) / 1000.0, 2)
            return {
                "progress_percent": progress_pct,
                "completed_steps": done_n,
                "total_steps": total_n,
                "elapsed_ms": elapsed_ms,
                "eta_seconds": eta_sec,
                "eta_measured": True,
                "eta_note": "Ölçülen adım sürelerine göre tahmin edildi.",
            }

        # Eğer tamamlanan adımlardan ortalama hız ölçüldüyse ondan kestir
        completed_with_dur = [float(s["duration_ms"]) for s in done_steps if s["duration_ms"] is not None]
        if completed_with_dur:
            mean_step_ms = sum(completed_with_dur) / len(completed_with_dur)
            eta_sec = round((mean_step_ms * len(remaining_names)) / 1000.0, 2)
            return {
                "progress_percent": progress_pct,
                "completed_steps": done_n,
                "total_steps": total_n,
                "elapsed_ms": elapsed_ms,
                "eta_seconds": eta_sec,
                "eta_measured": True,
                "eta_note": "Bu görevin tamamlanan adımlarının ölçülen ortalama süresine göre tahmin edildi.",
            }

        return {
            "progress_percent": progress_pct,
            "completed_steps": done_n,
            "total_steps": total_n,
            "elapsed_ms": elapsed_ms,
            "eta_seconds": None,
            "eta_measured": False,
            "eta_note": "Henüz ölçülmüş adım süresi yok; tahmini kalan süre hesaplanamadı.",
        }

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        row = self.catalog._conn.execute(
            "SELECT * FROM task_runs WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        steps_rows = self.catalog._conn.execute(
            "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_order ASC, id ASC",
            (task_id,),
        ).fetchall()
        steps = [
            {
                "step_name": s["step_name"],
                "step_order": s["step_order"],
                "status": s["status"],
                "started_at": s["started_at"],
                "finished_at": s["finished_at"],
                "duration_ms": s["duration_ms"],
                "input": json.loads(s["input_json"] or "{}"),
                "output": json.loads(s["output_json"] or "{}"),
                "error_message": s["error_message"],
                "metrics": json.loads(s["metrics_json"] or "{}"),
            }
            for s in steps_rows
        ]
        return {
            "task_id": row["task_id"],
            "task_type": row["task_type"],
            "session_id": row["session_id"],
            "query": row["query"],
            "status": row["status"],
            "model_name": row["model_name"],
            "model_digest": row["model_digest"],
            "source_versions": json.loads(row["source_versions_json"] or "[]"),
            "error_message": row["error_message"],
            "payload": json.loads(row["payload_json"] or "{}"),
            "metrics": json.loads(row["metrics_json"] or "{}"),
            "attempt_count": int(row["attempt_count"] or 1),
            "cancel_requested": bool(row["cancel_requested"]),
            "started_at": row["started_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
            "steps": steps,
            "progress": self.estimate_progress(task_id),
        }

    def list_tasks(
        self,
        *,
        limit: int = 50,
        status: Optional[str] = None,
        task_type: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if task_type:
            clauses.append("task_type = ?")
            params.append(task_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(200, int(limit))))
        rows = self.catalog._conn.execute(
            f"SELECT task_id FROM task_runs {where} ORDER BY updated_at DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            t = self.get_task(r["task_id"])
            if t is not None:
                out.append(t)
        return out
