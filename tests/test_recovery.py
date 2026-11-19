"""İstanbulzemin AI — Faz 8 Ağ, Güvenlik, Artımlı Senkronizasyon ve Yedekleme Testleri.

Kapsanan Senaryolar:
1. UNC ve Ağ Paylaşımı Dayanıklı Tarama (Erişilebilir ve Kapalı Bilgisayar Senaryoları).
2. Artımlı Senkronizasyon: Yeni, Değişen, Silinen Dosyaların Tespiti ve Çevrimdışı Paylaşım Koruması.
3. Rol Bazlı Erişim Denetimi (RBAC): Engineer vs Accountant/Admin için Gizli Belge Filtreleme.
4. KVKK PII Tespiti ve Maskeleme: Resmi algoritma doğrulamalı TC Kimlik No, IBAN, Telefon.
5. Bulut İzolasyonu ve Yerel Model Zorunluluğu Politikası.
6. SQLite Online Backup API ile Atomik Snapshot, SHA-256 Doğrulama ve PRAGMA integrity_check.
7. Felaketten Kurtarma (Disaster Recovery): Boş veya yeni kataloğa eksiksiz geri yükleme.
8. FastAPI Faz 8 Uç Noktaları Entegrasyon Testi.
"""

import json
from pathlib import Path
from fastapi.testclient import TestClient

from models.catalog_model import CatalogModel
from models.extractor_model import ExtractorModel
from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    NetworkShareConfig,
    SearchHit,
    SecurityPolicy,
    ShareStatus,
    UserProfile,
    UserRole,
)
from services.backup_service import BackupService
from services.incremental_sync_service import IncrementalSyncService
from services.network_scanner_service import NetworkScannerService
from services.security_service import SecurityService, is_valid_tc_kimlik
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


# ----------------------------------------------------------------------------
# 1. UNC ve Ağ Paylaşımı Dayanıklı Tarama Testleri
# ----------------------------------------------------------------------------

def test_faz8_01_unc_path_detection_and_offline_computer_resilience(tmp_path: Path):
    """Erişilemeyen veya kapalı bir bilgisayara ait ağ yolu çökmeye yol açmamalı, OFFLINE olarak raporlanmalıdır."""
    policy = SecurityPolicy(allowed_roots=[tmp_path])
    scanner = NetworkScannerService(security_policy=policy)

    # UNC path format kontrolü
    assert scanner.is_unc_path(r"\\192.168.1.50\arsiv") is True
    assert scanner.is_unc_path(r"//server/share") is True
    assert scanner.is_unc_path(r"C:\Yerel\Klasor") is False

    # Kapalı bilgisayar senaryosu
    offline_share = NetworkShareConfig(
        share_id="share_offline_01",
        name="Saha Bilgisayari (Kapali)",
        path=r"\\KAPALI-LAPTOP\geoteknik_raporlar",
    )
    result, records = scanner.scan_share(offline_share)

    assert result.status in (ShareStatus.UNREACHABLE, ShareStatus.OFFLINE)
    assert result.files_found == 0
    assert result.error_message is not None
    assert len(records) == 0


def test_faz8_02_online_share_scanning_and_inventory(tmp_path: Path):
    """Aktif ve erişilebilir bir klasör/paylaşım tarandığında dosyalar ve boyutlar doğru kaydedilmelidir."""
    share_dir = tmp_path / "muhasebe_paylasim"
    share_dir.mkdir()
    f1 = share_dir / "sozlesme.txt"
    f1.write_text("Sözleşme bedeli 2.000.000 TL olarak belirlenmiştir.", encoding="utf-8")
    f2 = share_dir / "notlar.txt"
    f2.write_text("Zemin etüt kontrol notları.", encoding="utf-8")

    policy = SecurityPolicy(allowed_roots=[tmp_path])
    scanner = NetworkScannerService(security_policy=policy)

    online_share = NetworkShareConfig(
        share_id="share_muhasebe",
        name="Muhasebe-PC",
        path=str(share_dir),
    )
    result, records = scanner.scan_share(online_share)

    assert result.status == ShareStatus.ONLINE
    assert result.files_found == 2
    assert result.bytes_found > 0
    assert result.error_message is None
    assert len(records) == 2


