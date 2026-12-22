"""Olay (chat_incidents) ve review_chat_incidents session/message/task bağlam bütünlüğü testleri."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from models.catalog_model import CatalogModel
from models.provider_model import AnswerPayload
from models.schemas import ResearchPlan, ResearchResult, ResearchStrategy
from services.chat_incident_service import ChatIncidentService
from services.task_registry_service import TaskRegistryService
from viewmodels.main_viewmodel import MainViewModel


def _build_main_vm(tmp_path: Path, name: str = "incidents_integrity.db") -> MainViewModel:
    archive = tmp_path / "archive"
    archive.mkdir(exist_ok=True)
    (archive / "ornek.md").write_text("# Örnek Rapor\nZemin sınıfı: ZC\n", encoding="utf-8")
    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / name,
        allow_cloud_for_internal=False,
        allow_cloud_for_confidential=False,
        defer_vector_connect=True,
    )
    vm.query_vm.assistant_service.chat_title_service.schedule_session_title_refresh = lambda *a, **kw: None  # type: ignore[method-assign]
    return vm


def test_chat_incidents_schema_forbids_null_and_has_no_set_null_fk(tmp_path: Path):
    catalog = CatalogModel(tmp_path / "fresh.db")
    try:
        fk_rows = catalog._conn.execute("PRAGMA foreign_key_list(chat_incidents)").fetchall()
        set_null_fks = [r for r in fk_rows if str(r[6]).upper() == "SET NULL"]
        assert set_null_fks == []

        with pytest.raises(sqlite3.IntegrityError):
            catalog._conn.execute(
                "INSERT INTO chat_incidents (incident_key, session_id, kind) VALUES (?, ?, ?)",
                ("k-null", None, "answer_failed"),
            )

        with pytest.raises(sqlite3.IntegrityError):
            catalog._conn.execute(
                "INSERT INTO chat_incidents (incident_key, session_id, kind) VALUES (?, ?, ?)",
                ("k-blank", "   ", "answer_failed"),
            )

        svc = ChatIncidentService(catalog)
        svc.record("   ", "answer_failed", task_id="task-blank-sid")
        count = catalog._conn.execute("SELECT COUNT(*) FROM chat_incidents").fetchone()[0]
        assert count == 0
    finally:
        catalog.close()


def test_delete_chat_session_preserves_incidents_review_and_tasks(tmp_path: Path):
    vm = _build_main_vm(tmp_path)
    try:
        catalog = vm.engine.catalog
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]
        task_reg = TaskRegistryService(catalog)
        svc = ChatIncidentService(catalog)

        cases = [
            ("answer_partial", {"status": "partial", "coverage": {}}),
            ("answer_failed", {"status": "failed", "coverage": {}}),
            ("validation_failed", {"status": "failed", "coverage": {"validation_rejected": True}}),
        ]
        recorded_tasks: list[str] = []
        recorded_msgs: list[int] = []

        for idx, (expected_kind, outcome_base) in enumerate(cases, start=1):
            u_msg = catalog.append_chat_message(sid, "user", f"Soru {idx}", status="completed")
            a_msg = catalog.append_chat_message(
                sid,
                "assistant",
                f"Yanıt {idx}",
                status=outcome_base["status"],
                coverage=outcome_base["coverage"],
            )
            tid = task_reg.create_task("assistant", f"Soru {idx}", session_id=sid)
            task_reg.start_step(tid, "search")
            task_reg.complete_step(tid, "search", output_data={"hits": 1})
            task_reg.finish_task(tid, status=outcome_base["status"])

            payload = {**outcome_base, "task_id": tid}
            svc.record_outcome(sid, int(a_msg["id"]), payload)
            recorded_tasks.append(tid)
            recorded_msgs.extend([int(u_msg["id"]), int(a_msg["id"])])

        assert vm.query_vm.delete_chat_session(sid) is True
        assert catalog._conn.execute("SELECT 1 FROM chat_sessions WHERE id = ?", (sid,)).fetchone() is None
        assert catalog._conn.execute("SELECT COUNT(*) FROM chat_messages WHERE session_id = ?", (sid,)).fetchone()[0] == 0

        inc_rows = catalog._conn.execute(
            "SELECT id, session_id, message_id, task_id, kind FROM chat_incidents ORDER BY id ASC"
        ).fetchall()
        assert len(inc_rows) == 3
        assert {r["kind"] for r in inc_rows} == {"answer_partial", "answer_failed", "validation_failed"}
        for r in inc_rows:
            assert r["session_id"] == sid
            assert r["message_id"] is not None
            assert r["task_id"] in recorded_tasks

        rev_inc = catalog._conn.execute(
            "SELECT session_id, message_id, task_id, kind FROM review_chat_incidents ORDER BY id ASC"
        ).fetchall()
        assert len(rev_inc) == 3
        assert all(r["session_id"] == sid and r["message_id"] is not None and r["task_id"] in recorded_tasks for r in rev_inc)

        rev_msgs = catalog._conn.execute(
            "SELECT id, session_id FROM review_chat_messages WHERE session_id = ? ORDER BY id ASC",
            (sid,),
        ).fetchall()
        assert [int(r["id"]) for r in rev_msgs] == recorded_msgs

        task_rows = catalog._conn.execute(
            "SELECT task_id FROM task_runs WHERE session_id = ? ORDER BY task_id",
            (sid,),
        ).fetchall()
        assert {r["task_id"] for r in task_rows} == set(recorded_tasks)
        for tid in recorded_tasks:
            steps = catalog._conn.execute(
                "SELECT step_name, status FROM task_steps WHERE task_id = ?",
                (tid,),
            ).fetchall()
            assert any(s["step_name"] == "search" and s["status"] == "completed" for s in steps)

        listed = svc.list_incidents("all")["items"]
        assert len(listed) == 3
        assert all(item["session_id"] == sid and item["message_id"] and item["task_id"] for item in listed)
    finally:
        vm.close()


def test_legacy_schema_migration_and_backfill_recovers_orphans(tmp_path: Path):
    db_path = tmp_path / "legacy_orphans.db"
    now = datetime.now(timezone.utc).isoformat()
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE chat_sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'assistant',
                model_name TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                mode TEXT,
                meta TEXT,
                provider_used TEXT,
                thinking TEXT,
                citations_json TEXT NOT NULL DEFAULT '[]',
                notes_json TEXT NOT NULL DEFAULT '[]',
                executed_scripts_json TEXT NOT NULL DEFAULT '[]',
                file_exports_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );
            CREATE TABLE task_runs (
                task_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL,
                session_id TEXT,
                query TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                model_name TEXT,
                model_digest TEXT,
                source_versions_json TEXT NOT NULL DEFAULT '[]',
                error_message TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                attempt_count INTEGER NOT NULL DEFAULT 1,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE TABLE chat_incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                incident_key TEXT NOT NULL UNIQUE,
                session_id TEXT REFERENCES chat_sessions(id) ON DELETE SET NULL,
                message_id INTEGER,
                task_id TEXT,
                kind TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ','now')),
                reviewed_at TEXT
            );
            CREATE TABLE review_chat_messages (
                id PRIMARY KEY, session_id, role, content, mode, provider_used,
                citations_json, notes_json, executed_scripts_json, file_exports_json,
                status, coverage_json, calculations_json, warnings_json, attachments_json, created_at
            );
            CREATE TABLE review_chat_incidents (
                id PRIMARY KEY, session_id, message_id, task_id, kind, created_at
            );
            CREATE TRIGGER review_insert_chat_incidents
                AFTER INSERT ON chat_incidents WHEN NEW.session_id IS NOT NULL BEGIN
                INSERT INTO review_chat_incidents VALUES (NEW.id,NEW.session_id,NEW.message_id,NEW.task_id,NEW.kind,NEW.created_at)
                ON CONFLICT(id) DO UPDATE SET session_id=excluded.session_id,message_id=excluded.message_id,task_id=excluded.task_id,kind=excluded.kind,created_at=excluded.created_at;
            END;
            CREATE TRIGGER review_update_chat_incidents
                AFTER UPDATE ON chat_incidents WHEN NEW.session_id IS NOT NULL BEGIN
                INSERT INTO review_chat_incidents VALUES (NEW.id,NEW.session_id,NEW.message_id,NEW.task_id,NEW.kind,NEW.created_at)
                ON CONFLICT(id) DO UPDATE SET session_id=excluded.session_id,message_id=excluded.message_id,task_id=excluded.task_id,kind=excluded.kind,created_at=excluded.created_at;
            END;
            """
        )
        # 1) Kurtarılabilir: task_runs üzerinden session_id='sid-from-task'
        con.execute(
            "INSERT INTO task_runs (task_id, task_type, session_id, query, status, started_at, updated_at) VALUES (?, 'assistant', ?, 'q1', 'failed', ?, ?)",
            ("task-rec-1", "sid-from-task", now, now),
        )
        con.execute(
            "INSERT INTO chat_incidents (id, incident_key, session_id, message_id, task_id, kind, created_at) VALUES (1, 'task:task-rec-1', NULL, NULL, 'task-rec-1', 'answer_partial', ?)",
            (now,),
        )
        con.execute(
            "INSERT INTO review_chat_incidents (id, session_id, message_id, task_id, kind, created_at) VALUES (1, NULL, NULL, 'task-rec-1', 'answer_partial', ?)",
            (now,),
        )

        # 2) Kurtarılabilir: review_chat_messages üzerinden session_id='sid-from-msg'
        con.execute(
            "INSERT INTO review_chat_messages (id, session_id, role, content, created_at) VALUES (102, 'sid-from-msg', 'assistant', 'eski cevap', ?)",
            (now,),
        )
        con.execute(
            "INSERT INTO chat_incidents (id, incident_key, session_id, message_id, task_id, kind, created_at) VALUES (2, 'message:102', NULL, 102, NULL, 'validation_failed', ?)",
            (now,),
        )
        con.execute(
            "INSERT INTO review_chat_incidents (id, session_id, message_id, task_id, kind, created_at) VALUES (2, NULL, 102, NULL, 'validation_failed', ?)",
            (now,),
        )

        # 3) Kurtarılamayan eski yetim kayıt (sessizce kaybolmamalı, tespit edilebilir kalmalı)
        con.execute(
            "INSERT INTO chat_incidents (id, incident_key, session_id, message_id, task_id, kind, created_at) VALUES (3, 'task:task-unrec', NULL, 999, 'task-unrec', 'answer_failed', ?)",
            (now,),
        )
        con.execute(
            "INSERT INTO review_chat_incidents (id, session_id, message_id, task_id, kind, created_at) VALUES (3, NULL, 999, 'task-unrec', 'answer_failed', ?)",
            (now,),
        )
        con.commit()
    finally:
        con.close()

    catalog = CatalogModel(db_path)
    try:
        catalog.close()
        catalog = CatalogModel(db_path)

        fk_rows = catalog._conn.execute("PRAGMA foreign_key_list(chat_incidents)").fetchall()
        assert [r for r in fk_rows if str(r[6]).upper() == "SET NULL"] == []

        rows = {
            int(r["id"]): dict(r)
            for r in catalog._conn.execute("SELECT * FROM chat_incidents ORDER BY id").fetchall()
        }
        assert rows[1]["session_id"] == "sid-from-task"
        assert rows[2]["session_id"] == "sid-from-msg"
        assert 3 in rows and rows[3]["session_id"] is None

        rev_rows = {
            int(r["id"]): dict(r)
            for r in catalog._conn.execute("SELECT * FROM review_chat_incidents ORDER BY id").fetchall()
        }
        assert rev_rows[1]["session_id"] == "sid-from-task"
        assert rev_rows[2]["session_id"] == "sid-from-msg"
        assert 3 in rev_rows and rev_rows[3]["session_id"] is None

        with pytest.raises(sqlite3.IntegrityError):
            catalog._conn.execute(
                "INSERT INTO chat_incidents (incident_key, session_id, kind) VALUES (?, ?, ?)",
                ("k-new-null", None, "answer_failed"),
            )

        with pytest.raises(sqlite3.IntegrityError):
            catalog._conn.execute(
                "UPDATE chat_incidents SET session_id = NULL WHERE id = 1"
            )

        assert ChatIncidentService(catalog).review(3) is True
    finally:
        catalog.close()


