"""İstanbulzemin AI — Hesap Bazlı Yazım Karakteri, Hitap Profili ve Örnek Belleği Testleri."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from services.mail_assistant_service import LEGACY_OWNER_USER_ID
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


def _seed_mail(
    svc: Any,
    account_id: str,
    owner_user_id: str,
    *,
    uid: str,
    folder_role: str,
    sender: str,
    to: str,
    subject: str,
    body_text: str,
) -> dict[str, Any]:
    raw = _make_raw_mime(
        sender=sender,
        to=to,
        subject=subject,
        body_text=body_text,
        message_id=f"<{uid}@style.example.com>",
    )
    parsed = parse_raw_email(
        raw,
        external_uid=uid,
        folder_role=folder_role,
        folder_name="Sent" if folder_role == "sent" else "INBOX",
        account_email=sender if folder_role == "sent" else to,
        is_read=True if folder_role == "sent" else False,
    )
    acct_row = svc._get_account_row(account_id, owner_user_id)
    acct_email = str(acct_row["email_address"]).lower()
    svc.connector = _FakeMailConnector({acct_email: [parsed]})
    svc.sync_account_history(account_id, owner_user_id, process_new=False)
    rows = svc.list_messages(owner_user_id, account_id=account_id, folder_role=folder_role, limit=50)
    return next(r for r in rows if r["subject"] == subject)


def test_per_account_style_analysis_and_recipient_greetings(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "style_analysis.db")
    _install_fast_deterministic_embeddings(vm)
    try:
        svc = vm.mail_vm.service
        personal_acc = svc.save_account(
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
        shared_acc = svc.save_account(
            LEGACY_OWNER_USER_ID,
            {
                "provider_type": "imap_smtp",
                "email_address": "info@istanbulzemin.com",
                "display_name": "İstanbulzemin Kurumsal",
                "password": "secret-pass",
                "imap_host": "imap.example.com",
                "smtp_host": "smtp.example.com",
                "is_shared": True,
            },
        )

        # Kişisel hesapta kısa, yarı-resmi gönderimler + alıntı kuyruğu temizleme testi
        _seed_mail(
            svc,
            personal_acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="p-sent-1",
            folder_role="sent",
            sender="Yakup Alkan <yakup@istanbulzemin.com>",
            to="volkan@vizyontek.com",
            subject="Re: Kayaşehir Jet Grout",
            body_text=(
                "Merhaba Volkan Bey,\n\n"
                "Birim fiyat teklifimizi yarın öğlene kadar iletiyoruz.\n\n"
                "İyi çalışmalar dilerim\n"
                "Yakup Alkan\n"
                "-----Original Message-----\n"
                "From: Volkan Demir\n"
                "Sayın Yetkili uzun alıntı metni burada tekrar ediyor " * 20
            ),
        )
        _seed_mail(
            svc,
            personal_acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="p-sent-2",
            folder_role="sent",
            sender="Yakup Alkan <yakup@istanbulzemin.com>",
            to="ahmet@ekip.com",
            subject="Re: Şantiye programı",
            body_text=(
                "Merhaba Ahmet Bey,\n\n"
                "Makine sevkiyatı pazartesi 08:30'da başlayacak.\n\n"
                "İyi çalışmalar dilerim\n"
                "Yakup Alkan"
            ),
        )

        # Ortak hesapta resmi ve detaylı gönderimler
        _seed_mail(
            svc,
            shared_acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="s-sent-1",
            folder_role="sent",
            sender="İstanbulzemin <info@istanbulzemin.com>",
            to="ihale@kurum.com",
            subject="Re: İhale Teklif Dosyası",
            body_text=(
                "Sayın Yetkili,\n\n"
                "Kurumunuza ait zemin iyileştirme ve fore kazık işleri kapsamındaki teknik şartname incelenmiştir.\n"
                "- Mobilizasyon ve demobilizasyon bedelleri teklif kapsamına dahil edilmiştir.\n"
                "- İmalat öncesi zemin etüt raporu ve aplikasyon planı teyit edilecektir.\n"
                "- Tüm birim fiyatlar Türk Lirası cinsinden ve KDV hariç olarak hazırlanmıştır.\n"
                "Detaylı metraj tablosu ve iş programı onayınız sonrasında paylaşılacaktır.\n\n"
                "Bilgilerinize sunarız\n"
                "İstanbulzemin Ekibi"
            ),
        )

        p_prof = svc.analyze_account_style_profile(personal_acc["id"], LEGACY_OWNER_USER_ID, use_llm=False)
        s_prof = svc.analyze_account_style_profile(shared_acc["id"], LEGACY_OWNER_USER_ID, use_llm=False)

        assert p_prof["has_profile"] is True
        assert "Merhaba" in p_prof["greeting_style"]
        assert p_prof["formality_level"] == "yarı-resmi"
        assert p_prof["length_preference"] == "kısa_net"
        assert p_prof["closing_style"] == "İyi çalışmalar dilerim"
        assert "Yakup Alkan" in p_prof["signature_block"]
        assert p_prof["analyzed_sent_count"] == 2
        assert any(
            r["recipient_email"] == "volkan@vizyontek.com" and r["last_greeting"] == "Merhaba Volkan Bey"
            for r in p_prof["recipient_styles"]
        )

        assert s_prof["has_profile"] is True
        assert "Sayın" in s_prof["greeting_style"]
        assert s_prof["formality_level"] == "resmi"
        assert s_prof["closing_style"] == "Bilgilerinize sunarız"
        assert "maddeler halinde" in s_prof["tone_notes"]
        assert "İstanbulzemin Ekibi" in s_prof["signature_block"]
    finally:
        vm.close()


def test_style_profile_custom_rules_examples_prompt_and_permissions(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "style_prompt.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)

    captured_prompts: list[str] = []

    def _mock_gemini(prompt: str, **kwargs: Any) -> str:
        captured_prompts.append(prompt)
        return json.dumps(
            {
                "needs_reply": True,
                "confidence": 0.92,
                "urgency": "normal",
                "reason": "Alıcıya özel hitap ve yazım kuralları uygulanarak taslak hazırlandı.",
                "subject": "Re: Başakşehir Fore Kazık Teklifi",
                "reply_body": "Merhaba Volkan Bey,\n\nFore kazık teklifimiz KDV hariç hazırlanmaktadır.\n\nİyi çalışmalar dilerim\nYakup Alkan",
            }
        )

    vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
    vm.engine.provider.call_gemini_api = _mock_gemini  # type: ignore[method-assign]

    try:
        admin_user = next(u for u in vm.auth_service.list_users() if u["email"] == "admin@istanbulzemin.com")
        std_user = vm.auth_service.create_user("standart@istanbulzemin.com", "Standart Üye", "12345678")
        admin_id = str(admin_user["id"])

        svc = vm.mail_vm.service
        shared_acc = svc.save_account(
            admin_id,
            {
                "provider_type": "imap_smtp",
                "email_address": "teklif@istanbulzemin.com",
                "display_name": "İstanbulzemin Teklif",
                "password": "secret-pass",
                "imap_host": "imap.example.com",
                "smtp_host": "smtp.example.com",
                "is_shared": True,
            },
        )
        _seed_mail(
            svc,
            shared_acc["id"],
            admin_id,
            uid="sent-volkan-1",
            folder_role="sent",
            sender="İstanbulzemin Teklif <teklif@istanbulzemin.com>",
            to="volkan@vizyontek.com",
            subject="Re: Önceki Zemin İyileştirme Talebi",
            body_text="Merhaba Volkan Bey,\n\nÖnceki projeniz için jet grout birim fiyatlarımızı ekte iletiyoruz.\n\nİyi çalışmalar dileriz",
        )
        inbox_msg = _seed_mail(
            svc,
            shared_acc["id"],
            admin_id,
            uid="in-volkan-2",
            folder_role="inbox",
            sender="Volkan Demir <volkan@vizyontek.com>",
            to="teklif@istanbulzemin.com",
            subject="Başakşehir Fore Kazık Teklifi",
            body_text="Başakşehir projesi fore kazık kalemleri için teklifinizi rica ederiz.",
        )

        app = create_app(vm, enforce_auth=True)
        client_admin = TestClient(app)
        assert client_admin.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200

        client_std = TestClient(app)
        assert client_std.post("/api/auth/login", json={"email": "standart@istanbulzemin.com", "password": "12345678"}).status_code == 200

        # Standart kullanıcı ortak hesabın stil profilini okuyabilir ama değiştiremez (403)
        assert client_std.get(f"/api/mail/accounts/{shared_acc['id']}/style-profile").status_code == 200
        assert client_std.put(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile",
            json={"custom_rules": "Yetkisiz değişiklik"},
        ).status_code == 403
        assert client_std.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/analyze",
            json={"use_llm": False},
        ).status_code == 403

        # Yönetici özel yazım kuralı ve altın örnek kaydeder
        put_res = client_admin.put(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile",
            json={
                "greeting_style": "Merhaba [Ad] Bey/Hanım",
                "formality_level": "yarı-resmi",
                "length_preference": "kısa_net",
                "closing_style": "İyi çalışmalar dileriz",
                "custom_rules": "Fiyat tekliflerinde mutlaka KDV hariç ve 15 gün geçerlilik notu ekle.",
                "pinned_examples": "Merhaba [Ad] Bey,\n\nTalebiniz için birim fiyat teklifimiz KDV hariç olarak ekte sunulmuştur.\n\nİyi çalışmalar dileriz",
            },
        )
        assert put_res.status_code == 200
        saved_sp = put_res.json()
        assert saved_sp["manual_override"] is True
        assert "KDV hariç" in saved_sp["custom_rules"]
        assert len(saved_sp["pinned_examples"]) == 1

        # Arka plan gönderim senkronizasyonu (preserve_manual=True) elle kaydedilen kuralları bozmamalı
        _seed_mail(
            svc,
            shared_acc["id"],
            admin_id,
            uid="sent-other-2",
            folder_role="sent",
            sender="İstanbulzemin Teklif <teklif@istanbulzemin.com>",
            to="diger@firma.com",
            subject="Re: Bilgi",
            body_text="Sayın Yetkili,\n\nDetaylı teknik açıklama metni burada yer almaktadır.\n\nSaygılarımızla",
        )
        after_sync = svc.get_account_style_profile(shared_acc["id"], admin_id)
        assert after_sync["greeting_style"] == "Merhaba [Ad] Bey/Hanım"
        assert "KDV hariç" in after_sync["custom_rules"]

        # Taslak üretiminde hem profil kuralları, hem altın örnek, hem alıcı hitabı prompta girmeli
        gen_res = client_admin.post(f"/api/mail/messages/{inbox_msg['id']}/draft", json={})
        assert gen_res.status_code == 200
        assert captured_prompts
        last_prompt = captured_prompts[-1]
        assert "HESAP YAZIM KARAKTERİ VE HİTAP PROFİLİ" in last_prompt
        assert "Merhaba [Ad] Bey/Hanım" in last_prompt
        assert "KDV hariç ve 15 gün geçerlilik" in last_prompt
        assert "Bu alıcıyla" in last_prompt
        assert "Merhaba Volkan Bey" in last_prompt
        assert "[Altın Örnek 1]" in last_prompt
    finally:
        vm.close()


def test_style_profile_browser_e2e(tmp_path: Path) -> None:
    from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer, _find_browser_exe

    exe = _find_browser_exe()
    if not exe:
        pytest.skip("Chrome veya Edge tarayıcı bulunamadı.")

    js_text = (ROOT / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")
    assert ".innerHTML" not in js_text
    assert "function renderAnswer(value,sources=[])" in js_text

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "style_e2e.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)
    vm.engine.provider.cloud_readiness = lambda: {"ready": False, "backend": "offline"}  # type: ignore[method-assign]

    admin_user = next(u for u in vm.auth_service.list_users() if u["email"] == "admin@istanbulzemin.com")
    admin_id = str(admin_user["id"])
    svc = vm.mail_vm.service
    acc = svc.save_account(
        admin_id,
        {
            "provider_type": "imap_smtp",
            "email_address": "yakup@istanbulzemin.com",
            "display_name": "Yakup Alkan",
            "password": "secret-pass",
            "imap_host": "imap.example.com",
            "smtp_host": "smtp.example.com",
        },
    )
    _seed_mail(
        svc,
        acc["id"],
        admin_id,
        uid="e2e-sent-1",
        folder_role="sent",
        sender="Yakup Alkan <yakup@istanbulzemin.com>",
        to="kardelen@ozbek.com",
        subject="Re: Maltepe Huzur Evi",
        body_text="Merhaba Kardelen Hanım,\n\nTeklif çalışmamızı hafta sonuna kadar ileteceğiz.\n\nİyi çalışmalar dilerim\nYakup Alkan",
    )

    app = create_app(vm, enforce_auth=True)
    try:
        with _TestServer(app) as srv:
            with _CDPBrowser() as browser:
                browser.navigate(srv.base_url)
                assert browser.wait_for("document.body && !document.body.classList.contains('is-booting')", timeout=15.0)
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
                assert browser.wait_for("document.body && !document.body.classList.contains('is-booting')", timeout=15.0)

                browser.eval_js("document.querySelector('button[data-view=\"mail\"]')?.click()")
                assert browser.wait_for("document.body.dataset.screen === 'mail'", timeout=10.0)
                browser.eval_js("document.getElementById('mail-tab-accounts-btn')?.click()")
                assert browser.wait_for(
                    "!document.getElementById('mail-panel-accounts').hidden && document.querySelectorAll('.mail-style-panel').length === 1",
                    timeout=8.0,
                )

                # Karakter panelini aç ve analiz et
                browser.eval_js("document.querySelector('.mail-style-panel > summary')?.click()")
                assert browser.wait_for("document.querySelector('.mail-style-panel')?.open === true", timeout=5.0)
                browser.eval_js("document.querySelector('.mail-style-analyze-btn')?.click()")
                assert browser.wait_for(
                    "(document.querySelector('.mail-style-summary-text')?.textContent || '').includes('gönderilmiş e-posta incelendi')",
                    timeout=8.0,
                )
                panel_txt = browser.eval_js("document.querySelector('.mail-style-panel')?.textContent || ''")
                assert "Merhaba Kardelen Hanım" in panel_txt

                # Özel kural + altın örnek kaydedip reload sonrası kalıcılığını doğrula
                browser.eval_js(
                    f"""
                    (() => {{
                      const r = document.getElementById('mail-style-{acc["id"]}-rules');
                      const e = document.getElementById('mail-style-{acc["id"]}-examples');
                      r.value = 'Her teklifte KDV hariç belirt.';
                      e.value = 'Merhaba [Ad] Bey,\\n\\nBirim fiyat teklifimiz ektedir.\\n\\nİyi çalışmalar dilerim';
                      document.querySelector('.mail-style-save-btn')?.click();
                    }})()
                    """
                )
                assert browser.wait_for(
                    "(document.getElementById('mail-global-feedback')?.textContent || '').includes('kaydedildi')",
                    timeout=8.0,
                )

                browser.reload()
                assert browser.wait_for("document.body && !document.body.classList.contains('is-booting')", timeout=15.0)
                browser.eval_js("document.querySelector('button[data-view=\"mail\"]')?.click()")
                browser.eval_js("document.getElementById('mail-tab-accounts-btn')?.click()")
                assert browser.wait_for("document.querySelectorAll('.mail-style-panel').length === 1", timeout=8.0)
                saved_rule = browser.eval_js(f"document.getElementById('mail-style-{acc['id']}-rules')?.value || ''")
                assert saved_rule == "Her teklifte KDV hariç belirt."

                # Altın örnek kartının göründüğünü doğrula ve kart üzerinden tekil silme yap
                browser.eval_js("document.querySelector('.mail-style-panel > summary')?.click()")
                assert browser.wait_for("document.querySelectorAll('.mail-style-ex-del-btn').length === 1", timeout=5.0)
                browser.eval_js("document.querySelector('.mail-style-ex-del-btn')?.click()")
                assert browser.wait_for(
                    "(document.getElementById('mail-global-feedback')?.textContent || '').includes('Örnek silindi') || (document.getElementById('mail-global-feedback')?.textContent || '').includes('silindi')",
                    timeout=8.0,
                )
                assert browser.wait_for("document.querySelectorAll('.mail-style-ex-del-btn').length === 0", timeout=5.0)

                # Öğrenilen kural ekle -> düzenle -> AI talimat çubuğunu kullan
                browser.eval_js(
                    """
                    (() => {
                      const inp = document.querySelector('.mail-style-add-rule-input');
                      inp.value = 'Tekliflerde nakliye kapsamını belirt.';
                      document.querySelector('.mail-style-add-rule-btn')?.click();
                    })()
                    """
                )
                assert browser.wait_for("document.querySelectorAll('.mail-style-rule-input').length === 1", timeout=8.0)
                browser.eval_js(
                    """
                    (() => {
                      const ri = document.querySelector('.mail-style-rule-input');
                      ri.value = 'Tekliflerde nakliye ve KDV durumunu açıkça belirt.';
                      document.querySelector('.mail-style-rule-save-btn')?.click();
                    })()
                    """
                )
                assert browser.wait_for(
                    "(document.getElementById('mail-global-feedback')?.textContent || '').includes('güncellendi')",
                    timeout=8.0,
                )

                # Yapay Zekaya Talimat Ver çubuğundan doğal dille örnek ekle ve eski kuralın kaldığını doğrula
                browser.eval_js(
                    """
                    (() => {
                      const aiIn = document.querySelector('.mail-style-ai-input');
                      aiIn.value = 'Yeni örnek ekle: Merhaba Volkan Bey, güncel fiyatımız ektedir.';
                      document.querySelector('.mail-style-ai-instruct-btn')?.click();
                    })()
                    """
                )
                assert browser.wait_for("document.querySelectorAll('.mail-style-ex-del-btn').length === 1", timeout=8.0)
                ex_card_val = browser.eval_js("document.querySelector('.mail-style-example-text-input')?.value || ''")
                assert "güncel fiyatımız ektedir" in ex_card_val

                # Hesap Düzenle açıldığında uzun onay kutusu metinlerinin ve form alanlarının sağa taşmadığını doğrula
                browser.eval_js("Array.from(document.querySelectorAll('.mail-account-actions button')).find(x => x.textContent.includes('Düzenle'))?.click()")
                assert browser.wait_for("document.getElementById('mail-manual-connect')?.open === true", timeout=5.0)
                for vp_w in (1100, 960, 420):
                    browser.send("Emulation.setDeviceMetricsOverride", {"width": vp_w, "height": 860, "deviceScaleFactor": 1, "mobile": False})
                    geom = browser.eval_js(
                        """(() => {
                          const manual = document.getElementById('mail-manual-connect').getBoundingClientRect();
                          const form = document.getElementById('mail-account-form').getBoundingClientRect();
                          const chk = document.getElementById('mail-acc-ignore-shared-wrap').getBoundingClientRect();
                          const sp = document.querySelector('.mail-style-panel').getBoundingClientRect();
                          return {
                            vw: window.innerWidth,
                            sw: document.documentElement.scrollWidth,
                            manualRight: Math.round(manual.right),
                            formRight: Math.round(form.right),
                            chkRight: Math.round(chk.right),
                            spRight: Math.round(sp.right)
                          };
                        })()"""
                    )
                    assert geom["sw"] <= geom["vw"], f"Yatay taşma ({vp_w}px): {geom}"
                    assert geom["formRight"] <= geom["manualRight"], f"Form sağa taştı ({vp_w}px): {geom}"
                    assert geom["chkRight"] <= geom["manualRight"], f"Onay kutusu sağa taştı ({vp_w}px): {geom}"
                    assert geom["spRight"] <= geom["vw"], f"Stil paneli sağa taştı ({vp_w}px): {geom}"

                assert browser.exceptions == [], f"Tarayıcı JS hataları: {browser.exceptions}"
    finally:
        vm.close()


def test_draft_edit_feedback_learning_and_prompt_injection(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "draft_feedback.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)

    captured_prompts: list[str] = []

    def _mock_gemini(prompt: str, **kwargs: Any) -> str:
        captured_prompts.append(prompt)
        if "Kullanıcı yapay zekanın ürettiği e-posta taslağını gönderilmeden önce düzeltti" in prompt:
            return json.dumps(
                {
                    "diff_summary": "Hitap daha samimi yapıldı ve KDV hariç bilgisi eklendi.",
                    "learned_rule": "Volkan Bey gibi tanıdık alıcılara Merhaba ile başla ve tekliflerde KDV hariç belirt.",
                    "example_label": "KDV Hariç Teklif Yanıtı",
                }
            )
        return json.dumps(
            {
                "needs_reply": True,
                "confidence": 0.91,
                "urgency": "normal",
                "reason": "Teklif talebine taslak hazırlandı.",
                "subject": "Re: Fore Kazık Fiyat Talebi",
                "reply_body": "Sayın Yetkili,\n\nProjenizle ilgili detaylı teklif çalışmamız en kısa sürede paylaşılacaktır.\n\nSaygılarımızla",
            }
        )

    vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
    vm.engine.provider.call_gemini_api = _mock_gemini  # type: ignore[method-assign]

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
        msg_unchanged = _seed_mail(
            svc,
            acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="in-unchanged-1",
            folder_role="inbox",
            sender="Müşteri <musteri@firma.com>",
            to="yakup@istanbulzemin.com",
            subject="Ön Bilgi Talebi",
            body_text="Ön bilgi rica ederiz.",
        )
        msg_edit = _seed_mail(
            svc,
            acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="in-edit-1",
            folder_role="inbox",
            sender="Volkan Demir <volkan@vizyontek.com>",
            to="yakup@istanbulzemin.com",
            subject="Fore Kazık Fiyat Talebi",
            body_text="Fore kazık için birim fiyatınızı alabilir miyiz?",
        )
        msg_next = _seed_mail(
            svc,
            acc["id"],
            LEGACY_OWNER_USER_ID,
            uid="in-next-2",
            folder_role="inbox",
            sender="Volkan Demir <volkan@vizyontek.com>",
            to="yakup@istanbulzemin.com",
            subject="Jet Grout Fiyat Talebi",
            body_text="Jet grout birim fiyatınızı paylaşır mısınız?",
        )

        fake_conn = _FakeMailConnector()
        svc.connector = fake_conn

        app = create_app(vm, enforce_auth=False)
        client = TestClient(app)

        # 1) Düzenlenmeden gönderilen taslak öğrenme kaydı OLUŞTURMAMALI
        r_d0 = client.post(f"/api/mail/messages/{msg_unchanged['id']}/draft")
        assert r_d0.status_code == 200
        d0 = r_d0.json()["draft"]
        assert d0["initial_body_text"] == d0["body_text"]
        r_s0 = client.post(f"/api/mail/drafts/{d0['id']}/approve", json={})
        assert r_s0.status_code == 200
        assert r_s0.json().get("learned_feedback") is None
        assert client.get(f"/api/mail/accounts/{acc['id']}/style-profile/feedback").json() == []

        # 2) Ara PUT kaydı + Onayla & Gönder -> initial_body_text ile kıyaslanıp otomatik öğrenmeli
        r_d1 = client.post(f"/api/mail/messages/{msg_edit['id']}/draft")
        assert r_d1.status_code == 200
        d1 = r_d1.json()["draft"]
        edited_body = "Merhaba Volkan Bey,\n\nFore kazık birim fiyatımız 1.450 TL + KDV hariçtir.\n\nİyi çalışmalar dilerim\nYakup Alkan"
        r_put = client.put(f"/api/mail/drafts/{d1['id']}", json={"body_text": edited_body})
        assert r_put.status_code == 200
        assert r_put.json()["initial_body_text"] == d1["body_text"]

        r_s1 = client.post(f"/api/mail/drafts/{d1['id']}/approve", json={"body_text": edited_body})
        assert r_s1.status_code == 200
        sent_d1 = r_s1.json()
        fb = sent_d1.get("learned_feedback")
        assert fb is not None
        assert "KDV hariç" in fb["learned_rule"]
        assert fb["example_label"] == "KDV Hariç Teklif Yanıtı"
        assert len(fake_conn.sent_calls) == 2

        prof = client.get(f"/api/mail/accounts/{acc['id']}/style-profile").json()
        assert any("KDV hariç" in r["rule"] and r["source"] == "draft_edit" for r in prof["learned_rules"])
        assert any("1.450 TL" in ex["text"] and ex["source"] == "draft_edit" for ex in prof["pinned_example_items"])
        fb_items = client.get(f"/api/mail/accounts/{acc['id']}/style-profile/feedback").json()
        assert len(fb_items) == 1
        assert fb_items[0]["draft_id"] == d1["id"]

        # 3) Sonraki taslak üretiminde öğrenilen kural ve altın örnek prompta otomatik enjekte edilmeli
        captured_prompts.clear()
        r_d2 = client.post(f"/api/mail/messages/{msg_next['id']}/draft")
        assert r_d2.status_code == 200
        prompt_text = next(p for p in captured_prompts if "Jet Grout Fiyat Talebi" in p)
        assert "öğrenilen kurallar (UYGULA)" in prompt_text
        assert "KDV hariç belirt" in prompt_text
        assert "[Altın Örnek 1" in prompt_text
        assert "1.450 TL + KDV hariçtir" in prompt_text
    finally:
        vm.close()


def test_style_examples_and_rules_item_crud_and_permissions(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "style_crud.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)
    try:
        admin_user = next(u for u in vm.auth_service.list_users() if u["email"] == "admin@istanbulzemin.com")
        vm.auth_service.create_user("standart@istanbulzemin.com", "Standart Üye", "12345678")
        admin_id = str(admin_user["id"])

        svc = vm.mail_vm.service
        shared_acc = svc.save_account(
            admin_id,
            {
                "provider_type": "imap_smtp",
                "email_address": "teklif@istanbulzemin.com",
                "display_name": "İstanbulzemin Teklif",
                "password": "secret-pass",
                "imap_host": "imap.example.com",
                "smtp_host": "smtp.example.com",
                "is_shared": True,
            },
        )
        app = create_app(vm, enforce_auth=True)
        c_admin = TestClient(app)
        assert c_admin.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        c_std = TestClient(app)
        assert c_std.post("/api/auth/login", json={"email": "standart@istanbulzemin.com", "password": "12345678"}).status_code == 200

        # Standart kullanıcı ortak hesabın örnek/kural/instruct uçlarına yazamaz (403)
        assert c_std.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/examples",
            json={"text": "Yetkisiz örnek"},
        ).status_code == 403
        assert c_std.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/rules",
            json={"rule": "Yetkisiz kural"},
        ).status_code == 403
        assert c_std.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/instruct",
            json={"instruction": "Tüm kuralları sil"},
        ).status_code == 403

        # Admin tekil altın örnek CRUD
        r_add_ex = c_admin.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/examples",
            json={"label": "Standart Teklif", "text": "Sayın Yetkili,\nTeklifimiz ektedir."},
        )
        assert r_add_ex.status_code == 200
        ex_items = r_add_ex.json()["pinned_example_items"]
        assert len(ex_items) == 1
        eid = ex_items[0]["id"]
        assert ex_items[0]["label"] == "Standart Teklif"

        # Toplu PUT eşleşen metnin ID ve etiketini korumalı
        r_bulk = c_admin.put(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile",
            json={"pinned_examples": "Sayın Yetkili,\nTeklifimiz ektedir."},
        )
        assert r_bulk.status_code == 200
        assert r_bulk.json()["pinned_example_items"][0]["id"] == eid
        assert r_bulk.json()["pinned_example_items"][0]["label"] == "Standart Teklif"

        # Örneği güncelle ve sil
        r_upd_ex = c_admin.put(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/examples/{eid}",
            json={"label": "Güncel Teklif", "text": "Sayın Yetkili,\nGüncel birim fiyat teklifimiz ektedir."},
        )
        assert r_upd_ex.status_code == 200
        assert r_upd_ex.json()["pinned_example_items"][0]["label"] == "Güncel Teklif"

        assert c_admin.delete(f"/api/mail/accounts/{shared_acc['id']}/style-profile/examples/{eid}").status_code == 200
        assert c_admin.delete(f"/api/mail/accounts/{shared_acc['id']}/style-profile/examples/{eid}").status_code == 404

        # Admin tekil kural CRUD
        r_add_r = c_admin.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/rules",
            json={"rule": "Teklif geçerlilik süresi 15 gün olsun."},
        )
        assert r_add_r.status_code == 200
        rid = r_add_r.json()["learned_rules"][0]["id"]
        r_upd_r = c_admin.put(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/rules/{rid}",
            json={"rule": "Teklif geçerlilik süresi 10 iş günü olsun."},
        )
        assert r_upd_r.status_code == 200
        assert "10 iş günü" in r_upd_r.json()["learned_rules"][0]["rule"]
        assert c_admin.delete(f"/api/mail/accounts/{shared_acc['id']}/style-profile/rules/{rid}").status_code == 200
        assert c_admin.delete(f"/api/mail/accounts/{shared_acc['id']}/style-profile/rules/{rid}").status_code == 404
    finally:
        vm.close()


def test_style_ai_instruct_and_chat_tool(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "style_ai_instruct.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)
    try:
        admin_user = next(u for u in vm.auth_service.list_users() if u["email"] == "admin@istanbulzemin.com")
        vm.auth_service.create_user("standart@istanbulzemin.com", "Standart Üye", "12345678")
        admin_id = str(admin_user["id"])

        svc = vm.mail_vm.service
        shared_acc = svc.save_account(
            admin_id,
            {
                "provider_type": "imap_smtp",
                "email_address": "info@istanbulzemin.com",
                "display_name": "İstanbulzemin Kurumsal",
                "password": "secret-pass",
                "imap_host": "imap.example.com",
                "smtp_host": "smtp.example.com",
                "is_shared": True,
            },
        )
        app = create_app(vm, enforce_auth=True)
        c_admin = TestClient(app)
        assert c_admin.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        c_std = TestClient(app)
        assert c_std.post("/api/auth/login", json={"email": "standart@istanbulzemin.com", "password": "12345678"}).status_code == 200

        # Çevrimdışı belirlenimci talimatlar: ekle, güncelle, index/tüm sil
        r1 = c_admin.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/instruct",
            json={"instruction": "Yeni kural ekle: Tekliflerde mobilizasyon hariç belirt."},
        )
        assert r1.status_code == 200
        assert any("mobilizasyon" in r["rule"].lower() for r in r1.json()["profile"]["learned_rules"])

        r2 = c_admin.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/instruct",
            json={"instruction": "Yeni örnek ekle: Sayın Yetkili, zemin iyileştirme teklifimiz ektedir."},
        )
        assert r2.status_code == 200
        assert len(r2.json()["profile"]["pinned_example_items"]) == 1

        r3 = c_admin.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/instruct",
            json={"instruction": "Daha resmi ve kısa ve net yaz"},
        )
        assert r3.status_code == 200
        assert r3.json()["profile"]["formality_level"] == "resmi"
        assert r3.json()["profile"]["length_preference"] == "kısa_net"

        r4 = c_admin.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/instruct",
            json={"instruction": "1. örneği sil"},
        )
        assert r4.status_code == 200
        assert r4.json()["profile"]["pinned_example_items"] == []

        r5 = c_admin.post(
            f"/api/mail/accounts/{shared_acc['id']}/style-profile/instruct",
            json={"instruction": "Tüm kuralları sil"},
        )
        assert r5.status_code == 200
        assert r5.json()["profile"]["learned_rules"] == []

        # Çevrimiçi (Gemini JSON planı) + ana sohbet üzerinden manage_mail_style aracı
        from tests.test_general_research_routing_011 import (
            _ScriptedAssistantProvider,
            _stream_assistant_http,
        )

        # 1) Chat üzerinden ekleme (Gemini JSON planı ile)
        def respond_add(prompt: str, call: int) -> str:
            if call == 1:
                assert "manage_mail_style" in prompt
                return json.dumps(
                    {
                        "tool": "manage_mail_style",
                        "args": {
                            "action": "instruct",
                            "account": "info@istanbulzemin.com",
                            "instruction": "Resmi Teklif örneğini ve KDV hariç kuralını ekle",
                        },
                    },
                    ensure_ascii=False,
                )
            assert "Hesap yazım profili güncellendi" in prompt
            return "E-posta yazım karakteri profiliniz güncellendi: KDV hariç kuralı ve Resmi Teklif altın örneği eklendi."

        prov_add = _ScriptedAssistantProvider(respond_add)
        prov_add.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
        prov_add.call_gemini_api = lambda p, **kw: json.dumps(  # type: ignore[method-assign]
            {
                "summary": "Yeni kural ve altın örnek Gemini planıyla eklendi.",
                "profile_updates": {"greeting_style": "Sayın Yetkili"},
                "rules_ops": [{"op": "add", "rule": "Tüm tekliflerde KDV hariç ibaresi zorunludur."}],
                "examples_ops": [{"op": "add", "label": "Resmi Teklif", "text": "Sayın Yetkili,\nTeklifimizi ekte bilgilerinize sunarız."}],
            }
        )
        vm.engine.provider = prov_add

        chat_add = _stream_assistant_http(
            c_admin,
            question="info@istanbulzemin.com hesabına KDV hariç kuralını ve resmi teklif örneğini ekle",
            allow_web_search=False,
        )
        assert chat_add["status"] == "completed"
        prof_after_add = c_admin.get(f"/api/mail/accounts/{shared_acc['id']}/style-profile").json()
        assert len(prof_after_add["learned_rules"]) == 1
        assert len(prof_after_add["pinned_example_items"]) == 1

        # 1b) Chat üzerinden mevcut kural ve örnekleri listeleme (inspect)
        def respond_inspect(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps(
                    {
                        "tool": "manage_mail_style",
                        "args": {"action": "inspect", "account": "info@istanbulzemin.com"},
                    },
                    ensure_ascii=False,
                )
            assert "Öğrenilen Kurallar (1)" in prompt
            assert "Altın Örnekler (1)" in prompt
            assert "KDV hariç ibaresi zorunludur" in prompt
            return "Mevcut profilde 1 öğrenilen kural ve 1 altın örnek kayıtlıdır."

        vm.engine.provider = _ScriptedAssistantProvider(respond_inspect)
        chat_insp = _stream_assistant_http(
            c_admin,
            question="info@istanbulzemin.com hesabındaki mail kurallarımı ve örneklerimi göster",
            allow_web_search=False,
        )
        assert chat_insp["status"] == "completed"
        assert "1 altın örnek" in chat_insp["answer_text"]

        # 2) Standart kullanıcı sohbetten ortak hesabı değiştiremez (REDDEDİLDİ)
        def respond_std_denied(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps(
                    {
                        "tool": "manage_mail_style",
                        "args": {
                            "action": "instruct",
                            "account": "info@istanbulzemin.com",
                            "instruction": "1. örneği sil",
                        },
                    },
                    ensure_ascii=False,
                )
            assert "REDDEDİLDİ" in prompt
            return "Ortak hesabın yazım profilini yalnızca yönetici düzenleyebilir."

        vm.engine.provider = _ScriptedAssistantProvider(respond_std_denied)
        chat_std = _stream_assistant_http(
            c_std,
            question="info@istanbulzemin.com hesabındaki 1. örneği sil",
            allow_web_search=False,
        )
        assert chat_std["status"] == "completed"
        prof_still_there = c_admin.get(f"/api/mail/accounts/{shared_acc['id']}/style-profile").json()
        assert len(prof_still_there["pinned_example_items"]) == 1

        # 3) Admin sohbetten 1. örneği silebilir (çevrimdışı belirlenimci veya Gemini planıyla)
        def respond_admin_delete(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps(
                    {
                        "tool": "manage_mail_style",
                        "args": {
                            "action": "instruct",
                            "account": "info@istanbulzemin.com",
                            "instruction": "1. örneği sil",
                        },
                    },
                    ensure_ascii=False,
                )
            assert "Hesap yazım profili güncellendi" in prompt
            return "1. altın örnek başarıyla silindi."

        prov_del = _ScriptedAssistantProvider(respond_admin_delete)
        prov_del.cloud_readiness = lambda: {"ready": False, "backend": "offline"}  # type: ignore[method-assign]
        vm.engine.provider = prov_del
        chat_del = _stream_assistant_http(
            c_admin,
            question="info@istanbulzemin.com hesabındaki 1. örneği sil",
            allow_web_search=False,
        )
        assert chat_del["status"] == "completed"
        assert "silindi" in chat_del["answer_text"].lower()
        prof_after_del = c_admin.get(f"/api/mail/accounts/{shared_acc['id']}/style-profile").json()
        assert prof_after_del["pinned_example_items"] == []
    finally:
        vm.close()


