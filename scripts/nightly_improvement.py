"""Run periodically as the signed-in CLI user. Never write to the application checkout."""
import argparse
from datetime import datetime, timedelta
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import re
import subprocess
import sys
import tempfile

WORKER = Path(__file__).resolve().parents[1]
ROOT = WORKER
if (WORKER / "source.txt").exists():
    ROOT = Path((WORKER / "source.txt").read_text(encoding="utf-8").strip()).resolve()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(WORKER))
from scripts.nightly_checks import TARGETS, edit, slots
if ROOT == WORKER:
    from services.improvement_service import IST, daily_counts, save, settings, storage
else:
    sys.path.insert(0, str(WORKER / "services"))
    from improvement_service import IST, daily_counts, save, settings, storage

PLAN = {"type": "object", "properties": {"plan": {"type": "string"}}, "required": ["plan"]}
PATCH = {"type": "object", "properties": {"changes": {"type": "array", "items": {
    "type": "object", "properties": {"line": {"type": "integer"}, "pattern": {"type": "string"}},
    "required": ["line", "pattern"]}}}, "required": ["changes"]}


class ModelUnavailable(RuntimeError):
    pass


class LoginRequired(RuntimeError):
    pass


def executable():
    local = Path.home() / "AppData/Local/agy/bin/agy.exe"
    return str(local) if local.is_file() else (shutil.which("agy") or "agy")


def refresh(database):
    directory = storage(database)
    now = datetime.now(IST)
    cache = directory / "models.json"
    status = {"checked": now.isoformat(timespec="minutes")}
    if not cache.exists() or now.timestamp() - cache.stat().st_mtime > 86400:
        try:
            result = subprocess.run([executable(), "models"], capture_output=True, timeout=45, check=True)
            models = [line.split()[0] for line in result.stdout.decode().splitlines()
                      if "\t" in line and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,95}", line.split("\t")[0])]
            if models:
                save(cache, models)
            else:
                status["error"] = "model_list"
        except (OSError, subprocess.SubprocessError):
            status["error"] = "cli"
    save(directory / "worker.json", status)


def ask(config, prompt, schema):
    cli = executable()
    with tempfile.TemporaryDirectory() as tmp:
        schema_file = Path(tmp) / "schema.json"
        save(schema_file, schema)
        command = [str(cli), "--mode", "plan", "--disable-slash-commands",
                   "--output-format", "json", "--json-schema", str(schema_file),
                   "--print-timeout", f"{config.timeout}s"]
        if config.model:
            command += ["--model", config.model]
        if not config.model.endswith(("-low", "-medium", "-high", "-xhigh")):
            command += ["--effort", config.effort]
        result = subprocess.run(command + ["-p", "Use no tools. Work only with this synthetic input. " + prompt],
                                cwd=tmp, capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=config.timeout + 15)
        if result.returncode:
            detail = result.stderr.lower()
            if b"invalid model selection" in detail:
                raise ModelUnavailable()
            if b"authentication" in detail or b"sign in" in detail:
                raise LoginRequired()
            raise subprocess.CalledProcessError(result.returncode, ["agy"])
        response = json.loads(result.stdout)
        if response.get("status") != "SUCCESS":
            raise ValueError("CLI failed")
        return response["structured_output"]


def probe(target, changes):
    result = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("nightly_checks.py")), target],
                            input=json.dumps(changes).encode(), capture_output=True, timeout=15, check=True)
    return json.loads(result.stdout)


def improved(before, after):
    return (before.keys() == after.keys() and all(after[k] for k in before if before[k])
            and sum(after.values()) > sum(before.values()))


