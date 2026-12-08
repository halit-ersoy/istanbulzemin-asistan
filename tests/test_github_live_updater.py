"""GitHub `-live-` Kontrollü Otomatik Güncelleme, Geri Alma ve Ana Sistem Kurulum Testleri."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time

from fastapi.testclient import TestClient

from scripts.github_live_updater import check_and_apply_live_update
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return (proc.stdout or "").strip()


def _init_bare_and_clone(tmp_path: Path) -> tuple[Path, Path, Path, str]:
    remote_dir = tmp_path / "remote.git"
    dev_dir = tmp_path / "dev"
    prod_dir = tmp_path / "prod"

    _git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote_dir))
    _git(tmp_path, "clone", str(remote_dir), str(dev_dir))
    _git(dev_dir, "config", "user.name", "Halit Test")
    _git(dev_dir, "config", "user.email", "halit@example.com")
    _git(dev_dir, "checkout", "-B", "main")

    (dev_dir / ".gitignore").write_text("work/\n*.db\n.venv/\n", encoding="utf-8")
    (dev_dir / "app_ver.txt").write_text("v1\n", encoding="utf-8")
    (dev_dir / "requirements-lock.txt").write_text("fastapi==0.162.5\n", encoding="utf-8")
    _git(dev_dir, "add", ".")
    _git(dev_dir, "commit", "-m", "chore: initial baseline")
    _git(dev_dir, "push", "-u", "origin", "main")
    base_sha = _git(dev_dir, "rev-parse", "HEAD")

    _git(tmp_path, "clone", "--branch", "main", str(remote_dir), str(prod_dir))
    _git(prod_dir, "config", "user.name", "Main Machine")
    _git(prod_dir, "config", "user.email", "main@example.com")
    return remote_dir, dev_dir, prod_dir, base_sha


def _commit_and_push(dev_dir: Path, files: dict[str, str], message: str) -> str:
    for rel, content in files.items():
        target = dev_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(dev_dir, "add", ".")
    _git(dev_dir, "commit", "-m", message)
    _git(dev_dir, "push", "origin", "main")
    return _git(dev_dir, "rev-parse", "HEAD")


def test_non_live_commit_ignored(tmp_path: Path):
    _, dev_dir, prod_dir, base_sha = _init_bare_and_clone(tmp_path)
    _commit_and_push(dev_dir, {"app_ver.txt": "v2-wip\n"}, "wip: gelistirme denemesi")

    calls = {"stop": 0, "start": 0}
    res = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: (calls.__setitem__("stop", calls["stop"] + 1) or True),
        start_fn=lambda: (calls.__setitem__("start", calls["start"] + 1) or True),
        health_fn=lambda: True,
        deps_fn=lambda: None,
        smoke_fn=lambda: None,
    )
    assert res["last_status"] == "no_live_commit"
    assert _git(prod_dir, "rev-parse", "HEAD") == base_sha
    assert calls == {"stop": 0, "start": 0}


def test_live_commit_selects_only_latest_live_and_preserves_runtime_files(tmp_path: Path):
    _, dev_dir, prod_dir, _ = _init_bare_and_clone(tmp_path)

    # Üretim makinesinde yerel indeks / veritabanı simülasyonu
    (prod_dir / "work").mkdir(parents=True, exist_ok=True)
    runtime_db = prod_dir / "work" / "main.db"
    runtime_db.write_text("SQLITE_400GB_DATA", encoding="utf-8")

    # Önce -live- commit A, hemen üstüne -live- olmayan WIP commit B
    sha_a = _commit_and_push(
        dev_dir,
        {"app_ver.txt": "v2-live\n", "requirements-lock.txt": "fastapi==0.162.5\nhttpx==0.28.1\n"},
        "feat: 400gb hazirlik -live-",
    )
    _sha_b = _commit_and_push(
        dev_dir,
        {"app_ver.txt": "v3-experimental\n"},
        "wip: experimental local refactor",
    )

    events: list[str] = []
    res = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: (events.append("stop") or True),
        deps_fn=lambda: events.append("deps"),
        smoke_fn=lambda: events.append("smoke"),
        start_fn=lambda: (events.append("start") or True),
        health_fn=lambda: (events.append("health") or True),
    )

    assert res["last_status"] == "updated"
    assert res["current_sha"] == sha_a
    # Commit B'ye DEĞİL, Commit A'ya geçmiş olmalı!
    assert _git(prod_dir, "rev-parse", "HEAD") == sha_a
    assert (prod_dir / "app_ver.txt").read_text(encoding="utf-8") == "v2-live\n"
    assert runtime_db.read_text(encoding="utf-8") == "SQLITE_400GB_DATA"
    assert events == ["stop", "deps", "smoke", "start", "health"]

    # İkinci denetimde commit B halen -live- olmadığı için yeniden başlatma yapılmamalı
    events.clear()
    res2 = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: (events.append("stop") or True),
        start_fn=lambda: (events.append("start") or True),
        health_fn=lambda: True,
        deps_fn=lambda: None,
        smoke_fn=lambda: None,
    )
    assert res2["last_status"] == "up_to_date"
    assert events == []


def test_rollback_on_failed_health_and_skip_until_new_live(tmp_path: Path):
    _, dev_dir, prod_dir, base_sha = _init_bare_and_clone(tmp_path)
    bad_sha = _commit_and_push(dev_dir, {"app_ver.txt": "broken\n"}, "fix: bozuk surum -LIVE-")

    res = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: True,
        deps_fn=lambda: None,
        smoke_fn=lambda: None,
        start_fn=lambda: True,
        health_fn=lambda: _git(prod_dir, "rev-parse", "HEAD") == base_sha,
    )
    assert res["last_status"] == "rolled_back"
    assert res["failed_live_sha"] == bad_sha
    assert res["rollback_healthy"] is True
    assert _git(prod_dir, "rev-parse", "HEAD") == base_sha
    assert (prod_dir / "app_ver.txt").read_text(encoding="utf-8") == "v1\n"

    # Aynı kırık commit bir sonraki denetimde tekrar denenmemeli
    calls = {"stop": 0}
    res2 = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: (calls.__setitem__("stop", calls["stop"] + 1) or True),
        start_fn=lambda: True,
        health_fn=lambda: True,
        deps_fn=lambda: None,
        smoke_fn=lambda: None,
    )
    assert res2["last_status"] == "skipped_failed_commit"
    assert calls["stop"] == 0

    # Yeni bir -live- düzeltme commit'i gelince toparlamalı
    good_sha = _commit_and_push(dev_dir, {"app_ver.txt": "fixed\n"}, "fix: duzeltme -live-")
    res3 = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: True,
        deps_fn=lambda: None,
        smoke_fn=lambda: None,
        start_fn=lambda: True,
        health_fn=lambda: True,
    )
    assert res3["last_status"] == "updated"
    assert res3["current_sha"] == good_sha
    assert res3["failed_live_sha"] is None


def test_dirty_tracked_tree_aborts_safely(tmp_path: Path):
    _, dev_dir, prod_dir, base_sha = _init_bare_and_clone(tmp_path)
    _commit_and_push(dev_dir, {"app_ver.txt": "v2\n"}, "feat: yeni surum -live-")
    (prod_dir / "app_ver.txt").write_text("yerel-degisiklik\n", encoding="utf-8")

    res = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: True,
        start_fn=lambda: True,
        health_fn=lambda: True,
        deps_fn=lambda: None,
        smoke_fn=lambda: None,
    )
    assert res["last_status"] == "dirty_working_tree"
    assert _git(prod_dir, "rev-parse", "HEAD") == base_sha
    assert (prod_dir / "app_ver.txt").read_text(encoding="utf-8") == "yerel-degisiklik\n"


def test_graceful_stop_endpoint_triggers_shutdown_hook(tmp_path: Path):
    archive_dir = tmp_path / "arsiv"
    archive_dir.mkdir()
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=tmp_path / "cat.db",
        qdrant_path=tmp_path / "cat.qdrant",
    )
    try:
        app = create_app(vm)
        hook_called = {"flag": False}
        app.state.shutdown_hook = lambda: hook_called.__setitem__("flag", True)

        with TestClient(app) as client:
            resp = client.post("/api/system/graceful-stop")
            assert resp.status_code == 200
            data = resp.json()
            assert data["stopping"] is True
            assert data["hook_registered"] is True
            deadline = time.monotonic() + 2.0
            while not hook_called["flag"] and time.monotonic() < deadline:
                time.sleep(0.05)
            assert hook_called["flag"] is True
    finally:
        vm.close()


def test_install_main_system_powershell_creates_isolated_eg2_profile(tmp_path: Path):
    if os.name != "nt":
        return
    repo_root = Path(__file__).resolve().parents[1]
    archive_dir = tmp_path / "GENEL-İZ-Arşiv"
    instance_root = tmp_path / "IstanbulzeminMain"
    archive_dir.mkdir()

    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(repo_root / "scripts" / "install_main_system.ps1"),
            "-ArchiveRoots",
            str(archive_dir),
            "-InstanceRoot",
            str(instance_root),
            "-AppDir",
            str(repo_root),
            "-Branch",
            "main",
            "-SkipDeps",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"

    profile_file = instance_root / "config" / "main-profile.json"
    assert profile_file.is_file()
    cfg = json.loads(profile_file.read_text(encoding="utf-8"))
    assert cfg["active_profile"] == "main_eg2"
    prof = cfg["profiles"]["main_eg2"]
    assert prof["embedding_model"] == "embeddinggemma-2:270m"
    assert prof["expected_dim"] == 768
    assert prof["model_digest"] == "c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd"
    assert prof["collection_name"] == "istanbulzemin_main_eg2"
    assert Path(prof["db_path"]).parent == instance_root / "index"
    assert Path(prof["qdrant_path"]).parent == instance_root / "index"

    assert (instance_root / "start-istanbulzemin.cmd").is_file()
    app_cmd = (instance_root / "start-istanbulzemin.cmd").read_text(encoding="utf-8")
    assert "chcp 65001 > nul" in app_cmd
    assert "GENEL-İZ-Arşiv" in app_cmd
    assert 'ISTANBULZEMIN_ALLOW_LAN=1' in app_cmd
    assert 'ISTANBULZEMIN_ALLOWED_HOSTS=asistan.istanbulzemin.com,*.istanbulzemin.com' in app_cmd
    assert "--host 0.0.0.0 --port 80 --ssl-port 443" in app_cmd
    assert (instance_root / "start-live-updater.cmd").is_file()
    upd_cmd = (instance_root / "start-live-updater.cmd").read_text(encoding="utf-8")
    assert '-Branch "main"' in upd_cmd
    assert '-Marker "-live-"' in upd_cmd


def test_run_live_updater_powershell_dry_run_with_hyphen_marker(tmp_path: Path):
    if os.name != "nt":
        return
    repo_root = Path(__file__).resolve().parents[1]
    _, dev_dir, prod_dir, _ = _init_bare_and_clone(tmp_path)
    live_sha = _commit_and_push(
        dev_dir,
        {"scripts/github_live_updater.py": (repo_root / "scripts" / "github_live_updater.py").read_text(encoding="utf-8")},
        "chore: updater betigi -live-",
    )
    _git(prod_dir, "pull", "--ff-only", "origin", "main")
    instance_root = tmp_path / "inst"
    state_file = instance_root / "logs" / "live-state.json"

    env = dict(os.environ)
    env["PATH"] = f"{repo_root / '.venv' / 'Scripts'}{os.pathsep}{env.get('PATH', '')}"

    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(repo_root / "scripts" / "run_live_updater.ps1"),
            "-RepoDir",
            str(prod_dir),
            "-InstanceRoot",
            str(instance_root),
            "-Branch",
            "main",
            "-Marker",
            "-live-",
            "-Once",
            "-DryRun",
        ],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    state = json.loads(proc.stdout)
    assert state["last_status"] == "up_to_date"
    assert state["last_live_sha"] == live_sha
    assert state["marker"] == "-live-"


def test_voice_requirements_change_triggers_deps(tmp_path: Path):
    _, dev_dir, prod_dir, _ = _init_bare_and_clone(tmp_path)
    _commit_and_push(
        dev_dir,
        {"requirements-voice.txt": "ema-lightning==1.1.2\nsherpa-onnx==2.0.3\n"},
        "feat: ses paketleri -live-",
    )
    events: list[str] = []
    res = check_and_apply_live_update(
        repo_dir=prod_dir,
        branch="main",
        state_file=tmp_path / "state.json",
        log_file=tmp_path / "updater.log",
        stop_fn=lambda: True,
        deps_fn=lambda: events.append("deps"),
        smoke_fn=lambda: None,
        start_fn=lambda: True,
        health_fn=lambda: True,
    )
    assert res["last_status"] == "updated"
    assert events == ["deps"]


def test_default_stop_app_skips_long_wait_on_http_401(tmp_path: Path, monkeypatch):
    import urllib.error
    from scripts import github_live_updater as glu

    calls = {"terminate": [], "polls": 0}

    def fake_find_pids(_repo_dir: Path) -> list[int]:
        calls["polls"] += 1
        return [] if calls["terminate"] else [4242]

    def fake_http(*_args, **_kwargs):
        raise urllib.error.HTTPError("http://127.0.0.1:80/api/system/graceful-stop", 401, "Unauthorized", {}, None)

    monkeypatch.setattr(glu, "_find_repo_main_pids", fake_find_pids)
    monkeypatch.setattr(glu, "_http_json_request", fake_http)
    monkeypatch.setattr(glu, "_terminate_pid", lambda pid: calls["terminate"].append(pid))
    monkeypatch.setattr(glu.time, "sleep", lambda _secs: None)

    fake_monotonic_vals = iter([0.0, 0.2, 2.0, 2.1, 2.2])
    monkeypatch.setattr(glu.time, "monotonic", lambda: next(fake_monotonic_vals, 10.0))

    logger = glu._FileLogger(tmp_path / "updater.log")
    ok = glu.default_stop_app(
        repo_dir=tmp_path,
        stop_url="http://127.0.0.1:80/api/system/graceful-stop",
        task_name=None,
        grace_timeout_seconds=120,
        logger=logger,
    )
    assert ok is True
    assert calls["terminate"] == [4242]

