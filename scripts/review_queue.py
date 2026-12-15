"""Build a durable, ordered inbox from retained records, including deleted chats."""
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3

from services.review_archive import blob


def rows(conn, query, params=()):
    return [dict(row) for row in conn.execute(query, params)]


def inbox(database, before, seen):
    """Reopen a session when a message, incident or reviewed report is added."""
    with closing(sqlite3.connect(database, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        grouped = defaultdict(list)
        for table, stamp in (("chat_messages", "created_at"), ("chat_incidents", "created_at"),
                             ("chat_attachments", "created_at"), ("answer_issue_reports", "coalesce(reviewed_at,created_at)"),
                             ("manual", "created_at")):
            query = f"SELECT *,{stamp} AS stamp FROM review_{table} WHERE julianday({stamp})<julianday(?)"
            for record in rows(db, query, (before.isoformat(),)):
                key = f"{table}:{record['id']}:{record['stamp']}"
                if key in seen:
                    continue
                if table == "manual":
                    sid = f"manual:{record['id']}"
                elif table == "answer_issue_reports":
                    row = db.execute("SELECT session_id FROM review_chat_messages WHERE id=?", (record["message_id"],)).fetchone()
                    sid = row[0] if row else key
                else:
                    sid = record.get("session_id") or key
                grouped[sid].append((key, record["stamp"], table, record["id"]))
        # Include stalled/failed jobs even if the stream ended before creating a chat incident.
        for row in rows(db, "SELECT task_id, session_id, updated_at, status FROM task_runs WHERE "
                        "session_id IS NOT NULL AND status IN ('failed','partial','running') AND "
                        "julianday(updated_at)<julianday(?) - CASE WHEN status='running' THEN 1.0/24 ELSE 0 END",
                        (before.isoformat(),)):
            key = f"task:{row['task_id']}:{row['updated_at']}"
            if key not in seen:
                grouped[row["session_id"]].append((key, row["updated_at"], "task_runs", row["task_id"]))
        return sorted(({"sid": sid, "events": events} for sid, events in grouped.items()),
                      key=lambda x: (not x["sid"].startswith("manual:"), min(e[1] for e in x["events"])))


def evidence(database, item, directory):
    directory.mkdir(parents=True, exist_ok=True)
    sid = item["sid"]
    report = {"events": item["events"]}
    with closing(sqlite3.connect(database, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        if sid.startswith("manual:"):
            issue = rows(db, "SELECT description,expected,message_id FROM review_manual WHERE id=?",
                         (int(sid.split(":")[1]),))[0]
            report["manual"] = issue
            linked = db.execute("SELECT session_id FROM review_chat_messages WHERE id=?", (issue["message_id"],)).fetchone()
            sid = linked[0] if linked else None
        report["messages"] = rows(db, "SELECT * FROM review_chat_messages WHERE session_id=? ORDER BY id", (sid,))
        report["feedback"] = rows(db, "SELECT * FROM review_answer_issue_reports WHERE message_id IN "
                                  "(SELECT id FROM review_chat_messages WHERE session_id=?)", (sid,))
        report["incidents"] = rows(db, "SELECT * FROM review_chat_incidents WHERE session_id=?", (sid,))
        if not report["incidents"]:
            for _, _, table, ident in item["events"]:
                if table == "chat_incidents":
                    report["incidents"] += rows(db, "SELECT * FROM review_chat_incidents WHERE id=?", (ident,))
        report["tasks"] = rows(db, "SELECT task_id,task_type,query,status,model_name,error_message,started_at,updated_at,finished_at "
                               "FROM task_runs WHERE session_id=?", (sid,))
        report["steps"] = rows(db, "SELECT task_id,step_name,step_order,status,duration_ms,input_json,output_json,error_message "
                               "FROM task_steps WHERE task_id IN (SELECT task_id FROM task_runs WHERE session_id=?) "
                               "ORDER BY task_id,step_order", (sid,))
        files = rows(db, """SELECT * FROM review_files WHERE
            (kind IN ('source','output') AND item IN (SELECT CAST(id AS TEXT) FROM review_chat_messages WHERE session_id=?))
            OR (kind='attachment' AND item IN (SELECT id FROM review_chat_attachments WHERE session_id=?))""", (sid, sid))
        report["files"] = []
        names = {}
        for obj in files:
            digest = obj["digest"]
            path = Path(obj["original"])
            record = {"name": path.name, "kind": obj["kind"], "item": obj["item"], "state": obj["state"]}
            if digest and blob(database, digest).is_file():
                if digest not in names:
                    name = f"file-{len(names)+1:04d}" + path.suffix[:12]
                    shutil.copyfile(blob(database, digest), directory / name)
                    names[digest] = name
                record["copy"] = names[digest]
            report["files"].append(record)
        for rec in report["messages"] + report["steps"]:
            for key in list(rec):
                if key.endswith("_json"):
                    try:
                        rec[key[:-5]] = json.loads(rec.pop(key))
                    except (ValueError, TypeError):
                        rec[key[:-5]] = None
    (directory / "evidence.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report
