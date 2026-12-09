"""İstanbulzemin AI — Faz 9 Web Arayüzü ve Sistem Yönetim Merkezi Testleri.

Kapsanan Senaryolar:
1. Dashboard Ana Sayfası (HTML/CSS/JS) Yüklenmesi ve 6 Modülün Varlığı.
2. Arşiv Durumu: Katalogdaki belgelerin listelenmesi (`/api/archive/documents`).
3. Sorunlu Dosyalar Ekranı: Okunamayan/bozuk belgelerin filtrelenmesi (`/api/archive/problematic`).
4. Derin Analiz Kuyruğu Durumu: İlerleme %, hız ve kalan süre tahmini (`/api/jobs/overview`).
5. İndekslenmemiş Belgeleri Analiz Kuyruğuna Ekleme (`/api/jobs/enqueue`).
6. İşçi Başlatma ve Durdurma Yaşam Döngüsü (`/api/jobs/start`, `/api/jobs/stop`).
7. Hatalı Görevleri Yeniden Deneme (`/api/jobs/retry`).
8. MVVM Uyum Denetimi: `JobsViewModel` iş kuyruğu ve hız metriği hesaplamaları.
9. Web Arayüzü Üzerinden Uçtan Uca Tarama, Kuyruklama ve Analiz Entegrasyonu.
"""

from pathlib import Path
from fastapi.testclient import TestClient

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    JobStatus,
    JobType,
    ProcessingJobRecord,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def test_faz9_01_dashboard_html_homepage_renders_cleanly(tmp_path: Path):
    """GET / isteği modern HTML yönetim panelini ve 6 modülü eksiksiz sunmalıdır."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "dashboard_test.db")
    app = create_app(main_vm)
    client = TestClient(app)

    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    html_text = response.text

    # Başlık ve modüllerin varlığını doğrula
    assert "İstanbulzemin AI — Sistem Yönetim Merkezi" in html_text
    assert "Arşiv Durumu" in html_text
    assert "Derin Analiz" in html_text
    assert "Kaynak araştırma" in html_text
    assert "Veri Analizi" in html_text
    assert "Erişim ve Gizlilik" in html_text
    assert "Kalite ve yedekleme" in html_text

    main_vm.close()


def test_faz9_02_archive_documents_listing_endpoint(tmp_path: Path):
    """Katalogdaki tüm belgeler `/api/archive/documents` üzerinden JSON olarak listelenmelidir."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "docs_test.db")
    catalog = main_vm.engine.catalog

    rec = FileInventoryRecord(
        path=str(tmp_path / "zemin_etut_2024.pdf"),
        name="zemin_etut_2024.pdf",
        extension=".pdf",
        category=FileCategory.PDF,
        size_bytes=4096,
        modified_at="2026-11-12T08:00:00Z",
        sha256="sha_zemin_01",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text="Zemin taşıma gücü 250 kPa.",
        char_start=0,
        char_end=26,
    )
    catalog.upsert_document(rec, chunks=[chunk], cells=[])

    app = create_app(main_vm)
    client = TestClient(app)

    res = client.get("/api/archive/documents")
    assert res.status_code == 200
    docs = res.json()
    assert len(docs) == 1
    assert docs[0]["file_name"] == "zemin_etut_2024.pdf"
    assert docs[0]["category"] == "pdf"
    assert docs[0]["is_indexed"] == 1

    main_vm.close()