# ----------------------------------------------------------------------------
# 2. Artımlı Değişim ve Silinme Tespiti (Incremental Sync) Testleri
# ----------------------------------------------------------------------------

def test_faz8_03_incremental_sync_additions_modifications_and_deletions(tmp_path: Path):
    """Yeni eklenen, değiştirilen ve silinen dosyalar artımlı senkronizasyonla eksiksiz güncellenmelidir."""
    share_dir = tmp_path / "proje_arsiv"
    share_dir.mkdir()
    f1 = share_dir / "rapor.txt"
    f1.write_text("Versiyon 1 ilk metin.", encoding="utf-8")

    catalog = CatalogModel(db_path=":memory:")
    policy = SecurityPolicy(allowed_roots=[tmp_path])
    sync_service = IncrementalSyncService(catalog=catalog, security_policy=policy)

    share = NetworkShareConfig(share_id="s1", name="Proje Klasoru", path=str(share_dir))

    # 1. Adım: İlk senkronizasyon (f1 yeni dosya olarak eklenmeli)
    rep1 = sync_service.sync_shares([share])
    assert str(f1.resolve()) in rep1.added_files
    assert len(rep1.modified_files) == 0
    assert len(rep1.deleted_files) == 0
    assert len(catalog.get_all_documents()) == 1

    # 2. Adım: f1 değiştirildi, f2 yeni eklendi
    f1.write_text("Versiyon 2 guncellenmis metin.", encoding="utf-8")
    f2 = share_dir / "ek_hesap.txt"
    f2.write_text("Ek hesaplama tablosu verileri.", encoding="utf-8")

    rep2 = sync_service.sync_shares([share])
    assert str(f2.resolve()) in rep2.added_files
    assert str(f1.resolve()) in rep2.modified_files
    assert len(catalog.get_all_documents()) == 2

    # 3. Adım: f2 silindi
    f2.unlink()
    rep3 = sync_service.sync_shares([share])
    assert str(f2.resolve()) in rep3.deleted_files
    assert len(catalog.get_all_documents()) == 1


def test_faz8_04_offline_share_does_not_delete_catalog_records(tmp_path: Path):
    """KRİTİK GÜVENLİK: Bilgisayar kapalı veya ağ koptuğunda katalogdaki kayıtlar ASLA silinmemelidir."""
    share_dir = tmp_path / "saha_laptop"
    share_dir.mkdir()
    f1 = share_dir / "saha_log.txt"
    f1.write_text("Saha fore kazık imalat logu.", encoding="utf-8")

    catalog = CatalogModel(db_path=":memory:")
    policy = SecurityPolicy(allowed_roots=[tmp_path])
    sync_service = IncrementalSyncService(catalog=catalog, security_policy=policy)

    share = NetworkShareConfig(share_id="saha", name="Saha-Laptop", path=str(share_dir))

    # İlk taramada belge kaydedildi
    rep1 = sync_service.sync_shares([share])
    assert len(catalog.get_all_documents()) == 1

    # Bilgisayar kapandı veya ağ yolu koptu (yolu ulaşılamaz yapıyoruz)
    offline_share = NetworkShareConfig(
        share_id="saha",
        name="Saha-Laptop (Kapali)",
        path=r"\\KAPALI-LAPTOP\paylasim",
    )
    rep2 = sync_service.sync_shares([offline_share])

    # Silinen dosya olmamalı, veritabanındaki 1 belge sağlam kalmalı
    assert len(rep2.deleted_files) == 0
    assert len(catalog.get_all_documents()) == 1


