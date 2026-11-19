"""İstanbulzemin AI — Arşiv Tarama ve Envanter ViewModel'i (Faz 0)."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from models.engine_model import EngineModel
from models.schemas import ArchiveInventoryReport


class ScanViewModel:
    """Arayüz (Web/CLI) ile belge tarama ve arşiv envanteri motoru arasındaki MVVM köprüsü."""

    def __init__(self, engine: EngineModel) -> None:
        self.engine = engine
        self.last_inventory: ArchiveInventoryReport | None = None

    def run_archive_scan(
        self,
        target_dirs: list[str | Path],
        progress_callback: Any = None,
        use_remote_embeddings: bool = True,
    ) -> dict[str, Any]:
        paths = [Path(p) for p in target_dirs]
        kwargs: dict[str, Any] = {}
        if progress_callback is not None:
            kwargs["progress_callback"] = progress_callback
        if not use_remote_embeddings:
            kwargs["use_remote_embeddings"] = False
        report = self.engine.scan_and_index(paths, **kwargs)
        self.last_inventory = report
        return self.format_inventory_summary(report)

    @staticmethod
    def format_inventory_summary(report: ArchiveInventoryReport) -> dict[str, Any]:
        return {
            "scanned_at": report.scanned_at,
            "root_paths": report.root_paths,
            "total_files": report.total_files,
            "total_size_bytes": report.total_size_bytes,
            "supported_accessible_ratio": round(report.supported_accessible_ratio, 4),
            "by_category": report.by_category,
            "size_by_category": report.size_by_category,
            "by_extension": report.by_extension,
            "by_health_status": report.by_health_status,
            "problematic_file_count": len(report.problematic_files),
            "problematic_files": [asdict(r) for r in report.problematic_files],
        }