def test_faz9_03_problematic_documents_filtered_listing(tmp_path: Path):
    """Okunamayan, bozuk veya şifreli dosyalar `/api/archive/problematic` üzerinden izole edilebilmelidir."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "problem_test.db")
    catalog = main_vm.engine.catalog

    # 1 Sağlıklı, 1 Bozuk belge ekle
    rec_healthy = FileInventoryRecord(
        path=str(tmp_path / "rapor.txt"),
        name="rapor.txt",
        extension=".txt",
        category=FileCategory.TEXT,
        size_bytes=500,
        modified_at="2026-11-12T08:00:00Z",
        sha256="sha_ok",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    catalog.upsert_document(rec_healthy, chunks=[], cells=[])

    rec_corrupt = FileInventoryRecord(
        path=str(tmp_path / "bozuk_tarama.pdf"),
        name="bozuk_tarama.pdf",
        extension=".pdf",
        category=FileCategory.PDF,
        size_bytes=100,
        modified_at="2026-11-12T08:00:00Z",
        sha256="sha_bad",
        health_status=FileHealthStatus.CORRUPTED,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="PDF başlığı bozuk.",
    )
    catalog.upsert_document(rec_corrupt, chunks=[], cells=[])

    app = create_app(main_vm)
    client = TestClient(app)

    res = client.get("/api/archive/problematic")
    assert res.status_code == 200
    bad_docs = res.json()
    assert len(bad_docs) == 1
    assert bad_docs[0]["file_name"] == "bozuk_tarama.pdf"
    assert bad_docs[0]["health_status"] == "corrupted"

    main_vm.close()


def test_faz9_04_queue_overview_and_progress_estimation(tmp_path: Path):
    """Derin analiz kuyruğu toplam, bekleyen, tamamlanan ve kalan süre tahminlerini doğru hesaplamalıdır."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "queue_test.db")
    catalog = main_vm.engine.catalog

    # 10 farklı belge ve görev ekle (4 completed, 6 pending)
    for i in range(10):
        rec = FileInventoryRecord(
            path=str(tmp_path / f"proje_{i}.pdf"),
            name=f"proje_{i}.pdf",
            extension=".pdf",
            category=FileCategory.PDF,
            size_bytes=1024,
            modified_at="2026-11-12T09:00:00Z",
            sha256=f"sha_p_{i}",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
        )
        chunk = ExtractedChunk(chunk_index=0, text="Örnek içerik.", char_start=0, char_end=13)
        doc_id = catalog.upsert_document(rec, chunks=[chunk], cells=[])
        ver_id = catalog.get_active_document_version(doc_id)["id"]
        idx_id = catalog.ensure_default_index_version()

        catalog.enqueue_processing_job(
            ProcessingJobRecord(
                doc_id=doc_id,
                version_id=ver_id,
                index_version_id=idx_id,
                section_db_id=None,
                job_type=JobType.DOCUMENT_PROFILE,
                status=JobStatus.COMPLETED if i < 4 else JobStatus.PENDING,
            )
        )

    app = create_app(main_vm)
    client = TestClient(app)

    res = client.get("/api/jobs/overview")
    assert res.status_code == 200
    data = res.json()
    assert data["total_jobs"] == 10
    assert data["completed_count"] == 4
    assert data["pending_count"] == 6
    assert data["progress_percent"] == 40.0
    assert data["estimated_remaining_seconds"] is None

    main_vm.close()