# ----------------------------------------------------------------------------
# 3. Rol Bazlı Erişim Denetimi (RBAC) ve Gizlilik Testleri
# ----------------------------------------------------------------------------

def test_faz8_05_role_based_access_control_filters_confidential_docs():
    """Mühendis veya genel kullanıcı rolü CONFIDENTIAL (bordro/maaş) belgeleri görememelidir."""
    sec = SecurityService()

    engineer = UserProfile(username="ahmet_muhendis", role=UserRole.ENGINEER)
    accountant = UserProfile(username="ayse_muhasebe", role=UserRole.ACCOUNTANT)
    admin = UserProfile(username="admin_kullanici", role=UserRole.ADMIN)

    # Temel izin denetimi
    assert sec.can_user_access_document(engineer, ConfidentialityLevel.PUBLIC) is True
    assert sec.can_user_access_document(engineer, ConfidentialityLevel.INTERNAL) is True
    assert sec.can_user_access_document(engineer, ConfidentialityLevel.CONFIDENTIAL) is False

    assert sec.can_user_access_document(accountant, ConfidentialityLevel.CONFIDENTIAL) is True
    assert sec.can_user_access_document(admin, ConfidentialityLevel.CONFIDENTIAL) is True

    # Liste filtreleme denetimi
    sample_docs = [
        {"id": 1, "file_name": "zemin_etut.pdf", "confidentiality": "internal"},
        {"id": 2, "file_name": "2024_mayis_bordro.xlsx", "confidentiality": "confidential"},
        {"id": 3, "file_name": "kamu_ihale_ilani.pdf", "confidentiality": "public"},
    ]

    filtered_for_engineer = sec.filter_documents_for_user(sample_docs, engineer)
    assert len(filtered_for_engineer) == 2
    assert all(d["file_name"] != "2024_mayis_bordro.xlsx" for d in filtered_for_engineer)

    filtered_for_accountant = sec.filter_documents_for_user(sample_docs, accountant)
    assert len(filtered_for_accountant) == 3


# ----------------------------------------------------------------------------
# 4. KVKK PII Tespiti ve Maskeleme Testleri
# ----------------------------------------------------------------------------

def test_faz8_06_kvkk_pii_detection_and_masking():
    """Resmi T.C. Kimlik No algoritması, IBAN ve telefon numaraları tespit edilip maskelenmelidir."""
    sec = SecurityService()

    # Geçerli algoritmalı TC Kimlik örneği (10000000146 -> 1. kural: 7-0=7 != 4; geçerli bir algoritma kuralı)
    # Standart algoritma test:
    # d = 1, 0, 7, 5, 8, 4, 3, 2, 6, 9, 7
    # odd: 1+7+8+3+6=25; even: 0+5+4+2=11 -> 25*7 - 11 = 175 - 11 = 164 -> mod 10 = 4 (10th digit is 4).
    # Let's verify a valid TC: "10758432640" (first 10 sum = 40 -> mod 10 = 0 -> 11th digit is 0)
    valid_tc = "10758432640"
    assert is_valid_tc_kimlik(valid_tc) is True
    assert is_valid_tc_kimlik("12345678901") is False  # Rastgele 11 hane checksum tutmaz

    text = f"Personel TC: {valid_tc}, IBAN: TR330006100511123456789012 ve Tel: 0532 987 65 43 ile bildirildi."
    
    assert sec.has_pii(text) is True
    pii = sec.detect_pii(text)
    assert valid_tc in pii["tc_kimlik"]
    assert len(pii["iban"]) == 1
    assert len(pii["phone"]) == 1

    masked = sec.mask_pii(text)
    # Maskelenmiş metinde tam TC ve IBAN bulunmamalı
    assert valid_tc not in masked
    assert "107*****640" in masked
    assert "TR33 **** **** **** **** **** 12" in masked
    assert "0532 *** ** 43" in masked


# ----------------------------------------------------------------------------
# 5. Bulut İzolasyonu ve Yerel Model Zorunluluğu Testi
# ----------------------------------------------------------------------------

