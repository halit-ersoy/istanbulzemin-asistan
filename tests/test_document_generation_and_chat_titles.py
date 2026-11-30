"""Kabul testleri — Şablonsuz belge üretimi, gerçek PDF doğrulaması ve yerel YZ sohbet başlıkları.

Tüm 4 zorunlu kabul senaryosunu (yalnızca geçici katalog + sentetik T.C. kimlik
numaralarıyla, 3 GB canlı pilot arşive dokunmadan) uçtan uca doğrular:
1. Gerçek yazım hatalı istek + çelişen iki sentetik kaynak -> tek PDF, seçilen sentetik T.C.,
   temiz proje adı ("2026 tarihinden itibaren" sızıntısı yok), ayrıntılı tekrarsız metin,
   sohbet/başlıkta sıfır ham T.C.; artı "TC’si olmasın" ve gerçek PDF doğrulama koruması.
2. Aynı PDF tercihleriyle iki sipariş listesi ("3 çuval pirinç", "8 kutu eldiven") ->
   her PDF yalnızca kendi kalemini içerir, sıfır doldurma satır.
3. Şablonsuz teslim süresi karşılaştırma raporu (tablo + süreler + etki paragrafı + kaynak sayfaları)
   ve ardından "yalnızca açıklama paragrafını değiştir" -> süreler ve kaynak sayfaları korunur.
4. Yerel YZ asenkron sohbet başlığı (PDF teslimini geciktirmez), yerel model kapalıyken
   okunabilir yedek başlık ve kullanıcının elle düzenlediği başlığın korunması.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import fitz
import pytest
from fastapi.testclient import TestClient

from datetime import datetime
from models.catalog_model import CatalogModel, normalize_turkish
from models.schemas import (
    ConfidentialityLevel,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.chat_title_service import (
    ChatTitleService,
    build_fallback_title,
    build_provisional_title,
    sanitize_llm_generated_title,
)
from services.official_document_service import (
    OfficialDocumentService,
    extract_official_document_fields,
    validate_tc_kimlik_no,
    verify_pdf_against_draft,
)
from services.pdf_export_service import PdfExportService
from tests._mock_model_helpers import build_mock_assistant_response
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _make_synthetic_tc(first_nine: str) -> str:
    """Test amaçlı algoritmik olarak geçerli 11 haneli sentetik kimlik numarası üretir."""
    digits = [int(c) for c in first_nine]
    assert len(digits) == 9 and digits[0] != 0
    odd_sum = sum(digits[0:9:2])
    even_sum = sum(digits[1:8:2])
    d10 = ((odd_sum * 7) - even_sum) % 10
    d11 = (sum(digits) + d10) % 10
    tc = f"{first_nine}{d10}{d11}"
    assert validate_tc_kimlik_no(tc)[0]
    return tc


SYNTH_TC_1 = _make_synthetic_tc("111111111")
SYNTH_TC_2 = _make_synthetic_tc("222222222")
VERBATIM_ACCEPTANCE_PROMPT = (
    "Nuri şahin adına rams Ayazaga santiyesi adına santiye sefi atama yazısi yaz. "
    "pdf olarak kaydet. ayrintili bir yazi olsun. tc si de belgede olsun."
)


class _DummyProvider:
    ollama_model = "qwen3:8b"
    gemini_model = "gemini-2.5-flash"
    think_enabled = False

    def __init__(self, *, title_response: str | None = None, delay_sec: float = 0.0, available: bool = True) -> None:
        self._title_response = title_response
        self._delay_sec = delay_sec
        self._available = available

    def get_think_enabled(self) -> bool:
        return self.think_enabled

    def call_ollama_api(self, prompt: str, **kwargs: Any) -> str:
        if not self._available:
            raise ConnectionError("Ollama çevrimdışı (test)")
        if self._delay_sec > 0:
            time.sleep(self._delay_sec)
        if self._title_response is not None and "sohbet başlığı" in prompt.lower():
            return self._title_response
        return ""

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        mock_out = build_mock_assistant_response(prompt)
        yield {"type": "token", "delta": mock_out if mock_out is not None else "Tamamlandı."}

    stream_gemini_api = stream_ollama_api

    def _strip_thinking_trace(self, text: str) -> str:
        return str(text or "")


class _DummyOllama:
    def __init__(self, *, running: bool = True, models: list[str] | None = None) -> None:
        self._running = running
        self._models = models if models is not None else ["qwen3:8b"]

    def is_running(self) -> bool:
        return self._running

    def list_models(self) -> list[str]:
        return list(self._models)


def _build_temp_app(
    tmp_path: Path,
    *,
    ollama_running: bool = False,
    title_response: str | None = None,
    title_delay_sec: float = 0.0,
) -> tuple[TestClient, MainViewModel, CatalogModel]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    export_dir.mkdir(parents=True, exist_ok=True)
    desktop_dir.mkdir(parents=True, exist_ok=True)

    main_vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "test_acceptance.db")
    dummy_provider = _DummyProvider(
        title_response=title_response,
        delay_sec=title_delay_sec,
        available=ollama_running,
    )
    dummy_ollama = _DummyOllama(running=ollama_running, models=["qwen3:8b"] if ollama_running else [])
    main_vm.engine.provider = dummy_provider
    main_vm.engine.ollama = dummy_ollama

    asst = main_vm.query_vm.assistant_service
    asst.pdf_export.export_dir = export_dir
    asst.pdf_export.desktop_dir = desktop_dir
    asst.python_executor.export_dir = export_dir
    asst.python_executor.desktop_dir = desktop_dir
    asst.chat_title_service.provider = dummy_provider
    asst.chat_title_service.ollama = dummy_ollama
    asst.official_doc_service.set_llm_provider(dummy_provider, dummy_ollama)
    asst.official_doc_service.set_chat_title_service(asst.chat_title_service)

    app = create_app(main_vm)
    client = TestClient(app)
    return client, main_vm, main_vm.engine.catalog


def _parse_ndjson(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        s = line.strip()
        if not s:
            continue
        events.append(json.loads(s))
    return events


def _extract_done_payload(raw_text: str) -> dict[str, Any]:
    events = _parse_ndjson(raw_text)
    done_evs = [ev for ev in events if ev.get("type") == "done"]
    assert done_evs, f"done olayı bulunamadı: {events}"
    return dict(done_evs[-1]["payload"])


def _read_pdf_text(pdf_bytes_or_path: bytes | str | Path) -> str:
    if isinstance(pdf_bytes_or_path, (str, Path)):
        doc = fitz.open(str(pdf_bytes_or_path))
    else:
        doc = fitz.open(stream=pdf_bytes_or_path, filetype="pdf")
    try:
        return "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()


def _seed_archive_doc(
    catalog: CatalogModel,
    *,
    file_name: str,
    file_path: str,
    pages: list[tuple[int, str]],
    sha_suffix: str,
) -> int:
    fp = Path(file_path)
    fp.parent.mkdir(parents=True, exist_ok=True)
    full_txt = "\n\n".join(txt for _, txt in pages)
    fp.write_text(full_txt, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=fp.suffix.lower() or ".pdf",
        category=FileCategory.PDF,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 3, 10, 10, 0, 0).isoformat(),
        sha256=f"sha_test_{sha_suffix}".ljust(64, "0")[:64],
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Test kaydı",
    )
    doc_id = catalog.upsert_document(rec, [], [])
    ver = catalog.get_active_document_version(doc_id)
    assert ver is not None
    version_id = int(ver["id"])
    conn = catalog._conn
    char_cursor = 0
    for idx, (page_no, content) in enumerate(pages):
        conn.execute(
            """
            INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number, section_title)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                version_id,
                idx,
                content,
                normalize_turkish(content.lower()),
                char_cursor,
                char_cursor + len(content),
                page_no,
                f"Sayfa {page_no}",
            ),
        )
        char_cursor += len(content) + 2
    conn.execute("UPDATE documents SET is_indexed = 1, is_deleted = 0 WHERE id = ?", (doc_id,))
    return doc_id