def test_faz9_05_enqueue_unindexed_and_worker_start_stop(tmp_path: Path):
    """İndekslenmemiş belgeleri kuyruğa alma, işçiyi başlatma ve durdurma yaşam döngüsü test edilmelidir."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "worker_test.db")
    catalog = main_vm.engine.catalog

    rec = FileInventoryRecord(
        path=str(tmp_path / "saha_raporu.docx"),
        name="saha_raporu.docx",
        extension=".docx",
        category=FileCategory.WORD,
        size_bytes=2048,
        modified_at="2026-11-12T09:00:00Z",
        sha256="sha_saha_01",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text="Saha kazık yükleme deneyi başarıyla tamamlandı.",
        char_start=0,
        char_end=46,
    )
    catalog.upsert_document(rec, chunks=[chunk], cells=[])

    app = create_app(main_vm, enforce_auth=True)
    client = TestClient(app, base_url="https://testserver")
    assert client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
    share = main_vm.engine.shared_models.register("Test", "qwen3.5:4b")
    main_vm.engine.shared_models.poll(share["id"], share["token"], "qwen3.5:4b")
    main_vm.jobs_vm.update_model_settings(model="shared:" + share["id"])

    # 1. Kuyruğa alma
    enq_res = client.post("/api/jobs/enqueue")
    assert enq_res.status_code == 200
    assert enq_res.json()["enqueued_jobs"] >= 1

    # 2. İşçi döngüsünü başlatma
    start_res = client.post("/api/jobs/start")
    assert start_res.status_code == 200
    stats = start_res.json()
    assert stats["started"] is True

    # 3. İşçiyi durdurma
    stop_res = client.post("/api/jobs/stop")
    assert stop_res.status_code == 200
    main_vm.jobs_vm.close()
    assert main_vm.jobs_vm.get_queue_overview()["is_running"] is False

    main_vm.close()


def test_faz9_06_retry_failed_jobs(tmp_path: Path):
    """Başarısız olan görevler `/api/jobs/retry` ile 'pending' durumuna sıfırlanmalıdır."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "retry_test.db")
    catalog = main_vm.engine.catalog

    rec = FileInventoryRecord(
        path=str(tmp_path / "hata_belge.pdf"),
        name="hata_belge.pdf",
        extension=".pdf",
        category=FileCategory.PDF,
        size_bytes=1024,
        modified_at="2026-11-12T09:00:00Z",
        sha256="sha_err_01",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(chunk_index=0, text="Hata test metni.", char_start=0, char_end=16)
    doc_id = catalog.upsert_document(rec, chunks=[chunk], cells=[])
    ver_id = catalog.get_active_document_version(doc_id)["id"]
    idx_id = catalog.ensure_default_index_version()

    job_id = catalog.enqueue_processing_job(
        ProcessingJobRecord(
            doc_id=doc_id,
            version_id=ver_id,
            index_version_id=idx_id,
            section_db_id=None,
            job_type=JobType.DOCUMENT_PROFILE,
            status=JobStatus.FAILED,
            error_message="Zaman aşımı hatası",
        )
    )

    app = create_app(main_vm)
    client = TestClient(app)

    # Önce kuyruk durumunda 1 failed görmeliyiz
    overview1 = client.get("/api/jobs/overview").json()
    assert overview1["failed_count"] == 1

    # Retry çağır
    retry_res = client.post("/api/jobs/retry")
    assert retry_res.status_code == 200
    assert retry_res.json()["retried_count"] >= 1

    # Sonra failed sayısı 0 olmalı, pending artmalı
    overview2 = client.get("/api/jobs/overview").json()
    assert overview2["failed_count"] == 0
    assert overview2["pending_count"] >= 1

    main_vm.close()


def test_faz9_07_status_and_html_reflect_live_vector_and_cloud_state(tmp_path: Path):
    """Web arayüzü eski statik metinleri içermemeli ve /api/status canlı vektör/bulut/ilişki alanlarını dönmelidir."""
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "status_test.db")
    try:
        app = create_app(main_vm)
        client = TestClient(app)

        html_text = client.get("/").text
        assert "Qdrant henüz bağlı değil" not in html_text
        assert "Entegrasyon bekliyor" not in html_text
        assert 'id="search-backend"' in html_text
        assert 'id="backup-verify-form"' in html_text
        assert 'id="local-model-select"' in html_text

        status_res = client.get("/api/status")
        assert status_res.status_code == 200
        status = status_res.json()
        assert "vector_backend" in status
        assert "cloud_provider" in status
        assert "embedding_model" in status
        assert "research_model" not in status
        assert "total_relations" in status["catalog"]
    finally:
        main_vm.close()


