"""İstanbulzemin AI — Faz 10 Büyük Ölçekli Pilot Test ve Kıyaslama (Benchmark) Servisi.

Özellikler:
- Gerçek arşiv klasöründe (Masaüstü/iz) 10-20 GB pilot simülasyonu ve performans ölçümü.
- 4 Aşamalı Ölçüm:
  1. Arşiv Envanteri & Sağlık Taraması (Hız: dosya/sn, MB/sn).
  2. Yapısal Çıkarım & SQLite İndeksleme (Bellek tepe noktası, veritabanı büyüme katsayısı).
  3. Arama Gecikmesi & RRF Doğrulaması (Milisaniye bazında sorgu yanıt süreleri).
  4. 400 GB Tam Arşiv Projeksiyonu (Gereken disk alanı, RAM ve toplam işleme süresi).
"""

from __future__ import annotations

import json
import time
import tracemalloc
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from models.catalog_model import CatalogModel
from models.extractor_model import ExtractorModel
from models.filesystem_model import FilesystemModel
from models.schemas import ArchiveInventoryReport, SecurityPolicy
from services.document_structure_service import DocumentStructureService


@dataclass
class PilotBenchmarkReport:
    """Faz 10 Pilot benchmark ve 400 GB ölçekleme raporu."""
    target_path: str
    started_at: str
    completed_at: str
    total_files_discovered: int
    total_size_mb: float
    total_size_gb: float
    categories_breakdown: dict[str, int]
    health_status_breakdown: dict[str, int]
    problematic_files_count: int
    
    # Faz 0 Envanter Hızı
    inventory_duration_sec: float
    inventory_speed_files_per_sec: float
    inventory_speed_mb_per_sec: float

    # Faz 1-3 Çıkarım & İndeksleme (Batch)
    batch_processed_files: int
    extraction_duration_sec: float
    extraction_speed_files_per_sec: float
    total_chunks_created: int
    total_cells_created: int
    peak_memory_mb: float
    sqlite_db_size_mb: float
    db_to_source_ratio_percent: float

    # Faz 4 Arama Performansı
    avg_query_latency_ms: float
    sample_queries_tested: list[dict[str, Any]] = field(default_factory=list)

    # 400 GB Tam Arşiv Projeksiyonu
    projected_400gb_disk_required_gb: float = 0.0
    projected_400gb_total_chunks_millions: float = 0.0
    projected_400gb_indexing_hours: float = 0.0
    recommended_ram_gb: int = 16
    pdf_backend_used: str = "native"
    readiness_notes: list[str] = field(default_factory=list)


