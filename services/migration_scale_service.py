"""İstanbulzemin AI — İş Paketi 7: 400 GB'a Geçiş, Kapasite Planı, Ayrı İş Kuyrukları & Geri Yükleme Doğrulama Servisi (§13).

Kapsanan Yetenekler (§13.1 – §13.10):
1. 3 GB pilot içerik ve kurtarma özeti (`summarize_pilot_baseline`).
2. Dosya türleri, OCR oranı, ortalama sayfa sayısı, parça yoğunluğu ve donanım telemetrisi (`collect_hardware_snapshot`, `profile_archive_workload`).
3. Temsilî alt kümelerde kademeli ölçekleme ve ölçüme dayalı 400 GB kapasite projeksiyonu (`project_400gb_capacity`, `run_progressive_subset_benchmarks`).
4. Tarama (`scan`), OCR (`ocr`), vektör (`embedding`) ve derin analiz (`enrichment`) için ayrı iş kuyruğu bütçeleri (`QueueStageBudgets`) + disk/RAM sınır koruması.
5. Eşzamanlı kullanıcı sorgusu + arka plan indeksleme gecikme/kilitlenme/hata ölçümü (`measure_concurrent_query_during_indexing`).
6. Süreç kesintisi, model kaybı, disk sınırı ve bozuk dosya senaryolarında güvenli durma ve yeniden başlatma.
7. Ayrı ortama atomik yedek geri yükleme provası + SQLite/Qdrant eşleşmesi + aynı örnek sorularla cevap/hesap doğrulama (`verify_isolated_restore_equivalence`).
8. Kaynak sürümü değiştiğinde artımlı delta analizi (`analyze_incremental_version_delta`): yalnızca değişen belge sürümünün yenilenmesi.
9. Geçiş defteri (`migration_ledger`) ile veri, model, embedding ve indeks sürümlerinin + geri dönüş adımlarının kaydı.
10. 400 GB alımı için ölçülmüş partiler halinde kapsam, başarısız/eksik dosya ve kaynak kullanım raporu (`run_staged_batch_ingestion`).
"""

from __future__ import annotations

import ctypes
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import threading
import time
import tracemalloc
from typing import Any, Callable, Optional, Sequence
import uuid

from models.catalog_model import CatalogModel
from models.extractor_model import ExtractorModel
from models.filesystem_model import FilesystemModel
from models.schemas import (
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    JobStatus,
    JobType,
    ProcessingJobRecord,
    SecurityPolicy,
)
from services.backup_service import BackupService
from services.document_structure_service import DocumentStructureService
from services.ingestion_service import IngestionService, PIPELINE_VERSION
from services.pilot_audit_service import audit_pilot_catalog
from services.vector_store_service import VectorStoreService, sync_catalog_vectors


@dataclass
class QueueStageBudgets:
    """§13.4: Tarama, OCR, embedding ve anlamlandırma için ayrı iş kuyruğu/kaynak bütçeleri."""
    scan_max_files_per_batch: int = 250
    scan_max_mb_per_batch: float = 512.0
    ocr_max_files_per_batch: int = 80
    ocr_max_pages_per_batch: int = 500
    embedding_batch_size: int = 32
    embedding_max_points_per_batch: int = 5000
    enrichment_max_jobs_per_batch: int = 100
    enrichment_max_seconds: Optional[float] = 60.0
    enrichment_job_types: list[str] = field(
        default_factory=lambda: [JobType.SECTION_PROFILE.value, JobType.DOCUMENT_PROFILE.value]
    )
    min_free_disk_mb: float = 512.0
    max_memory_mb: Optional[float] = None


def _read_process_rss_mb() -> Optional[float]:
    """Saf Python / ctypes ile geçerli süreç bellek kullanımını (RSS MB) okur."""
    if os.name == "nt":
        try:
            class _ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            handle = k32.GetCurrentProcess()
            get_mem = getattr(k32, "K32GetProcessMemoryInfo", None)
            if get_mem is None:
                psapi = ctypes.WinDLL("psapi")
                get_mem = psapi.GetProcessMemoryInfo
            get_mem.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            get_mem.restype = ctypes.c_int
            if get_mem(handle, ctypes.byref(counters), counters.cb):
                return round(float(counters.WorkingSetSize) / (1024 * 1024), 2)
        except Exception:
            pass
    else:
        status_path = Path("/proc/self/status")
        if status_path.exists():
            try:
                for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        return round(kb / 1024.0, 2)
            except Exception:
                pass
    return None


def _read_system_ram_mb() -> tuple[Optional[float], Optional[float]]:
    """Sistem toplam ve kullanılabilir fiziksel RAM miktarını (MB) döner."""
    if os.name == "nt":
        try:
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_mb = round(float(stat.ullTotalPhys) / (1024 * 1024), 1)
                avail_mb = round(float(stat.ullAvailPhys) / (1024 * 1024), 1)
                return total_mb, avail_mb
        except Exception:
            pass
    else:
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            try:
                vals: dict[str, int] = {}
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ":" in line:
                        k, rest = line.split(":", 1)
                        parts = rest.strip().split()
                        if parts and parts[0].isdigit():
                            vals[k] = int(parts[0])
                total = vals.get("MemTotal")
                avail = vals.get("MemAvailable", vals.get("MemFree"))
                if total is not None and avail is not None:
                    return round(total / 1024.0, 1), round(avail / 1024.0, 1)
            except Exception:
                pass
    return None, None


def collect_hardware_snapshot(target_path: Optional[Path | str] = None) -> dict[str, Any]:
    """§13.2: Donanım (CPU, RAM, süreç RSS, hedef disk boş/toplam alan) anlık görüntüsünü ölçer."""
    probe_path = Path(target_path).resolve() if target_path else Path.cwd().resolve()
    while not probe_path.exists() and probe_path.parent != probe_path:
        probe_path = probe_path.parent
    disk_total_gb: Optional[float] = None
    disk_used_gb: Optional[float] = None
    disk_free_gb: Optional[float] = None
    disk_free_mb: Optional[float] = None
    try:
        usage = shutil.disk_usage(probe_path)
        disk_total_gb = round(usage.total / (1024**3), 2)
        disk_used_gb = round(usage.used / (1024**3), 2)
        disk_free_gb = round(usage.free / (1024**3), 2)
        disk_free_mb = round(usage.free / (1024**2), 1)
    except OSError:
        pass

    total_ram_mb, avail_ram_mb = _read_system_ram_mb()
    ram_used_percent: Optional[float] = None
    if total_ram_mb and avail_ram_mb is not None and total_ram_mb > 0:
        ram_used_percent = round(((total_ram_mb - avail_ram_mb) / total_ram_mb) * 100.0, 1)

    return {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count() or 1,
        "total_ram_mb": total_ram_mb,
        "available_ram_mb": avail_ram_mb,
        "ram_used_percent": ram_used_percent,
        "process_rss_mb": _read_process_rss_mb(),
        "disk_path": str(probe_path),
        "disk_total_gb": disk_total_gb,
        "disk_used_gb": disk_used_gb,
        "disk_free_gb": disk_free_gb,
        "disk_free_mb": disk_free_mb,
    }


