"""İstanbulzemin AI — Tutarlı Yedekleme ve Felaketten Kurtarma (Disaster Recovery) Servisi (Faz 8).

Özellikler:
- SQLite Online Backup API kullanarak canlı, sıfır kilitlenme ile %100 tutarlı atomik snapshot oluşturur.
- SHA-256 kriptografik özet kontrolü ve SQLite `PRAGMA integrity_check` ile yedek bütünlüğünü doğrular.
- Vektör ve metadata indekslerini aynı mantıksal sürüm kimliği (snapshot_id) ile manifestoda mühürler.
- Felaket anında veritabanı ve indeksleri tek işlemde geri yükler (restore).
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from models.catalog_model import CatalogModel
from models.schemas import BackupManifest, RestoreResult


class BackupService:
    """Tutarlı SQLite snapshot yedekleme, doğrulama ve geri dönüş servisi."""

    def __init__(self, catalog: CatalogModel, vector_store=None) -> None:
        self.catalog = catalog
        self.vector_store = vector_store

    def create_backup(
        self,
        backup_dir: Path | str,
        snapshot_id: Optional[str] = None,
    ) -> BackupManifest:
        """Katalog veritabanının atomik ve tutarlı bir anlık görüntüsünü (snapshot) alır."""
        target_dir = Path(backup_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        now = datetime.now(timezone.utc)
        snap_id = snapshot_id or f"snap_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        snap_dir = target_dir / snap_id
        snap_dir.mkdir(parents=True, exist_ok=True)

        sqlite_backup_name = f"catalog_{snap_id}.db"
        sqlite_backup_path = snap_dir / sqlite_backup_name

        # 1. SQLite Online Backup API ile atomik snapshot al
        sha256_hash = self.catalog.backup_to_file(sqlite_backup_path)

        # 2. İstatistikleri topla
        snapshot = CatalogModel(sqlite_backup_path)
        stats = snapshot.get_catalog_stats()
        total_docs = stats.get("total_documents", 0)
        total_chunks = stats.get("total_chunks", 0)
        total_relations = stats.get("total_relations", 0)

        # 3. Vektör meta dosyasını dışa aktar (varsa)
        vector_meta_name = f"vectors_{snap_id}.json"
        vector_meta_path = snap_dir / vector_meta_name
        vector_data = snapshot.get_all_indexed_chunks_with_embeddings()
        snapshot.close()
        # Opening the snapshot may checkpoint WAL; hash its final state.
        import hashlib
        with sqlite_backup_path.open("rb") as source:
            sha256_hash = hashlib.file_digest(source, "sha256").hexdigest()
        with vector_meta_path.open("w", encoding="utf-8") as f:
            json.dump(
                {
                    "snapshot_id": snap_id,
                    "count": len(vector_data),
                    "items": vector_data,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

        manifest = BackupManifest(
            snapshot_id=snap_id,
            created_at=now.isoformat(),
            sqlite_file=sqlite_backup_name,
            sqlite_sha256=sha256_hash,
            vector_file=vector_meta_name,
            total_documents=total_docs,
            total_chunks=total_chunks,
            total_relations=total_relations,
            is_verified=True,
        )

        # 4. Manifest dosyasını kaydet
        manifest_path = snap_dir / "manifest.json"
        with manifest_path.open("w", encoding="utf-8") as f:
            json.dump(
                {
                    "snapshot_id": manifest.snapshot_id,
                    "created_at": manifest.created_at,
                    "sqlite_file": manifest.sqlite_file,
                    "sqlite_sha256": manifest.sqlite_sha256,
                    "vector_file": manifest.vector_file,
                    "total_documents": manifest.total_documents,
                    "total_chunks": manifest.total_chunks,
                    "total_relations": manifest.total_relations,
                    "is_verified": manifest.is_verified,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

        return manifest

    def verify_backup(self, manifest_path: Path | str) -> tuple[bool, str]:
        """Yedek dosyasının varlığını, SHA-256 özetini ve SQLite bütünlüğünü (PRAGMA integrity_check) doğrular."""
        m_path = Path(manifest_path)
        if not m_path.exists():
            return False, f"Manifest dosyası bulunamadı: {m_path}"

        try:
            with m_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            return False, f"Manifest dosyası okunamadı: {exc}"

        snap_dir = m_path.parent
        if not isinstance(data, dict) or not all(k in data for k in ("sqlite_file", "sqlite_sha256", "snapshot_id")):
            return False, "Manifest alanları eksik veya geçersiz."
        sqlite_file_path = (snap_dir / data["sqlite_file"]).resolve()
        if not sqlite_file_path.is_relative_to(snap_dir.resolve()):
            return False, "Yedek dosyası snapshot klasörünün dışında."
        if not sqlite_file_path.exists():
            return False, f"Yedek veritabanı dosyası eksik: {sqlite_file_path}"

        # SHA-256 doğrula
        import hashlib
        hasher = hashlib.sha256()
        with sqlite_file_path.open("rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        calc_sha = hasher.hexdigest()

        if calc_sha != data["sqlite_sha256"]:
            return False, f"SHA-256 özeti eşleşmedi! Beklenen: {data['sqlite_sha256']}, Hesaplanan: {calc_sha}"

        # SQLite integrity_check çalıştır
        try:
            test_conn = sqlite3.connect(str(sqlite_file_path))
            cur = test_conn.cursor()
            res = cur.execute("PRAGMA integrity_check;").fetchone()
            test_conn.close()
            if not res or res[0] != "ok":
                return False, f"SQLite integrity_check başarısız: {res}"
        except Exception as exc:
            return False, f"SQLite bütünlük denetimi hatası: {exc}"

        return True, "Yedek bütünlüğü başarıyla doğrulandı (SHA-256 ve SQLite OK)."

    def restore_backup(
        self,
        manifest_path: Path | str,
        target_catalog: Optional[CatalogModel] = None,
    ) -> RestoreResult:
        """Manifest dosyasındaki yedeği hedef kataloğa geri yükler."""
        start_time = time.time()
        m_path = Path(manifest_path)
        dest_catalog = target_catalog or self.catalog

        # 1. Önce yedeği doğrula
        is_valid, verify_msg = self.verify_backup(m_path)
        if not is_valid:
            return RestoreResult(
                success=False,
                snapshot_id="unknown",
                restored_documents=0,
                restored_chunks=0,
                duration_seconds=0.0,
                message=f"Geri yükleme reddedildi: {verify_msg}",
            )

        with m_path.open("r", encoding="utf-8") as f:
            data = json.load(f)

        snap_dir = m_path.parent
        sqlite_file_path = snap_dir / data["sqlite_file"]

        # 2. SQLite Online Restore uygula
        try:
            dest_catalog.restore_from_file(sqlite_file_path)
        except Exception as exc:
            return RestoreResult(
                success=False,
                snapshot_id=data["snapshot_id"],
                restored_documents=0,
                restored_chunks=0,
                duration_seconds=round(time.time() - start_time, 2),
                message=f"Veritabanı geri yükleme hatası: {exc}",
            )

        # 3. Qdrant vektör indeksini geri yüklenen katalogla senkronize et
        if getattr(dest_catalog, "db_path", ":memory:") != ":memory:":
            try:
                from services.vector_store_service import VectorStoreService
                shared = self.vector_store if dest_catalog is self.catalog else None
                vs = shared or VectorStoreService(db_path=dest_catalog.db_path)
                try:
                    if not vs.enabled:
                        raise RuntimeError("Qdrant kullanılamıyor")
                    expected = sum(bool(row.get("embedding_json")) for rows in (
                        dest_catalog.get_active_document_profile_rows(),
                        dest_catalog.get_active_section_profile_rows(),
                        dest_catalog.get_all_indexed_chunks_with_embeddings(),
                    ) for row in rows)
                    report = vs.sync_from_catalog(dest_catalog, force_recreate=True)
                    if report.get("skipped", 0) or report.get("synced", 0) != expected:
                        raise RuntimeError(f"Eksik vektör geri yükleme: {report}; beklenen={expected}")
                finally:
                    if shared is None:
                        vs.close()
            except Exception as exc:
                stats = dest_catalog.get_catalog_stats()
                return RestoreResult(
                    success=False, snapshot_id=data["snapshot_id"],
                    restored_documents=stats.get("total_documents", 0),
                    restored_chunks=stats.get("total_chunks", 0),
                    duration_seconds=round(time.time() - start_time, 2),
                    message=f"SQLite geri yüklendi; vektör indeksi tamamlanamadı: {exc}. Vektör indeksini yeniden oluşturun.",
                )

        # 4. İstatistikleri doğrula
        stats = dest_catalog.get_catalog_stats()
        restored_docs = stats.get("total_documents", 0)
        restored_chunks = stats.get("total_chunks", 0)
        duration = round(time.time() - start_time, 2)

        return RestoreResult(
            success=True,
            snapshot_id=data["snapshot_id"],
            restored_documents=restored_docs,
            restored_chunks=restored_chunks,
            duration_seconds=duration,
            message="Yedek başarıyla geri yüklendi ve indeksler doğrulandı.",
        )

    def list_backups(self, backup_dir: Path | str) -> list[BackupManifest]:
        """Belirtilen dizindeki tüm geçerli snapshot yedeklerini listeler."""
        b_dir = Path(backup_dir)
        if not b_dir.exists():
            return []

        manifests: list[BackupManifest] = []
        for m_file in b_dir.rglob("manifest.json"):
            try:
                with m_file.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                    manifests.append(
                        BackupManifest(
                            snapshot_id=data["snapshot_id"],
                            created_at=data["created_at"],
                            sqlite_file=data["sqlite_file"],
                            sqlite_sha256=data["sqlite_sha256"],
                            vector_file=data.get("vector_file"),
                            total_documents=data.get("total_documents", 0),
                            total_chunks=data.get("total_chunks", 0),
                            total_relations=data.get("total_relations", 0),
                            is_verified=data.get("is_verified", True),
                        )
                    )
            except Exception:
                continue

        manifests.sort(key=lambda m: m.created_at, reverse=True)
        return manifests
