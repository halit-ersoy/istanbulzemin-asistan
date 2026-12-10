"""İstanbulzemin AI — Oturum Sistemi, Yetkilendirme, Sohbet İzolasyonu ve Yönetici Paneli Testleri."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _seed_archive_doc(vm: MainViewModel, archive_dir: Path) -> int:
    doc_path = archive_dir / "gizli_saha_raporu.txt"
    doc_text = "GIZLI_ARSIV_VERISI_XYZ: İkitelli parsel zemin taşıma gücü 315 kPa."
    doc_path.write_text(doc_text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(doc_path),
        name="gizli_saha_raporu.txt",
        extension=".txt",
        category=FileCategory.TEXT,
        size_bytes=len(doc_text.encode("utf-8")),
        modified_at="2026-12-01T10:00:00Z",
        sha256="sha_auth_test_001",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(chunk_index=0, text=doc_text, char_start=0, char_end=len(doc_text))
    doc_id = vm.engine.catalog.upsert_document(rec, chunks=[chunk], cells=[])
    return int(doc_id)


def _build_env(tmp_path: Path):
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "auth_test.db")
    _seed_archive_doc(vm, archive_dir)
    prov = install_offline_mock_provider(vm)
    captured_prompts: list[str] = []

    def _fake_stream(prompt: str, **kwargs):
        captured_prompts.append(prompt)
        yield {"type": "token", "delta": "Test yanıtı üretildi."}

    prov.stream_ollama_api = _fake_stream  # type: ignore[method-assign]
    prov.get_cloud_settings = lambda probe_cli=False: {  # type: ignore[attr-defined]
        "active_backend": "gemini_rest_api",
        "gemini_api_key": "AIzaSecretTestKey123",
        "gemini_api_key_masked": "AIza...123",
        "agy_cli_path": "C:/secret/agy.exe",
        "gemini_model": "gemini-2.5-flash",
    }
    app = create_app(vm, enforce_auth=True)
    return vm, app, captured_prompts


def test_default_admin_seeded_and_anonymous_restrictions(tmp_path: Path) -> None:
    vm, app, captured_prompts = _build_env(tmp_path)
    try:
        anon_client = TestClient(app)

        # 1) Varsayılan admin otomatik oluşturulmuş ve parola hash'i dışarı sızmıyor olmalı
        users = vm.auth_service.list_users()
        assert len(users) == 1
        assert users[0]["email"] == "admin@istanbulzemin.com"
        assert users[0]["role"] == "admin"
        assert "password_hash" not in users[0]

        # 2) Anonim ilk açılış -> giriş zorunlu değil, iz_anon çerezi atanır, arşiv kapalı
        me = anon_client.get("/api/auth/me")
        assert me.status_code == 200
        me_data = me.json()
        assert me_data["auth_enforced"] is True
        assert me_data["authenticated"] is False
        assert me_data["user"] is None
        assert me_data["permissions"]["can_chat"] is True
        assert me_data["permissions"]["can_access_archive"] is False
        assert me_data["permissions"]["can_manage_users"] is False
        assert "iz_anon" in me.cookies

        # 3) /api/status ve /api/models/cloud anonime sızdırmadan sterilize edilmiş dönmeli
        st = anon_client.get("/api/status")
        assert st.status_code == 200
        st_data = st.json()
        assert st_data["db_path"] == ""
        assert st_data["allowed_roots"] == []
        assert st_data["catalog"]["total_documents"] == 0

        cloud = anon_client.get("/api/models/cloud")
        assert cloud.status_code == 200
        cloud_data = cloud.json()
        assert cloud_data.get("gemini_api_key", "") == ""
        assert cloud_data.get("gemini_api_key_masked", "") == ""
        assert cloud_data.get("agy_cli_path", "") == ""

        # 4) Belge/arşiv/analiz/dışa aktarım/kurum/yönetici rotaları anonime 401 dönmeli
        gated_gets = [
            "/api/archive/documents",
            "/api/archive/operations",
            "/api/jobs/overview",
            "/api/analytics/tables/1",
            "/api/org-profiles",
            "/api/official-documents/doc_missing",
            "/api/admin/users",
            "/api/admin/chats",
        ]
        for path in gated_gets:
            r = anon_client.get(path)
            assert r.status_code == 401, f"Expected 401 for GET {path}, got {r.status_code}"

        for path, body in [
            ("/api/query", {"question": "test"}),
            ("/api/export/pdf", {"title": "Test", "markdown_text": "İçerik"}),
            ("/api/system/graceful-stop", {}),
        ]:
            r = anon_client.post(path, json=body)
            assert r.status_code == 401, f"Expected 401 for POST {path}, got {r.status_code}"

        # 5) Anonim kullanıcı sohbet açıp harici dosya yükleyebilir, ancak arşiv araması zorla kapatılır
        att = anon_client.post(
            "/api/chats/attachments?file_name=notlar.txt",
            headers={"Content-Type": "text/plain"},
            content="Anonim şantiye notu: ANON_EKI_999".encode("utf-8"),
        )
        assert att.status_code == 200
        att_id = att.json()["attachment_id"]

        chat = anon_client.post("/api/chats", json={"title": "Anonim Deneme"})
        assert chat.status_code == 200
        anon_sid = chat.json()["id"]

        ask = anon_client.post(
            "/api/assistant/ask",
            json={
                "question": "Notları incele",
                "session_id": anon_sid,
                "allow_archive_search": True,  # Sunucu tarafı bunu anonim için False yapmalı
                "allow_web_search": False,
                "attachment_ids": [att_id],
            },
        )
        assert ask.status_code == 200
        assert captured_prompts
        assert "ANON_EKI_999" in captured_prompts[-1]
        assert "GIZLI_ARSIV_VERISI_XYZ" not in captured_prompts[-1]

        # 6) İkinci bir anonim tarayıcı birincinin sohbetine ve ekine erişememeli
        anon_client_2 = TestClient(app)
        assert anon_client_2.get("/api/chats").json() == []
        assert anon_client_2.get(f"/api/chats/{anon_sid}").status_code == 403
        assert anon_client_2.patch(f"/api/chats/{anon_sid}", json={"title": "Çal"}).status_code == 403
        assert anon_client_2.delete(f"/api/chats/{anon_sid}").status_code == 403
        assert (
            anon_client_2.post(
                "/api/assistant/ask",
                json={"question": "Oku", "attachment_ids": [att_id], "allow_web_search": False},
            ).status_code
            == 403
        )
    finally:
        vm.close()


def test_admin_user_management_standard_permissions_and_isolation(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path)
    try:
        admin_client = TestClient(app)

        # Hatalı parola ile giriş -> 401
        bad_login = admin_client.post(
            "/api/auth/login",
            json={"email": "admin@istanbulzemin.com", "password": "yanlis_sifre"},
        )
        assert bad_login.status_code == 401

        # Varsayılan admin girişi (12345678)
        ok_login = admin_client.post(
            "/api/auth/login",
            json={"email": "admin@istanbulzemin.com", "password": "12345678"},
        )
        assert ok_login.status_code == 200
        login_data = ok_login.json()
        assert login_data["authenticated"] is True
        assert login_data["user"]["role"] == "admin"
        assert login_data["permissions"]["can_manage_users"] is True
        assert login_data["permissions"]["can_view_all_chats"] is True
        admin_id = login_data["user"]["id"]

        # Admin yeni kullanıcılar oluşturur
        zeynep_resp = admin_client.post(
            "/api/admin/users",
            json={"email": "zeynep@istanbulzemin.com", "full_name": "Zeynep Yılmaz", "password": "zeynep123"},
        )
        assert zeynep_resp.status_code == 200
        zeynep_user = zeynep_resp.json()
        assert zeynep_user["role"] == "user"
        assert zeynep_user["email"] == "zeynep@istanbulzemin.com"

        # Aynı e-posta -> 409
        dup_resp = admin_client.post(
            "/api/admin/users",
            json={"email": "ZEYNEP@istanbulzemin.com", "full_name": "Çift", "password": "abcdef"},
        )
        assert dup_resp.status_code == 409

        ahmet_resp = admin_client.post(
            "/api/admin/users",
            json={"email": "ahmet@istanbulzemin.com", "full_name": "Ahmet Demir", "password": "ahmet123"},
        )
        assert ahmet_resp.status_code == 200
        ahmet_user = ahmet_resp.json()

        # Admin kendini pasifleştiremez veya silemez (422)
        assert (
            admin_client.patch(f"/api/admin/users/{admin_id}", json={"is_active": False}).status_code
            == 422
        )
        assert admin_client.delete(f"/api/admin/users/{admin_id}").status_code == 422

        # Zeynep ve Ahmet ayrı oturumlarla giriş yapar
        zeynep_client = TestClient(app)
        z_login = zeynep_client.post(
            "/api/auth/login",
            json={"email": "zeynep@istanbulzemin.com", "password": "zeynep123"},
        )
        assert z_login.status_code == 200
        assert z_login.json()["permissions"] == {
            "can_chat": True,
            "can_access_archive": True,
            "can_manage_users": False,
            "can_view_all_chats": False,
        }

        ahmet_client = TestClient(app)
        assert (
            ahmet_client.post(
                "/api/auth/login",
                json={"email": "ahmet@istanbulzemin.com", "password": "ahmet123"},
            ).status_code
            == 200
        )

        # Zeynep belgeler ve arşive erişebilir, ama admin uç noktalarına 403 alır
        docs_res = zeynep_client.get("/api/archive/documents")
        assert docs_res.status_code == 200
        assert len(docs_res.json()) == 1
        assert zeynep_client.get("/api/org-profiles").status_code == 200

        assert zeynep_client.get("/api/admin/users").status_code == 403
        assert zeynep_client.post("/api/admin/users", json={"email": "x@y.com", "full_name": "X", "password": "123456"}).status_code == 403
        assert zeynep_client.get("/api/admin/chats").status_code == 403
        assert zeynep_client.post("/api/system/graceful-stop", json={}).status_code == 403

        # Zeynep, Ahmet ve Admin kendi sohbetlerini oluşturur
        z_chat = zeynep_client.post("/api/chats", json={"title": "Zeynep Gizli İhale"})
        assert z_chat.status_code == 200
        z_sid = z_chat.json()["id"]
        z_att = zeynep_client.post(
            f"/api/chats/attachments?file_name=zeynep_eki.txt&session_id={z_sid}",
            headers={"Content-Type": "text/plain"},
            content=b"Zeynep ozel dosyasi",
        ).json()
        assert (
            zeynep_client.post(
                "/api/assistant/ask",
                json={
                    "question": "İhale notunu özetle",
                    "session_id": z_sid,
                    "allow_web_search": False,
                    "allow_archive_search": False,
                    "attachment_ids": [z_att["attachment_id"]],
                },
            ).status_code
            == 200
        )

        a_chat = ahmet_client.post("/api/chats", json={"title": "Ahmet Sondaj"})
        a_sid = a_chat.json()["id"]

        adm_chat = admin_client.post("/api/chats", json={"title": "Admin Kendi Sohbeti"})
        adm_sid = adm_chat.json()["id"]

        # Sohbet listelerinde katı izolasyon
        assert [c["id"] for c in zeynep_client.get("/api/chats").json()] == [z_sid]
        assert [c["id"] for c in ahmet_client.get("/api/chats").json()] == [a_sid]
        assert [c["id"] for c in admin_client.get("/api/chats").json()] == [adm_sid]

        # Ahmet, Zeynep'in sohbetine ve ekine erişemez
        assert ahmet_client.get(f"/api/chats/{z_sid}").status_code == 403
        assert ahmet_client.patch(f"/api/chats/{z_sid}", json={"title": "Hack"}).status_code == 403
        assert ahmet_client.delete(f"/api/chats/{z_sid}").status_code == 403
        assert (
            ahmet_client.post(
                "/api/assistant/ask",
                json={"question": "Oku", "attachment_ids": [z_att["attachment_id"]], "allow_web_search": False},
            ).status_code
            == 403
        )

        # Zeynep kendi şifresini değiştirir -> eski şifre düşer, yeni şifre çalışır, kendi aktif oturumu korunur
        zeynep_second_session = TestClient(app)
        assert (
            zeynep_second_session.post(
                "/api/auth/login",
                json={"email": "zeynep@istanbulzemin.com", "password": "zeynep123"},
            ).status_code
            == 200
        )
        pw_chg = zeynep_client.post(
            "/api/auth/change-password",
            json={"current_password": "zeynep123", "new_password": "zeynep_yeni_456"},
        )
        assert pw_chg.status_code == 200
        assert zeynep_client.get("/api/auth/me").json()["authenticated"] is True
        assert zeynep_second_session.get("/api/auth/me").json()["authenticated"] is False

        # Anonim oturum da ekleyelim ki admin tümünü filtreleyebilsin
        anon_client = TestClient(app)
        anon_sid = anon_client.post("/api/chats", json={"title": "Anonim Ziyaretçi Sohbeti"}).json()["id"]

        # Admin tüm sohbetleri yönetici uç noktasından görebilir ve filtreleyebilir
        all_chats = admin_client.get("/api/admin/chats").json()
        all_ids = {c["id"] for c in all_chats}
        assert {z_sid, a_sid, adm_sid, anon_sid}.issubset(all_ids)

        only_zeynep = admin_client.get(f"/api/admin/chats?user_id={zeynep_user['id']}").json()
        assert [c["id"] for c in only_zeynep] == [z_sid]
        assert only_zeynep[0]["owner_email"] == "zeynep@istanbulzemin.com"

        only_anon = admin_client.get("/api/admin/chats?user_id=__anonymous__").json()
        assert [c["id"] for c in only_anon] == [anon_sid]
        assert only_anon[0]["is_anonymous_owner"] is True

        # Admin Zeynep'in sohbetini tam yetkili müdahale modunda açar; kendi sohbeti yabancı değildir
        z_detail = admin_client.get(f"/api/admin/chats/{z_sid}").json()
        assert z_detail["is_read_only"] is False
        assert z_detail["is_foreign_owner"] is True
        assert len(z_detail["messages"]) >= 2

        adm_detail = admin_client.get(f"/api/admin/chats/{adm_sid}").json()
        assert adm_detail["is_read_only"] is False
        assert adm_detail["is_foreign_owner"] is False

        # Admin kullanıcıyı pasif yapar -> oturumu düşer ve giriş engellenir (403)
        dis_res = admin_client.patch(f"/api/admin/users/{ahmet_user['id']}", json={"is_active": False})
        assert dis_res.status_code == 200
        assert ahmet_client.get("/api/auth/me").json()["authenticated"] is False
        assert (
            ahmet_client.post(
                "/api/auth/login",
                json={"email": "ahmet@istanbulzemin.com", "password": "ahmet123"},
            ).status_code
            == 403
        )

        # Admin kullanıcıyı sildiğinde sohbeti de temizlenir
        del_res = admin_client.delete(f"/api/admin/users/{ahmet_user['id']}")
        assert del_res.status_code == 200
        remaining_ids = {c["id"] for c in admin_client.get("/api/admin/chats").json()}
        assert a_sid not in remaining_ids

        # Çıkış sonrası anonime temiz dönüş
        out = zeynep_client.post("/api/auth/logout")
        assert out.status_code == 200
        assert out.json()["authenticated"] is False
        assert zeynep_client.get("/api/archive/documents").status_code == 401
    finally:
        vm.close()


def test_admin_full_control_chats_tasks_and_roles(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path)
    try:
        admin_client = TestClient(app)
        assert (
            admin_client.post(
                "/api/auth/login",
                json={"email": "admin@istanbulzemin.com", "password": "12345678"},
            ).status_code
            == 200
        )
        admin_me = admin_client.get("/api/auth/me").json()["user"]

        # 1) Rol yönetimi: yeni admin oluşturma, yükseltme/düşürme ve kendini/son admini koruma
        zeynep = admin_client.post(
            "/api/admin/users",
            json={"email": "zeynep@istanbulzemin.com", "full_name": "Zeynep Kaya", "password": "zeynep123", "role": "user"},
        ).json()
        assert zeynep["role"] == "user"

        ikinci_admin = admin_client.post(
            "/api/admin/users",
            json={"email": "mudur@istanbulzemin.com", "full_name": "Müdür Bey", "password": "mudur123", "role": "admin"},
        ).json()
        assert ikinci_admin["role"] == "admin"

        # Kendini düşüremez (422)
        assert admin_client.patch(f"/api/admin/users/{admin_me['id']}", json={"role": "user"}).status_code == 422

        # Müdür hesabına giriş yapıp rol değişince oturumunun düşmesini test edelim
        mudur_client = TestClient(app)
        assert mudur_client.post("/api/auth/login", json={"email": "mudur@istanbulzemin.com", "password": "mudur123"}).status_code == 200
        assert mudur_client.get("/api/admin/users").status_code == 200

        demote = admin_client.patch(f"/api/admin/users/{ikinci_admin['id']}", json={"role": "user"})
        assert demote.status_code == 200
        assert demote.json()["role"] == "user"
        assert mudur_client.get("/api/auth/me").json()["authenticated"] is False

        # Yükseltme (user -> admin) ve ardından düşürme
        promo = admin_client.patch(f"/api/admin/users/{zeynep['id']}", json={"role": "admin"})
        assert promo.status_code == 200
        assert promo.json()["role"] == "admin"
        assert admin_client.patch(f"/api/admin/users/{zeynep['id']}", json={"role": "user"}).status_code == 200

        # Son etkin yönetici koruması (servis seviyesinde doğrudan sınama)
        with __import__("pytest").raises(ValueError):
            vm.auth_service.update_user(admin_me["id"], role="user", actor_user_id=None)

        # 2) Admin başka kullanıcının ve anonimin sohbetini okuyabilir, yeniden adlandırabilir, ek yükleyebilir, yanıt yazabilir, silebilir
        zeynep_client = TestClient(app)
        assert zeynep_client.post("/api/auth/login", json={"email": "zeynep@istanbulzemin.com", "password": "zeynep123"}).status_code == 200

        z_sid = zeynep_client.post("/api/chats", json={"title": "Zeynep Orijinal"}).json()["id"]
        z_att = zeynep_client.post(
            f"/api/chats/attachments?file_name=z_not.txt&session_id={z_sid}",
            headers={"Content-Type": "text/plain"},
            content=b"Zeynep ozel icerik",
        ).json()
        assert (
            zeynep_client.post(
                "/api/assistant/ask",
                json={"question": "İlk mesaj", "session_id": z_sid, "allow_web_search": False, "allow_archive_search": False},
            ).status_code
            == 200
        )

        anon_client = TestClient(app)
        anon_sid = anon_client.post("/api/chats", json={"title": "Anonim Oturum"}).json()["id"]

        # Admin doğrudan /api/chats/{sid} üzerinden okur ve is_foreign_owner=True, is_read_only=False alır
        got_z = admin_client.get(f"/api/chats/{z_sid}")
        assert got_z.status_code == 200
        assert got_z.json()["is_read_only"] is False
        assert got_z.json()["is_foreign_owner"] is True

        # Admin başlığı değiştirebilir
        ren = admin_client.patch(f"/api/chats/{z_sid}", json={"title": "Yönetici Güncelledi"})
        assert ren.status_code == 200
        assert ren.json()["title"] == "Yönetici Güncelledi"

        # Admin yabancı sohbete kendi ekini yükleyip Zeynep'in ekini de referans vererek müdahale mesajı yazabilir
        adm_att = admin_client.post(
            f"/api/chats/attachments?file_name=adm_not.txt&session_id={z_sid}",
            headers={"Content-Type": "text/plain"},
            content=b"Yonetici mudahele eki",
        )
        assert adm_att.status_code == 200
        adm_ask = admin_client.post(
            "/api/assistant/ask",
            json={
                "question": "Yönetici müdahale notu ekle",
                "session_id": z_sid,
                "allow_web_search": False,
                "allow_archive_search": False,
                "attachment_ids": [z_att["attachment_id"], adm_att.json()["attachment_id"]],
            },
        )
        assert adm_ask.status_code == 200

        # Admin bir kullanıcının görevini iptal edebilir; üçüncü standart kullanıcı iptal edemez (403)
        task_id = vm.query_vm.assistant_service.task_registry.create_task(
            "assistant_research",
            "Zeynep Görevi",
            task_id="task_z_cancel",
            session_id=z_sid,
        )
        assert mudur_client.post("/api/auth/login", json={"email": "mudur@istanbulzemin.com", "password": "mudur123"}).status_code == 200
        assert mudur_client.post(f"/api/tasks/{task_id}/cancel").status_code == 403
        cancel_ok = admin_client.post(f"/api/tasks/{task_id}/cancel")
        assert cancel_ok.status_code == 200
        assert cancel_ok.json()["status"] == "cancelled"

        # Admin anonim sohbeti ve Zeynep'in sohbetini silebilir; /api/chats yine yalnızca adminin kişisel sohbetlerini gösterir
        assert admin_client.delete(f"/api/chats/{anon_sid}").status_code == 200
        assert admin_client.get(f"/api/chats/{anon_sid}").status_code == 404
        assert admin_client.delete(f"/api/chats/{z_sid}").status_code == 200
        assert admin_client.get("/api/chats").json() == []
    finally:
        vm.close()


def test_frontend_csp_static_safety_on_auth_ui() -> None:
    root = Path(__file__).resolve().parent.parent
    html = (root / "views" / "templates" / "index.html").read_text(encoding="utf-8")
    js = (root / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")

    assert 'id="auth-dialog"' in html
    assert 'id="profile-dialog"' in html
    assert 'id="admin-dialog"' in html
    assert 'id="sidebar-profile-btn"' in html
    assert 'id="chat-inspection-banner"' in html
    assert 'id="admin-new-role"' in html
    assert "style=" not in html
    assert not re.search(r"\bon[a-z]+\s*=", html, flags=re.IGNORECASE)
    assert not re.search(r"\.innerHTML\b", js)