def test_faz8_07_cloud_isolation_enforces_local_ollama_model():
    """Confidential belge veya PII içeren metinler buluta (Gemini) gönderilmek istendiğinde yerel modele (Ollama) zorlanmalıdır."""
    sec = SecurityService()

    # 1. Confidential belge
    provider, downgraded, reason = sec.enforce_ai_routing(
        confidentiality=ConfidentialityLevel.CONFIDENTIAL,
        content_sample="Şirket yönetim kurulu maaş artış kararı.",
        requested_provider="gemini",
    )
    assert provider == "ollama"
    assert downgraded is True
    assert "CONFIDENTIAL" in reason

    # 2. PII içeren metin
    valid_tc = "10758432640"
    provider_pii, downgraded_pii, _ = sec.enforce_ai_routing(
        confidentiality=ConfidentialityLevel.INTERNAL,
        content_sample=f"Personel bordro no ve TC: {valid_tc}",
        requested_provider="gemini",
    )
    assert provider_pii == "ollama"
    assert downgraded_pii is True

    # 3. Normal teknik zemin raporu
    provider_ok, downgraded_ok, _ = sec.enforce_ai_routing(
        confidentiality=ConfidentialityLevel.INTERNAL,
        content_sample="Zemin taşıma gücü q_u = 220 kPa olarak hesaplandı.",
        requested_provider="gemini",
    )
    assert provider_ok == "gemini"
    assert downgraded_ok is False


# ----------------------------------------------------------------------------
# 6. SQLite Online Backup API ve Felaketten Kurtarma (Disaster Recovery) Testleri
# ----------------------------------------------------------------------------

def test_faz8_08_consistent_backup_creation_and_sha256_verification(tmp_path: Path):
    """Canlı SQLite veritabanından atomik snapshot alınmalı, SHA-256 ve PRAGMA integrity_check başarılı olmalıdır."""
    db_file = tmp_path / "live_catalog.db"
    catalog = CatalogModel(db_path=db_file)

    # Test verisi ekle
    rec = FileInventoryRecord(
        path=str(tmp_path / "hesap.xlsx"),
        name="hesap.xlsx",
        extension=".xlsx",
        category=FileCategory.EXCEL,
        size_bytes=1024,
        modified_at="2026-11-12T12:00:00Z",
        sha256="abc123sha",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text="Fore kazık imalat metrajı: 450 metre.",
        char_start=0,
        char_end=37,
    )
    catalog.upsert_document(rec, chunks=[chunk], cells=[])

    backup_service = BackupService(catalog=catalog)
    backup_dir = tmp_path / "backups"

    # Backup oluştur
    manifest = backup_service.create_backup(backup_dir=backup_dir)
    assert manifest.total_documents == 1
    assert manifest.total_chunks == 1
    assert manifest.sqlite_sha256 is not None

    # Doğrulama çalıştır
    manifest_file = backup_dir / manifest.snapshot_id / "manifest.json"
    is_valid, msg = backup_service.verify_backup(manifest_file)
    assert is_valid is True
    assert "Yedek bütünlüğü başarıyla doğrulandı" in msg


