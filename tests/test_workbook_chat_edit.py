"""Yüklenen çalışma kitaplarını (özellikle gerçek .xls) sohbet üzerinden düzenleme, doğrulama ve teslim etme testleri."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient

from services.auth_service import AuthService

from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.output_validator import validate_output_file
from services.workbook_edit_service import (
    OLE2_MAGIC,
    WorkbookEditService,
    compute_file_sha256,
    shift_excel_formula,
)
from tests.test_multi_person_profile_010 import _DummyProvider, _build_temp_app
from views.web_view import create_app

REAL_XLS_PATH = Path(r"C:\Users\halit\OneDrive\Masaüstü\Mazot fifo MiktarliTutarliRapor.xls")


class _WorkbookAwareScriptedProvider(_DummyProvider):
    """İstemdeki oturum çalışma kitabı bağlamını okuyarak yapılandırılmış `edit_uploaded_workbook` planı üreten test sağlayıcısı."""

    def __init__(self, *, use_local: bool = True) -> None:
        self.prompts: list[str] = []
        self.use_local = use_local
        self.default_api_model = ""
        self.gemini_api_key = "test-key"
        self.last_cloud_backend = None

    def _select_provider(
        self,
        question: str,
        raw_texts: Any,
        doc_ids_and_names: Any,
        doc_confidentialities: dict[int, Any],
        prefer_cloud: bool = True,
        explicit_confidential: bool = False,
    ) -> tuple[str, list[str]]:
        return ("local_qwen3" if self.use_local else "cloud_gemini"), []

    @staticmethod
    def _extract_section(prompt: str, marker: str) -> str:
        if marker not in prompt:
            return ""
        return prompt.split(marker, 1)[1]

    def _next_reply(self, prompt: str) -> str:
        self.prompts.append(prompt)
        req_block = self._extract_section(prompt, "KULLANICI İSTEĞİ:")
        user_q = req_block.split("\n\n", 1)[0].strip()
        has_tool_result = "ARAÇ SONUCU (edit_uploaded_workbook):" in prompt

        if has_tool_result:
            res_tail = prompt.rsplit("ARAÇ SONUCU (edit_uploaded_workbook):", 1)[-1]
            if "HATA (" in res_tail:
                return (
                    "Çalışma kitabı işlemi başarısız oldu veya doğrulamadan geçemedi. "
                    "Herhangi bir indirme bağlantısı oluşturulmadı."
                )
            if "BAŞARILI:" in res_tail:
                dl = ""
                for ln in res_tail.splitlines():
                    if "/api/export/file/" in ln:
                        dl = ln.strip()
                        break
                return (
                    "İstenen çalışma kitabı düzenlemesi uygulandı, yeniden açılarak doğrulandı ve teslim edildi.\n\n"
                    + (dl or "")
                )
            return "Lütfen soruyu yanıtlayın."

        low_q = user_q.lower()
        if "j6:j8" in low_q:
            return json.dumps(
                {
                    "tool": "edit_uploaded_workbook",
                    "args": {
                        "sheet_name": "Rapor",
                        "operation": "extend_formulas",
                        "target_range": "J6:J8",
                        "source_row": 5,
                    },
                },
                ensure_ascii=False,
            )
        if "j4180:j4188" in low_q and "m4180:m4188" in low_q:
            return json.dumps(
                {
                    "tool": "edit_uploaded_workbook",
                    "args": {
                        "sheet_name": "Rapor",
                        "operation": "extend_formulas",
                        "target_range": "J4180:J4188, M4180:M4188",
                        "source_row": 4179,
                    },
                    "status_note": "Rapor!J4180:J4188 ve Rapor!M4180:M4188 formülleri 4179. satırdan uzatılıyor.",
                },
                ensure_ascii=False,
            )
        if "4188" in low_q and ("uzat" in low_q or "formul" in low_q or "formül" in low_q):
            return json.dumps(
                {
                    "tool": "edit_uploaded_workbook",
                    "args": {
                        "sheet_name": "Rapor",
                        "operation": "extend_formulas",
                        "end_row": 4188,
                    },
                    "status_note": "Rapor sayfasındaki formül örüntüsü ve hedef aralık inceleniyor.",
                },
                ensure_ascii=False,
            )
        if any(k in low_q for k in ("dışarı aktar", "disari aktar", "şekli değişmiş", "sekli degismis", "önceki gibi yap", "onceki gibi yap")):
            return json.dumps(
                {
                    "tool": "edit_uploaded_workbook",
                    "args": {"operation": "export_copy"},
                    "status_note": "Oturumda sabitlenen çalışma kitabı üzerinden işlem sürdürülüyor.",
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "tool": "edit_uploaded_workbook",
                "args": {"operation": "extend_formulas", "sheet_name": "Rapor"},
            },
            ensure_ascii=False,
        )

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        yield {"type": "token", "delta": self._next_reply(prompt)}

    stream_gemini_api = stream_ollama_api


def _parse_ndjson(raw_text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in raw_text.splitlines() if line.strip()]


def _make_auth_headers(app_vm, client: TestClient, email: str = "editor@istanbulzemin.test") -> dict[str, str]:
    cat = app_vm.engine.catalog
    auth = getattr(app_vm, "auth_service", None) or AuthService(cat)
    pw = "test-password-123"
    auth.create_user(
        email=email,
        full_name="Test Mühendisi",
        password=pw,
        role="admin",
    )
    login_resp = client.post("/api/auth/login", json={"email": email, "password": pw})
    assert login_resp.status_code == 200, login_resp.text
    return {}


def test_shift_excel_formula_preserves_relative_absolute_and_mixed_refs():
    assert shift_excel_formula("=+H4179*I4179", row_delta=1) == "=+H4180*I4180"
    assert shift_excel_formula("=+$F$4087", row_delta=9) == "=+$F$4087"
    assert shift_excel_formula("=$E4179*F$4179", row_delta=5) == "=$E4184*F$4179"
    assert shift_excel_formula('=IF(H4179>0,"H4179",Rapor!I4179)', row_delta=2) == '=IF(H4181>0,"H4179",Rapor!I4181)'


def test_excel_worker_only_receives_local_workbook_copies(tmp_path: Path):
    upload_dir = tmp_path / "chat_uploads"
    upload_dir.mkdir()
    source = upload_dir / "orijinal.xls"
    original = OLE2_MAGIC + b"source"
    updated = OLE2_MAGIC + b"edited"
    source.write_bytes(original)
    work_dir = tmp_path / "wb_edits"
    work_dir.mkdir()
    work = work_dir / source.name
    work.write_bytes(original)
    inputs = []

    def run(payload):
        key = "source_path" if payload["action"] == "inspect" else "work_path"
        staged = Path(payload[key])
        inputs.append(staged)
        assert staged.is_relative_to(Path(tempfile.gettempdir()).resolve())
        assert staged not in (source, work)
        assert staged.suffix == ".xls"
        assert staged.read_bytes() == original
        if payload["action"] == "edit_and_verify":
            staged.write_bytes(updated)
        return {"ok": True, "snapshot": {"file_format": 56}}

    editor = WorkbookEditService(com_runner=run)
    digest = compute_file_sha256(source)
    inspected = editor.inspect_workbook(source, expected_sha256=digest)
    assert inspected["source_path"] == str(source)
    assert inspected["source_sha256"] == digest
    editor._run_worker({"action": "edit_and_verify", "work_path": str(work)}, input_sha256=digest)
    assert work.read_bytes() == updated
    assert source.read_bytes() == original
    assert len(inputs) == 2
    assert not any(path.exists() for path in inputs)


def test_validator_rejects_xlsx_disguised_as_xls(tmp_path: Path):
    fake_xls = tmp_path / "sahte_donusum.xls"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Deneme"
    wb.save(fake_xls)
    wb.close()

    res = validate_output_file(fake_xls, expected_type="xls")
    assert res["valid"] is False
    assert any("sessiz biçim dönüşümü" in e.lower() or "zip/ooxml" in e.lower() for e in res["errors"])


def test_multiple_uploaded_workbooks_ask_clarification_and_never_select_archive_namesake(tmp_path: Path):
    _, vm, cat = _build_temp_app(tmp_path)
    vm.engine.provider = _WorkbookAwareScriptedProvider()

    # Arşivde aynı adlı belge bulundur (kendiliğinden asla seçilmemeli)
    arch_file = tmp_path / "archive" / "Mazot fifo MiktarliTutarliRapor.xls"
    arch_file.parent.mkdir(parents=True, exist_ok=True)
    arch_file.write_bytes(OLE2_MAGIC + b"\x00" * 128)
    cat.upsert_document(
        FileInventoryRecord(
            path=str(arch_file),
            name=arch_file.name,
            extension=".xls",
            category=FileCategory.EXCEL,
            size_bytes=arch_file.stat().st_size,
            modified_at="2026-05-01T10:00:00Z",
            sha256="archive-namesake-sha",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=1,
        ),
        [ExtractedChunk(chunk_index=0, text="Arşiv kopyası", char_start=0, char_end=13, page_number=1, section_title="Rapor")],
        [],
    )

    wb_a = tmp_path / "a.xlsx"
    wb_b = tmp_path / "b.xlsx"
    for p, title in ((wb_a, "Dosya A"), (wb_b, "Dosya B")):
        wb = openpyxl.Workbook()
        wb.active["A1"] = title
        wb.save(p)
        wb.close()

    att_a = vm.query_vm.upload_chat_attachment(file_name="Rapor_A.xlsx", data=wb_a.read_bytes(), session_id="s-multi")
    att_b = vm.query_vm.upload_chat_attachment(file_name="Rapor_B.xlsx", data=wb_b.read_bytes(), session_id="s-multi")

    evs = list(
        vm.query_vm.stream_assistant(
            "Bu dosyadaki formülleri 4188. satıra kadar uzat",
            session_id="s-multi",
            attachment_ids=[att_a["attachment_id"], att_b["attachment_id"]],
            allow_archive_search=True,
        )
    )
    done = next(e["payload"] for e in evs if e.get("type") == "done")
    assert done["status"] == "needs_clarification"
    assert done["file_exports"] == []
    assert "Rapor_A.xlsx" in done["answer_text"]
    assert "Rapor_B.xlsx" in done["answer_text"]

    # Hiç yükleme yapılmamış oturumda aynı adlı arşiv belgesi varken bile kendiliğinden seçilmemeli
    evs_no_att = list(
        vm.query_vm.stream_assistant(
            "Mazot fifo MiktarliTutarliRapor.xls dosyasını düzelt ve dışarı aktar",
            session_id="s-empty",
            allow_archive_search=True,
        )
    )
    done_no_att = next(e["payload"] for e in evs_no_att if e.get("type") == "done")
    assert done_no_att["status"] == "failed"
    assert done_no_att["file_exports"] == []
    assert "Dosya hazır" not in done_no_att["answer_text"]


def test_editor_unavailable_returns_explicit_error_without_download_link_or_xlsx_conversion(tmp_path: Path):
    _, vm, _ = _build_temp_app(tmp_path)
    vm.engine.provider = _WorkbookAwareScriptedProvider()
    vm.query_vm.assistant_service.workbook_editor = WorkbookEditService(editor_available=False)

    dummy_xls = OLE2_MAGIC + b"\x00" * 512
    att = vm.query_vm.upload_chat_attachment(
        file_name="Ornek_Rapor.xls",
        data=dummy_xls,
        session_id="s-unavail",
    )

    evs = list(
        vm.query_vm.stream_assistant(
            "Rapor!J4180:J4188 ve Rapor!M4180:M4188 aralığına 4179. satırdaki formülleri uzat",
            session_id="s-unavail",
            attachment_ids=[att["attachment_id"]],
        )
    )
    done = next(e["payload"] for e in evs if e.get("type") == "done")
    assert done["status"] == "failed"
    assert done["file_exports"] == []
    assert done["coverage"].get("validation_rejected") is True
    assert "Düzenleyici Kullanılamıyor" in done["answer_text"]
    assert "Dosya hazır" not in done["answer_text"]
    assert "/api/export/file/" not in done["answer_text"]


def test_post_save_verification_failure_blocks_delivery_and_keeps_source_unchanged(tmp_path: Path):
    _, vm, _ = _build_temp_app(tmp_path)
    vm.engine.provider = _WorkbookAwareScriptedProvider()

    src_xlsx = tmp_path / "src_check.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rapor"
    ws["H5"] = 10
    ws["I5"] = 2.5
    ws["J5"] = "=+H5*I5"
    wb.save(src_xlsx)
    wb.close()

    att = vm.query_vm.upload_chat_attachment(
        file_name="src_check.xlsx",
        data=src_xlsx.read_bytes(),
        session_id="s-vfail",
    )
    stored_src = Path(
        vm.query_vm.attachment_service.get_attachments([att["attachment_id"]])[0]["stored_path"]
    )
    sha_before = compute_file_sha256(stored_src)

    # Doğrulamadan kasıtlı başarısız dönen kontrolcü enjekte et
    vm.query_vm.assistant_service._workbook_post_save_verifier = lambda _ctx: [
        "Simüle edilen kontrol hatası: dip toplam beklenen formülle uyuşmadı."
    ]

    evs = list(
        vm.query_vm.stream_assistant(
            "Rapor!J6:J8 aralığına 5. satırdaki formülü uzat",
            session_id="s-vfail",
            attachment_ids=[att["attachment_id"]],
        )
    )
    done = next(e["payload"] for e in evs if e.get("type") == "done")
    assert done["status"] == "failed"
    assert done["file_exports"] == []
    assert done["coverage"].get("validation_rejected") is True
    assert "Doğrulama Başarısız" in done["answer_text"]
    assert "Dosya hazır" not in done["answer_text"]
    assert compute_file_sha256(stored_src) == sha_before


@pytest.mark.skipif(not REAL_XLS_PATH.is_file(), reason="Gerçek test .xls dosyası bu ortamda yok.")
def test_real_xls_chat_edit_clarification_sticky_followup_verify_and_download_e2e(tmp_path: Path):
    avail = WorkbookEditService().check_editor_availability(".xls")
    if not avail.get("available"):
        pytest.skip(f"Excel COM bu ortamda kullanılamıyor: {avail.get('reason')}")

    desktop_sha_before = compute_file_sha256(REAL_XLS_PATH)

    client, vm, cat = _build_temp_app(tmp_path)
    provider = _WorkbookAwareScriptedProvider(use_local=True)
    vm.engine.provider = provider

    # Arşivde bilerek aynı ada sahip sahte bir kayıt oluştur — sohbet eki yerine arşiv seçilmemeli!
    fake_archive = tmp_path / "archive" / REAL_XLS_PATH.name
    fake_archive.parent.mkdir(parents=True, exist_ok=True)
    fake_archive.write_bytes(OLE2_MAGIC + b"\x00" * 64)
    cat.upsert_document(
        FileInventoryRecord(
            path=str(fake_archive),
            name=fake_archive.name,
            extension=".xls",
            category=FileCategory.EXCEL,
            size_bytes=fake_archive.stat().st_size,
            modified_at="2026-05-01T10:00:00Z",
            sha256="fake-archive-copy-sha",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=1,
        ),
        [ExtractedChunk(chunk_index=0, text="Eski arşiv sürümü", char_start=0, char_end=17, page_number=1, section_title="Rapor")],
        [],
    )

    _make_auth_headers(vm, client)

    sid = "real-xls-edit-session-1"
    # Normal sohbet yükleme yoluyla gerçek .xls dosyasını yükle
    with REAL_XLS_PATH.open("rb") as fh:
        up_resp = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": REAL_XLS_PATH.name},
            content=fh.read(),
            headers={"Content-Type": "application/vnd.ms-excel"},
        )
    assert up_resp.status_code == 200, up_resp.text
    att_dto = up_resp.json()
    att_id = att_dto["attachment_id"]
    att_sha = att_dto["sha256"]
    assert att_sha == desktop_sha_before

    # 1. Mesaj: Belirsiz formül uzatma isteği -> Odaklı tek soru sormalı, tüm A:T'ye yazmamalı
    r1 = client.post(
        "/api/assistant/stream",
        json={
            "session_id": sid,
            "question": "Rapor sayfasının görünümü aynı kalsın, mevcut formülleri 4188. satıra kadar uzat",
            "attachment_ids": [att_id],
            "allow_archive_search": True,
            "allow_web_search": False,
        },
    )
    assert r1.status_code == 200
    evs1 = _parse_ndjson(r1.text)
    done1 = next(e["payload"] for e in evs1 if e.get("type") == "done")
    assert done1["status"] == "needs_clarification"
    assert done1["file_exports"] == []
    assert "4180:4188" in done1["answer_text"]
    assert "4203" in done1["answer_text"]
    assert len(done1.get("interactive_cards") or []) >= 1

    # 2. Mesaj: Yeniden yüklemeden yalnızca "dışarı aktar" -> Aynı attachment_id ve SHA-256'ya bağlı kalmalı
    r2 = client.post(
        "/api/assistant/stream",
        json={
            "session_id": sid,
            "question": "dışarı aktar",
            "attachment_ids": [],
            "allow_archive_search": True,
            "allow_web_search": False,
        },
    )
    assert r2.status_code == 200
    evs2 = _parse_ndjson(r2.text)
    done2 = next(e["payload"] for e in evs2 if e.get("type") == "done")
    assert done2["status"] == "needs_clarification"
    assert done2["file_exports"] == []
    assert att_id in done2["answer_text"] or att_sha[:12] in done2["answer_text"]
    assert f"attachment_id={att_id}" in provider.prompts[-2]
    assert f"sha256={att_sha}" in provider.prompts[-2]

    # 3. Mesaj: Açık hedef aralık ve kaynak formül seçimiyle devam et
    r3 = client.post(
        "/api/assistant/stream",
        json={
            "session_id": sid,
            "question": "Rapor!J4180:J4188 ve Rapor!M4180:M4188 aralığına 4179. satırdaki formülleri uzat",
            "attachment_ids": [],
            "allow_archive_search": True,
            "allow_web_search": False,
        },
    )
    assert r3.status_code == 200
    evs3 = _parse_ndjson(r3.text)
    done3 = next(e["payload"] for e in evs3 if e.get("type") == "done")
    assert done3["status"] == "completed", done3
    assert len(done3["file_exports"]) == 1
    export_meta = done3["file_exports"][0]
    assert export_meta["extension"] == ".xls"
    assert export_meta["file_name"].lower().endswith(".xls")
    assert export_meta["source_attachment_id"] == att_id
    assert export_meta["source_sha256"] == att_sha
    assert export_meta["validation"]["valid"] is True

    # İndirme bağlantısını kontrol et
    dl_resp = client.get(export_meta["download_url"])
    assert dl_resp.status_code == 200
    assert dl_resp.content.startswith(OLE2_MAGIC)
    downloaded_xls = tmp_path / "downloaded_verified.xls"
    downloaded_xls.write_bytes(dl_resp.content)

    # İndirilen .xls dosyasını gerçek Excel COM ile bağımsız yeniden aç ve her ayrıntıyı denetle
    editor = WorkbookEditService()
    verify_res = editor.inspect_workbook(
        downloaded_xls,
        focus_sheet="Rapor",
        scan_start_row=4178,
        scan_end_row=4193,
        max_cols=20,
        sentinel_cells=[
            "I4179", "J4179", "L4179", "M4179",
            *[f"J{r}" for r in range(4180, 4189)],
            *[f"M{r}" for r in range(4180, 4189)],
            "A4180", "I4180", "L4180",
            "I4188", "L4188",
            "J4189", "M4189", "J4190", "M4190",
            "C4191", "G4191",
            "E4203", "G4203", "H4203", "J4203", "K4203", "M4203",
        ],
    )
    snap = verify_res["snapshot"]
    assert snap["file_format"] == 56
    assert snap["sheet_count"] == 25
    assert snap["has_vb_project"] is True
    assert snap["names_count"] == 7
    rapor_meta = next(s for s in snap["sheets"] if s["name"] == "Rapor")
    assert rapor_meta["shapes_count"] == 8

    sent = snap["focus_sheet"]["sentinels"]
    for row_n in range(4180, 4189):
        assert sent[f"J{row_n}"]["formula"] == f"=+H{row_n}*I{row_n}"
        assert sent[f"M{row_n}"]["formula"] == f"=+K{row_n}*L{row_n}"
        assert sent[f"M{row_n}"]["number_format"] == sent["M4179"]["number_format"]
    assert sent["J4180"]["number_format"] == sent["J4179"]["number_format"]
    assert sent["A4180"]["formula"] == ""
    assert sent["I4180"]["formula"] == ""
    assert sent["I4188"]["formula"] == ""
    assert sent["L4188"]["formula"] == ""
    assert sent["J4189"]["formula"] == ""
    assert sent["M4190"]["formula"] == ""
    # Sonraki kayıt ve 4203 dip toplamları yerinde ve bozulmamış olmalı
    assert sent["C4191"]["text"] == "Kaplaner"
    assert sent["G4191"]["formula"] == "=+E4191*F4191"
    assert sent["E4203"]["formula"] == "=SUM(E9:E4202)"
    assert sent["G4203"]["formula"] == "=SUM(G9:G4202)"
    assert sent["H4203"]["formula"] == "=SUM(H9:H4202)"
    assert sent["J4203"]["formula"] == "=SUM(J9:J4202)"
    assert sent["K4203"]["formula"] == "=+E4203-H4203"
    assert sent["M4203"]["formula"] == "=+G4203-J4203"
    assert snap["focus_sheet"]["error_cells"] == []

    # 4. Mesaj: "önceki gibi yap" / "dışarı aktar" tekrar dosya yüklemeden aynı orijinal kaynaktan üretilmeli
    r4 = client.post(
        "/api/assistant/stream",
        json={
            "session_id": sid,
            "question": "şekli değişmiş, önceki gibi yap ve dışarı aktar",
            "attachment_ids": [],
            "allow_archive_search": True,
            "allow_web_search": False,
        },
    )
    assert r4.status_code == 200
    evs4 = _parse_ndjson(r4.text)
    done4 = next(e["payload"] for e in evs4 if e.get("type") == "done")
    assert done4["status"] == "completed"
    assert done4["file_exports"][0]["source_attachment_id"] == att_id
    assert done4["file_exports"][0]["source_sha256"] == att_sha

    # Masaüstündeki gerçek kaynak dosyaya ve saklanan sohbet ekine kesinlikle yazılmamış olmalı
    assert compute_file_sha256(REAL_XLS_PATH) == desktop_sha_before
    stored_orig = Path(vm.query_vm.attachment_service.get_attachments([att_id])[0]["stored_path"])
    assert compute_file_sha256(stored_orig) == att_sha
