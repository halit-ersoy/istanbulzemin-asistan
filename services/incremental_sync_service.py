"""İstanbulzemin AI — Artımlı Değişim ve Silinme Tespiti Senkronizasyon Servisi (Faz 8).

Özellikler:
- Yeni eklenen dosyaları tespit edip kataloğa ve indekslere ekler (`added_files`).
- Değiştirilen dosyaları (SHA-256 veya boyut/mtime farkı) tespit edip eski indeksleri temizleyerek günceller (`modified_files`).
- Silinen dosyaları tespit edip katalog ve indekslerden kaldırır (`deleted_files`).
- Çevrimdışı (kapalı) bilgisayarlar için koruma: Eğer bir ağ paylaşımı OFFLINE/UNREACHABLE ise,
  o paylaşıma ait belgeler ASLA silinmez; arşivde korunur.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from models.catalog_model import CatalogModel
from models.extractor_model import ExtractorModel
from models.filesystem_model import FilesystemModel
from models.schemas import (
    IncrementalSyncReport,
    NetworkShareConfig,
    NetworkShareScanResult,
    SecurityPolicy,
    ShareStatus,
)
from services.document_structure_service import DocumentStructureService
from services.network_scanner_service import NetworkScannerService


class IncrementalSyncService:
    """Ağ paylaşımları ve yerel arşivler için artımlı senkronizasyon servisi."""

    def __init__(
        self,
        catalog: CatalogModel,
        security_policy: Optional[SecurityPolicy] = None,
        extractor: Optional[ExtractorModel] = None,
        scanner_service: Optional[NetworkScannerService] = None,
        structure_service: Optional[DocumentStructureService] = None,
        vector_store: Optional[object] = None,
    ) -> None:
        self.catalog = catalog
        self.security_policy = security_policy or SecurityPolicy()
        self.extractor = extractor or ExtractorModel()
        self.scanner_service = scanner_service or NetworkScannerService(self.security_policy, self.extractor)
        self.structure_service = structure_service or DocumentStructureService()
        self.vector_store = vector_store
        from services.ingestion_service import IngestionService
        self.ingestion = IngestionService(
            catalog,
            self.security_policy,
            self.scanner_service.fs_model,
            self.structure_service,
            vector_store=vector_store,
        )

    def sync_shares(
        self,
        shares: list[NetworkShareConfig],
        deep_check: bool = True,
    ) -> IncrementalSyncReport:
        """Kayıtlı ağ ve yerel paylaşımları tarar, katalog ile karşılaştırır ve değişiklikleri yansıtır."""
        start_time = time.time()
        start_iso = datetime.now(timezone.utc).isoformat()
        sync_id = f"sync_{uuid.uuid4().hex[:8]}"

        all_added: list[str] = []
        all_modified: list[str] = []
        all_deleted: list[str] = []
        failed_files = {}
        unchanged_count = 0
        share_results: list[NetworkShareScanResult] = []

        # Katalogdaki mevcut belgeleri çek
        all_catalog_docs = self.catalog.get_all_documents()
        catalog_by_path = {doc["file_path"]: doc for doc in all_catalog_docs}

        for share in shares:
            if not share.is_active:
                continue

            # Paylaşımı tara
            scan_result, disk_records = self.scanner_service.scan_share(share, deep_check=False)
            share_results.append(scan_result)

            # EĞER BİLGİSAYAR KAPALI / ERİŞİLEMEZ İSE:
            # Belgeleri kesinlikle silme! Sadece durumu bildir ve diğer paylaşıma geç.
            if scan_result.status != ShareStatus.ONLINE:
                continue

            # Paylaşıma ait disk üzerindeki dosyalar
            disk_by_path = {rec.path: rec for rec in disk_records}

            # Bu paylaşıma ait katalog kayıtlarını bul
            share_path_str = str(Path(share.path).resolve())
            share_catalog_docs = {
                path: doc for path, doc in catalog_by_path.items()
                if Path(path).resolve().is_relative_to(Path(share_path_str))
            }

            # 1. Yeni Dosyalar (Diskte var, katalogda yok)
            for path, record in disk_by_path.items():
                try:
                    result = self.ingestion.ingest_file(path, record)
                except PermissionError:
                    raise
                except Exception as exc:
                    failed_files[path] = str(exc)
                    self.ingestion.record_failure(path, exc)
                    continue
                if path not in share_catalog_docs:
                    all_added.append(path)
                elif result['changed']:
                    all_modified.append(path)
                else:
                    unchanged_count += 1

            # 3. Silinen Dosyalar (Katalogda bu paylaşım altında kayıtlı ama diskte artık yok)
            for path, cat_doc in share_catalog_docs.items():
                if path not in disk_by_path:
                    # Dosya diskten silinmiş -> Katalog ve indekslerden kaldır
                    doc_id = int(cat_doc["id"])
                    self.catalog.remove_document(doc_id)
                    if self.vector_store is not None and getattr(self.vector_store, "enabled", False):
                        self.vector_store.delete_by_doc(doc_id)
                    all_deleted.append(path)

        end_iso = datetime.now(timezone.utc).isoformat()
        duration = round(time.time() - start_time, 2)

        return IncrementalSyncReport(
            sync_id=sync_id,
            started_at=start_iso,
            completed_at=end_iso,
            added_files=all_added,
            modified_files=all_modified,
            deleted_files=all_deleted,
            failed_files=failed_files,
            unchanged_count=unchanged_count,
            share_results=share_results,
            duration_seconds=duration,
        )
