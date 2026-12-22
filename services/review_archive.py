"""Independent review records. No cascading references back to chat tables."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile

from pydantic import BaseModel, ConfigDict, Field

LOG = logging.getLogger(__name__)
COPIER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-source")


class ManualIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    description: str = Field(min_length=3, max_length=6000)
    expected: str = Field(default="", max_length=4000)
    message_id: int | None = Field(default=None, gt=0)


TABLES = {
    "chat_messages": "id session_id role content mode provider_used citations_json notes_json executed_scripts_json "
                     "file_exports_json status coverage_json calculations_json warnings_json attachments_json created_at",
    "answer_issue_reports": "id message_id user_message_id category note status created_at reviewed_at "
                            "evaluation_question expected_doc_id expected_answer",
    "chat_attachments": "id session_id file_name stored_path sha256 created_at",
    "chat_incidents": "id session_id message_id task_id kind created_at",
}


def _table_exists(conn, table_name):
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        is not None
    )


def _backfill_review_chat_incidents(conn):
    """Recover missing session_id values on review_chat_incidents idempotently."""
    if _table_exists(conn, "chat_incidents"):
        conn.execute(
            """
            UPDATE review_chat_incidents
            SET session_id = (
                SELECT ci.session_id
                FROM chat_incidents ci
                WHERE ci.id = review_chat_incidents.id
                  AND ci.session_id IS NOT NULL
                  AND trim(ci.session_id) <> ''
                LIMIT 1
            )
            WHERE (session_id IS NULL OR trim(session_id) = '')
              AND EXISTS (
                  SELECT 1 FROM chat_incidents ci
                  WHERE ci.id = review_chat_incidents.id
                    AND ci.session_id IS NOT NULL
                    AND trim(ci.session_id) <> ''
              )
            """
        )
    if _table_exists(conn, "task_runs"):
        conn.execute(
            """
            UPDATE review_chat_incidents
            SET session_id = (
                SELECT tr.session_id
                FROM task_runs tr
                WHERE tr.task_id = review_chat_incidents.task_id
                  AND tr.session_id IS NOT NULL
                  AND trim(tr.session_id) <> ''
                LIMIT 1
            )
            WHERE (session_id IS NULL OR trim(session_id) = '')
              AND task_id IS NOT NULL
              AND trim(task_id) <> ''
              AND EXISTS (
                  SELECT 1 FROM task_runs tr
                  WHERE tr.task_id = review_chat_incidents.task_id
                    AND tr.session_id IS NOT NULL
                    AND trim(tr.session_id) <> ''
              )
            """
        )
    if _table_exists(conn, "review_chat_messages"):
        conn.execute(
            """
            UPDATE review_chat_incidents
            SET session_id = (
                SELECT rcm.session_id
                FROM review_chat_messages rcm
                WHERE rcm.id = review_chat_incidents.message_id
                  AND rcm.session_id IS NOT NULL
                  AND trim(rcm.session_id) <> ''
                LIMIT 1
            )
            WHERE (session_id IS NULL OR trim(session_id) = '')
              AND message_id IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM review_chat_messages rcm
                  WHERE rcm.id = review_chat_incidents.message_id
                    AND rcm.session_id IS NOT NULL
                    AND trim(rcm.session_id) <> ''
              )
            """
        )
    if _table_exists(conn, "chat_messages"):
        conn.execute(
            """
            UPDATE review_chat_incidents
            SET session_id = (
                SELECT cm.session_id
                FROM chat_messages cm
                WHERE cm.id = review_chat_incidents.message_id
                  AND cm.session_id IS NOT NULL
                  AND trim(cm.session_id) <> ''
                LIMIT 1
            )
            WHERE (session_id IS NULL OR trim(session_id) = '')
              AND message_id IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM chat_messages cm
                  WHERE cm.id = review_chat_incidents.message_id
                    AND cm.session_id IS NOT NULL
                    AND trim(cm.session_id) <> ''
              )
            """
        )


def install(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS review_manual(
        id INTEGER PRIMARY KEY, description TEXT NOT NULL, expected TEXT NOT NULL, message_id INTEGER,
        created_at TEXT NOT NULL, author TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS review_files(
        kind TEXT, item TEXT, original TEXT, digest TEXT, state TEXT, PRIMARY KEY(kind,item,original))""")
    for table, fields in TABLES.items():
        name = "review_" + table
        columns = fields.split()
        conn.execute(f"CREATE TABLE IF NOT EXISTS {name}(id PRIMARY KEY,{','.join(columns[1:])})")
        conn.execute(f"CREATE INDEX IF NOT EXISTS {name}_date ON {name}(created_at)")
        # Install once, including records that existed before this version.
        marker = f"review_insert_{table}"
        marker_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?",
            (marker,),
        ).fetchone()
        if marker_row is not None:
            marker_sql = str(marker_row[0] or "")
            if table != "chat_incidents" or "COALESCE(" in marker_sql:
                continue
            for action in ("insert", "update"):
                conn.execute(f"DROP TRIGGER IF EXISTS review_{action}_{table}")
        conn.execute(f"INSERT OR IGNORE INTO {name} SELECT {','.join(columns)} FROM {table}")
        for action in ("insert", "update"):
            if table == "chat_incidents":
                condition = " WHEN NEW.session_id IS NOT NULL AND trim(NEW.session_id) <> ''"
                values = ",".join("NEW." + k for k in columns)
                protected = {"session_id", "task_id"}
                update_parts = []
                for k in columns[1:]:
                    if k in protected:
                        update_parts.append(
                            f"{k}=COALESCE(NULLIF(trim(excluded.{k}), ''), {name}.{k})"
                        )
                    elif k == "message_id":
                        update_parts.append(f"{k}=COALESCE(excluded.{k}, {name}.{k})")
                    else:
                        update_parts.append(f"{k}=excluded.{k}")
                update = ",".join(update_parts)
            else:
                condition = " WHEN NEW.session_id IS NOT NULL" if table == "chat_attachments" else ""
                values = ",".join("NEW." + k for k in columns)
                update = ",".join(f"{k}=excluded.{k}" for k in columns[1:])
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS review_{action}_{table}
                AFTER {action} ON {table}{condition} BEGIN
                INSERT INTO {name} VALUES ({values}) ON CONFLICT(id) DO UPDATE SET {update};
                END""")
    _backfill_review_chat_incidents(conn)


def manual(database, issue=None, actor=None):
    with closing(sqlite3.connect(database, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        if issue:
            if issue.message_id and not db.execute(
                "SELECT 1 FROM review_chat_messages WHERE id=?", (issue.message_id,)
            ).fetchone():
                raise LookupError("Mesaj bulunamadı.")
            db.execute("INSERT INTO review_manual(description,expected,message_id,created_at,author) VALUES(?,?,?,?,?)",
                       (issue.description, issue.expected, issue.message_id, datetime.now(timezone.utc).isoformat(), str(actor)))
        return [dict(row) for row in db.execute("SELECT * FROM review_manual ORDER BY id DESC LIMIT 50")]


def blob(database, digest):
    return Path(database).resolve().parent / "nightly" / "files" / digest[:2] / digest


def retain(database, db, kind, item, original, root=None, expected=None):
    if not original:
        return
    key = (kind, str(item), str(original))
    existing = db.execute("SELECT digest FROM review_files WHERE kind=? AND item=? AND original=?", key).fetchone()
    if existing and existing[0] and blob(database, existing[0]).is_file():
        return
    digest, state = None, "missing"
    try:
        path = Path(original).resolve(strict=True)
        if root and not path.is_relative_to(root.resolve()):
            raise ValueError("outside storage")
        if not path.is_file() or path.name.startswith(".") or path.suffix.lower() in {".key", ".pem", ".mailkey", ".db"}:
            raise ValueError("not a document")
        directory = blob(database, "tmp").parent
        directory.mkdir(exist_ok=True, parents=True)
        checksum = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
            tmp = Path(f.name)
            try:
                with path.open("rb") as source:
                    while chunk := source.read(1024 * 1024):
                        checksum.update(chunk)
                        f.write(chunk)
            except BaseException:
                f.close()
                tmp.unlink(missing_ok=True)
                raise
        digest = checksum.hexdigest()
        target = blob(database, digest)
        target.parent.mkdir(exist_ok=True)
        if target.exists():
            tmp.unlink()
        else:
            os.replace(tmp, target)
        state = "changed" if expected and len(expected) == 64 and expected.lower() != digest else "saved"
    except (OSError, ValueError, RuntimeError) as exc:
        state = type(exc).__name__
        digest = None
    with db:
        db.execute("INSERT OR REPLACE INTO review_files VALUES(?,?,?,?,?)", (*key, digest, state))


def capture(database, message_id=None, *, sources=True):
    if not database or str(database) == ":memory:":
        return
    base = Path(database).resolve().parent
    with closing(sqlite3.connect(database, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        messages = db.execute("SELECT id,session_id,file_exports_json,citations_json FROM review_chat_messages "
                              "WHERE (? IS NULL OR id=?) AND (file_exports_json!='[]' OR citations_json!='[]')",
                              (message_id, message_id)).fetchall()
        for row in messages:
            for obj in json.loads(row["file_exports_json"] or "[]"):
                if not isinstance(obj, dict):
                    continue
                file = obj.get("file_path") or (base / "exports" / str(obj.get("export_id") or ""))
                retain(database, db, "output", row["id"], file, base / "exports", obj.get("sha256"))
            if not sources:
                continue
            for ref in json.loads(row["citations_json"] or "[]"):
                if not isinstance(ref, dict) or not isinstance(ref.get("doc_id"), int):
                    continue
                doc = db.execute("SELECT file_path,sha256 FROM documents WHERE id=?", (ref["doc_id"],)).fetchone()
                if doc:
                    retain(database, db, "source", row["id"], doc[0], expected=ref.get("sha256") or doc[1])
        for row in db.execute("SELECT * FROM review_chat_attachments WHERE ? IS NULL OR session_id IN "
                              "(SELECT session_id FROM review_chat_messages WHERE id=?)",
                              (message_id, message_id)).fetchall():
            retain(database, db, "attachment", row["id"], row["stored_path"], base / "chat_uploads", row["sha256"])


def capture_safely(database, message_id, *, background=False):
    try:
        capture(database, message_id, sources=background)
        if not background and str(database) != ":memory:":
            COPIER.submit(capture_safely, database, message_id, background=True)
    except Exception:
        LOG.warning("Review file capture failed for message %s", message_id, exc_info=True)