def test_incident_upsert_preserves_and_completes_fields(tmp_path: Path):
    catalog = CatalogModel(tmp_path / "upsert.db")
    try:
        svc = ChatIncidentService(catalog)
        sid = "sid-upsert-1"

        svc.record(sid, "answer_failed", task_id="t-upsert-1", message_id=None)
        svc.record(sid, "validation_failed", task_id="t-upsert-1", message_id=55)

        row = catalog._conn.execute(
            "SELECT session_id, message_id, task_id, kind FROM chat_incidents WHERE incident_key = 'task:t-upsert-1'"
        ).fetchone()
        assert dict(row) == {
            "session_id": sid,
            "message_id": 55,
            "task_id": "t-upsert-1",
            "kind": "validation_failed",
        }

        svc.record(sid, "answer_partial", task_id="t-upsert-1", message_id=None)
        row_after = catalog._conn.execute(
            "SELECT session_id, message_id, task_id, kind FROM chat_incidents WHERE incident_key = 'task:t-upsert-1'"
        ).fetchone()
        assert row_after["session_id"] == sid
        assert row_after["message_id"] == 55
        assert row_after["task_id"] == "t-upsert-1"

        catalog._conn.execute(
            "INSERT INTO chat_incidents (incident_key, session_id, message_id, task_id, kind) VALUES (?, ?, ?, ?, ?)",
            ("task:t-upsert-2", sid, 77, None, "answer_partial"),
        )
        svc.record(sid, "answer_partial", task_id="t-upsert-2", message_id=77)
        row2 = catalog._conn.execute(
            "SELECT session_id, message_id, task_id FROM chat_incidents WHERE incident_key = 'task:t-upsert-2'"
        ).fetchone()
        assert dict(row2) == {"session_id": sid, "message_id": 77, "task_id": "t-upsert-2"}

        # Doğrudan NULL güncellemesi review_chat_incidents'daki dolu alanları silmemelidir.
        catalog._conn.execute(
            "UPDATE chat_incidents SET message_id = NULL, task_id = NULL WHERE incident_key = 'task:t-upsert-1'"
        )
        rev_row = catalog._conn.execute(
            "SELECT session_id, message_id, task_id FROM review_chat_incidents WHERE task_id = 't-upsert-1'"
        ).fetchone()
        assert rev_row is not None
        assert rev_row["session_id"] == sid
        assert rev_row["message_id"] == 55
        assert rev_row["task_id"] == "t-upsert-1"
    finally:
        catalog.close()


