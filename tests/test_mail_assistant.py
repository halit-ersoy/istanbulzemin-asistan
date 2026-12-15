"""İstanbulzemin AI — Otomatik E-posta Bellek, Vektörleme, Triyaj, Gizlilik ve Taslak/Yanıt Asistanı Testleri."""

from __future__ import annotations

import hashlib
import json
from io import BytesIO
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Optional, Sequence

from fastapi.testclient import TestClient
from openpyxl import Workbook

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.mail_assistant_service import (
    MailAssistantService,
    MailCredentialCipher,
)
from services.mail_connector import parse_raw_email
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _make_raw_mime(
    *,
    sender: str,
    to: str,
    subject: str,
    body_text: str = "",
    body_html: str = "",
    message_id: str = "<msg-1@example.com>",
    in_reply_to: str = "",
    references: str = "",
    extra_headers: Optional[dict[str, str]] = None,
    attachment_name: Optional[str] = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = "Wed, 02 Dec 2026 09:30:00 +0300"
    msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    for k, v in (extra_headers or {}).items():
        msg[k] = v

    if body_text and body_html:
        msg.set_content(body_text)
        msg.add_alternative(body_html, subtype="html")
    elif body_html:
        msg.add_alternative(body_html, subtype="html")
    else:
        msg.set_content(body_text)

    if attachment_name:
        msg.add_attachment(b"PDF-ORNEK-ICERIK", maintype="application", subtype="pdf", filename=attachment_name)
    return msg.as_bytes()


def _install_fast_deterministic_embeddings(vm: MainViewModel) -> None:
    """Testlerde Ollama soketine çarpmadan hızlı 32 boyutlu belirlenimci vektör üretir."""
    dim = 32

    def _embed_one(text: str) -> list[float]:
        vec = [0.0] * dim
        tokens = [t for t in str(text or "").lower().split() if t]
        if not tokens:
            tokens = ["empty"]
        for tok in tokens:
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = digest[0] % dim
            sign = 1.0 if (digest[1] % 2 == 0) else -1.0
            vec[idx] += sign
        norm = sum(x * x for x in vec) ** 0.5 or 1.0
        return [x / norm for x in vec]

    def _embed_texts(texts: Sequence[str], **kwargs) -> tuple[list[list[float]], str]:
        return [_embed_one(t) for t in texts], "test-fast-embed-32"

    def _embed_text(text: str, **kwargs) -> list[float]:
        return _embed_one(text)

    vm.engine.ollama.embed_texts = _embed_texts  # type: ignore[method-assign]
    vm.engine.ollama.embed_text = _embed_text  # type: ignore[method-assign]


class _FakeMailConnector:
    def __init__(self, messages_by_email: Optional[dict[str, list[dict[str, Any]]]] = None) -> None:
        self.messages_by_email = messages_by_email or {}
        self.sent_calls: list[dict[str, Any]] = []
        self.test_calls: list[dict[str, Any]] = []

    def test_connection(
        self,
        *,
        provider_type: str,
        email_address: str,
        config: dict[str, Any],
        credentials: dict[str, Any],
    ) -> dict[str, Any]:
        self.test_calls.append(
            {
                "provider_type": provider_type,
                "email_address": email_address,
                "config": dict(config),
                "credentials": dict(credentials),
            }
        )
        return {
            "ok": True,
            "provider_type": provider_type,
            "email_address": email_address,
            "inbox_folder": "INBOX",
            "sent_folder": "Sent",
            "updated_credentials": None,
            "message": f"Bağlantı başarılı ({provider_type} · {email_address}).",
        }

    def fetch_history(
        self,
        *,
        provider_type: str,
        email_address: str,
        config: dict[str, Any],
        credentials: dict[str, Any],
        existing_uids: Optional[set[tuple[str, str]]] = None,
        limit_per_folder: int = 250,
    ) -> dict[str, Any]:
        known = existing_uids or set()
        items = [
            m
            for m in self.messages_by_email.get(email_address.lower(), [])
            if (str(m["folder_role"]), str(m["external_uid"])) not in known
        ]
        return {
            "messages": items[:limit_per_folder],
            "inbox_folder": "INBOX",
            "sent_folder": "Sent",
            "updated_credentials": None,
        }

    def send_reply(
        self,
        *,
        provider_type: str,
        email_address: str,
        display_name: str,
        config: dict[str, Any],
        credentials: dict[str, Any],
        recipient_email: str,
        subject: str,
        body_text: str,
        cc_emails: Sequence[str] = (),
        in_reply_to: str = "",
        references_header: str = "",
        gmail_thread_id: str = "",
    ) -> dict[str, Any]:
        call = {
            "provider_type": provider_type,
            "email_address": email_address,
            "display_name": display_name,
            "recipient_email": recipient_email,
            "cc_emails": list(cc_emails),
            "subject": subject,
            "body_text": body_text,
            "in_reply_to": in_reply_to,
            "references_header": references_header,
        }
        self.sent_calls.append(call)
        return {
            "sent": True,
            "message_id": f"<sent-{len(self.sent_calls)}@istanbulzemin.com>",
            "external_id": f"sent-ext-{len(self.sent_calls)}",
            "updated_credentials": None,
        }

    def fetch_raw_message(self, **kwargs: Any) -> bytes:
        raise RuntimeError("Sahte bağlayıcıda ham ileti tanımlanmadı.")


def _seed_doc(
    vm: MainViewModel,
    archive_dir: Path,
    *,
    filename: str,
    text: str,
    confidentiality: ConfidentialityLevel,
    sha_tag: str,
) -> int:
    doc_path = archive_dir / filename
    doc_path.write_text(text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(doc_path),
        name=filename,
        extension=doc_path.suffix,
        category=FileCategory.TEXT,
        size_bytes=len(text.encode("utf-8")),
        modified_at="2026-12-01T10:00:00Z",
        sha256=sha_tag,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=confidentiality,
    )
    chunk = ExtractedChunk(chunk_index=0, text=text, char_start=0, char_end=len(text))
    return int(vm.engine.catalog.upsert_document(rec, chunks=[chunk], cells=[]))


def _paired_mail_model(vm, name="qwen3:8b"):
    item = vm.engine.shared_models.register("E-posta test bilgisayarı", name)
    vm.engine.shared_models.poll(item["id"], item["token"], name)
    return "shared:" + item["id"]


def test_parse_raw_email_turkish_html_attachments_and_noreply() -> None:
    raw_html_only = _make_raw_mime(
        sender="Ahmet Yılmaz <ahmet@firma.com>",
        to="zeynep@istanbulzemin.com",
        subject="=?UTF-8?B?S8O2cHLDvCBab25kYWogVGVrbGlmaQ==?=",
        body_html="<html><body><p>Merhaba Zeynep Hanım,</p><p>İkitelli parseli sondaj raporunu paylaşabilir misiniz?</p></body></html>",
        attachment_name="kroki.pdf",
    )
    parsed = parse_raw_email(
        raw_html_only,
        external_uid="101",
        folder_role="inbox",
        folder_name="INBOX",
        account_email="zeynep@istanbulzemin.com",
        is_read=False,
    )
    assert parsed["sender_name"] == "Ahmet Yılmaz"
    assert parsed["sender_email"] == "ahmet@firma.com"
    assert "İkitelli parseli sondaj raporunu paylaşabilir misiniz?" in parsed["body_text"]
    assert parsed["is_noreply"] is False
    assert len(parsed["attachments"]) == 1
    assert parsed["attachments"][0]["filename"] == "kroki.pdf"

    # Noreply adresi
    raw_nr = _make_raw_mime(
        sender="Sistem Bildirimi <no-reply@bildirim.example.com>",
        to="zeynep@istanbulzemin.com",
        subject="Aylık Fatura Özeti",
        body_text="Bu otomatik bir bildirimdir.",
    )
    parsed_nr = parse_raw_email(
        raw_nr,
        external_uid="102",
        folder_role="inbox",
        account_email="zeynep@istanbulzemin.com",
    )
    assert parsed_nr["is_noreply"] is True

    # Auto-Submitted başlığı
    raw_auto = _make_raw_mime(
        sender="Destek <destek@example.com>",
        to="zeynep@istanbulzemin.com",
        subject="Talebiniz alındı",
        body_text="Otomatik kayıt yanıtı.",
        extra_headers={"Auto-Submitted": "auto-replied", "Precedence": "bulk"},
    )
    parsed_auto = parse_raw_email(
        raw_auto,
        external_uid="103",
        folder_role="inbox",
        account_email="zeynep@istanbulzemin.com",
    )
    assert parsed_auto["is_noreply"] is True

    # Hesabın kendi adresi
    raw_self = _make_raw_mime(
        sender="Zeynep Kaya <zeynep@istanbulzemin.com>",
        to="zeynep@istanbulzemin.com",
        subject="Kendi notum",
        body_text="Hatırlatma notu.",
    )
    parsed_self = parse_raw_email(
        raw_self,
        external_uid="104",
        folder_role="inbox",
        account_email="zeynep@istanbulzemin.com",
    )
    assert parsed_self["is_noreply"] is True


def test_mail_scan_requires_evidence_and_keeps_internal_sources_out(tmp_path: Path, monkeypatch) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "test.db", qdrant_path=tmp_path / "qdrant")
    _install_fast_deterministic_embeddings(vm)
    address = "yakup@example.com"
    newsletter = _make_raw_mime(
        sender="editor@example.com", to=address, subject="Kampanya duyurusu",
        body_text="Bilgi almak ister misiniz?", message_id="<news@example.com>",
        extra_headers={"List-Unsubscribe": "<mailto:list@example.com>"},
    )
    received = _make_raw_mime(
        sender="person@example.com", to=address, subject="C151 hakediş",
        body_text="İmalat ve hakediş dosyası ektedir. Kontrol edip bilgi verebilir misiniz?",
        message_id="<attached@example.com>",
    )
    from email import message_from_bytes, policy
    attached = message_from_bytes(received, policy=policy.default)
    workbook = Workbook()
    workbook.active.append(["İmalat", "Miktar"])
    workbook.active.append(["C151 Fore kazık", 348])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    attached.add_attachment(
        stream.getvalue(), maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename="C151.xlsx",
    )
    raw = {"news": newsletter, "attachment": attached.as_bytes()}
    parsed = [
        parse_raw_email(value, external_uid=key, folder_role="inbox", folder_name="INBOX", account_email=address)
        for key, value in raw.items()
    ]
    connector = _FakeMailConnector({address: parsed})
    svc = MailAssistantService(vm.engine, connector=connector)
    try:
        account = svc.save_account("owner", {
            "provider_type": "gmail_app", "email_address": address, "password": "test",
            "automation_mode": "auto_reply",
        })
        svc.sync_account_history(account["id"], "owner", process_new=False)
        ids = {m["subject"]: m["id"] for m in svc.list_messages("owner")}
        called = []
        decisions = iter([None, {
            "needs_reply": True, "confidence": 0.98, "reply_body": "Arşivdeki Gizli C151.xlsx incelendi.",
        }, {
            "needs_reply": True, "confidence": 0.98, "reply_body": "C151 imalat miktarı için kontrol rica ederiz.",
        }])

        def invoke(prompt, **kwargs):
            called.append(prompt)
            decision = next(decisions)
            return (json.dumps(decision, ensure_ascii=False) if decision else None, "", "local_ollama")

        monkeypatch.setattr(svc, "_invoke_model_for_draft", invoke)
        monkeypatch.setattr(svc, "_gather_archive_context", lambda *args, **kwargs: ([{
            "doc_id": 1, "file_name": "Gizli C151.xlsx", "snippet": "İç kayıt", "page_number": 1,
        }], False))

        assert svc.evaluate_and_draft_message(account["id"], ids["Kampanya duyurusu"], "owner")["action"] == "skipped_noreply"
        evaluate = lambda: svc.evaluate_and_draft_message(account["id"], ids["C151 hakediş"], "owner")
        assert evaluate()["action"] == "awaiting_attachment_review"
        assert called == []
        monkeypatch.setattr(connector, "fetch_raw_message", lambda **kwargs: raw[kwargs["external_uid"]], raising=False)
        assert evaluate()["action"] == "model_unavailable"
        assert "348" in called[-1] and "OKUNAN E-POSTA EKLERİ" in called[-1]
        assert evaluate()["action"] == "draft_needs_review"
        assert not svc.list_drafts("owner")
        action = evaluate()
        assert action["action"] == "draft_created"
        assert "Gizli C151.xlsx" not in action["draft"]["body_text"]
        assert not connector.sent_calls
    finally:
        vm.close()