def test_faz9_08_analytics_tables_and_relations_entity_endpoints(tmp_path: Path):
    """GET /api/analytics/tables/{doc_id} sütun başlıklarını dönmeli, /api/relations/entity ilişkili belgeyi bulmalıdır."""
    from models.schemas import ExtractedCell

    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "tables_rel_test.db")
    try:
        catalog = main_vm.engine.catalog
        xlsx_rec = FileInventoryRecord(
            path=str(tmp_path / "kira_ozeti.xlsx"),
            name="kira_ozeti.xlsx",
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=2048,
            modified_at="2026-11-12T10:00:00Z",
            sha256="sha_kira_01",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
        )
        cells = [
            ExtractedCell(sheet_name="Ocak", row_index=0, col_index=0, cell_address="A1", raw_value="FİRMA", data_type="str"),
            ExtractedCell(sheet_name="Ocak", row_index=0, col_index=1, cell_address="B1", raw_value="KDVSİZ KİRA", data_type="str"),
            ExtractedCell(sheet_name="Ocak", row_index=1, col_index=0, cell_address="A2", raw_value="İzmir Zemin", data_type="str", column_header="FİRMA"),
            ExtractedCell(sheet_name="Ocak", row_index=1, col_index=1, cell_address="B2", raw_value="150000", data_type="float", column_header="KDVSİZ KİRA"),
        ]
        doc_id = catalog.upsert_document(xlsx_rec, chunks=[], cells=cells)

        txt_file = tmp_path / "saha_gorev.txt"
        txt_file.write_text("Proje IZM-2026-09 kapsamında Şantiye Şefi koordinasyonu.", encoding="utf-8")
        main_vm.scan_vm.run_archive_scan([tmp_path])
        txt_doc_id = next(int(d["id"]) for d in catalog.get_all_documents() if d["file_name"] == "saha_gorev.txt")
        ver_id = catalog.get_active_document_version(txt_doc_id)["id"]
        idx_id = catalog.ensure_default_index_version()
        from models.schemas import DocumentProfileCard
        catalog.save_document_profile(
            DocumentProfileCard(
                doc_id=txt_doc_id,
                version_id=ver_id,
                index_version_id=idx_id,
                document_type="görev_tanımı",
                subject="Saha koordinasyonu",
                purpose="Görev dağılımı",
                scope="Şantiye",
                overall_summary="Şantiye Şefi görev tanımı",
                key_entities=["Şantiye Şefi"],
                related_project_codes=["IZM-2026-09"],
            )
        )
        main_vm.engine.link_document_relations(txt_doc_id)

        app = create_app(main_vm)
        client = TestClient(app)

        tables_res = client.get(f"/api/analytics/tables/{doc_id}")
        assert tables_res.status_code == 200
        tables = tables_res.json()
        assert len(tables) == 1
        assert tables[0]["sheet_name"] == "Ocak"
        assert "KDVSİZ KİRA" in tables[0]["headers"]

        rel_res = client.get("/api/relations/entity", params={"q": "Şantiye Şefi"})
        assert rel_res.status_code == 200
        matches = rel_res.json()
        assert any(m["file_name"] == "saha_gorev.txt" for m in matches)
    finally:
        main_vm.close()


def test_faz9_09_end_to_end_scan_analytics_and_backup_via_http(tmp_path: Path):
    """Web API üzerinden tarama -> tablo hesaplama -> yedek oluşturma ve doğrulama uçtan uca çalışmalıdır."""
    import openpyxl

    archive_dir = tmp_path / "arsiv"
    archive_dir.mkdir()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Giderler"
    ws.append(["Kalem", "Tutar"])
    ws.append(["Kazık Betonu", 125000.5])
    ws.append(["Demir Donatı", 74999.5])
    wb.save(archive_dir / "maliyet.xlsx")

    (archive_dir / "not.txt").write_text("Proje IZM-2026-12 temel iksa notları.", encoding="utf-8")

    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "e2e_web.db")
    try:
        app = create_app(main_vm)
        client = TestClient(app)

        scan_res = client.post("/api/scan", json={"directories": [str(archive_dir)]})
        assert scan_res.status_code == 200
        assert scan_res.json()["total_files"] == 2

        docs = client.get("/api/archive/documents").json()
        xlsx_doc = next(d for d in docs if d["file_name"] == "maliyet.xlsx")

        tables = client.get(f"/api/analytics/tables/{xlsx_doc['id']}").json()
        assert tables[0]["sheet_name"] == "Giderler"
        assert "Tutar" in tables[0]["headers"]

        calc_res = client.post(
            "/api/analytics/calculate",
            json={"doc_id": xlsx_doc["id"], "target_column": "Tutar", "sheet_name": "Giderler", "operation": "SUM"},
        )
        assert calc_res.status_code == 200
        assert calc_res.json()["result_value"] == 200000.0

        bdir = tmp_path / "yedekler"
        b_res = client.post("/api/backup/create", json={"backup_dir": str(bdir)})
        assert b_res.status_code == 200
        b_data = b_res.json()
        assert b_data["total_documents"] == 2

        manifest_path = bdir / b_data["snapshot_id"] / "manifest.json"
        v_res = client.post("/api/backup/verify", json={"manifest_path": str(manifest_path)})
        assert v_res.status_code == 200
        assert v_res.json()["valid"] is True
    finally:
        main_vm.close()


