"""İstanbulzemin AI — Dosya Sistemi Keşfi ve Arşiv Envanteri Modeli (Faz 0).

Faz 0 görevleri:
- Yalnızca izin verilen dizinleri (SecurityPolicy) salt-okunur tarar.
- Gerçek arşivde dosya türlerini, boyutlarını ve dağılımlarını ölçer.
- Desteklenmeyen, şifreli, boş, taranmış (OCR bekleyen) veya bozuk dosyaları belirler.
- Dosya sürümleme için SHA-256 özeti üretir.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from models.extractor_model import ExtractorModel
from models.schemas import (
    ArchiveInventoryReport,
    ConfidentialityLevel,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    SecurityPolicy,
)


IGNORED_DIRS = {".git", ".venv", ".idea", "__pycache__", "node_modules", "$RECYCLE.BIN", "System Volume Information"}


class FilesystemModel:
    """Dosya keşfi, SHA-256 hesaplama ve Faz 0 arşiv envanteri çıkarıcı."""

    def __init__(
        self,
        security_policy: SecurityPolicy,
        extractor: Optional[ExtractorModel] = None,
    ) -> None:
        self.security_policy = security_policy
        self.extractor = extractor or ExtractorModel()

    @staticmethod
    def compute_sha256(file_path: Path, max_bytes: Optional[int] = None) -> Optional[str]:
        """Dosyanın SHA-256 özetini bellek dostu bloklarla hesaplar."""
        hasher = hashlib.sha256()
        read_total = 0
        try:
            with file_path.open("rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    read_total += len(chunk)
                    if max_bytes and read_total >= max_bytes:
                        break
            return hasher.hexdigest()
        except OSError:
            return None

    def inspect_file(self, file_path: Path, deep_check: bool = True) -> FileInventoryRecord:
        """Tek bir dosyanın envanter, sağlık ve gizlilik kaydını oluşturur."""
        resolved = file_path.resolve()
        if not self.security_policy.is_path_allowed(resolved):
            raise PermissionError(f"Güvenlik politikası ihlali: '{resolved}' izin verilen dizinler dışında.")

        ext = resolved.suffix.lower()
        category = self.extractor.categorize_extension(ext)

        try:
            stat = resolved.stat()
            size_bytes = stat.st_size
            mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        except PermissionError:
            return FileInventoryRecord(
                path=str(resolved),
                name=resolved.name,
                extension=ext,
                category=category,
                size_bytes=0,
                modified_at="",
                sha256=None,
                health_status=FileHealthStatus.ACCESS_DENIED,
                confidentiality=ConfidentialityLevel.INTERNAL,
                status_detail="Dosya stat/okuma izni reddedildi.",
            )
        except OSError as exc:
            return FileInventoryRecord(
                path=str(resolved),
                name=resolved.name,
                extension=ext,
                category=category,
                size_bytes=0,
                modified_at="",
                sha256=None,
                health_status=FileHealthStatus.ACCESS_DENIED,
                confidentiality=ConfidentialityLevel.INTERNAL,
                status_detail=f"OS hatası: {exc}",
            )

        if size_bytes > self.security_policy.max_file_size_mb * 1024 * 1024:
            return FileInventoryRecord(
                path=str(resolved), name=resolved.name, extension=ext, category=category,
                size_bytes=size_bytes, modified_at=mtime, sha256=None,
                health_status=FileHealthStatus.UNSUPPORTED,
                confidentiality=self.security_policy.classify_confidentiality(resolved),
                status_detail=f"Dosya boyutu {self.security_policy.max_file_size_mb} MB işleme sınırını aşıyor.",
            )
        sha256 = self.compute_sha256(resolved) if size_bytes > 0 else hashlib.sha256(b"").hexdigest()

        if size_bytes == 0:
            confidentiality = self.security_policy.classify_confidentiality(resolved, "")
            return FileInventoryRecord(
                path=str(resolved),
                name=resolved.name,
                extension=ext,
                category=category,
                size_bytes=0,
                modified_at=mtime,
                sha256=sha256,
                health_status=FileHealthStatus.EMPTY,
                confidentiality=confidentiality,
                status_detail="Dosya 0 bayt (boş).",
            )

        if category == FileCategory.UNSUPPORTED:
            confidentiality = self.security_policy.classify_confidentiality(resolved, "")
            return FileInventoryRecord(
                path=str(resolved),
                name=resolved.name,
                extension=ext,
                category=category,
                size_bytes=size_bytes,
                modified_at=mtime,
                sha256=sha256,
                health_status=FileHealthStatus.UNSUPPORTED,
                confidentiality=confidentiality,
                status_detail=f"Desteklenmeyen dosya uzantısı: {ext or '(uzantısız)'}",
            )

        if not deep_check:
            confidentiality = self.security_policy.classify_confidentiality(resolved, "")
            return FileInventoryRecord(
                path=str(resolved),
                name=resolved.name,
                extension=ext,
                category=category,
                size_bytes=size_bytes,
                modified_at=mtime,
                sha256=sha256,
                health_status=FileHealthStatus.HEALTHY,
                confidentiality=confidentiality,
                status_detail="Hızlı tarama tamamlandı.",
            )

        extraction = self.extractor.extract(resolved)
        confidentiality = self.security_policy.classify_confidentiality(resolved, extraction.full_text)
        return FileInventoryRecord(
            path=str(resolved),
            name=resolved.name,
            extension=ext,
            category=category,
            size_bytes=size_bytes,
            modified_at=mtime,
            sha256=sha256,
            health_status=extraction.health_status,
            confidentiality=confidentiality,
            status_detail=extraction.status_detail,
            page_or_sheet_count=extraction.page_or_sheet_count,
        )

    def scan_archive(self, root_paths: list[Path], deep_check: bool = True) -> ArchiveInventoryReport:
        """Verilen kök dizinleri tarar ve kapsamlı Faz 0 Arşiv Envanteri Raporu üretir."""
        report = ArchiveInventoryReport(
            root_paths=[str(p.resolve()) for p in root_paths],
            scanned_at=datetime.now(timezone.utc).isoformat(),
        )

        seen_paths = set()
        def _record_walk_error(error: OSError) -> None:
            err_path = getattr(error, "filename", None) or ""
            report.walk_errors.append({
                "path": str(err_path),
                "error": str(error),
                "stage": "walk",
            })

        for root in root_paths:
            resolved_root = root.resolve()
            if not self.security_policy.is_path_allowed(resolved_root):
                raise PermissionError(
                    f"Güvenlik politikası ihlali: '{resolved_root}' taranmasına izin verilmiyor."
                )
            if not resolved_root.is_dir():
                raise ValueError(f"Arşiv klasörü bulunamadı veya dizin değil: {resolved_root}")

            for dirpath, dirnames, filenames in os.walk(resolved_root, onerror=_record_walk_error):
                dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    try:
                        resolved_fpath = fpath.resolve()
                    except OSError as res_exc:
                        report.walk_errors.append({"path": str(fpath), "error": str(res_exc), "stage": "stat"})
                        continue
                    if resolved_fpath in seen_paths:
                        continue
                    seen_paths.add(resolved_fpath)
                    record = self.inspect_file(fpath, deep_check=deep_check)
                    self._accumulate_record(report, record)

        return report

    @staticmethod
    def _accumulate_record(report: ArchiveInventoryReport, record: FileInventoryRecord) -> None:
        report.records.append(record)
        report.total_files += 1
        report.total_size_bytes += record.size_bytes

        cat_key = record.category.value
        report.by_category[cat_key] = report.by_category.get(cat_key, 0) + 1
        report.size_by_category[cat_key] = report.size_by_category.get(cat_key, 0) + record.size_bytes

        ext_key = record.extension or "(none)"
        report.by_extension[ext_key] = report.by_extension.get(ext_key, 0) + 1

        status_key = record.health_status.value
        report.by_health_status[status_key] = report.by_health_status.get(status_key, 0) + 1

        if record.health_status != FileHealthStatus.HEALTHY:
            report.problematic_files.append(record)