def test_manual_tender_draft_requests_unreadable_documents(tmp_path: Path, monkeypatch) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "test.db", qdrant_path=tmp_path / "qdrant")
    _install_fast_deterministic_embeddings(vm)
    address = "yakup@example.com"
    raw = _make_raw_mime(
        sender="ihale@example.com", to=address, subject="Zemin İyileştirme ve Jet Grout İhalesi Teklif İstenmesi",
        body_text="Teklif talebimize ilişkin ihale dokümanları ektedir.",
        attachment_name="proje.dwg",
    )
    incoming = parse_raw_email(raw, external_uid="tender", folder_role="inbox", folder_name="INBOX", account_email=address)
    connector = _FakeMailConnector({address: [incoming]})
    monkeypatch.setattr(connector, "fetch_raw_message", lambda **kwargs: raw, raising=False)
    svc = MailAssistantService(vm.engine, connector=connector)
    try:
        account = svc.save_account("owner", {
            "provider_type": "gmail_app", "email_address": address, "password": "test",
            "automation_mode": "auto_reply",
        })
        svc.sync_account_history(account["id"], "owner", process_new=False)
        message_id = svc.list_messages("owner")[0]["id"]

        def unexpected_model(*args, **kwargs):
            raise AssertionError("Eksik ihale dokümanı için model çağrılmamalı")

        monkeypatch.setattr(svc, "_invoke_model_for_draft", unexpected_model)
        assert svc.evaluate_and_draft_message(account["id"], message_id, "owner")["action"] == "awaiting_attachment_review"
        assert not svc.list_drafts("owner")

        result = svc.evaluate_and_draft_message(account["id"], message_id, "owner", force=True)
        assert result["action"] == "draft_created"
        draft = result["draft"]
        assert draft["status"] == "pending_approval"
        assert draft["recipient_email"] == "ihale@example.com"
        assert "ihale dokümanlarını" in draft["body_text"]
        assert "proje.dwg" in draft["reasoning"]
        assert not draft["attachments"]
        assert not connector.sent_calls
    finally:
        vm.close()


def test_credential_cipher_roundtrip_and_tamper(tmp_path: Path) -> None:
    db_file = tmp_path / "cipher_test.db"
    cipher = MailCredentialCipher(str(db_file))
    secret_payload = {
        "password": "app-password-xyz-987",
        "oauth_client_secret": "GOCSPX-super-secret",
        "oauth_refresh_token": "1//0gRefreshToken",
    }
    token = cipher.encrypt_dict(secret_payload)
    assert token.startswith("v1:")
    assert "app-password-xyz-987" not in token
    assert "GOCSPX-super-secret" not in token

    decoded = cipher.decrypt_dict(token)
    assert decoded == secret_payload

    # Anahtar dosyası diskten yeniden yüklenebilmeli
    cipher2 = MailCredentialCipher(str(db_file))
    assert cipher2.decrypt_dict(token) == secret_payload

    # Kurcalanmış ciphertext/etiket reddedilmeli
    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    try:
        cipher2.decrypt_dict(tampered)
        assert False, "Bozuk token hata vermeliydi"
    except ValueError:
        pass


def test_mail_history_vectorization_rag_confidentiality_and_approval_flow(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_flow.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        # Normal arşiv belgesi + GİZLİ arşiv belgesi
        _seed_doc(
            vm,
            archive_dir,
            filename="kartal_zemin_etudu.txt",
            text="Kartal E-5 şantiyesi SK-4 sondajında taşıma gücü 340 kPa ölçülmüştür. Fore kazık boyu 18 metredir.",
            confidentiality=ConfidentialityLevel.INTERNAL,
            sha_tag="sha_kartal_internal",
        )
        _seed_doc(
            vm,
            archive_dir,
            filename="kartal_gizli_maliyet.txt",
            text="KARTAL_OZEL_GIZLI_TEKLIF: Fore kazık birim fiyatı gizli sözleşmede 4.850 TL/m olarak belirlenmiştir.",
            confidentiality=ConfidentialityLevel.CONFIDENTIAL,
            sha_tag="sha_kartal_conf",
        )
        archive_points_before = vm.engine.vector_store.total_points() if vm.engine.vector_store.enabled else 0

        acc_email = "zeynep@istanbulzemin.com"
        # Geçmiş konuşma: 1 gönderilmiş yanıt + 1 eski gelen + 1 yeni cevap bekleyen gelen (gizli belgeye dokunan) + 1 yeni cevap gerektirmeyen bildirim
        sent_thread_msg = parse_raw_email(
            _make_raw_mime(
                sender=f"Zeynep Kaya <{acc_email}>",
                to="demir@yapi.com",
                subject="Re: Başakşehir Ankraj Programı",
                body_text="Merhaba Demir Bey, Başakşehir ankraj germe testleri Pazartesi 09:00'da başlayacaktır. İyi çalışmalar, Zeynep Kaya.",
                message_id="<sent-basaksehir@istanbulzemin.com>",
                in_reply_to="<inbox-basaksehir-old@yapi.com>",
                references="<inbox-basaksehir-old@yapi.com>",
            ),
            external_uid="s-1",
            folder_role="sent",
            folder_name="Sent",
            account_email=acc_email,
            is_read=True,
        )
        old_inbox_answered = parse_raw_email(
            _make_raw_mime(
                sender="Demir Kaya <demir@yapi.com>",
                to=acc_email,
                subject="Başakşehir Ankraj Programı",
                body_text="Zeynep Hanım, Başakşehir ankraj germe testleri ne zaman başlıyor?",
                message_id="<inbox-basaksehir-old@yapi.com>",
            ),
            external_uid="i-1",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=acc_email,
            is_read=True,
        )
        # Gönderilmiş mail gelen mailden daha yeni olsun ki replied olarak işaretlensin
        old_inbox_answered["sent_at_ts"] = float(sent_thread_msg["sent_at_ts"]) - 3600.0

        new_inbox_question = parse_raw_email(
            _make_raw_mime(
                sender="Selin Aydın <selin@proje.com>",
                to=acc_email,
                subject="Kartal Fore Kazık Taşıma Gücü ve Gizli Maliyet",
                body_text="Merhaba Zeynep Hanım, Kartal E-5 şantiyesi SK-4 sondaj taşıma gücü ve kartal_gizli_maliyet fore kazık birim fiyatı nedir?",
                message_id="<inbox-kartal-new@proje.com>",
            ),
            external_uid="i-2",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=acc_email,
            is_read=False,
        )

        new_inbox_fyi = parse_raw_email(
            _make_raw_mime(
                sender="Muhasebe <muhasebe@orta.com>",
                to=acc_email,
                subject="Bilgilendirme: Aralık ayı dekontunuz eklidir",
                body_text="Sayın ilgili, Aralık ayı dekontunuz bilgi amaçlı iletilmiştir. Yanıt gerekmemektedir.",
                message_id="<inbox-fyi@orta.com>",
            ),
            external_uid="i-3",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=acc_email,
            is_read=False,
        )

        fake_conn = _FakeMailConnector({acc_email: [sent_thread_msg, old_inbox_answered, new_inbox_question, new_inbox_fyi]})
        svc = MailAssistantService(vm.engine, connector=fake_conn)

        acc = svc.save_account(
            "user_zeynep",
            {
                "provider_type": "gmail_app",
                "email_address": acc_email,
                "display_name": "Zeynep Kaya",
                "password": "xxxx yyyy zzzz wwww",
                "automation_mode": "draft_approval",
            },
        )
        # Kimlik bilgileri sanitize edilmeli
        assert "xxxx yyyy zzzz wwww" not in json.dumps(acc)
        assert "password" not in acc
        assert acc["credential_hints"]["has_password"] is True

        # LLM çağrılarını izle (gizli belge eşleştiği için cloud Gemini ENGELLENMELİ, local Ollama kullanılmalı!)
        cloud_calls: list[str] = []
        local_calls: list[str] = []
        vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]

        def _fake_cloud(prompt: str) -> str:
            cloud_calls.append(prompt)
            if "Aralık ayı dekontunuz" in prompt:
                return json.dumps(
                    {
                        "needs_reply": False,
                        "confidence": 0.92,
                        "urgency": "low",
                        "reason": "Bilgi amaçlı dekont bildirimi; yanıt gerekmiyor.",
                        "subject": "Re: Bilgilendirme: Aralık ayı dekontunuz eklidir",
                        "reply_body": "",
                    }
                )
            return json.dumps(
                {
                    "needs_reply": True,
                    "confidence": 0.9,
                    "urgency": "normal",
                    "reason": "Bulut testi",
                    "subject": "Re: Test",
                    "reply_body": "Bulut yanıtı",
                }
            )

        def _fake_local(prompt: str, **kwargs) -> str:
            local_calls.append(prompt)
            return json.dumps(
                {
                    "needs_reply": True,
                    "confidence": 0.91,
                    "urgency": "high",
                    "reason": "Kartal E-5 SK-4 taşıma gücü ve geçmiş üslup kaynaklarına göre yanıt hazırlandı.",
                    "subject": "Re: Kartal Fore Kazık Taşıma Gücü ve Gizli Maliyet",
                    "reply_body": "Merhaba Selin Hanım,\n\nKartal E-5 SK-4 sondaj taşıma gücü 340 kPa, fore kazık boyu 18 m'dir.\n\nİyi çalışmalar,\nZeynep Kaya",
                }
            )

        vm.engine.provider.call_gemini_api = _fake_cloud  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = _fake_local  # type: ignore[method-assign]
        vm.engine.security_policy.allow_cloud_for_confidential = False

        sync_res = svc.sync_account_history(acc["id"], "user_zeynep", process_new=True)
        assert sync_res["synced_count"] == 4
        assert sync_res["new_sent"] == 1
        assert sync_res["new_inbox"] == 3
        if vm.engine.vector_store.enabled:
            assert sync_res["vectorized_count"] == 4
            # Arşiv koleksiyonu kirletilmemiş olmalı!
            assert vm.engine.vector_store.total_points() == archive_points_before

        # Eski gelen ileti zaten 'sent' ile yanıtlandığı için is_replied=1 işaretlenmiş olmalı
        msgs = svc.list_messages("user_zeynep", account_id=acc["id"])
        by_subj = {m["subject"]: m for m in msgs}
        assert by_subj["Başakşehir Ankraj Programı"]["is_replied"] is True
        assert by_subj["Başakşehir Ankraj Programı"]["triage_status"] == "replied"
        assert by_subj["Bilgilendirme: Aralık ayı dekontunuz eklidir"]["triage_status"] == "skipped_no_reply_needed"

        # Gizli belge eşleşen Kartal maili Bulut Gemini'ye ASLA gitmemeli, yerel Ollama'da işlenmeli!
        assert all("KARTAL_OZEL_GIZLI_TEKLIF" not in p for p in cloud_calls)
        assert local_calls == []
        item = by_subj["Kartal Fore Kazık Taşıma Gücü ve Gizli Maliyet"]
        assert item["triage_status"] == "model_unavailable"
        svc.evaluate_and_draft_message(acc["id"], item["id"], "user_zeynep", draft_model=_paired_mail_model(vm))
        assert len(local_calls) == 1
        assert "KARTAL_OZEL_GIZLI_TEKLIF" in local_calls[0]

        # Bellek arama: Türkçe normalize ile hem Başakşehir ankraj hem Kartal bulunabilmeli; başka kullanıcı görememeli
        mem_hits = svc.search_mail_memory("user_zeynep", "basaksehir ankraj germe testleri")
        assert len(mem_hits) >= 1
        assert any("Başakşehir" in h["subject"] for h in mem_hits)
        assert svc.search_mail_memory("user_other", "basaksehir ankraj") == []

        # Onay bekleyen taslaklar -> Kartal sorusu için 1 adet olmalı
        drafts = svc.list_drafts("user_zeynep", status="pending_approval")
        assert len(drafts) == 1
        d = drafts[0]
        assert d["recipient_email"] == "selin@proje.com"
        assert "340 kPa" in d["body_text"]
        assert any(s["kind"] == "archive" for s in d["sources"])

        # Taslağı düzenle ve Onayla & Gönder
        updated = svc.update_draft(
            d["id"],
            "user_zeynep",
            body_text=d["body_text"] + "\nEk not: Onaylanmıştır.",
            cc_emails=["ekip@istanbulzemin.com"],
        )
        assert updated["cc_emails"] == ["ekip@istanbulzemin.com"]

        sent_draft = svc.approve_and_send_draft(d["id"], "user_zeynep")
        assert sent_draft["status"] == "approved_sent"
        assert len(fake_conn.sent_calls) == 1
        assert fake_conn.sent_calls[0]["recipient_email"] == "selin@proje.com"
        assert fake_conn.sent_calls[0]["cc_emails"] == ["ekip@istanbulzemin.com"]

        # Gönderilen yanıt 'sent' olarak belleğe geri indekslenmiş olmalı
        msgs_after = svc.list_messages("user_zeynep", account_id=acc["id"], folder_role="sent")
        assert len(msgs_after) == 2

        # Manuel yeni taslak üretip Reddet ve Sil testi
        manual = svc.evaluate_and_draft_message(acc["id"], by_subj["Bilgilendirme: Aralık ayı dekontunuz eklidir"]["id"], "user_zeynep", force=True)
        # force=True olsa da LLM needs_reply=False döndürdüyse skipped olur; zorla taslak senaryosu için bir cevap üretelim
        assert manual["action"] == "skipped_no_reply_needed"
    finally:
        vm.close()