def summarize_pilot_baseline(audit_report: dict[str, Any] | Path | str) -> dict[str, Any]:
    """§13.1: 3 GB pilot denetim raporundan içerik doğruluğu ve geçiş hazırlık özetini çıkarır."""
    if isinstance(audit_report, (str, Path)):
        raw = json.loads(Path(audit_report).read_text(encoding="utf-8"))
    else:
        raw = dict(audit_report)

    pilot = raw.get("pilot_3gb") if "pilot_3gb" in raw else raw
    docs = pilot.get("documents") or {}
    health = docs.get("health_status") or {}
    categories = docs.get("categories") or {}
    versions = pilot.get("versions_and_extractions") or {}
    jobs = pilot.get("processing_jobs") or {}
    active_queue = jobs.get("active_queue") or {}
    qdrant_parity = pilot.get("qdrant_parity") or {}
    qdrant_info = pilot.get("qdrant") or {}
    fts_bench = raw.get("pilot_fts_benchmark") or {}
    archive_roots = pilot.get("archive_roots") or []

    total_docs = int(docs.get("total") or 0)
    indexed_docs = int(docs.get("indexed") or 0)
    partial_ocr = int(health.get("partial_ocr") or 0)
    image_count = int(categories.get("image") or 0)
    ocr_candidates = partial_ocr + image_count
    ocr_ratio = round(ocr_candidates / max(1, total_docs), 4) if total_docs else 0.0

    source_gb = round(
        sum(float(r.get("total_gb") or 0.0) for r in archive_roots),
        4,
    )
    qdrant_mb = round(
        sum(float(c.get("storage_size_mb") or 0.0) for c in (qdrant_info.get("collections") or [])),
        2,
    )

    return {
        "audited_at": pilot.get("audited_at"),
        "read_only": bool(pilot.get("read_only", True)),
        "sqlite_path": pilot.get("sqlite_path"),
        "sqlite_size_mb": float(pilot.get("sqlite_size_mb") or 0.0),
        "qdrant_size_mb": qdrant_mb,
        "source_total_gb": source_gb,
        "total_documents": total_docs,
        "indexed_documents": indexed_docs,
        "indexed_coverage_ratio": round(indexed_docs / max(1, total_docs), 4) if total_docs else 0.0,
        "health_breakdown": dict(health),
        "category_breakdown": dict(categories),
        "ocr_candidates_count": ocr_candidates,
        "ocr_ratio": ocr_ratio,
        "sections_active": int(versions.get("sections_active") or 0),
        "chunks_active": int(versions.get("chunks_active") or 0),
        "cells_total": int(versions.get("cells_total") or 0),
        "orphan_chunks_count": int(versions.get("orphan_chunks_count") or 0),
        "qdrant_parity_ok": bool(qdrant_parity.get("parity_ok", False)),
        "qdrant_total_points": int(qdrant_parity.get("qdrant_total") or 0),
        "pending_enrichment_jobs": int(active_queue.get("pending") or 0),
        "failed_jobs": int(active_queue.get("failed") or 0),
        "deep_analysis_complete": bool((pilot.get("profile_cards") or {}).get("deep_analysis_complete", False)),
        "fts_p50_latency_ms": fts_bench.get("p50_latency_ms"),
        "fts_p95_latency_ms": fts_bench.get("p95_latency_ms"),
        "ollama_ready": bool((pilot.get("ollama") or {}).get("ready", False)),
    }


