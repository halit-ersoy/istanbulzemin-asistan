"""İstanbulzemin AI — Güvenlik, Ağ ve Yedekleme ViewModel'i (Faz 8).

MVVM Sorumlulukları:
- Kullanıcı rolleri ve belge gizlilik filtrelemesi (RBAC).
- KVKK ve PII maskeleme servisi bağlantısı.
- UNC / Yerel ağ paylaşımlarının yönetimi ve artımlı senkronizasyonu.
- Tutarlı SQLite + Vektör snapshot yedekleme ve geri yükleme.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from models.engine_model import EngineModel
from models.schemas import (
    BackupManifest,
    ConfidentialityLevel,
    IncrementalSyncReport,
    NetworkShareConfig,
    RestoreResult,
    UserProfile,
    UserRole,
)
from services.backup_service import BackupService
from services.incremental_sync_service import IncrementalSyncService
from services.network_scanner_service import NetworkScannerService
from services.security_service import SecurityService


class AuthViewModel:
    """Faz 8: Güvenlik, KVKK, ağ paylaşımları ve yedekleme MVVM koordinatörü."""

    def __init__(self, engine: EngineModel) -> None:
        self.engine = engine
        self.security_service = SecurityService(self.engine.catalog)
        self.scanner_service = NetworkScannerService(
            security_policy=self.engine.filesystem.security_policy,
            extractor=self.engine.filesystem.extractor,
        )
        self.sync_service = IncrementalSyncService(
            catalog=self.engine.catalog,
            security_policy=self.engine.filesystem.security_policy,
            extractor=self.engine.filesystem.extractor,
            scanner_service=self.scanner_service,
            vector_store=self.engine.vector_store,
        )
        self.backup_service = BackupService(self.engine.catalog, self.engine.vector_store)
        self._shares: dict[str, NetworkShareConfig] = {}

    # ------------------------------------------------------------------------
    # Ağ Paylaşımları Yönetimi
    # ------------------------------------------------------------------------

    def register_share(self, share: NetworkShareConfig) -> None:
        """Yeni bir ağ veya yerel paylaşım kaydeder."""
        if not self.engine.security_policy.is_path_allowed(Path(share.path)):
            raise PermissionError("Paylaşım izin verilen arşiv köklerinin dışında.")
        if not share.read_only:
            raise ValueError("Arşiv paylaşımları salt okunur olmalıdır.")
        self._shares[share.share_id] = share

    def list_shares(self) -> list[dict[str, Any]]:
        """Kayıtlı ağ paylaşımlarının durumlarını listeler."""
        return [asdict(s) for s in self._shares.values()]

    def run_incremental_sync(self, deep_check: bool = True) -> dict[str, Any]:
        """Tüm kayıtlı ağ paylaşımları üzerinde artımlı senkronizasyon çalıştırır."""
        shares_list = list(self._shares.values())
        report: IncrementalSyncReport = self.sync_service.sync_shares(shares_list, deep_check=deep_check)
        return asdict(report)

    # ------------------------------------------------------------------------
    # Güvenlik ve KVKK Maskeleme
    # ------------------------------------------------------------------------

    def mask_text_pii(self, text: str) -> dict[str, Any]:
        """Metin içindeki kişisel verileri (TC, IBAN, Tel) maskeler ve tespitleri raporlar."""
        detected = self.security_service.detect_pii(text)
        masked = self.security_service.mask_pii(text)
        return {
            "has_pii": self.security_service.has_pii(text),
            "detected": detected,
            "masked_text": masked,
        }

    def verify_ai_routing(
        self,
        confidentiality: str,
        content_sample: str = "",
        requested_provider: str = "gemini",
    ) -> dict[str, Any]:
        """Verilen belge gizlilik seviyesi ve içeriğine göre AI model yönlendirmesini denetler."""
        try:
            level = ConfidentialityLevel(confidentiality)
        except ValueError:
            level = ConfidentialityLevel.INTERNAL

        provider, downgraded, reason = self.security_service.enforce_ai_routing(
            confidentiality=level,
            content_sample=content_sample,
            requested_provider=requested_provider,
        )
        return {
            "requested_provider": requested_provider,
            "selected_provider": provider,
            "downgraded_to_local": downgraded,
            "reason": reason,
        }

    # ------------------------------------------------------------------------
    # Yedekleme ve Geri Yükleme (Disaster Recovery)
    # ------------------------------------------------------------------------

    def create_backup(self, backup_dir: Path | str) -> dict[str, Any]:
        """Tutarlı bir SQLite snapshot yedeği oluşturur."""
        if not self.engine.security_policy.is_path_allowed(Path(backup_dir)):
            raise PermissionError("Yedek klasörü izin verilen köklerin dışında.")
        manifest: BackupManifest = self.backup_service.create_backup(backup_dir)
        return asdict(manifest)

    def list_backups(self, backup_dir: Path | str) -> list[dict[str, Any]]:
        """Mevcut snapshot yedeklerini listeler."""
        if not self.engine.security_policy.is_path_allowed(Path(backup_dir)):
            raise PermissionError("Yedek klasörü izin verilen köklerin dışında.")
        manifests = self.backup_service.list_backups(backup_dir)
        return [asdict(m) for m in manifests]

    def verify_backup(self, manifest_path: Path | str) -> dict[str, Any]:
        """Bir yedeğin bütünlüğünü doğrular."""
        if not self.engine.security_policy.is_path_allowed(Path(manifest_path)):
            raise PermissionError("Yedek izin verilen köklerin dışında.")
        ok, msg = self.backup_service.verify_backup(manifest_path)
        return {"valid": ok, "message": msg}

    def restore_backup(self, manifest_path: Path | str) -> dict[str, Any]:
        """Yedekten geri yükleme yapar."""
        if not self.engine.security_policy.is_path_allowed(Path(manifest_path)):
            raise PermissionError("Yedek izin verilen köklerin dışında.")
        if self.engine.worker.is_running:
            raise ValueError("Geri yüklemeden önce derin analizi durdurun.")
        result: RestoreResult = self.backup_service.restore_backup(manifest_path, self.engine.catalog)
        return asdict(result)