@pytest.mark.parametrize("path_name", ["ask", "stream_ask", "ask_assistant", "stream_assistant", "research"])
@pytest.mark.parametrize("scenario", ["answer_partial", "answer_failed", "validation_failed"])
def test_all_query_paths_populate_session_message_and_task_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path_name: str,
    scenario: str,
):
    vm = _build_main_vm(tmp_path, name=f"paths_{path_name}_{scenario}.db")
    try:
        sid = vm.query_vm.create_chat_session(mode="assistant")["id"]

        if scenario == "answer_partial":
            status = "partial"
            coverage = {}
            expected_kind = "answer_partial"
        elif scenario == "answer_failed":
            status = "failed"
            coverage = {}
            expected_kind = "answer_failed"
        else:
            status = "failed"
            coverage = {"validation_rejected": True}
            expected_kind = "validation_failed"

        if path_name == "ask":
            monkeypatch.setattr(
                vm.engine,
                "answer_question",
                lambda **kw: AnswerPayload(
                    question=kw["question"],
                    answer_text="Test cevabı",
                    provider_used="local_qwen3",
                    abstained=(status == "failed"),
                    citations=[],
                    security_notes=[],
                    status=status,
                    coverage=dict(coverage),
                ),
            )
            vm.query_vm.ask("Test sorusu", prefer_cloud=False, session_id=sid)
        elif path_name == "stream_ask":
            def fake_stream_answer(**kw):
                yield {
                    "type": "done",
                    "payload": {
                        "question": kw["question"],
                        "answer_text": "Akış cevabı",
                        "provider_used": "local_qwen3",
                        "abstained": (status == "failed"),
                        "citations": [],
                        "security_notes": [],
                        "status": status,
                        "coverage": dict(coverage),
                    },
                }

            monkeypatch.setattr(vm.engine, "stream_answer_question", fake_stream_answer)
            list(vm.query_vm.stream_ask("Test sorusu", prefer_cloud=False, session_id=sid))
        elif path_name == "ask_assistant":
            monkeypatch.setattr(
                vm.query_vm.assistant_service,
                "run",
                lambda **kw: {
                    "question": kw["question"],
                    "answer_text": "Asistan cevabı",
                    "provider_used": "local_qwen3",
                    "abstained": (status == "failed"),
                    "citations": [],
                    "security_notes": [],
                    "status": status,
                    "coverage": dict(coverage),
                },
            )
            vm.query_vm.ask_assistant("Test sorusu", prefer_cloud=False, session_id=sid)
        elif path_name == "stream_assistant":
            def fake_stream_run(**kw):
                yield {
                    "type": "done",
                    "payload": {
                        "question": kw["question"],
                        "answer_text": "Asistan akış cevabı",
                        "provider_used": "local_qwen3",
                        "abstained": (status == "failed"),
                        "citations": [],
                        "security_notes": [],
                        "status": status,
                        "coverage": dict(coverage),
                    },
                }

            monkeypatch.setattr(vm.query_vm.assistant_service, "stream_run", fake_stream_run)
            list(vm.query_vm.stream_assistant("Test sorusu", prefer_cloud=False, session_id=sid))
        elif path_name == "research":
            monkeypatch.setattr(
                vm.engine,
                "plan_and_research",
                lambda **kw: ResearchResult(
                    query=kw["query"],
                    strategy=ResearchStrategy.HYBRID_GENERAL,
                    plan=ResearchPlan(query=kw["query"], strategy=ResearchStrategy.HYBRID_GENERAL),
                    final_synthesis="Araştırma sentezi",
                    status=status,
                    coverage=dict(coverage),
                ),
            )
            vm.query_vm.research("Test araştırma", prefer_cloud=False, session_id=sid)

        inc_rows = vm.engine.catalog._conn.execute(
            "SELECT session_id, message_id, task_id, kind FROM chat_incidents WHERE session_id = ?",
            (sid,),
        ).fetchall()
        assert len(inc_rows) == 1
        row = dict(inc_rows[0])
        assert row["kind"] == expected_kind
        assert str(row["session_id"] or "").strip() == sid
        assert row["message_id"] is not None and int(row["message_id"]) > 0
        assert str(row["task_id"] or "").strip() != ""

        rev_rows = vm.engine.catalog._conn.execute(
            "SELECT session_id, message_id, task_id, kind FROM review_chat_incidents WHERE session_id = ?",
            (sid,),
        ).fetchall()
        assert len(rev_rows) == 1
        rev = dict(rev_rows[0])
        assert rev["kind"] == expected_kind
        assert rev["session_id"] == sid
        assert rev["message_id"] == row["message_id"]
        assert rev["task_id"] == row["task_id"]

        task_row = vm.engine.catalog._conn.execute(
            "SELECT session_id, status FROM task_runs WHERE task_id = ?",
            (row["task_id"],),
        ).fetchone()
        assert task_row is not None
        assert task_row["session_id"] == sid
        assert task_row["status"] not in {"pending", "running"}
    finally:
        vm.close()