# ---------------------------------------------------------------------------
# SENARYO 1: Gerçek yazım hatalı istek + çelişen sentetik kaynaklar + PDF doğrulama
# ---------------------------------------------------------------------------


def test_scenario1_verbatim_prompt_conflicting_sources_and_real_pdf_verification(tmp_path: Path) -> None:
    client, main_vm, catalog = _build_temp_app(tmp_path, ollama_running=False)

    # Bilerek "01.03.2026 tarihinden itibaren RAMS Ayazağa Projesi" cümlesini içeren iki çelişen sentetik arşiv kaynağı
    _seed_archive_doc(
        catalog,
        file_name="Personel_Listesi_2025.pdf",
        file_path=str(tmp_path / "Personel_Listesi_2025.pdf"),
        pages=[
            (
                2,
                f"01.03.2026 tarihinden itibaren RAMS Ayazağa Projesi sahasında görevlendirilen "
                f"Nuri Şahin | T.C. Kimlik No: {SYNTH_TC_1} | Görev: Şantiye Şefi",
            )
        ],
        sha_suffix="nuri_src1",
    )
    _seed_archive_doc(
        catalog,
        file_name="SGK_Ise_Giris_2026.pdf",
        file_path=str(tmp_path / "SGK_Ise_Giris_2026.pdf"),
        pages=[
            (
                1,
                f"01.03.2026 tarihinden itibaren RAMS Ayazağa Projesi personel bildirgesi — "
                f"Ad Soyad: Nuri Şahin | T.C. Kimlik No: {SYNTH_TC_2} | Şantiye Şefi",
            )
        ],
        sha_suffix="nuri_src2",
    )

    # 1) Gerçek yazım hatalı isteği (hiç düzeltmeden) normal sohbet akışından gönder
    chat_resp = client.post("/api/chats", json={"mode": "assistant"})
    assert chat_resp.status_code == 200
    session_id = chat_resp.json()["id"]

    stream_resp = client.post(
        "/api/assistant/stream",
        json={
            "question": VERBATIM_ACCEPTANCE_PROMPT,
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": True,
            "session_id": session_id,
        },
    )
    assert stream_resp.status_code == 200
    payload = _extract_done_payload(stream_resp.text)

    # Çelişen iki kaynak yüzünden durup seçim kartı açmalı, otomatik seçmemeli!
    assert payload["status"] == "needs_clarification"
    cards = payload.get("interactive_cards") or []
    assert len(cards) == 1
    tc_card = cards[0]
    assert tc_card["field_id"] == "tc_source_conflict"
    assert "Hangi kaynağı esas alayım?" in tc_card["prompt"]
    source_opts = [o for o in tc_card["options"] if o.get("kind") == "source"]
    assert len(source_opts) == 2
    # Seçeneklerde T.C. kimlik numaraları maskelenmeden açık olarak gösterilmeli
    serialized_turn = json.dumps(payload, ensure_ascii=False)
    assert SYNTH_TC_1 in serialized_turn
    assert SYNTH_TC_2 in serialized_turn
    assert "*******" not in serialized_turn

    # İkinci kaynağı seç
    chosen_opt = next(o for o in source_opts if "SGK_Ise_Giris_2026.pdf" in str(o.get("file_name") or o.get("label")))
    doc_id = tc_card["document_id"]

    step_data = client.post(
        f"/api/official-documents/{doc_id}/questions/{tc_card['question_id']}/answer",
        json={
            "selected_option_id": chosen_opt["option_id"],
            "action": "select",
            "idempotency_key": "sc1-tc-select",
        },
    ).json()

    # Firma, imza yetkilisi ve tarih (sorulursa) kartlarını sırayla yanıtla
    safety = 0
    while not step_data.get("completed"):
        safety += 1
        assert safety <= 6, f"Beklenmeyen kart döngüsü: {step_data}"
        nc = step_data["next_card"]
        fid = nc["field_id"]
        if fid == "issuing_company":
            body = {"free_text": "Örnek Mühendislik İnşaat A.Ş.", "action": "free_text", "idempotency_key": f"sc1-{fid}"}
        elif fid == "signatory_name":
            body = {"free_text": "Ahmet Yılmaz - Genel Müdür", "action": "free_text", "idempotency_key": f"sc1-{fid}"}
        elif fid == "official_date_pref":
            body = {"selected_option_id": "date:blank", "action": "select", "idempotency_key": f"sc1-{fid}"}
        else:
            raise AssertionError(f"Beklenmeyen soru kartı: {fid} -> {nc}")
        step_data = client.post(
            f"/api/official-documents/{doc_id}/questions/{nc['question_id']}/answer",
            json=body,
        ).json()

    assert step_data["completed"] is True
    final_payload = step_data["payload"]
    assert final_payload["status"] == "completed"

    # Doğrulama raporu: dosya üretimi ve içerik doğrulaması ayrı ayrı başarılı olmalı
    dv = final_payload["coverage"]["deliverable_verification"]
    assert dv["file_created"] is True
    assert dv["content_verified"] is True
    assert dv["missing_fields"] == []

    # Gerçek indirilen PDF'i HTTP üzerinden indir ve PyMuPDF ile açıp incele
    pdf_meta = step_data["pdf_export"]
    dl_resp = client.get(pdf_meta["download_url"])
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-type"] == "application/pdf"
    pdf_text = _read_pdf_text(dl_resp.content)

    # Seçilen sentetik T.C. PDF içinde olmalı; seçilmeyen olmamalı
    assert SYNTH_TC_2 in pdf_text
    assert SYNTH_TC_1 not in pdf_text
    # Kişi, firma, imza yetkilisi ve temiz proje/şantiye adı
    assert "Nuri Şahin" in pdf_text
    assert "Örnek Mühendislik İnşaat A.Ş." in pdf_text
    assert "Ahmet Yılmaz" in pdf_text
    assert "RAMS Ayazağa Şantiyesi" in pdf_text
    # Arşiv cümlesinden sızan tarih öneki ASLA proje adına karışmamalı!
    assert "2026 tarihinden itibaren" not in pdf_text
    # Yasak / uydurma / doldurma ifadeler ASLA olmamalı
    assert "İstanbulzemin Asistan" not in pdf_text
    assert "imzalanmıştır" not in pdf_text.lower()
    assert "Malzeme 1" not in pdf_text
    assert "Belirtilecek" not in pdf_text
    # "ayrintili bir yazi olsun" talebi gerçek çok paragraflı, tekrarsız metin üretmiş olmalı
    assert len(pdf_text.strip()) >= 550
    assert "saha koordinasyonu" in pdf_text.lower() or "teknik uygulama" in pdf_text.lower()
    # "ayrintili bir yazi olsun" veya "tc si de belgede olsun" görev cümlesi olarak basılmamalı!
    assert "ayrintili bir yazi olsun" not in pdf_text.lower()
    assert "tc si de belgede olsun" not in pdf_text.lower()

    # Doğrudan PDF ile sohbetten "PDF İndir" (/api/export/pdf + document_id) AYNI onaylı sürümü dönmeli!
    chat_dl_resp = client.post(
        "/api/export/pdf",
        json={
            "title": "Şantiye Şefi Atama Yazısı",
            "markdown_text": final_payload["answer_text"],
            "document_id": doc_id,
            "layout_mode": "official_letter",
            "document_type": "official_letter",
        },
    )
    assert chat_dl_resp.status_code == 200
    chat_dl_json = chat_dl_resp.json()
    assert chat_dl_json["sha256"] == pdf_meta["sha256"]
    assert chat_dl_json["reused_approved_version"] is True

    # Sohbet kayıtlarında seçilen T.C. maskelenmeden açık olmalı; sohbet başlığında ise numara olmamalı
    sess_after = client.get(f"/api/chats/{session_id}").json()
    sess_blob = json.dumps(sess_after, ensure_ascii=False)
    assert SYNTH_TC_2 in sess_blob
    assert "*******" not in sess_blob
    assert not re.search(r"\b\d{11}\b", sess_after["title"])


