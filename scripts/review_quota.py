"""Refresh the dashboard's usage snapshot under the worker's Windows identity."""
from datetime import datetime
from pathlib import Path
import json
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.improvement_service import IST, save, storage


def parse_usage(text):
    quota = {}
    for line in text.splitlines():
        row = re.split(r"\t+| {2,}", line.strip())
        if len(row) < 3 or not row[0].lower().startswith("gemini"):
            continue
        period = {"weekly limit remaining": "week", "five hour limit remaining": "hours"}.get(row[1].lower())
        if period and re.fullmatch(r"\d{1,3}%", row[2]) and int(row[2][:-1]) <= 100:
            quota[period] = {"left": int(row[2][:-1]), "reset": row[3] if len(row) > 3 else ""}
    return quota


def refresh(target, cli):
    now = datetime.now(IST).isoformat(timespec="seconds")
    error = "unavailable"
    try:
        usage = subprocess.run([str(cli), "usage"], capture_output=True, timeout=45)
        raw = (usage.stdout + b"\n" + usage.stderr).decode("utf-8", errors="replace")
        data = parse_usage(raw)
        if not usage.returncode and "hours" in data and "week" in data:
            save(target, {**data, "checked": now})
            return
        if "please sign in" in raw.lower():
            error = "login_required"
    except (subprocess.SubprocessError, OSError):
        pass
    try:
        previous = json.loads(target.read_bytes())
    except (OSError, ValueError):
        previous = {}
    cached = previous if "hours" in previous and "week" in previous else {}
    save(target, {**cached, "error": error, "attempted": now})


if __name__ == "__main__":
    refresh(storage(sys.argv[1]) / "quota.json", Path.home() / "AppData/Local/agy/bin/agy.exe")
