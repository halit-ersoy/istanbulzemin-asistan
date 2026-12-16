"""Shared policy and local, aggregate-only diagnostics for nightly experiments."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

IST = timezone(timedelta(hours=3))
KNOWN = frozenset(("validation_failed", "answer_partial", "answer_failed", "tool_failed",
                   "stream_failed", "stream_interrupted", "wrong_document", "wrong_value", "incomplete_answer"))


class ImprovementSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["off", "plan", "auto"] = "off"
    model: str = Field(default="", max_length=96, pattern=r"^([a-zA-Z0-9][a-zA-Z0-9._/-]*)?$")
    fallback: str = Field(default="", max_length=96, pattern=r"^([a-zA-Z0-9][a-zA-Z0-9._/-]*)?$")
    effort: Literal["low", "medium", "high"] = "medium"
    hour: int = Field(default=1, ge=0, le=6)
    attempts: int = Field(default=2, ge=1, le=4)
    timeout: int = Field(default=3600, ge=30, le=3600)


def storage(database):
    return Path(database).resolve().parent / "nightly"


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(f.name, path)


def settings(database):
    path = storage(database) / "settings.json"
    return ImprovementSettings.model_validate_json(path.read_bytes()) if path.exists() else ImprovementSettings()


def daily_counts(database, day):
    start = datetime.combine(day, datetime.min.time(), IST).astimezone(timezone.utc)
    bounds = (start.isoformat(), (start + timedelta(days=1)).isoformat())
    counts = Counter()
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        for query in (
            "SELECT kind, count(*) FROM chat_incidents WHERE julianday(created_at) >= julianday(?) "
            "AND julianday(created_at) < julianday(?) GROUP BY kind",
            "SELECT category, count(*) FROM answer_issue_reports WHERE status='approved' "
            "AND julianday(reviewed_at) >= julianday(?) AND julianday(reviewed_at) < julianday(?) GROUP BY category",
        ):
            for kind, total in db.execute(query, bounds):
                counts[kind if kind in KNOWN else "other"] += total
    finally:
        db.close()
    return dict(counts.most_common())