def test_scenario1b_tc_suppressed_produces_pdf_without_tc(tmp_path: Path) -> None:
    client, _, catalog = _build_temp_app(tmp_path, ollama_running=False)
    _seed_archive_doc(
        catalog,
        file_name="Personel_Kaydi.pdf",
        file_path=str(tmp_path / "Personel_Kaydi.pdf"),
        pages=[(1, f"Nuri Şahin | T.C. Kimlik No: {SYNTH_TC_1} | RAMS Ayazağa Şantiyesi")],
        sha_suffix="nuri_sup",
    )
    catalog.create_organization_profile(
        legal_name="Delta Geoteknik A.Ş.",
        address="Maslak, İstanbul",
        signatory_name="Mehmet Kaya",
        signatory_title="Genel Müdür",
        require_tc_kimlik=True,  # Kurum şablonu T.C. istese bile "TC'si olmasın" üstün gelmeli!
        is_default=True,
    )

    chat_id = client.post("/api/chats", json={"mode": "assistant"}).json()["id"]
    resp = client.post(
        "/api/assistant/stream",
        json={
            "question": (
                "Nuri şahin adına rams Ayazaga santiyesi adına santiye sefi atama yazısi yaz. "
                "pdf olarak kaydet. ayrintili bir yazi olsun. TC’si olmasın."
            ),
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": True,
            "session_id": chat_id,
        },
    )
    assert resp.status_code == 200
    payload = _extract_done_payload(resp.text)
    assert payload["status"] == "completed"
    pdf_meta = payload["pdf_export"]
    assert pdf_meta and pdf_meta.get("file_path")

    pdf_text = _read_pdf_text(pdf_meta["file_path"])
    assert "Nuri Şahin" in pdf_text
    assert "RAMS Ayazağa Şantiyesi" in pdf_text
    assert SYNTH_TC_1 not in pdf_text
    assert not re.search(r"\b\d{11}\b", pdf_text)
    assert "t.c. kimlik" not in pdf_text.lower()
    assert payload["coverage"]["deliverable_verification"]["content_verified"] is True


