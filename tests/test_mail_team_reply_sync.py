"""İstanbulzemin AI — Hesaplar Arası Ekip Yanıt Eşitleme ve İhale Radarı Tekilleştirme Testleri."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from services.mail_connector import parse_raw_email
from tests._mock_model_helpers import install_offline_mock_provider
from tests.test_mail_assistant import (
    _FakeMailConnector,
    _install_fast_deterministic_embeddings,
    _make_raw_mime,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _add_acc(
    svc: Any,
    owner_user_id: str,
    email_addr: str,
    display_name: str,
    *,
    is_shared: bool = False,
) -> dict[str, Any]:
    return svc.save_account(
        owner_user_id,
        {
            "provider_type": "imap_smtp",
            "email_address": email_addr,
            "display_name": display_name,
            "password": "secret-pass",
            "imap_host": "imap.example.com",
            "smtp_host": "smtp.example.com",
            "is_shared": is_shared,
            "ignore_forwarded_shared": False,
        },
    )


def test_cross_account_team_reply_sync_draft_closure_and_tender_radar_dedup(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "team_reply_sync.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)

    try:
        admin_user = next(u for u in vm.auth_service.list_users() if u["email"] == "admin@istanbulzemin.com")
        u_yakup = vm.auth_service.create_user("yakup.u@istanbulzemin.com", "Yakup Alkan", "12345678")
        u_zeynep = vm.auth_service.create_user("zeynep.u@istanbulzemin.com", "Zeynep Alkan", "12345678")

        admin_id = str(admin_user["id"])
        yakup_id = str(u_yakup["id"])
        zeynep_id = str(u_zeynep["id"])

        svc = vm.mail_vm.service
        acc_info = _add_acc(svc, admin_id, "info@istanbulzemin.com", "İstanbulzemin Info", is_shared=True)
        acc_yakup = _add_acc(svc, yakup_id, "yakup@istanbulzemin.com", "Yakup Alkan", is_shared=False)
        acc_zeynep = _add_acc(svc, zeynep_id, "zeynep@istanbulzemin.com", "Zeynep Alkan", is_shared=False)

        vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
        vm.engine.provider.call_gemini_api = lambda prompt, **kw: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.92,
                "urgency": "normal",
                "reason": "İhale talebi için taslak oluşturuldu.",
                "subject": "Re: İhale Teklif Talebi",
                "reply_body": "Merhaba,\n\nTeklif çalışmalarımız hazırlanmaktadır.",
            }
        )

        # ------------------------------------------------------------------
        # Senaryo 1: ABC İnşaat info@'ya mail atar -> info@, yakup@ ve zeynep@'e gelir.
        # Zeynep Outlook/Gmail üzerinden yanıtlar -> yakup@ ve info@'da taslaklar kapanır,
        # mesajlar ve birleştirilmiş İhale Radarı "Yanıtlandı (Zeynep Alkan)" olur.
        # ------------------------------------------------------------------
        now_ts = time.time()
        raw_t1 = _make_raw_mime(
            sender="Ayşe Kaya <ayse@abcinsaat.com>",
            to="info@istanbulzemin.com",
            subject="Kartal Konutları // Fore Kazık İhalesi Teklif Talebi",
            body_text="Fore kazık işleri için en geç 22.12.2026 tarihine kadar birim fiyat teklifinizi rica ederiz.",
            message_id="<tender-abc-1@abcinsaat.com>",
        )
        conn = _FakeMailConnector(
            {
                "info@istanbulzemin.com": [
                    parse_raw_email(raw_t1, external_uid="t1-info", folder_role="inbox", account_email="info@istanbulzemin.com")
                ],
                "yakup@istanbulzemin.com": [
                    parse_raw_email(raw_t1, external_uid="t1-yakup", folder_role="inbox", account_email="yakup@istanbulzemin.com")
                ],
                "zeynep@istanbulzemin.com": [
                    parse_raw_email(raw_t1, external_uid="t1-zeynep", folder_role="inbox", account_email="zeynep@istanbulzemin.com")
                ],
            }
        )
        svc.connector = conn
        svc.sync_account_history(acc_info["id"], admin_id, process_new=False)
        svc.sync_account_history(acc_yakup["id"], yakup_id, process_new=False)
        svc.sync_account_history(acc_zeynep["id"], zeynep_id, process_new=False)

        # Zaman damgasını kesinleştir (test hızlı çalıştığında t1 eski kalsın)
        with vm.engine.catalog.atomic("t1_ts"):
            vm.engine.catalog._conn.execute("UPDATE email_messages SET sent_at_ts = ?", (now_ts - 600.0,))

        # Info ve Yakup için taslak üretilsin (bekleyen onay)
        m_info_t1 = svc.list_messages(admin_id, account_id=acc_info["id"], folder_role="inbox")[0]
        m_yakup_t1 = svc.list_messages(yakup_id, account_id=acc_yakup["id"], folder_role="inbox")[0]
        svc.evaluate_and_draft_message(acc_info["id"], m_info_t1["id"], admin_id, force=True, is_admin=True)
        svc.evaluate_and_draft_message(acc_yakup["id"], m_yakup_t1["id"], yakup_id, force=True)

        app = create_app(vm, enforce_auth=True)
        c_yakup = TestClient(app)
        assert c_yakup.post("/api/auth/login", json={"email": "yakup.u@istanbulzemin.com", "password": "12345678"}).status_code == 200
        c_zeynep = TestClient(app)
        assert c_zeynep.post("/api/auth/login", json={"email": "zeynep.u@istanbulzemin.com", "password": "12345678"}).status_code == 200

        # Yakup tüm hesaplar görünümünde info@ + yakup@ aynı ihaleyi TEK kart görmeli (Seçenek A)
        radar_y_before = c_yakup.get("/api/mail/tenders?status=active").json()
        assert radar_y_before["summary"]["total_active"] == 1
        assert len(radar_y_before["items"]) == 1
        t_item_before = radar_y_before["items"][0]
        assert t_item_before["merged_count"] == 2
        assert set(t_item_before["account_emails"]) == {"info@istanbulzemin.com", "yakup@istanbulzemin.com"}
        assert len(c_yakup.get("/api/mail/drafts?status=pending_approval").json()) == 2

        # Zeynep'in şirket içine gönderdiği mesaj (müşteriye değil) yanıt sayılmamalı
        raw_internal = _make_raw_mime(
            sender="Zeynep Alkan <zeynep@istanbulzemin.com>",
            to="yakup@istanbulzemin.com",
            subject="Kartal Konutları // Fore Kazık İhalesi Teklif Talebi",
            body_text="Yakup Bey buna ben bakayım mı?",
            message_id="<zeynep-internal-1@istanbulzemin.com>",
        )
        p_int = parse_raw_email(raw_internal, external_uid="s-int-1", folder_role="sent", account_email="zeynep@istanbulzemin.com")
        p_int["sent_at_ts"] = now_ts - 300.0
        conn.messages_by_email["zeynep@istanbulzemin.com"].append(p_int)
        svc.sync_account_history(acc_zeynep["id"], zeynep_id, process_new=False)
        assert c_yakup.get("/api/mail/tenders?status=active").json()["summary"]["total_active"] == 1

        # Şimdi Zeynep gerçekten müşteriye yanıtlar (Outlook/Gmail üzerinden, In-Reply-To ile)
        raw_zeynep_reply = _make_raw_mime(
            sender="Zeynep Alkan <zeynep@istanbulzemin.com>",
            to="ayse@abcinsaat.com",
            subject="Re: Kartal Konutları // Fore Kazık İhalesi Teklif Talebi",
            body_text="Merhaba Ayşe Hanım, Kartal projesi teklifimiz ektedir.",
            message_id="<zeynep-sent-abc-1@istanbulzemin.com>",
            in_reply_to="<tender-abc-1@abcinsaat.com>",
            references="<tender-abc-1@abcinsaat.com>",
        )
        p_zrep = parse_raw_email(raw_zeynep_reply, external_uid="s-zeynep-1", folder_role="sent", account_email="zeynep@istanbulzemin.com")
        p_zrep["sent_at_ts"] = now_ts - 60.0
        conn.messages_by_email["zeynep@istanbulzemin.com"].append(p_zrep)
        svc.sync_account_history(acc_zeynep["id"], zeynep_id, process_new=False)

        # Hem info@ hem yakup@ kutusunda ileti artık "colleague_replied" ve is_replied=True olmalı
        yakup_msgs = c_yakup.get(f"/api/mail/messages?account_id={acc_yakup['id']}&folder_role=inbox").json()
        assert yakup_msgs[0]["is_replied"] is True
        assert yakup_msgs[0]["triage_status"] == "colleague_replied"
        assert yakup_msgs[0]["replied_by_email"] == "zeynep@istanbulzemin.com"
        assert yakup_msgs[0]["replied_by_name"] == "Zeynep Alkan"

        info_msgs = svc.list_messages(admin_id, account_id=acc_info["id"], folder_role="inbox", is_admin=True)
        assert info_msgs[0]["is_replied"] is True
        assert info_msgs[0]["triage_status"] == "colleague_replied"

        # Bekleyen taslaklar otomatik kapatılmış olmalı (Seçenek 1)
        assert c_yakup.get("/api/mail/drafts?status=pending_approval").json() == []

        # Yakup'un İhale Radarında aktif iş kalmamalı, "Gönderildi" sekmesinde Zeynep adıyla görünmeli
        radar_y_after = c_yakup.get("/api/mail/tenders?status=active").json()
        assert radar_y_after["summary"]["total_active"] == 0
        assert radar_y_after["summary"]["submitted_count"] == 1
        radar_y_sub = c_yakup.get("/api/mail/tenders?status=submitted").json()
        assert len(radar_y_sub["items"]) == 1
        assert radar_y_sub["items"][0]["reply_status"] == "sent"
        assert radar_y_sub["items"][0]["replied_by_email"] == "zeynep@istanbulzemin.com"
        assert radar_y_sub["items"][0]["replied_by_name"] == "Zeynep Alkan"

        # ------------------------------------------------------------------
        # Senaryo 2: Yönlendirmede Message-ID değişmişse (Fwd:) + Zeynep Asistan üzerinden onaylayıp gönderirse
        # ------------------------------------------------------------------
        raw_orig_z = _make_raw_mime(
            sender="Murat Bey <murat@xyzinsaat.com>",
            to="info@istanbulzemin.com",
            subject="Beykoz Rezidans // Jet Grout Teklif İstemi",
            body_text="Beykoz rezidans jet grout kalemi için en geç 25.12.2026 tarihine kadar fiyat teklifi rica ederiz.",
            message_id="<orig-xyz-2@xyzinsaat.com>",
        )
        raw_fwd_y = _make_raw_mime(
            sender="İstanbulzemin Info <info@istanbulzemin.com>",
            to="yakup@istanbulzemin.com",
            subject="Fwd: Beykoz Rezidans // Jet Grout Teklif İstemi",
            body_text="From: Murat Bey <murat@xyzinsaat.com>\nBeykoz rezidans jet grout kalemi için en geç 25.12.2026 tarihine kadar fiyat teklifi rica ederiz.",
            message_id="<fwd-yakup-xyz-2@istanbulzemin.com>",
            extra_headers={"Reply-To": "murat@xyzinsaat.com"},
        )
        p_z2 = parse_raw_email(raw_orig_z, external_uid="t2-zeynep", folder_role="inbox", account_email="zeynep@istanbulzemin.com")
        p_z2["sent_at_ts"] = now_ts - 400.0
        p_y2 = parse_raw_email(raw_fwd_y, external_uid="t2-yakup", folder_role="inbox", account_email="yakup@istanbulzemin.com")
        p_y2["sent_at_ts"] = now_ts - 390.0

        conn.messages_by_email["zeynep@istanbulzemin.com"].append(p_z2)
        conn.messages_by_email["yakup@istanbulzemin.com"].append(p_y2)
        svc.sync_account_history(acc_zeynep["id"], zeynep_id, process_new=False)
        svc.sync_account_history(acc_yakup["id"], yakup_id, process_new=False)

        z_msgs2 = svc.list_messages(zeynep_id, account_id=acc_zeynep["id"], folder_role="inbox")
        m_z2 = next(m for m in z_msgs2 if "Beykoz Rezidans" in m["subject"])
        d_z2 = svc.evaluate_and_draft_message(acc_zeynep["id"], m_z2["id"], zeynep_id, force=True)["draft"]

        # Zeynep taslağı direkt murat@xyzinsaat.com'a Asistan'dan gönderir
        assert c_zeynep.post(
            f"/api/mail/drafts/{d_z2['id']}/approve",
            json={"recipient_email": "murat@xyzinsaat.com", "subject": "Re: Beykoz Rezidans // Jet Grout Teklif İstemi"},
        ).status_code == 200

        yakup_msgs2 = c_yakup.get(f"/api/mail/messages?account_id={acc_yakup['id']}&folder_role=inbox").json()
        y_xyz = next(m for m in yakup_msgs2 if "Beykoz Rezidans" in m["subject"])
        assert y_xyz["is_replied"] is True
        assert y_xyz["triage_status"] == "colleague_replied"
        assert y_xyz["replied_by_email"] == "zeynep@istanbulzemin.com"

        assert c_yakup.get("/api/mail/tenders?status=active").json()["summary"]["total_active"] == 0

        # ------------------------------------------------------------------
        # Senaryo 3: İhale Radarında manuel "Gönderildi İşaretle" diğer kullanıcılara da yansımalı
        # ------------------------------------------------------------------
        raw_t3 = _make_raw_mime(
            sender="Hakan Demir <hakan@kuzeyyapi.com>",
            to="info@istanbulzemin.com",
            subject="Ümraniye Metro // Ankraj ve İksa İhalesi",
            body_text="Ankraj ve iksa işleri için 28.12.2026 tarihine kadar teklif beklenmektedir.",
            message_id="<tender-man-3@kuzeyyapi.com>",
        )
        p_y3 = parse_raw_email(raw_t3, external_uid="t3-yakup", folder_role="inbox", account_email="yakup@istanbulzemin.com")
        p_z3 = parse_raw_email(raw_t3, external_uid="t3-zeynep", folder_role="inbox", account_email="zeynep@istanbulzemin.com")
        conn.messages_by_email["yakup@istanbulzemin.com"].append(p_y3)
        conn.messages_by_email["zeynep@istanbulzemin.com"].append(p_z3)
        svc.sync_account_history(acc_yakup["id"], yakup_id, process_new=False)
        svc.sync_account_history(acc_zeynep["id"], zeynep_id, process_new=False)

        assert c_yakup.get("/api/mail/tenders?status=active").json()["summary"]["total_active"] == 1
        z_tenders = c_zeynep.get("/api/mail/tenders?status=active").json()["items"]
        assert len(z_tenders) == 1

        patch_res = c_zeynep.patch(
            f"/api/mail/tenders/{z_tenders[0]['id']}",
            json={"manual_status": "submitted", "notes": "Telefonla fiyat iletildi"},
        )
        assert patch_res.status_code == 200
        assert c_yakup.get("/api/mail/tenders?status=active").json()["summary"]["total_active"] == 0
        y_sub_items = c_yakup.get("/api/mail/tenders?status=submitted").json()["items"]
        assert any("Ümraniye Metro" in it["subject"] and it["effective_bucket"] == "submitted" for it in y_sub_items)
    finally:
        vm.close()