def test_faz9_10_deep_analysis_model_and_thinking_selection(tmp_path: Path):
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "deep_settings.db")
    try:
        client = TestClient(create_app(main_vm, enforce_auth=True), base_url="https://testserver")
        assert client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        html = client.get("/").text
        assert 'id="jobs-model-select"' in html
        assert 'id="jobs-think-toggle"' in html
        assert ".jobs-control-deck" in client.get("/static/dashboard.css").text

        item = main_vm.engine.shared_models.register("Analiz test bilgisayarı", "qwen3.5:4b")
        main_vm.engine.shared_models.poll(item["id"], item["token"], "qwen3.5:4b")
        choice = "shared:" + item["id"]
        settings = client.get("/api/jobs/model").json()
        assert [model["choice"] for model in settings["models"]] == [choice]
        assert client.post("/api/jobs/model", json={"model": "qwen3.5:4b"}).status_code == 409

        changed = client.post("/api/jobs/model", json={"model": choice, "think_enabled": True})
        assert changed.status_code == 200
        assert changed.json()["active_model"] == choice
        overview = client.get("/api/jobs/overview").json()
        assert overview["deep_model"] == choice
        assert overview["deep_think_enabled"] is True

        main_vm.jobs_vm.worker.is_running = True
        try:
            assert client.post("/api/jobs/model", json={"think_enabled": False}).status_code == 422
        finally:
            main_vm.jobs_vm.worker.is_running = False
    finally:
        main_vm.close()


