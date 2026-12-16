"""Administrator view of local review reports and the three fixed Windows tasks."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict

from services.improvement_service import IST, save, settings, storage

TASKS = {"manual": "Istanbulzemin-ReviewNow", "night": "Istanbulzemin-Nightly",
         "legacy": "Istanbulzemin-ReviewNow-1216"}
GUARD = Lock()
JOB = re.compile(r"\d{4}-\d\d-\d\d-\d{4,8}-\d{4,8}")
DAY = re.compile(r"\d{4}-\d\d-\d\d")


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "pause", "resume", "stop"]


def read(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default


def dev_root(database):
    return Path(database).resolve().parent.parent / "development"


def task_state(database):
    if os.name != "nt" or not (storage(database) / "controller.ready").is_file():
        return None
    script = "$ErrorActionPreference='Stop';$s=New-Object -ComObject Schedule.Service;$s.Connect();$f=$s.GetFolder('\\');"
    script += "foreach($n in @(" + ",".join("'" + n + "'" for n in TASKS.values()) + "))" + (
        "{try{$t=$f.GetTask($n);if($t.State -in 2,4){$n}elseif($t.Enabled){'ready:'+$n}}catch{}}")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, timeout=6, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    lines = result.stdout.decode("ascii", errors="ignore").splitlines()
    if not any(line.endswith(TASKS["manual"]) for line in lines):
        return None
    return [key for key, name in TASKS.items() if name in lines]


def task_command(task, verb):
    subprocess.run(["schtasks.exe", verb, "/TN", TASKS[task]], capture_output=True, check=True,
                   timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)


def control(database, action):
    with GUARD:
        running = task_state(database)
        if running is None:
            raise ValueError("Sunucuda görev denetimi hazır değil.")
        path = storage(database) / "control.json"
        old = read(path, {})
        today = str(datetime.now(IST).date())
        paused = old.get("action") == "pause"
        if action in {"start", "resume"}:
            if running:
                raise ValueError("Bir çalışma zaten sürüyor.")
            if settings(database).mode == "off":
                raise ValueError("Önce geliştirme ayarlarından çalışma modunu açın.")
            until = read(storage(database) / "latest.json", {}).get("next_run")
            if action == "start" and until and datetime.now(IST) < datetime.fromisoformat(until):
                raise ValueError("Bekleme süresi henüz dolmadı.")
            if (action == "resume") != paused:
                raise ValueError("Durum değişti. Ekranı yenileyin.")
        elif not running and not (paused and action == "stop") and not (
                action == "pause" and read(storage(database) / "latest.json", {}).get("next_run")):
            raise ValueError("Çalışan görev yok.")
        save(path, {"action": action, "day": today, "at": datetime.now(IST).isoformat()})
        try:
            if action in {"start", "resume"}:
                task_command("manual", "/Run")
            elif "legacy" in running:
                # The v60 daytime process cannot read control.json. Its saved queue survives.
                task_command("legacy", "/End")
        except Exception:
            save(path, old)
            raise
        return {"action": action}


def history(root):
    if not root.is_dir():
        return []
    return sorted((p.stem[7:] for p in root.glob("report-*.json") if DAY.fullmatch(p.stem[7:])), reverse=True)


def snapshot(database, day=None):
    root = dev_root(database)
    directory = storage(database)
    days = history(root)
    if day is not None and day not in days:
        raise LookupError("Rapor bulunamadı.")
    report = read(root / f"report-{day}.json" if day else directory / "latest.json", {})
    state = read(directory / "control.json", {})
    if state.get("action") == "stop" and state.get("day") != str(datetime.now(IST).date()):
        state = {}
    try:
        running = None if day else task_state(database)
    except (OSError, subprocess.SubprocessError):
        running = None
    cfg = settings(database)
    issues = report.get("issues", [])
    active = next((j for j in issues if j.get("state") in ("working", "reviewing", "diagnosing", "testing")), None)
    scanned, total = report.get("processed"), report.get("total", report.get("sessions"))
    phase = report.get("phase") or ("inventory" if total and (scanned or 0) < total else "planning")
    return {"history": days, "day": report.get("day"), "status": report.get("status", "empty"),
            "phase": phase, "updated": report.get("updated"), "scanned": scanned, "total": total,
            "round_approved": report.get("round_approved", min(2, sum(j["state"] == "approved" for j in issues))), "next_run": report.get("next_run"),
            "wait_reason": report.get("wait_reason"), "scan_after": report.get("scan_after"),
            "active": active and active["id"], "running": running, "control": state.get("action"),
            "chief": report.get("fallback_used") or report.get("model") or cfg.model,
            "fallback": report.get("fallback_used"), "worker": "gemini-4-hydrogen-high",
            "quota": read(directory / "quota.json", {}), "mode": cfg.mode, "hour": cfg.hour,
            "issues": issues, "limitations": report.get("limitations", []), "run_error": report.get("error"),
            "reason": report.get("reason"), "manual": report.get("manual")}


def inspect_attempt(database, job_id, attempt):
    if not JOB.fullmatch(job_id) or not 1 <= attempt <= 100000:
        raise LookupError("Geçersiz iş veya deneme.")
    root = dev_root(database)
    batch = job_id.rsplit("-", 1)[0]
    queue = read(root / "state.json", {})
    if not any(job.get("id") == job_id and job.get("attempts", 0) >= attempt
               for group in queue.get("batches", []) if group["id"] == batch for job in group["issues"]):
        raise LookupError("Deneme bulunamadı.")
    directory = root / "batches" / batch / job_id / f"attempt-{attempt}"
    def artifact(name):
        file = directory / name
        if file.resolve() != file.absolute() or not file.is_file():
            return ""
        with file.open("rb") as handle:
            return handle.read(350001).decode("utf8", errors="replace")
    def json_file(name):
        try:
            return json.loads(artifact(name) or "{}")
        except ValueError:
            return {}
    patch = artifact("candidate.patch")
    return {"patch": patch[:350000], "truncated": len(patch.encode()) > 350000, "tests": json_file("tests.json"),
            "worker": json_file("worker.json").get("report"), "review": json_file("review.json")}