def test_draft_sender_exclusions_respect_personal_and_global_scope(tmp_path: Path, monkeypatch) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "mail_exclusions.db", qdrant_path=tmp_path / "qdrant")
    try:
        _install_fast_deterministic_embeddings(vm)
        app = create_app(vm, enforce_auth=True)
        service = vm.mail_vm.service
        app_users = {}
        clients = {}
        for name, role in (("ayhan", "user"), ("deniz", "user"), ("admin", "admin")):
            address = f"{name}@example.com"
            app_users[name] = vm.auth_service.create_user(
                email=address, full_name=name, password="test-password-123", role=role,
            )["id"]
            clients[name] = TestClient(app)
            assert clients[name].post("/api/auth/login", json={"email": address, "password": "test-password-123"}).status_code == 200

        sender = "Sender@example.net"
        connector = _FakeMailConnector()
        service.connector = connector
        account_ids = {}
        message_ids = {}
        for name in ("ayhan", "deniz"):
            owner = app_users[name]
            address = f"{name}@example.com"
            account = service.save_account(owner, {
                "provider_type": "gmail_app", "email_address": address, "password": "test", "automation_mode": "auto_reply",
            })
            raw = _make_raw_mime(sender=sender, to=address, subject="Proje sorusu",
                                 body_text="Teklif hakkında bilgi verebilir misiniz?", message_id=f"<{name}@example.net>")
            connector.messages_by_email[address] = [parse_raw_email(
                raw, external_uid=name, folder_role="inbox", folder_name="INBOX", account_email=address,
            )]
            service.sync_account_history(account["id"], owner, process_new=False)
            account_ids[name] = account["id"]
            message_ids[name] = service.list_messages(owner, account_id=account["id"])[0]["id"]

        model_calls = []

        def invoke(*args, **kwargs):
            model_calls.append(args)
            return json.dumps({"needs_reply": True, "confidence": 0.9, "reply_body": "Merhaba, teşekkür ederiz."}), "test", "local"

        monkeypatch.setattr(service, "_invoke_model_for_draft", invoke)
        url = "/api/mail/draft-sender-exclusions"

        def set_rule(name, enabled):
            result = clients[name].post(url, json={"sender_email": sender, "enabled": enabled})
            assert result.status_code == 200, result.text
            return result.json()

        def create_draft(name):
            result = clients[name].post(f"/api/mail/messages/{message_ids[name]}/draft", json={})
            assert result.status_code == 200, result.text
            return result.json()["action"]

        assert set_rule("ayhan", True) == {"scope": "personal", "addresses": [sender.lower()]}
        assert set_rule("ayhan", True)["addresses"] == [sender.lower()]
        assert clients["deniz"].get(url).json() == {"scope": "personal", "addresses": []}
        assert clients["ayhan"].post(url, json={"sender_email": sender, "enabled": True, "scope": "global"}).status_code == 422
        assert create_draft("ayhan") == "skipped_sender_excluded"
        assert service.evaluate_and_draft_message(account_ids["ayhan"], message_ids["ayhan"], app_users["ayhan"])["action"] == "skipped_sender_excluded"
        assert not model_calls and not connector.sent_calls
        assert create_draft("deniz") == "draft_created"
        assert len(model_calls) == 1

        assert set_rule("admin", True) == {"scope": "global", "addresses": [sender.lower()]}
        assert set_rule("ayhan", False)["addresses"] == []
        assert set_rule("deniz", False)["addresses"] == []
        assert create_draft("ayhan") == create_draft("deniz") == "skipped_sender_excluded"
        assert service.evaluate_and_draft_message(account_ids["deniz"], message_ids["deniz"], app_users["deniz"])["action"] == "skipped_sender_excluded"
        assert len(model_calls) == 1 and not connector.sent_calls
        assert set_rule("admin", False)["addresses"] == []
        assert create_draft("ayhan") == "draft_created"
    finally:
        vm.close()


def test_auto_reply_full_permission_and_reject_delete_draft(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_auto.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        acc_email = "oto@istanbulzemin.com"
        incoming_q = parse_raw_email(
            _make_raw_mime(
                sender="Müşteri <musteri@example.com>",
                to=acc_email,
                subject="Saha Ziyareti Saati",
                body_text="Yarın saat kaçta sahada buluşuyoruz?",
                message_id="<q-auto-1@example.com>",
            ),
            external_uid="auto-1",
            folder_role="inbox",
            account_email=acc_email,
        )
        fake_conn = _FakeMailConnector({acc_email: [incoming_q]})
        svc = MailAssistantService(vm.engine, connector=fake_conn)

        acc = svc.save_account(
            "user_auto",
            {
                "provider_type": "imap_smtp",
                "email_address": acc_email,
                "display_name": "Oto Asistan",
                "password": "imap-pass-123",
                "imap_host": "mail.istanbulzemin.com",
                "smtp_host": "mail.istanbulzemin.com",
                "automation_mode": "auto_reply",
            },
        )
        vm.engine.provider.cloud_readiness = lambda: {"ready": False}  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = lambda prompt, **kw: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.88,
                "urgency": "normal",
                "reason": "Saha buluşma saati soruldu.",
                "subject": "Re: Saha Ziyareti Saati",
                "reply_body": "Merhaba, yarın saat 10:00'da sahada olacağız.",
            }
        )

        svc.set_draft_model_preference("user_auto", _paired_mail_model(vm), account_id=acc["id"])
        res = svc.sync_account_history(acc["id"], "user_auto", process_new=True)
        assert res["process_result"]["auto_sent"] == 1
        assert len(fake_conn.sent_calls) == 1
        auto_drafts = svc.list_drafts("user_auto", status="auto_sent")
        assert len(auto_drafts) == 1
        assert svc.list_drafts("user_auto", status="pending_approval") == []

        # Şimdi draft_approval moduna çevirip yeni gelen maili taslak olarak oluşturup reddedip silelim
        svc.save_account(
            "user_auto",
            {
                "id": acc["id"],
                "email_address": acc_email,
                "provider_type": "imap_smtp",
                "imap_host": "mail.istanbulzemin.com",
                "smtp_host": "mail.istanbulzemin.com",
                "automation_mode": "draft_approval",
            },
        )
        incoming_2 = parse_raw_email(
            _make_raw_mime(
                sender="Başka Kişi <baska@example.com>",
                to=acc_email,
                subject="Teklif Hatırlatma",
                body_text="Teklif hakkında dönüşünüzü bekliyoruz.",
                message_id="<q-reject-2@example.com>",
            ),
            external_uid="rej-2",
            folder_role="inbox",
            account_email=acc_email,
        )
        fake_conn.messages_by_email[acc_email].append(incoming_2)
        svc.sync_account_history(acc["id"], "user_auto", process_new=True)
        pending = svc.list_drafts("user_auto", status="pending_approval")
        assert len(pending) == 1

        del_res = svc.reject_and_delete_draft(pending[0]["id"], "user_auto")
        assert del_res["deleted"] is True
        assert svc.list_drafts("user_auto", status="all") != []  # önceki auto_sent hâlâ durur
        assert svc.list_drafts("user_auto", status="pending_approval") == []
        msgs = {m["subject"]: m for m in svc.list_messages("user_auto", account_id=acc["id"])}
        assert msgs["Teklif Hatırlatma"]["triage_status"] == "ignored"
    finally:
        vm.close()