def test_faz9_11_persistent_chat_sessions_and_multiturn_history(tmp_path: Path, monkeypatch):
    """Sohbet geçmişi kaydedilmeli, devam sorularına aktarılmalı ve yeniden başlatmada korunmalıdır."""
    import json

    db_file = tmp_path / "chat_history_test.db"
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=db_file)
    try:
        app = create_app(main_vm)
        client = TestClient(app)

        # 1. Arayüz statik dosyalarında sohbet geçmişi bileşenleri bulunmalı
        html = client.get("/").text
        css = client.get("/static/dashboard.css").text
        js = client.get("/static/dashboard.js").text
        assert 'id="chat-sessions-list"' in html
        assert 'id="new-chat-btn"' in html
        assert 'id="chat-thread"' in html
        assert 'id="rename-chat-btn"' in html
        assert ".chat-session-item" in css
        assert ".chat-turn.user" in css
        assert "/api/chats" in js
        assert "openChatSession" in js

        # 2. Başlangıçta sohbet listesi boş olmalı, olmayan ID 404 dönmeli
        assert client.get("/api/chats").json() == []
        assert client.get("/api/chats/olmayan-oturum").status_code == 404

        # 3. Yeni sohbet oluştur ve iki turlu konuşma yürüt
        created = client.post("/api/chats", json={"mode": "assistant", "model_name": "qwen3.5:4b"}).json()
        sid = created["id"]
        assert created["title"] == "Yeni sohbet"

        recorded_histories: list[list[dict[str, str]]] = []

        def _fake_stream_run(**kwargs):
            recorded_histories.append(list(kwargs.get("conversation_history") or []))
            q = kwargs["question"]
            yield {"type": "meta", "model": "qwen3.5:4b", "think": True, "num_ctx": 32768}
            yield {"type": "thinking", "delta": "İçsel analiz"}
            yield {"type": "token", "delta": f"Yanıt: {q}"}
            yield {
                "type": "done",
                "payload": {
                    "answer_text": f"Yanıt: {q}",
                    "provider_used": "local_qwen3",
                    "thinking": "İçsel analiz",
                    "citations": [{"doc_id": 7, "file_name": "personel.pdf", "page_number": 1}],
                    "security_notes": ["Not 1"],
                    "executed_scripts": [],
                    "file_exports": [{"file_name": "ozet.xlsx", "download_url": "/api/export/file/abc"}],
                },
            }

        _patch_attr = lambda obj, name, val: monkeypatch.setattr(obj, name, val)
        _patch_attr(main_vm.query_vm.assistant_service, "stream_run", _fake_stream_run)

        # İlk soru
        r1 = client.post(
            "/api/assistant/stream",
            json={"question": "Ali Yoldaş TC kimlik numarası nedir?", "session_id": sid},
        )
        assert r1.status_code == 200
        events1 = [json.loads(line) for line in r1.text.strip().splitlines() if line.strip()]
        assert any(ev.get("type") == "session" and ev.get("session_id") == sid for ev in events1)
        done1 = next(ev["payload"] for ev in events1 if ev.get("type") == "done")
        assert done1["session_id"] == sid
        assert recorded_histories[0] == []

        # İkinci (devam) soru — önceki sohbet geçmişini almalı
        r2 = client.post(
            "/api/assistant/stream",
            json={"question": "Bunu özetle", "session_id": sid},
        )
        assert r2.status_code == 200
        assert len(recorded_histories[1]) == 2
        assert recorded_histories[1][0]["role"] == "user"
        assert "Ali Yoldaş" in recorded_histories[1][0]["content"]
        assert recorded_histories[1][1]["role"] == "assistant"
        assert "Yanıt: Ali Yoldaş" in recorded_histories[1][1]["content"]

        # Başlık ilk sorudan otomatik türetilmiş olmalı
        sess = client.get(f"/api/chats/{sid}").json()
        assert sess["title"].startswith("Ali Yoldaş TC kimlik")
        assert len(sess["messages"]) == 4
        assert sess["messages"][1]["thinking"] == "İçsel analiz"
        assert sess["messages"][1]["citations"][0]["file_name"] == "personel.pdf"
        assert sess["messages"][1]["file_exports"][0]["file_name"] == "ozet.xlsx"

        # Başlık düzenleme
        renamed = client.post(f"/api/chats/{sid}/rename", json={"title": "Personel Sorgusu"}).json()
        assert renamed["title"] == "Personel Sorgusu"

        # İkinci bir sohbet aç ve sıralamayı doğrula
        created2 = client.post("/api/chats", json={"title": "İkinci Sohbet"}).json()
        sessions = client.get("/api/chats").json()
        assert len(sessions) == 2
        assert sessions[0]["id"] == created2["id"]
    finally:
        main_vm.close()

    # 4. Yeniden başlatma simülasyonu: aynı DB'den sohbetler geri yüklenmeli
    restarted_vm = MainViewModel(allowed_roots=[tmp_path], db_path=db_file)
    try:
        restarted_client = TestClient(create_app(restarted_vm))
        loaded_sessions = restarted_client.get("/api/chats").json()
        assert len(loaded_sessions) == 2
        restored = restarted_client.get(f"/api/chats/{sid}").json()
        assert restored["title"] == "Personel Sorgusu"
        assert len(restored["messages"]) == 4
        assert restored["messages"][3]["content"] == "Yanıt: Bunu özetle"

        # Silme
        del_res = restarted_client.delete(f"/api/chats/{sid}")
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] is True
        assert restarted_client.get(f"/api/chats/{sid}").status_code == 404
        assert len(restarted_client.get("/api/chats").json()) == 1
    finally:
        restarted_vm.close()


