"""İstanbulzemin AI — Genel Sohbette E-posta Asistanı Sorgulama ve Erişim Denetimi Testleri."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi.testclient import TestClient

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.mail_assistant_service import MailAssistantService
from services.mail_connector import parse_raw_email
from tests.test_general_research_routing_011 import (
    _ScriptedAssistantProvider,
    _stream_assistant_http,
    _stream_assistant_raw_events,
)
from tests.test_mail_assistant import _FakeMailConnector, _install_fast_deterministic_embeddings, _make_raw_mime
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _make_mime_with_date(
    *,
    sender: str,
    to: str,
    subject: str,
    body_text: str,
    date_header: str,
    message_id: str,
) -> bytes:
    raw = _make_raw_mime(
        sender=sender,
        to=to,
        subject=subject,
        body_text=body_text,
        message_id=message_id,
    )
    from email import message_from_bytes, policy

    msg = message_from_bytes(raw, policy=policy.default)
    del msg["Date"]
    msg["Date"] = date_header
    return msg.as_bytes()


def _seed_contract_doc(vm: MainViewModel, archive_dir: Path) -> int:
    doc_path = archive_dir / "hizmet_sozlesmesi.txt"
    text = (
        "Madde 14 - E-posta Bildirimleri: Taraflar arası resmi proje ve ihale bildirimleri "
        "sozlesmede belirtilen kurumsal e-posta adresine yapilir ve gonderimi izleyen 24 saat icinde "
        "teblig edilmis sayilir."
    )
    doc_path.write_text(text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(doc_path),
        name="hizmet_sozlesmesi.txt",
        extension=".txt",
        category=FileCategory.TEXT,
        size_bytes=len(text.encode("utf-8")),
        modified_at="2026-12-01T10:00:00Z",
        sha256="sha-mail-chat-contract-001",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
    )
    chunk = ExtractedChunk(chunk_index=0, text=text, char_start=0, char_end=len(text))
    return int(vm.engine.catalog.upsert_document(rec, chunks=[chunk], cells=[]))


def _seed_mailbox_messages(
    vm: MainViewModel,
    *,
    owner_user_id: str,
    account_email: str,
    messages: list[dict[str, Any]],
    is_shared: bool = False,
) -> dict[str, Any]:
    connector = _FakeMailConnector({account_email.lower(): messages})
    svc = MailAssistantService(vm.engine, connector=connector)
    acc = svc.save_account(
        owner_user_id,
        {
            "provider_type": "gmail_app",
            "email_address": account_email,
            "display_name": "Test Hesabı",
            "password": "super-secret-app-password-999",
            "automation_mode": "draft_approval",
            "is_shared": bool(is_shared),
        },
        allow_upsert_by_email=True,
    )
    if messages:
        svc.sync_account_history(acc["id"], owner_user_id, process_new=False)
    return acc


def _build_auth_client_with_session(app, email: str, password: str) -> TestClient:
    client = TestClient(app)
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return client


def _build_env(
    tmp_path: Path,
    *,
    allow_cloud_for_internal: bool = True,
    allow_cloud_for_confidential: bool = False,
    enforce_auth: bool = False,
):
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=tmp_path / "mail_chat.db",
        qdrant_path=tmp_path / "qdrant",
        allow_cloud_for_internal=allow_cloud_for_internal,
        allow_cloud_for_confidential=allow_cloud_for_confidential,
    )
    _install_fast_deterministic_embeddings(vm)
    app = create_app(vm, enforce_auth=enforce_auth)
    return vm, app, archive_dir


def test_general_chat_inbox_recency_and_top_n_list_exclude_sent_and_archive_fallback(tmp_path: Path) -> None:
    vm, app, archive_dir = _build_env(tmp_path, enforce_auth=False)
    try:
        _seed_contract_doc(vm, archive_dir)
        account_email = "halit@istanbulzemin.com"
        parsed_msgs = [
            parse_raw_email(
                _make_mime_with_date(
                    sender="Eski Gönderen <eski@ornek.com>",
                    to=account_email,
                    subject="Eski Zemin Toplantı Notu",
                    body_text="Geçen haftaki toplantı notları ektedir.",
                    date_header="Mon, 07 Dec 2026 09:00:00 +0300",
                    message_id="<old-1@ornek.com>",
                ),
                external_uid="u1",
                folder_role="inbox",
                folder_name="INBOX",
                account_email=account_email,
            ),
            parse_raw_email(
                _make_mime_with_date(
                    sender="Orta Gönderen <orta@ornek.com>",
                    to=account_email,
                    subject="Orta Tarihli Sondaj Talebi",
                    body_text="Sondaj metrajı kontrolü gerekiyor.",
                    date_header="Tue, 08 Dec 2026 11:30:00 +0300",
                    message_id="<mid-2@ornek.com>",
                ),
                external_uid="u2",
                folder_role="inbox",
                folder_name="INBOX",
                account_email=account_email,
            ),
            parse_raw_email(
                _make_mime_with_date(
                    sender="Yeni Gönderen <yeni@ornek.com>",
                    to=account_email,
                    subject="Acil Revize Kazık Projesi",
                    body_text="Güncel kazık projesi onay için gönderildi.",
                    date_header="Wed, 09 Dec 2026 10:15:00 +0300",
                    message_id="<new-3@ornek.com>",
                ),
                external_uid="u3",
                folder_role="inbox",
                folder_name="INBOX",
                account_email=account_email,
            ),
            parse_raw_email(
                _make_mime_with_date(
                    sender="Halit <halit@istanbulzemin.com>",
                    to="musteri@ornek.com",
                    subject="Gönderilen En Yeni Yanıt",
                    body_text="Bu benim gönderdiğim en yeni mail.",
                    date_header="Wed, 09 Dec 2026 14:45:00 +0300",
                    message_id="<sent-4@istanbulzemin.com>",
                ),
                external_uid="u4",
                folder_role="sent",
                folder_name="Sent",
                account_email=account_email,
            ),
        ]
        _seed_mailbox_messages(vm, owner_user_id="__legacy__", account_email=account_email, messages=parsed_msgs)

        prompts_seen: list[str] = []

        def respond(prompt: str, call: int) -> str:
            prompts_seen.append(prompt)
            if "Son gelen e-postayı söyle" in prompt:
                if "[ARAÇ SONUCU (list_inbox_emails)]" not in prompt:
                    assert "list_inbox_emails" in prompt
                    assert "search_emails" in prompt
                    assert "send_reply" not in prompt and "delete_email" not in prompt
                    return json.dumps(
                        {
                            "status_note": "Gelen kutusundaki en yeni e-postayı kontrol ediyorum…",
                            "tool": "list_inbox_emails",
                            "args": {"limit": 1},
                        },
                        ensure_ascii=False,
                    )
                assert "Acil Revize Kazık Projesi" in prompt
                assert "Gönderilen En Yeni Yanıt" not in prompt
                assert "super-secret-app-password-999" not in prompt
                return (
                    "Senkronize gelen kutusu kayıtları arasında ileti tarihine (`sent_at`) göre en yeni e-posta:\n\n"
                    "- **Gönderen:** Yeni Gönderen <yeni@ornek.com>\n"
                    "- **Konu:** Acil Revize Kazık Projesi\n"
                    "- **Tarih:** 09.12.2026 10:15"
                )
            if "En yeni 3 maili göster" in prompt:
                if "[ARAÇ SONUCU (list_inbox_emails)]" not in prompt:
                    return json.dumps(
                        {
                            "status_note": "Gelen kutusundaki en yeni 3 e-postayı listeliyorum…",
                            "tool": "list_inbox_emails",
                            "args": {"limit": 3},
                        },
                        ensure_ascii=False,
                    )
                assert "Gönderilen En Yeni Yanıt" not in prompt
                return (
                    "Gelen kutusundaki senkronize kayıtlar arasında en yeni 3 e-posta:\n\n"
                    "1. **Yeni Gönderen <yeni@ornek.com>** — Acil Revize Kazık Projesi (09.12.2026 10:15)\n"
                    "2. **Orta Gönderen <orta@ornek.com>** — Orta Tarihli Sondaj Talebi (08.12.2026 11:30)\n"
                    "3. **Eski Gönderen <eski@ornek.com>** — Eski Zemin Toplantı Notu (07.12.2026 09:00)"
                )
            raise AssertionError(f"Beklenmeyen prompt: {prompt[:200]}")

        vm.engine.provider = _ScriptedAssistantProvider(respond)
        client = TestClient(app)

        payload_latest = _stream_assistant_http(client, question="Son gelen e-postayı söyle")
        assert payload_latest["status"] == "completed"
        assert "Acil Revize Kazık Projesi" in payload_latest["answer_text"]
        assert "Yeni Gönderen" in payload_latest["answer_text"]
        assert "sent_at" in payload_latest["answer_text"]
        assert payload_latest["coverage"]["knowledge_type"] == "email"
        assert payload_latest["coverage"]["email_sources_count"] == 1
        assert payload_latest["coverage"]["archive_sources_count"] == 0
        assert all(c["source_type"] == "email" for c in payload_latest["citations"])
        assert "search_archive" not in payload_latest["coverage"]["execution_plan"]["executed_tools"]

        payload_top3 = _stream_assistant_http(client, question="En yeni 3 maili göster")
        assert payload_top3["status"] == "completed"
        assert payload_top3["coverage"]["email_sources_count"] == 3
        assert payload_top3["coverage"]["archive_sources_count"] == 0
        titles = [c["file_name"] for c in payload_top3["citations"]]
        assert any("Acil Revize Kazık Projesi" in t for t in titles)
        assert any("Orta Tarihli Sondaj Talebi" in t for t in titles)
        assert any("Eski Zemin Toplantı Notu" in t for t in titles)
        assert not any("Gönderilen En Yeni Yanıt" in t for t in titles)
    finally:
        vm.close()


def test_general_chat_filtered_mail_search_matches_sender_date_and_query(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "halit@istanbulzemin.com"
        now_utc = datetime.now(timezone.utc)
        last_month_dt = now_utc - timedelta(days=20)
        old_dt = now_utc - timedelta(days=120)
        date_fmt = "%a, %d %b %Y %H:%M:%S +0000"
        d_from = (last_month_dt - timedelta(days=5)).strftime("%Y-%m-%d")
        d_to = (last_month_dt + timedelta(days=5)).strftime("%Y-%m-%d")

        parsed_msgs = [
            parse_raw_email(
                _make_mime_with_date(
                    sender="X İnşaat Teklif Birimi <satis@xinsaat.com>",
                    to=account_email,
                    subject="Kasım Ayı Geoteknik Teklif Talebi",
                    body_text="Merhaba, Beykoz sahası fore kazık işleri için fiyat teklifimizi ekte iletiyoruz.",
                    date_header=last_month_dt.strftime(date_fmt),
                    message_id="<x-teklif-recent@xinsaat.com>",
                ),
                external_uid="s1",
                folder_role="inbox",
                folder_name="INBOX",
                account_email=account_email,
            ),
            parse_raw_email(
                _make_mime_with_date(
                    sender="X İnşaat <satis@xinsaat.com>",
                    to=account_email,
                    subject="Çok Eski Teklif Taslağı",
                    body_text="Dört ay önceki teklif yazışması.",
                    date_header=old_dt.strftime(date_fmt),
                    message_id="<x-teklif-old@xinsaat.com>",
                ),
                external_uid="s2",
                folder_role="inbox",
                folder_name="INBOX",
                account_email=account_email,
            ),
            parse_raw_email(
                _make_mime_with_date(
                    sender="Y Mühendislik <info@ymuhendislik.com>",
                    to=account_email,
                    subject="Teklif Dosyası",
                    body_text="Başka firmadan gelen teklif mesajı.",
                    date_header=last_month_dt.strftime(date_fmt),
                    message_id="<y-teklif@ymuhendislik.com>",
                ),
                external_uid="s3",
                folder_role="inbox",
                folder_name="INBOX",
                account_email=account_email,
            ),
        ]
        _seed_mailbox_messages(vm, owner_user_id="__legacy__", account_email=account_email, messages=parsed_msgs)

        def respond(prompt: str, call: int) -> str:
            if "[ARAÇ SONUCU (search_emails)]" not in prompt:
                return json.dumps(
                    {
                        "status_note": "Geçen ay X firmasından gelen teklif e-postasını arıyorum…",
                        "tool": "search_emails",
                        "args": {
                            "query": "teklif",
                            "sender": "X İnşaat",
                            "date_from": d_from,
                            "date_to": d_to,
                        },
                    },
                    ensure_ascii=False,
                )
            assert "Kasım Ayı Geoteknik Teklif Talebi" in prompt
            assert "Çok Eski Teklif Taslağı" not in prompt
            assert "Y Mühendislik" not in prompt
            assert "Özet:" in prompt
            return (
                "Aradığınız kriterlere uyan e-posta bulundu:\n\n"
                "- **Gönderen:** X İnşaat Teklif Birimi <satis@xinsaat.com>\n"
                "- **Konu:** Kasım Ayı Geoteknik Teklif Talebi\n"
                f"- **Tarih:** {last_month_dt.astimezone().strftime('%d.%m.%Y')}\n"
                "- **Eşleşme Özeti:** Beykoz sahası fore kazık işleri için fiyat teklifimizi ekte iletiyoruz."
            )

        vm.engine.provider = _ScriptedAssistantProvider(respond)
        client = TestClient(app)

        payload = _stream_assistant_http(client, question="Geçen ay X firmasından gelen teklif mailini bul")
        assert payload["status"] == "completed"
        assert "Kasım Ayı Geoteknik Teklif Talebi" in payload["answer_text"]
        assert "X İnşaat Teklif Birimi" in payload["answer_text"]
        assert payload["coverage"]["knowledge_type"] == "email"
        assert payload["coverage"]["email_sources_count"] == 1
        assert payload["coverage"]["archive_sources_count"] == 0
    finally:
        vm.close()


def test_archive_contract_email_clause_question_routes_to_archive_not_mail(tmp_path: Path) -> None:
    vm, app, archive_dir = _build_env(tmp_path, enforce_auth=False)
    try:
        _seed_contract_doc(vm, archive_dir)
        account_email = "halit@istanbulzemin.com"
        parsed_msgs = [
            parse_raw_email(
                _make_mime_with_date(
                    sender="Ahmet <ahmet@ornek.com>",
                    to=account_email,
                    subject="Genel E-posta",
                    body_text="Gelen kutusu mesajı.",
                    date_header="Wed, 09 Dec 2026 09:00:00 +0300",
                    message_id="<inbox-only@ornek.com>",
                ),
                external_uid="c1",
                folder_role="inbox",
                folder_name="INBOX",
                account_email=account_email,
            )
        ]
        _seed_mailbox_messages(vm, owner_user_id="__legacy__", account_email=account_email, messages=parsed_msgs)

        def respond(prompt: str, call: int) -> str:
            if "[ARAÇ SONUCU (search_archive)]" not in prompt:
                return json.dumps(
                    {
                        "status_note": "Sözleşme belgelerinde e-posta bildirimi maddesini arıyorum…",
                        "tool": "search_archive",
                        "args": {"query": "e-posta bildirimi sözleşme madde"},
                    },
                    ensure_ascii=False,
                )
            assert "Madde 14" in prompt
            return (
                "`hizmet_sozlesmesi.txt` belgesindeki **Madde 14 - E-posta Bildirimleri** hükmüne göre "
                "taraflar arası resmi proje ve ihale bildirimleri sözleşmede belirtilen kurumsal e-posta adresine "
                "yapılır ve gönderimi izleyen 24 saat içinde tebliğ edilmiş sayılır."
            )

        vm.engine.provider = _ScriptedAssistantProvider(respond)
        client = TestClient(app)

        payload = _stream_assistant_http(client, question="Sözleşmede e-posta bildirimiyle ilgili madde nedir?")
        assert payload["status"] == "completed"
        assert "Madde 14" in payload["answer_text"]
        assert payload["coverage"]["knowledge_type"] == "archive"
        assert payload["coverage"]["archive_sources_count"] >= 1
        assert payload["coverage"]["email_sources_count"] == 0
        assert "search_archive" in payload["coverage"]["execution_plan"]["executed_tools"]
        assert "list_inbox_emails" not in payload["coverage"]["execution_plan"]["executed_tools"]
        assert "search_emails" not in payload["coverage"]["execution_plan"]["executed_tools"]
    finally:
        vm.close()


def test_empty_unconnected_and_unsynced_states_never_fallback_to_archive(tmp_path: Path) -> None:
    vm, app, archive_dir = _build_env(tmp_path, enforce_auth=False)
    try:
        _seed_contract_doc(vm, archive_dir)
        tools_attempted: list[str] = []

        def respond_no_account(prompt: str, call: int) -> str:
            if "[ARAÇ SONUCU (list_inbox_emails)]" not in prompt:
                tools_attempted.append("list_inbox_emails")
                return json.dumps({"tool": "list_inbox_emails", "args": {"limit": 3}}, ensure_ascii=False)
            assert "Durum: no_account" in prompt
            assert "Belge arşivinde fallback araması yapmayın" in prompt
            return "Bağlı bir e-posta hesabınız bulunmuyor. Lütfen E-posta Asistanı ekranından hesap bağlayın."

        vm.engine.provider = _ScriptedAssistantProvider(respond_no_account)
        client = TestClient(app)
        p_no_acc = _stream_assistant_http(client, question="Son gelen e-postayı söyle")
        assert "Bağlı bir e-posta hesabınız bulunmuyor" in p_no_acc["answer_text"]
        assert "search_archive" not in p_no_acc["coverage"]["execution_plan"]["executed_tools"]
        assert p_no_acc["coverage"]["archive_sources_count"] == 0

        # Hesap bağlı ama henüz senkronize edilmemiş (not_synced)
        _seed_mailbox_messages(vm, owner_user_id="__legacy__", account_email="yeni@istanbulzemin.com", messages=[])

        def respond_not_synced(prompt: str, call: int) -> str:
            if "[ARAÇ SONUCU (list_inbox_emails)]" not in prompt:
                return json.dumps({"tool": "list_inbox_emails", "args": {"limit": 3}}, ensure_ascii=False)
            assert "Durum: not_synced" in prompt
            return "Bağlı e-posta hesabınız henüz senkronize edilmemiş."

        vm.engine.provider = _ScriptedAssistantProvider(respond_not_synced)
        p_not_synced = _stream_assistant_http(client, question="En yeni 3 maili göster")
        assert "senkronize edilmemiş" in p_not_synced["answer_text"]
        assert "search_archive" not in p_not_synced["coverage"]["execution_plan"]["executed_tools"]
        assert p_not_synced["coverage"]["archive_sources_count"] == 0

        # Hesap senkronize ama sorguya uygun kayıt yok (empty)
        synced_msg = [
            parse_raw_email(
                _make_mime_with_date(
                    sender="A Firması <a@afirmasi.com>",
                    to="yeni@istanbulzemin.com",
                    subject="Genel Bilgilendirme",
                    body_text="Toplantı daveti.",
                    date_header="Wed, 09 Dec 2026 09:00:00 +0300",
                    message_id="<a-only@afirmasi.com>",
                ),
                external_uid="e1",
                folder_role="inbox",
                folder_name="INBOX",
                account_email="yeni@istanbulzemin.com",
            )
        ]
        _seed_mailbox_messages(vm, owner_user_id="__legacy__", account_email="yeni@istanbulzemin.com", messages=synced_msg)

        def respond_empty(prompt: str, call: int) -> str:
            if "[ARAÇ SONUCU (search_emails)]" not in prompt:
                return json.dumps(
                    {"tool": "search_emails", "args": {"query": "teklif", "sender": "Z Firması"}},
                    ensure_ascii=False,
                )
            assert "Durum: empty" in prompt
            return "Z Firması göndericisinden gelen eşleşen bir e-posta bulunamadı."

        vm.engine.provider = _ScriptedAssistantProvider(respond_empty)
        p_empty = _stream_assistant_http(client, question="Z Firmasından gelen teklif mailini bul")
        assert "bulunamadı" in p_empty["answer_text"]
        assert "search_archive" not in p_empty["coverage"]["execution_plan"]["executed_tools"]
        assert p_empty["coverage"]["archive_sources_count"] == 0
    finally:
        vm.close()


def test_security_owner_isolation_anonymous_denial_and_cloud_policy(tmp_path: Path) -> None:
    vm, app, archive_dir = _build_env(
        tmp_path,
        allow_cloud_for_internal=False,
        allow_cloud_for_confidential=False,
        enforce_auth=True,
    )
    try:
        _seed_contract_doc(vm, archive_dir)
        user_a = vm.auth_service.create_user(
            email="a@istanbulzemin.com",
            full_name="Kullanıcı A",
            password="PasswordA123!",
        )
        user_b = vm.auth_service.create_user(
            email="b@istanbulzemin.com",
            full_name="Kullanıcı B",
            password="PasswordB123!",
        )
        acc_a = _seed_mailbox_messages(
            vm,
            owner_user_id=str(user_a["id"]),
            account_email="a@istanbulzemin.com",
            messages=[
                parse_raw_email(
                    _make_mime_with_date(
                        sender="Müşteri A <musteri@afirm.com>",
                        to="a@istanbulzemin.com",
                        subject="A Kullanıcısı Teklifi",
                        body_text="A kullanıcısına özel e-posta özeti.",
                        date_header="Wed, 09 Dec 2026 10:00:00 +0300",
                        message_id="<a-1@afirm.com>",
                    ),
                    external_uid="a1",
                    folder_role="inbox",
                    folder_name="INBOX",
                    account_email="a@istanbulzemin.com",
                )
            ],
        )
        acc_b = _seed_mailbox_messages(
            vm,
            owner_user_id=str(user_b["id"]),
            account_email="b@istanbulzemin.com",
            messages=[
                parse_raw_email(
                    _make_mime_with_date(
                        sender="Gizli Kurum <kurum@bfirm.com>",
                        to="b@istanbulzemin.com",
                        subject="B Kullanıcısının Gizli Maaş Bordrosu",
                        body_text="GIZLI_B_MAIL_ICERIGI_999: T.C. Kimlik ve gizli maaş verisi.",
                        date_header="Wed, 09 Dec 2026 12:00:00 +0300",
                        message_id="<b-1@bfirm.com>",
                    ),
                    external_uid="b1",
                    folder_role="inbox",
                    folder_name="INBOX",
                    account_email="b@istanbulzemin.com",
                )
            ],
        )

        # 1) Anonim oturum: e-posta araçları promptta açık olmamalı, zorla çağrılsa bile REDDEDİLMELİ ve arşive geçmemeli
        anon_client = TestClient(app)

        def respond_anon_spoof(prompt: str, call: int) -> str:
            if call == 1:
                assert "list_inbox_emails" not in prompt
                assert "E-posta Asistanı erişimi bu oturumda kapalıdır veya kullanıcı anonimdir" in prompt
                return json.dumps(
                    {"tool": "list_inbox_emails", "args": {"limit": 5, "owner_user_id": str(user_b["id"])}},
                    ensure_ascii=False,
                )
            assert "REDDEDİLDİ" in prompt
            assert "GIZLI_B_MAIL_ICERIGI_999" not in prompt
            return "Anonim oturumda e-posta kutusuna erişilemiyor; lütfen giriş yapın."

        vm.engine.provider = _ScriptedAssistantProvider(respond_anon_spoof)
        anon_events = _stream_assistant_raw_events(anon_client, question="Son gelen e-postayı söyle")
        anon_done = next(e["payload"] for e in anon_events if e["type"] == "done")
        assert "giriş yapın" in anon_done["answer_text"]
        assert "GIZLI_B_MAIL_ICERIGI_999" not in anon_done["answer_text"]
        assert anon_done["coverage"]["email_sources_count"] == 0
        assert anon_done["coverage"]["archive_sources_count"] == 0

        # 2) Yetkili Kullanıcı A: model spoof edilmiş owner_user_id=B gönderse bile yalnız A'nın postalarını görür;
        #    B'nin account_id'sini verirse reddedilir.
        client_a = _build_auth_client_with_session(app, "a@istanbulzemin.com", "PasswordA123!")

        def respond_user_a_spoof(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps(
                    {
                        "tool": "list_inbox_emails",
                        "args": {"limit": 5, "owner_user_id": str(user_b["id"])},
                    },
                    ensure_ascii=False,
                )
            assert "A Kullanıcısı Teklifi" in prompt
            assert "GIZLI_B_MAIL_ICERIGI_999" not in prompt
            assert "B Kullanıcısının Gizli Maaş Bordrosu" not in prompt
            return "Gelen kutunuzdaki en yeni ileti: **A Kullanıcısı Teklifi** (Müşteri A <musteri@afirm.com>)."

        vm.engine.provider = _ScriptedAssistantProvider(respond_user_a_spoof)
        p_a = _stream_assistant_http(client_a, question="Son gelen e-postayı söyle")
        assert "A Kullanıcısı Teklifi" in p_a["answer_text"]
        assert "GIZLI_B_MAIL_ICERIGI_999" not in p_a["answer_text"]

        def respond_cross_account(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps(
                    {"tool": "search_emails", "args": {"query": "bordro", "account_id": acc_b["id"]}},
                    ensure_ascii=False,
                )
            assert "REDDEDİLDİ" in prompt
            assert "GIZLI_B_MAIL_ICERIGI_999" not in prompt
            return "Seçilen e-posta hesabına erişim yetkiniz bulunmuyor."

        vm.engine.provider = _ScriptedAssistantProvider(respond_cross_account)
        p_cross = _stream_assistant_http(client_a, question="Diğer hesaptaki mailleri ara")
        assert "yetkiniz bulunmuyor" in p_cross["answer_text"]
        assert p_cross["coverage"]["email_sources_count"] == 0
        assert "search_archive" not in p_cross["coverage"]["execution_plan"]["executed_tools"]

        # 3) Bulut güvenlik politikası: allow_cloud_for_internal=False iken prefer_cloud=True buluta göndermez (yerelde kalır);
        #    cloud_model açıkça istenirse ValueError döner; _run_tool ise local_table_access=False ile reddeder.
        def respond_local_fallback_when_cloud_disallowed(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "list_inbox_emails", "args": {"limit": 3}}, ensure_ascii=False)
            return "Yerel model üzerinden: **A Kullanıcısı Teklifi**."

        vm.engine.provider = _ScriptedAssistantProvider(respond_local_fallback_when_cloud_disallowed)
        p_cloud_stay_local = vm.query_vm.assistant_service.run(
            question="Son gelen e-postayı söyle",
            prefer_cloud=True,
            mail_owner_user_id=str(user_a["id"]),
            owner_user_id=str(user_a["id"]),
            enforce_scope=True,
        )
        assert p_cloud_stay_local["provider_used"] == "local_qwen3"

        try:
            vm.query_vm.assistant_service.run(
                question="Son gelen e-postayı söyle",
                prefer_cloud=True,
                cloud_model="gemini",
                mail_owner_user_id=str(user_a["id"]),
                owner_user_id=str(user_a["id"]),
                enforce_scope=True,
            )
            raise AssertionError("allow_cloud_for_internal=False iken cloud_model='gemini' engellenmeliydi.")
        except ValueError as exc:
            assert "bulut aktarımına izin verilmiyor" in str(exc)

        cloud_tool_meta: dict[str, Any] = {}
        cloud_block_txt, cloud_block_srcs, _ = vm.query_vm.assistant_service._run_tool(
            tool_name="list_inbox_emails",
            args={"limit": 3},
            allow_web_search=False,
            allow_archive_search=False,
            sources=[],
            seen_source_keys=set(),
            executed_scripts=[],
            created_pdfs=[],
            local_table_access=False,
            allow_mail_search=True,
            mail_owner_user_id=str(user_a["id"]),
            tool_meta_out=cloud_tool_meta,
        )
        assert "REDDEDİLDİ" in cloud_block_txt
        assert "allow_cloud_for_internal=False" in cloud_block_txt
        assert cloud_block_srcs == []
        assert cloud_tool_meta.get("rejected_tool_calls")

        # 4) allow_cloud_for_internal=True ama allow_cloud_for_confidential=False iken gizli (confidential) ileti maskelenir
        vm.engine.security_policy.allow_cloud_for_internal = True
        vm.engine.security_policy.allow_cloud_for_confidential = False

        def respond_cloud_conf_mask(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "list_inbox_emails", "args": {"limit": 5}}, ensure_ascii=False)
            assert "[Gizli konu — bulut politikası gereği maskelendi]" in prompt
            assert "GIZLI_B_MAIL_ICERIGI_999" not in prompt
            return "Gizli içerikli e-postanız güvenlik politikası gereği bulut modelinde maskelendi; yerel model kullanın."

        vm.engine.provider = _ScriptedAssistantProvider(respond_cloud_conf_mask)
        p_conf_mask = vm.query_vm.assistant_service.run(
            question="Son gelen e-postayı söyle",
            prefer_cloud=True,
            mail_owner_user_id=str(user_b["id"]),
            owner_user_id=str(user_b["id"]),
            enforce_scope=True,
        )
        assert "maskelendi" in p_conf_mask["answer_text"]
        assert "GIZLI_B_MAIL_ICERIGI_999" not in p_conf_mask["answer_text"]
        assert p_conf_mask["coverage"]["email_sources_count"] == 0
        assert acc_a["id"] != acc_b["id"]
    finally:
        vm.close()


def test_ask_endpoint_and_data_minimization_plus_clock_then_search(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path, enforce_auth=True)
    try:
        user_a = vm.auth_service.create_user(
            email="askuser@istanbulzemin.com",
            full_name="Ask Kullanıcısı",
            password="PasswordAsk123!",
        )
        now_utc = datetime.now(timezone.utc)
        last_month_dt = now_utc - timedelta(days=25)
        date_fmt = "%a, %d %b %Y %H:%M:%S +0000"
        _seed_mailbox_messages(
            vm,
            owner_user_id=str(user_a["id"]),
            account_email="askuser@istanbulzemin.com",
            messages=[
                parse_raw_email(
                    _make_mime_with_date(
                        sender="X İnşaat <teklif@xinsaat.com>",
                        to="askuser@istanbulzemin.com",
                        subject="Zemin Etüdü Teklif Revizyonu",
                        body_text="Geçen ayki teklif dosyamızın güncel özeti ektedir.",
                        date_header=last_month_dt.strftime(date_fmt),
                        message_id="<ask-x-1@xinsaat.com>",
                    ),
                    external_uid="ask1",
                    folder_role="inbox",
                    folder_name="INBOX",
                    account_email="askuser@istanbulzemin.com",
                )
            ],
        )

        # 1) /api/assistant/ask — Anonim kullanıcı engellenir
        anon_client = TestClient(app)

        def respond_ask_anon(prompt: str, call: int) -> str:
            assert "list_inbox_emails" not in prompt
            return "E-postalara erişmek için oturum açmanız gerekir."

        vm.engine.provider = _ScriptedAssistantProvider(respond_ask_anon)
        r_anon = anon_client.post(
            "/api/assistant/ask",
            json={"question": "Son gelen e-postayı söyle", "allow_mail_search": True},
        )
        assert r_anon.status_code == 200, r_anon.text
        assert "oturum açmanız" in r_anon.json()["answer_text"]

        # 2) /api/assistant/ask — Yetkili kullanıcıda get_current_time -> search_emails ve veri minimizasyonu
        auth_client = _build_auth_client_with_session(app, "askuser@istanbulzemin.com", "PasswordAsk123!")
        d_from = (last_month_dt - timedelta(days=4)).strftime("%Y-%m-%d")
        d_to = (last_month_dt + timedelta(days=4)).strftime("%Y-%m-%d")

        def respond_clock_then_search(prompt: str, call: int) -> str:
            assert "super-secret-app-password-999" not in prompt
            assert "headers_json" not in prompt
            assert "encrypted_credentials" not in prompt
            if call == 1:
                return json.dumps({"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}})
            if call == 2:
                return json.dumps(
                    {
                        "tool": "search_emails",
                        "args": {
                            "query": "teklif",
                            "sender": "X İnşaat",
                            "date_from": d_from,
                            "date_to": d_to,
                        },
                    },
                    ensure_ascii=False,
                )
            assert "Zemin Etüdü Teklif Revizyonu" in prompt
            return (
                "Geçen ay X İnşaat firmasından gelen teklif e-postası:\n\n"
                "- **Gönderen:** X İnşaat <teklif@xinsaat.com>\n"
                "- **Konu:** Zemin Etüdü Teklif Revizyonu\n"
                f"- **Tarih:** {last_month_dt.astimezone().strftime('%d.%m.%Y')}"
            )

        vm.engine.provider = _ScriptedAssistantProvider(respond_clock_then_search)
        r_auth = auth_client.post(
            "/api/assistant/ask",
            json={"question": "Geçen ay X firmasından gelen teklif mailini bul"},
        )
        assert r_auth.status_code == 200, r_auth.text
        data = r_auth.json()
        assert data["status"] == "completed"
        assert data["coverage"]["knowledge_type"] == "email"
        assert data["coverage"]["email_sources_count"] == 1
        assert data["coverage"]["execution_plan"]["executed_tools"] == ["get_current_time", "search_emails"]
        serialized = json.dumps(data, ensure_ascii=False)
        assert "super-secret-app-password-999" not in serialized
        assert "encrypted_credentials" not in serialized
    finally:
        vm.close()


def test_shared_corporate_mailbox_chat_access_while_personal_isolated(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path, enforce_auth=True)
    try:
        user_enes = vm.auth_service.create_user(
            email="enes@istanbulzemin.com",
            full_name="Enes Alkan",
            password="PasswordEnes123!",
        )
        user_yakup = vm.auth_service.create_user(
            email="yakup@istanbulzemin.com",
            full_name="Yakup Alkan",
            password="PasswordYakup123!",
        )
        acc_info = _seed_mailbox_messages(
            vm,
            owner_user_id=str(user_enes["id"]),
            account_email="info@istanbulzemin.com",
            is_shared=True,
            messages=[
                parse_raw_email(
                    _make_mime_with_date(
                        sender="Müşteri Kurumsal <kurum@ornek.com>",
                        to="info@istanbulzemin.com",
                        subject="Info Kurumsal İhale Dosyası",
                        body_text="Ortak info kutusuna gelen ihale teklif sorusu.",
                        date_header="Wed, 09 Dec 2026 11:00:00 +0300",
                        message_id="<chat-shared-info-1@ornek.com>",
                    ),
                    external_uid="c-shared-1",
                    folder_role="inbox",
                    folder_name="INBOX",
                    account_email="info@istanbulzemin.com",
                )
            ],
        )
        acc_enes = _seed_mailbox_messages(
            vm,
            owner_user_id=str(user_enes["id"]),
            account_email="enes@istanbulzemin.com",
            is_shared=False,
            messages=[
                parse_raw_email(
                    _make_mime_with_date(
                        sender="Özel Kişi <ozel@kisi.com>",
                        to="enes@istanbulzemin.com",
                        subject="Enes Gizli Özel E-posta",
                        body_text="ENES_OZEL_GIZLI_METIN_888",
                        date_header="Wed, 09 Dec 2026 12:30:00 +0300",
                        message_id="<chat-priv-enes-1@kisi.com>",
                    ),
                    external_uid="c-priv-1",
                    folder_role="inbox",
                    folder_name="INBOX",
                    account_email="enes@istanbulzemin.com",
                )
            ],
        )

        client_yakup = _build_auth_client_with_session(app, "yakup@istanbulzemin.com", "PasswordYakup123!")

        def respond_yakup_inbox(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "list_inbox_emails", "args": {"limit": 5}}, ensure_ascii=False)
            assert "Info Kurumsal İhale Dosyası" in prompt
            assert "ENES_OZEL_GIZLI_METIN_888" not in prompt
            assert "Enes Gizli Özel E-posta" not in prompt
            return "Ortak kutudaki en yeni ileti: **Info Kurumsal İhale Dosyası**."

        vm.engine.provider = _ScriptedAssistantProvider(respond_yakup_inbox)
        p_inbox = _stream_assistant_http(client_yakup, question="Son gelen e-postayı söyle")
        assert "Info Kurumsal İhale Dosyası" in p_inbox["answer_text"]
        assert "ENES_OZEL_GIZLI_METIN_888" not in p_inbox["answer_text"]

        def respond_yakup_search_shared(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps(
                    {"tool": "search_emails", "args": {"query": "ihale", "account_id": acc_info["id"]}},
                    ensure_ascii=False,
                )
            assert "Info Kurumsal İhale Dosyası" in prompt
            assert "ENES_OZEL_GIZLI_METIN_888" not in prompt
            return "Ortak hesaptan bulunan ileti: **Info Kurumsal İhale Dosyası**."

        vm.engine.provider = _ScriptedAssistantProvider(respond_yakup_search_shared)
        p_search = _stream_assistant_http(client_yakup, question="Info kutusunda ihale mailini bul")
        assert "Info Kurumsal İhale Dosyası" in p_search["answer_text"]

        # Yakup, Enes'in özel account_id'sini verirse reddedilmeli
        def respond_yakup_denied_private(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps(
                    {"tool": "search_emails", "args": {"query": "gizli", "account_id": acc_enes["id"]}},
                    ensure_ascii=False,
                )
            assert "REDDEDİLDİ" in prompt
            assert "ENES_OZEL_GIZLI_METIN_888" not in prompt
            return "Bu özel e-posta hesabına erişim yetkiniz bulunmuyor."

        vm.engine.provider = _ScriptedAssistantProvider(respond_yakup_denied_private)
        p_denied = _stream_assistant_http(client_yakup, question="Enes'in özel hesabını ara")
        assert "yetkiniz bulunmuyor" in p_denied["answer_text"]
        assert p_denied["coverage"]["email_sources_count"] == 0
    finally:
        vm.close()


def test_admin_general_chat_can_query_and_instruct_all_personal_mailboxes(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path, enforce_auth=True)
    try:
        user_enes = vm.auth_service.create_user(
            email="enes@istanbulzemin.com",
            full_name="Enes Alkan",
            password="PasswordEnes123!",
        )
        acc_enes = _seed_mailbox_messages(
            vm,
            owner_user_id=str(user_enes["id"]),
            account_email="enes@istanbulzemin.com",
            is_shared=False,
            messages=[
                parse_raw_email(
                    _make_mime_with_date(
                        sender="Özel Kurum <kurum@ozel.com>",
                        to="enes@istanbulzemin.com",
                        subject="Enes Özel Sondaj Gizli",
                        body_text="ENES_ADMIN_GORUR_456: Özel sondaj bilgisi.",
                        date_header="Wed, 09 Dec 2026 12:30:00 +0300",
                        message_id="<admin-chat-priv-1@ozel.com>",
                    ),
                    external_uid="adm-priv-1",
                    folder_role="inbox",
                    folder_name="INBOX",
                    account_email="enes@istanbulzemin.com",
                )
            ],
        )

        admin_client = _build_auth_client_with_session(app, "admin@istanbulzemin.com", "12345678")

        def respond_admin_mail_inbox(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "list_inbox_emails", "args": {"limit": 5}}, ensure_ascii=False)
            assert "Enes Özel Sondaj Gizli" in prompt
            return "Tüm kutulardaki en yeni ileti: **Enes Özel Sondaj Gizli**."

        vm.engine.provider = _ScriptedAssistantProvider(respond_admin_mail_inbox)
        p_adm_inbox = _stream_assistant_http(admin_client, question="Son gelen e-postayı söyle")
        assert "Enes Özel Sondaj Gizli" in p_adm_inbox["answer_text"]

        def respond_admin_search_and_style(prompt: str, call: int) -> str:
            if "üslup kuralı" in prompt.lower():
                if "[ARAÇ SONUCU (manage_mail_style)]" not in prompt:
                    return json.dumps(
                        {
                            "tool": "manage_mail_style",
                            "args": {
                                "action": "instruct",
                                "account_id": acc_enes["id"],
                                "instruction": "Kural ekle: Her zaman kibar ve kısa yaz.",
                            },
                        },
                        ensure_ascii=False,
                    )
                assert "güncellendi" in prompt.lower() or "kibar" in prompt.lower()
                return "Enes hesabının üslup kuralı güncellendi."
            if "[ARAÇ SONUCU (search_emails)]" not in prompt:
                return json.dumps(
                    {"tool": "search_emails", "args": {"query": "sondaj", "account_id": acc_enes["id"]}},
                    ensure_ascii=False,
                )
            assert "ENES_ADMIN_GORUR_456" in prompt
            return "Enes hesabında **Enes Özel Sondaj Gizli** bulundu."

        vm.engine.provider = _ScriptedAssistantProvider(respond_admin_search_and_style)
        p_adm_search = _stream_assistant_http(admin_client, question="Enes'in hesabında sondaj mailini ara")
        assert "Enes Özel Sondaj Gizli" in p_adm_search["answer_text"]

        p_adm_style = _stream_assistant_http(admin_client, question="Enes'in mail üslup kuralı olarak kısa yaz ekle")
        assert "güncellendi" in p_adm_style["answer_text"]
        prof = admin_client.get(f"/api/mail/accounts/{acc_enes['id']}/style-profile").json()
        assert any("kibar" in r["rule"].lower() for r in prof["learned_rules"])
    finally:
        vm.close()