def test_mail_api_endpoints_auth_and_per_user_isolation(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_api.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        fake_conn = _FakeMailConnector()
        vm.mail_vm.service.connector = fake_conn

        app = create_app(vm, enforce_auth=True)
        anon_client = TestClient(app)

        # Anonim tüm /api/mail/* rotalarından 401 almalı
        for method, path, body in [
            ("GET", "/api/mail/overview", None),
            ("GET", "/api/mail/accounts", None),
            ("POST", "/api/mail/accounts", {"email_address": "a@istanbulzemin.com", "provider_type": "gmail_app", "password": "abc"}),
            ("GET", "/api/mail/drafts", None),
            ("GET", "/api/mail/messages", None),
            ("POST", "/api/mail/search", {"query": "zemin"}),
        ]:
            resp = anon_client.request(method, path, json=body)
            assert resp.status_code == 401, f"{method} {path} expected 401, got {resp.status_code}"

        # Admin ile giriş yap ve iki ayrı kullanıcı oluştur
        admin_client = TestClient(app)
        assert admin_client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        u1 = admin_client.post("/api/admin/users", json={"email": "zeynep@istanbulzemin.com", "full_name": "Zeynep", "password": "parola123"}).json()
        u2 = admin_client.post("/api/admin/users", json={"email": "mehmet@istanbulzemin.com", "full_name": "Mehmet", "password": "parola123"}).json()
        assert u1["id"] != u2["id"]

        c_zeynep = TestClient(app)
        assert c_zeynep.post("/api/auth/login", json={"email": "zeynep@istanbulzemin.com", "password": "parola123"}).status_code == 200
        c_mehmet = TestClient(app)
        assert c_mehmet.post("/api/auth/login", json={"email": "mehmet@istanbulzemin.com", "password": "parola123"}).status_code == 200

        # Zeynep Google Workspace OAuth2 hesabı ekler
        save_resp = c_zeynep.post(
            "/api/mail/accounts",
            json={
                "provider_type": "google_workspace_oauth",
                "email_address": "zeynep@istanbulzemin.com",
                "display_name": "Zeynep Workspace",
                "oauth_client_id": "12345.apps.googleusercontent.com",
                "oauth_client_secret": "GOCSPX-secret-val",
                "oauth_refresh_token": "1//0gRefreshToken",
                "automation_mode": "draft_approval",
            },
        )
        assert save_resp.status_code == 200
        acc = save_resp.json()
        assert acc["credential_hints"]["has_oauth_client_secret"] is True
        assert "GOCSPX-secret-val" not in json.dumps(acc)
        assert "1//0gRefreshToken" not in json.dumps(acc)

        # Bağlantı testi ve tarama
        fake_conn.messages_by_email["zeynep@istanbulzemin.com"] = [
            parse_raw_email(
                _make_raw_mime(
                    sender="Veli <veli@musteri.com>",
                    to="zeynep@istanbulzemin.com",
                    subject="Zemin Sondaj Raporu Hk.",
                    body_text="Zeynep Hanım, raporu bugün alabilir miyiz?",
                    message_id="<api-msg-1@musteri.com>",
                ),
                external_uid="api-1",
                folder_role="inbox",
                account_email="zeynep@istanbulzemin.com",
            )
        ]
        vm.engine.provider.cloud_readiness = lambda: {"ready": False}  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = lambda prompt, **kw: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.85,
                "urgency": "normal",
                "reason": "Rapor talebi yanıtlanmalı.",
                "subject": "Re: Zemin Sondaj Raporu Hk.",
                "reply_body": "Merhaba Veli Bey, raporu gün içinde iletiyoruz.",
            }
        )

        assert c_zeynep.post(f"/api/mail/accounts/{acc['id']}/test").status_code == 200
        assert c_zeynep.post("/api/mail/model", json={"draft_model": _paired_mail_model(vm)}).status_code == 200
        sync_resp = c_zeynep.post(f"/api/mail/accounts/{acc['id']}/sync", json={"process_new": True})
        assert sync_resp.status_code == 200
        assert sync_resp.json()["synced_count"] == 1

        drafts = c_zeynep.get("/api/mail/drafts").json()
        assert len(drafts) == 1
        draft_id = drafts[0]["id"]

        # Mehmet, Zeynep'in hesaplarını, iletilerini ve taslaklarını GÖREMEZ ve DEĞİŞTİREMEZ
        assert c_mehmet.get("/api/mail/accounts").json() == []
        assert c_mehmet.get("/api/mail/drafts").json() == []
        assert c_mehmet.get("/api/mail/messages").json() == []
        assert c_mehmet.post("/api/mail/search", json={"query": "Sondaj"}).json() == []
        assert c_mehmet.post(f"/api/mail/accounts/{acc['id']}/test").status_code == 404
        assert c_mehmet.post(f"/api/mail/drafts/{draft_id}/approve").status_code == 404
        assert c_mehmet.delete(f"/api/mail/drafts/{draft_id}").status_code == 404
        assert c_mehmet.delete(f"/api/mail/accounts/{acc['id']}").status_code == 404

        # Zeynep taslağı onaylayıp gönderir
        approve_resp = c_zeynep.post(f"/api/mail/drafts/{draft_id}/approve", json={"body_text": "Merhaba Veli Bey, rapor ektedir."})
        assert approve_resp.status_code == 200
        assert approve_resp.json()["status"] == "approved_sent"
        assert c_zeynep.get("/api/mail/overview").json()["approved_sent_count"] == 1

        # Zeynep hesabı silebilir
        assert c_zeynep.delete(f"/api/mail/accounts/{acc['id']}").status_code == 200
        assert c_zeynep.get("/api/mail/accounts").json() == []
    finally:
        vm.close()


def test_google_workspace_one_click_oauth_pkce_and_isolation(tmp_path: Path) -> None:
    import base64
    import re
    from urllib.parse import parse_qs, urlsplit

    from services.mail_connector import MailConnector

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_oauth.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        fake_conn = _FakeMailConnector()
        captured_exchanges: list[dict[str, Any]] = []

        def _fake_build_url(**kwargs) -> str:
            return MailConnector.build_google_oauth_authorize_url(**kwargs)

        def _fake_exchange(**kwargs) -> dict[str, Any]:
            captured_exchanges.append(dict(kwargs))
            return {
                "email_address": "zeynep@istanbulzemin.com",
                "display_name": "Zeynep Kaya",
                "access_token": "ya29.fake-access-token",
                "refresh_token": "1//0gFakeRefreshFromPopup",
                "expires_at": 9999999999.0,
            }

        fake_conn.build_google_oauth_authorize_url = _fake_build_url  # type: ignore[attr-defined]
        fake_conn.exchange_google_oauth_code = _fake_exchange  # type: ignore[attr-defined]
        vm.mail_vm.service.connector = fake_conn

        app = create_app(vm, enforce_auth=True)
        anon_client = TestClient(app)
        assert anon_client.get("/api/mail/google/oauth/config").status_code == 401
        assert anon_client.post("/api/mail/google/oauth/start", json={}).status_code == 401

        admin_client = TestClient(app)
        assert admin_client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "zeynep@istanbulzemin.com", "full_name": "Zeynep", "password": "parola123"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "mehmet@istanbulzemin.com", "full_name": "Mehmet", "password": "parola123"}).status_code == 200

        c_zeynep = TestClient(app)
        assert c_zeynep.post("/api/auth/login", json={"email": "zeynep@istanbulzemin.com", "password": "parola123"}).status_code == 200
        c_mehmet = TestClient(app)
        assert c_mehmet.post("/api/auth/login", json={"email": "mehmet@istanbulzemin.com", "password": "parola123"}).status_code == 200

        # Başlangıçta kurumsal OAuth ayarı yok; normal kullanıcı yalnızca configured durumunu görür
        cfg0 = c_zeynep.get("/api/mail/google/oauth/config")
        assert cfg0.status_code == 200
        assert cfg0.json() == {"configured": False}

        # Yönetici tam yapılandırma durumunu ve Redirect URI bilgisini görür
        cfg_adm0 = admin_client.get("/api/mail/google/oauth/config")
        assert cfg_adm0.status_code == 200
        assert cfg_adm0.json()["configured"] is False
        assert cfg_adm0.json()["recommended_redirect_uri"].endswith("/api/mail/google/oauth/callback")

        # Normal kullanıcı kurumsal OAuth ayarını değiştiremez (403) ve özel client_id gönderemez (403)
        assert c_zeynep.post(
            "/api/mail/google/oauth/config",
            json={"client_id": "12345.apps.googleusercontent.com", "client_secret": "GOCSPX-abc"},
        ).status_code == 403
        assert c_zeynep.post(
            "/api/mail/google/oauth/start",
            json={"client_id": "12345.apps.googleusercontent.com", "client_secret": "GOCSPX-abc"},
        ).status_code == 403

        # Kurumsal ayar yokken akış başlatılamaz (400)
        assert c_zeynep.post("/api/mail/google/oauth/start", json={"automation_mode": "draft_approval"}).status_code == 400

        # Yönetici tek seferlik kurumsal Google OAuth2 Client ID & Secret kaydeder
        save_cfg = admin_client.post(
            "/api/mail/google/oauth/config",
            json={"client_id": "999888777.apps.googleusercontent.com", "client_secret": "GOCSPX-corp-secret"},
        )
        assert save_cfg.status_code == 200
        assert save_cfg.json()["configured"] is True
        assert save_cfg.json()["source"] == "admin"
        assert save_cfg.json()["recommended_redirect_uri"].endswith("/api/mail/google/oauth/callback")
        assert "GOCSPX-corp-secret" not in json.dumps(save_cfg.json())

        # Çalışan yalnızca configured=True bilgisini görür; teknik detay ve secret sızmaz
        cfg_emp = c_zeynep.get("/api/mail/google/oauth/config").json()
        assert cfg_emp == {"configured": True}
        assert "GOCSPX-corp-secret" not in json.dumps(cfg_emp)

        # Zeynep tek tıkla "Google ile Bağlan" akışını başlatır
        start_resp = c_zeynep.post(
            "/api/mail/google/oauth/start",
            json={"automation_mode": "auto_reply", "login_hint": "zeynep@istanbulzemin.com"},
        )
        assert start_resp.status_code == 200
        start_data = start_resp.json()
        flow_id = start_data["flow_id"]
        parsed_auth = urlsplit(start_data["auth_url"])
        qs = parse_qs(parsed_auth.query)
        assert qs["client_id"][0] == "999888777.apps.googleusercontent.com"
        assert qs["code_challenge_method"][0] == "S256"
        assert qs["login_hint"][0] == "zeynep@istanbulzemin.com"
        state_token = qs["state"][0]
        challenge = qs["code_challenge"][0]

        # Callback öncesi status pending ve Mehmet erişemez
        assert c_zeynep.get(f"/api/mail/google/oauth/status/{flow_id}").json()["status"] == "pending"
        assert c_mehmet.get(f"/api/mail/google/oauth/status/{flow_id}").status_code == 404

        # Google tarayıcı yönlendirmesi callback'e döner
        cb_resp = anon_client.get(
            "/api/mail/google/oauth/callback",
            params={"state": state_token, "code": "4/0Afake-auth-code"},
        )
        assert cb_resp.status_code == 200
        cb_html = cb_resp.text
        assert 'data-status="ok"' in cb_html
        assert 'data-email="zeynep@istanbulzemin.com"' in cb_html
        assert "/static/oauth_done.js" in cb_html
        # Strict CSP kontrolü: inline script, inline style= veya on*= olmamalı
        assert re.search(r"<script(?![^>]*\bsrc=)", cb_html, re.I) is None
        assert re.search(r"\sstyle\s*=", cb_html, re.I) is None
        assert re.search(r"\son[a-z]+\s*=", cb_html, re.I) is None

        # PKCE verifier doğrulaması
        assert len(captured_exchanges) == 1
        verifier = captured_exchanges[0]["code_verifier"]
        expected_challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        assert expected_challenge == challenge

        # Flow completed oldu ve Zeynep'in hesabı otomatik eklendi
        st_done = c_zeynep.get(f"/api/mail/google/oauth/status/{flow_id}").json()
        assert st_done["status"] == "completed"
        assert st_done["account"]["email_address"] == "zeynep@istanbulzemin.com"
        assert st_done["account"]["automation_mode"] == "auto_reply"

        z_accounts = c_zeynep.get("/api/mail/accounts").json()
        assert len(z_accounts) == 1
        assert z_accounts[0]["provider_type"] == "google_workspace_oauth"
        assert z_accounts[0]["credential_hints"]["has_oauth_refresh_token"] is True
        assert "1//0gFakeRefreshFromPopup" not in json.dumps(z_accounts)
        assert c_mehmet.get("/api/mail/accounts").json() == []

        # Aynı state tekrar kullanılamaz (replay koruması)
        replay = anon_client.get("/api/mail/google/oauth/callback", params={"state": state_token, "code": "4/0Afake-auth-code"})
        assert replay.status_code == 400
        assert 'data-status="error"' in replay.text

        # İkinci kez aynı e-postayla bağlanma yeni kopya açmaz, mevcut hesabı günceller
        start2 = c_zeynep.post("/api/mail/google/oauth/start", json={"automation_mode": "draft_approval"}).json()
        st2 = parse_qs(urlsplit(start2["auth_url"]).query)["state"][0]
        assert anon_client.get("/api/mail/google/oauth/callback", params={"state": st2, "code": "4/0Asecond"}).status_code == 200
        z_accounts2 = c_zeynep.get("/api/mail/accounts").json()
        assert len(z_accounts2) == 1
        assert z_accounts2[0]["automation_mode"] == "draft_approval"

        # Kullanıcı Google ekranında iptal ederse temiz error akışı döner
        start3 = c_zeynep.post("/api/mail/google/oauth/start", json={}).json()
        st3 = parse_qs(urlsplit(start3["auth_url"]).query)["state"][0]
        cb_err = anon_client.get("/api/mail/google/oauth/callback", params={"state": st3, "error": "access_denied"})
        assert cb_err.status_code == 400
        assert 'data-status="error"' in cb_err.text
        assert c_zeynep.get(f"/api/mail/google/oauth/status/{start3['flow_id']}").json()["status"] == "error"

        # Yönetici kurumsal kimliği silebilir (normal kullanıcı silemez)
        assert c_zeynep.delete("/api/mail/google/oauth/config").status_code == 403
        del_cfg = admin_client.delete("/api/mail/google/oauth/config")
        assert del_cfg.status_code == 200
        assert del_cfg.json()["configured"] is False
    finally:
        vm.close()