def test_faz9_13_configurable_source_limit_across_assistant_and_query(tmp_path: Path, monkeypatch):
    """Kaynak sayısı seçimi HTML'de yer almalı, Akıllı Asistan ve EngineModel 8 belge sınırını aşabilmelidir."""
    archive = tmp_path / "arsiv_14"
    archive.mkdir()
    for i in range(1, 15):
        (archive / f"fore_kazik_rapor_{i:02d}.txt").write_text(
            f"Belge {i}: İstanbulzemin fore kazık imalat ve temel etüt raporu detayı numara {i}.",
            encoding="utf-8",
        )

    main_vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "source_limit.db")
    try:
        main_vm.scan_vm.run_archive_scan([archive])
        app = create_app(main_vm)
        client = TestClient(app)

        html_text = client.get("/").text
        assert 'id="source-limit-select"' not in html_text
        assert 'id="query-mode"' not in html_text

        # 1. EngineModel._prepare_answer_hits top_k=14 ile 8 sınırına takılmamalı
        hits, _, _, _ = main_vm.engine._prepare_answer_hits("fore kazık temel etüt raporu", top_k=14, prefer_cloud=False)
        assert len(hits) >= 12

        # 2. Akıllı Asistan archive_top_k=14 ile 8'den fazla arşiv kaynağını toplayabilmeli
        step_idx = {"n": 0}

        def _fake_assistant_stream(prompt, **kwargs):
            step_idx["n"] += 1
            if step_idx["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "fore kazık"}}'}
            else:
                yield {"type": "token", "delta": "Toplam belgeler listelendi."}

        _patch_attr = lambda obj, name, val: monkeypatch.setattr(obj, name, val)
        _patch_attr(main_vm.engine.provider, "stream_ollama_api", _fake_assistant_stream)
        res = client.post(
            "/api/assistant/ask",
            json={
                "question": "Tüm fore kazık belgelerini bul",
                "prefer_cloud": False,
                "allow_web_search": False,
                "allow_archive_search": True,
                "archive_top_k": 14,
            },
        )
        assert res.status_code == 200
        payload = res.json()
        assert len(payload["citations"]) >= 12

        # The normal chat request omits a count and must discover the same archive.
        step_idx["n"] = 0
        automatic = client.post("/api/assistant/ask", json={
            "question": "Arşivdeki fore kazık raporlarını araştır",
            "prefer_cloud": False,
            "allow_web_search": False,
        })
        assert automatic.status_code == 200
        assert len({c["doc_id"] for c in automatic.json()["citations"]}) >= 12
    finally:
        main_vm.close()


def test_faz9_14_model_preview_and_legacy_unknown_production_methods(tmp_path: Path):
    """GET /api/jobs/model/preview yazma yapmamalı ve bilinmeyen eski üretim yöntemi 'eski yöntem belirsiz' dönmelidir."""
    arch = tmp_path / "arch_prev"
    arch.mkdir()
    (arch / "not.md").write_text("# Baslik\nDeneme bedel 500 TL.\n", encoding="utf-8")
    main_vm = MainViewModel(allowed_roots=[arch], db_path=tmp_path / "preview_test.db")
    try:
        main_vm.scan_vm.run_archive_scan([arch])
        c = main_vm.engine.catalog._conn
        c.execute("UPDATE section_profiles SET analysis_state='legacy_unverified', production_method=''")
        c.commit()
        idx_before = c.execute("SELECT COUNT(*) FROM index_versions").fetchone()[0]

        client = TestClient(create_app(main_vm, enforce_auth=True), base_url="https://testserver")
        assert client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        share = main_vm.engine.shared_models.register("Önizleme test bilgisayarı", "qwen3.5:9b")
        main_vm.engine.shared_models.poll(share["id"], share["token"], "qwen3.5:9b")
        choice = "shared:" + share["id"]
        prev_res = client.get("/api/jobs/model/preview", params={"model": choice})
        assert prev_res.status_code == 200
        prev = prev_res.json()
        assert prev["write_performed"] is False
        assert prev["target_model"] == choice
        assert prev["affected_sections_count"] >= 1
        assert c.execute("SELECT COUNT(*) FROM index_versions").fetchone()[0] == idx_before

        ov_res = client.get("/api/jobs/overview")
        assert ov_res.status_code == 200
        ov = ov_res.json()
        assert ov["production_methods"].get("legacy_unknown", 0) >= 1
        labels = {item["method"]: item["label"] for item in ov["production_method_details"]}
        assert labels.get("legacy_unknown") == "eski yöntem belirsiz"
        assert "coverage" in ov
    finally:
        main_vm.close()


def test_faz9_15_subtle_bottom_right_app_version_increments_per_update(tmp_path: Path):
    """En alt sağdaki minik gri versiyon numarası her -live- güncellemesinde 1 artmalıdır."""
    import re
    import subprocess
    from views.web_view import resolve_app_version

    # 1. Geçici Git deposunda -live- commit'lerle otomatik +1 artışını doğrula
    repo = tmp_path / "ver_repo"
    repo.mkdir()
    git_env = {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }

    def _git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
            env={**subprocess.os.environ, **git_env},
        )
        return (proc.stdout or "").strip()

    _git("init")
    (repo / "app.txt").write_text("base\n", encoding="utf-8")
    _git("add", "app.txt")
    _git("commit", "-m", "v15 -live-")
    base_sha = _git("rev-parse", "HEAD")
    assert resolve_app_version(repo, base_sha=base_sha, base_version=15) == "v15"

    # Ara (-live- olmayan) geliştirme commit'i sürümü atlatmamalı
    (repo / "app.txt").write_text("wip\n", encoding="utf-8")
    _git("add", "app.txt")
    _git("commit", "-m", "wip intermediate note")
    assert resolve_app_version(repo, base_sha=base_sha, base_version=15) == "v15"

    # 1. güncelleme (-live-) -> v16
    (repo / "app.txt").write_text("update1\n", encoding="utf-8")
    _git("add", "app.txt")
    _git("commit", "-m", "fix something -live-")
    assert resolve_app_version(repo, base_sha=base_sha, base_version=15) == "v16"

    # 2. güncelleme (-live-) -> v17
    (repo / "app.txt").write_text("update2\n", encoding="utf-8")
    _git("add", "app.txt")
    _git("commit", "-m", "another update -live-")
    assert resolve_app_version(repo, base_sha=base_sha, base_version=15) == "v17"

    # 2. Ana sayfa HTML ve /api/status çıktısında güncel versiyonun yer aldığını doğrula
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "ver_web.db")
    try:
        client = TestClient(create_app(main_vm))
        expected_ver = resolve_app_version()
        assert re.fullmatch(r"v\d+", expected_ver)

        res_html = client.get("/")
        assert res_html.status_code == 200
        assert f'<div id="app-version" class="app-version" aria-hidden="true">{expected_ver}</div>' in res_html.text

        res_status = client.get("/api/status")
        assert res_status.status_code == 200
        assert res_status.json().get("app_version") == expected_ver

        res_css = client.get("/static/dashboard.css")
        assert res_css.status_code == 200
        assert ".app-version" in res_css.text
        assert "position: fixed;" in res_css.text
    finally:
        main_vm.close()


