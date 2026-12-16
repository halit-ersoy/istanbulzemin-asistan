from datetime import datetime, timedelta, timezone
from pathlib import Path
import json

import pytest
from fastapi.testclient import TestClient

from scripts import review_team as team
from scripts.review_queue import evidence, inbox
from services.improvement_service import ImprovementSettings, save, storage
from services.review_archive import ManualIssue, manual, capture
from tests.test_auth_and_permissions import _build_env


def test_deleted_conversation_keeps_review_and_files(tmp_path):
    vm, app, _ = _build_env(tmp_path)
    try:
        catalog = vm.engine.catalog
        database = Path(catalog.db_path)
        sid = catalog.create_chat_session()["id"]
        output = database.parent / "exports" / "answer.txt"
        output.parent.mkdir(exist_ok=True)
        output.write_text("sample output")
        q = catalog.append_chat_message(sid, "user", "what?")
        a = catalog.append_chat_message(sid, "assistant", "answer", citations=[{"doc_id": 1}],
                                        file_exports=[{"file_path": str(output)}],
                                        coverage={"activity_log": [{"status": "error"}]})
        catalog._conn.execute("INSERT INTO answer_issue_reports(message_id,user_message_id,category,note,created_at) "
                              "VALUES(?,?,?,?,?)", (a["id"], q["id"], "wrong_value", "wrong", datetime.now(timezone.utc).isoformat()))
        catalog._conn.commit()
        output.unlink()
        capture(database)
        assert catalog.delete_chat_session(sid)
        assert not catalog._conn.execute("SELECT 1 FROM chat_messages WHERE session_id=?", (sid,)).fetchone()
        manual(database, ManualIssue(description="wrong answer", message_id=a["id"]), "admin")
        items = inbox(database, datetime.now(timezone.utc) + timedelta(days=1), set())
        assert items[0]["sid"].startswith("manual:")
        bundle = evidence(database, items[0], tmp_path / "review")
        assert [m["content"] for m in bundle["messages"]] == ["what?", "answer"]
        assert bundle["feedback"][0]["note"] == "wrong"
        assert bundle["messages"][1]["coverage"]["activity_log"][0]["status"] == "error"
        assert {f["kind"] for f in bundle["files"]} == {"source", "output"}
        for file in bundle["files"]:
            if file["kind"] == "output":
                assert (tmp_path / "review" / file["copy"]).read_text() == "sample output"
        seen = {e[0] for item in items for e in item["events"]}
        assert not inbox(database, datetime.now(timezone.utc) + timedelta(days=1), seen)
    finally:
        vm.close()


def test_admin_reports(tmp_path):
    vm, app, _ = _build_env(tmp_path)
    try:
        client = TestClient(app)
        url = "/api/admin/nightly/issues"
        assert client.get(url).status_code in [401, 403]
        client.post("/api/auth/login", json={"email":"admin@istanbulzemin.com","password":"12345678"})
        assert client.post(url, json={"description":"   "}).status_code == 422
        assert client.post(url, json={"description":"abc","message_id":9999}).status_code == 404
        assert client.post(url, json={"description":"Yanlış sayfa", "expected":"s.5"}).status_code == 200
        assert client.get(url).json()[0]["expected"] == "s.5"
    finally:
        vm.close()


def test_order_rejection_and_retry(tmp_path, monkeypatch):
    vm, _, _ = _build_env(tmp_path)
    try:
        db = Path(vm.engine.catalog.db_path)
        for text in ("issue one", "issue two"):
            manual(db, ManualIssue(description=text), "a")
        save(storage(db) / "settings.json", ImprovementSettings(mode="auto", model="chief", fallback=team.WORKER).model_dump())
        home = tmp_path / "dev"
        home.mkdir()
        def snapshot(home, git, folder):
            folder.mkdir()
            return "baseline"
        calls = []
        def response(model, cwd, prompt, shape, timeout, edit=False):
            key = shape["required"][0]
            calls.append(key)
            if key == "issues":
                return {"issues": [{"title": f"fix {i}", "priority": 2, "groups": [i]} for i in (1,2)], "clear": [], "limitations": ""}
            if key == "diagnosis":
                return {"diagnosis":"cause", "plan":"change", "criteria":"OK"}
            if edit:
                assert model == team.WORKER
                return {"report":"ok"}
            return {"approved": True, "explanation":"review"}
        monkeypatch.setattr(team, "snapshot", snapshot)
        monkeypatch.setattr(team, "invoke", response)
        monkeypatch.setattr(team, "verify", lambda *a: False)
        day = (datetime.now(team.IST) + timedelta(days=1)).replace(hour=1)
        team.execute(db, home, None, day)
        assert calls[:2] == ["issues","diagnosis"] and calls.count("issues") == 1
        queue = json.loads((home / "state.json").read_bytes())
        jobs = queue["batches"][0]["issues"]
        assert jobs[0]["state"] == "pending" and jobs[0]["attempts"] == 2
        assert jobs[1]["state"] == "queued"
        assert calls.count("approved") == 2
    finally:
        vm.close()


def test_cannot_rewrite_existing_tests(tmp_path):
    base = tmp_path / "base"
    work = tmp_path / "work"
    for folder, text in [(base,"test"), (work,"changed")]:
        (folder / "tests").mkdir(parents=True)
        (folder / "tests/test_old.py").write_text(text)
    with pytest.raises(ValueError):
        team.changes(base, work)
