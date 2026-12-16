from datetime import datetime
import hashlib
import json
from pathlib import Path

import pytest

from scripts import review_release as pub
from scripts import review_team as team
from services.improvement_service import save, storage, ImprovementSettings


def candidate(folder):
    trial = folder / "attempt-1"
    save(trial / "review.json", {"approved": True, "explanation": "ok"})
    save(trial / "tests.json", {"ok": True})
    (trial / "candidate.patch").write_bytes(b"patch")
    return dict(state="approved", tests_passed=True, approved_digest=hashlib.sha256(b"patch").hexdigest(),
                attempts=1, id="2026-12-16-0001-0001")


@pytest.mark.parametrize("case", ["review", "tests", "digest", "pending", "changed"])
def test_unapproved_never_touches_git(tmp_path, case):
    job = candidate(tmp_path)
    if case == "review":
        save(tmp_path / "attempt-1/review.json", {"approved": False})
    if case == "tests":
        save(tmp_path / "attempt-1/tests.json", {"ok": False})
    if case == "digest":
        job["approved_digest"] = ""
    if case == "pending":
        job["state"] = "pending"
    with pytest.raises(pub.ReleaseError):
        pub.release(tmp_path, None, job, tmp_path, "a"*40, "changed" if case=="changed" else "patch", lambda: None)


def test_health_failure_and_resume_no_duplicate_push(tmp_path, monkeypatch):
    job = candidate(tmp_path)
    parent, target = "a"*40, "b"*40
    home = tmp_path / "development"
    home.mkdir()
    save(tmp_path / "logs/live-state.json", {"current_sha": parent})
    calls = []
    def run(command, *args, **kw):
        calls.append(command)
        if command == "rev-parse":
            return target if "push" in calls else parent
        return {"commit-tree": target, "diff": "services/service.py", "write-tree": "c"*40}.get(command)
    monkeypatch.setattr(pub, "repo_command", lambda *args: run)
    def health(*args):
        raise pub.ReleaseError("rollback")
    monkeypatch.setattr(pub, "wait_live", health)
    def launch():
        pub.release(home, None, job, tmp_path, parent, "patch", lambda: None)
    with pytest.raises(pub.ReleaseError):
        launch()
    assert job["release_status"] != "live"
    monkeypatch.setattr(pub, "wait_live", lambda *args: None)
    launch()
    assert calls.count("push") == 1 and job["release_status"] == "live"


@pytest.mark.parametrize("failed", [True, False])
def test_each_approval_must_ship_before_next_and_rest(tmp_path, monkeypatch, failed):
    db = tmp_path / "data.db"
    save(storage(db) / "settings.json", ImprovementSettings(mode="auto").model_dump())
    save(storage(db) / "models.json", [])
    batch = {"sha":"abc","id":"batch","items":[{"limitations":""}], "consolidated":True,
             "issues":[dict(id=str(i), input=0, inputs=[], state="queued") for i in range(3)]}
    save(tmp_path / "state.json", {"seen":[], "batches":[batch]})
    calls = []
    def process(job, *args):
        calls.append("approve"+job["id"])
        job.update(state="approved")
        args[-1]()
    def ship(home, git, batch, job, persist):
        calls.append("ship"+job["id"])
        if failed:
            raise pub.ReleaseError("stop")
        job.update(release_status="live")
        persist()
    monkeypatch.setattr(team, "process", process)
    monkeypatch.setattr(team, "ship", ship)
    monkeypatch.setattr(team, "refreshed_base", lambda *args: None)
    try:
        team.execute(db, tmp_path, None, datetime.now(team.IST), publish_live=True)
    except pub.ReleaseError:
        assert failed
    report = json.loads((storage(db)/"latest.json").read_bytes())
    assert calls == (["approve0","ship0"] if failed else ["approve0","ship0","approve1","ship1"])
    assert report["status"] == ("blocked" if failed else "cooldown")
