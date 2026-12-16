"""Refresh the dashboard's usage snapshot under the worker's Windows identity."""
from datetime import datetime
from pathlib import Path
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


if __name__ == "__main__":
    target = storage(sys.argv[1]) / "quota.json"
    cli = Path.home() / "AppData/Local/agy/bin/agy.exe"
    try:
        usage = subprocess.run([str(cli), "usage"], capture_output=True, check=True, timeout=45)
        data = parse_usage(usage.stdout.decode("utf-8", errors="replace"))
    except (subprocess.SubprocessError, OSError):
        data = {}
    save(target, {**data, "checked": datetime.now(IST).isoformat(timespec="seconds")})
