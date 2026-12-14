"""İstanbulzemin AI — Mail Ekleri, Drive Bağlantı İnceleme, Belge Üretimi, İmza Görseli ve .EML Testleri."""

from __future__ import annotations

import base64
import email
import json
import os
from io import BytesIO
from pathlib import Path
from typing import Any, Optional, Sequence

import httpx
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from models.schemas import ConfidentialityLevel
from services.mail_attachment_drive_service import MailAttachmentDriveService, classify_mail_url
from services.mail_assistant_service import LEGACY_OWNER_USER_ID
from services.mail_connector import MailConnector, parse_raw_email
from tests._mock_model_helpers import install_offline_mock_provider
from tests.test_mail_assistant import (
    _FakeMailConnector,
    _install_fast_deterministic_embeddings,
    _make_raw_mime,
    _seed_doc,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    b"\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00\x02\x00\x01\xe2!\xbc3"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _RichFakeMailConnector(_FakeMailConnector):
    """body_html, inline_images ve attachments alanlarını da kaydeden sahte mail bağlayıcısı."""

    def __init__(
        self,
        messages_by_email: Optional[dict[str, list[dict[str, Any]]]] = None,
        raw_by_uid: Optional[dict[str, bytes]] = None,
    ) -> None:
        super().__init__(messages_by_email)
        self.raw_by_uid = raw_by_uid or {}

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
        body_html: Optional[str] = None,
        inline_images: Sequence[dict[str, Any]] = (),
        attachments: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        res = super().send_reply(
            provider_type=provider_type,
            email_address=email_address,
            display_name=display_name,
            config=config,
            credentials=credentials,
            recipient_email=recipient_email,
            subject=subject,
            body_text=body_text,
            cc_emails=cc_emails,
            in_reply_to=in_reply_to,
            references_header=references_header,
            gmail_thread_id=gmail_thread_id,
        )
        self.sent_calls[-1]["body_html"] = body_html
        self.sent_calls[-1]["inline_images"] = list(inline_images or [])
        self.sent_calls[-1]["attachments"] = list(attachments or [])
        return res

    def fetch_raw_message(self, **kwargs: Any) -> bytes:
        uid = str(kwargs.get("external_uid") or "")
        if uid in self.raw_by_uid:
            return self.raw_by_uid[uid]
        return super().fetch_raw_message(**kwargs)


def _setup_account(svc: Any, owner_id: str, email_addr: str = "teklif@istanbulzemin.com", *, automation_mode: str = "draft_approval", is_shared: bool = False) -> dict[str, Any]:
    return svc.save_account(
        owner_id,
        {
            "provider_type": "imap_smtp",
            "email_address": email_addr,
            "display_name": "İstanbulzemin Teklif",
            "password": "secret-pass",
            "imap_host": "imap.example.com",
            "smtp_host": "smtp.example.com",
            "automation_mode": automation_mode,
            "is_shared": is_shared,
        },
    )


def _make_xlsx_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_urls_drive_inspection_ssrf_and_auto_reply_block(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "drive_inspect.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)

    # 1) URL sınıflandırma kontrolleri
    assert classify_mail_url("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view?usp=sharing")["kind"] == "google_drive_file"
    assert classify_mail_url("https://docs.google.com/document/d/2XyZ_1234567890abcd/edit")["kind"] == "google_doc"
    assert classify_mail_url("https://docs.google.com/spreadsheets/d/3Sheet_1234567890ab/edit")["kind"] == "google_sheet"
    assert classify_mail_url("https://drive.google.com/drive/folders/4Folder_1234567890ab")["kind"] == "google_drive_folder"

    # 2) Sahte HTTP taşıyıcı (Google Drive confirm formu, Docs DOCX->PDF fallback, Sheets XLSX, 403 özel link)
    xlsx_bytes = _make_xlsx_bytes(["Kalem", "Metraj", "Birim Fiyat"], [["Fore Kazık Q80", "240 m", "4.200 TL"]])
    docx_buf = BytesIO()
    d = DocxDocument()
    d.add_paragraph("Saha zemin raporu özeti: Kayalık birim 14.5 metrede başlamaktadır.")
    d.save(docx_buf)
    docx_bytes = docx_buf.getvalue()

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "drive.google.com/uc" in url and "id=FILEPUBLIC12345" in url:
            if "confirm=t" not in url:
                html_form = (
                    '<html><body><form id="download-form" action="https://drive.google.com/uc" method="get">'
                    '<input type="hidden" name="id" value="FILEPUBLIC12345">'
                    '<input type="hidden" name="export" value="download">'
                    '<input type="hidden" name="confirm" value="t">'
                    "</form></body></html>"
                )
                return httpx.Response(200, text=html_form, headers={"content-type": "text/html; charset=utf-8"})
            return httpx.Response(
                200,
                content="Teknik şartname gereği minimum beton sınıfı C30/37 olacaktır.".encode("utf-8"),
                headers={
                    "content-type": "text/plain; charset=utf-8",
                    "content-disposition": 'attachment; filename="sartname_notu.txt"',
                },
            )
        if "docs.google.com/document/d/DOCXOK123456/export?format=docx" in url:
            return httpx.Response(
                200,
                content=docx_bytes,
                headers={
                    "content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "content-disposition": 'attachment; filename="zemin_notu.docx"',
                },
            )
        if "docs.google.com/spreadsheets/d/SHEETPUBLIC123/export?format=xlsx" in url:
            return httpx.Response(
                200,
                content=xlsx_bytes,
                headers={
                    "content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "content-disposition": 'attachment; filename="kesif_tablosu.xlsx"',
                },
            )
        if "drive.google.com/uc" in url and "id=PRIVATE123456" in url:
            return httpx.Response(403, text="<html><title>Sign in - Google</title>You need access</html>", headers={"content-type": "text/html"})
        if "drive.google.com/drive/folders/FOLDERPUBLIC12" in url:
            return httpx.Response(200, text="<html><title>Kayaşehir Proje Klasörü - Google Drive</title></html>", headers={"content-type": "text/html"})
        return httpx.Response(404, text="Not Found")

    transport = httpx.MockTransport(_mock_handler)
    drive_svc = MailAttachmentDriveService(
        vm.engine,
        http_client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
    )

    try:
        # SSRF koruması: yerel / metadata IP'lerine istek kesinlikle reddedilir
        ssrf_local = drive_svc.inspect_link_item({"url": "http://127.0.0.1/gizli.pdf", "kind": "direct_document", "download_url": "http://127.0.0.1/gizli.pdf", "default_ext": ".pdf"})
        assert ssrf_local["status"] == "error"
        ssrf_meta = drive_svc.inspect_link_item({"url": "http://169.254.169.254/latest.txt", "kind": "direct_document", "download_url": "http://169.254.169.254/latest.txt", "default_ext": ".txt"})
        assert ssrf_meta["status"] == "error"

        svc = vm.mail_vm.service
        svc.attachment_service = drive_svc

        acc = _setup_account(svc, LEGACY_OWNER_USER_ID, automation_mode="auto_reply")

        # HTML gövdedeki <a href> bağlantıları ve gövde linkleri çıkarılıyor mu?
        raw_in = _make_raw_mime(
            sender="Müşteri <musteri@firma.com>",
            to="teklif@istanbulzemin.com",
            subject="Kayaşehir Fore Kazık Dosyaları",
            body_html=(
                "<p>Merhaba,</p>"
                '<p>Şartname notu için <a href="https://drive.google.com/file/d/FILEPUBLIC12345/view?usp=sharing">buraya</a>, '
                'metraj için <a href="https://docs.google.com/spreadsheets/d/SHEETPUBLIC123/edit">tabloya</a> ve '
                'özet için <a href="https://docs.google.com/document/d/DOCXOK123456/edit">dokümana</a> bakabilirsiniz.</p>'
                '<p>Özel dosya: https://drive.google.com/file/d/PRIVATE123456/view '
                'Klasör: https://drive.google.com/drive/folders/FOLDERPUBLIC12</p>'
            ),
            message_id="<drive-in-1@firma.com>",
        )
        parsed = parse_raw_email(
            raw_in,
            external_uid="drive-u1",
            folder_role="inbox",
            folder_name="INBOX",
            account_email="teklif@istanbulzemin.com",
        )
        urls = parsed["headers"].get("extracted_urls") or []
        assert any("FILEPUBLIC12345" in u for u in urls)
        assert any("SHEETPUBLIC123" in u for u in urls)

        captured_prompts: list[str] = []

        def _mock_gemini(prompt: str, **kwargs: Any) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "needs_reply": True,
                    "confidence": 0.94,
                    "urgency": "normal",
                    "reason": "Herkese açık Drive ekleri okundu ancak özel erişimli bağlantı olduğu için onay bekliyor.",
                    "subject": "Re: Kayaşehir Fore Kazık Dosyaları",
                    "reply_body": "Merhaba,\n\nİlettiğiniz dokümanlardaki C30/37 beton sınıfı ve 240 m fore kazık kalemi incelendi; özel erişimli dosya için erişim izni paylaşmanızı rica ederiz.",
                }
            )

        vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
        vm.engine.provider.call_gemini_api = _mock_gemini  # type: ignore[method-assign]

        conn = _RichFakeMailConnector({"teklif@istanbulzemin.com": [parsed]})
        svc.connector = conn
        sync_res = svc.sync_account_history(acc["id"], LEGACY_OWNER_USER_ID, process_new=True)
        assert sync_res["process_result"]["draft_created"] == 1
        # requires_auth bağlantısı olduğu için auto_reply otomatik GÖNDERMEMELİ
        assert sync_res["process_result"]["auto_sent"] == 0
        assert len(conn.sent_calls) == 0

        # Prompt içinde Drive içerikleri yer almalı
        assert captured_prompts
        p_txt = captured_prompts[0]
        assert "C30/37" in p_txt
        assert "Fore Kazık Q80" in p_txt
        assert "14.5" in p_txt

        # HTTP endpoint üzerinden önbellek / yeniden inceleme doğrula
        app = create_app(vm, enforce_auth=False)
        client = TestClient(app)
        msgs = client.get(f"/api/mail/messages?account_id={acc['id']}&folder_role=inbox").json()
        assert len(msgs) == 1
        assert len(msgs[0]["link_insights"]) >= 4
        statuses = {item["file_id"]: item["status"] for item in msgs[0]["link_insights"]}
        assert statuses.get("FILEPUBLIC12345") == "ok"
        assert statuses.get("SHEETPUBLIC123") == "ok"
        assert statuses.get("DOCXOK123456") == "ok"
        assert statuses.get("PRIVATE123456") == "requires_auth"
        assert statuses.get("FOLDERPUBLIC12") == "folder_link"

        insp_resp = client.post(f"/api/mail/messages/{msgs[0]['id']}/inspect", json={"force": False})
        assert insp_resp.status_code == 200
        assert len(insp_resp.json()["link_insights"]) == len(msgs[0]["link_insights"])
    finally:
        vm.close()