def test_draft_model_selection_persistence_and_confidentiality_override(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_models.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        acc_email = "modeltest@istanbulzemin.com"
        incoming_normal = parse_raw_email(
            _make_raw_mime(
                sender="Müşteri <musteri@example.com>",
                to=acc_email,
                subject="Zemin Etüdü Randevu Talebi",
                body_text="Sahada ölçüm randevusu planlamak istiyoruz.",
                message_id="<mdl-1@example.com>",
            ),
            external_uid="mdl-1",
            folder_role="inbox",
            account_email=acc_email,
        )
        incoming_conf = parse_raw_email(
            _make_raw_mime(
                sender="İç Mühendis <muhendis@example.com>",
                to=acc_email,
                subject="GİZLİ İhale Maliyet Dosyası Hakkında",
                body_text="Kuzey Marmara gizli ihale birim maliyet revizyonunu paylaşır mısınız?",
                message_id="<mdl-conf-2@example.com>",
            ),
            external_uid="mdl-conf-2",
            folder_role="inbox",
            account_email=acc_email,
        )
        _seed_doc(
            vm,
            archive_dir,
            filename="gizli_ihale_maliyet.txt",
            text="Kuzey Marmara gizli ihale birim maliyet revizyonu yalnızca kurum içi paylaşılır: 4.500 TL/m.",
            confidentiality=ConfidentialityLevel.CONFIDENTIAL,
            sha_tag="sha-conf-mail-1",
        )

        fake_conn = _FakeMailConnector({acc_email: [incoming_normal, incoming_conf]})
        vm.mail_vm.service.connector = fake_conn

        cloud_calls: list[Optional[str]] = []
        local_calls: list[Optional[str]] = []
        vm.engine.provider.cloud_readiness = lambda: {"ready": True, "active_backend": "gemini_rest_api", "gemini_model": "gemini-2.5-flash"}  # type: ignore[method-assign]

        def _fake_gemini(prompt: str, api_key: Optional[str] = None, model: Optional[str] = None) -> str:
            cloud_calls.append(model)
            return json.dumps(
                {
                    "needs_reply": True,
                    "confidence": 0.9,
                    "urgency": "normal",
                    "reason": "Randevu sorusu yanıtlanmalı.",
                    "subject": "Re: Zemin Etüdü Randevu Talebi",
                    "reply_body": "Bulut model ile oluşturulan yanıt.",
                }
            )

        def _fake_ollama(prompt: str, *, model: Optional[str] = None, think: Optional[bool] = None, **kw) -> str:
            local_calls.append(model)
            return json.dumps(
                {
                    "needs_reply": True,
                    "confidence": 0.87,
                    "urgency": "normal",
                    "reason": "Yerel model tarafından oluşturuldu.",
                    "subject": "Re: Yanıt",
                    "reply_body": "Yerel model ile oluşturulan yanıt.",
                }
            )

        vm.engine.provider.call_gemini_api = _fake_gemini  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = _fake_ollama  # type: ignore[method-assign]

        app = create_app(vm, enforce_auth=True)
        anon_client = TestClient(app)
        assert anon_client.get("/api/mail/model").status_code == 401
        assert anon_client.post("/api/mail/model", json={"draft_model": "local:qwen3:8b"}).status_code == 401

        admin_client = TestClient(app)
        assert admin_client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "zeynep@istanbulzemin.com", "full_name": "Zeynep", "password": "parola123"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "mehmet@istanbulzemin.com", "full_name": "Mehmet", "password": "parola123"}).status_code == 200

        c_zeynep = TestClient(app)
        assert c_zeynep.post("/api/auth/login", json={"email": "zeynep@istanbulzemin.com", "password": "parola123"}).status_code == 200
        c_mehmet = TestClient(app)
        assert c_mehmet.post("/api/auth/login", json={"email": "mehmet@istanbulzemin.com", "password": "parola123"}).status_code == 200

        # Kullanıcı model tercihi izole ve kalıcı olmalı
        set_res = c_zeynep.post("/api/mail/model", json={"draft_model": "cloud:gemini-2.5-pro"})
        assert set_res.status_code == 200
        assert set_res.json()["default_draft_model"] == "cloud:gemini-2.5-pro"
        assert c_zeynep.get("/api/mail/model").json()["default_draft_model"] == "cloud:gemini-2.5-pro"
        assert c_mehmet.get("/api/mail/model").json()["default_draft_model"] == ""

        acc = c_zeynep.post(
            "/api/mail/accounts",
            json={
                "provider_type": "gmail_app",
                "email_address": acc_email,
                "password": "app-password",
                "automation_mode": "draft_approval",
                "draft_model": "cloud:gemini-2.5-pro",
            },
        ).json()
        assert acc["draft_model"] == "cloud:gemini-2.5-pro"

        sync_res = c_zeynep.post(f"/api/mail/accounts/{acc['id']}/sync", json={"process_new": False})
        assert sync_res.status_code == 200
        msgs = {m["subject"]: m for m in c_zeynep.get("/api/mail/messages").json()}
        normal_id = msgs["Zemin Etüdü Randevu Talebi"]["id"]
        conf_id = msgs["GİZLİ İhale Maliyet Dosyası Hakkında"]["id"]

        # 1) Normal mailde seçilen bulut modeli (gemini-2.5-pro) kullanılmalı
        r1 = c_zeynep.post(f"/api/mail/messages/{normal_id}/draft", json={"draft_model": "cloud:gemini-2.5-pro"})
        assert r1.status_code == 200
        assert cloud_calls[-1] == "gemini-2.5-pro"
        assert r1.json()["draft"]["model_used"] == "gemini-2.5-pro"
        assert r1.json()["draft"]["provider_used"] == "cloud_gemini"

        # 2) Paylaşılan model seçildiğinde yanıt buluta gitmez.
        choice = _paired_mail_model(vm, "qwen3:14b")
        cloud_before = len(cloud_calls)
        r2 = c_zeynep.post(f"/api/mail/messages/{normal_id}/draft", json={"draft_model": choice})
        assert r2.status_code == 200
        assert len(cloud_calls) == cloud_before
        assert local_calls[-1] == choice
        assert r2.json()["draft"]["model_used"] == "E-posta test bilgisayarı"
        assert r2.json()["draft"]["provider_used"] == "shared_model"

        # 3) Gizli bir ileti, paylaşılan model açıkça seçilene kadar bekler.
        cloud_before_conf = len(cloud_calls)
        r3 = c_zeynep.post(f"/api/mail/messages/{conf_id}/draft", json={"draft_model": "cloud:gemini-2.5-pro"})
        assert r3.status_code == 200
        assert len(cloud_calls) == cloud_before_conf
        assert r3.json()["action"] == "model_unavailable"
        r4 = c_zeynep.post(f"/api/mail/messages/{conf_id}/draft", json={"draft_model": choice})
        assert r4.status_code == 200
        assert "paylaşılan" in r4.json()["draft"]["reasoning"].lower()
        assert r4.json()["draft"]["provider_used"] == "shared_model"
    finally:
        vm.close()