def test_ask_and_research_exception_paths_record_task_and_message_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    vm = _build_main_vm(tmp_path, name="exception_paths.db")
    try:
        sid_ask = vm.query_vm.create_chat_session(mode="local")["id"]
        monkeypatch.setattr(vm.engine, "answer_question", lambda **kw: (_ for _ in ()).throw(RuntimeError("ask boom")))
        with pytest.raises(RuntimeError):
            vm.query_vm.ask("Hata sorusu", prefer_cloud=False, session_id=sid_ask)

        sid_res = vm.query_vm.create_chat_session(mode="research")["id"]
        monkeypatch.setattr(vm.engine, "plan_and_research", lambda **kw: (_ for _ in ()).throw(RuntimeError("research boom")))
        with pytest.raises(RuntimeError):
            vm.query_vm.research("Hata araştırma", prefer_cloud=False, session_id=sid_res)

        for sid in (sid_ask, sid_res):
            row = vm.engine.catalog._conn.execute(
                "SELECT session_id, message_id, task_id, kind FROM chat_incidents WHERE session_id = ?",
                (sid,),
            ).fetchone()
            assert row is not None
            assert row["kind"] == "answer_failed"
            assert row["session_id"] == sid
            assert row["message_id"] is not None and int(row["message_id"]) > 0
            assert str(row["task_id"] or "").strip() != ""
    finally:
        vm.close()


