from datetime import date
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from scripts import nightly_improvement as worker
from scripts.nightly_checks import edit, slots, TARGETS
from services.improvement_service import daily_counts, ImprovementSettings, storage
from tests.test_auth_and_permissions import _build_env


def test_admin_settings(tmp_path):
    vm, app, _ = _build_env(tmp_path)
    try:
        client = TestClient(app)
        url = "/api/admin/nightly"
        assert client.get(url).status_code in {401, 403}
        assert client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com",
                                                     "password": "12345678"}).status_code == 200
        assert client.get(url).json()["settings"]["mode"] == "off"
        assert client.post(url, json={"mode": "auto", "model": "gemini-4-neon-medium"}).status_code == 200
        assert client.get(url).json()["settings"]["mode"] == "auto"
        for data in ({"attempts": 0}, {"model": "--bad"}, {"timeout": 3601}, {"command": "x"}):
            assert client.post(url, json=data).status_code == 422
    finally:
        vm.close()


def test_day_and_privacy(tmp_path):
    db = tmp_path / "archive.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE chat_incidents(kind,created_at);
        INSERT INTO chat_incidents VALUES ('answer_failed','2026-12-14T21:00:00Z'),
           ('private','2026-12-15T00:00:00Z'),('tool_failed','2026-12-15T21:00:00Z');
        CREATE TABLE answer_issue_reports(category,status,reviewed_at);
        INSERT INTO answer_issue_reports VALUES ('wrong_document','approved','2026-12-15T11:00:00+00:00'),
           ('wrong_value','pending','2026-12-15T11:00:00+00:00');
    """)
    con.close()
    assert daily_counts(db, date(2026, 12, 15)) == {"answer_failed": 1, "other": 1, "wrong_document": 1}


@pytest.mark.parametrize("target", TARGETS)
def test_regressions(target):
    result = worker.probe(target, [])
    assert all(result.values()), result


def test_edit_boundary():
    source = (worker.ROOT / TARGETS["numbers"]).read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        edit("numbers", source, [{"line": 1, "pattern": "outside"}])
    line = next(iter(slots("numbers", source)))
    malicious = "'\nraise SystemExit\n#"
    changed = edit("numbers", source, [{"line": line, "pattern": malicious}])
    assert slots("numbers", changed)[line].value == malicious
    assert not worker.improved({"a": True, "b": False, "c": False}, {"a": False, "b": True, "c": True})


@pytest.mark.parametrize("mode", ["plan", "auto"])
def test_plan_before_changes(tmp_path, monkeypatch, mode):
    db = tmp_path / "db"
    folder = storage(db) / "run"
    monkeypatch.setattr(worker, "daily_counts", lambda *a: {"validation_failed": 1})
    monkeypatch.setattr(worker, "probe", lambda t, c: {"keep": True, "fix": bool(c)})
    source = (worker.ROOT / TARGETS["numbers"]).read_text(encoding="utf-8")
    def ask(config, prompt, schema):
        if schema == worker.PLAN:
            return {"plan": "test plan"}
        assert json.loads((folder / "plan.json").read_bytes())["experiments"]["numbers"]["plan"] == "test plan"
        return {"changes": [{"line": next(iter(slots("numbers", source))), "pattern": "test"}]}
    monkeypatch.setattr(worker, "ask", ask)
    report = worker.run(db, date.today(), ImprovementSettings(mode=mode), folder)
    assert report["experiments"]["numbers"]["state"] == ("review" if mode == "auto" else "planned")
    assert (folder / "numbers.patch").exists() == (mode == "auto")
    assert source == (worker.ROOT / TARGETS["numbers"]).read_text(encoding="utf-8")

def test_nightly_browser(tmp_path):
    from tests.test_browser_question_cards_e2e import _TestServer, _CDPBrowser
    from services.improvement_service import save, settings
    vm, app, _ = _build_env(tmp_path)
    try:
        db = vm.engine.catalog.db_path
        save(storage(db) / "models.json", ["gemini-4-neon-medium"])
        with _TestServer(app) as server, _CDPBrowser() as browser:
            browser.navigate(server.base_url + "/#research")
            assert browser.wait_for("typeof startupPending !== 'undefined' && !startupPending")
            browser.eval_js("api('/api/auth/login',{email:'admin@istanbulzemin.com',password:'12345678'})")
            browser.eval_js("$('admin-dialog').showModal(); $('admin-tab-feedback-btn').click(); $('nightly-panel').open=true")
            assert browser.wait_for("!$('nightly-fields').disabled"), browser.exceptions
            browser.eval_js("$('nightly-mode').value='auto'; $('nightly-model').value='gemini-4-neon-medium'; $('nightly-timeout').value='3600'; $('nightly-form').requestSubmit()")
            assert browser.wait_for("$('nightly-result').textContent.includes('kaydedildi')"), browser.exceptions
            assert settings(db).mode == "auto"
            assert settings(db).timeout == 3600
            assert settings(db).model == "gemini-4-neon-medium"
            browser.eval_js("$('review-description').value='Hatalı tablo'; $('review-form').requestSubmit()")
            assert browser.wait_for("$('review-list').textContent.includes('Hatalı tablo')"), browser.exceptions
    finally:
        vm.close()


def test_fallback_is_used_only_after_primary_fails(tmp_path, monkeypatch):
    calls = []
    def ask(config, prompt, schema):
        calls.append(config.model)
        if len(calls) == 1:
            raise worker.ModelUnavailable()
        return {"plan": "review"}

    monkeypatch.setattr(worker, "ask", ask)
    monkeypatch.setattr(worker, "daily_counts", lambda *a: {"tool_failed": 2})
    config = ImprovementSettings(mode="auto", model="gemini-4-neon-medium", fallback="gemini-4-hydrogen-high")
    result = worker.run(tmp_path / "db", date.today(), config, tmp_path / "run")
    assert calls == [config.model, config.fallback]
    assert result["fallback_used"] == config.fallback
    assert result["diagnosis"] == "review"
    assert not list((tmp_path / "run").glob("*.patch"))


def test_limit_across_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "daily_counts", lambda *a: {"validation_failed": 1, "wrong_document": 1})
    monkeypatch.setattr(worker, "probe", lambda t, c: {"fail": False})
    monkeypatch.setattr(worker, "ask", lambda c, p, s: {"plan": "fix"} if s == worker.PLAN else {"changes": []})
    report = worker.run(tmp_path / "db", date.today(), ImprovementSettings(mode="auto", attempts=2), tmp_path / "run")
    assert sum(x["attempts"] for x in report["experiments"].values()) == 2
    assert not list((tmp_path / "run").glob("*.patch"))
