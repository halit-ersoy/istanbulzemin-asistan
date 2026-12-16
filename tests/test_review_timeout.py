import json

import pytest

from scripts import review_team as team
from services.improvement_service import ImprovementSettings


@pytest.mark.parametrize("recover", [False, True])
def test_timeout_keeps_candidate_and_test_gate(tmp_path, monkeypatch, recover):
    base, folder = tmp_path / "original", tmp_path / "issue"
    base.mkdir()
    work = folder / "project"
    (work / "tests").mkdir(parents=True)
    (work / "main.py").write_text("def answer(): return 1\n")
    (work / "tests/test_new.py").write_text("def test_new(): assert True\n")
    job = dict(plan="plan", title="title", criteria="criteria", diagnosis="diagnosis")
    if recover:
        job.update(attempts=1, recover_timeout=600)
        (folder / "attempt-1").mkdir()
    def timeout(*args):
        assert not recover
        raise team.PrintTimeout("timeout")
    monkeypatch.setattr(team, "invoke", timeout)
    monkeypatch.setattr(team, "verify", lambda *args: False)
    states = []
    team.process(job, folder, base, None, lambda *a: dict(approved=True, explanation="ok"),
                 ImprovementSettings(mode="auto"), lambda: states.append(job["state"]))
    assert job["state"] == "pending" and job["attempts"] == 1
    assert "testing" in states and "reviewing" in states
    assert not (work / "assignment.json").exists()
    assert json.loads((folder / "attempt-1/worker.json").read_bytes())["interrupted"]


def test_empty_timeout_cannot_be_reviewed(tmp_path):
    with pytest.raises(team.PrintTimeout):
        team.interrupted_report(tmp_path, tmp_path, 600)