def test_smart_attachment_plan_confidential_block_and_attachment_endpoints(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "smart_attach.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)

    try:
        # 1) İki arşiv belgesi tohumla: biri gizli (CONFIDENTIAL), biri standart (PUBLIC)
        conf_doc_id = _seed_doc(
            vm,
            archive_dir,
            filename="gizli_maliyet_cetveli.txt",
            text="PROJE_X123 Gizli İç Maliyet Analizi: Mobilizasyon bedeli 185.000 TL.",
            confidentiality=ConfidentialityLevel.CONFIDENTIAL,
            sha_tag="sha-conf-x123",
        )
        unmatched_doc_id = _seed_doc(
            vm,
            archive_dir,
            filename="baska_dosya_alakasiz.txt",
            text="Tamamen ilgisiz iç bordro bilgisi.",
            confidentiality=ConfidentialityLevel.INTERNAL,
            sha_tag="sha-other-999",
        )

        svc = vm.mail_vm.service
        acc = _setup_account(svc, LEGACY_OWNER_USER_ID, automation_mode="auto_reply")

        raw_msg = _make_raw_mime(
            sender="Teklif İsteyen <talep@ornek.com>",
            to="teklif@istanbulzemin.com",
            subject="PROJE_X123 Fore Kazık Maliyet Talebi",
            body_text="PROJE_X123 kapsamındaki maliyet cetvelinizi paylaşır mısınız?",
            message_id="<proj-x123@ornek.com>",
        )
        parsed = parse_raw_email(
            raw_msg,
            external_uid="u-x123",
            folder_role="inbox",
            folder_name="INBOX",
            account_email="teklif@istanbulzemin.com",
        )
        conn = _RichFakeMailConnector({"teklif@istanbulzemin.com": [parsed]})
        svc.connector = conn

        # Model, gizli arşiv belgesini attachment_plan ile seçiyor (ancak dosya adını reply_body'de sızdırmıyor)
        call_counter = {"n": 0}

        def _mock_model(prompt: str, **kwargs: Any) -> str:
            call_counter["n"] += 1
            if call_counter["n"] == 1:
                return json.dumps(
                    {
                        "needs_reply": True,
                        "confidence": 0.91,
                        "urgency": "normal",
                        "reason": "İlgili belge ek olarak planlandı.",
                        "subject": "Re: PROJE_X123 Fore Kazık Maliyet Talebi",
                        "reply_body": "Merhaba,\n\nTalep ettiğiniz proje çalışması taslak ekinde yer almaktadır.",
                        "attachment_plan": {
                            "action": "attach_archive",
                            "archive_doc_id": conf_doc_id,
                            "filename": "proje_x123_ozeti.txt",
                            "reason": "Talep edilen proje dokümanı eklendi.",
                        },
                    }
                )
            # 2. çağrı (yeniden üret): bu kez XLSX üret + bilinmeyen doc_id'yi atla senaryosu yerine generate_file
            return json.dumps(
                {
                    "needs_reply": True,
                    "confidence": 0.90,
                    "urgency": "normal",
                    "reason": "Özet Excel tablosu oluşturuldu.",
                    "subject": "Re: PROJE_X123 Fore Kazık Maliyet Talebi",
                    "reply_body": "Merhaba,\n\nGüncel metraj tablosu ekte sunulmuştur.",
                    "attachment_plan": {
                        "action": "generate_file",
                        "file_type": "xlsx",
                        "title": "PROJE_X123 Teklif Tablosu",
                        "filename": "proje_x123_teklif",
                        "headers": ["Kalem", "Birim", "Miktar"],
                        "rows": [["Fore Kazık", "m", 120]],
                        "reason": "Tablo oluşturuldu.",
                    },
                }
            )

        # Shared model kaydet ki force_local=has_confidential durumunda çalıştırılabilsin
        vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
        vm.engine.provider.call_gemini_api = _mock_model  # type: ignore[method-assign]
        vm.engine.provider.call_ollama_api = _mock_model  # type: ignore[method-assign]
        item = vm.engine.shared_models.register("Test Makinesi", "qwen3:8b")
        vm.engine.shared_models.poll(item["id"], item["token"], "qwen3:8b")
        svc.set_draft_model_preference(LEGACY_OWNER_USER_ID, f"shared:{item['id']}")

        res = svc.sync_account_history(acc["id"], LEGACY_OWNER_USER_ID, process_new=True)
        # CONFIDENTIAL arşiv eki eklenince auto_reply otomatik gönderim ENGELLENMELİ!
        assert res["process_result"]["auto_sent"] == 0
        assert res["process_result"]["draft_created"] == 1
        assert len(conn.sent_calls) == 0

        app = create_app(vm, enforce_auth=False)
        client = TestClient(app)

        drafts = client.get(f"/api/mail/drafts?account_id={acc['id']}").json()
        assert len(drafts) == 1
        draft = drafts[0]
        assert len(draft["attachments"]) == 1
        assert draft["attachments"][0]["source"] == "archive"
        assert draft["attachments"][0]["requires_review"] is True
        assert draft["attachments"][0]["filename"] == "proje_x123_ozeti.txt"

        # 2) Kullanıcı manuel dosya yüklesin -> taslak yeniden üretilince manuel yükleme korunmalı, AI eki güncellenmeli
        up_resp = client.post(
            f"/api/mail/drafts/{draft['id']}/attachments/upload",
            json={
                "file_name": "musteri_imzali_not.txt",
                "mime_type": "text/plain",
                "content_base64": base64.b64encode(b"Manuel kullanici eki").decode("ascii"),
                "reason": "Kullanıcı yükledi",
            },
        )
        assert up_resp.status_code == 200
        assert len(up_resp.json()["attachments"]) == 2

        regen = client.post(f"/api/mail/messages/{draft['source_message_id']}/draft", json={})
        assert regen.status_code == 200
        regen_atts = regen.json()["draft"]["attachments"]
        sources = [a["source"] for a in regen_atts]
        assert "upload" in sources
        assert "ai_generated" in sources
        assert "archive" not in sources  # önceki AI arşiv eki temizlendi
        xlsx_att = next(a for a in regen_atts if a["source"] == "ai_generated")
        assert xlsx_att["filename"].endswith(".xlsx")
        dl_xlsx = client.get(xlsx_att["download_url"])
        assert dl_xlsx.status_code == 200
        wb = load_workbook(BytesIO(dl_xlsx.content))
        assert "PROJE_X123 Teklif Tablosu" in str(wb.active["A1"].value)

        # 3) PDF, DOCX üretim uç noktaları ve Arşiv arama + ekleme
        gen_pdf = client.post(
            f"/api/mail/drafts/{draft['id']}/attachments/generate",
            json={"file_type": "pdf", "title": "Resmi Bilgi Notu", "content_markdown": "## Özet\nTest paragrafı."},
        )
        assert gen_pdf.status_code == 200
        pdf_att = gen_pdf.json()["attachments"][-1]
        assert client.get(pdf_att["download_url"]).content.startswith(b"%PDF")

        gen_docx = client.post(
            f"/api/mail/drafts/{draft['id']}/attachments/generate",
            json={"file_type": "docx", "title": "Word Özeti", "content_markdown": "Madde 1\n\n| A | B |\n|---|---|\n| 1 | 2 |"},
        )
        assert gen_docx.status_code == 200
        docx_att = gen_docx.json()["attachments"][-1]
        doc_read = DocxDocument(BytesIO(client.get(docx_att["download_url"]).content))
        assert any("Word Özeti" in p.text for p in doc_read.paragraphs)

        arch_list = client.get("/api/mail/archive-search?q=baska_dosya").json()
        assert any(int(x["doc_id"]) == unmatched_doc_id for x in arch_list)
        arch_add = client.post(
            f"/api/mail/drafts/{draft['id']}/attachments/archive",
            json={"doc_id": unmatched_doc_id, "reason": "Kullanıcı arşivden seçti"},
        )
        assert arch_add.status_code == 200
        added_arch = arch_add.json()["attachments"][-1]
        assert added_arch["doc_id"] == unmatched_doc_id

        # Ek silme
        del_resp = client.delete(f"/api/mail/drafts/{draft['id']}/attachments/{added_arch['id']}")
        assert del_resp.status_code == 200
        assert all(a["id"] != added_arch["id"] for a in del_resp.json()["attachments"])

        # Doğrudan onayla ve gönder -> ekler send_reply'e iletilmeli
        app_resp = client.post(f"/api/mail/drafts/{draft['id']}/approve", json={})
        assert app_resp.status_code == 200
        assert len(conn.sent_calls) == 1
        sent_atts = conn.sent_calls[0]["attachments"]
        assert len(sent_atts) >= 4
        assert any(a["filename"].endswith(".xlsx") for a in sent_atts)
    finally:
        vm.close()


def test_signature_image_cid_mime_eml_open_client_and_permissions(tmp_path: Path, monkeypatch: Any) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "sig_eml.db")
    install_offline_mock_provider(vm)
    _install_fast_deterministic_embeddings(vm)

    try:
        admin_user = next(u for u in vm.auth_service.list_users() if u["email"] == "admin@istanbulzemin.com")
        vm.auth_service.create_user("standart@istanbulzemin.com", "Standart Kullanıcı", "12345678")
        admin_id = str(admin_user["id"])

        svc = vm.mail_vm.service
        acc = _setup_account(svc, admin_id, email_addr="admin.mail@istanbulzemin.com", is_shared=False)
        shared_acc = _setup_account(svc, admin_id, email_addr="ortak@istanbulzemin.com", is_shared=True)

        raw_in = _make_raw_mime(
            sender="Mühendis Can <can@partner.com>",
            to="admin.mail@istanbulzemin.com",
            subject="Zemin Sondaj Raporu",
            body_text="Rapor taslağını iletebilir misiniz?",
            message_id="<orig-sondaj-1@partner.com>",
            references="<thread-0@partner.com>",
        )
        parsed = parse_raw_email(
            raw_in,
            external_uid="sig-u1",
            folder_role="inbox",
            folder_name="INBOX",
            account_email="admin.mail@istanbulzemin.com",
        )
        conn = _RichFakeMailConnector({"admin.mail@istanbulzemin.com": [parsed]})
        svc.connector = conn
        svc.sync_account_history(acc["id"], admin_id, process_new=False)

        vm.engine.provider.cloud_readiness = lambda: {"ready": True, "backend": "gemini_rest_api"}  # type: ignore[method-assign]
        vm.engine.provider.call_gemini_api = lambda *a, **k: json.dumps(  # type: ignore[method-assign]
            {
                "needs_reply": True,
                "confidence": 0.95,
                "urgency": "normal",
                "reason": "Rapor talebi yanıtlandı.",
                "subject": "Re: Zemin Sondaj Raporu",
                "reply_body": "Merhaba Can Bey,\n\nİlgili notunuz ekte sunulmuştur.",
            }
        )
        msgs = svc.list_messages(admin_id, account_id=acc["id"], folder_role="inbox", is_admin=True)
        draft_res = svc.evaluate_and_draft_message(acc["id"], msgs[0]["id"], admin_id, force=True, is_admin=True)
        draft_id = draft_res["draft"]["id"]

        app = create_app(vm, enforce_auth=True)
        c_admin = TestClient(app)
        assert c_admin.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        c_std = TestClient(app)
        assert c_std.post("/api/auth/login", json={"email": "standart@istanbulzemin.com", "password": "12345678"}).status_code == 200

        # 1) Geçersiz / boş / >2MB imza görseli reddedilmeli
        bad_img = c_admin.post(
            f"/api/mail/accounts/{acc['id']}/signature-image",
            json={"file_name": "sahte.png", "content_base64": base64.b64encode(b"NOTAPNG").decode("ascii")},
        )
        assert bad_img.status_code == 400
        too_big = c_admin.post(
            f"/api/mail/accounts/{acc['id']}/signature-image",
            json={"file_name": "buyuk.png", "content_base64": base64.b64encode(_TINY_PNG + b"0" * (2 * 1024 * 1024 + 10)).decode("ascii")},
        )
        assert too_big.status_code == 400

        # 2) Kişisel hesapta başka kullanıcı erişememeli (404), ortak hesapta yönetim yetkisi olmamalı (403)
        b64_png = base64.b64encode(_TINY_PNG).decode("ascii")
        assert c_std.post(f"/api/mail/accounts/{acc['id']}/signature-image", json={"file_name": "imza.png", "content_base64": b64_png}).status_code == 404
        assert c_std.get(f"/api/mail/drafts/{draft_id}/eml").status_code == 404
        assert c_std.post(f"/api/mail/drafts/{draft_id}/open-client").status_code == 404
        assert c_std.post(f"/api/mail/messages/{msgs[0]['id']}/inspect", json={}).status_code == 404
        assert c_std.post(f"/api/mail/accounts/{shared_acc['id']}/signature-image", json={"file_name": "imza.png", "content_base64": b64_png}).status_code == 403
        assert c_std.delete(f"/api/mail/accounts/{shared_acc['id']}/signature-image").status_code == 403

        # 3) Admin imza görselini yükler, okur
        up_sig = c_admin.post(
            f"/api/mail/accounts/{acc['id']}/signature-image",
            json={"file_name": "kurumsal_imza.png", "content_base64": b64_png},
        )
        assert up_sig.status_code == 200
        assert up_sig.json()["has_signature_image"] is True

        get_sig = c_admin.get(f"/api/mail/accounts/{acc['id']}/signature-image")
        assert get_sig.status_code == 200
        assert get_sig.content == _TINY_PNG

        # 4) Taslağa ek dosya ekle, Cc ve imza ayarı ile .eml indir ve ayrıştır
        assert c_admin.post(
            f"/api/mail/drafts/{draft_id}/attachments/upload",
            json={"file_name": "ek_not.txt", "mime_type": "text/plain", "content_base64": base64.b64encode(b"Ek metin").decode("ascii")},
        ).status_code == 200
        assert c_admin.put(
            f"/api/mail/drafts/{draft_id}",
            json={"cc_emails": ["kontrol@istanbulzemin.com"], "include_signature": True},
        ).status_code == 200

        eml_resp = c_admin.get(f"/api/mail/drafts/{draft_id}/eml")
        assert eml_resp.status_code == 200
        assert eml_resp.headers["content-type"].startswith("message/rfc822")
        parsed_eml = email.message_from_bytes(eml_resp.content)
        assert parsed_eml["X-Unsent"] == "1"
        assert "can@partner.com" in str(parsed_eml["To"])
        assert "kontrol@istanbulzemin.com" in str(parsed_eml["Cc"])
        assert parsed_eml["In-Reply-To"] == "<orig-sondaj-1@partner.com>"

        part_types = [p.get_content_type() for p in parsed_eml.walk()]
        assert "text/plain" in part_types
        assert "text/html" in part_types
        assert "image/png" in part_types
        cids = [str(p.get("Content-ID") or "") for p in parsed_eml.walk()]
        assert any("iz-mail-signature" in c for c in cids)
        att_names = [p.get_filename() for p in parsed_eml.walk() if p.get_content_disposition() == "attachment"]
        assert "ek_not.txt" in att_names

        # 5) include_signature=False yapıldığında .eml içinde imza CID görseli olmamalı
        assert c_admin.put(
            f"/api/mail/drafts/{draft_id}",
            json={"include_signature": False},
        ).status_code == 200
        eml_no_sig = email.message_from_bytes(c_admin.get(f"/api/mail/drafts/{draft_id}/eml").content)
        cids_no_sig = [str(p.get("Content-ID") or "") for p in eml_no_sig.walk()]
        assert not any("iz-mail-signature" in c for c in cids_no_sig)

        # 6) open-client uzak istemcide download_fallback döner, yerel bilgisayarda os.startfile çağrılır
        oc_remote = c_admin.post(f"/api/mail/drafts/{draft_id}/open-client")
        assert oc_remote.status_code == 200
        assert oc_remote.json()["opened"] is False
        assert oc_remote.json()["mode"] == "download_fallback"
        assert oc_remote.json()["eml_url"] == f"/api/mail/drafts/{draft_id}/eml"

        started_files: list[str] = []
        monkeypatch.setattr(os, "name", "nt")
        monkeypatch.setattr(os, "startfile", lambda path: started_files.append(str(path)), raising=False)
        c_local = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 51234))
        assert c_local.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        oc_local = c_local.post(f"/api/mail/drafts/{draft_id}/open-client")
        assert oc_local.status_code == 200
        assert oc_local.json()["opened"] is True
        assert oc_local.json()["mode"] == "os_startfile"
        assert len(started_files) == 1
        assert started_files[0].endswith(".eml") and Path(started_files[0]).is_file()

        # 7) Eski send_reply imzasına sahip bağlayıcı ile de geriye dönük uyumluluk
        legacy_conn = _FakeMailConnector({"admin.mail@istanbulzemin.com": [parsed]})
        svc.connector = legacy_conn
        assert c_admin.put(f"/api/mail/drafts/{draft_id}", json={"include_signature": True}).status_code == 200
        sent_res = c_admin.post(f"/api/mail/drafts/{draft_id}/approve", json={})
        assert sent_res.status_code == 200
        assert len(legacy_conn.sent_calls) == 1

        # 8) İmza görseli silme
        del_sig = c_admin.delete(f"/api/mail/accounts/{acc['id']}/signature-image")
        assert del_sig.status_code == 200
        assert del_sig.json()["has_signature_image"] is False
        assert c_admin.get(f"/api/mail/accounts/{acc['id']}/signature-image").status_code == 404
    finally:
        vm.close()