def profile_archive_workload(
    records: Sequence[FileInventoryRecord],
    catalog: Optional[CatalogModel] = None,
    disk_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """§13.2: Dosya türleri, OCR oranı, ortalama sayfa sayısı, parça yoğunluğu ve donanım profilini çıkarır.

    Ham GB değerini tek başına iş yükü ölçüsü saymaz; OCR adayı oranı, sayfa ve hücre yoğunluğunu ayırır.
    """
    by_category: dict[str, int] = {}
    size_by_category: dict[str, int] = {}
    by_extension: dict[str, int] = {}
    by_health: dict[str, int] = {}
    total_bytes = 0
    page_counts: list[int] = []
    ocr_candidates = 0

    for rec in records:
        cat = rec.category.value if hasattr(rec.category, "value") else str(rec.category)
        hl = rec.health_status.value if hasattr(rec.health_status, "value") else str(rec.health_status)
        ext = (rec.extension or "(yok)").lower()
        by_category[cat] = by_category.get(cat, 0) + 1
        size_by_category[cat] = size_by_category.get(cat, 0) + int(rec.size_bytes or 0)
        by_extension[ext] = by_extension.get(ext, 0) + 1
        by_health[hl] = by_health.get(hl, 0) + 1
        total_bytes += int(rec.size_bytes or 0)
        if int(rec.page_or_sheet_count or 0) > 0:
            page_counts.append(int(rec.page_or_sheet_count))
        if hl == FileHealthStatus.PARTIAL_NEEDS_OCR.value or cat == FileCategory.IMAGE.value:
            ocr_candidates += 1

    total_files = len(records)
    total_pages = sum(page_counts)
    avg_pages = round(total_pages / len(page_counts), 2) if page_counts else 0.0
    max_pages = max(page_counts) if page_counts else 0
    ocr_ratio = round(ocr_candidates / max(1, total_files), 4) if total_files else 0.0

    chunk_density: dict[str, Any] = {
        "total_chunks": 0,
        "total_cells": 0,
        "avg_chunks_per_doc": 0.0,
        "avg_chunks_per_page": 0.0,
    }
    if catalog is not None:
        stats = catalog.get_catalog_stats()
        active_chunks = int(stats.get("active_chunks") or stats.get("total_chunks") or 0)
        active_cells = int(stats.get("active_cells") or stats.get("total_cells") or 0)
        indexed_docs = int(stats.get("indexed_documents") or 0)
        # Prefer catalog page counts if record page counts weren't populated during pre-scan
        if total_pages == 0:
            row = catalog._conn.execute(
                "SELECT COALESCE(SUM(page_or_sheet_count), 0), COALESCE(MAX(page_or_sheet_count), 0), "
                "COUNT(CASE WHEN page_or_sheet_count > 0 THEN 1 END) FROM documents WHERE is_deleted = 0"
            ).fetchone()
            if row and int(row[0] or 0) > 0:
                total_pages = int(row[0])
                max_pages = int(row[1] or 0)
                avg_pages = round(total_pages / max(1, int(row[2] or 1)), 2)
        chunk_density = {
            "total_chunks": active_chunks,
            "total_cells": active_cells,
            "avg_chunks_per_doc": round(active_chunks / max(1, indexed_docs or total_files), 2) if (indexed_docs or total_files) else 0.0,
            "avg_chunks_per_page": round(active_chunks / max(1, total_pages), 2) if total_pages else 0.0,
        }

    # Karmaşıklık uyarısı: ham GB yerine dosya yoğunluğu / OCR / hücre profili
    workload_drivers: list[str] = []
    if ocr_ratio >= 0.2:
        workload_drivers.append(f"Yüksek OCR oranı (%{ocr_ratio * 100:.1f}); ayrı OCR kuyruğu gerektirir.")
    if chunk_density["total_cells"] >= 1000:
        workload_drivers.append(f"Yoğun Excel hücre yükü ({chunk_density['total_cells']:,} hücre); SQLite hücre indeksi büyür.")
    if avg_pages >= 10:
        workload_drivers.append(f"Yüksek ortalama sayfa/tabaka sayısı ({avg_pages}); bölümleme süresi sayfa sayısıyla ölçeklenir.")
    if not workload_drivers:
        workload_drivers.append("Dengeli metin/tablo dağılımı; ham GB ile birlikte parça ve OCR sayısı izleniyor.")

    return {
        "profiled_at": datetime.now(timezone.utc).isoformat(),
        "raw_gb_only_insufficient": True,
        "total_files": total_files,
        "total_size_bytes": total_bytes,
        "total_size_mb": round(total_bytes / (1024 * 1024), 4),
        "total_size_gb": round(total_bytes / (1024**3), 6),
        "by_category": by_category,
        "size_by_category_bytes": size_by_category,
        "by_extension": by_extension,
        "by_health_status": by_health,
        "ocr_candidate_count": ocr_candidates,
        "ocr_ratio": ocr_ratio,
        "ocr_percent": round(ocr_ratio * 100.0, 2),
        "total_pages_or_sheets": total_pages,
        "avg_pages_per_doc": avg_pages,
        "max_pages_or_sheets": max_pages,
        "chunk_density": chunk_density,
        "workload_drivers": workload_drivers,
        "hardware": collect_hardware_snapshot(disk_path),
    }


def project_400gb_capacity(
    workload_profile: dict[str, Any],
    batch_reports: Sequence[dict[str, Any]],
    target_gb: float = 400.0,
    safety_factor: float = 1.25,
) -> dict[str, Any]:
    """§13.3: Ölçülen alt küme partilerinden 400 GB kapasite & parti boyutu planı üretir.

    Ölçülen değerler (`measured`) ile projeksiyonları (`projected`) açıkça ayırır.
    """
    measured_files = sum(int(b.get("succeeded_count", 0)) + int(b.get("failed_count", 0)) for b in batch_reports)
    measured_bytes = sum(int(b.get("total_bytes", 0)) for b in batch_reports)
    measured_duration_sec = sum(float(b.get("duration_sec", 0.0)) for b in batch_reports)
    measured_chunks = sum(int(b.get("total_chunks_created", 0)) for b in batch_reports)
    measured_ocr_docs = sum(int(b.get("ocr_needed_count", 0)) for b in batch_reports)
    measured_pages = sum(int(b.get("total_pages_or_sheets", 0)) for b in batch_reports)
    peak_rss_mb = max(
        [float((b.get("hardware_after") or {}).get("process_rss_mb") or 0.0) for b in batch_reports] + [0.0]
    )
    last_db_size_mb = max(
        [float(b.get("sqlite_size_mb_after") or 0.0) for b in batch_reports] + [0.0]
    )
    last_qdrant_mb = max(
        [float(b.get("qdrant_size_mb_after") or 0.0) for b in batch_reports] + [0.0]
    )

    measured_mb = max(0.001, measured_bytes / (1024 * 1024))
    measured_fps = round(measured_files / max(0.001, measured_duration_sec), 2) if measured_duration_sec > 0 else 0.0
    measured_mbps = round(measured_mb / max(0.001, measured_duration_sec), 3) if measured_duration_sec > 0 else 0.0

    # Kaynak MB başına SQLite ve Qdrant büyüme oranları
    if last_db_size_mb > 0 and measured_mb > 0:
        sqlite_ratio = max(0.10, min(1.50, last_db_size_mb / measured_mb))
    else:
        sqlite_ratio = 0.18
    if last_qdrant_mb > 0 and measured_mb > 0:
        qdrant_ratio = max(0.05, min(1.00, last_qdrant_mb / measured_mb))
    else:
        qdrant_ratio = 0.12

    target_mb = target_gb * 1024.0
    proj_sqlite_gb = round((target_gb * sqlite_ratio) * safety_factor, 2)
    proj_qdrant_gb = round((target_gb * qdrant_ratio) * safety_factor, 2)
    # Online backup snapshot tamponu (+1x SQLite kopyası)
    proj_total_storage_gb = round(proj_sqlite_gb * 2.0 + proj_qdrant_gb, 2)

    chunks_per_mb = (measured_chunks / measured_mb) if measured_chunks > 0 else 12.0
    proj_chunks_millions = round((target_mb * chunks_per_mb) / 1_000_000.0, 2)

    ocr_ratio = float(workload_profile.get("ocr_ratio") or (measured_ocr_docs / max(1, measured_files)))
    avg_file_mb = measured_mb / max(1, measured_files) if measured_files else 0.5
    est_total_files = max(1, int(round(target_mb / max(0.05, avg_file_mb))))
    if measured_fps > 0:
        proj_ingest_hours = round((est_total_files / measured_fps) / 3600.0, 2)
    else:
        proj_ingest_hours = 48.0
    # Tahmini OCR süresi (~1.5 sn/sayfa konservatif varsayım)
    avg_pages = float(workload_profile.get("avg_pages_per_doc") or (measured_pages / max(1, measured_files) if measured_files else 4.0))
    est_ocr_pages = est_total_files * ocr_ratio * max(1.0, avg_pages)
    proj_ocr_hours = round((est_ocr_pages * 1.5) / 3600.0, 2)

    # Donanım yeterlilik & ölçüme dayalı adaptif parti boyutu önerisi
    hw = workload_profile.get("hardware") or collect_hardware_snapshot()
    avail_ram_mb = float(hw.get("available_ram_mb") or 4096.0)
    disk_free_gb = hw.get("disk_free_gb")

    # Kullanılabilir RAM'in %30'unu aşmayacak parti büyüklüğü öner
    safe_batch_mb = max(64.0, min(2048.0, round(avail_ram_mb * 0.25, 1)))
    recommended_batch_files = max(25, min(2000, int(round(safe_batch_mb / max(0.2, avg_file_mb)))))
    estimated_batches = max(1, int(round(target_mb / safe_batch_mb)))

    blocking_warnings: list[str] = []
    disk_sufficient = True
    if disk_free_gb is not None and float(disk_free_gb) < proj_total_storage_gb:
        disk_sufficient = False
        blocking_warnings.append(
            f"Mevcut boş disk ({disk_free_gb} GB) tahmini indeks+yedek alanı ({proj_total_storage_gb} GB) için yetersiz."
        )
    ram_sufficient = True
    total_ram_mb = hw.get("total_ram_mb")
    if total_ram_mb is not None and float(total_ram_mb) < 8192.0:
        ram_sufficient = False
        blocking_warnings.append(
            f"Toplam sistem RAM ({total_ram_mb} MB) büyük ölçekli yerel LLM+Qdrant için 8 GB altında."
        )

    return {
        "target_gb": target_gb,
        "safety_factor": safety_factor,
        "is_projection": True,
        "note": "Gerçek 400 GB canlı alım değildir; ölçülen alt küme partilerinden ekstrapole edilmiştir.",
        "measured_subset": {
            "batch_count": len(batch_reports),
            "files_processed": measured_files,
            "source_mb": round(measured_mb, 4),
            "duration_sec": round(measured_duration_sec, 3),
            "throughput_files_per_sec": measured_fps,
            "throughput_mb_per_sec": measured_mbps,
            "chunks_created": measured_chunks,
            "ocr_candidates": measured_ocr_docs,
            "ocr_ratio": round(ocr_ratio, 4),
            "peak_process_rss_mb": peak_rss_mb,
            "sqlite_size_mb": last_db_size_mb,
            "qdrant_size_mb": last_qdrant_mb,
        },
        "projected_for_target_gb": {
            "estimated_total_files": est_total_files,
            "projected_sqlite_gb": proj_sqlite_gb,
            "projected_qdrant_gb": proj_qdrant_gb,
            "projected_total_storage_with_backup_gb": proj_total_storage_gb,
            "projected_chunks_millions": proj_chunks_millions,
            "projected_ingestion_hours": proj_ingest_hours,
            "projected_ocr_hours": proj_ocr_hours,
            "recommended_ram_gb": 16,
        },
        "adaptive_batch_plan": {
            "recommended_batch_files": recommended_batch_files,
            "recommended_batch_mb": safe_batch_mb,
            "estimated_batches_for_target": estimated_batches,
        },
        "readiness": {
            "disk_sufficient": disk_sufficient,
            "ram_sufficient": ram_sufficient,
            "blocking_warnings": blocking_warnings,
        },
    }


class MigrationScaleService:
    """§13: Kademeli alt küme alımı, ayrı kuyruk bütçeleri, kurtarma ve 400 GB hazırlık koordinatörü."""

    def __init__(
        self,
        catalog: CatalogModel,
        security_policy: SecurityPolicy,
        vector_store: Optional[VectorStoreService] = None,
        ingestion_service: Optional[IngestionService] = None,
        backup_service: Optional[BackupService] = None,
    ) -> None:
        self.catalog = catalog
        self.security_policy = security_policy
        self.vector_store = vector_store
        self.ingestion_service = ingestion_service or IngestionService(
            catalog=catalog,
            security_policy=security_policy,
            vector_store=vector_store,
        )
        self.backup_service = backup_service or BackupService(catalog=catalog, vector_store=vector_store)

    def _sqlite_size_mb(self) -> float:
        if self.catalog.db_path == ":memory:":
            cur = self.catalog._conn.cursor()
            pages = int(cur.execute("PRAGMA page_count;").fetchone()[0])
            psz = int(cur.execute("PRAGMA page_size;").fetchone()[0])
            return round((pages * psz) / (1024 * 1024), 4)
        p = Path(self.catalog.db_path)
        total = p.stat().st_size if p.exists() else 0
        wal = Path(str(p) + "-wal")
        if wal.exists():
            total += wal.stat().st_size
        return round(total / (1024 * 1024), 4)

    def _qdrant_size_mb(self) -> float:
        if not self.vector_store or not getattr(self.vector_store, "storage_path", None):
            return 0.0
        qdir = Path(self.vector_store.storage_path)
        if not qdir.exists():
            return 0.0
        total = 0
        for fp in qdir.rglob("*"):
            if fp.is_file():
                try:
                    total += fp.stat().st_size
                except OSError:
                    continue
        return round(total / (1024 * 1024), 4)

    def _check_resource_guard(
        self,
        budgets: QueueStageBudgets,
        disk_path: Optional[Path | str] = None,
    ) -> Optional[str]:
        hw = collect_hardware_snapshot(disk_path or (self.catalog.db_path if self.catalog.db_path != ":memory:" else None))
        free_mb = hw.get("disk_free_mb")
        if free_mb is not None and float(free_mb) < float(budgets.min_free_disk_mb):
            return f"insufficient_disk_space: Boş disk {free_mb:.1f} MB < alt sınır {budgets.min_free_disk_mb:.1f} MB"
        rss_mb = hw.get("process_rss_mb")
        if budgets.max_memory_mb is not None and rss_mb is not None and float(rss_mb) > float(budgets.max_memory_mb):
            return f"memory_budget_exceeded: Süreç belleği {rss_mb:.1f} MB > sınır {budgets.max_memory_mb:.1f} MB"
        return None

    def _enqueue_enrichment_jobs_for_docs(self, doc_ids: Sequence[int]) -> int:
        if not doc_ids:
            return 0
        index_version_id = (
            self.catalog.get_current_index_version_id()
            if hasattr(self.catalog, "get_current_index_version_id")
            else self.catalog.ensure_default_index_version()
        )
        enqueued = 0
        for did in doc_ids:
            doc = self.catalog.get_document_by_id(int(did))
            if not doc or int(doc.get("is_indexed") or 0) != 1:
                continue
            ver = self.catalog.get_active_document_version(int(did))
            if not ver:
                continue
            vid = int(ver["id"])
            before = sum(self.catalog.get_job_counts().values())
            self.catalog.enqueue_processing_job(
                ProcessingJobRecord(
                    doc_id=int(did),
                    version_id=vid,
                    index_version_id=index_version_id,
                    section_db_id=None,
                    job_type=JobType.DOCUMENT_PROFILE,
                    status=JobStatus.PENDING,
                )
            )
            for sec in self.catalog.get_sections_by_doc_id(int(did), version_id=vid):
                self.catalog.enqueue_processing_job(
                    ProcessingJobRecord(
                        doc_id=int(did),
                        version_id=vid,
                        index_version_id=index_version_id,
                        section_db_id=int(sec["id"]),
                        job_type=JobType.SECTION_PROFILE,
                        status=JobStatus.PENDING,
                    )
                )
            after = sum(self.catalog.get_job_counts().values())
            enqueued += max(0, after - before)
        return enqueued

    def run_staged_batch_ingestion(
        self,
        roots: Sequence[Path | str],
        budgets: Optional[QueueStageBudgets] = None,
        use_remote_embeddings: bool = False,
        enqueue_enrichment: bool = True,
        snapshot_dir: Optional[Path | str] = None,
        stage_name: str = "staged_batch_ingestion",
        max_batches: Optional[int] = None,
        disk_check_path: Optional[Path | str] = None,
    ) -> dict[str, Any]:
        """§13.4 & §13.10: Arşivi ayrı iş kuyrukları ve kaynak limitleriyle ölçülmüş partiler halinde işler."""
        cfg = budgets or QueueStageBudgets()
        resolved_roots = [Path(r).resolve() for r in roots]
        discovered = self.ingestion_service.filesystem.scan_archive(resolved_roots, deep_check=False)
        records = sorted(discovered.records, key=lambda r: r.path.lower())

        # Önceden snapshot alıp geri dönüş referansı oluştur (isteğe bağlı)
        snapshot_id: Optional[str] = None
        snapshot_sha256: Optional[str] = None
        manifest_path: Optional[str] = None
        if snapshot_dir is not None:
            manifest = self.backup_service.create_backup(snapshot_dir)
            snapshot_id = manifest.snapshot_id
            snapshot_sha256 = manifest.sqlite_sha256
            manifest_path = str((Path(snapshot_dir) / manifest.snapshot_id / "manifest.json").resolve())

        # Partilere ayır (hem dosya sayısı hem MB sınırına göre)
        max_batch_bytes = int(max(1.0, cfg.scan_max_mb_per_batch) * 1024 * 1024)
        max_batch_files = max(1, int(cfg.scan_max_files_per_batch))
        batches: list[list[FileInventoryRecord]] = []
        current_batch: list[FileInventoryRecord] = []
        current_bytes = 0
        for rec in records:
            rec_sz = max(0, int(rec.size_bytes or 0))
            if current_batch and (
                len(current_batch) >= max_batch_files
                or (current_bytes + rec_sz) > max_batch_bytes
            ):
                batches.append(current_batch)
                current_batch = []
                current_bytes = 0
            current_batch.append(rec)
            current_bytes += rec_sz
        if current_batch:
            batches.append(current_batch)
        if max_batches is not None:
            batches = batches[: max(0, int(max_batches))]

        batch_reports: list[dict[str, Any]] = []
        halted_reason: Optional[str] = None
        all_enqueued_jobs = 0

        for idx, batch_recs in enumerate(batches, start=1):
            batch_id = f"batch_{idx:03d}_{uuid.uuid4().hex[:6]}"
            hw_before = collect_hardware_snapshot(
                disk_check_path or (self.catalog.db_path if self.catalog.db_path != ":memory:" else None)
            )
            t0 = time.perf_counter()
            tracemalloc.start()

            succeeded = 0
            failed = 0
            skipped = 0
            unchanged = 0
            ocr_count = 0
            ocr_pages = 0
            total_pages = 0
            chunks_created = 0
            cells_created = 0
            failed_files: list[dict[str, str]] = []
            skipped_files: list[dict[str, str]] = []
            processed_doc_ids: list[int] = []
            stop_reason: Optional[str] = None

            try:
                for rec in batch_recs:
                    guard_err = self._check_resource_guard(cfg, disk_path=disk_check_path)
                    if guard_err:
                        stop_reason = guard_err
                        halted_reason = guard_err
                        break

                    # Aşama 2 OCR bütçe kontrolü
                    is_ocr_candidate = (
                        rec.category == FileCategory.IMAGE
                        or rec.health_status == FileHealthStatus.PARTIAL_NEEDS_OCR
                    )
                    if is_ocr_candidate and (
                        ocr_count >= cfg.ocr_max_files_per_batch
                        or ocr_pages >= cfg.ocr_max_pages_per_batch
                    ):
                        skipped += 1
                        skipped_files.append({
                            "path": rec.path,
                            "name": rec.name,
                            "reason": "ocr_stage_budget_exceeded",
                        })
                        continue

                    try:
                        res = self.ingestion_service.ingest_file(
                            rec.path,
                            record=rec,
                            use_remote_embeddings=use_remote_embeddings,
                        )
                        out_rec: FileInventoryRecord = res["record"]
                        doc_id = int(res["doc_id"])
                        doc_row = self.catalog.get_document_by_id(doc_id)
                        total_pages += int(out_rec.page_or_sheet_count or 0)
                        if (
                            out_rec.health_status == FileHealthStatus.PARTIAL_NEEDS_OCR
                            or out_rec.category == FileCategory.IMAGE
                        ):
                            ocr_count += 1
                            ocr_pages += max(1, int(out_rec.page_or_sheet_count or 0))

                        if out_rec.health_status in {
                            FileHealthStatus.CORRUPTED,
                            FileHealthStatus.ENCRYPTED,
                            FileHealthStatus.ACCESS_DENIED,
                        }:
                            failed += 1
                            failed_files.append({
                                "path": out_rec.path,
                                "name": out_rec.name,
                                "health_status": out_rec.health_status.value,
                                "reason": out_rec.status_detail or "Okunamadı/bozuk dosya",
                            })
                        elif out_rec.health_status in {FileHealthStatus.EMPTY, FileHealthStatus.UNSUPPORTED}:
                            skipped += 1
                            skipped_files.append({
                                "path": out_rec.path,
                                "name": out_rec.name,
                                "health_status": out_rec.health_status.value,
                                "reason": out_rec.status_detail or "Boş/desteklenmeyen tür",
                            })
                        else:
                            if res.get("changed"):
                                succeeded += 1
                                processed_doc_ids.append(doc_id)
                                ver = self.catalog.get_active_document_version(doc_id)
                                if ver:
                                    ver_id = int(ver["id"])
                                    chunks_created += int(
                                        self.catalog._conn.execute(
                                            "SELECT COUNT(*) FROM chunks WHERE doc_id=? AND version_id=?",
                                            (doc_id, ver_id),
                                        ).fetchone()[0]
                                    )
                                    cells_created += int(
                                        self.catalog._conn.execute(
                                            "SELECT COUNT(*) FROM cells WHERE doc_id=? AND version_id=?",
                                            (doc_id, ver_id),
                                        ).fetchone()[0]
                                    )
                            else:
                                unchanged += 1
                                if doc_row and int(doc_row.get("is_indexed") or 0) == 1:
                                    processed_doc_ids.append(doc_id)
                    except PermissionError:
                        raise
                    except Exception as exc:
                        failed += 1
                        failed_files.append({
                            "path": rec.path,
                            "name": rec.name,
                            "health_status": FileHealthStatus.CORRUPTED.value,
                            "reason": str(exc),
                        })
                        self.ingestion_service.record_failure(rec.path, str(exc))

                enqueued_here = 0
                if enqueue_enrichment and processed_doc_ids and not stop_reason:
                    enqueued_here = self._enqueue_enrichment_jobs_for_docs(processed_doc_ids)
                    all_enqueued_jobs += enqueued_here

                _, peak_traced_bytes = tracemalloc.get_traced_memory()
            finally:
                if tracemalloc.is_tracing():
                    tracemalloc.stop()

            duration_sec = max(0.001, round(time.perf_counter() - t0, 3))
            hw_after = collect_hardware_snapshot(
                disk_check_path or (self.catalog.db_path if self.catalog.db_path != ":memory:" else None)
            )
            batch_bytes = sum(int(r.size_bytes or 0) for r in batch_recs)
            batch_mb = round(batch_bytes / (1024 * 1024), 4)
            covered_count = succeeded + unchanged + skipped + failed
            coverage_ratio = round((succeeded + unchanged) / max(1, len(batch_recs)), 4)

            batch_reports.append({
                "batch_index": idx,
                "batch_id": batch_id,
                "duration_sec": duration_sec,
                "total_files": len(batch_recs),
                "total_bytes": batch_bytes,
                "total_mb": batch_mb,
                "succeeded_count": succeeded,
                "unchanged_count": unchanged,
                "failed_count": failed,
                "skipped_count": skipped,
                "ocr_needed_count": ocr_count,
                "ocr_ratio": round(ocr_count / max(1, len(batch_recs)), 4),
                "total_pages_or_sheets": total_pages,
                "total_chunks_created": chunks_created,
                "total_cells_created": cells_created,
                "enqueued_enrichment_jobs": enqueued_here,
                "coverage_ratio": coverage_ratio,
                "accounted_files": covered_count,
                "throughput_files_per_sec": round(len(batch_recs) / duration_sec, 2),
                "throughput_mb_per_sec": round(batch_mb / duration_sec, 3),
                "peak_traced_mb": round(peak_traced_bytes / (1024 * 1024), 2),
                "sqlite_size_mb_after": self._sqlite_size_mb(),
                "qdrant_size_mb_after": self._qdrant_size_mb(),
                "failed_files": failed_files,
                "skipped_files": skipped_files,
                "stopped_reason": stop_reason,
                "hardware_before": hw_before,
                "hardware_after": hw_after,
            })

            if halted_reason:
                break

        workload = profile_archive_workload(records, catalog=self.catalog, disk_path=disk_check_path)
        projection = project_400gb_capacity(workload, batch_reports)

        idx_ver_row = self.catalog._conn.execute(
            "SELECT * FROM index_versions WHERE is_current = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        idx_ver = dict(idx_ver_row) if idx_ver_row else {}
        q_dim = self.vector_store.collection_dim() if (self.vector_store and self.vector_store.enabled) else None

        rollback_steps = [
            "1. Arka plan işçisini durdur (/api/jobs/stop veya worker.stop()).",
            f"2. Son kararlı yedeği doğrula ve geri yükle (snapshot_id={snapshot_id or 'yok'}, manifest={manifest_path or 'alınmadı'}).",
            f"3. Qdrant indeksini aynı embedding boyutuyla (dim={q_dim or 'otomatik'}) senkronize et (sync_from_catalog(force_recreate=True)).",
            f"4. Aktif indeks sürümünü doğrula (index_version={idx_ver.get('version_tag', 'idx-v2.0-source')}).",
            "5. Örnek doğrulama sorgularını ve /api/pilot/audit parity denetimini çalıştır.",
        ]

        migration_id = f"mig_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        ledger_entry = self.catalog.record_migration_ledger(
            migration_id=migration_id,
            stage_name=stage_name,
            status="halted" if halted_reason else "completed",
            data_snapshot_id=snapshot_id,
            data_snapshot_sha256=snapshot_sha256,
            manifest_path=manifest_path,
            index_version_tag=str(idx_ver.get("version_tag") or "idx-v2.0-source"),
            llm_model=str(idx_ver.get("llm_model") or self.ingestion_service.ollama.llm_model),
            embedding_model=str(
                self.ingestion_service.ollama.embedding_model if use_remote_embeddings else idx_ver.get("embedding_model") or f"deterministic-hash-{self.ingestion_service.ollama.vector_dim}"
            ),
            embedding_dim=q_dim,
            chunking_strategy=str(idx_ver.get("chunking_strategy") or "structural_section_aware"),
            prompt_template_version=str(idx_ver.get("prompt_template_version") or "phase3-v5"),
            pipeline_version=PIPELINE_VERSION,
            scope_summary={
                "discovered_files": len(records),
                "batches_executed": len(batch_reports),
                "total_succeeded": sum(b["succeeded_count"] for b in batch_reports),
                "total_unchanged": sum(b["unchanged_count"] for b in batch_reports),
                "total_failed": sum(b["failed_count"] for b in batch_reports),
                "total_skipped": sum(b["skipped_count"] for b in batch_reports),
                "enqueued_enrichment_jobs": all_enqueued_jobs,
            },
            rollback_plan=rollback_steps,
            notes=halted_reason or "Kademeli parti alımı tamamlandı.",
        )

        return {
            "migration_id": migration_id,
            "status": "halted" if halted_reason else "completed",
            "halted_reason": halted_reason,
            "queues_config": asdict(cfg),
            "batches": batch_reports,
            "workload_profile": workload,
            "capacity_projection": projection,
            "ledger_entry": ledger_entry,
        }


def run_progressive_subset_benchmarks(
    archive_root: Path | str,
    work_dir: Path | str,
    subset_tiers: Sequence[int] = (5, 15),
    use_remote_embeddings: bool = False,
) -> dict[str, Any]:
    """§13.3: Temsilî ve büyüyen alt küme kademeleriyle kapasite artışı testi çalıştırır."""
    root = Path(archive_root).resolve()
    wdir = Path(work_dir).resolve()
    wdir.mkdir(parents=True, exist_ok=True)
    policy = SecurityPolicy(allowed_roots=[root, wdir])
    fs = FilesystemModel(policy)
    inv = fs.scan_archive([root], deep_check=False)
    sorted_recs = sorted(inv.records, key=lambda r: r.path.lower())

    tiers_out: list[dict[str, Any]] = []
    for tier_idx, cap in enumerate(subset_tiers, start=1):
        tier_root = wdir / f"tier_{tier_idx}_n{cap}"
        tier_root.mkdir(parents=True, exist_ok=True)
        chosen = sorted_recs[: max(1, int(cap))]
        for rec in chosen:
            src = Path(rec.path)
            rel = src.relative_to(root)
            dest = tier_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

        db_path = wdir / f"tier_{tier_idx}.db"
        tier_policy = SecurityPolicy(allowed_roots=[tier_root, wdir])
        cat = CatalogModel(db_path=db_path)
        vs = VectorStoreService(db_path=db_path)
        try:
            svc = MigrationScaleService(cat, tier_policy, vector_store=vs)
            res = svc.run_staged_batch_ingestion(
                [tier_root],
                budgets=QueueStageBudgets(scan_max_files_per_batch=max(1, len(chosen))),
                use_remote_embeddings=use_remote_embeddings,
                stage_name=f"progressive_tier_{tier_idx}",
            )
            tiers_out.append({
                "tier": tier_idx,
                "target_file_limit": cap,
                "actual_files": len(chosen),
                "batches": res["batches"],
                "capacity_projection": res["capacity_projection"],
            })
        finally:
            vs.close()
            cat.close()

    return {
        "archive_root": str(root),
        "tiers": tiers_out,
        "latest_projection": tiers_out[-1]["capacity_projection"] if tiers_out else None,
    }


def measure_concurrent_query_during_indexing(
    db_path: Path | str,
    allowed_roots: Sequence[Path],
    worker_runner: Callable[[CatalogModel], dict[str, Any]],
    queries: Sequence[str],
    min_query_iterations: int = 12,
) -> dict[str, Any]:
    """§13.5: Arka plan indeksleme çalışırken eşzamanlı kullanıcı sorgularının gecikme, kilitlenme ve hata oranını ölçer."""
    resolved_db = Path(db_path).resolve()
    writer_result: dict[str, Any] = {}
    writer_errors: list[str] = []
    writer_done = threading.Event()

    def _writer_thread() -> None:
        wcat = CatalogModel(db_path=resolved_db)
        try:
            writer_result["stats"] = worker_runner(wcat)
        except Exception as exc:
            writer_errors.append(str(exc))
        finally:
            writer_done.set()
            wcat.close()

    t = threading.Thread(target=_writer_thread, name="stage7-concurrent-writer", daemon=True)
    t.start()

    rcat = CatalogModel(db_path=resolved_db)
    latencies_ms: list[float] = []
    lock_errors: list[str] = []
    other_errors: list[str] = []
    succeeded = 0
    total_queries = 0
    q_list = list(queries) or ["zemin", "rapor", "kazik"]

    try:
        while not writer_done.is_set() or total_queries < min_query_iterations:
            q = q_list[total_queries % len(q_list)]
            total_queries += 1
            qt0 = time.perf_counter()
            try:
                _ = rcat.search_fts5(q, top_k=5)
                dt = round((time.perf_counter() - qt0) * 1000.0, 2)
                latencies_ms.append(dt)
                succeeded += 1
            except Exception as exc:
                msg = str(exc)
                if "locked" in msg.lower() or "busy" in msg.lower():
                    lock_errors.append(msg)
                else:
                    other_errors.append(msg)
            time.sleep(0.005)
            if total_queries >= max(min_query_iterations * 10, 200):
                break
    finally:
        t.join(timeout=60)
        rcat.close()

    sorted_lat = sorted(latencies_ms)
    p50 = sorted_lat[len(sorted_lat) // 2] if sorted_lat else 0.0
    p95 = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else 0.0
    max_lat = max(sorted_lat) if sorted_lat else 0.0
    failed = len(lock_errors) + len(other_errors)
    error_rate = round(failed / max(1, total_queries), 4)

    return {
        "total_queries": total_queries,
        "succeeded_queries": succeeded,
        "failed_queries": failed,
        "lock_errors_count": len(lock_errors),
        "lock_errors": lock_errors[:10],
        "other_errors": other_errors[:10],
        "error_rate": error_rate,
        "p50_latency_ms": p50,
        "p95_latency_ms": p95,
        "max_latency_ms": max_lat,
        "mean_latency_ms": round(statistics.mean(sorted_lat), 2) if sorted_lat else 0.0,
        "writer_errors": writer_errors,
        "writer_stats": writer_result.get("stats"),
        "concurrency_ok": len(lock_errors) == 0 and failed == 0 and len(writer_errors) == 0,
    }


def analyze_incremental_version_delta(
    catalog: CatalogModel,
    before_snapshot: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """§13.8: Kaynak sürümü değiştiğinde hangi türetilmiş kayıtların yenilendiğini ve değişmeyenlerin korunduğunu raporlar."""
    changed_docs: list[dict[str, Any]] = []
    preserved_docs: list[dict[str, Any]] = []

    for doc in catalog.get_all_documents():
        did = int(doc["id"])
        active_ver = catalog.get_active_document_version(did)
        if not active_ver:
            continue
        vid = int(active_ver["id"])
        prev = before_snapshot.get(did)
        doc_prof = catalog._conn.execute(
            "SELECT id, analysis_state FROM document_profiles WHERE doc_id=? AND version_id=?",
            (did, vid),
        ).fetchone()
        sec_prof_ids = [
            int(r[0])
            for r in catalog._conn.execute(
                "SELECT id FROM section_profiles WHERE doc_id=? AND version_id=? ORDER BY id ASC",
                (did, vid),
            ).fetchall()
        ]
        chunk_ids = [
            int(r[0])
            for r in catalog._conn.execute(
                "SELECT id FROM chunks WHERE doc_id=? AND version_id=? ORDER BY id ASC",
                (did, vid),
            ).fetchall()
        ]
        pending_jobs = int(
            catalog._conn.execute(
                "SELECT COUNT(*) FROM processing_jobs WHERE doc_id=? AND version_id=? AND status='pending'",
                (did, vid),
            ).fetchone()[0]
        )

        entry = {
            "doc_id": did,
            "file_name": doc["file_name"],
            "version_id": vid,
            "version_number": int(active_ver["version_number"]),
            "doc_profile_id": int(doc_prof["id"]) if doc_prof else None,
            "section_profile_ids": sec_prof_ids,
            "chunk_ids": chunk_ids,
            "pending_jobs_for_version": pending_jobs,
        }
        if prev is None or int(prev["version_id"]) != vid:
            entry["previous_version_id"] = prev["version_id"] if prev else None
            changed_docs.append(entry)
        else:
            entry["profile_reused"] = (
                prev.get("doc_profile_id") == entry["doc_profile_id"]
                and prev.get("section_profile_ids") == sec_prof_ids
            )
            preserved_docs.append(entry)

    return {
        "changed_or_added_count": len(changed_docs),
        "preserved_unchanged_count": len(preserved_docs),
        "all_unchanged_reused": all(d.get("profile_reused", True) and d["pending_jobs_for_version"] == 0 for d in preserved_docs),
        "changed_docs": changed_docs,
        "preserved_docs": preserved_docs,
    }


def snapshot_document_derived_state(catalog: CatalogModel) -> dict[int, dict[str, Any]]:
    """Artımlı delta karşılaştırması için aktif belge sürüm ve türetilmiş kayıt kimliklerini yakalar."""
    snap: dict[int, dict[str, Any]] = {}
    for doc in catalog.get_all_documents():
        did = int(doc["id"])
        active_ver = catalog.get_active_document_version(did)
        if not active_ver:
            continue
        vid = int(active_ver["id"])
        doc_prof = catalog._conn.execute(
            "SELECT id FROM document_profiles WHERE doc_id=? AND version_id=?",
            (did, vid),
        ).fetchone()
        sec_ids = [
            int(r[0])
            for r in catalog._conn.execute(
                "SELECT id FROM section_profiles WHERE doc_id=? AND version_id=? ORDER BY id ASC",
                (did, vid),
            ).fetchall()
        ]
        snap[did] = {
            "version_id": vid,
            "version_number": int(active_ver["version_number"]),
            "doc_profile_id": int(doc_prof["id"]) if doc_prof else None,
            "section_profile_ids": sec_ids,
        }
    return snap


def verify_isolated_restore_equivalence(
    source_vm: Any,
    backup_dir: Path | str,
    isolated_dir: Path | str,
    sample_queries: Sequence[str],
    calc_check: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """§13.7: Yedeği ayrı ortama geri yükler; SQLite, Qdrant ve örnek soru sonuçlarının tutarlılığını kanıtlar."""
    from viewmodels.main_viewmodel import MainViewModel

    bdir = Path(backup_dir).resolve()
    idir = Path(isolated_dir).resolve()
    idir.mkdir(parents=True, exist_ok=True)
    restored_db = idir / "restored_catalog.db"

    b_svc = BackupService(catalog=source_vm.engine.catalog, vector_store=source_vm.engine.vector_store)
    manifest = b_svc.create_backup(bdir)
    manifest_file = bdir / manifest.snapshot_id / "manifest.json"
    verified_ok, verify_msg = b_svc.verify_backup(manifest_file)

    # Kaynak yanıtları yakala
    source_answers: list[dict[str, Any]] = []
    for q in sample_queries:
        hits = source_vm.query_vm.search_multi_level(q, top_k=5)
        ans = source_vm.query_vm.ask(q, top_k=5, prefer_cloud=False)
        source_answers.append({
            "query": q,
            "top_files": [h.get("file_name") for h in hits[:3]],
            "citation_files": [c.get("file_name") for c in (ans.get("citations") or [])[:3]],
            "answer_text": ans.get("answer_text") or "",
        })
    source_calc = None
    if calc_check:
        source_calc = source_vm.query_vm.calculate_table_metric(**calc_check)

    # Ayrı ortamı başlat ve geri yükle
    restored_vm = MainViewModel(
        allowed_roots=list(source_vm.security_policy.allowed_roots),
        db_path=restored_db,
        allow_cloud_for_internal=source_vm.security_policy.allow_cloud_for_internal,
        allow_cloud_for_confidential=source_vm.security_policy.allow_cloud_for_confidential,
    )
    try:
        restore_res = b_svc.restore_backup(manifest_file, target_catalog=restored_vm.engine.catalog)
        restored_vm.engine.vector_store._discover_active_collection()

        # Qdrant + SQLite salt-okunur parity denetimi
        audit = audit_pilot_catalog(sqlite_path=restored_db, check_qdrant_parity=True)
        parity_ok = bool((audit.get("qdrant_parity") or {}).get("parity_ok", False))

        # Aynı örnek soruları ayrı geri yüklenen ortamda çalıştır
        comparisons: list[dict[str, Any]] = []
        all_queries_match = True
        for src_item in source_answers:
            q = src_item["query"]
            r_hits = restored_vm.query_vm.search_multi_level(q, top_k=5)
            r_ans = restored_vm.query_vm.ask(q, top_k=5, prefer_cloud=False)
            r_top = [h.get("file_name") for h in r_hits[:3]]
            r_cit = [c.get("file_name") for c in (r_ans.get("citations") or [])[:3]]
            match = (
                src_item["top_files"] == r_top
                and src_item["citation_files"] == r_cit
                and src_item["answer_text"] == (r_ans.get("answer_text") or "")
            )
            if not match:
                all_queries_match = False
            comparisons.append({
                "query": q,
                "source_top_files": src_item["top_files"],
                "restored_top_files": r_top,
                "source_citation_files": src_item["citation_files"],
                "restored_citation_files": r_cit,
                "matched": match,
            })

        calc_match = True
        restored_calc = None
        if calc_check and source_calc is not None:
            restored_calc = restored_vm.query_vm.calculate_table_metric(**calc_check)
            calc_match = source_calc.get("result_value") == restored_calc.get("result_value")

        return {
            "snapshot_id": manifest.snapshot_id,
            "manifest_path": str(manifest_file),
            "backup_verified": verified_ok,
            "verify_message": verify_msg,
            "restore_success": bool(restore_res.success),
            "restore_message": restore_res.message,
            "restored_documents": restore_res.restored_documents,
            "restored_chunks": restore_res.restored_chunks,
            "qdrant_parity": audit.get("qdrant_parity"),
            "parity_ok": parity_ok,
            "all_queries_match": all_queries_match,
            "calc_match": calc_match,
            "comparisons": comparisons,
            "restored_db_path": str(restored_db),
        }
    finally:
        restored_vm.close()
