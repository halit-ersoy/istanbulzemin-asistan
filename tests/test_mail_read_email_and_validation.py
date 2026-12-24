"""İstanbulzemin AI — Tam E-posta ve Ek Okuma (`read_email`), Döngü Koruması ve Doğrulama Testleri."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
from typing import Any, Optional

import pymupdf
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from openpyxl import Workbook

from models.schemas import ConfidentialityLevel
from services.answer_validation import verify_answer_claims, verify_question_grounding
from services.mail_assistant_service import MailAssistantService
from services.mail_connector import parse_raw_email
from services.tool_schema_validator import TOOL_JSON_SCHEMAS, validate_tool_call
from tests.test_general_research_routing_011 import (
    _ScriptedAssistantProvider,
    _stream_assistant_http,
)
from tests.test_mail_assistant import _FakeMailConnector, _make_raw_mime
from tests.test_mail_chat_integration import (
    _build_env,
    _make_mime_with_date,
    _seed_mailbox_messages,
)


class _RawCapableMailConnector(_FakeMailConnector):
    def __init__(
        self,
        messages_by_email: Optional[dict[str, list[dict[str, Any]]]] = None,
        raw_by_uid: Optional[dict[str, bytes]] = None,
    ) -> None:
        super().__init__(messages_by_email=messages_by_email)
        self.raw_by_uid = raw_by_uid or {}

    def fetch_raw_message(self, **kwargs: Any) -> bytes:
        uid = str(kwargs.get("external_uid") or "")
        if uid not in self.raw_by_uid:
            raise RuntimeError(f"Ham ileti sunucudan çekilemedi: {uid}")
        return self.raw_by_uid[uid]


def _make_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    doc = DocxDocument()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_xlsx_bytes(rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Teklif"
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_multipart_mime(
    *,
    sender: str,
    to: str,
    subject: str,
    body_text: str,
    date_header: str = "Tue, 08 Dec 2026 10:30:00 +0300",
    message_id: str = "<multi-1@ornek.com>",
    attachments: Optional[list[tuple[str, bytes, str, str]]] = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = date_header
    msg["Message-ID"] = message_id
    msg.set_content(body_text)
    for fname, payload, maintype, subtype in (attachments or []):
        msg.add_attachment(payload, maintype=maintype, subtype=subtype, filename=fname)
    return msg.as_bytes()


def test_read_email_schema_and_discovery_metadata(tmp_path: Path) -> None:
    assert "read_email" in TOOL_JSON_SCHEMAS

    assert validate_tool_call("read_email", {"email_message_id": 42})["ok"] is True
    assert (
        validate_tool_call(
            "read_email",
            {
                "email_message_id": 42,
                "include_attachments": True,
                "include_links": False,
                "attachment_name": "teklif.pdf",
                "offset": 0,
                "limit": 8000,
            },
        )["ok"]
        is True
    )
    assert validate_tool_call("read_email", {})["ok"] is False
    assert validate_tool_call("read_email", {"email_message_id": "42"})["ok"] is False
    assert validate_tool_call("read_email", {"email_message_id": True})["ok"] is False
    assert validate_tool_call("read_email", {"email_message_id": 42, "extra_arg": 1})["ok"] is False

    vm, _app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "yakup@istanbulzemin.com"
        long_body = ("Sigorta teklifi on bilgi satiri. " * 25) + "SON_DETAY_ISARETI_987."
        raw_mime = _make_multipart_mime(
            sender="Esra <esra@sigortaborsam.com>",
            to=account_email,
            subject="2026-2027 TSS Teklifleri",
            body_text=long_body,
            message_id="<tss-meta-1@sigortaborsam.com>",
            attachments=[("tss_teklif.pdf", _make_pdf_bytes("TSS Prim: 18500 TL"), "application", "pdf")],
        )
        parsed = parse_raw_email(
            raw_mime,
            external_uid="m-meta-1",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=account_email,
        )
        _seed_mailbox_messages(vm, owner_user_id="__legacy__", account_email=account_email, messages=[parsed])

        svc = vm.query_vm.assistant_service.mail_service
        inbox_res = svc.list_inbox_messages_for_assistant("__legacy__", limit=5, is_admin=True)
        assert inbox_res["status"] == "ok"
        item = inbox_res["items"][0]
        assert item["id"] > 0
        assert item["body_length"] == len(parsed["body_text"])
        assert item["is_truncated"] is True
        assert item["has_attachments"] is True
        assert item["attachments"][0]["filename"] == "tss_teklif.pdf"
        assert item["attachments"][0]["size_bytes"] > 0

        search_res = svc.search_messages_for_assistant("__legacy__", query="sigortaborsam", is_admin=True)
        assert search_res["status"] == "ok"
        s_item = search_res["items"][0]
        assert s_item["id"] == item["id"]
        assert s_item["body_length"] == item["body_length"]
        assert s_item["is_truncated"] is True
        assert s_item["has_attachments"] is True
        assert s_item["attachments"][0]["filename"] == "tss_teklif.pdf"

        tool_out, _srcs, _ = vm.query_vm.assistant_service._run_tool(
            tool_name="search_emails",
            args={"query": "sigortaborsam"},
            allow_web_search=False,
            allow_archive_search=False,
            sources=[],
            seen_source_keys=set(),
            executed_scripts=[],
            created_pdfs=[],
            local_table_access=True,
            allow_mail_search=True,
            mail_owner_user_id="__legacy__",
        )
        assert f"email_message_id={item['id']}" in tool_out
        assert "tss_teklif.pdf" in tool_out
        assert "read_email" in tool_out
    finally:
        vm.close()


def test_read_message_for_assistant_pagination_and_supported_attachments(tmp_path: Path) -> None:
    vm, _app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "halit@istanbulzemin.com"
        part1 = "A" * 5000
        part2 = "B" * 5000 + " KUYRUK_SONU_OZEL_KOD_5544"
        full_body = part1 + "\n" + part2

        pdf_bytes = _make_pdf_bytes("PDF Teklif Tutari: 145000 TL")
        docx_bytes = _make_docx_bytes(["DOCX Teklif Notu: KDV haric 92500 TL"])
        xlsx_bytes = _make_xlsx_bytes([["Kalem", "Birim Fiyat"], ["Fore Kazik", 2400]])
        csv_bytes = "Kalem,Tutar\nAnkraj,3800\n".encode("utf-8")
        txt_bytes = "TXT Aciklama: Teslim suresi 14 gundur.".encode("utf-8")
        xls_html_bytes = b"<html><body><table><tr><th>Kalem</th><th>Fiyat</th></tr><tr><td>Mini Kazik</td><td>1950</td></tr></table></body></html>"

        raw_mime = _make_multipart_mime(
            sender="Teklif <teklif@firma.com>",
            to=account_email,
            subject="Coklu Ek ve Uzun Govde",
            body_text=full_body,
            message_id="<multi-att-1@firma.com>",
            attachments=[
                ("teklif.pdf", pdf_bytes, "application", "pdf"),
                ("aciklama.docx", docx_bytes, "application", "vnd.openxmlformats-officedocument.wordprocessingml.document"),
                ("fiyat.xlsx", xlsx_bytes, "application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                ("kalemler.csv", csv_bytes, "text", "csv"),
                ("notlar.txt", txt_bytes, "text", "plain"),
            ],
        )
        raw_xls_mime = _make_multipart_mime(
            sender="Muhasebe <muhasebe@firma.com>",
            to=account_email,
            subject="Eski XLS Teklifi",
            body_text="Ekte eski Excel teklifi yer almaktadir.",
            message_id="<xls-att-1@firma.com>",
            attachments=[("eski_liste.xls", xls_html_bytes, "application", "vnd.ms-excel")],
        )
        parsed_1 = parse_raw_email(raw_mime, external_uid="u-full-1", folder_role="inbox", folder_name="INBOX", account_email=account_email)
        parsed_2 = parse_raw_email(raw_xls_mime, external_uid="u-xls-1", folder_role="inbox", folder_name="INBOX", account_email=account_email)

        connector = _RawCapableMailConnector(
            {account_email: [parsed_1, parsed_2]},
            raw_by_uid={"u-full-1": raw_mime, "u-xls-1": raw_xls_mime},
        )
        svc = MailAssistantService(vm.engine, connector=connector)
        acc = svc.save_account(
            "__legacy__",
            {
                "provider_type": "gmail_app",
                "email_address": account_email,
                "display_name": "Halit",
                "password": "app-pass-xyz",
                "automation_mode": "draft_approval",
            },
            allow_upsert_by_email=True,
        )
        svc.sync_account_history(acc["id"], "__legacy__", process_new=False)
        msgs = svc.list_messages("__legacy__", account_id=acc["id"], is_admin=True)
        mid_1 = next(m["id"] for m in msgs if m["subject"] == "Coklu Ek ve Uzun Govde")
        mid_xls = next(m["id"] for m in msgs if m["subject"] == "Eski XLS Teklifi")

        # 1) Sayfalama (offset/limit) + include_attachments=False
        p1 = svc.read_message_for_assistant(
            "__legacy__",
            mid_1,
            include_attachments=False,
            offset=0,
            limit=6000,
            connector=connector,
            is_admin=True,
        )
        assert p1["body_length"] == len(parsed_1["body_text"])
        assert len(p1["body_text"]) == 6000
        assert p1["has_more"] is True
        assert p1["next_offset"] == 6000
        assert len(p1["attachments"]) == 5
        assert p1["attachment_insights"] == []

        p2 = svc.read_message_for_assistant(
            "__legacy__",
            mid_1,
            include_attachments=True,
            offset=6000,
            limit=6000,
            connector=connector,
            is_admin=True,
        )
        assert p2["has_more"] is False
        assert p2["next_offset"] is None
        assert "KUYRUK_SONU_OZEL_KOD_5544" in p2["body_text"]

        by_name = {a["filename"]: a for a in p2["attachment_insights"]}
        assert set(by_name.keys()) == {"teklif.pdf", "aciklama.docx", "fiyat.xlsx", "kalemler.csv", "notlar.txt"}
        assert all(by_name[n]["status"] == "ok" for n in by_name)
        assert "145000" in by_name["teklif.pdf"]["excerpt"]
        assert "92500" in by_name["aciklama.docx"]["excerpt"]
        assert "2400" in by_name["fiyat.xlsx"]["excerpt"]
        assert "3800" in by_name["kalemler.csv"]["excerpt"]
        assert "14 gundur" in by_name["notlar.txt"]["excerpt"]

        # 2) attachment_name filtresi
        filtered = svc.read_message_for_assistant(
            "__legacy__",
            mid_1,
            include_attachments=True,
            attachment_name="fiyat.xlsx",
            connector=connector,
            is_admin=True,
        )
        assert len(filtered["attachment_insights"]) == 1
        assert filtered["attachment_insights"][0]["filename"] == "fiyat.xlsx"

        # 3) .xls desteği
        xls_read = svc.read_message_for_assistant(
            "__legacy__",
            mid_xls,
            include_attachments=True,
            connector=connector,
            is_admin=True,
        )
        assert xls_read["attachment_insights"][0]["status"] == "ok"
        assert "1950" in xls_read["attachment_insights"][0]["excerpt"]
    finally:
        vm.close()


def test_read_email_unreadable_attachments_and_scope_warnings(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "yakup@istanbulzemin.com"

        # İleti 1: Sunucudan ham ileti çekilemiyor -> unavailable
        mime_unavail = _make_raw_mime(
            sender="Esra <esra@sigortaborsam.com>",
            to=account_email,
            subject="Sunucu Erisim Hatali Teklif",
            body_text="Ekteki teklif dosyasini inceleyebilirsiniz.",
            message_id="<unavail-1@sigortaborsam.com>",
            attachment_name="gizli_teklif_sunucudan_alinamadi.pdf",
        )
        parsed_unavail = parse_raw_email(
            mime_unavail,
            external_uid="u-missing-raw",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=account_email,
        )

        # İleti 2: Desteklenmeyen (.dwg -> skipped) + Bozuk PDF (error) ekler
        mime_bad_atts = _make_multipart_mime(
            sender="Proje <proje@ornek.com>",
            to=account_email,
            subject="Okunamayan Ekli Ileti",
            body_text="Proje cizimi ve bozuk belge ektedir.",
            message_id="<bad-atts-1@ornek.com>",
            attachments=[
                ("plan.dwg", b"AC1027BINARY", "application", "acad"),
                ("bozuk_teklif.pdf", b"NOT-A-VALID-PDF", "application", "pdf"),
            ],
        )
        parsed_bad = parse_raw_email(
            mime_bad_atts,
            external_uid="u-bad-atts",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=account_email,
        )

        raw_conn = _RawCapableMailConnector(
            {account_email: [parsed_unavail, parsed_bad]},
            raw_by_uid={"u-bad-atts": mime_bad_atts},  # u-missing-raw bilerek yok -> unavailable
        )
        svc = MailAssistantService(vm.engine, connector=raw_conn)
        acc = svc.save_account(
            "__legacy__",
            {
                "provider_type": "gmail_app",
                "email_address": account_email,
                "display_name": "Yakup",
                "password": "app-pass-unavail",
                "automation_mode": "draft_approval",
            },
            allow_upsert_by_email=True,
        )
        svc.sync_account_history(acc["id"], "__legacy__", process_new=False)
        vm.query_vm.assistant_service.mail_service.connector = raw_conn

        msgs = svc.list_messages("__legacy__", account_id=acc["id"], is_admin=True)
        mid_unavail = next(m["id"] for m in msgs if m["subject"] == "Sunucu Erisim Hatali Teklif")
        mid_bad = next(m["id"] for m in msgs if m["subject"] == "Okunamayan Ekli Ileti")

        r_unavail = svc.read_message_for_assistant("__legacy__", mid_unavail, connector=raw_conn, is_admin=True)
        assert r_unavail["attachment_insights"][0]["filename"] == "gizli_teklif_sunucudan_alinamadi.pdf"
        assert r_unavail["attachment_insights"][0]["status"] == "unavailable"

        r_bad = svc.read_message_for_assistant("__legacy__", mid_bad, connector=raw_conn, is_admin=True)
        bad_by_name = {a["filename"]: a for a in r_bad["attachment_insights"]}
        assert bad_by_name["plan.dwg"]["status"] == "skipped"
        assert bad_by_name["bozuk_teklif.pdf"]["status"] == "error"

        # Uçtan uca sohbet: model okunamayan ekin adını yanıtında unutsa bile doğrulama/kapsam katmanı uyarı ve not düşmeli
        def respond(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "read_email", "args": {"email_message_id": mid_bad}}, ensure_ascii=False)
            assert "OKUNAMADI" in prompt
            assert "plan.dwg" in prompt
            assert "bozuk_teklif.pdf" in prompt
            return "E-posta gövdesi okundu: Proje çizimi ve bozuk belge ekte gönderildiği belirtilmiştir."

        vm.engine.provider = _ScriptedAssistantProvider(respond)
        client = TestClient(app)
        payload = _stream_assistant_http(client, question="Okunamayan Ekli Ileti mailini oku")
        assert payload["coverage"]["verified"] is False
        assert payload["coverage"]["response_tier"] == "partial"
        scope_warnings = payload["coverage"]["response_sections"]["scope_and_gaps"]["warnings"]
        assert any("plan.dwg" in w for w in scope_warnings)
        assert any("bozuk_teklif.pdf" in w for w in scope_warnings)
        assert "plan.dwg" in payload["answer_text"]
        assert "bozuk_teklif.pdf" in payload["answer_text"]
    finally:
        vm.close()


def test_read_email_security_authorization_and_cloud_policy(tmp_path: Path) -> None:
    vm, _app, _ = _build_env(
        tmp_path,
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=False,
        enforce_auth=True,
    )
    try:
        user_a = vm.auth_service.create_user(email="a@istanbulzemin.com", full_name="A", password="PasswordA123!")
        user_b = vm.auth_service.create_user(email="b@istanbulzemin.com", full_name="B", password="PasswordB123!")

        raw_b = _make_multipart_mime(
            sender="İK <ik@istanbulzemin.com>",
            to="b@istanbulzemin.com",
            subject="Gizli Maaş ve T.C. Kimlik Bordrosu",
            body_text="GIZLI_B_BODRO_ICERIK_777: T.C. Kimlik No: 12345678901 maaş ödemesi.",
            message_id="<conf-b-1@istanbulzemin.com>",
            attachments=[("bordro.txt", b"TCKN 12345678901 net maas 95000 TL", "text", "plain")],
        )
        parsed_b = parse_raw_email(
            raw_b,
            external_uid="b-conf-1",
            folder_role="inbox",
            folder_name="INBOX",
            account_email="b@istanbulzemin.com",
        )
        raw_conn = _RawCapableMailConnector({"b@istanbulzemin.com": [parsed_b]}, raw_by_uid={"b-conf-1": raw_b})
        svc = MailAssistantService(vm.engine, connector=raw_conn)
        acc_b = svc.save_account(
            str(user_b["id"]),
            {
                "provider_type": "gmail_app",
                "email_address": "b@istanbulzemin.com",
                "display_name": "B",
                "password": "pass-b-123",
                "automation_mode": "draft_approval",
                "is_shared": False,
            },
            allow_upsert_by_email=True,
        )
        svc.sync_account_history(acc_b["id"], str(user_b["id"]), process_new=False)
        vm.query_vm.assistant_service.mail_service.connector = raw_conn
        mid_b = svc.list_messages(str(user_b["id"]), account_id=acc_b["id"], is_admin=False)[0]["id"]

        # 1) Anonim / boş kullanıcı reddi
        try:
            svc.read_message_for_assistant("", mid_b)
            raise AssertionError("Boş owner_user_id reddedilmeliydi.")
        except PermissionError:
            pass

        # 2) Kullanıcı A, Kullanıcı B'nin özel iletisini okuyamaz
        try:
            svc.read_message_for_assistant(str(user_a["id"]), mid_b)
            raise AssertionError("Yetkisiz kullanıcı erişimi reddedilmeliydi.")
        except LookupError:
            pass

        # 3) Yetkili kullanıcı B okuyabilir; bulut modelinde allow_cloud_for_confidential=False ise içerik aktarılmaz
        own_read = svc.read_message_for_assistant(str(user_b["id"]), mid_b, connector=raw_conn)
        assert own_read["confidentiality"] == ConfidentialityLevel.CONFIDENTIAL.value
        assert "GIZLI_B_BODRO_ICERIK_777" in own_read["body_text"]

        cloud_meta: dict[str, Any] = {}
        cloud_out, cloud_srcs, _ = vm.query_vm.assistant_service._run_tool(
            tool_name="read_email",
            args={"email_message_id": mid_b},
            allow_web_search=False,
            allow_archive_search=False,
            sources=[],
            seen_source_keys=set(),
            executed_scripts=[],
            created_pdfs=[],
            local_table_access=False,
            allow_mail_search=True,
            mail_owner_user_id=str(user_b["id"]),
            tool_meta_out=cloud_meta,
        )
        assert "REDDEDİLDİ" in cloud_out
        assert "allow_cloud_for_confidential=False" in cloud_out
        assert "GIZLI_B_BODRO_ICERIK_777" not in cloud_out
        assert "95000" not in cloud_out
        assert cloud_srcs == []
        assert cloud_meta.get("rejected_tool_calls")
    finally:
        vm.close()


def test_group17_regression_no_search_loop_and_attachment_citations(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "yakup@istanbulzemin.com"

        # Grup 17 benzeri: 280 karakter sonrası gövde + PDF ekinde teklif fiyatları
        g17_body = (
            "Sayin Yakup Bey, 2026-2027 donemi Tamamlayici Saglik Sigortasi (TSS) yenileme teklifimiz hakkinda "
            "bilgilendirme sunuyoruz. Oncelikle mevcut policenizin kapsam ve hastane agi incelenmistir. "
            + ("Ek aciklama metni bulunmaktadir. " * 12)
            + "Govde sonu ozet: Toplam grup teklifi 162.500 TL olarak hazirlanmistir."
        )
        g17_pdf = _make_pdf_bytes(
            "2026-2027 TSS Teklif Tablosu\nPlan A Yatarak+Ayakta: 162500 TL\nKisi Sayisi: 10"
        )
        raw_g17 = _make_multipart_mime(
            sender="Esra <esra@sigortaborsam.com>",
            to=account_email,
            subject="2026-2027 TSS Yenileme Teklifi",
            date_header="Tue, 08 Dec 2026 11:00:00 +0300",
            body_text=g17_body,
            message_id="<g17-767@sigortaborsam.com>",
            attachments=[("tss_2026_teklif.pdf", g17_pdf, "application", "pdf")],
        )
        parsed_g17 = parse_raw_email(
            raw_g17,
            external_uid="u-g17",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=account_email,
        )

        raw_conn = _RawCapableMailConnector(
            {account_email: [parsed_g17]},
            raw_by_uid={"u-g17": raw_g17},
        )
        svc = MailAssistantService(vm.engine, connector=raw_conn)
        acc = svc.save_account(
            "__legacy__",
            {
                "provider_type": "gmail_app",
                "email_address": account_email,
                "display_name": "Yakup",
                "password": "pass-reg-123",
                "automation_mode": "draft_approval",
            },
            allow_upsert_by_email=True,
        )
        svc.sync_account_history(acc["id"], "__legacy__", process_new=False)
        vm.query_vm.assistant_service.mail_service.connector = raw_conn

        msgs = svc.list_messages("__legacy__", account_id=acc["id"], is_admin=True)
        mid_g17 = next(m["id"] for m in msgs if "TSS" in m["subject"])

        # Grup 17 akışı: ardışık 2. search_emails çağrısında read_email yönlendirmesi çıkar, ardından read_email ekten fiyatı okur
        def respond_g17(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "search_emails", "args": {"query": "sigorta teklif"}}, ensure_ascii=False)
            if call == 2:
                return json.dumps({"tool": "search_emails", "args": {"query": "sigortaborsam"}}, ensure_ascii=False)
            if call == 3:
                assert "Aynı ileti zaten bulundu" in prompt
                assert "read_email" in prompt
                return json.dumps({"tool": "read_email", "args": {"email_message_id": mid_g17}}, ensure_ascii=False)
            assert "162500 TL" in prompt
            assert "tss_2026_teklif.pdf" in prompt
            return (
                "Esra <esra@sigortaborsam.com> tarafından gönderilen **2026-2027 TSS Yenileme Teklifi** "
                "e-postası ve ekindeki `tss_2026_teklif.pdf` belgesi incelenmiştir: "
                "Plan A (10 kişi) toplam teklif tutarı **162.500 TL** olarak belirtilmiştir."
            )

        vm.engine.provider = _ScriptedAssistantProvider(respond_g17)
        client = TestClient(app)
        p_g17 = _stream_assistant_http(
            client,
            question="sigorta borsam da yakup@istanbulzemine gelen sigorta teklifini incelermisin",
        )
        exec_g17 = p_g17["coverage"]["execution_plan"]["executed_tools"]
        assert exec_g17.count("search_emails") <= 2
        assert "read_email" in exec_g17
        assert p_g17["status"] == "completed"
        assert p_g17["coverage"]["verified"] is True
        assert "162.500" in p_g17["answer_text"]
        assert any(
            c.get("email_message_id") == mid_g17
            and c.get("source_type") == "email"
            and not c.get("attachment_filename")
            and "2026-2027 TSS Yenileme Teklifi" in str(c.get("file_name") or "")
            for c in p_g17["citations"]
        )
        assert any(
            c.get("file_name") == "tss_2026_teklif.pdf" or c.get("attachment_filename") == "tss_2026_teklif.pdf"
            for c in p_g17["citations"]
        )
    finally:
        vm.close()


def test_group23_regression_no_search_loop_and_full_body_read(tmp_path: Path) -> None:
    vm, app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "yakup@istanbulzemin.com"

        # Grup 23 benzeri: 280 karakter ötesinde detay/link/son tarih bulunan ihale teklifi
        g23_body = (
            "Sayin Yetkili, Kayasehir Panorama Konutlari 2. Etap iksa ve fore kazik isleri icin teklif daveti. "
            + ("Teknik sartname ve kesif detaylari asagida yer almaktadir. " * 10)
            + "Son teklif teslim tarihi: 18.12.2026 saat 17:00. Ilgili ihale dokumani: https://ornek.local/ihale-2etap"
        )
        raw_g23 = _make_mime_with_date(
            sender="Halit Ersoy <halit.ersy@gmail.com>",
            to=account_email,
            subject="Kayasehir Panorama Konutlari 2. Etap Teklif Daveti",
            date_header="Wed, 09 Dec 2026 15:00:00 +0300",
            body_text=g23_body,
            message_id="<g23-769@gmail.com>",
        )
        parsed_g23 = parse_raw_email(
            raw_g23,
            external_uid="u-g23",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=account_email,
        )

        raw_conn = _RawCapableMailConnector(
            {account_email: [parsed_g23]},
            raw_by_uid={"u-g23": raw_g23},
        )
        svc = MailAssistantService(vm.engine, connector=raw_conn)
        acc = svc.save_account(
            "__legacy__",
            {
                "provider_type": "gmail_app",
                "email_address": account_email,
                "display_name": "Yakup",
                "password": "pass-reg-23",
                "automation_mode": "draft_approval",
            },
            allow_upsert_by_email=True,
        )
        svc.sync_account_history(acc["id"], "__legacy__", process_new=False)
        vm.query_vm.assistant_service.mail_service.connector = raw_conn

        msgs = svc.list_messages("__legacy__", account_id=acc["id"], is_admin=True)
        mid_g23 = next(m["id"] for m in msgs if "Kayasehir" in m["subject"])

        # Grup 23 akışı: tek search_emails + tek read_email ile 280 karakter sonrası son tarih ve bağlantı okunur
        def respond_g23(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "search_emails", "args": {"query": "ihale teklif"}}, ensure_ascii=False)
            if call == 2:
                assert f"email_message_id={mid_g23}" in prompt
                return json.dumps({"tool": "read_email", "args": {"email_message_id": mid_g23}}, ensure_ascii=False)
            assert "18.12.2026" in prompt
            assert "https://ornek.local/ihale-2etap" in prompt
            return (
                "**Kayasehir Panorama Konutlari 2. Etap Teklif Daveti** (Halit Ersoy <halit.ersy@gmail.com>) "
                "tam metnine göre son teklif teslim tarihi **18.12.2026 saat 17:00** olup doküman bağlantısı "
                "`https://ornek.local/ihale-2etap` şeklindedir."
            )

        vm.engine.provider = _ScriptedAssistantProvider(respond_g23)
        client = TestClient(app)
        p_g23 = _stream_assistant_http(client, question="son ihale teklifi mailini yaz ve ozetle")
        exec_g23 = p_g23["coverage"]["execution_plan"]["executed_tools"]
        assert exec_g23.count("search_emails") <= 2
        assert "read_email" in exec_g23
        assert p_g23["status"] == "completed"
        assert p_g23["coverage"]["verified"] is True
        assert "18.12.2026" in p_g23["answer_text"]
        assert "https://ornek.local/ihale-2etap" in p_g23["answer_text"]
    finally:
        vm.close()


def test_read_email_image_ocr_partial_and_skipped_limits(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace
    from models.schemas import FileHealthStatus
    import services.mail_assistant_service as mail_mod

    vm, _app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "yakup@istanbulzemin.com"

        def _fake_win_ocr(path: Path) -> str:
            if path.suffix.lower() == ".png":
                return "Gorsel PNG Teklif Tutari: 48500 TL"
            return ""

        monkeypatch.setattr(mail_mod, "_windows_mail_ocr", _fake_win_ocr)
        orig_extract = vm.engine.structure_service.extract_structured

        def _fake_extract_structured(path: Path) -> Any:
            suf = path.suffix.lower()
            if suf == ".jpg":
                return SimpleNamespace(
                    health_status=FileHealthStatus.HEALTHY,
                    extraction_strategy="docling_image_ocr",
                    chunks=[SimpleNamespace(text="JPG Docling OCR: 72000 TL")],
                    status_detail="",
                    full_text="",
                )
            if suf == ".pdf" and b"PARTIAL-MARKER" in path.read_bytes():
                return SimpleNamespace(
                    health_status=FileHealthStatus.PARTIAL_NEEDS_OCR,
                    extraction_strategy="pdf_hybrid",
                    chunks=[SimpleNamespace(text="Kismi OCR PDF metni: 12300 TL")],
                    status_detail="Kısmi OCR",
                    full_text="",
                )
            return orig_extract(path)

        monkeypatch.setattr(vm.engine.structure_service, "extract_structured", _fake_extract_structured)

        mime_ocr = _make_multipart_mime(
            sender="Teklif <ocr@ornek.com>",
            to=account_email,
            subject="Gorsel OCR Ekleri",
            body_text="Gorsel teklif ekleri yer almaktadir.",
            message_id="<ocr-1@ornek.com>",
            attachments=[
                ("teklif_gorsel.png", b"\x89PNG\r\n\x1a\nFAKEPNG", "image", "png"),
                ("fatura_foto.jpg", b"\xff\xd8\xff\xe0FAKEJPG", "image", "jpeg"),
            ],
        )
        mime_partial = _make_multipart_mime(
            sender="Teklif <partial@ornek.com>",
            to=account_email,
            subject="Kismi Ekler",
            body_text="Uzun metin ve kismi taranmis PDF ektedir.",
            message_id="<partial-1@ornek.com>",
            attachments=[
                ("uzun_ek.txt", ("P" * 10500).encode("utf-8"), "text", "plain"),
                ("taranmis_kismi.pdf", b"%PDF-PARTIAL-MARKER", "application", "pdf"),
            ],
        )
        mime_size_skip = _make_multipart_mime(
            sender="Buyuk <big@ornek.com>",
            to=account_email,
            subject="Boyut Siniri Asimi",
            body_text="10 MB uzeri ek dosyasi.",
            message_id="<size-skip-1@ornek.com>",
            attachments=[
                ("dev_dosya.txt", b"X" * (10 * 1024 * 1024 + 1), "text", "plain"),
            ],
        )
        mime_count_skip = _make_multipart_mime(
            sender="Coklu <many@ornek.com>",
            to=account_email,
            subject="Adet Siniri Asimi",
            body_text="Alti ek dosyali ileti.",
            message_id="<count-skip-1@ornek.com>",
            attachments=[(f"ek_{i}.txt", f"Icerik {i}".encode("utf-8"), "text", "plain") for i in range(1, 7)],
        )

        parsed_ocr = parse_raw_email(mime_ocr, external_uid="u-ocr", folder_role="inbox", folder_name="INBOX", account_email=account_email)
        parsed_partial = parse_raw_email(mime_partial, external_uid="u-part", folder_role="inbox", folder_name="INBOX", account_email=account_email)
        parsed_size = parse_raw_email(mime_size_skip, external_uid="u-size", folder_role="inbox", folder_name="INBOX", account_email=account_email)
        parsed_count = parse_raw_email(mime_count_skip, external_uid="u-cnt", folder_role="inbox", folder_name="INBOX", account_email=account_email)

        raw_conn = _RawCapableMailConnector(
            {account_email: [parsed_ocr, parsed_partial, parsed_size, parsed_count]},
            raw_by_uid={
                "u-ocr": mime_ocr,
                "u-part": mime_partial,
                "u-size": mime_size_skip,
                "u-cnt": mime_count_skip,
            },
        )
        svc = MailAssistantService(vm.engine, connector=raw_conn)
        acc = svc.save_account(
            "__legacy__",
            {
                "provider_type": "gmail_app",
                "email_address": account_email,
                "display_name": "Yakup",
                "password": "pass-ocr-limits",
                "automation_mode": "draft_approval",
            },
            allow_upsert_by_email=True,
        )
        svc.sync_account_history(acc["id"], "__legacy__", process_new=False)
        vm.query_vm.assistant_service.mail_service.connector = raw_conn

        msgs = svc.list_messages("__legacy__", account_id=acc["id"], is_admin=True)
        mid_ocr = next(m["id"] for m in msgs if m["subject"] == "Gorsel OCR Ekleri")
        mid_partial = next(m["id"] for m in msgs if m["subject"] == "Kismi Ekler")
        mid_size = next(m["id"] for m in msgs if m["subject"] == "Boyut Siniri Asimi")
        mid_count = next(m["id"] for m in msgs if m["subject"] == "Adet Siniri Asimi")

        # 1) Görsel OCR (.png Windows OCR + .jpg Docling OCR fallback)
        r_ocr = svc.read_message_for_assistant("__legacy__", mid_ocr, connector=raw_conn, is_admin=True)
        ocr_by_name = {a["filename"]: a for a in r_ocr["attachment_insights"]}
        assert ocr_by_name["teklif_gorsel.png"]["status"] == "ok"
        assert ocr_by_name["teklif_gorsel.png"]["source_type"] == "görsel OCR"
        assert "48500 TL" in ocr_by_name["teklif_gorsel.png"]["excerpt"]
        assert ocr_by_name["fatura_foto.jpg"]["status"] == "ok"
        assert ocr_by_name["fatura_foto.jpg"]["source_type"] == "görsel OCR"
        assert "72000 TL" in ocr_by_name["fatura_foto.jpg"]["excerpt"]

        ocr_sources: list[dict[str, Any]] = []
        _out_ocr, new_ocr_srcs, _ = vm.query_vm.assistant_service._run_tool(
            tool_name="read_email",
            args={"email_message_id": mid_ocr},
            allow_web_search=False,
            allow_archive_search=False,
            sources=ocr_sources,
            seen_source_keys=set(),
            executed_scripts=[],
            created_pdfs=[],
            local_table_access=True,
            allow_mail_search=True,
            mail_owner_user_id="__legacy__",
        )
        ocr_src_names = {s.get("attachment_filename") or s.get("file_name") for s in new_ocr_srcs}
        assert "teklif_gorsel.png" in ocr_src_names
        assert "fatura_foto.jpg" in ocr_src_names

        # 2) partial durumu (10.000 karakter sınırı + PARTIAL_NEEDS_OCR)
        r_part = svc.read_message_for_assistant("__legacy__", mid_partial, connector=raw_conn, is_admin=True)
        part_by_name = {a["filename"]: a for a in r_part["attachment_insights"]}
        assert part_by_name["uzun_ek.txt"]["status"] == "partial"
        assert len(part_by_name["uzun_ek.txt"]["excerpt"]) == 10000
        assert part_by_name["taranmis_kismi.pdf"]["status"] == "partial"
        assert "12300 TL" in part_by_name["taranmis_kismi.pdf"]["excerpt"]

        part_meta: dict[str, Any] = {}
        part_sources: list[dict[str, Any]] = []
        _out_part, new_part_srcs, _ = vm.query_vm.assistant_service._run_tool(
            tool_name="read_email",
            args={"email_message_id": mid_partial},
            allow_web_search=False,
            allow_archive_search=False,
            sources=part_sources,
            seen_source_keys=set(),
            executed_scripts=[],
            created_pdfs=[],
            local_table_access=True,
            allow_mail_search=True,
            mail_owner_user_id="__legacy__",
            tool_meta_out=part_meta,
        )
        assert len(part_meta.get("partial_mail_attachments") or []) == 2
        part_src_names = {s.get("attachment_filename") for s in new_part_srcs if s.get("attachment_filename")}
        assert part_src_names == {"uzun_ek.txt", "taranmis_kismi.pdf"}

        # 3) 10 MB boyut sınırı -> skipped
        r_size = svc.read_message_for_assistant("__legacy__", mid_size, connector=raw_conn, is_admin=True)
        assert r_size["attachment_insights"][0]["filename"] == "dev_dosya.txt"
        assert r_size["attachment_insights"][0]["status"] == "skipped"
        assert "10 MB" in r_size["attachment_insights"][0]["summary"]

        # 4) 5 ek adedi sınırı -> 6. ek skipped
        r_cnt = svc.read_message_for_assistant("__legacy__", mid_count, connector=raw_conn, is_admin=True)
        cnt_by_name = {a["filename"]: a for a in r_cnt["attachment_insights"]}
        assert all(cnt_by_name[f"ek_{i}.txt"]["status"] == "ok" for i in range(1, 6))
        assert cnt_by_name["ek_6.txt"]["status"] == "skipped"
        assert "5 ek" in cnt_by_name["ek_6.txt"]["summary"]
    finally:
        vm.close()


def test_ungrounded_attachment_and_sut_claims_blocked_by_validation(tmp_path: Path) -> None:
    # 1) Doğrudan verify_answer_claims birim denetimi
    email_only_ev = [
        {
            "source_type": "email",
            "email_message_id": 767,
            "file_name": "Esra <esra@sigortaborsam.com> — TSS Teklifi",
            "text": "Konu: TSS Teklifi\nÖzet: 2026-2027 yılı yenileme teklifimiz ekte bilgilerinize sunulmuştur.",
        }
    ]
    rep_att = verify_answer_claims(
        "Konulu e-posta ve ekindeki teklif detayları incelenmiştir.",
        email_only_ev,
        knowledge_type="email",
        question="sigorta teklifini incele",
    )
    assert rep_att.verified is False
    assert rep_att.semantic_verified is False
    assert any("e-posta eki" in w.lower() for w in rep_att.warnings)

    rep_sut = verify_answer_claims(
        "Güncel yenileme teklifleri; enflasyon, yaş grupları ve güncel SUT (Sağlık Uygulama Tebliği) fiyat artışları baz alınarak güncellenmektedir.",
        email_only_ev,
        knowledge_type="email",
        question="önceki yıllarla karşılaştır",
    )
    assert rep_sut.verified is False
    assert rep_sut.semantic_verified is False
    assert any("sut" in w.lower() for w in rep_sut.warnings)

    # Negatif kontrol: okunamayan eki dürüstçe bildiren veya okunmuş (status="ok") eke dayanan yanıt geçmeli
    rep_honest = verify_answer_claims(
        "E-posta özeti incelenmiş ancak ekindeki teklif dosyası okunamadığı için fiyat detayları incelenememiştir.",
        email_only_ev,
        knowledge_type="email",
        question="sigorta teklifini incele",
    )
    assert rep_honest.verified is True

    email_with_ok_att_ev = [
        *email_only_ev,
        {
            "source_type": "email",
            "email_message_id": 767,
            "attachment_filename": "teklif.pdf",
            "attachment_status": "ok",
            "text": "E-posta Eki (teklif.pdf): Yıllık prim 162500 TL.",
        },
    ]
    rep_ok = verify_answer_claims(
        "E-posta ekindeki teklif.pdf belgesi incelenmiştir; yıllık prim 162.500 TL olarak yer almaktadır.",
        email_with_ok_att_ev,
        citations=[
            {
                "source_type": "email",
                "email_message_id": 767,
                "file_name": "Esra <esra@sigortaborsam.com> — TSS Teklifi",
            }
        ],
        knowledge_type="email",
        question="sigorta teklifini incele",
    )
    assert rep_ok.verified is True
    assert rep_ok.attribution_errors == []

    # Okunamayan e-posta eki adı (unreadable_attachments) yanıtta anıldığında yanlış pozitif 'Kaynaksız belge atfı' üretilmemeli
    unreadable_ev = [
        {
            "source_type": "email",
            "email_message_id": 768,
            "file_name": "Proje <proje@ornek.com> — Okunamayan Ek",
            "text": "Konu: Okunamayan Ek\nGövde: Belge ektedir.",
            "unreadable_attachments": ["bozuk_teklif.pdf"],
        }
    ]
    unreadable_cits = [
        {
            "source_type": "email",
            "email_message_id": 768,
            "file_name": "Proje <proje@ornek.com> — Okunamayan Ek",
            "unreadable_attachments": ["bozuk_teklif.pdf"],
        }
    ]
    rep_unreadable_named = verify_answer_claims(
        "E-postada yer alan bozuk_teklif.pdf dosyası bozuk olduğu için içeriği çıkarılamamıştır.",
        unreadable_ev,
        citations=unreadable_cits,
        knowledge_type="email",
        question="eki incele",
    )
    assert not any("Kaynaksız belge atfı" in e for e in rep_unreadable_named.attribution_errors)

    # Ancak kaynaksız başka bir dosya adı hâlâ yakalanmalı
    rep_uncited_fake = verify_answer_claims(
        "Ek olarak uydurma_belge.pdf dosyası üzerinden işlem yapılmıştır.",
        unreadable_ev,
        citations=unreadable_cits,
        knowledge_type="email",
        question="eki incele",
    )
    assert rep_uncited_fake.verified is False
    assert any("Kaynaksız belge atfı" in e for e in rep_uncited_fake.attribution_errors)

    # verify_question_grounding içinde read_email'in mail modu olarak tanınması
    gq = verify_question_grounding(
        "sigorta teklifini incele",
        "E-posta okundu.",
        email_only_ev,
        knowledge_type="email",
        executed_tools=["search_emails", "read_email"],
    )
    assert gq["applicable"] is False

    # 2) Uçtan uca sohbet entegrasyonu: model read_email ile ek okumadan "ekindeki teklif incelenmiştir" ve SUT iddiası üretirse verified=False olur
    vm, app, _ = _build_env(tmp_path, enforce_auth=False)
    try:
        account_email = "yakup@istanbulzemin.com"
        parsed = parse_raw_email(
            _make_mime_with_date(
                sender="Esra <esra@sigortaborsam.com>",
                to=account_email,
                subject="2026-2027 TSS Teklifleri",
                body_text="Sayin Yakup Bey, 2026-2027 donemi teklifimiz ekte sunulmustur.",
                date_header="Tue, 08 Dec 2026 10:00:00 +0300",
                message_id="<ungrounded-767@sigortaborsam.com>",
            ),
            external_uid="u-ungr-1",
            folder_role="inbox",
            folder_name="INBOX",
            account_email=account_email,
        )
        _seed_mailbox_messages(vm, owner_user_id="__legacy__", account_email=account_email, messages=[parsed])

        def respond_hallucinate(prompt: str, call: int) -> str:
            if call == 1:
                return json.dumps({"tool": "search_emails", "args": {"query": "sigortaborsam"}}, ensure_ascii=False)
            return (
                "2026-2027 TSS Teklifleri konulu e-posta ve ekindeki teklif detayları incelenmiştir. "
                "Yenileme fiyatları güncel SUT (Sağlık Uygulama Tebliği) fiyat artışları baz alınarak güncellenmektedir."
            )

        vm.engine.provider = _ScriptedAssistantProvider(respond_hallucinate)
        client = TestClient(app)
        payload = _stream_assistant_http(client, question="sigortaborsam teklifini incele")
        assert payload["coverage"]["verified"] is False
        assert payload["coverage"]["response_tier"] == "partial"
        assert payload["warnings"]
        assert payload["coverage"]["response_sections"]["scope_and_gaps"]["warnings"]

        # Türkçe sıfat-fiil niteleyicileri ('gelen', 'gonderilen') ve standart klasör etiketleri
        # ('Gelen Kutusu (inbox)', 'Gönderilen (sent)') yüzünden e-posta atıfları yanlışlıkla budanmamalı
        from services.answer_validation import prune_supporting_citations

        inbox_cits = [
            {
                "source_type": "email",
                "email_message_id": 767,
                "file_name": "Esra <esra@sigortaborsam.com> — 2026-2027 TSS Yenileme Teklifi",
                "section_title": "E-posta (Gelen Kutusu (inbox) · 08.12.2026 11:00)",
            },
            {
                "source_type": "email",
                "email_message_id": 767,
                "attachment_filename": "tss_2026_teklif.pdf",
                "file_name": "tss_2026_teklif.pdf",
                "section_title": "E-posta Eki (Esra <esra@sigortaborsam.com> — 2026-2027 TSS Yenileme Teklifi · tss_2026_teklif.pdf)",
            },
        ]
        inbox_evs = [
            {
                "source_type": "email",
                "email_message_id": 767,
                "file_name": "Esra <esra@sigortaborsam.com> — 2026-2027 TSS Yenileme Teklifi",
                "text": "Klasör: Gelen Kutusu (inbox)\nKonu: 2026-2027 TSS Yenileme Teklifi\nToplam 162.500 TL.",
            },
            {
                "source_type": "email",
                "email_message_id": 767,
                "attachment_filename": "tss_2026_teklif.pdf",
                "attachment_status": "ok",
                "file_name": "tss_2026_teklif.pdf",
                "text": "E-posta Eki (tss_2026_teklif.pdf): Plan A 162500 TL.",
            },
        ]
        kept_inbox = prune_supporting_citations(
            "sigorta borsam da yakup@istanbulzemine gelen sigorta teklifini incelermisin",
            "Esra <esra@sigortaborsam.com> tarafından gelen teklif ve ekindeki tss_2026_teklif.pdf incelenmiştir; tutar 162.500 TL.",
            inbox_cits,
            inbox_evs,
        )
        assert len(kept_inbox) == 2
        assert any(c.get("attachment_filename") == "tss_2026_teklif.pdf" for c in kept_inbox)
    finally:
        vm.close()