def test_faz8_09_disaster_recovery_restore_into_fresh_catalog(tmp_path: Path):
    """Bozulan veya sıfırlanan bir sistemde yedekten tam kurtarma (Restore) başarıyla gerçekleştirilmelidir."""
    # Kaynak veritabanı
    src_db = tmp_path / "source_archive.db"
    src_catalog = CatalogModel(db_path=src_db)
    rec = FileInventoryRecord(
        path=str(tmp_path / "sozlesme.docx"),
        name="sozlesme.docx",
        extension=".docx",
        category=FileCategory.WORD,
        size_bytes=2048,
        modified_at="2026-11-12T10:00:00Z",
        sha256="docsha123",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text="Madde 5: İmalat süresi 180 iş günüdür.",
        char_start=0,
        char_end=37,
    )
    src_catalog.upsert_document(rec, chunks=[chunk], cells=[])

    backup_dir = tmp_path / "backups"
    backup_service = BackupService(catalog=src_catalog)
    manifest = backup_service.create_backup(backup_dir=backup_dir)
    manifest_file = backup_dir / manifest.snapshot_id / "manifest.json"

    # Sıfır / boş yeni katalog
    dest_db = tmp_path / "restored_archive.db"
    dest_catalog = CatalogModel(db_path=dest_db)
    assert len(dest_catalog.get_all_documents()) == 0

    # Yedekten geri yükleme
    restore_res = backup_service.restore_backup(manifest_file, target_catalog=dest_catalog)
    assert restore_res.success is True
    assert restore_res.restored_documents == 1
    assert restore_res.restored_chunks == 1

    # Geri yüklenen veritabanında FTS araması çalışıyor mu?
    hits = dest_catalog.search_fts5("imalat suresi")
    assert len(hits) > 0
    assert "180 iş günü" in hits[0].snippet


# ----------------------------------------------------------------------------
# 7. FastAPI Faz 8 Uç Noktaları Entegrasyon Testi
# ----------------------------------------------------------------------------

def test_faz8_10_fastapi_network_and_backup_endpoints(tmp_path: Path):
    """FastAPI üzerinde ağ paylaşımları, KVKK maskeleme, AI routing ve backup uç noktaları test edilmelidir."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "api_test.db")
    app = create_app(main_vm)
    client = TestClient(app)

    # 1. Paylaşım kaydetme
    reg_res = client.post(
        "/api/network/shares",
        json={
            "share_id": "share_api_1",
            "name": "Yerel Test Arsivi",
            "path": str(tmp_path),
            "read_only": True,
        },
    )
    assert reg_res.status_code == 200
    assert reg_res.json()["success"] is True

    # 2. Paylaşımları listeleme
    list_res = client.get("/api/network/shares")
    assert list_res.status_code == 200
    assert len(list_res.json()) >= 1

    # 3. KVKK Maskeleme uç noktası
    valid_tc = "10758432640"
    mask_res = client.post(
        "/api/security/mask-pii",
        json={"text": f"TC: {valid_tc} nolu personelin kaydı yapıldı."},
    )
    assert mask_res.status_code == 200
    assert mask_res.json()["has_pii"] is True
    assert "107*****640" in mask_res.json()["masked_text"]

    # 4. AI Policy denetimi uç noktası
    policy_res = client.post(
        "/api/security/verify-policy",
        json={
            "confidentiality": "confidential",
            "content_sample": "Maaş bordrosu",
            "requested_provider": "gemini",
        },
    )
    assert policy_res.status_code == 200
    assert policy_res.json()["selected_provider"] == "ollama"
    assert policy_res.json()["downgraded_to_local"] is True

    # 5. Yedek oluşturma ve doğrulama uç noktaları
    bdir = tmp_path / "api_backups"
    backup_res = client.post(
        "/api/backup/create",
        json={"backup_dir": str(bdir)},
    )
    assert backup_res.status_code == 200
    snap_id = backup_res.json()["snapshot_id"]
    assert snap_id.startswith("snap_")

    main_vm.close()


def test_faz8_11_spaced_iban_kvkk_detection_masking_and_cloud_block():
    """Boşluklu Türkçe IBAN (TR33 0006 ...) tespit edilip maskelenmeli ve buluta gönderilmemelidir."""
    sec = SecurityService()
    spaced = "Ödeme için IBAN: tr33 0006 1005 1112 3456 7890 12 ve tel 5321234567 kullanılacaktır."

    assert sec.has_pii(spaced) is True
    pii = sec.detect_pii(spaced)
    assert len(pii["iban"]) == 1
    assert len(pii["phone"]) == 1

    masked = sec.mask_pii(spaced)
    assert "0006" not in masked
    assert "TR33 **** **** **** **** **** 12" in masked
    assert "532 *** ** 67" in masked
    assert sec.has_pii(masked) is False  # Maskeleme sonrası tekrar PII yakalanmamalı

    provider, downgraded, _ = sec.enforce_ai_routing(
        confidentiality=ConfidentialityLevel.INTERNAL,
        content_sample=spaced,
        requested_provider="gemini",
    )
    assert provider == "ollama"
    assert downgraded is True


def test_faz8_12_backup_records_relations_and_verify_endpoint(tmp_path: Path):
    """BackupManifest ilişki sayısını doğru kaydetmeli ve /api/backup/verify bozuk/dış yedekleri reddetmelidir."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "rel_backup.db")
    try:
        archive_dir = tmp_path / "archive"
        archive_dir.mkdir()
        doc_path = archive_dir / "sozlesme.txt"
        doc_path.write_text("Proje IZM-2026-01 sözleşme belgesi.", encoding="utf-8")
        main_vm.scan_vm.run_archive_scan([archive_dir])
        doc_id = next(int(d["id"]) for d in main_vm.engine.catalog.get_all_documents() if d["file_name"] == "sozlesme.txt")
        rels = main_vm.engine.link_document_relations(doc_id)
        assert len(rels) >= 1

        app = create_app(main_vm)
        client = TestClient(app)

        bdir = tmp_path / "backups"
        create_res = client.post("/api/backup/create", json={"backup_dir": str(bdir)})
        assert create_res.status_code == 200
        data = create_res.json()
        assert data["total_relations"] == len(rels)

        manifest_path = bdir / data["snapshot_id"] / "manifest.json"
        verify_ok = client.post("/api/backup/verify", json={"manifest_path": str(manifest_path)})
        assert verify_ok.status_code == 200
        assert verify_ok.json()["valid"] is True

        # İzin verilen kök dışındaki yol -> 403
        outside = tmp_path.parent / "dis_manifest.json"
        verify_outside = client.post("/api/backup/verify", json={"manifest_path": str(outside)})
        assert verify_outside.status_code == 403

        # Yedek veritabanı bozulursa SHA-256 doğrulaması reddetmeli
        sqlite_snap = bdir / data["snapshot_id"] / data["sqlite_file"]
        sqlite_snap.write_bytes(b"corrupted")
        verify_bad = client.post("/api/backup/verify", json={"manifest_path": str(manifest_path)})
        assert verify_bad.status_code == 200
        assert verify_bad.json()["valid"] is False
    finally:
        main_vm.close()