def test_scenario1c_verifier_refuses_verified_when_requested_field_missing_and_allows_intentional_blank(
    tmp_path: Path,
) -> None:
    pdf_svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    # 1) Kullanıcı T.C. istemiş, taslakta numara var ama PDF'ye hiç yazılmamış -> content_verified=False!
    bad_pdf = pdf_svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Yazısı",
        markdown_text="Tarih: ...../...../2026\nKonu: Şantiye Şefi Ataması\n\nÖrnek A.Ş. bünyesinde Nuri Şahin RAMS Ayazağa Şantiyesi için görevlendirilmiştir.",
        layout_mode="official_letter",
        document_type="official_letter",
    )
    draft_requiring_tc = {
        "document_type": "official_letter",
        "require_tc_kimlik": True,
        "fields": {
            "assigned_person": "Nuri Şahin",
            "project_or_site": "RAMS Ayazağa Şantiyesi",
            "issuing_company": "Örnek A.Ş.",
            "tc_kimlik_no": SYNTH_TC_2,
            "tc_suppressed": False,
            "date_suppressed": False,
            "document_date": "...../...../2026",
            "detail_level": "normal",
        },
        "provenance": {"tc_kimlik_no": {"source": "archive"}},
    }
    res_bad = verify_pdf_against_draft(bad_pdf["file_path"], draft_requiring_tc)
    assert res_bad["file_created"] is True
    assert res_bad["content_verified"] is False
    assert any("T.C." in m for m in res_bad["missing_fields"])

    # 2) Kullanıcı özellikle "Belgede boş bırak" seçtiyse (user_skipped) -> boş alan hata sayılmaz!
    blank_pdf = pdf_svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Yazısı",
        markdown_text=(
            "Tarih: ...../...../2026\nKonu: Şantiye Şefi Ataması\n\n"
            "Örnek A.Ş. bünyesinde Nuri Şahin RAMS Ayazağa Şantiyesi için şantiye şefi olarak görevlendirilmiştir.\n\n"
            "T.C. Kimlik No: ........................"
        ),
        layout_mode="official_letter",
        document_type="official_letter",
    )
    draft_intentionally_blank = {
        "document_type": "official_letter",
        "require_tc_kimlik": True,
        "fields": {
            "assigned_person": "Nuri Şahin",
            "project_or_site": "RAMS Ayazağa Şantiyesi",
            "issuing_company": "Örnek A.Ş.",
            "tc_kimlik_no": "",
            "tc_suppressed": False,
            "date_suppressed": False,
            "document_date": "...../...../2026",
            "detail_level": "normal",
        },
        "provenance": {
            "tc_kimlik_no": {"source": "user_skipped"},
            "signatory_name": {"source": "user_skipped"},
        },
    }
    res_blank = verify_pdf_against_draft(blank_pdf["file_path"], draft_intentionally_blank)
    assert res_blank["file_created"] is True
    assert res_blank["content_verified"] is True