def test_failed_draft_retry_reply_to_sanitization_and_gmail_thread_fallback(tmp_path: Path, monkeypatch) -> None:
    from services.mail_connector import MailConnector, build_reply_mime_message

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_retry.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        acc_email = "onay@istanbulzemin.com"
        incoming_rt = parse_raw_email(
            _make_raw_mime(
                sender="Sekreterya <sekreter@musteri.com>",
                to=acc_email,
                subject="Saha Ölçüm Onayı",
                body_text="Ölçüm ekibinin yarınki saatini paylaşır mısınız?",
                message_id="<retry-rt-1@musteri.com>",
                extra_headers={"Reply-To": '"Ahmet Yılmaz" <Ahmet.Yanit@musteri.com>'},
            ),
            external_uid="retry-rt-1",
            folder_role="inbox",
            account_email=acc_email,
        )
        fake_conn = _FakeMailConnector({acc_email: [incoming_rt]})
        orig_send = fake_conn.send_reply
        fail_next = {"flag": True}

        def _flaky_send(**kwargs):
            if fail_next["flag"]:
                raise RuntimeError("Geçici SMTP / Gmail ağ hatası")
            return orig_send(**kwargs)

        fake_conn.send_reply = _flaky_send  # type: ignore[method-assign]
        vm.mail_vm.service.connector = fake_conn
        vm.engine.provider.cloud_readiness = lambda: {"ready": False}  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = lambda prompt, **kw: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.91,
                "urgency": "normal",
                "reason": "Randevu teyidi gerekli.",
                "subject": "Re: Saha Ölçüm Onayı",
                "reply_body": "Merhaba Ahmet Bey, ekibimiz yarın 09:30'da sahada olacaktır.",
            }
        )

        app = create_app(vm, enforce_auth=False)
        client = TestClient(app)

        acc = client.post(
            "/api/mail/accounts",
            json={
                "provider_type": "gmail_app",
                "email_address": acc_email,
                "password": "app-password",
                "automation_mode": "draft_approval",
            },
        ).json()
        assert client.post("/api/mail/model", json={"draft_model": _paired_mail_model(vm)}).status_code == 200
        assert client.post(f"/api/mail/accounts/{acc['id']}/sync", json={"process_new": True}).status_code == 200

        drafts = client.get("/api/mail/drafts").json()
        assert len(drafts) == 1
        d = drafts[0]
        # Reply-To display name soyularak yalın e-posta adresi alınmış olmalı
        assert d["recipient_email"] == "ahmet.yanit@musteri.com"

        # İlk onay gönderimi başarısız olduğunda taslak failed olur
        fail_resp = client.post(f"/api/mail/drafts/{d['id']}/approve", json={"body_text": "Düzenlenen metin"})
        assert fail_resp.status_code == 400
        failed_list = client.get("/api/mail/drafts", params={"status": "failed"}).json()
        assert len(failed_list) == 1
        assert "Geçici SMTP" in (failed_list[0].get("error_message") or "")

        # Ardından düzeltilmiş metinle yeniden onaylama çalışmalı (update_draft failed taslağı reddetmemeli)
        fail_next["flag"] = False
        retry_resp = client.post(
            f"/api/mail/drafts/{d['id']}/approve",
            json={"body_text": "Merhaba Ahmet Bey, güncellenen saat 10:00'dır.", "recipient_email": '"Ahmet" <ahmet.yanit@musteri.com>'},
        )
        assert retry_resp.status_code == 200
        sent_draft = retry_resp.json()
        assert sent_draft["status"] == "approved_sent"
        assert sent_draft["error_message"] is None
        assert sent_draft["recipient_email"] == "ahmet.yanit@musteri.com"
        assert fake_conn.sent_calls[-1]["recipient_email"] == "ahmet.yanit@musteri.com"

        # MIME oluşturucu satır sonu / display-name temizliği yapmalı
        mime_msg = build_reply_mime_message(
            sender_email=acc_email,
            sender_display_name="İstanbul\r\nZemin",
            to_emails=['"Ahmet" <ahmet.yanit@musteri.com>'],
            cc_emails=["ekip@istanbulzemin.com"],
            subject="Konu\r\nSatır",
            body_text="Gövde",
        )
        assert mime_msg["To"] == "ahmet.yanit@musteri.com"
        assert "\r" not in mime_msg["Subject"] and "\n" not in mime_msg["Subject"]

        # Gmail API threadId 404 döndürdüğünde threadId olmadan tekrar deneyip göndermeli
        posted_payloads: list[dict[str, Any]] = []

        class _FakeHttpxResp:
            def __init__(self, status_code: int, data: dict[str, Any]) -> None:
                self.status_code = status_code
                self._data = data
                self.text = json.dumps(data)

            def json(self) -> dict[str, Any]:
                return self._data

        class _FakeHttpxClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def __enter__(self) -> "_FakeHttpxClient":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def post(self, url: str, *, headers: Optional[dict[str, str]] = None, json: Optional[dict[str, Any]] = None) -> _FakeHttpxResp:
                payload = dict(json or {})
                posted_payloads.append(payload)
                if "threadId" in payload:
                    return _FakeHttpxResp(404, {"error": {"status": "NOT_FOUND", "message": "Requested entity was not found."}})
                return _FakeHttpxResp(200, {"id": "gmail-sent-999", "threadId": "thr-new"})

        monkeypatch.setattr("httpx.Client", _FakeHttpxClient)
        conn = MailConnector()
        gmail_res = conn.send_reply(
            provider_type="google_workspace_oauth",
            email_address=acc_email,
            display_name="Test",
            config={},
            credentials={
                "oauth_client_id": "cid",
                "oauth_client_secret": "csec",
                "oauth_refresh_token": "rtok",
                "oauth_access_token": "ya29.valid",
                "oauth_expires_at": 9999999999.0,
            },
            recipient_email="ahmet.yanit@musteri.com",
            subject="Re: Test",
            body_text="Merhaba",
            gmail_thread_id="stale-thread-id",
        )
        assert gmail_res["sent"] is True
        assert gmail_res["external_id"] == "gmail-sent-999"
        assert len(posted_payloads) == 2
        assert posted_payloads[0].get("threadId") == "stale-thread-id"
        assert "threadId" not in posted_payloads[1]
    finally:
        vm.close()


