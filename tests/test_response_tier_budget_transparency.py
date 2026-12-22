"""Yanıt katmanı (response_tier), doğrulama kapsamı ve bütçe/reddedilen adım şeffaflığı regresyon testleri."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    SearchHit,
)
from services.answer_validation import verify_question_grounding
from services.archive_review_service import LookupBudget
from services.mail_assistant_service import MailAssistantService
from services.mail_connector import parse_raw_email
from services.response_contract import build_structured_chat_sections, finalize_contract_fields
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_mail_assistant import (
    _FakeMailConnector,
    _install_fast_deterministic_embeddings,
    _make_raw_mime,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _seed_doc(
    vm: MainViewModel,
    root_dir: Path,
    *,
    rel_path: str,
    text: str,
    category: FileCategory = FileCategory.PDF,
) -> tuple[int, int]:
    fp = (root_dir / rel_path).resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(text, encoding="utf-8")
    sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    rec = FileInventoryRecord(
        path=str(fp),
        name=fp.name,
        extension=fp.suffix.lower() or ".pdf",
        category=category,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 12, 16, 10, 0, 0).isoformat(),
        sha256=sha,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="test",
        page_or_sheet_count=1,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text=text,
        char_start=0,
        char_end=len(text),
        page_number=1,
        section_title="Sayfa 1",
    )
    doc_id = vm.engine.catalog.upsert_document(rec, [chunk], [])
    ver = vm.engine.catalog.get_searchable_document_version(doc_id)
    return doc_id, int(ver["id"]) if ver else 0


def _make_vm(tmp_path: Path, handler=None, *, defer_vector_connect: bool = True) -> tuple[MainViewModel, Path]:
    archive_dir = (tmp_path / "archive").resolve()
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=(tmp_path / "tier_budget.db").resolve(),
        qdrant_path=(tmp_path / "qdrant").resolve(),
        defer_vector_connect=defer_vector_connect,
    )
    _install_fast_deterministic_embeddings(vm)
    if handler is not None:
        vm.engine.provider = _ScriptedAssistantProvider(handler)
    return vm, archive_dir


def test_finalize_contract_and_sync_tier_respect_grounding_and_incomplete(tmp_path: Path):
    # 1. grounding_check.applicable=False -> response_tier="unverified", verified katmanına konmamalı
    unverified_c = finalize_contract_fields(
        mode="assistant",
        knowledge_type="general",
        answer_text="Ben İstanbul Zemin yapay zeka asistanıyım.",
        citations=[],
        verified=True,
        extra_coverage={
            "execution_plan": {
                "grounding_check": {"applicable": False, "all_verified": True},
                "rejected_tool_calls": [],
            }
        },
    )
    assert unverified_c["status"] == "completed"
    assert unverified_c["coverage"]["response_tier"] == "unverified"
    assert unverified_c["coverage"]["response_tier"] != "verified"
    assert unverified_c["coverage"]["grounding_applied"] is False
    sg_unv = unverified_c["coverage"]["response_sections"]["scope_and_gaps"]
    assert sg_unv["grounding_applicable"] is False
    assert sg_unv["rejected_tool_calls"] == []

    # 2. grounding_check hiç yoksa da "verified" katmanına konmamalı
    no_gc_c = finalize_contract_fields(
        mode="assistant",
        knowledge_type="archive",
        answer_text="Bilgilendirme metni.",
        citations=[],
        verified=True,
    )
    assert no_gc_c["coverage"]["response_tier"] == "unverified"
    assert no_gc_c["coverage"]["grounding_applied"] is False

    # 3. grounding_check.applicable=True ve all_verified=True ve search_incomplete=False -> "verified"
    verified_c = finalize_contract_fields(
        mode="assistant",
        knowledge_type="archive",
        answer_text="Sözleşmede birim bedel 100 TL'dir.",
        citations=[{"doc_id": 1, "file_name": "sozlesme.pdf", "source_type": "archive"}],
        verified=True,
        extra_coverage={
            "search_incomplete": False,
            "execution_plan": {
                "grounding_check": {"applicable": True, "all_verified": True},
                "rejected_tool_calls": [],
            },
        },
    )
    assert verified_c["status"] == "completed"
    assert verified_c["coverage"]["response_tier"] == "verified"
    assert verified_c["coverage"]["grounding_applied"] is True
    assert verified_c["coverage"]["response_sections"]["scope_and_gaps"]["grounding_applicable"] is True

    # 4. search_incomplete=True -> status="partial", verified=False, response_tier="partial"
    incomplete_c = finalize_contract_fields(
        mode="assistant",
        knowledge_type="archive",
        answer_text="Kısmi özet.",
        citations=[],
        verified=True,
        extra_coverage={
            "search_incomplete": True,
            "execution_plan": {
                "grounding_check": {"applicable": True, "all_verified": True},
                "rejected_tool_calls": [
                    {"step": 4, "tool": "read_archive_document", "args": {"doc_id": 99}, "reason": "Arşiv arama bütçesi doldu"}
                ],
            },
        },
    )
    assert incomplete_c["status"] == "partial"
    assert incomplete_c["coverage"]["verified"] is False
    assert incomplete_c["coverage"]["response_tier"] == "partial"
    sg_inc = incomplete_c["coverage"]["response_sections"]["scope_and_gaps"]
    assert sg_inc["rejected_tool_calls"] == [
        {"step": 4, "tool": "read_archive_document", "reason": "Arşiv arama bütçesi doldu"}
    ]

    # 5. _sync_contract_response_tier mutasyon sonrası da senkron kalmalı
    vm, _ = _make_vm(tmp_path)
    try:
        svc = vm.query_vm.assistant_service
        verified_c["coverage"]["search_incomplete"] = True
        svc._sync_contract_response_tier(verified_c)
        assert verified_c["status"] == "partial"
        assert verified_c["coverage"]["verified"] is False
        assert verified_c["coverage"]["response_tier"] == "partial"

        sec = build_structured_chat_sections(
            answer_text="Test",
            status="completed",
            citations=[],
            calculations=[],
            warnings=[],
            file_exports=[],
            coverage={
                "knowledge_type": "general",
                "execution_plan": {
                    "grounding_check": {"applicable": False},
                    "rejected_tool_calls": [{"step": 2, "tool": "search_archive", "reason": "Bütçe"}],
                },
            },
        )
        assert sec["scope_and_gaps"]["grounding_applicable"] is False
        assert sec["scope_and_gaps"]["rejected_tool_calls"] == [
            {"step": 2, "tool": "search_archive", "reason": "Bütçe"}
        ]
    finally:
        vm.close()


def test_group15_vault_and_group19_general_chat_not_marked_verified_tier(tmp_path: Path):
    # Doğrudan verify_question_grounding: özel ad + "nedir?" içeren vault sorusu applicable=False kalmalı
    direct_vlt_gc = verify_question_grounding(
        "Portal şifresi nedir?",
        "Portal hesabı için kayıtlı kullanıcı adı portal_admin bilgisidir.",
        [
            {
                "source_type": "vault",
                "vault_entry_id": "vlt_1",
                "file_name": "Şifre Kasası: Portal",
                "text": "Başlık: Portal | Kullanıcı Adı: portal_admin",
            }
        ],
        knowledge_type="vault",
        executed_tools=["search_password_vault"],
    )
    assert direct_vlt_gc["applicable"] is False

    # 1) Grup 19 msg 301: Genel sohbet ("sen kimsin?") -> completed ama response_tier="unverified"
    vm_gen, _ = _make_vm(
        tmp_path / "gen",
        handler=lambda _p, _step: "Ben İstanbul Zemin kurumsal asistanıyım; belgeler ve arşiv üzerinde yardımcı olurum.",
    )
    try:
        ev_gen = list(
            vm_gen.query_vm.assistant_service.stream_run(
                question="sen kimsin?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
            )
        )
        done_gen = next(e["payload"] for e in ev_gen if e.get("type") == "done")
        assert done_gen["status"] == "completed"
        assert done_gen["coverage"]["knowledge_type"] == "general"
        assert done_gen["coverage"]["execution_plan"]["grounding_check"]["applicable"] is False
        assert done_gen["coverage"]["grounding_applied"] is False
        assert done_gen["coverage"]["response_tier"] != "verified"
        assert done_gen["coverage"]["response_tier"] == "unverified"
    finally:
        vm_gen.close()

    # 2) Grup 15 msg 282 / feedback vakası: "Portal şifresi nedir?" -> vault turu, grounding_applied=False, response_tier!="verified"
    vm_vlt, _ = _make_vm(tmp_path / "vlt", defer_vector_connect=False)
    try:
        app = create_app(vm_vlt, enforce_auth=True)
        client = TestClient(app)
        login_res = client.post(
            "/api/auth/login",
            json={"email": "admin@istanbulzemin.com", "password": "12345678"},
        )
        assert login_res.status_code == 200, login_res.text
        admin_id = str(login_res.json()["user"]["id"])

        seed_res = client.post(
            "/api/vault/entries",
            json={
                "title": "Portal Girişi",
                "category": "portal",
                "target_name": "Portal",
                "username": "portal_admin",
                "password": "Portal!Secret#2026",
                "notes": "Kurum portalı giriş kaydı",
                "is_shared": True,
            },
        )
        assert seed_res.status_code == 200, seed_res.text

        def _vault_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "search_password_vault", "args": {"query": "Portal"}}, ensure_ascii=False)
            return "Portal hesabı için şifre kasasında portal_admin kaydı bulundu."

        vm_vlt.engine.provider = _ScriptedAssistantProvider(_vault_handler)
        ev_vlt = list(
            vm_vlt.query_vm.assistant_service.stream_run(
                question="Portal şifresi nedir?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
                allow_vault_search=True,
                vault_owner_user_id=admin_id,
                vault_is_admin=True,
            )
        )
        done_vlt = next(e["payload"] for e in ev_vlt if e.get("type") == "done")
        assert done_vlt["status"] == "completed"
        assert done_vlt["coverage"]["knowledge_type"] == "vault"
        assert done_vlt["coverage"]["execution_plan"]["grounding_check"]["applicable"] is False
        assert done_vlt["coverage"]["grounding_applied"] is False
        assert done_vlt["coverage"]["response_tier"] != "verified"
        assert done_vlt["coverage"]["response_tier"] == "unverified"
    finally:
        vm_vlt.close()


def test_group23_email_turn_not_marked_verified_tier(tmp_path: Path):
    # Doğrudan verify_question_grounding: özel ad + olgusal ifade içeren e-posta sorusu applicable=False kalmalı
    direct_mail_gc = verify_question_grounding(
        "Ahmet Yılmaz tarafından gönderilen son ihale teklifi maili nedir?",
        "Ahmet Yılmaz tarafından 10 Aralık tarihli son ihale teklifi e-postası gönderilmiştir.",
        [
            {
                "source_type": "email",
                "email_message_id": "m-1",
                "file_name": "Son İhale Teklifi",
                "text": "Kimden: ahmet.yilmaz@ornek.com | Konu: Son İhale Teklifi | İçerik: Teklif bedeli iletildi.",
            }
        ],
        knowledge_type="email",
        executed_tools=["search_emails"],
    )
    assert direct_mail_gc["applicable"] is False

    direct_inbox_gc = verify_question_grounding(
        "maillerime bakabiliyormusun",
        "Evet, gelen kutunuzdaki e-postaları görebiliyorum.",
        [
            {
                "source_type": "email",
                "email_message_id": "m-1",
                "file_name": "Son İhale Teklifi",
                "text": "Kimden: ahmet.yilmaz@ornek.com | Konu: Son İhale Teklifi | İçerik: Teklif bedeli iletildi.",
            }
        ],
        knowledge_type="email",
        executed_tools=["list_inbox_emails"],
    )
    assert direct_inbox_gc["applicable"] is False

    vm, _ = _make_vm(tmp_path / "mail", defer_vector_connect=False)
    try:
        app = create_app(vm, enforce_auth=True)
        client = TestClient(app)
        login_res = client.post(
            "/api/auth/login",
            json={"email": "admin@istanbulzemin.com", "password": "12345678"},
        )
        assert login_res.status_code == 200, login_res.text
        admin_id = str(login_res.json()["user"]["id"])

        raw_mime = _make_raw_mime(
            sender="ahmet.yilmaz@ornek.com",
            to="info@istanbulzemin.com",
            subject="Son İhale Teklifi",
            body_text="Ahmet Yılmaz olarak güncellenmiş ihale teklifimizi ekte iletiyoruz.",
            message_id="<msg-23-001@ornek.com>",
        )
        parsed_msg = parse_raw_email(
            raw_mime,
            external_uid="101",
            folder_role="inbox",
            folder_name="INBOX",
        )
        connector = _FakeMailConnector({"info@istanbulzemin.com": [parsed_msg]})
        mail_svc = MailAssistantService(vm.engine, connector=connector)
        acc = mail_svc.save_account(
            admin_id,
            {
                "provider_type": "gmail_app",
                "email_address": "info@istanbulzemin.com",
                "display_name": "Kurumsal Mail",
                "password": "app-password-1234",
                "automation_mode": "draft_approval",
                "is_shared": True,
            },
            allow_upsert_by_email=True,
        )
        mail_svc.sync_account_history(acc["id"], admin_id, process_new=False)

        def _mail_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "search_emails", "args": {"query": "ihale teklifi"}}, ensure_ascii=False)
            return "Ahmet Yılmaz tarafından gönderilen son e-postanın konusu 'Son İhale Teklifi'dir."

        vm.engine.provider = _ScriptedAssistantProvider(_mail_handler)
        ev_mail = list(
            vm.query_vm.assistant_service.stream_run(
                question="Ahmet Yılmaz tarafından gönderilen son ihale teklifi maili nedir?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
                allow_mail_search=True,
                mail_owner_user_id=admin_id,
                mail_is_admin=True,
            )
        )
        done_mail = next(e["payload"] for e in ev_mail if e.get("type") == "done")
        assert done_mail["status"] == "completed"
        assert done_mail["coverage"]["knowledge_type"] == "email"
        assert done_mail["coverage"]["execution_plan"]["grounding_check"]["applicable"] is False
        assert done_mail["coverage"]["grounding_applied"] is False
        assert done_mail["coverage"]["response_tier"] != "verified"
        assert done_mail["coverage"]["response_tier"] == "unverified"

        # Grup 23 msg 353: list_inbox_emails ("maillerime bakabiliyormusun") -> completed ama response_tier="unverified"
        def _inbox_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "list_inbox_emails", "args": {"limit": 5}}, ensure_ascii=False)
            return "Evet, gelen kutunuzdaki e-postalar görüntülenebilmektedir; en güncel ileti 'Son İhale Teklifi'dir."

        vm.engine.provider = _ScriptedAssistantProvider(_inbox_handler)
        ev_inbox = list(
            vm.query_vm.assistant_service.stream_run(
                question="maillerime bakabiliyormusun",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
                allow_mail_search=True,
                mail_owner_user_id=admin_id,
                mail_is_admin=True,
            )
        )
        done_inbox = next(e["payload"] for e in ev_inbox if e.get("type") == "done")
        assert done_inbox["status"] == "completed"
        assert done_inbox["coverage"]["knowledge_type"] == "email"
        assert "list_inbox_emails" in done_inbox["coverage"]["execution_plan"]["executed_tools"]
        assert done_inbox["coverage"]["execution_plan"]["grounding_check"]["applicable"] is False
        assert done_inbox["coverage"]["grounding_applied"] is False
        assert done_inbox["coverage"]["response_tier"] != "verified"
        assert done_inbox["coverage"]["response_tier"] == "unverified"
    finally:
        vm.close()


def test_group16_and_group19_budget_rejection_transparency_and_no_step_gaps(tmp_path: Path, monkeypatch):
    # A) Grup 16 msg 299 örüntüsü: read_archive_document bütçe aşımıyla step=14'te reddedilir, step=2 skipped_duplicate
    vm_g16, arch_g16 = _make_vm(tmp_path / "g16")
    try:
        d1_id, d1_ver = _seed_doc(
            vm_g16,
            arch_g16,
            rel_path="DAVALAR/Hasan Yazar/dava_ozet.pdf",
            text="Hasan Yazar davası Bakırköy 3. İş Mahkemesi dosyası ön inceleme tutanağı.",
        )
        other_id, _ = _seed_doc(
            vm_g16,
            arch_g16,
            rel_path="DAVALAR/Hasan Yazar/davalilar_listesi.pdf",
            text="Hasan Yazar davasında davalı şirketler listesi.",
        )
        vm_g16.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: (
            [
                SearchHit(
                    doc_id=d1_id,
                    file_path=str((arch_g16 / "DAVALAR/Hasan Yazar/dava_ozet.pdf").resolve()),
                    file_name="dava_ozet.pdf",
                    chunk_id=1,
                    chunk_index=0,
                    score=0.95,
                    search_source="fts5",
                    snippet="Hasan Yazar davası Bakırköy 3. İş Mahkemesi dosyası ön inceleme tutanağı.",
                    page_number=1,
                    version_id=d1_ver,
                )
            ]
            if query.endswith(" 1")
            else []
        )
        monkeypatch.setattr(
            "services.general_assistant_service.LookupBudget",
            lambda *a, **kw: LookupBudget(max_calls=12, max_seconds=120),
        )

        seen_final_prompt: dict[str, str] = {}

        def _g16_handler(prompt: str, call_no: int) -> str:
            if call_no in {1, 2}:
                return json.dumps({"tool": "search_archive", "args": {"query": "Hasan Yazar 1"}}, ensure_ascii=False)
            if 3 <= call_no <= 13:
                return json.dumps({"tool": "search_archive", "args": {"query": f"Hasan Yazar {call_no - 1}"}}, ensure_ascii=False)
            if call_no == 14:
                return json.dumps({"tool": "read_archive_document", "args": {"doc_id": other_id}}, ensure_ascii=False)
            seen_final_prompt["prompt"] = prompt
            return "Hasan Yazar davasında mevcut incelenen kayıtlara göre ön inceleme tutanağı görülmektedir."

        vm_g16.engine.provider = _ScriptedAssistantProvider(_g16_handler)
        events_16 = list(
            vm_g16.query_vm.assistant_service.stream_run(
                question="hasan yazar davasında davalıları listele",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
                max_steps=16,
            )
        )
        done_16 = next(e["payload"] for e in events_16 if e.get("type") == "done")
        assert done_16["status"] == "partial"
        assert done_16["coverage"]["verified"] is False
        assert done_16["coverage"]["response_tier"] == "partial"
        assert done_16["coverage"]["search_incomplete"] is True

        ep_16 = done_16["coverage"]["execution_plan"]
        rejs_16 = ep_16["rejected_tool_calls"]
        assert any(r.get("step") == 14 and r.get("tool") == "read_archive_document" for r in rejs_16)

        actions_16 = ep_16["model_actions"]
        assert [a["step"] for a in actions_16] == list(range(1, 16))
        assert actions_16[1]["status"] == "skipped_duplicate"
        assert actions_16[13]["status"] == "rejected"
        assert actions_16[13]["tool"] == "read_archive_document"
        assert actions_16[14]["action"] == "final_answer"

        assert "14. adımda" in seen_final_prompt["prompt"]
        assert "read_archive_document" in seen_final_prompt["prompt"]
        assert "Kapsam ve Reddedilen Adımlar" in done_16["answer_text"]
        assert "14. adım" in done_16["answer_text"]
        assert "read_archive_document" in done_16["answer_text"]
        assert any("read_archive_document" in w for w in done_16["warnings"])
        sg_16 = done_16["coverage"]["response_sections"]["scope_and_gaps"]
        assert any(r.get("step") == 14 and r.get("tool") == "read_archive_document" for r in sg_16["rejected_tool_calls"])
    finally:
        vm_g16.close()

    # B) Grup 19 msg 305 örüntüsü: search_archive bütçe aşımıyla step=14'te reddedilir
    vm_g19, arch_g19 = _make_vm(tmp_path / "g19")
    try:
        s_id, s_ver = _seed_doc(
            vm_g19,
            arch_g19,
            rel_path="Projeler/Bağcılar - Talu Tekstil/ozet.pdf",
            text="Bağcılar - Talu Tekstil şantiyesi genel bilgi özeti.",
        )
        vm_g19.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: (
            [
                SearchHit(
                    doc_id=s_id,
                    file_path=str((arch_g19 / "Projeler/Bağcılar - Talu Tekstil/ozet.pdf").resolve()),
                    file_name="ozet.pdf",
                    chunk_id=1,
                    chunk_index=0,
                    score=0.9,
                    search_source="fts5",
                    snippet="Bağcılar - Talu Tekstil şantiyesi genel bilgi özeti.",
                    page_number=1,
                    version_id=s_ver,
                )
            ]
            if query.endswith(" 1")
            else []
        )
        monkeypatch.setattr(
            "services.general_assistant_service.LookupBudget",
            lambda *a, **kw: LookupBudget(max_calls=12, max_seconds=120),
        )

        def _g19_handler(prompt: str, call_no: int) -> str:
            if call_no in {1, 2}:
                return json.dumps({"tool": "search_archive", "args": {"query": "Talu Tekstil 1"}}, ensure_ascii=False)
            if 3 <= call_no <= 13:
                return json.dumps({"tool": "search_archive", "args": {"query": f"Talu Tekstil {call_no - 1}"}}, ensure_ascii=False)
            if call_no == 14:
                return json.dumps({"tool": "search_archive", "args": {"query": "Bağcılar Talu Tekstil SGK kapanış"}}, ensure_ascii=False)
            return "Bağcılar - Talu Tekstil şantiyesi için SGK kapanış tarihi mevcut kayıtlarda görülmemiştir."

        vm_g19.engine.provider = _ScriptedAssistantProvider(_g19_handler)
        events_19 = list(
            vm_g19.query_vm.assistant_service.stream_run(
                question="Bağcılar - Talu Tekstil şantiyesinde sgk dosyası hangi tarihte kapandı",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
                max_steps=16,
            )
        )
        done_19 = next(e["payload"] for e in events_19 if e.get("type") == "done")
        assert done_19["status"] == "partial"
        assert done_19["coverage"]["verified"] is False
        assert done_19["coverage"]["response_tier"] == "partial"
        ep_19 = done_19["coverage"]["execution_plan"]
        assert any(r.get("step") == 14 and r.get("tool") == "search_archive" for r in ep_19["rejected_tool_calls"])
        assert [a["step"] for a in ep_19["model_actions"]] == list(range(1, 16))
        assert ep_19["model_actions"][13]["status"] == "rejected"
        assert "Kapsam ve Reddedilen Adımlar" in done_19["answer_text"]
        assert "14. adım" in done_19["answer_text"]
        assert "search_archive" in done_19["answer_text"]
    finally:
        vm_g19.close()


def test_group21_hr_igb_absence_and_lookup_budget_ever_limited_trace(tmp_path: Path):
    from services.answer_validation import answer_indicates_missing_info

    # 1) LookupBudget.claim_grace_read() bütçe sınırına çarpıldığı bilgisini (ever_limited) silmemeli
    budget = LookupBudget(max_calls=1, max_seconds=60)
    assert budget.ever_limited is False
    assert budget.claim() is True
    assert budget.claim() is False
    assert budget.limited is True
    assert budget.ever_limited is True
    assert budget.claim_grace_read() is True
    assert budget.limited is False
    assert budget.ever_limited is True

    # 2) Grup 21 msg 341 örüntüsü: İGB/personel dosyası bulunamadı -> applicable=True, all_verified=False, partial
    igb_q = "rams ayazağa şantiyesindeki igb dosyasında olan isimlerin personel dosyasında ki en son ki iş sözleşmelerini klasör oluştur"
    igb_ans = "Rams Ayazağa şantiyesine ait İGB ve personel iş sözleşmesi dosyaları arşivde bulunamamıştır."
    igb_real_ans = (
        "Rams Ayazağa şantiyesindeki İGB dosyasında yer alan isimlere ilişkin en son iş sözleşmeleri "
        "arşivde yer almamaktadır ve bu bilgilere ulaşılamamıştır."
    )
    igb_ev = [
        {
            "source_type": "archive",
            "doc_id": 501,
            "file_name": "Rams_Ayazaga_Sondaj_Raporu.pdf",
            "text": "Rams Ayazağa şantiyesi zemin etüt ve sondaj verileri.",
        }
    ]
    assert answer_indicates_missing_info(igb_ans) is True
    assert answer_indicates_missing_info(igb_real_ans) is True

    gc_21 = verify_question_grounding(
        igb_q,
        igb_ans,
        igb_ev,
        knowledge_type="archive",
        executed_tools=["search_archive"],
    )
    assert gc_21["applicable"] is True
    assert gc_21["all_verified"] is False
    assert gc_21["whole_abstained"] is True

    gc_21_real = verify_question_grounding(
        igb_q,
        igb_real_ans,
        igb_ev,
        knowledge_type="archive",
        executed_tools=["search_archive"],
    )
    assert gc_21_real["applicable"] is True
    assert gc_21_real["all_verified"] is False
    assert gc_21_real["whole_abstained"] is True

    # Model yokluk bildirmese bile yalnızca teknik sondaj/zemin etüt raporu İGB/iş sözleşmesi kanıtı sayılmamalı
    gc_21_non_abstained = verify_question_grounding(
        igb_q,
        "Rams Ayazağa şantiyesi için arşivde dosya kaydı mevcuttur.",
        igb_ev,
        knowledge_type="archive",
        executed_tools=["search_archive"],
    )
    assert gc_21_non_abstained["applicable"] is True
    assert gc_21_non_abstained["all_verified"] is False

    vm, arch_dir = _make_vm(tmp_path / "g21")
    try:
        d_id, d_ver = _seed_doc(
            vm,
            arch_dir,
            rel_path="Projeler/Rams Ayazağa/Rams_Ayazaga_Sondaj_Raporu.pdf",
            text="Rams Ayazağa şantiyesi zemin etüt ve sondaj verileri.",
        )
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(
                doc_id=d_id,
                file_path=str((arch_dir / "Projeler/Rams Ayazağa/Rams_Ayazaga_Sondaj_Raporu.pdf").resolve()),
                file_name="Rams_Ayazaga_Sondaj_Raporu.pdf",
                chunk_id=1,
                chunk_index=0,
                score=0.88,
                search_source="fts5",
                snippet="Rams Ayazağa şantiyesi zemin etüt ve sondaj verileri.",
                page_number=1,
                version_id=d_ver,
            )
        ]

        def _g21_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Rams Ayazağa igb personel sözleşme"}}, ensure_ascii=False)
            return igb_ans

        vm.engine.provider = _ScriptedAssistantProvider(_g21_handler)
        ev_21 = list(
            vm.query_vm.assistant_service.stream_run(
                question=igb_q,
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_21 = next(e["payload"] for e in ev_21 if e.get("type") == "done")
        assert done_21["status"] == "partial"
        assert done_21["coverage"]["verified"] is False
        assert done_21["coverage"]["response_tier"] == "partial"
        assert done_21["coverage"]["execution_plan"]["grounding_check"]["applicable"] is True
        assert done_21["coverage"]["execution_plan"]["grounding_check"]["all_verified"] is False
        assert done_21["coverage"]["execution_plan"]["grounding_check"]["whole_abstained"] is True

        def _g21_real_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Rams Ayazağa igb personel sözleşme"}}, ensure_ascii=False)
            return igb_real_ans

        vm.engine.provider = _ScriptedAssistantProvider(_g21_real_handler)
        ev_21_real = list(
            vm.query_vm.assistant_service.stream_run(
                question=igb_q,
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_21_real = next(e["payload"] for e in ev_21_real if e.get("type") == "done")
        assert done_21_real["status"] == "partial"
        assert done_21_real["coverage"]["verified"] is False
        assert done_21_real["coverage"]["response_tier"] == "partial"
        assert done_21_real["coverage"]["execution_plan"]["grounding_check"]["applicable"] is True
        assert done_21_real["coverage"]["execution_plan"]["grounding_check"]["all_verified"] is False
        assert done_21_real["coverage"]["execution_plan"]["grounding_check"]["whole_abstained"] is True
    finally:
        vm.close()


def test_group16_msg285_287_lawsuit_summary_and_negative_expert_report(tmp_path: Path):
    form_text = "Form No.2 Teklif Sahibinin Dava Geçmişi: Hasan Yazar — Bakırköy 3. İş Mahkemesi."
    form_ev = {
        "source_type": "archive",
        "doc_id": 8267,
        "file_name": "teklif sahibinin dava geçmişi.docx",
        "file_path": "İhale/teklif sahibinin dava geçmişi.docx",
        "text": form_text,
    }
    gc_287 = verify_question_grounding(
        "daavada bilir kişi raporu düzenlendimi",
        "Mevcut kayıtlarda bilirkişi raporu düzenlendiğine dair bilgi/belge bulunmamaktadır.",
        [form_ev],
        knowledge_type="archive",
        executed_tools=["search_archive"],
    )
    assert gc_287["applicable"] is True
    assert gc_287["all_verified"] is False
    assert gc_287["whole_abstained"] is True

    vm, arch_dir = _make_vm(tmp_path / "g16_285_287")
    try:
        form_id, form_ver = _seed_doc(
            vm,
            arch_dir,
            rel_path="İhale/teklif sahibinin dava geçmişi.docx",
            text=form_text,
            category=FileCategory.WORD,
        )
        metraj_id, metraj_ver = _seed_doc(
            vm,
            arch_dir,
            rel_path="Projeler/Alibeyköy_Metraj.xlsx",
            text="Alibeyköy şantiyesi metraj cetveli.",
            category=FileCategory.EXCEL,
        )
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(
                doc_id=form_id,
                file_path=str((arch_dir / "İhale/teklif sahibinin dava geçmişi.docx").resolve()),
                file_name="teklif sahibinin dava geçmişi.docx",
                chunk_id=1,
                chunk_index=0,
                score=0.92,
                search_source="fts5",
                snippet=form_text,
                page_number=1,
                version_id=form_ver,
            ),
            SearchHit(
                doc_id=metraj_id,
                file_path=str((arch_dir / "Projeler/Alibeyköy_Metraj.xlsx").resolve()),
                file_name="Alibeyköy_Metraj.xlsx",
                chunk_id=2,
                chunk_index=0,
                score=0.45,
                search_source="fts5",
                snippet="Alibeyköy şantiyesi metraj cetveli.",
                page_number=1,
                version_id=metraj_ver,
            ),
        ]

        # Grup 16 msg 285: Dava dosyası özeti isteğinde yalnızca kısa Form No.2 varsa verified olmamalı
        def _g285_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Hasan Yazar dava dosyası"}}, ensure_ascii=False)
            return (
                "Hasan Yazar hakkında yalnızca kısa ihale beyanı (Form No.2: Bakırköy 3. İş Mahkemesi) "
                "görülmektedir; tam dava dosyası arşivde yer almamaktadır."
            )

        vm.engine.provider = _ScriptedAssistantProvider(_g285_handler)
        ev_285 = list(
            vm.query_vm.assistant_service.stream_run(
                question="hasan yazar dava dosyasını özetlermisin",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_285 = next(e["payload"] for e in ev_285 if e.get("type") == "done")
        assert done_285["status"] == "partial"
        assert done_285["coverage"]["verified"] is False
        assert done_285["coverage"]["response_tier"] != "verified"
        assert done_285["coverage"]["response_tier"] == "partial"
        assert done_285["coverage"]["execution_plan"]["grounding_check"]["applicable"] is True
        assert done_285["coverage"]["execution_plan"]["grounding_check"]["all_verified"] is False

        # Grup 16 msg 287: Bilirkişi raporu olumsuz yanıtı -> partial / response_tier != "verified"
        def _g287_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Hasan Yazar bilirkişi raporu"}}, ensure_ascii=False)
            return "Mevcut kayıtlarda bilirkişi raporu düzenlendiğine dair bilgi/belge bulunmamaktadır."

        vm.engine.provider = _ScriptedAssistantProvider(_g287_handler)
        ev_287 = list(
            vm.query_vm.assistant_service.stream_run(
                question="daavada bilir kişi raporu düzenlendimi",
                conversation_history=[
                    {"role": "user", "content": "hasan yazar dava dosyasını özetlermisin"},
                    {"role": "assistant", "content": done_285["answer_text"]},
                ],
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_287 = next(e["payload"] for e in ev_287 if e.get("type") == "done")
        assert done_287["status"] == "partial"
        assert done_287["coverage"]["verified"] is False
        assert done_287["coverage"]["response_tier"] != "verified"
        assert done_287["coverage"]["response_tier"] == "partial"
        assert done_287["coverage"]["execution_plan"]["grounding_check"]["applicable"] is True
        assert done_287["coverage"]["execution_plan"]["grounding_check"]["all_verified"] is False
        assert done_287["coverage"]["execution_plan"]["grounding_check"]["whole_abstained"] is True
    finally:
        vm.close()


def test_group19_msg303_targetless_archive_listing_unverified_tier(tmp_path: Path):
    listing_ev = [
        {
            "source_type": "archive",
            "doc_id": 101,
            "file_name": "ozet_a.pdf",
            "file_path": "Projeler/Bağcılar - Talu Tekstil/ozet_a.pdf",
            "text": "Bağcılar - Talu Tekstil projesi özet kaydı.",
        },
        {
            "source_type": "archive",
            "doc_id": 102,
            "file_name": "ozet_b.pdf",
            "file_path": "Projeler/Göktürk - İnter Yapı/ozet_b.pdf",
            "text": "Göktürk - İnter Yapı projesi özet kaydı.",
        },
    ]
    gc_303 = verify_question_grounding(
        "mevcut projeleri listele",
        "Arşivde kayıtlı projeler: Bağcılar - Talu Tekstil ve Göktürk - İnter Yapı.",
        listing_ev,
        knowledge_type="archive",
        executed_tools=["search_archive"],
    )
    assert gc_303["applicable"] is False

    vm, arch_dir = _make_vm(tmp_path / "g19_303")
    try:
        d1_id, d1_ver = _seed_doc(
            vm,
            arch_dir,
            rel_path="Projeler/Bağcılar - Talu Tekstil/ozet_a.pdf",
            text="Bağcılar - Talu Tekstil projesi özet kaydı.",
        )
        d2_id, d2_ver = _seed_doc(
            vm,
            arch_dir,
            rel_path="Projeler/Göktürk - İnter Yapı/ozet_b.pdf",
            text="Göktürk - İnter Yapı projesi özet kaydı.",
        )
        vm.engine.search_hybrid_rrf = lambda query, top_k=10, rrf_k=60: [
            SearchHit(
                doc_id=d1_id,
                file_path=str((arch_dir / "Projeler/Bağcılar - Talu Tekstil/ozet_a.pdf").resolve()),
                file_name="ozet_a.pdf",
                chunk_id=1,
                chunk_index=0,
                score=0.9,
                search_source="fts5",
                snippet="Bağcılar - Talu Tekstil projesi özet kaydı.",
                page_number=1,
                version_id=d1_ver,
            ),
            SearchHit(
                doc_id=d2_id,
                file_path=str((arch_dir / "Projeler/Göktürk - İnter Yapı/ozet_b.pdf").resolve()),
                file_name="ozet_b.pdf",
                chunk_id=2,
                chunk_index=0,
                score=0.85,
                search_source="fts5",
                snippet="Göktürk - İnter Yapı projesi özet kaydı.",
                page_number=1,
                version_id=d2_ver,
            ),
        ]

        def _listing_handler(_prompt: str, call_no: int) -> str:
            if call_no == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "mevcut projeler"}}, ensure_ascii=False)
            return "Arşivde kayıtlı projeler: Bağcılar - Talu Tekstil ve Göktürk - İnter Yapı."

        vm.engine.provider = _ScriptedAssistantProvider(_listing_handler)
        ev_303 = list(
            vm.query_vm.assistant_service.stream_run(
                question="mevcut projeleri listele",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_303 = next(e["payload"] for e in ev_303 if e.get("type") == "done")
        assert done_303["status"] == "completed"
        assert done_303["coverage"]["knowledge_type"] == "archive"
        assert done_303["coverage"]["execution_plan"]["grounding_check"]["applicable"] is False
        assert done_303["coverage"]["grounding_applied"] is False
        assert done_303["coverage"]["response_tier"] != "verified"
        assert done_303["coverage"]["response_tier"] == "unverified"
    finally:
        vm.close()
