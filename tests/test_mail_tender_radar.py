"""İstanbulzemin AI — İhale & Teklif Radar Paneli ve Otomatik Mail Tarama Testleri."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from services.clock_service import DEFAULT_TIMEZONE, resolve_timezone
from services.mail_assistant_service import LEGACY_OWNER_USER_ID, MailAssistantService
from services.mail_connector import parse_raw_email
from tests._mock_model_helpers import install_offline_mock_provider
from tests.test_mail_assistant import (
    _FakeMailConnector,
    _install_fast_deterministic_embeddings,
    _make_raw_mime,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app

ROOT = Path(__file__).resolve().parents[1]


def _seed_inbox_email(
    svc: MailAssistantService,
    account_id: str,
    owner_user_id: str,
    *,
    uid: str,
    sender: str,
    to_email: str,
    subject: str,
    body_text: str,
    extra_headers: dict[str, str] | None = None,
    sent_at_ts: float | None = None,
) -> dict[str, Any]:
    raw = _make_raw_mime(
        sender=sender,
        to=to_email,
        subject=subject,
        body_text=body_text,
        message_id=f"<{uid}@test.example.com>",
        extra_headers=extra_headers,
    )
    parsed = parse_raw_email(
        raw,
        external_uid=uid,
        folder_role="inbox",
        folder_name="INBOX",
        account_email=to_email,
        is_read=False,
    )
    if sent_at_ts is not None:
        parsed["sent_at_ts"] = float(sent_at_ts)
        parsed["sent_at"] = datetime.fromtimestamp(float(sent_at_ts), tz=timezone.utc).isoformat()
    fake = _FakeMailConnector({to_email.lower(): [parsed]})
    svc.connector = fake
    svc.sync_account_history(account_id, owner_user_id, process_new=False)
    rows = svc.list_messages(owner_user_id, account_id=account_id, folder_role="inbox", limit=50)
    return next(r for r in rows if r.get("message_id") == f"<{uid}@test.example.com>" or r.get("subject") == subject)


def test_tender_extraction_domain_items_and_noise_filter(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "tenders_extract.db")
    _install_fast_deterministic_embeddings(vm)
    try:
        svc = vm.mail_vm.service
        acc = svc.save_account(
            LEGACY_OWNER_USER_ID,
            {
                "provider_type": "imap_smtp",
                "email_address": "yakup@istanbulzemin.com",
                "display_name": "Yakup Alkan",
                "password": "secret-pass",
                "imap_host": "imap.example.com",
                "smtp_host": "smtp.example.com",
            },
        )
        acc_id = acc["id"]
        now_ts = time.time()

        # Gerçekçi zemin/geoteknik ihale talepleri
        _seed_inbox_email(
            svc,
            acc_id,
            LEGACY_OWNER_USER_ID,
            uid="t-1",
            sender="Onur Yalçın / Arık İnşaat <onur@arikingaat.com.tr>",
            to_email="yakup@istanbulzemin.com",
            subject="SMS Yalova Yat Tersanesi Rıhtım Bölgesi Zemin İyileştirme İşleri İhalesi",
            body_text="Rıhtım bölgesi zemin iyileştirme işleri için keşif listesi ve birim fiyat tarifleri ektedir.",
            sent_at_ts=now_ts - 500,
        )
        _seed_inbox_email(
            svc,
            acc_id,
            LEGACY_OWNER_USER_ID,
            uid="t-2",
            sender="Esra Çelik <esra@kuzugrup.com>",
            to_email="yakup@istanbulzemin.com",
            subject="Maslak Adozer Projesi İksa İşleri 2. Tur Teklif Talebi",
            body_text="İkinci tur teklif çalışmalarına esas güncel ihale dokümanları iletilmiştir.",
            sent_at_ts=now_ts - 400,
        )
        _seed_inbox_email(
            svc,
            acc_id,
            LEGACY_OWNER_USER_ID,
            uid="t-3",
            sender="Selahattin Emin Atalay <selahattin@sera.com.tr>",
            to_email="yakup@istanbulzemin.com",
            subject="Nevşehir Merkez Hakimevi // Fore Kazık ve Ankraj İşleri",
            body_text="Tüm kalemler için sabit birim fiyat teklifi istenmektedir. En geç 20 Aralık 2026 tarihine kadar iletiniz.",
            sent_at_ts=now_ts - 300,
        )
        _seed_inbox_email(
            svc,
            acc_id,
            LEGACY_OWNER_USER_ID,
            uid="t-4",
            sender="Volkan Demir <volkan@vizyontekyapi.com.tr>",
            to_email="yakup@istanbulzemin.com",
            subject="Kayaşehir Panorama Konutları 2. Etap // Zemin İyileştirme ve Jet Grout İhalesi Teklif İstenmesi Hk.",
            body_text=(
                "Şirketimiz Vizyontek Yapı A.Ş. tarafından yürütülen proje için taşeron firmalardan "
                "teklif alma sürecimiz başlatılmıştır. İmza ve kaşeli birim fiyat teklifinizi en geç 16.12.2026 tarihine kadar iletiniz."
            ),
            sent_at_ts=now_ts - 200,
        )

        # İhale OLMAYAN gürültü e-postaları (elenmeli)
        _seed_inbox_email(
            svc,
            acc_id,
            LEGACY_OWNER_USER_ID,
            uid="n-1",
            sender="SteelOrbis <events@email.steelorbis.com>",
            to_email="yakup@istanbulzemin.com",
            subject="SteelOrbis 21. Çelik Konferansı 09:30'da Canlı Yayında!",
            body_text="Konferansımız canlı yayında başlıyor. Bülten aboneliğinizi yönetin.",
            extra_headers={"List-Unsubscribe": "<mailto:unsub@steelorbis.com>"},
            sent_at_ts=now_ts - 100,
        )
        _seed_inbox_email(
            svc,
            acc_id,
            LEGACY_OWNER_USER_ID,
            uid="n-2",
            sender="Sistem <no-reply@portal.example.com>",
            to_email="yakup@istanbulzemin.com",
            subject="Şifre sıfırlama doğrulama kodu",
            body_text="Doğrulama kodunuz: 482910. Bu otomatik bir bildirimdir.",
            sent_at_ts=now_ts - 50,
        )

        radar = svc.list_tender_radar(LEGACY_OWNER_USER_ID, status="all", auto_scan=True)
        items = radar["items"]
        assert len(items) == 4

        by_subj = {item["subject"]: item for item in items}
        assert "SteelOrbis 21. Çelik Konferansı 09:30'da Canlı Yayında!" not in by_subj
        assert "Şifre sıfırlama doğrulama kodu" not in by_subj

        t1 = by_subj["SMS Yalova Yat Tersanesi Rıhtım Bölgesi Zemin İyileştirme İşleri İhalesi"]
        assert "Zemin İyileştirme" in t1["work_items"]
        assert "Arık İnşaat" in t1["company_name"]

        t2 = by_subj["Maslak Adozer Projesi İksa İşleri 2. Tur Teklif Talebi"]
        assert "İksa" in t2["work_items"]

        t3 = by_subj["Nevşehir Merkez Hakimevi // Fore Kazık ve Ankraj İşleri"]
        assert "Fore Kazık" in t3["work_items"]
        assert "Ankraj" in t3["work_items"]
        assert t3["deadline_at"] and t3["deadline_at"].startswith("2026-12-20")

        t4 = by_subj["Kayaşehir Panorama Konutları 2. Etap // Zemin İyileştirme ve Jet Grout İhalesi Teklif İstenmesi Hk."]
        assert "Zemin İyileştirme" in t4["work_items"]
        assert "Jet Grout" in t4["work_items"]
        assert "Vizyontek" in t4["company_name"]
        assert t4["deadline_at"] and t4["deadline_at"].startswith("2026-12-16")
    finally:
        vm.close()


def test_tender_radar_urgent_alert_draft_and_sent_transitions(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "tenders_flow.db")
    _install_fast_deterministic_embeddings(vm)
    try:
        # Mock LLM for draft creation
        vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
        vm.engine.provider.call_gemini_api = lambda prompt: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.94,
                "urgency": "high",
                "reason": "İhale teklif talebine birim fiyat taslağı oluşturuldu.",
                "subject": "Re: Maltepe Huzur Evi İhalesi",
                "reply_body": "Sayın Kardelen Hanım,\n\nMaltepe Huzur Evi projesi zemin iyileştirme teklifimiz ekte sunulmuştur.",
            }
        )

        svc = vm.mail_vm.service
        acc = svc.save_account(
            LEGACY_OWNER_USER_ID,
            {
                "provider_type": "imap_smtp",
                "email_address": "yakup@istanbulzemin.com",
                "display_name": "Yakup Alkan",
                "password": "secret-pass",
                "imap_host": "imap.example.com",
                "smtp_host": "smtp.example.com",
            },
        )
        _, tz = resolve_timezone(DEFAULT_TIMEZONE)
        now_dt = datetime.now(tz)
        dl_urgent = (now_dt + timedelta(hours=20)).strftime("%d.%m.%Y %H:%M")
        dl_future = (now_dt + timedelta(days=8)).strftime("%d.%m.%Y %H:%M")
        dl_overdue = (now_dt - timedelta(hours=5)).strftime("%d.%m.%Y %H:%M")

        msg_urgent = _seed_inbox_email(
            svc,
            acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="u-1",
            sender="Kardelen Hançerlioğulları / Özbek İnşaat <kardelen@ozbek.com>",
            to_email="yakup@istanbulzemin.com",
            subject="Maltepe Huzur Evi İhalesi",
            body_text=f"Zemin iyileştirme ve mini kazık işleri için {dl_urgent} tarihine kadar teklif beklenmektedir.",
        )
        msg_overdue = _seed_inbox_email(
            svc,
            acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="u-2",
            sender="Ozan Adalar <ozan@ern.com>",
            to_email="yakup@istanbulzemin.com",
            subject="Aydın Projesi Teklif Talebi",
            body_text=f"Fore kazık işleri kapsamında en geç {dl_overdue} tarihine kadar teklifinizi rica ederiz.",
        )
        _seed_inbox_email(
            svc,
            acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="u-3",
            sender="Volkan Demir <volkan@vizyontek.com>",
            to_email="yakup@istanbulzemin.com",
            subject="Ataşehir Rezidans // Jet Grout İhalesi",
            body_text=f"Jet grout işleri için son teklif tarihi {dl_future}.",
        )

        app = create_app(vm, enforce_auth=False)
        client = TestClient(app)

        r0 = client.get("/api/mail/tenders?status=active")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["summary"]["total_active"] == 3
        assert d0["summary"]["urgent_count"] == 2
        assert d0["summary"]["overdue_count"] == 1
        assert d0["summary"]["no_draft_count"] == 3
        assert all(it["reply_status"] == "no_draft" for it in d0["items"])

        # Taslak oluştur -> durum 'draft_ready' olmalı
        gen = client.post(f"/api/mail/messages/{msg_urgent['id']}/draft", json={})
        assert gen.status_code == 200
        assert gen.json()["action"] == "draft_created"

        r1 = client.get("/api/mail/tenders?status=active").json()
        urgent_item = next(x for x in r1["items"] if x["source_message_id"] == msg_urgent["id"])
        assert urgent_item["reply_status"] == "draft_ready"
        assert urgent_item["draft_id"]
        assert r1["summary"]["draft_ready_count"] == 1
        assert r1["summary"]["no_draft_count"] == 2

        # Elle tarih ve not güncelle + rescan sırasında elle ayarlanan son tarihin korunduğunu doğrula
        patch_dl = client.patch(
            f"/api/mail/tenders/{urgent_item['id']}",
            json={"deadline_at": "2027-01-15 17:30", "notes": "Birim fiyatlar kontrol edildi"},
        )
        assert patch_dl.status_code == 200
        updated_entry = patch_dl.json()["item"]
        assert updated_entry["deadline_at"].startswith("2027-01-15T17:30")
        assert updated_entry["deadline_source"] == "manual"
        assert updated_entry["notes"] == "Birim fiyatlar kontrol edildi"

        rescan = client.post("/api/mail/tenders/scan", json={"force": True})
        assert rescan.status_code == 200
        after_scan = next(x for x in rescan.json()["items"] if x["id"] == urgent_item["id"])
        assert after_scan["deadline_at"].startswith("2027-01-15T17:30")

        # Gönderildi işaretle -> active listesinden çıkıp submitted listesine geçmeli
        mark_sent = client.patch(
            f"/api/mail/tenders/{urgent_item['id']}",
            json={"manual_status": "submitted"},
        )
        assert mark_sent.status_code == 200
        assert mark_sent.json()["item"]["reply_status"] == "sent"
        assert mark_sent.json()["item"]["effective_bucket"] == "submitted"

        # Geciken kaydı takip dışı bırak -> acil sayısı 0'a düşmeli
        overdue_item = next(x for x in r1["items"] if x["source_message_id"] == msg_overdue["id"])
        dismiss = client.patch(
            f"/api/mail/tenders/{overdue_item['id']}",
            json={"manual_status": "dismissed"},
        )
        assert dismiss.status_code == 200
        r2 = client.get("/api/mail/tenders?status=active").json()
        assert r2["summary"]["urgent_count"] == 0
        assert r2["summary"]["submitted_count"] == 1
        assert r2["summary"]["dismissed_count"] == 1
    finally:
        vm.close()


def test_automatic_mail_polling_on_startup_and_tender_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "auto_poll.db"
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=db_file)
    _install_fast_deterministic_embeddings(vm)
    try:
        acc_email = "yakup@istanbulzemin.com"
        parsed = parse_raw_email(
            _make_raw_mime(
                sender="Mehmet Kaya <mehmet@yapi.com>",
                to=acc_email,
                subject="Beylikdüzü Lojistik Depo // Fore Kazık ve İksa İhalesi",
                body_text="Fore kazık ve iksa işleri için en geç 18.12.2026 tarihine kadar birim fiyat teklifi talep edilmektedir.",
                message_id="<auto-poll-1@yapi.com>",
            ),
            external_uid="auto-1",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=acc_email,
            is_read=False,
        )
        vm.mail_vm.service.connector = _FakeMailConnector({acc_email: [parsed]})
        vm.mail_vm.save_account(
            LEGACY_OWNER_USER_ID,
            {
                "provider_type": "imap_smtp",
                "email_address": acc_email,
                "display_name": "Yakup Alkan",
                "password": "secret-pass",
                "imap_host": "imap.example.com",
                "smtp_host": "smtp.example.com",
                "enabled": True,
                "poll_interval_sec": 30,
            },
        )

        # PYTEST_CURRENT_TEST kaldırılarak sunucu başlangıcındaki otomatik başlatma davranışı doğrulanır
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        vm.start_archive_automation(run_startup_reconcile=False)

        assert vm.mail_vm._worker_thread is not None
        assert vm.mail_vm._worker_thread.is_alive()

        deadline = time.time() + 6.0
        tenders: list[dict[str, Any]] = []
        ov: dict[str, Any] = {}
        while time.time() < deadline:
            ov = vm.mail_vm.get_overview(LEGACY_OWNER_USER_ID)
            tenders = vm.mail_vm.list_tenders(LEGACY_OWNER_USER_ID)["items"]
            if ov.get("total_messages", 0) >= 1 and len(tenders) >= 1:
                break
            time.sleep(0.15)

        assert ov.get("worker_running") is True
        assert ov.get("total_messages") == 1
        assert len(tenders) == 1
        assert "Fore Kazık" in tenders[0]["work_items"]
        assert "İksa" in tenders[0]["work_items"]

        # Lifespan üzerinden FastAPI başlatıldığında da işçi açık ve sağlıklı olmalı
        vm.mail_vm.stop_worker()
        app = create_app(vm, enforce_auth=False)
        with TestClient(app) as client:
            res_ov = client.get("/api/mail/overview")
            assert res_ov.status_code == 200
            assert res_ov.json()["worker_running"] is True
    finally:
        vm.close()


def test_tender_radar_static_csp_invariants() -> None:
    html = (ROOT / "views" / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")

    assert "style=" not in html
    assert "<style" not in html.lower()
    assert not re.search(r"\son[a-z]+\s*=", html, flags=re.IGNORECASE)
    assert ".innerHTML" not in js
    assert "function renderAnswer(value,sources=[])" in js
    assert 'id="mail-tab-tenders-btn"' in html
    assert 'id="mail-tender-urgent-banner"' in html
    assert 'id="mail-auto-sync-pill"' in html


def test_tender_radar_browser_e2e(tmp_path: Path) -> None:
    from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer, _find_browser_exe

    exe = _find_browser_exe()
    if not exe:
        pytest.skip("Chrome veya Edge tarayıcı bulunamadı.")

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "tender_radar_e2e.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)

    vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
    vm.engine.provider.call_gemini_api = lambda prompt: json.dumps(  # type: ignore[method-assign]
        {
            "needs_reply": True,
            "confidence": 0.93,
            "urgency": "high",
            "reason": "Acil ihale talebi için teklif taslağı üretildi.",
            "subject": "Re: Maltepe Huzur Evi İhalesi",
            "reply_body": "Sayın Yetkili,\n\nMaltepe Huzur Evi projesi teklif taslağımız ektedir.",
        }
    )

    svc = vm.mail_vm.service
    admin_user = next((u for u in vm.auth_service.list_users() if u["email"] == "admin@istanbulzemin.com"), None)
    assert admin_user is not None
    admin_id = str(admin_user["id"])

    acc = svc.save_account(
        admin_id,
        {
            "provider_type": "imap_smtp",
            "email_address": "yakup@istanbulzemin.com",
            "display_name": "Yakup Alkan",
            "password": "secret-pass",
            "imap_host": "imap.example.com",
            "smtp_host": "smtp.example.com",
            "enabled": True,
            "poll_interval_sec": 60,
        },
    )

    _, tz = resolve_timezone(DEFAULT_TIMEZONE)
    now_dt = datetime.now(tz)
    dl_urgent = (now_dt + timedelta(hours=18)).strftime("%d.%m.%Y %H:%M")
    dl_normal = (now_dt + timedelta(days=6)).strftime("%d.%m.%Y %H:%M")

    _seed_inbox_email(
        svc,
        acc["id"],
        admin_id,
        uid="e2e-1",
        sender="Kardelen Hançerlioğulları / Özbek İnşaat <kardelen@ozbek.com>",
        to_email="yakup@istanbulzemin.com",
        subject="Maltepe Huzur Evi İhalesi",
        body_text=f"Zemin iyileştirme ve fore kazık kalemleri için {dl_urgent} tarihine kadar teklif beklenmektedir.",
    )
    _seed_inbox_email(
        svc,
        acc["id"],
        admin_id,
        uid="e2e-2",
        sender="Volkan Demir <volkan@vizyontekyapi.com.tr>",
        to_email="yakup@istanbulzemin.com",
        subject="Kayaşehir Panorama Konutları 2. Etap // Jet Grout İhalesi",
        body_text=f"Jet grout işleri için en geç {dl_normal} tarihine kadar teklifinizi bekliyoruz.",
    )

    app = create_app(vm, enforce_auth=True)
    try:
        with _TestServer(app) as srv:
            with _CDPBrowser() as browser:
                browser.navigate(srv.base_url)
                assert browser.wait_for(
                    "document.body && !document.body.classList.contains('is-booting')",
                    timeout=15.0,
                )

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

                browser.eval_js("document.querySelector('button[data-view=\"mail\"]')?.click()")
                assert browser.wait_for(
                    "document.body.dataset.screen === 'mail' && document.getElementById('mail-kpi-tenders')?.textContent.trim() === '2'",
                    timeout=12.0,
                )

                # Otomatik tarama hapı ve 48 saat acil uyarı banner'ı görünür olmalı
                assert browser.wait_for(
                    "!document.getElementById('mail-auto-sync-pill').hidden && !document.getElementById('mail-tender-urgent-banner').hidden",
                    timeout=8.0,
                )
                banner_txt = browser.eval_js("document.getElementById('mail-tender-urgent-banner')?.textContent || ''")
                assert "Maltepe Huzur Evi" in banner_txt

                # İhale Radarı sekmesine geç ve kartları doğrula
                browser.eval_js("document.getElementById('mail-tab-tenders-btn')?.click()")
                assert browser.wait_for(
                    "!document.getElementById('mail-panel-tenders').hidden && document.querySelectorAll('.mail-tender-card').length === 2",
                    timeout=8.0,
                )
                radar_txt = browser.eval_js("document.getElementById('mail-tenders-list')?.textContent || ''")
                assert "Zemin İyileştirme" in radar_txt
                assert "Fore Kazık" in radar_txt
                assert "Jet Grout" in radar_txt
                assert "Taslak yok" in radar_txt

                # İlk acil ihaleden tek tıkla taslak üret -> Taslaklar sekmesine geçip taslak açılmalı
                browser.eval_js(
                    "document.querySelector('.mail-tender-card.is-urgent button.mail-primary')?.click()"
                )
                assert browser.wait_for(
                    "!document.getElementById('mail-panel-drafts').hidden && document.querySelectorAll('.mail-draft-card').length >= 1",
                    timeout=10.0,
                )

                # İhale Radarı sekmesine dön -> durum 'Taslak hazır' olmalı ve Gönderildi işaretlenebilmeli
                browser.eval_js("document.getElementById('mail-tab-tenders-btn')?.click()")
                assert browser.wait_for(
                    "!document.getElementById('mail-panel-tenders').hidden && (document.getElementById('mail-tenders-list')?.textContent || '').includes('Taslak hazır')",
                    timeout=8.0,
                )
                browser.eval_js(
                    "Array.from(document.querySelectorAll('.mail-tender-card button')).find(b => b.textContent === 'Gönderildi İşaretle')?.click()"
                )
                assert browser.wait_for(
                    "document.getElementById('mail-kpi-tenders')?.textContent.trim() === '1' && document.getElementById('mail-tender-urgent-banner').hidden",
                    timeout=8.0,
                )
                assert browser.exceptions == [], f"Tarayıcı JS hataları: {browser.exceptions}"
    finally:
        vm.close()
