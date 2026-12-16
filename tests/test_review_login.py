import json
import subprocess

import pytest

from scripts import review_quota, review_team


def test_usage_preserves_last_measurement(tmp_path, monkeypatch):
    path = tmp_path / "quota.json"
    response = subprocess.CompletedProcess([], 1, b"", b"Please sign in to view account usage.")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: response)
    review_quota.refresh(path, "agy")
    assert "checked" not in json.loads(path.read_bytes())
    response.returncode = 0
    response.stderr = b"Gemini Models  Five Hour Limit Remaining  88%\nGemini Models  Weekly Limit Remaining  80%"
    review_quota.refresh(path, "agy")
    prior = json.loads(path.read_bytes())
    assert prior["hours"]["left"] == 88 and "error" not in prior
    response.returncode = 1
    response.stderr = b"Please sign in to view account usage."
    review_quota.refresh(path, "agy")
    data = json.loads(path.read_bytes())
    assert data["checked"] == prior["checked"] and data["week"]["left"] == 80
    assert data["error"] == "login_required"


@pytest.mark.parametrize("error", [b"auth timed out", b"generic error"])
def test_login_required(tmp_path, monkeypatch, error):
    def simulate(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, b"", b"Please sign in" if "usage" in cmd else error)
    monkeypatch.setattr(subprocess, "run", simulate)
    with pytest.raises(review_team.LoginRequired, match="agy login"):
        review_team.invoke("test", tmp_path, "", {}, 1)