def test_legacy_schema_full_recovery_enforces_not_null_column(tmp_path: Path):
    db_path = tmp_path / "legacy_full_recovery.db"
    now = datetime.now(timezone.utc).isoformat()
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE chat_sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'assistant',
                model_name TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE task_runs (
                task_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL,
                session_id TEXT,
                query TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                model_name TEXT,
                model_digest TEXT,
                source_versions_json TEXT NOT NULL DEFAULT '[]',
                error_message TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                attempt_count INTEGER NOT NULL DEFAULT 1,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE TABLE chat_incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                incident_key TEXT NOT NULL UNIQUE,
                session_id TEXT REFERENCES chat_sessions(id) ON DELETE SET NULL,
                message_id INTEGER,
                task_id TEXT,
                kind TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ','now')),
                reviewed_at TEXT
            );
            """
        )
        con.execute(
            "INSERT INTO task_runs (task_id, task_type, session_id, query, status, started_at, updated_at) VALUES (?, 'ask', ?, 'q', 'failed', ?, ?)",
            ("task-full-1", "sid-deleted-parent", now, now),
        )
        con.execute(
            "INSERT INTO chat_incidents (id, incident_key, session_id, message_id, task_id, kind, created_at) VALUES (1, 'task:task-full-1', NULL, 77, 'task-full-1', 'answer_failed', ?)",
            (now,),
        )
        con.commit()
    finally:
        con.close()

    catalog = CatalogModel(db_path)
    try:
        assert catalog._conn.execute("PRAGMA foreign_key_list(chat_incidents)").fetchall() == []
        col_info = {r[1]: r for r in catalog._conn.execute("PRAGMA table_info(chat_incidents)").fetchall()}
        assert int(col_info["session_id"][3]) == 1
        row = catalog._conn.execute("SELECT session_id FROM chat_incidents WHERE id = 1").fetchone()
        assert row is not None and row["session_id"] == "sid-deleted-parent"
    finally:
        catalog.close()