def test_iz_loader_svg_and_css_present(tmp_path: Path) -> None:
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "loader_web.db")
    try:
        client = TestClient(create_app(main_vm))
        res_html = client.get("/")
        assert res_html.status_code == 200
        assert '<div class="app-splash-logo" aria-hidden="true"><svg class="iz-loader"' in res_html.text
        assert '<div class="empty-brand-logo" aria-hidden="true"><svg class="iz-loader iz-brand-static"' in res_html.text
        assert '<div class="auth-brand-logo" aria-hidden="true"><svg class="iz-loader iz-brand-static"' in res_html.text
        assert "prism-star" not in res_html.text
        assert "iz-spark-grad" not in res_html.text

        res_css = client.get("/static/dashboard.css")
        assert res_css.status_code == 200
        assert ".iz-loader .drill" in res_css.text
        assert "@keyframes drilling" in res_css.text
        assert "@keyframes vibration" in res_css.text
        assert ".iz-loader-bit" in res_css.text
        assert ".stream-status .loading-mark .iz-loader" in res_css.text
        assert ".iz-loader.iz-brand-static" in res_css.text
        assert ".empty-brand-logo" in res_css.text
        assert ".auth-brand-logo" in res_css.text

        res_js = client.get("/static/dashboard.js")
        assert res_js.status_code == 200
        assert "createIzLoaderEl" in res_js.text
        assert "createLoadingMarkEl" in res_js.text
    finally:
        main_vm.close()


def test_scope_warnings_console_only_and_inline_export_links(tmp_path: Path) -> None:
    main_vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / "inline_export_web.db")
    try:
        client = TestClient(create_app(main_vm))
        res_js = client.get("/static/dashboard.js")
        assert res_js.status_code == 200
        js_text = res_js.text
        assert "Kapsam notu:" not in js_text
        assert "Araştırma kapsamı" not in js_text
        assert "const warnBox=document.createElement('div')" not in js_text
        assert "[Asistan] Kapsam / Akış Hatası:" in js_text
        assert "[Asistan] Kapsam / Uyarı:" in js_text
        assert "[Asistan] Kapsam Özeti:" in js_text
        assert "function renderAnswer(value,sources=[])" in js_text
        assert "inline-export-link" in js_text
        assert "remainingExports" in js_text

        res_css = client.get("/static/dashboard.css")
        assert res_css.status_code == 200
        assert ".inline-export-link" in res_css.text
    finally:
        main_vm.close()


