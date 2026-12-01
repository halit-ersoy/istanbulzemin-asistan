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
        from datetime import datetime, timezone
        from services.archive_watcher_service import ArchiveWatcherService

        paths = [Path(p) for p in target_dirs]
        for p in paths:
            if not self.engine.security_policy.is_path_allowed(p):
                raise PermissionError(f"Güvenlik politikası ihlali: '{p}' izin verilen kökler dışında.")

        watcher = ArchiveWatcherService(self.engine)
        watcher.ensure_roots_registered(paths)
        run = self.engine.catalog.create_archive_run(
            run_kind="initial_scan",
            roots=[str(p.resolve()) for p in paths],
            vector_profile_name=(getattr(self.engine, "runtime_profile", {}) or {}).get("profile_name"),
            vector_model=getattr(self.engine.ollama, "embedding_model", None),
            status="running",
        )
        run_id = str(run["run_id"])
        started_mono = __import__("time").monotonic()

        def _wrapped_progress(idx: int, total: int, record: Any) -> None:
            elapsed = max(0.01, __import__("time").monotonic() - started_mono)
            spd = round(idx / elapsed, 3) if idx > 0 else None
            rem = max(0, int(total) - int(idx))
            eta = round(rem / spd, 1) if (spd and spd > 0 and rem > 0) else (0.0 if rem == 0 else None)
            self.engine.catalog.update_archive_run(
                run_id,
                discovery_complete=1,
                discovered_files=int(total),
                total_files=int(total),
                processed_files=int(idx),
                current_file=getattr(record, "file_name", None),
                current_stage="done" if idx >= total else "extract",
                speed_files_per_sec=spd,
                eta_seconds=eta,
                eta_measured=bool(spd),
                eta_note=(f"~{int(eta)} sn" if eta is not None else "Ölçülüyor"),
            )
            watcher._bump_progress()
            if progress_callback is not None:
                progress_callback(idx, total, record)

        kwargs: dict[str, Any] = {"progress_callback": _wrapped_progress}
        if not use_remote_embeddings:
            kwargs["use_remote_embeddings"] = False
        report = self.engine.scan_and_index(paths, **kwargs)
        self.last_inventory = report
        now_iso = datetime.now(timezone.utc).isoformat()
        total = int(report.total_files)
        ready = sum(
            1
            for r in report.records
            if r.health_status.value in {"healthy", "partial_ocr"}
        )
        skipped = sum(
            1
            for r in report.records
            if r.health_status.value in {"unsupported", "empty"}
        )
        failed = sum(
            1
            for r in report.records
            if r.health_status.value in {"corrupted", "encrypted", "access_denied"}
        )
        walk_errors = list(getattr(report, "walk_errors", []) or [])
        failed_total = failed + len(walk_errors)
        has_partial_walk = len(walk_errors) > 0
        self.engine.catalog.update_archive_run(
            run_id,
            status="completed_with_errors" if failed_total > 0 else "completed",
            discovery_complete=1,
            discovered_files=total,
            total_files=total + len(walk_errors),
            processed_files=total + len(walk_errors),
            succeeded_files=ready,
            skipped_files=skipped,
            failed_files=failed_total,
            current_stage="partial_access" if has_partial_walk else "done",
            eta_note=(
                f"Eksik tarama ({len(walk_errors)} klasör/dosya erişim hatası; sağlam kayıtlar korundu)"
                if has_partial_walk
                else "Tamamlandı"
            ),
            error_message=walk_errors[0].get("error") if has_partial_walk else None,
            finished_at=now_iso,
        )
        for p in paths:
            sid = self.engine.catalog.resolve_source_id_for_path(p)
            if sid:
                if has_partial_walk:
                    self.engine.catalog.update_archive_source_state(
                        sid,
                        status="partial",
                        last_scan_at=now_iso,
                        last_error=f"Kısmi erişim hatası ({len(walk_errors)}): {walk_errors[0].get('error', '')}",
                    )
                else:
                    self.engine.catalog.update_archive_source_state(
                        sid,
                        status="online",
                        last_scan_at=now_iso,
                        last_success_scan_at=now_iso,
                        last_error=None,
                    )
        watcher._bump_progress()
        return self.format_inventory_summary(report)

    @staticmethod
    def format_inventory_summary(report: ArchiveInventoryReport) -> dict[str, Any]:
        walk_errors = list(getattr(report, "walk_errors", []) or [])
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
            "walk_error_count": len(walk_errors),
            "walk_errors": walk_errors,
            "partial_scan": len(walk_errors) > 0,
        }
