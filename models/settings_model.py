"""Shared, explicit local configuration for web and CLI entry points."""
import json
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def archive_roots() -> list[Path]:
    configured = os.getenv("ISTANBULZEMIN_ARCHIVE_ROOTS")
    if configured is not None:
        paths = [p.strip() for p in configured.split(";") if p.strip()]
    else:
        config = PROJECT_ROOT / "archive-roots.json"
        paths = json.loads(config.read_text(encoding="utf-8")) if config.exists() else ["data"]
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise ValueError("archive-roots.json bir klasör yolları listesi olmalıdır.")
    return [(Path(p) if Path(p).is_absolute() else PROJECT_ROOT / p).resolve() for p in paths]
