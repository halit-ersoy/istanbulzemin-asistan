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
        task_id = payload.get("task_id") or coverage.get("task_id")
        self.record(session_id, kind, task_id=task_id, message_id=message_id)

    def record(self, session_id, kind, *, task_id=None, message_id=None, stream_key=None):
        if not session_id:
            return
        if kind == "user_cancelled":
            return
        if kind == "client_disconnected":
            kind = "stream_interrupted"
        key = f"task:{task_id}" if task_id else f"message:{message_id}" if message_id else f"stream:{stream_key}"
        try:
            with self.catalog.atomic("chat_incident_record"):
                self.catalog._conn.execute(
                    """
                    INSERT INTO chat_incidents (incident_key, session_id, message_id, task_id, kind)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(incident_key) DO UPDATE SET message_id=excluded.message_id, kind=excluded.kind
                    WHERE excluded.message_id IS NOT NULL AND chat_incidents.message_id IS NULL
                    """,
                    (key, session_id, message_id, task_id, kind),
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
        rows = self.catalog._conn.execute(
            """SELECT i.id, i.session_id, i.message_id, i.task_id, i.kind, i.created_at, i.reviewed_at
               FROM chat_incidents AS i""" + where + " ORDER BY i.id DESC LIMIT 31",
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