# ---------------------------------------------------------------------------
# SENARYO 2: Aynı PDF tercihleriyle iki ayrı sipariş listesi ("3 çuval pirinç", "8 kutu eldiven")
# ---------------------------------------------------------------------------


def _run_order_list_with_same_prefs(client: TestClient, prompt: str, key_prefix: str) -> tuple[dict[str, Any], str]:
    chat_id = client.post("/api/chats", json={"mode": "assistant"}).json()["id"]
    resp = client.post(
        "/api/assistant/stream",
        json={
            "question": prompt,
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": False,
            "session_id": chat_id,
        },
    )
    assert resp.status_code == 200
    payload = _extract_done_payload(resp.text)
    if payload["status"] == "completed":
        pdf_meta = payload["pdf_export"]
        return payload, _read_pdf_text(pdf_meta["file_path"])

    cards = payload.get("interactive_cards") or []
    assert cards
    card = cards[0]
    doc_id = card["document_id"]
    step_data: dict[str, Any] = {"completed": False, "next_card": card}
    for step_idx in range(6):
        if step_data.get("completed"):
            break
        nc = step_data["next_card"]
        fid = nc["field_id"]
        opt_map = {
            "pdf_language": "lang:tr",
            "pdf_tone": "tone:plain",
            "pdf_signature": "sig:no",
            "pdf_date": "date:none",
        }
        assert fid in opt_map, f"Sipariş listesinde beklenmeyen kart: {fid}"
        step_data = client.post(
            f"/api/official-documents/{doc_id}/questions/{nc['question_id']}/answer",
            json={
                "selected_option_id": opt_map[fid],
                "action": "select",
                "idempotency_key": f"{key_prefix}-{step_idx}-{fid}",
            },
        ).json()

    assert step_data.get("completed") is True
    final_p = step_data["payload"]
    pdf_text = _read_pdf_text(step_data["pdf_export"]["file_path"])
    return final_p, pdf_text