def run(database, day, config, folder):
    counts = daily_counts(database, day)
    folder.mkdir(parents=True, exist_ok=True)
    report = {"day": str(day), "counts": counts, "mode": config.mode, "model": config.model,
              "status": "planning", "experiments": {}}
    def publish():
        save(folder / "report.json", report)
        save(storage(database) / "latest.json", report)

    active = config

    def request(prompt, schema):
        nonlocal active
        try:
            return ask(active, prompt, schema)
        except (ModelUnavailable, subprocess.SubprocessError, ValueError):
            if not active.fallback or active.fallback == active.model:
                raise
            active = active.model_copy(update={"model": active.fallback, "fallback": ""})
            report["fallback_used"] = active.model
            publish()
            return ask(active, prompt, schema)

    publish()
    try:
        tasks = {}
        for target, kinds in (("numbers", ("validation_failed", "wrong_value")),
                              ("references", ("wrong_document",))):
            if not any(counts.get(k) for k in kinds):
                continue
            path = ROOT / TARGETS[target]
            source = path.read_text(encoding="utf-8")
            before = probe(target, [])
            failed = [key for key, ok in before.items() if not ok]
            entry = {"passed": sum(before.values()), "total": len(before), "failed": failed,
                     "state": "not_reproduced", "attempts": 0}
            report["experiments"][target] = entry
            if not failed:
                continue
            context = json.dumps({"target": target, "patterns_by_line": {
                line: node.value for line, node in slots(target, source).items()}, "failed_checks": failed},
                ensure_ascii=False)
            plan = request("Write a brief Turkish repair plan for Python regex literals. "
                       "Do not claim a production root cause. " + context, PLAN)["plan"].strip()[:1600]
            if not plan:
                raise ValueError("empty plan")
            entry.update(plan=plan, state="planned")
            tasks[target] = (source, before, context)
            publish()
        unresolved = dict(counts)
        if "numbers" in tasks:
            for key in ("validation_failed", "wrong_value"):
                unresolved.pop(key, None)
        if "references" in tasks:
            unresolved.pop("wrong_document", None)
        if unresolved:
            report["diagnosis"] = request("Write a short Turkish investigation plan for these aggregate "
                                      "error counts. No synthetic test reproduced the issue. Do not infer a cause. "
                                      + json.dumps(unresolved), PLAN)["plan"][:1600]
        save(folder / "plan.json", report)
        if config.mode == "auto":
            report["status"] = "testing"
            publish()
            remaining = config.attempts
            for target, (source, before, context) in tasks.items():
                entry = report["experiments"][target]
                feedback = ""
                for attempt in range(1, remaining + 1):
                    remaining -= 1
                    entry.update(attempts=attempt, state="rejected")
                    if (ROOT / TARGETS[target]).read_text(encoding="utf-8") != source:
                        raise RuntimeError("checkout changed")
                    try:
                        entry.pop("error", None)
                        changes = request("Implement this plan by replacing 1-4 Python regex literals. "
                                      "Return complete pattern strings without Python quotes or r prefix. "
                                      + context + " Plan: " + entry["plan"] + feedback, PATCH)["changes"]
                        candidate = edit(target, source, changes)
                        after = probe(target, changes)
                        entry["after"] = sum(after.values())
                        if not improved(before, after):
                            feedback = " Previous attempt rejected. Still failing: " + json.dumps(
                                [k for k, ok in after.items() if not ok])
                            continue
                        if (ROOT / TARGETS[target]).read_text(encoding="utf-8") != source:
                            raise RuntimeError("checkout changed")
                        name = TARGETS[target]
                        patch = "".join(difflib.unified_diff(source.splitlines(True), candidate.splitlines(True),
                                                             "a/" + name, "b/" + name))
                        (folder / (target + ".patch")).write_text(patch, encoding="utf-8", newline="\n")
                        entry.update(state="review", sha256=hashlib.sha256(source.encode()).hexdigest())
                        break
                    except (ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                        entry["error"] = type(exc).__name__
                        feedback = " Invalid previous response or timeout. Simplify expressions."
                    finally:
                        publish()
        report["status"] = "complete" if tasks else "no_reproduction" if counts else "no_incidents"
    except Exception as exc:
        report.update(status="failed", error=type(exc).__name__)
        raise
    finally:
        publish()
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True, type=Path)
    args = parser.parse_args()
    refresh(args.database)
    config = settings(args.database)
    now = datetime.now(IST)
    if config.mode == "off" or not config.hour <= now.hour < 7:
        return
    day = now.date() - timedelta(days=1)
    folder = storage(args.database) / str(day)
    try:
        folder.mkdir(parents=True)
    except FileExistsError:
        return
    try:
        run(args.database, day, config, folder)
    except Exception as exc:
        save(folder / "failure.json", {"error": type(exc).__name__})
        raise


if __name__ == "__main__":
    main()