def test_faz8_13_incremental_sync_removes_deleted_vectors(tmp_path: Path):
    """Artımlı senkronizasyon diskten silinen belgenin Qdrant vektörlerini de temizlemelidir."""
    share_dir = tmp_path / "izlenen"
    share_dir.mkdir()
    f1 = share_dir / "geoteknik.txt"
    f1.write_text("Sondaj derinliği 25 metre olarak ölçüldü.", encoding="utf-8")

    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "sync_vec.db")
    try:
        main_vm.auth_vm.register_share(
            NetworkShareConfig(share_id="s_vec", name="İzlenen", path=str(share_dir), read_only=True)
        )
        rep1 = main_vm.auth_vm.run_incremental_sync()
        assert str(f1.resolve()) in rep1["added_files"]
        if main_vm.engine.vector_store.enabled:
            assert main_vm.engine.vector_store.count_level_points(3) >= 1

        # Dosya diskten silinir ve tekrar sync çalıştırılır
        f1.unlink()
        rep2 = main_vm.auth_vm.run_incremental_sync()
        assert str(f1.resolve()) in rep2["deleted_files"]
        assert len(main_vm.engine.catalog.get_all_documents()) == 0
        if main_vm.engine.vector_store.enabled:
            assert main_vm.engine.vector_store.count_level_points(3) == 0
    finally:
        main_vm.close()