def test_shared_mailbox_routing_dedup_colleague_detection_and_prompt(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_shared_routing.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        captured_prompts: list[str] = []
        vm.engine.provider.cloud_readiness = lambda: {"ready": False}  # type: ignore[method-assign]

        def _fake_ollama(prompt: str, **kw) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "needs_reply": True,
                    "confidence": 0.9,
                    "urgency": "normal",
                    "reason": "Soru yanıtlanmalı.",
                    "subject": "Re: Kurumsal Yanıt",
                    "reply_body": "Merhaba, talebiniz işleme alınmıştır. Saygılarımızla.",
                }
            )

        vm.engine.provider.call_ollama_api = _fake_ollama  # type: ignore[method-assign]
        paired = _paired_mail_model(vm)

        # 1) parse_raw_email Delivered-To / X-Original-To / X-Forwarded-To yakalamalı
        parsed_fwd = parse_raw_email(
            _make_raw_mime(
                sender="Müşteri <musteri@ornek.com>",
                to="info@istanbulzemin.com",
                subject="Genel Zemin Etüdü Talebi",
                body_text="Merhaba, teklif talep ediyoruz.",
                message_id="<shared-general-1@ornek.com>",
                extra_headers={
                    "Delivered-To": "yakup@istanbulzemin.com",
                    "X-Original-To": "info@istanbulzemin.com",
                    "X-Forwarded-To": "yakup@istanbulzemin.com",
                },
            ),
            external_uid="gen-y-1",
            folder_role="inbox",
            account_email="yakup@istanbulzemin.com",
        )
        assert parsed_fwd["headers"]["delivered-to"] == "yakup@istanbulzemin.com"
        assert parsed_fwd["headers"]["x-original-to"] == "info@istanbulzemin.com"
        assert parsed_fwd["headers"]["x-forwarded-to"] == "yakup@istanbulzemin.com"

        fake_conn = _FakeMailConnector(
            {
                "enes@istanbulzemin.com": [],
                "yakup@istanbulzemin.com": [],
                "info@istanbulzemin.com": [],
            }
        )
        svc = MailAssistantService(vm.engine, connector=fake_conn)

        acc_enes = svc.save_account(
            "u_enes",
            {
                "provider_type": "gmail_app",
                "email_address": "enes@istanbulzemin.com",
                "display_name": "Enes Alkan",
                "password": "pw1",
                "automation_mode": "draft_approval",
                "is_shared": False,
                "draft_model": paired,
            },
        )
        acc_yakup = svc.save_account(
            "u_yakup",
            {
                "provider_type": "gmail_app",
                "email_address": "yakup@istanbulzemin.com",
                "display_name": "Yakup Alkan",
                "password": "pw2",
                "automation_mode": "draft_approval",
                "is_shared": False,
                "draft_model": paired,
            },
        )
        acc_info = svc.save_account(
            "u_admin",
            {
                "provider_type": "gmail_app",
                "email_address": "info@istanbulzemin.com",
                "display_name": "İstanbulzemin Info",
                "password": "pw3",
                "automation_mode": "draft_approval",
                "is_shared": True,
                "draft_model": paired,
            },
        )
        assert acc_enes["is_shared"] is False
        assert acc_enes["ignore_forwarded_shared"] is True
        assert acc_info["is_shared"] is True
        assert acc_info["ignore_forwarded_shared"] is False

        # Senaryo A: To: enes@ + info@ ve tüm kutulara düşmüş -> sadece enes@ taslak üretir, yakup@ ve info@ atlar
        raw_to_enes = _make_raw_mime(
            sender="Müşteri <m1@ornek.com>",
            to="enes@istanbulzemin.com, info@istanbulzemin.com",
            subject="Enes Bey Proje Dosyası",
            body_text="Detayları paylaşabilir misiniz?",
            message_id="<scen-a@ornek.com>",
        )
        for box in ("yakup@istanbulzemin.com", "info@istanbulzemin.com", "enes@istanbulzemin.com"):
            fake_conn.messages_by_email[box] = [
                parse_raw_email(raw_to_enes, external_uid="scen-a", folder_role="inbox", account_email=box)
            ]

        res_yakup_a = svc.sync_account_history(acc_yakup["id"], "u_yakup", process_new=True)
        res_info_a = svc.sync_account_history(acc_info["id"], "u_admin", process_new=True)
        res_enes_a = svc.sync_account_history(acc_enes["id"], "u_enes", process_new=True)
        assert res_yakup_a["process_result"]["draft_created"] == 0
        assert res_info_a["process_result"]["draft_created"] == 0
        assert res_enes_a["process_result"]["draft_created"] == 1
        assert svc.list_messages("u_yakup", account_id=acc_yakup["id"])[0]["triage_status"] == "skipped_colleague_addressed"
        assert svc.list_messages("u_admin", account_id=acc_info["id"])[0]["triage_status"] == "skipped_colleague_addressed"

        # Senaryo B: To: info@ ama gövde "Merhaba Enes Bey" -> yakup@ ve info@ atlar, enes@ taslak üretir
        raw_greet_enes = _make_raw_mime(
            sender="Müşteri <m2@ornek.com>",
            to="info@istanbulzemin.com",
            subject="Teklif Revizesi",
            body_text="Merhaba Enes Bey, güncel teklifi iletir misiniz?",
            message_id="<scen-b@ornek.com>",
        )
        for box in ("yakup@istanbulzemin.com", "info@istanbulzemin.com", "enes@istanbulzemin.com"):
            fake_conn.messages_by_email[box] = [
                parse_raw_email(raw_greet_enes, external_uid="scen-b", folder_role="inbox", account_email=box)
            ]

        svc.sync_account_history(acc_yakup["id"], "u_yakup", process_new=True)
        svc.sync_account_history(acc_info["id"], "u_admin", process_new=True)
        res_enes_b = svc.sync_account_history(acc_enes["id"], "u_enes", process_new=True)
        assert res_enes_b["process_result"]["draft_created"] == 1
        msg_yakup_b = [m for m in svc.list_messages("u_yakup", account_id=acc_yakup["id"]) if m["subject"] == "Teklif Revizesi"][0]
        msg_info_b = [m for m in svc.list_messages("u_admin", account_id=acc_info["id"]) if m["subject"] == "Teklif Revizesi"][0]
        assert msg_yakup_b["triage_status"] == "skipped_colleague_addressed"
        assert msg_info_b["triage_status"] == "skipped_colleague_addressed"

        # Senaryo B2: Ortak soyadı güvenliği ("Merhaba Alkan Bey" iki Alkan varken yanlışlıkla Enes'e yönlenmez -> info@ taslak üretir)
        raw_surname = _make_raw_mime(
            sender="Müşteri <m2b@ornek.com>",
            to="info@istanbulzemin.com",
            subject="Soyadı Güvenliği Testi",
            body_text="Merhaba Alkan Bey, randevu alabilir miyiz?",
            message_id="<scen-b2@ornek.com>",
        )
        for box in ("yakup@istanbulzemin.com", "info@istanbulzemin.com", "enes@istanbulzemin.com"):
            fake_conn.messages_by_email[box] = [
                parse_raw_email(raw_surname, external_uid="scen-b2", folder_role="inbox", account_email=box)
            ]
        svc.sync_account_history(acc_yakup["id"], "u_yakup", process_new=True)
        svc.sync_account_history(acc_enes["id"], "u_enes", process_new=True)
        res_info_b2 = svc.sync_account_history(acc_info["id"], "u_admin", process_new=True)
        assert res_info_b2["process_result"]["draft_created"] == 1
        msg_enes_b2 = [m for m in svc.list_messages("u_enes", account_id=acc_enes["id"]) if m["subject"] == "Soyadı Güvenliği Testi"][0]
        assert msg_enes_b2["triage_status"] == "skipped_shared_forward"

        # Senaryo C: Enes'in daha önce yanıtladığı yazışma dizisine (In-Reply-To) gelen cevap -> yakup@ ve info@ atlar, enes@ taslaklar
        sent_by_enes = parse_raw_email(
            _make_raw_mime(
                sender="Enes Alkan <enes@istanbulzemin.com>",
                to="m3@ornek.com",
                subject="Re: Sondaj Programı",
                body_text="Yarın sahadayız.",
                message_id="<enes-sent-thread-1@istanbulzemin.com>",
            ),
            external_uid="sent-enes-thr-1",
            folder_role="sent",
            account_email="enes@istanbulzemin.com",
        )
        raw_thread_reply = _make_raw_mime(
            sender="Müşteri <m3@ornek.com>",
            to="info@istanbulzemin.com",
            subject="Re: Sondaj Programı",
            body_text="Teşekkürler, saat kaçta?",
            message_id="<scen-c-reply@ornek.com>",
            extra_headers={
                "In-Reply-To": "<enes-sent-thread-1@istanbulzemin.com>",
                "References": "<enes-sent-thread-1@istanbulzemin.com>",
            },
        )
        fake_conn.messages_by_email["enes@istanbulzemin.com"] = [
            sent_by_enes,
            parse_raw_email(raw_thread_reply, external_uid="scen-c", folder_role="inbox", account_email="enes@istanbulzemin.com"),
        ]
        fake_conn.messages_by_email["yakup@istanbulzemin.com"] = [
            parse_raw_email(raw_thread_reply, external_uid="scen-c", folder_role="inbox", account_email="yakup@istanbulzemin.com")
        ]
        fake_conn.messages_by_email["info@istanbulzemin.com"] = [
            parse_raw_email(raw_thread_reply, external_uid="scen-c", folder_role="inbox", account_email="info@istanbulzemin.com")
        ]
        svc.sync_account_history(acc_enes["id"], "u_enes", process_new=False)
        svc.sync_account_history(acc_yakup["id"], "u_yakup", process_new=True)
        svc.sync_account_history(acc_info["id"], "u_admin", process_new=True)
        res_enes_c = svc.process_account_inbox(acc_enes["id"], "u_enes")
        assert res_enes_c["draft_created"] == 1
        assert [m for m in svc.list_messages("u_yakup", account_id=acc_yakup["id"]) if m["subject"] == "Re: Sondaj Programı"][0]["triage_status"] == "skipped_colleague_thread"
        assert [m for m in svc.list_messages("u_admin", account_id=acc_info["id"]) if m["subject"] == "Re: Sondaj Programı"][0]["triage_status"] == "skipped_colleague_thread"

        # Senaryo D & E: Genel info@ maili (ignore_forwarded_shared=False olsa bile Message-ID tekilleştirmesi çalışmalı + shared prompt kontrolü)
        svc.save_account(
            "u_yakup",
            {
                "id": acc_yakup["id"],
                "email_address": "yakup@istanbulzemin.com",
                "display_name": "Yakup Alkan",
                "provider_type": "gmail_app",
                "is_shared": False,
                "ignore_forwarded_shared": False,
            },
        )
        raw_general_info = _make_raw_mime(
            sender="Yeni Müşteri <yeni@musteri.com>",
            to="info@istanbulzemin.com",
            subject="Kurumsal Zemin Etüdü İsteği",
            body_text="Merhaba, Kadıköy parselimiz için fiyat teklifi rica ederiz.",
            message_id="<scen-de@musteri.com>",
            extra_headers={"X-Original-To": "info@istanbulzemin.com"},
        )
        fake_conn.messages_by_email["info@istanbulzemin.com"] = [
            parse_raw_email(raw_general_info, external_uid="scen-de", folder_role="inbox", account_email="info@istanbulzemin.com")
        ]
        fake_conn.messages_by_email["yakup@istanbulzemin.com"] = [
            parse_raw_email(raw_general_info, external_uid="scen-de", folder_role="inbox", account_email="yakup@istanbulzemin.com")
        ]
        captured_prompts.clear()
        res_info_de = svc.sync_account_history(acc_info["id"], "u_admin", process_new=True)
        assert res_info_de["process_result"]["draft_created"] == 1
        assert captured_prompts
        shared_prompt = captured_prompts[-1]
        assert "kurumsal ekip imzası" in shared_prompt
        assert "Alıcılar (To): info@istanbulzemin.com" in shared_prompt
        assert "Teslim / Yönlendirme: info@istanbulzemin.com" in shared_prompt
        assert "Kurum içi kayıtlı hesaplar:" in shared_prompt

        res_yakup_de = svc.sync_account_history(acc_yakup["id"], "u_yakup", process_new=True)
        assert res_yakup_de["process_result"]["draft_created"] == 0
        msg_yakup_de = [m for m in svc.list_messages("u_yakup", account_id=acc_yakup["id"]) if m["subject"] == "Kurumsal Zemin Etüdü İsteği"][0]
        assert msg_yakup_de["triage_status"] == "skipped_colleague_handled"
    finally:
        vm.close()


def test_shared_mailbox_multiuser_api_visibility_and_admin_guard(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_shared_api.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        fake_conn = _FakeMailConnector()
        vm.mail_vm.service.connector = fake_conn

        app = create_app(vm, enforce_auth=True)
        admin_client = TestClient(app)
        assert admin_client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "enes@istanbulzemin.com", "full_name": "Enes Alkan", "password": "parola123"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "yakup@istanbulzemin.com", "full_name": "Yakup Alkan", "password": "parola123"}).status_code == 200

        c_enes = TestClient(app)
        assert c_enes.post("/api/auth/login", json={"email": "enes@istanbulzemin.com", "password": "parola123"}).status_code == 200
        c_yakup = TestClient(app)
        assert c_yakup.post("/api/auth/login", json={"email": "yakup@istanbulzemin.com", "password": "parola123"}).status_code == 200

        paired = _paired_mail_model(vm)
        assert c_enes.post("/api/mail/model", json={"draft_model": paired}).status_code == 200
        assert c_yakup.post("/api/mail/model", json={"draft_model": paired}).status_code == 200

        acc_info = c_enes.post(
            "/api/mail/accounts",
            json={
                "provider_type": "gmail_app",
                "email_address": "info@istanbulzemin.com",
                "display_name": "İstanbulzemin Info",
                "password": "info-secret-pw",
                "automation_mode": "draft_approval",
                "is_shared": True,
                "draft_model": paired,
            },
        ).json()
        acc_enes = c_enes.post(
            "/api/mail/accounts",
            json={
                "provider_type": "gmail_app",
                "email_address": "enes@istanbulzemin.com",
                "display_name": "Enes Alkan",
                "password": "enes-secret-pw",
                "automation_mode": "draft_approval",
                "is_shared": False,
                "draft_model": paired,
            },
        ).json()
        acc_yakup = c_yakup.post(
            "/api/mail/accounts",
            json={
                "provider_type": "gmail_app",
                "email_address": "yakup@istanbulzemin.com",
                "display_name": "Yakup Alkan",
                "password": "yakup-secret-pw",
                "automation_mode": "draft_approval",
                "is_shared": False,
                "draft_model": paired,
            },
        ).json()

        fake_conn.messages_by_email["info@istanbulzemin.com"] = [
            parse_raw_email(
                _make_raw_mime(
                    sender="Kurum Müşterisi <musteri@kurum.com>",
                    to="info@istanbulzemin.com",
                    subject="Ortak Info Talebi",
                    body_text="Zemin etüdü teklifi istiyoruz.",
                    message_id="<shared-api-1@kurum.com>",
                ),
                external_uid="s-api-1",
                folder_role="inbox",
                account_email="info@istanbulzemin.com",
            )
        ]
        fake_conn.messages_by_email["enes@istanbulzemin.com"] = [
            parse_raw_email(
                _make_raw_mime(
                    sender="Özel Gönderen <ozel@kisi.com>",
                    to="enes@istanbulzemin.com",
                    subject="Enes Özel Maaş Konusu",
                    body_text="GIZLI_ENES_OZEL_BILGI_777",
                    message_id="<priv-enes-1@kisi.com>",
                ),
                external_uid="p-enes-1",
                folder_role="inbox",
                account_email="enes@istanbulzemin.com",
            )
        ]

        vm.engine.provider.cloud_readiness = lambda: {"ready": False}  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = lambda prompt, **kw: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.9,
                "urgency": "normal",
                "reason": "Kurumsal yanıt.",
                "subject": "Re: Ortak Info Talebi",
                "reply_body": "Merhaba, talebiniz alınmıştır. İstanbulzemin Ekibi",
            }
        )

        # Yakup ortak info@ hesabını görebilir ve tarayabilir, Enes'in özel hesabını göremez
        yakup_accs = c_yakup.get("/api/mail/accounts").json()
        yakup_acc_ids = {a["id"] for a in yakup_accs}
        assert acc_info["id"] in yakup_acc_ids
        assert acc_yakup["id"] in yakup_acc_ids
        assert acc_enes["id"] not in yakup_acc_ids
        info_from_yakup = [a for a in yakup_accs if a["id"] == acc_info["id"]][0]
        assert info_from_yakup["is_shared"] is True
        assert info_from_yakup["is_owner"] is False

        assert c_enes.post(f"/api/mail/accounts/{acc_enes['id']}/sync", json={"process_new": True}).status_code == 200
        assert c_yakup.post(f"/api/mail/accounts/{acc_info['id']}/sync", json={"process_new": True}).status_code == 200

        yakup_msgs = c_yakup.get("/api/mail/messages").json()
        assert any(m["subject"] == "Ortak Info Talebi" and m["account_is_shared"] is True for m in yakup_msgs)
        assert not any("Enes Özel" in m["subject"] for m in yakup_msgs)
        priv_hits = c_yakup.post("/api/mail/search", json={"query": "GIZLI_ENES_OZEL_BILGI_777"}).json()
        assert not any("Enes Özel" in (r.get("subject") or "") or "GIZLI_ENES_OZEL_BILGI_777" in (r.get("body_text") or "") for r in priv_hits)
        assert any(m["subject"] == "Ortak Info Talebi" for m in c_yakup.post("/api/mail/search", json={"query": "Ortak Info Talebi"}).json())

        yakup_drafts = c_yakup.get("/api/mail/drafts").json()
        assert len(yakup_drafts) == 1
        assert yakup_drafts[0]["account_is_shared"] is True
        info_draft_id = yakup_drafts[0]["id"]

        # Yakup, Enes'in özel hesabına erişemez (404), ortak info@ ayarlarını değiştiremez/silemez (403), ama ortak taslağı onaylayıp gönderebilir
        assert c_yakup.post(f"/api/mail/accounts/{acc_enes['id']}/test").status_code == 404
        assert c_yakup.post(
            "/api/mail/accounts",
            json={"id": acc_info["id"], "email_address": "info@istanbulzemin.com", "provider_type": "gmail_app", "is_shared": True},
        ).status_code == 403
        assert c_yakup.delete(f"/api/mail/accounts/{acc_info['id']}").status_code == 403

        approve_info = c_yakup.post(f"/api/mail/drafts/{info_draft_id}/approve", json={})
        assert approve_info.status_code == 200
        assert approve_info.json()["status"] == "approved_sent"

        # Yönetici ortak hesabı düzenleyebilir ve silebilir
        upd_admin = admin_client.post(
            "/api/mail/accounts",
            json={"id": acc_info["id"], "email_address": "info@istanbulzemin.com", "display_name": "İstanbulzemin Merkez", "provider_type": "gmail_app", "is_shared": True},
        )
        assert upd_admin.status_code == 200
        assert upd_admin.json()["display_name"] == "İstanbulzemin Merkez"
        assert admin_client.delete(f"/api/mail/accounts/{acc_info['id']}").status_code == 200
    finally:
        vm.close()


