"""İstanbulzemin AI — UNC ve Ağ Paylaşımı Tarama Servisi (Faz 8).

Özellikler:
- Windows UNC ağ yolları (`\\\\server\\arsiv`, `\\\\MUHASEBE-PC\\belgeler`), haritalanmış sürücüler (`Z:\\...`) ve yerel arşiv yollarını destekler.
- Salt-okunur (read-only) güvenlik garantisi: Ağ üzerindeki dosyalara asla yazma/değişiklik yapmaz.
- Çevrimdışı / Kapalı bilgisayar toleransı: Ağ kopması, bilgisayar kapanması durumunda çökmek yerine durumu OFFLINE / UNREACHABLE olarak kaydeder ve mevcut arşivi korur.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from models.extractor_model import ExtractorModel
from models.filesystem_model import FilesystemModel, IGNORED_DIRS
from models.schemas import (
    FileInventoryRecord,
    NetworkShareConfig,
    NetworkShareScanResult,
    SecurityPolicy,
    ShareStatus,
)


class NetworkScannerService:
    """UNC ağ paylaşımlarını yetkili, salt-okunur tarayan ve çevrimdışı durumları yöneten servis."""

    def __init__(
        self,
        security_policy: Optional[SecurityPolicy] = None,
        extractor: Optional[ExtractorModel] = None,
    ) -> None:
        self.security_policy = security_policy or SecurityPolicy()
        self.extractor = extractor or ExtractorModel()
        self.fs_model = FilesystemModel(self.security_policy, self.extractor)

    @staticmethod
    def is_unc_path(path_str: str) -> bool:
        """Verilen yolun bir Windows UNC (Universal Naming Convention) yolu olup olmadığını belirler."""
        clean = path_str.strip()
        return clean.startswith(r"\\") or clean.startswith("//")

    def check_share_accessibility(self, share: NetworkShareConfig) -> tuple[ShareStatus, Optional[str]]:
        """Ağ paylaşımının veya dizinin erişilebilirliğini ve salt-okunur durumunu test eder."""
        share_path = Path(share.path)
        try:
            if not share_path.exists():
                return ShareStatus.UNREACHABLE, f"Ağ paylaşım yolu veya bilgisayar bulunamadı / kapalı: {share.path}"

            # Salt-okunur erişim testi: dizin içeriği listelenebiliyor mu?
            _ = os.listdir(share_path)
            return ShareStatus.ONLINE, None
        except PermissionError as exc:
            return ShareStatus.ACCESS_DENIED, f"Ağ paylaşımı erişim izni reddedildi: {exc}"
        except OSError as exc:
            return ShareStatus.OFFLINE, f"Ağ paylaşımına ulaşılamıyor (Bilgisayar kapalı veya ağ koptu): {exc}"
        except Exception as exc:
            return ShareStatus.UNREACHABLE, f"Beklenmeyen ağ hatası: {exc}"

    def scan_share(
        self,
        share: NetworkShareConfig,
        deep_check: bool = False,
    ) -> tuple[NetworkShareScanResult, list[FileInventoryRecord]]:
        """Belirtilen ağ paylaşımını salt-okunur tarar.
        
        Bilgisayar kapalıysa çökmeden durumu NetworkShareScanResult olarak raporlar.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        status, error_msg = self.check_share_accessibility(share)

        share.last_status = status
        share.last_scanned_at = now_iso
        share.last_error = error_msg

        if status != ShareStatus.ONLINE:
            result = NetworkShareScanResult(
                share_id=share.share_id,
                share_name=share.name,
                status=status,
                files_found=0,
                bytes_found=0,
                error_message=error_msg,
            )
            return result, []

        records: list[FileInventoryRecord] = []
        total_bytes = 0
        share_root = Path(share.path)

        try:
            def raise_walk_error(error):
                raise error
            for dirpath, dirnames, filenames in os.walk(share_root, onerror=raise_walk_error):
                dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    try:
                        record = self.fs_model.inspect_file(fpath, deep_check=deep_check)
                        if record.health_status.value == "access_denied":
                            raise OSError(record.status_detail)
                        records.append(record)
                        total_bytes += record.size_bytes
                    except OSError:
                        raise
        except Exception as exc:
            share.last_status = ShareStatus.UNREACHABLE
            share.last_error = str(exc)
            result = NetworkShareScanResult(
                share_id=share.share_id,
                share_name=share.name,
                status=ShareStatus.UNREACHABLE,
                files_found=len(records),
                bytes_found=total_bytes,
                error_message=f"Tarama sırasında ağ kesintisi oluştu: {exc}",
            )
            return result, records

        result = NetworkShareScanResult(
            share_id=share.share_id,
            share_name=share.name,
            status=ShareStatus.ONLINE,
            files_found=len(records),
            bytes_found=total_bytes,
            error_message=None,
        )
        return result, records