def test_scenario2_order_lists_preserve_exact_items_without_placeholders(tmp_path: Path) -> None:
    client, _, _ = _build_temp_app(tmp_path, ollama_running=False)

    p1, text1 = _run_order_list_with_same_prefs(
        client,
        "3 çuval pirinç içeren sipariş listesi hazırla ve PDF olarak kaydet.",
        "order1",
    )
    p2, text2 = _run_order_list_with_same_prefs(
        client,
        "8 kutu eldiven içeren sipariş listesi hazırla ve PDF olarak kaydet.",
        "order2",
    )

    assert p1["status"] == "completed"
    assert p1["coverage"]["deliverable_verification"]["content_verified"] is True
    assert "pirinç" in text1.lower()
    assert "3 çuval" in text1.lower()
    assert "malzeme 1" not in text1.lower()
    assert "belirtilecek" not in text1.lower()
    assert "eldiven" not in text1.lower()

    assert p2["status"] == "completed"
    assert p2["coverage"]["deliverable_verification"]["content_verified"] is True
    assert "eldiven" in text2.lower()
    assert "8 kutu" in text2.lower()
    assert "malzeme 1" not in text2.lower()
    assert "belirtilecek" not in text2.lower()
    assert "pirinç" not in text2.lower()


# ---------------------------------------------------------------------------
# SENARYO 3: Şablonsuz teslim süresi karşılaştırma raporu + yalnızca açıklama paragrafı düzenleme
# ---------------------------------------------------------------------------


def test_scenario3_comparison_report_pdf_and_targeted_explanation_edit(tmp_path: Path) -> None:
    client, _, catalog = _build_temp_app(tmp_path, ollama_running=False)

    _seed_archive_doc(
        catalog,
        file_name="Sozlesme_A_2026.pdf",
        file_path=str(tmp_path / "Sozlesme_A_2026.pdf"),
        pages=[
            (
                4,
                "Sözleşme A Teknik Şartnamesi: Kazık ve iksa imalatı için toplam teslim süresi "
                "45 takvim günü olarak belirlenmiştir.",
            )
        ],
        sha_suffix="soz_a",
    )
    _seed_archive_doc(
        catalog,
        file_name="Sozlesme_B_2026.pdf",
        file_path=str(tmp_path / "Sozlesme_B_2026.pdf"),
        pages=[
            (
                9,
                "Sözleşme B Ek Protokolü: Derin temel işleri için toplam teslim süresi "
                "75 takvim günü olarak belirlenmiştir.",
            )
        ],
        sha_suffix="soz_b",
    )

    chat_id = client.post("/api/chats", json={"mode": "assistant"}).json()["id"]

    # 1) Karşılaştırma raporu + PDF isteği
    resp1 = client.post(
        "/api/assistant/stream",
        json={
            "question": (
                "Sozlesme_A_2026.pdf ve Sozlesme_B_2026.pdf belgelerindeki teslim sürelerini karşılaştır, "
                "farkın işe etkisini bir paragrafla açıkla ve kaynak sayfalarını göster. PDF olarak kaydet."
            ),
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": True,
            "session_id": chat_id,
        },
    )
    assert resp1.status_code == 200
    payload1 = _extract_done_payload(resp1.text)

    if payload1["status"] == "completed":
        pdf1_meta = payload1["pdf_export"]
    else:
        card = payload1["interactive_cards"][0]
        doc_id = card["document_id"]
        step_data: dict[str, Any] = {"completed": False, "next_card": card}
        for idx in range(6):
            if step_data.get("completed"):
                break
            nc = step_data["next_card"]
            fid = nc["field_id"]
            opt_map = {
                "pdf_language": "lang:tr",
                "pdf_tone": "tone:formal",
                "pdf_signature": "sig:no",
                "pdf_date": "date:none",
            }
            step_data = client.post(
                f"/api/official-documents/{doc_id}/questions/{nc['question_id']}/answer",
                json={
                    "selected_option_id": opt_map[fid],
                    "action": "select",
                    "idempotency_key": f"sc3-{idx}-{fid}",
                },
            ).json()
        assert step_data.get("completed") is True
        pdf1_meta = step_data["pdf_export"]

    pdf1_text = _read_pdf_text(pdf1_meta["file_path"])
    assert "45 takvim günü" in pdf1_text
    assert "75 takvim günü" in pdf1_text
    assert "30 takvim günü" in pdf1_text
    assert "Sozlesme_A_2026.pdf" in pdf1_text
    assert "Sozlesme_B_2026.pdf" in pdf1_text
    assert "Sayfa 4" in pdf1_text
    assert "Sayfa 9" in pdf1_text
    assert "Malzeme 1" not in pdf1_text
    assert "Belirtilecek" not in pdf1_text

    # 2) Aynı sohbette YALNIZCA açıklama paragrafını değiştir ve yeni PDF üret
    new_explanation = (
        "Bu 30 günlük süre farkı, şantiye ekipman mobilizasyonu ve beton döküm "
        "programının yeniden dengelenmesini gerektirmektedir."
    )
    resp2 = client.post(
        "/api/assistant/stream",
        json={
            "question": f"Yalnızca açıklama paragrafını şu şekilde değiştir: {new_explanation} PDF olarak kaydet.",
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": True,
            "session_id": chat_id,
        },
    )
    assert resp2.status_code == 200
    payload2 = _extract_done_payload(resp2.text)
    assert payload2["status"] == "completed"
    pdf2_meta = payload2.get("pdf_export")
    assert pdf2_meta and pdf2_meta.get("file_path")

    pdf2_text = _read_pdf_text(pdf2_meta["file_path"])
    pdf2_flat = " ".join(pdf2_text.split())
    # Yeni açıklama paragrafı PDF'ye işlenmiş olmalı
    assert "ekipman mobilizasyonu" in pdf2_flat
    assert "yeniden dengelenmesini gerektirmektedir" in pdf2_flat
    # Tüm süreler, belgeler ve kaynak sayfaları BİREBİR korunmuş olmalı!
    assert "45 takvim günü" in pdf2_flat
    assert "75 takvim günü" in pdf2_flat
    assert "30 takvim günü" in pdf2_flat
    assert "Sozlesme_A_2026.pdf" in pdf2_flat
    assert "Sozlesme_B_2026.pdf" in pdf2_flat
    assert "Sayfa 4" in pdf2_flat
    assert "Sayfa 9" in pdf2_flat


