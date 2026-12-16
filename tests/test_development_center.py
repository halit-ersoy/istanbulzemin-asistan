from fastapi.testclient import TestClient

from services import development_center as dc
from services.improvement_service import save, storage, ImprovementSettings
from scripts.review_quota import parse_usage
from tests.test_auth_and_permissions import _build_env
from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer

URL = "/api/admin/development"


def sample(db):
    folder = storage(db)
    job = {"title": "Excel özeti oluşturulamadı", "id": "2026-12-16-0001-0001", "input": 0,
           "release_status": "live", "release_sha": "12345678abc", "inputs": [0,3], "priority": 1, "state": "approved", "attempts": 1, "plan": "Dosya teslimini doğrula.", "diagnosis": "Model akışı kesildi."}
    report = {"status": "planning", "day": "2026-12-15", "processed": 5, "total": 44,
              "model": "gemini-4-neon-medium", "issues": [job, {"id": "2026-12-16-0001-0002", "input": 2,
              "title": "İlgisiz belge sonuçları", "state": "queued"}]}
    save(folder / "latest.json", report)
    save(folder / "settings.json", ImprovementSettings(mode="auto").model_dump())
    save(folder / "quota.json", parse_usage("Gemini Models\tWeekly Limit Remaining\t83%\t2026-12-22T10:41:42Z\n"
                                           "Gemini Models\tFive Hour Limit Remaining\t100%\t2026-12-16T11:02:23Z"))
    home = dc.dev_root(db)
    batch = "2026-12-16-0001"
    save(home / "report-2026-12-16.json", report)
    save(home / "state.json", {"batches": [{"id":batch, "issues":[job]}]})
    trial = home / "batches" / batch / job["id"] / "attempt-1"
    save(trial / "tests.json", {"ok":True, "before":{"example":"failure"}, "after":{"example":"passed"}})
    save(trial / "worker.json", {"report":"Yeni dosya testi eklendi."})
    (trial / "candidate.patch").write_text("--- a/example.py\n+++ b/example.py\n+<b>test</b>\n")
    return report


def test_development_access_and_actions(tmp_path, monkeypatch):
    vm, app, _ = _build_env(tmp_path)
    try:
        monkeypatch.setattr(dc, "dev_root", lambda db: tmp_path / "development")
        db = vm.engine.catalog.db_path
        sample(db)
        client = TestClient(app)
        assert client.get(URL).status_code in (401,403)
        assert client.post(URL, json={"action":"start"}).status_code in (401,403)
        client.post("/api/auth/login", json={"email":"admin@istanbulzemin.com","password":"12345678"})
        running, commands = [], []
        monkeypatch.setattr(dc, "task_state", lambda db: running)
        monkeypatch.setattr(dc, "task_command", lambda *args: commands.append(args))
        assert client.get(URL).json()["quota"]["week"]["left"] == 83
        assert client.get(URL+"?day=../state").status_code == 404
        assert client.get(URL+"/other/1").status_code == 404
        assert client.get(URL+"/2026-12-16-0001-0001/1").json()["tests"]["ok"]
        assert client.post(URL, json={"action":"start","cmd":"unexpected"}).status_code == 422
        assert client.post(URL, json={"action":"start"}, headers={"sec-fetch-site":"cross-site"}).status_code == 403
        assert client.post(URL, json={"action":"start"}).is_success
        running.append("manual")
        assert client.post(URL, json={"action":"start"}).status_code == 409
        assert client.post(URL, json={"action":"pause"}).is_success
        running.clear()
        assert client.post(URL, json={"action":"resume"}).is_success
        running.append("legacy")
        assert client.post(URL, json={"action":"stop"}).is_success
        assert commands == [("manual","/Run"),("manual","/Run"),("legacy","/End")]
    finally:
        vm.close()


def test_development_browser(tmp_path,monkeypatch):
    vm,app,_ = _build_env(tmp_path)
    try:
        monkeypatch.setattr(dc, "dev_root", lambda db: tmp_path / "development")
        monkeypatch.setattr(dc, "task_state", lambda db: ["manual"])
        db = vm.engine.catalog.db_path
        report = sample(db)
        with _TestServer(app) as server, _CDPBrowser() as b:
            b.navigate(server.base_url + "/#research")
            assert b.wait_for("typeof startupPending!=='undefined'&&!startupPending")
            b.eval_js("api('/api/auth/login',{email:'admin@istanbulzemin.com',password:'12345678'})")
            b.eval_js("$('admin-dialog').showModal();$('admin-tab-development-btn').click()")
            assert b.wait_for("$('dc-detail').innerText.includes('Testler geçti')"), b.exceptions
            assert b.eval_js("$('dc-count').textContent") == "5 / 44"
            assert "Kaynak grupları · 1, 4" in b.eval_js("$('dc-detail').innerText")
            assert "Yayında · 12345678" in b.eval_js("$('dc-detail').innerText")
            assert "Kritik" in b.eval_js("$('dc-list').innerText")
            assert not b.eval_js("!!document.querySelector('#dc-detail pre b')")
            b.eval_js("$('dc-list').lastChild.click()")
            report["processed"]=6
            save(storage(db)/"latest.json",report)
            assert b.wait_for("$('dc-count').textContent==='6 / 44'")
            report.update(status="cooldown", round_approved=2, wait_reason="approved", next_run="2099-01-02T11:15:00+03:00")
            save(storage(db)/"latest.json", report)
            assert b.wait_for("$('dc-control-note').innerText.includes('2/2') && $('dc-control-note').innerText.includes('11:15')")
            assert "İlgisiz" in b.eval_js("$('dc-detail').innerText")
            b.eval_js("$('dc-day').selectedIndex=1;$('dc-day').dispatchEvent(new Event('change'))")
            assert b.wait_for("$('dc-actions').hidden && $('dc-count').textContent==='5 / 44'")
            b.send("Emulation.setDeviceMetricsOverride", {"width":390,"height":780,"deviceScaleFactor":1,"mobile":True})
            assert b.eval_js("$('admin-panel-development').scrollWidth <= $('admin-panel-development').clientWidth+1")
    finally:
        vm.close()
