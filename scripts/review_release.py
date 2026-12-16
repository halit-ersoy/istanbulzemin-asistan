"""Publish exactly one tested and approved candidate, then wait for Yakup."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.request import urlopen

REMOTE = "git@github.com:halit-ersoy/istanbulzemin-asistan.git"
BRANCH = "fix/iyilestirme-plani"


class ReleaseError(RuntimeError):
    pass


def read(path):
    return json.loads(path.read_bytes())


def approved_patch(job, trial, current):
    review = read(trial / "review.json")
    tests = read(trial / "tests.json")
    patch = (trial / "candidate.patch").read_bytes()
    if not (job["state"] == "approved" and job.get("tests_passed") is True
            and tests.get("ok") is True and review.get("approved") is True
            and review.get("explanation", "").strip() and patch
            and patch == current.encode("utf-8")
            and hashlib.sha256(patch).hexdigest() == job.get("approved_digest")):
        raise ReleaseError("Şef onayı, test veya yama doğrulanamadı.")
    return patch


def repo_command(home, git, index):
    keys = (home / "publisher").as_posix()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_INDEX_FILE": str(index),
           "GIT_SSH_COMMAND": "C:/Windows/System32/OpenSSH/ssh.exe -F none -o BatchMode=yes "
           "-o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=12 "
           f"-o UserKnownHostsFile='{keys}/known_hosts' -i '{keys}/github_istanbulzemin'"}
    def run(*args, data=None):
        result = subprocess.run([str(git), "--git-dir=" + str(home / "upstream.git"),
                                 "-c", "user.name=Yakup Review", "-c", "user.email=review@yakup.local",
                                 *args], input=data, capture_output=True, timeout=150, env=env)
        if result.returncode:
            raise ReleaseError("Git işlemi tamamlanamadı (" + args[0] + ").")
        return result.stdout.decode("utf8").strip()
    return run


def prepare(run, parent, patch, job):
    if not re.fullmatch("[0-9a-f]{40}", parent) or not re.fullmatch(r"[0-9-]+", job["id"]):
        raise ReleaseError("Geçersiz sürüm kaydı.")
    run("read-tree", parent)
    run("apply", "--cached", "--whitespace=nowarn", "-", data=patch)
    names = run("diff", "--cached", "--name-only", parent).splitlines()
    if not names or any(not re.fullmatch(r"(?:(?:views|services|models|viewmodels|workers)/[\w./-]+\.(?:py|html|css|js)|tests/test_[\w-]+\.py|main\.py)", n)
                        or n in ("services/development_center.py", "services/improvement_service.py")
                        for n in names):
        raise ReleaseError("Yama otomatik yayın kapsamı dışında dosya içeriyor.")
    title = "Otomatik -live- " + job["id"] + " şef onaylı düzeltme"
    return run("commit-tree", run("write-tree"), "-p", parent, "-m", title,
               "-m", "Approved-Patch: " + job["approved_digest"])


def wait_live(state, target, timeout=360):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            live = read(state)
            if live.get("target_sha") == target and live.get("last_status") in (
                    "rolled_back", "dirty_working_tree", "stop_failed"):
                raise ReleaseError("Yakup güncellemeyi uygulayamadı. Yayın kaydını kontrol edin.")
            if live.get("current_sha") == target and live.get("last_status") in ("updated", "up_to_date"):
                with urlopen("http://127.0.0.1/api/status", timeout=5) as response:
                    if response.status == 200:
                        return
        except (OSError, ValueError):
            pass
        time.sleep(5)
    raise ReleaseError("Yakup sürümü veya sağlık kontrolü doğrulanamadı.")


def release(home, git, job, folder, parent, current, persist):
    trial = folder / f"attempt-{job['attempts']}"
    patch = approved_patch(job, trial, current)
    state = home.parent / "logs/live-state.json"
    with tempfile.TemporaryDirectory(dir=home) as temp:
        run = repo_command(home, git, Path(temp) / "index")
        run("fetch", "-q", REMOTE, BRANCH)
        tip = run("rev-parse", "FETCH_HEAD")
        target = job.get("release_sha")
        if not target:
            if tip != parent or read(state).get("current_sha") != parent:
                raise ReleaseError("Kaynak sürümü değişti. Yama yeniden test ve onay gerektiriyor.")
            target = prepare(run, parent, patch, job)
            job.update(release_sha=target, release_status="publishing")
            persist()
        if tip == parent:
            run("push", REMOTE, target + ":refs/heads/" + BRANCH)
        elif tip != target:
            raise ReleaseError("GitHub sürümü değişti. Otomatik yayın durduruldu.")
    wait_live(state, target)
    job.update(release_status="live")
    job.pop("release_error", None)
    persist()
