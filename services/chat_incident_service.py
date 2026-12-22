"""Automatic chat diagnostics without persisting prompts or exception text."""

import logging


logger = logging.getLogger(__name__)


class ChatIncidentService:
    def __init__(self, catalog):
        self.catalog = catalog

    def record_outcome(self, session_id, message_id, payload):
        status = payload.get("status")
        if status in {"cancelled", "needs_clarification"}:
            return
        coverage = payload.get("coverage") or {}
        activities = coverage.get("activity_log") or []
        tool_failed = any(isinstance(item, dict) and item.get("status") == "error" and item.get("tool") for item in activities)
        if coverage.get("validation_rejected") or coverage.get("numeric_verified") is False or coverage.get("semantic_verified") is False:
            kind = "validation_failed"
        elif status == "failed":
            kind = "answer_failed"
        elif status == "partial":
            kind = "answer_partial"
        elif tool_failed:
            kind = "tool_failed"
        else:
            return
        raw_tid = payload.get("task_id")
        task_id = (str(raw_tid).strip() if raw_tid is not None else "") or coverage.get("task_id")
        self.record(session_id, kind, task_id=task_id, message_id=message_id)

    def record(self, session_id, kind, *, task_id=None, message_id=None, stream_key=None):
        clean_sid = (session_id or "").strip() if isinstance(session_id, str) else str(session_id or "").strip()
        if not clean_sid:
            return
        if kind == "user_cancelled":
            return
        if kind == "client_disconnected":
            kind = "stream_interrupted"
        clean_task_id = (
            (task_id.strip() or None)
            if isinstance(task_id, str)
            else (str(task_id).strip() or None) if task_id is not None else None
        )
        clean_stream_key = (
            (stream_key.strip() or None)
            if isinstance(stream_key, str)
            else (str(stream_key).strip() or None) if stream_key is not None else None
        )
        key = (
            f"task:{clean_task_id}"
            if clean_task_id
            else f"message:{message_id}"
            if message_id is not None
            else f"stream:{clean_stream_key}"
        )
        try:
            with self.catalog.atomic("chat_incident_record"):
                self.catalog._conn.execute(
                    """
                    INSERT INTO chat_incidents (incident_key, session_id, message_id, task_id, kind)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(incident_key) DO UPDATE SET
                        session_id = COALESCE(NULLIF(trim(chat_incidents.session_id), ''), excluded.session_id),
                        message_id = COALESCE(chat_incidents.message_id, excluded.message_id),
                        task_id = COALESCE(NULLIF(trim(chat_incidents.task_id), ''), excluded.task_id),
                        kind = CASE
                            WHEN (chat_incidents.message_id IS NULL AND excluded.message_id IS NOT NULL)
                              OR (NULLIF(trim(chat_incidents.task_id), '') IS NULL AND excluded.task_id IS NOT NULL)
                            THEN excluded.kind
                            ELSE COALESCE(NULLIF(trim(chat_incidents.kind), ''), excluded.kind)
                        END
                    """,
                    (key, clean_sid, message_id, clean_task_id, kind),
                )
        except Exception:
            logger.warning("Could not persist chat incident (%s)", kind, exc_info=True)

    def list_incidents(self, state, *, before=None):
        clauses = []
        params = []
        if state == "open":
            clauses.append("i.reviewed_at IS NULL")
        elif state == "reviewed":
            clauses.append("i.reviewed_at IS NOT NULL")
        if before is not None:
            clauses.append("i.id < ?")
            params.append(before)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        tables = {
            row[0]
            for row in self.catalog._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('task_runs', 'review_chat_messages')"
            ).fetchall()
        }
        joins = []
        sid_parts = ["NULLIF(trim(i.session_id), '')"]
        if "task_runs" in tables:
            joins.append("LEFT JOIN task_runs AS tr ON tr.task_id = i.task_id")
            sid_parts.append("NULLIF(trim(tr.session_id), '')")
        if "review_chat_messages" in tables:
            joins.append("LEFT JOIN review_chat_messages AS rcm ON rcm.id = i.message_id")
            sid_parts.append("NULLIF(trim(rcm.session_id), '')")
        sid_expr = f"COALESCE({', '.join(sid_parts)}) AS session_id"
        join_sql = (" " + " ".join(joins)) if joins else ""
        rows = self.catalog._conn.execute(
            f"""SELECT i.id, {sid_expr}, i.message_id, i.task_id, i.kind, i.created_at, i.reviewed_at
               FROM chat_incidents AS i{join_sql}""" + where + " ORDER BY i.id DESC LIMIT 31",
            params,
        ).fetchall()
        items = [dict(row) for row in rows[:30]]
        return {"items": items, "next_before": items[-1]["id"] if len(rows) > 30 else None}

    def review(self, incident_id):
        with self.catalog.atomic("chat_incident_review"):
            result = self.catalog._conn.execute(
                "UPDATE chat_incidents SET reviewed_at=COALESCE(reviewed_at, STRFTIME('%Y-%m-%dT%H:%M:%fZ','now')) WHERE id=?",
                (incident_id,),
            )
            return result.rowcount > 0