class PilotBenchmarkService:
    """Büyük ölçekli arşivler için pilot test ve benchmark yürütücüsü."""

    def __init__(
        self,
        target_dir: Path | str,
        output_db_path: Path | str = ":memory:",
        pdf_backend: Optional[str] = "native",
    ) -> None:
        self.target_dir = Path(target_dir).resolve()
        self.security_policy = SecurityPolicy(allowed_roots=[self.target_dir])
        self.extractor = ExtractorModel()
        self.fs_model = FilesystemModel(self.security_policy, self.extractor)
        self.structure_service = DocumentStructureService(pdf_backend=pdf_backend)
        self.catalog = CatalogModel(db_path=output_db_path)

    def close(self) -> None:
        self.catalog.close()

    def run_pilot_benchmark(
        self,
        max_extract_samples: Optional[int] = 100,
    ) -> PilotBenchmarkReport:
        """Gerçek klasör üzerinde tam kıyaslama çalıştırır ve 400 GB projeksiyonu üretir."""
        started_iso = datetime.now(timezone.utc).isoformat()
        tracemalloc.start()
        try:
            # --------------------------------------------------------------------
            # Aşama 1: Arşiv Envanteri ve Sağlık Taraması
            # --------------------------------------------------------------------
            t0 = time.time()
            inventory_report = self.fs_model.scan_archive([self.target_dir], deep_check=False)
            inventory_duration = max(0.001, round(time.time() - t0, 3))

            total_files = inventory_report.total_files
            total_bytes = inventory_report.total_size_bytes
            total_size_mb = round(total_bytes / (1024 * 1024), 4)
            total_size_gb = round(total_bytes / (1024 * 1024 * 1024), 4)

            inv_speed_fps = round(total_files / inventory_duration, 1)
            inv_speed_mbps = round(total_size_mb / inventory_duration, 1)

            # --------------------------------------------------------------------
            # Aşama 2: Yapısal Çıkarım ve SQLite İndeksleme (Batch Örneklemi)
            # --------------------------------------------------------------------
            # Desteklenen ve sağlıklı belgeler arasından örneklem seç
            healthy_records = [
                r for r in inventory_report.records
                if r.health_status.value in ("healthy", "partial_ocr")
            ]
            sample_records = healthy_records[:max_extract_samples] if max_extract_samples else healthy_records

            t1 = time.time()
            total_chunks = 0
            total_cells = 0

            for rec in sample_records:
                try:
                    fpath = Path(rec.path)
                    struct_res = self.structure_service.extract_structured(fpath)
                    self.catalog.upsert_document(
                        record=rec,
                        chunks=struct_res.chunks,
                        cells=struct_res.cells,
                        sections=struct_res.sections,
                    )
                    total_chunks += len(struct_res.chunks)
                    total_cells += len(struct_res.cells)
                except Exception:
                    continue

            extraction_duration = max(0.001, round(time.time() - t1, 3))
            ext_speed_fps = round(len(sample_records) / extraction_duration, 2)

            # Bellek kullanımı ölçümü
            _, peak_bytes = tracemalloc.get_traced_memory()
            peak_mb = round(peak_bytes / (1024 * 1024), 2)
        finally:
            if tracemalloc.is_tracing():
                tracemalloc.stop()

        # Veritabanı boyutu ölçümü
        cur = self.catalog._conn.cursor()
        page_count = cur.execute("PRAGMA page_count;").fetchone()[0]
        page_size = cur.execute("PRAGMA page_size;").fetchone()[0]
        db_size_bytes = page_count * page_size
        db_size_mb = round(db_size_bytes / (1024 * 1024), 3)

        # Örneklem dosyalarının kaynak boyutu
        sample_source_bytes = sum(r.size_bytes for r in sample_records) or 1
        db_ratio_percent = round((db_size_bytes / sample_source_bytes) * 100.0, 2)

        # --------------------------------------------------------------------
        # Aşama 3: FTS5 Arama Performansı ve Gecikme Ölçümü
        # --------------------------------------------------------------------
        sample_terms = ["zemin", "rapor", "proje", "kazık", "sözleşme"]
        query_results = []
        latencies = []

        for q in sample_terms:
            qt0 = time.perf_counter()
            hits = self.catalog.search_fts5(q, top_k=5)
            latency_ms = round((time.perf_counter() - qt0) * 1000.0, 2)
            latencies.append(latency_ms)
            query_results.append({
                "query": q,
                "latency_ms": latency_ms,
                "hits_count": len(hits),
            })

        avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else 0.0

        # --------------------------------------------------------------------
        # Aşama 4: 400 GB Tam Arşiv Projeksiyonu
        # --------------------------------------------------------------------
        # 400 GB için veritabanı disk ihtiyacı:
        # Gerçek arşivde db_ratio_percent üzerinden (güvenlik payı ile min %12, maks %20)
        effective_ratio = max(0.12, min(0.20, db_ratio_percent / 100.0))
        proj_disk_gb = round(400.0 * effective_ratio, 1)

        # 400 GB için toplam parça (chunk) tahmini
        if sample_source_bytes > 0 and total_chunks > 0:
            chunks_per_mb = total_chunks / (sample_source_bytes / (1024 * 1024))
        else:
            chunks_per_mb = 12.0
        proj_total_chunks_m = round((400.0 * 1024.0 * chunks_per_mb) / 1_000_000.0, 2)

        # 400 GB için arka plan indeksleme süresi
        if ext_speed_fps > 0 and len(sample_records) > 0:
            avg_file_size_mb = (sample_source_bytes / len(sample_records)) / (1024 * 1024)
            est_total_files = (400.0 * 1024.0) / max(0.5, avg_file_size_mb)
            total_sec = est_total_files / ext_speed_fps
            proj_hours = round(total_sec / 3600.0, 1)
        else:
            proj_hours = 48.0

        notes = [
            f"PDF arka ucu: {self.structure_service.pdf_backend} (yüksek hacimde önce native, taranmış sayfalara ayrı OCR kuyruğu önerilir).",
            "400 GB ölçeğinde embedded Qdrant yerine harici Qdrant sunucusu (ISTANBULZEMIN_QDRANT_URL) ve memmap/quantization kullanılmalıdır.",
        ]
        if inventory_report.by_extension.get(".doc", 0) or inventory_report.by_extension.get(".xls", 0):
            notes.append(
                f"Eski Office dosyaları (.doc={inventory_report.by_extension.get('.doc', 0)}, .xls={inventory_report.by_extension.get('.xls', 0)}) mevcut; içerik indekslenmesi için LibreOffice/dönüşüm gerekir."
            )

        completed_iso = datetime.now(timezone.utc).isoformat()

        return PilotBenchmarkReport(
            target_path=str(self.target_dir),
            started_at=started_iso,
            completed_at=completed_iso,
            total_files_discovered=total_files,
            total_size_mb=total_size_mb,
            total_size_gb=total_size_gb,
            categories_breakdown=inventory_report.by_category,
            health_status_breakdown=inventory_report.by_health_status,
            problematic_files_count=len(inventory_report.problematic_files),
            inventory_duration_sec=inventory_duration,
            inventory_speed_files_per_sec=inv_speed_fps,
            inventory_speed_mb_per_sec=inv_speed_mbps,
            batch_processed_files=len(sample_records),
            extraction_duration_sec=extraction_duration,
            extraction_speed_files_per_sec=ext_speed_fps,
            total_chunks_created=total_chunks,
            total_cells_created=total_cells,
            peak_memory_mb=peak_mb,
            sqlite_db_size_mb=db_size_mb,
            db_to_source_ratio_percent=db_ratio_percent,
            avg_query_latency_ms=avg_latency,
            sample_queries_tested=query_results,
            projected_400gb_disk_required_gb=proj_disk_gb,
            projected_400gb_total_chunks_millions=proj_total_chunks_m,
            projected_400gb_indexing_hours=proj_hours,
            recommended_ram_gb=16,
            pdf_backend_used=self.structure_service.pdf_backend,
            readiness_notes=notes,
        )
