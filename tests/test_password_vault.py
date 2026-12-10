"""İstanbulzemin AI — Şifre Yöneticisi (Kasa), Yetkilendirme ve Asistan Entegrasyonu Testleri."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.password_vault_service import PasswordVaultService, VaultCipher
from tests.test_general_research_routing_011 import (
    _ScriptedAssistantProvider,
    _stream_assistant_raw_events,
)
from tests.test_mail_assistant import _install_fast_deterministic_embeddings
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _seed_doc(vm: MainViewModel, archive_dir: Path, filename: str = "kayasehir_sozlesme.pdf") -> int:
    doc_path = archive_dir / filename
    text = "Kayaşehir Şantiye Sözleşmesi Teknik Şartname ve Fiyat Teklifi özeti."
    doc_path.write_text(text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(doc_path),
        name=filename,
        extension=".pdf",
        category=FileCategory.PDF,
        size_bytes=len(text.encode("utf-8")),
        modified_at="2026-12-09T10:00:00Z",
        sha256=f"sha-{filename}",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(chunk_index=0, text=text, char_start=0, char_end=len(text))
    return int(vm.engine.catalog.upsert_document(rec, chunks=[chunk], cells=[]))


def _build_env(tmp_path: Path, *, enforce_auth: bool = True):
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=tmp_path / "vault_test.db",
        qdrant_path=tmp_path / "qdrant",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=False,
    )
    _install_fast_deterministic_embeddings(vm)
    app = create_app(vm, enforce_auth=enforce_auth)
    return vm, app, archive_dir


def _login_client(app, email: str, password: str) -> TestClient:
    client = TestClient(app)
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return client


def test_vault_cipher_encrypt_decrypt_and_tamper_detection(tmp_path: Path) -> None:
    db_path = tmp_path / "cipher.db"
    cipher = VaultCipher(db_path)
    secret = "Zemin!2026#ÖzelŞifre_99"
    token = cipher.encrypt(secret)
    assert token.startswith("v1:")
    assert secret not in token
    assert cipher.decrypt(token) == secret

    # Farklı anahtar dosyasıyla çözme başarısız olmalı
    other_cipher = VaultCipher(tmp_path / "other" / "cipher2.db")
    with pytest.raises(ValueError):
        other_cipher.decrypt(token)

    # Bozulmuş token doğrulamadan geçmemeli
    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    with pytest.raises(ValueError):
        cipher.decrypt(tampered)


def test_vault_crud_document_link_and_partial_update_preserves_secret(tmp_path: Path) -> None:
    vm, app, archive_dir = _build_env(tmp_path, enforce_auth=False)
    try:
        doc_id = _seed_doc(vm, archive_dir, "kayasehir_sozlesme.pdf")
        client = TestClient(app)

        # 1. Yeni belge şifresi oluştur (dosya adından doc_id otomatik bağlanmalı)
        res = client.post(
            "/api/vault/entries",
            json={
                "title": "Kayaşehir Sözleşme PDF Şifresi",
                "category": "document",
                "target_name": "kayasehir_sozlesme.pdf",
                "username": "ihale-ekibi",
                "password": "Pdf!Kaya#2026",
                "notes": "PDF açılış parolası",
                "is_shared": False,
            },
        )
        assert res.status_code == 200, res.text
        entry = res.json()["entry"]
        entry_id = entry["id"]
        assert entry["doc_id"] == doc_id
        assert entry["doc_file_name"] == "kayasehir_sozlesme.pdf"
        assert "password" not in entry
        assert entry["masked_secret"] == "••••••••"

        # Veritabanında düz metin saklanmadığını doğrula
        row = vm.engine.catalog._conn.execute(
            "SELECT encrypted_secret FROM password_vault_entries WHERE id = ?",
            (entry_id,),
        ).fetchone()
        assert row is not None
        assert "Pdf!Kaya#2026" not in str(row["encrypted_secret"])

        # 2. Listeleme düz metin şifre döndürmemeli; reveal uç noktası döndürmeli
        lst = client.get("/api/vault/entries").json()
        assert lst["stats"]["total"] == 1
        assert lst["stats"]["document_count"] == 1
        assert "password" not in lst["entries"][0]

        rev = client.get(f"/api/vault/entries/{entry_id}/secret")
        assert rev.status_code == 200
        assert rev.json()["password"] == "Pdf!Kaya#2026"

        # 3. Şifre alanı boş/None gönderildiğinde mevcut şifre korunmalı
        upd = client.put(
            f"/api/vault/entries/{entry_id}",
            json={
                "title": "Kayaşehir Sözleşme PDF (Güncel)",
                "password": "",
                "notes": "Not güncellendi",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["entry"]["title"] == "Kayaşehir Sözleşme PDF (Güncel)"
        rev2 = client.get(f"/api/vault/entries/{entry_id}/secret").json()
        assert rev2["password"] == "Pdf!Kaya#2026"

        # 4. Yeni şifre verildiğinde şifre güncellenmeli
        upd2 = client.put(
            f"/api/vault/entries/{entry_id}",
            json={"password": "Yeni!Sifre#2027"},
        )
        assert upd2.status_code == 200
        rev3 = client.get(f"/api/vault/entries/{entry_id}/secret").json()
        assert rev3["password"] == "Yeni!Sifre#2027"

        # 5. Silme
        del_res = client.delete(f"/api/vault/entries/{entry_id}")
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] is True
        assert client.get("/api/vault/entries").json()["entries"] == []
    finally:
        vm.engine.close()


def test_vault_auth_isolation_private_vs_shared_entries(tmp_path: Path) -> None:
    vm, app, archive_dir = _build_env(tmp_path, enforce_auth=True)
    try:
        # Kullanıcıları oluştur: yakup (user), zeynep (user), admin (varsayılan)
        vm.auth_service.create_user(
            email="yakup@istanbulzemin.com",
            full_name="Yakup Alkan",
            password="YakupPass!123",
        )
        vm.auth_service.create_user(
            email="zeynep@istanbulzemin.com",
            full_name="Zeynep Kaya",
            password="ZeynepPass!123",
        )

        anon_client = TestClient(app)
        assert anon_client.get("/api/vault/entries").status_code == 401
        assert anon_client.post("/api/vault/entries", json={"title": "x", "password": "y"}).status_code == 401
        assert anon_client.get("/api/vault/entries/any/secret").status_code == 401
        assert anon_client.put("/api/vault/entries/any", json={"title": "z"}).status_code == 401
        assert anon_client.delete("/api/vault/entries/any").status_code == 401

        yakup_client = _login_client(app, "yakup@istanbulzemin.com", "YakupPass!123")
        zeynep_client = _login_client(app, "zeynep@istanbulzemin.com", "ZeynepPass!123")
        admin_client = _login_client(app, "admin@istanbulzemin.com", "12345678")

        # Yakup 1 kişisel, 1 ortak kayıt eklesin
        priv = yakup_client.post(
            "/api/vault/entries",
            json={
                "title": "Yakup Özel Banka",
                "category": "web",
                "username": "yalkan",
                "password": "PrivSecret!987",
                "is_shared": False,
            },
        ).json()["entry"]

        shared = yakup_client.post(
            "/api/vault/entries",
            json={
                "title": "EKAP Kurumsal Portal",
                "category": "web",
                "url": "https://ekap.kik.gov.tr",
                "username": "istanbulzemin_ihale",
                "password": "EkapShared!2026",
                "is_shared": True,
            },
        ).json()["entry"]

        # Zeynep yalnızca ortak kaydı görmeli, kişisel kaydı görmemeli
        z_entries = zeynep_client.get("/api/vault/entries").json()["entries"]
        z_ids = {e["id"] for e in z_entries}
        assert shared["id"] in z_ids
        assert priv["id"] not in z_ids

        # Zeynep ortak kaydın şifresini görebilir ama düzenleyemez / silemez; özel kayda hiç erişemez
        assert zeynep_client.get(f"/api/vault/entries/{shared['id']}/secret").status_code == 200
        assert zeynep_client.get(f"/api/vault/entries/{priv['id']}/secret").status_code == 403
        assert zeynep_client.put(f"/api/vault/entries/{shared['id']}", json={"title": "Hack"}).status_code == 403
        assert zeynep_client.delete(f"/api/vault/entries/{shared['id']}").status_code == 403
        assert zeynep_client.put(f"/api/vault/entries/{priv['id']}", json={"title": "Hack"}).status_code == 403
        assert zeynep_client.delete(f"/api/vault/entries/{priv['id']}").status_code == 403

        # Admin Yakup'un özel kaydını da görür, şifresini açar, düzenler ve silebilir; ayrıca ortak kaydı da yönetir
        a_entries = admin_client.get("/api/vault/entries").json()["entries"]
        a_ids = {e["id"] for e in a_entries}
        assert priv["id"] in a_ids
        assert shared["id"] in a_ids
        priv_from_admin = next(e for e in a_entries if e["id"] == priv["id"])
        assert priv_from_admin["is_owner"] is False
        assert priv_from_admin["can_edit"] is True
        assert priv_from_admin["can_delete"] is True
        assert admin_client.get(f"/api/vault/entries/{priv['id']}/secret").json()["password"] == "PrivSecret!987"
        assert admin_client.put(f"/api/vault/entries/{priv['id']}", json={"title": "Yönetici Düzenledi"}).status_code == 200
        assert admin_client.put(f"/api/vault/entries/{shared['id']}", json={"notes": "Yönetici güncelledi"}).status_code == 200
        assert admin_client.delete(f"/api/vault/entries/{priv['id']}").status_code == 200
    finally:
        vm.engine.close()


def test_assistant_vault_tool_lookup_isolation_and_zero_secret_persistence(tmp_path: Path) -> None:
    vm, app, archive_dir = _build_env(tmp_path, enforce_auth=True)
    try:
        doc_id = _seed_doc(vm, archive_dir, "kayasehir_sozlesme.pdf")
        vm.auth_service.create_user(
            email="yakup@istanbulzemin.com",
            full_name="Yakup Alkan",
            password="YakupPass!123",
        )
        vm.auth_service.create_user(
            email="zeynep@istanbulzemin.com",
            full_name="Zeynep Kaya",
            password="ZeynepPass!123",
        )

        yakup_client = _login_client(app, "yakup@istanbulzemin.com", "YakupPass!123")
        zeynep_client = _login_client(app, "zeynep@istanbulzemin.com", "ZeynepPass!123")
        admin_client = _login_client(app, "admin@istanbulzemin.com", "12345678")
        anon_client = TestClient(app)

        yakup_secret = "Kys!2026#Gizli"
        shared_secret = "OrtakPortal!456"

        yakup_client.post(
            "/api/vault/entries",
            json={
                "title": "Kayaşehir Sözleşme PDF Şifresi",
                "category": "document",
                "target_name": "kayasehir_sozlesme.pdf",
                "doc_id": doc_id,
                "password": yakup_secret,
                "is_shared": False,
            },
        )
        yakup_client.post(
            "/api/vault/entries",
            json={
                "title": "İBB Ruhsat Portalı",
                "category": "web",
                "url": "https://ruhsat.ibb.gov.tr",
                "username": "iz_ruhsat",
                "password": shared_secret,
                "is_shared": True,
            },
        )

        def respond(prompt: str, call: int) -> str:
            if "kayasehir_sozlesme" in prompt.lower() or "kayaşehir sözleşme" in prompt.lower():
                if "[ARAÇ SONUCU (search_password_vault)]" not in prompt:
                    assert "search_password_vault" in prompt
                    return json.dumps(
                        {
                            "status_note": "Şifre Yöneticisi kayıtlarını kontrol ediyorum…",
                            "tool": "search_password_vault",
                            "args": {"query": "Kayaşehir Sözleşme", "target_name": "kayasehir_sozlesme.pdf"},
                        },
                        ensure_ascii=False,
                    )
                if yakup_secret in prompt:
                    return f"`kayasehir_sozlesme.pdf` belgesinin Şifre Yöneticisi'nde kayıtlı şifresi: `{yakup_secret}`"
                return "Şifre Yöneticisi'nde bu belge için erişebileceğiniz bir şifre kaydı bulunamadı."

            if "ruhsat portal" in prompt.lower():
                if "[ARAÇ SONUCU (search_password_vault)]" not in prompt:
                    return json.dumps(
                        {
                            "status_note": "Şifre Yöneticisi'nde İBB Ruhsat Portalı kaydını arıyorum…",
                            "tool": "search_password_vault",
                            "args": {"query": "İBB Ruhsat"},
                        },
                        ensure_ascii=False,
                    )
                if shared_secret in prompt:
                    return f"İBB Ruhsat Portalı (iz_ruhsat) için ortak kayıtlı şifre: `{shared_secret}`"
                return "Kayıt bulunamadı."

            if "anonim deneme" in prompt.lower():
                # Anonim kullanıcıya araç kapatılmış olmalı
                assert "search_password_vault" not in prompt
                return "Şifre Yöneticisi'ne yalnızca oturum açmış kullanıcılar erişebilir."

            return "Yardımcı olamadım."

        vm.engine.provider = _ScriptedAssistantProvider(respond)

        # 1) Yakup kendi özel belge şifresini sorabilmeli
        y_events = _stream_assistant_raw_events(
            yakup_client,
            question="Kayaşehir Sözleşme pdf belgesinin şifresi ne?",
        )
        y_done = next(e["payload"] for e in y_events if e["type"] == "done")
        assert y_done["status"] == "completed"
        assert yakup_secret in y_done["answer_text"]
        assert y_done["coverage"]["knowledge_type"] == "vault"
        assert any(c.get("source_type") == "vault" for c in y_done["citations"])
        # Düz metin şifre citations ve task_steps.output_json içinde ASLA saklanmamalı
        assert yakup_secret not in json.dumps(y_done["citations"], ensure_ascii=False)
        steps = vm.engine.catalog._conn.execute(
            "SELECT output_json FROM task_steps WHERE task_id = ?",
            (y_done["task_id"],),
        ).fetchall()
        for st in steps:
            assert yakup_secret not in str(st["output_json"] or "")

        # 2) Zeynep, Yakup'un özel belge şifresine asistan üzerinden erişememeli
        z_priv_events = _stream_assistant_raw_events(
            zeynep_client,
            question="Kayaşehir Sözleşme pdf belgesinin şifresi ne?",
        )
        z_priv_done = next(e["payload"] for e in z_priv_events if e["type"] == "done")
        assert yakup_secret not in z_priv_done["answer_text"]

        # 3) Admin, Yakup'un özel belge şifresine asistan üzerinden erişebilmeli ve şifre task_steps/citations'a sızmamalı
        a_priv_events = _stream_assistant_raw_events(
            admin_client,
            question="Kayaşehir Sözleşme pdf belgesinin şifresi ne?",
        )
        a_priv_done = next(e["payload"] for e in a_priv_events if e["type"] == "done")
        assert a_priv_done["status"] == "completed"
        assert yakup_secret in a_priv_done["answer_text"]
        assert yakup_secret not in json.dumps(a_priv_done["citations"], ensure_ascii=False)
        admin_steps = vm.engine.catalog._conn.execute(
            "SELECT output_json FROM task_steps WHERE task_id = ?",
            (a_priv_done["task_id"],),
        ).fetchall()
        for st in admin_steps:
            assert yakup_secret not in str(st["output_json"] or "")

        # 4) Zeynep ortak paylaşımlı şifreye asistan üzerinden erişebilmeli
        z_shared_events = _stream_assistant_raw_events(
            zeynep_client,
            question="İBB Ruhsat Portalı şifresi nedir?",
        )
        z_shared_done = next(e["payload"] for e in z_shared_events if e["type"] == "done")
        assert z_shared_done["status"] == "completed"
        assert shared_secret in z_shared_done["answer_text"]

        # 5) Anonim kullanıcı sohbetinde search_password_vault tamamen kapalı olmalı
        anon_events = _stream_assistant_raw_events(
            anon_client,
            question="anonim deneme - şifrem ne?",
        )
        anon_done = next(e["payload"] for e in anon_events if e["type"] == "done")
        assert yakup_secret not in anon_done["answer_text"]
        assert shared_secret not in anon_done["answer_text"]

        # Ek kontrol: servis doğrudan boş sahip ile çağrılamamalı
        svc = PasswordVaultService(vm.engine.catalog)
        with pytest.raises(PermissionError):
            svc.list_entries("")
    finally:
        vm.engine.close()


def test_vault_browser_e2e_flow(tmp_path: Path) -> None:
    from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer, _find_browser_exe

    exe = _find_browser_exe()
    if not exe:
        pytest.skip("Chrome veya Edge tarayıcı bulunamadı.")

    vm, app, archive_dir = _build_env(tmp_path, enforce_auth=True)
    _seed_doc(vm, archive_dir, "kayasehir_sozlesme.pdf")

    def respond(prompt: str, call: int) -> str:
        if "[ARAÇ SONUCU (search_password_vault)]" not in prompt:
            return json.dumps(
                {
                    "status_note": "Şifre Yöneticisi taranıyor…",
                    "tool": "search_password_vault",
                    "args": {"query": "Kayaşehir", "target_name": "kayasehir_sozlesme.pdf"},
                },
                ensure_ascii=False,
            )
        if "E2E!Vault#2026" in prompt:
            return "`kayasehir_sozlesme.pdf` belgesinin kayıtlı şifresi: `E2E!Vault#2026`"
        return "Şifre bulunamadı."

    vm.engine.provider = _ScriptedAssistantProvider(respond)

    try:
        with _TestServer(app) as srv:
            with _CDPBrowser() as browser:
                browser.navigate(srv.base_url)
                assert browser.wait_for(
                    "document.body && !document.body.classList.contains('is-booting')",
                    timeout=15.0,
                )

                # Admin olarak tarayıcı oturumu aç
                login_ok = browser.eval_js(
                    """
                    (async () => {
                      const r = await fetch('/api/auth/login', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({email: 'admin@istanbulzemin.com', password: '12345678'})
                      });
                      return r.ok;
                    })()
                    """
                )
                assert login_ok is True
                browser.reload()
                assert browser.wait_for(
                    "document.body && !document.body.classList.contains('is-booting')",
                    timeout=15.0,
                )

                # Şifre Yöneticisi sekmesine geç ve boş durum düğmesini doğrula ("Hesap bağla" olmamalı!)
                browser.eval_js("document.querySelector('button[data-view=\"vault\"]')?.click()")
                assert browser.wait_for(
                    "document.body.dataset.screen === 'vault' && !document.querySelector('[data-panel=\"vault\"]').hidden && (document.getElementById('vault-entries-list')?.textContent || '').includes('+ İlk Şifreyi Ekle')",
                    timeout=10.0,
                )
                vault_panel_text = browser.eval_js("document.querySelector('[data-panel=\"vault\"]')?.textContent || ''")
                assert "Hesap bağla" not in vault_panel_text

                # '+ İlk Şifreyi Ekle' ile formu aç ve yeni belge şifresi ekle
                browser.eval_js(
                    "Array.from(document.querySelectorAll('#vault-entries-list button')).find(b => b.textContent.includes('İlk Şifreyi Ekle'))?.click()"
                )
                assert browser.wait_for("!document.getElementById('vault-form-card').hidden", timeout=5.0)
                browser.eval_js(
                    """
                    (() => {
                      document.getElementById('vault-title-input').value = 'Kayaşehir Şantiye PDF Şifresi';
                      document.getElementById('vault-category-select').value = 'document';
                      document.getElementById('vault-target-input').value = 'kayasehir_sozlesme.pdf';
                      document.getElementById('vault-username-input').value = 'ihale';
                      document.getElementById('vault-password-input').value = 'E2E!Vault#2026';
                      document.getElementById('vault-entry-form').requestSubmit();
                    })()
                    """
                )
                assert browser.wait_for(
                    "document.querySelectorAll('.vault-entry-card').length === 1 && document.getElementById('vault-kpi-total').textContent.trim() === '1'",
                    timeout=10.0,
                )
                assert browser.eval_js("document.querySelector('.vault-secret-value')?.textContent") == "••••••••"

                # Göster / Gizle akışı
                browser.eval_js(
                    "Array.from(document.querySelectorAll('.vault-entry-actions button')).find(b => b.textContent === 'Göster')?.click()"
                )
                assert browser.wait_for(
                    "document.querySelector('.vault-secret-value')?.textContent === 'E2E!Vault#2026'",
                    timeout=8.0,
                )
                browser.eval_js(
                    "Array.from(document.querySelectorAll('.vault-entry-actions button')).find(b => b.textContent === 'Gizle')?.click()"
                )
                assert browser.wait_for(
                    "document.querySelector('.vault-secret-value')?.textContent === '••••••••'",
                    timeout=5.0,
                )

                # Düzenle (şifre boş bırakıldığında eski şifre korunmalı)
                browser.eval_js(
                    "Array.from(document.querySelectorAll('.vault-entry-actions button')).find(b => b.textContent === 'Düzenle')?.click()"
                )
                assert browser.wait_for("!document.getElementById('vault-form-card').hidden", timeout=5.0)
                browser.eval_js(
                    """
                    (() => {
                      document.getElementById('vault-title-input').value = 'Kayaşehir Güncel PDF';
                      document.getElementById('vault-entry-form').requestSubmit();
                    })()
                    """
                )
                assert browser.wait_for(
                    "document.getElementById('vault-form-card').hidden && document.querySelector('.vault-entry-title-wrap strong')?.textContent === 'Kayaşehir Güncel PDF'",
                    timeout=8.0,
                )

                # Sohbet ekranından belge şifresini sor
                browser.eval_js("document.querySelector('button[data-view=\"research\"]')?.click()")
                assert browser.wait_for("document.body.dataset.screen === 'research'", timeout=6.0)
                browser.eval_js(
                    """
                    (() => {
                      const inp = document.getElementById('query');
                      inp.value = 'Kayaşehir Sözleşme pdf şifresi ne?';
                      inp.dispatchEvent(new Event('input', {bubbles: true}));
                      document.getElementById('query-form').requestSubmit();
                    })()
                    """
                )
                assert browser.wait_for(
                    "(document.getElementById('chat-thread')?.textContent || '').includes('E2E!Vault#2026')",
                    timeout=15.0,
                )
                assert browser.exceptions == [], f"Tarayıcı JS hataları: {browser.exceptions}"
    finally:
        vm.engine.close()