def test_admin_full_control_all_personal_mailboxes_tenders_and_style(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "mail_admin_full.db")
    try:
        _install_fast_deterministic_embeddings(vm)
        fake_conn = _FakeMailConnector()
        vm.mail_vm.service.connector = fake_conn

        app = create_app(vm, enforce_auth=True)
        admin_client = TestClient(app)
        assert admin_client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "enes@istanbulzemin.com", "full_name": "Enes Alkan", "password": "parola123"}).status_code == 200
        assert admin_client.post("/api/admin/users", json={"email": "yakup@istanbulzemin.com", "full_name": "Yakup Alkan", "password": "parola123"}).status_code == 200

        c_enes = TestClient(app)
        assert c_enes.post("/api/auth/login", json={"email": "enes@istanbulzemin.com", "password": "parola123"}).status_code == 200
        c_yakup = TestClient(app)
        assert c_yakup.post("/api/auth/login", json={"email": "yakup@istanbulzemin.com", "password": "parola123"}).status_code == 200

        paired = _paired_mail_model(vm)
        assert c_enes.post("/api/mail/model", json={"draft_model": paired}).status_code == 200

        acc_enes = c_enes.post(
            "/api/mail/accounts",
            json={
                "provider_type": "gmail_app",
                "email_address": "enes@istanbulzemin.com",
                "display_name": "Enes Alkan",
                "password": "enes-secret-pw",
                "automation_mode": "draft_approval",
                "is_shared": False,
                "draft_model": paired,
            },
        ).json()

        fake_conn.messages_by_email["enes@istanbulzemin.com"] = [
            parse_raw_email(
                _make_raw_mime(
                    sender="İhale Kurumu <ihale@belediye.gov.tr>",
                    to="enes@istanbulzemin.com",
                    subject="Zemin Etüdü İhale Teklif Talebi - Son Tarih 25.12.2026",
                    body_text="Sayın Enes Bey, 25.12.2026 tarihli ihale için birim fiyat teklifi bekliyoruz.",
                    message_id="<enes-ihale-1@belediye.gov.tr>",
                ),
                external_uid="e-1",
                folder_role="inbox",
                account_email="enes@istanbulzemin.com",
            ),
            parse_raw_email(
                _make_raw_mime(
                    sender="Enes Alkan <enes@istanbulzemin.com>",
                    to="musteri@ornek.com",
                    subject="Re: Önceki Teklif",
                    body_text="Merhaba Ahmet Bey,\n\nTeklifimiz ektedir.\n\nİyi çalışmalar,\nEnes Alkan",
                    message_id="<enes-sent-1@istanbulzemin.com>",
                ),
                external_uid="e-sent-1",
                folder_role="sent",
                account_email="enes@istanbulzemin.com",
            ),
        ]

        vm.engine.provider.cloud_readiness = lambda: {"ready": False}  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = lambda prompt, **kw: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.92,
                "urgency": "high",
                "reason": "İhale teklif talebi.",
                "subject": "Re: Zemin Etüdü İhale Teklif Talebi",
                "reply_body": "Merhaba, teklif hazırlığımızı paylaşıyoruz. Saygılarımızla",
            }
        )

        # Admin: başka kullanıcının kişisel hesabını overview ve accounts listesinde sahibiyle görür
        ov = admin_client.get("/api/mail/overview").json()
        assert ov["account_count"] >= 1
        accs = admin_client.get("/api/mail/accounts").json()
        enes_from_admin = next(a for a in accs if a["id"] == acc_enes["id"])
        assert enes_from_admin["is_owner"] is False
        assert enes_from_admin["owner_display_name"] == "Enes Alkan"

        # Bağlantı testi, tarama ve değerlendirme admin tarafından yapılabilir; Yakup yapamaz (404)
        assert c_yakup.post(f"/api/mail/accounts/{acc_enes['id']}/test").status_code == 404
        assert c_yakup.post(f"/api/mail/accounts/{acc_enes['id']}/sync", json={"process_new": False}).status_code == 404
        assert admin_client.post(f"/api/mail/accounts/{acc_enes['id']}/test").status_code == 200
        assert admin_client.post(f"/api/mail/accounts/{acc_enes['id']}/sync", json={"process_new": True}).status_code == 200
        assert admin_client.post(f"/api/mail/accounts/{acc_enes['id']}/process").status_code == 200

        # Mesajlar, bellek arama ve İhale Radarı admine açık, Yakup'a kapalı
        msgs_admin = admin_client.get(f"/api/mail/messages?account_id={acc_enes['id']}").json()
        assert len(msgs_admin) == 2
        inbox_msg = next(m for m in msgs_admin if m["folder_role"] == "inbox")
        assert c_yakup.post(f"/api/mail/messages/{inbox_msg['id']}/draft", json={}).status_code == 404
        assert any("İhale" in (r.get("subject") or "") for r in admin_client.post("/api/mail/search", json={"query": "ihale"}).json())
        assert c_yakup.post("/api/mail/search", json={"query": "ihale"}).json() == []

        radar_scan = admin_client.post("/api/mail/tenders/scan", json={"account_id": acc_enes["id"], "force": True})
        assert radar_scan.status_code == 200
        tenders_admin = admin_client.get(f"/api/mail/tenders?account_id={acc_enes['id']}").json()
        assert len(tenders_admin["items"]) >= 1
        tid = tenders_admin["items"][0]["id"]
        assert c_yakup.patch(f"/api/mail/tenders/{tid}", json={"manual_status": "submitted"}).status_code == 404
        assert admin_client.patch(f"/api/mail/tenders/{tid}", json={"manual_status": "submitted", "notes": "Admin onayladı"}).status_code == 200

        # Taslak üretimi, düzenleme, onay/gönderme ve reddetme
        drafts = admin_client.get(f"/api/mail/drafts?account_id={acc_enes['id']}").json()
        assert len(drafts) >= 1
        d1_id = drafts[0]["id"]
        assert c_yakup.put(f"/api/mail/drafts/{d1_id}", json={"subject": "Hack"}).status_code == 404
        assert admin_client.put(f"/api/mail/drafts/{d1_id}", json={"body_text": "Yönetici düzenlediği yanıt"}).status_code == 200
        assert admin_client.post(f"/api/mail/drafts/{d1_id}/approve", json={}).json()["status"] == "approved_sent"

        gen2 = admin_client.post(f"/api/mail/messages/{inbox_msg['id']}/draft", json={})
        assert gen2.status_code == 200
        d2_id = gen2.json()["draft"]["id"]
        assert admin_client.delete(f"/api/mail/drafts/{d2_id}").status_code == 200

        # Üslup profili: okuma, güncelleme, analiz, örnek/kural CRUD, talimat ve geri bildirim
        assert c_yakup.get(f"/api/mail/accounts/{acc_enes['id']}/style-profile").status_code == 404
        assert admin_client.get(f"/api/mail/accounts/{acc_enes['id']}/style-profile").status_code == 200
        assert admin_client.put(f"/api/mail/accounts/{acc_enes['id']}/style-profile", json={"tone_notes": "Admin üslup notu"}).status_code == 200
        assert admin_client.post(f"/api/mail/accounts/{acc_enes['id']}/style-profile/analyze", json={"use_llm": False}).status_code == 200
        ex = admin_client.post(f"/api/mail/accounts/{acc_enes['id']}/style-profile/examples", json={"text": "Sayın Yetkili,\nTalebiniz incelenmiştir.", "label": "Resmi"}).json()
        ex_id = ex["pinned_example_items"][0]["id"]
        assert admin_client.put(f"/api/mail/accounts/{acc_enes['id']}/style-profile/examples/{ex_id}", json={"text": "Sayın İlgili,\nGüncel örnek."}).status_code == 200
        assert admin_client.delete(f"/api/mail/accounts/{acc_enes['id']}/style-profile/examples/{ex_id}").status_code == 200
        ru = admin_client.post(f"/api/mail/accounts/{acc_enes['id']}/style-profile/rules", json={"rule": "Kısa ve net cümleler kur."}).json()
        r_id = ru["learned_rules"][0]["id"]
        assert admin_client.put(f"/api/mail/accounts/{acc_enes['id']}/style-profile/rules/{r_id}", json={"rule": "En fazla 3 paragraf yaz."}).status_code == 200
        assert admin_client.post(f"/api/mail/accounts/{acc_enes['id']}/style-profile/instruct", json={"instruction": "Saygılarımla ile bitir."}).status_code == 200
        assert admin_client.delete(f"/api/mail/accounts/{acc_enes['id']}/style-profile/rules/{r_id}").status_code == 200
        assert admin_client.get(f"/api/mail/accounts/{acc_enes['id']}/style-profile/feedback").status_code == 200

        # Admin yabancı hesabı güncelleyip silebilir
        assert admin_client.post(
            "/api/mail/accounts",
            json={"id": acc_enes["id"], "email_address": "enes@istanbulzemin.com", "display_name": "Enes (Admin Güncelledi)", "provider_type": "gmail_app", "is_shared": False},
        ).status_code == 200
        assert admin_client.delete(f"/api/mail/accounts/{acc_enes['id']}").status_code == 200
    finally:
        vm.close()