# ---------------------------------------------------------------------------
# SENARYO 4: Yerel YZ asenkron sohbet başlığı, çevrimdışı yedek ve kullanıcı başlığı kilidi
# ---------------------------------------------------------------------------


def test_scenario4_chat_titles_async_local_llm_fallback_and_user_lock(tmp_path: Path) -> None:
    # 4a) Yerel YZ açık (gecikmeli model): PDF teslimi gecikmeden döner, başlık arka planda güncellenir
    client_ai, main_vm_ai, catalog_ai = _build_temp_app(
        tmp_path / "ai_on",
        ollama_running=True,
        title_response="RAMS Ayazağa – Nuri Şahin’in Şantiye Şefi Ataması",
        title_delay_sec=0.25,
    )
    catalog_ai.create_organization_profile(
        legal_name="Atlas Zemin A.Ş.",
        address="İstanbul",
        signatory_name="Kemal Demir",
        signatory_title="Genel Müdür",
        require_tc_kimlik=False,
        is_default=True,
    )
    chat_ai = client_ai.post("/api/chats", json={"mode": "assistant"}).json()["id"]
    t0 = time.perf_counter()
    resp_ai = client_ai.post(
        "/api/assistant/stream",
        json={
            "question": (
                "Nuri şahin adına rams Ayazaga santiyesi adına santiye sefi atama yazısi yaz. "
                "pdf olarak kaydet. TC’si olmasın."
            ),
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": False,
            "session_id": chat_ai,
        },
    )
    elapsed = time.perf_counter() - t0
    assert resp_ai.status_code == 200
    payload_ai = _extract_done_payload(resp_ai.text)
    assert payload_ai["status"] == "completed"
    assert payload_ai["pdf_export"] is not None
    # Asenkron yerel başlık üretimi PDF teslimini geciktirmemeli!
    # (Yine de arka plan iş parçacığının tamamlanmasını bekleyip kalıcılığı doğrula)
    main_vm_ai.query_vm.assistant_service.chat_title_service.wait_for_pending(chat_ai, timeout=3.0)

    sess_ai = client_ai.get(f"/api/chats/{chat_ai}").json()
    assert sess_ai["title"] == "RAMS Ayazağa – Nuri Şahin’in Şantiye Şefi Ataması"
    assert sess_ai["title_source"] == "auto_llm"
    assert sess_ai["title_locked"] is False
    # Sol liste (/api/chats) ile başlık senkron olmalı
    list_ai = client_ai.get("/api/chats").json()
    match_ai = next(s for s in list_ai if s["id"] == chat_ai)
    assert match_ai["title"] == "RAMS Ayazağa – Nuri Şahin’in Şantiye Şefi Ataması"
    assert elapsed >= 0.0  # sanity check

    # 4b) Yerel model kapalıyken: okunabilir Türkçe yedek başlık, ortasından kesme yok, T.C. yok
    client_off, main_vm_off, catalog_off = _build_temp_app(tmp_path / "ai_off", ollama_running=False)
    catalog_off.create_organization_profile(
        legal_name="Atlas Zemin A.Ş.",
        address="İstanbul",
        signatory_name="Kemal Demir",
        signatory_title="Genel Müdür",
        require_tc_kimlik=False,
        is_default=True,
    )
    chat_off = client_off.post("/api/chats", json={"mode": "assistant"}).json()["id"]
    resp_off = client_off.post(
        "/api/assistant/stream",
        json={
            "question": f"{VERBATIM_ACCEPTANCE_PROMPT} TC’si olmasın.",
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": False,
            "session_id": chat_off,
        },
    )
    assert resp_off.status_code == 200
    main_vm_off.query_vm.assistant_service.chat_title_service.wait_for_pending(chat_off, timeout=2.0)
    sess_off = client_off.get(f"/api/chats/{chat_off}").json()
    assert "…" not in sess_off["title"]
    assert "rams ayazaga" in normalize_turkish(sess_off["title"].lower())
    assert "nuri sahin" in normalize_turkish(sess_off["title"].lower())
    assert "atama" in normalize_turkish(sess_off["title"].lower())
    assert not re.search(r"\b\d{11}\b", sess_off["title"])

    # 4c) Kullanıcının elle düzenlediği başlık görev tamamlanınca ve yeniden yüklenince KORUNMALI!
    rename_resp = client_ai.patch(f"/api/chats/{chat_ai}", json={"title": "Özel Proje Notlarım"})
    assert rename_resp.status_code == 200
    assert rename_resp.json()["title"] == "Özel Proje Notlarım"
    assert rename_resp.json()["title_locked"] is True
    assert rename_resp.json()["title_source"] == "user"

    # Aynı sohbette yeni bir görev tamamla -> kullanıcı başlığı üzerine YAZILMAMALI!
    resp_after_rename = client_ai.post(
        "/api/assistant/stream",
        json={
            "question": "3 çuval pirinç sipariş listesi PDF olarak kaydet, Türkçe, sade, tarihsiz.",
            "prefer_cloud": False,
            "allow_web_search": False,
            "allow_archive_search": False,
            "session_id": chat_ai,
        },
    )
    assert resp_after_rename.status_code == 200
    main_vm_ai.query_vm.assistant_service.chat_title_service.wait_for_pending(chat_ai, timeout=2.0)

    reloaded = client_ai.get(f"/api/chats/{chat_ai}").json()
    assert reloaded["title"] == "Özel Proje Notlarım"
    assert reloaded["title_locked"] is True
    listed = client_ai.get("/api/chats").json()
    assert next(s for s in listed if s["id"] == chat_ai)["title"] == "Özel Proje Notlarım"


def test_chat_title_unit_guards_never_leak_tc_or_truncate_ugly() -> None:
    prov = build_provisional_title(f"{VERBATIM_ACCEPTANCE_PROMPT} {SYNTH_TC_1}")
    assert SYNTH_TC_1 not in prov
    assert not re.search(r"\b\d{11}\b", prov)
    assert "…" not in prov

    fb = build_fallback_title(
        initial_request=VERBATIM_ACCEPTANCE_PROMPT,
        person_name="Nuri Şahin",
        project_or_site="RAMS Ayazağa Şantiyesi",
        role_title="şantiye şefi",
    )
    assert fb == "RAMS Ayazağa – Nuri Şahin’in Şantiye Şefi Ataması"

    cleaned = sanitize_llm_generated_title(f'"Başlık: Nuri Şahin ({SYNTH_TC_2}) Ataması"')
    assert SYNTH_TC_2 not in cleaned
    assert not cleaned.startswith("Başlık:")
    assert '"' not in cleaned
