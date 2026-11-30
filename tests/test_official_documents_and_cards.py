"""Resmî belge üretimi, kimlik ayrımı, kurum profili ve etkileşimli soru kartı kabul testleri."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pymupdf
from fastapi.testclient import TestClient

from models.catalog_model import normalize_turkish
from models.schemas import (
    ConfidentialityLevel,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.official_document_service import (
    ASSISTANT_IDENTITY_ANSWER,
    validate_tc_kimlik_no,
)
from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app

VALID_TC_1 = "10000000146"
VALID_TC_2 = "20000000282"
INVALID_TC = "12345678901"


def _make_test_vm(tmp_path: Path) -> MainViewModel:
    archive = tmp_path / "archive"
    archive.mkdir(exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "official_docs.db")
    install_offline_mock_provider(vm)
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    export_dir.mkdir(parents=True, exist_ok=True)
    desktop_dir.mkdir(parents=True, exist_ok=True)
    vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
    vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
    vm.query_vm.assistant_service.python_executor.export_dir = export_dir
    vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir
    return vm


def _seed_archive_doc(
    vm: MainViewModel,
    tmp_path: Path,
    *,
    file_name: str,
    text: str,
    cells: list[dict[str, Any]] | None = None,
) -> tuple[int, int]:
    fpath = tmp_path / "archive" / file_name
    fpath.write_text(text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fpath),
        name=file_name,
        extension=fpath.suffix.lower() or ".txt",
        category=FileCategory.EXCEL if cells else FileCategory.PDF,
        size_bytes=fpath.stat().st_size,
        modified_at=datetime.now().isoformat(),
        sha256=f"sha-{file_name}-{len(text)}",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Test kaydı",
    )
    doc_id = vm.engine.catalog.upsert_document(rec, [], [])
    ver = vm.engine.catalog.get_active_document_version(doc_id)
    assert ver is not None
    version_id = int(ver["id"])
    conn = vm.engine.catalog._conn
    conn.execute(
        """
        INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number)
        VALUES (?, ?, 0, ?, ?, 0, ?, 1)
        """,
        (doc_id, version_id, text, normalize_turkish(text.lower()), len(text)),
    )
    if cells:
        for idx, c in enumerate(cells):
            col_i = int(c.get("col_index", idx + 1))
            row_i = int(c.get("row_index", 2))
            col_letter = chr(ord("A") + max(0, col_i - 1))
            conn.execute(
                """
                INSERT INTO cells (doc_id, version_id, sheet_name, cell_address, row_index, col_index, raw_value, data_type, column_header)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'str', ?)
                """,
                (
                    doc_id,
                    version_id,
                    c.get("sheet_name", "Personel"),
                    f"{col_letter}{row_i}",
                    row_i,
                    col_i,
                    str(c.get("raw_value", "")),
                    str(c.get("header_name", f"Col{col_i}")),
                ),
            )
    conn.commit()
    return doc_id, version_id


def _extract_pdf_text_and_tables(pdf_path: str | Path) -> tuple[str, int, list[tuple]]:
    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[0]
        txt = "\n".join((p.get_text("text") or "") for p in doc)
        tables = len(page.find_tables().tables)
        blocks = list(page.get_text("blocks"))
        return txt, tables, blocks
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# 1. Kimlik Tutarlılığı (Yerel + Gemini) ve Ürün Adının İşveren Olmaması
# ---------------------------------------------------------------------------


def test_identity_question_consistent_across_local_and_gemini_paths(tmp_path: Path):
    vm = _make_test_vm(tmp_path)
    try:
        # EngineModel hem yerel hem Gemini yolları
        local_ans = vm.engine.answer_question("Sen kimsin?", prefer_cloud=False)
        cloud_ans = vm.engine.answer_question("Sen kimsin?", prefer_cloud=True)
        assert "İstanbulzemin Asistanıyım" in local_ans.answer_text
        assert "İstanbulzemin Asistanıyım" in cloud_ans.answer_text
        assert local_ans.answer_text == cloud_ans.answer_text == ASSISTANT_IDENTITY_ANSWER

        # EngineModel akışlı yol
        stream_local = list(vm.engine.stream_answer_question("Sen kimsin?", prefer_cloud=False))
        stream_cloud = list(vm.engine.stream_answer_question("Sen kimsin?", prefer_cloud=True))
        done_l = next(e for e in stream_local if e["type"] == "done")["payload"]
        done_c = next(e for e in stream_cloud if e["type"] == "done")["payload"]
        assert "İstanbulzemin Asistanıyım" in done_l["answer_text"]
        assert "İstanbulzemin Asistanıyım" in done_c["answer_text"]

        # GeneralAssistantService hem yerel hem bulut yolları
        asst_local = vm.query_vm.ask_assistant("Sen kimsin?", prefer_cloud=False)
        asst_cloud = vm.query_vm.ask_assistant("Sen kimsin?", prefer_cloud=True)
        assert "İstanbulzemin Asistanıyım" in asst_local["answer_text"]
        assert "İstanbulzemin Asistanıyım" in asst_cloud["answer_text"]
    finally:
        vm.close()


def test_org_profile_crud_endpoints(tmp_path: Path):
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        r_list0 = client.get("/api/org-profiles")
        assert r_list0.status_code == 200
        assert r_list0.json() == []

        r_create = client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Kuzey Zemin Mühendislik İnşaat A.Ş.",
                "address": "Maslak Mah. Sarıyer / İstanbul",
                "signatory_name": "Mehmet Demir",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": True,
                "is_default": True,
            },
        )
        assert r_create.status_code == 200
        prof = r_create.json()
        pid = prof["id"]
        assert prof["legal_name"] == "Kuzey Zemin Mühendislik İnşaat A.Ş."
        assert prof["require_tc_kimlik"] is True
        assert prof["is_default"] is True

        r_upd = client.put(
            f"/api/org-profiles/{pid}",
            json={"signatory_title": "Yönetim Kurulu Üyesi", "require_tc_kimlik": False},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["signatory_title"] == "Yönetim Kurulu Üyesi"
        assert r_upd.json()["require_tc_kimlik"] is False

        r_del = client.delete(f"/api/org-profiles/{pid}")
        assert r_del.status_code == 200
        assert client.get("/api/org-profiles").json() == []
    finally:
        vm.close()


# ---------------------------------------------------------------------------
# 2. Kabul Senaryoları (Madde 7): Eksiksiz, Eksik Firma/Yetkili, Adaş, Tarih
# ---------------------------------------------------------------------------


def test_scenario_1_complete_record_direct_and_chat_pdf_export(tmp_path: Path):
    assert validate_tc_kimlik_no(VALID_TC_1)[0] is True
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        # Kurum profili oluştur (TC zorunlu)
        client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Kuzey Zemin Mühendislik İnşaat A.Ş.",
                "address": "Maslak / İstanbul",
                "signatory_name": "Mehmet Demir",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": True,
                "is_default": True,
            },
        )
        # Doğrulayıcı personel kaydı (atama yazısı değil, personel/SGK listesi)
        doc_id, ver_id = _seed_archive_doc(
            vm,
            tmp_path,
            file_name="SGK_Personel_Listesi_2026.xlsx",
            text=f"Personel Listesi | Nuri Şahin | TC: {VALID_TC_1} | Firma: Kuzey Zemin Mühendislik İnşaat A.Ş. | Proje: RAMS Ayazağa Şantiyesi | Görev: Şantiye Şefi",
            cells=[
                {"sheet_name": "Personel", "row_index": 2, "col_index": 1, "header_name": "Ad_Soyad", "raw_value": "Nuri Şahin"},
                {"sheet_name": "Personel", "row_index": 2, "col_index": 2, "header_name": "TC_Kimlik_No", "raw_value": VALID_TC_1},
                {"sheet_name": "Personel", "row_index": 2, "col_index": 3, "header_name": "Firma", "raw_value": "Kuzey Zemin Mühendislik İnşaat A.Ş."},
                {"sheet_name": "Personel", "row_index": 2, "col_index": 4, "header_name": "Santiye", "raw_value": "RAMS Ayazağa Şantiyesi"},
                {"sheet_name": "Personel", "row_index": 2, "col_index": 5, "header_name": "Gorev", "raw_value": "Şantiye Şefi"},
            ],
        )

        # Doğrudan "PDF olarak kaydet" yolu
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        r = client.post(
            "/api/assistant/ask",
            json={
                "question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz, PDF olarak kaydet",
                "session_id": sess["id"],
                "save_to_desktop": False,
            },
        )
        assert r.status_code == 200
        payload = r.json()
        assert payload["status"] == "completed"
        assert payload["pdf_export"] is not None
        assert VALID_TC_1 in payload["answer_text"]

        # Kaynak izlenebilirliği (provenance)
        prov = payload["provenance"]
        assert prov["issuing_company"]["source"] == "org_profile"
        assert prov["tc_kimlik_no"]["source"] == "archive"
        assert prov["tc_kimlik_no"]["doc_id"] == doc_id
        assert prov["tc_kimlik_no"]["version_id"] == ver_id
        assert prov["tc_kimlik_no"]["value"] == VALID_TC_1

        # PDF içerik ve yerleşim kontrolü
        txt, tables, blocks = _extract_pdf_text_and_tables(payload["pdf_export"]["file_path"])
        assert tables == 0
        assert txt.count("ŞANTİYE ŞEFİ ATAMA YAZISI") == 1
        flat_txt = " ".join(txt.split())
        assert "Kuzey Zemin Mühendislik İnşaat A.Ş. tarafından Nuri Şahin, RAMS Ayazağa Şantiyesi’nde şantiye şefi olarak görevlendirilmiştir." in flat_txt
        assert VALID_TC_1 in txt
        assert "Mehmet Demir" in txt
        assert "Genel Müdür" in txt
        assert f"...../...../{datetime.now().year}" in txt
        assert txt.count("Tarih:") == 1
        assert "İstanbulzemin Asistan" not in txt
        assert "İstanbulzemin AI" not in txt
        assert "{date.today" not in txt
        assert "imzalanmıştır" not in txt.lower()
        assert "iki nüsha" not in txt.lower()
        assert "atamak istemektedir" not in txt.lower()

        date_b = next(b for b in blocks if "Tarih:" in (b[4] or ""))
        title_b = next(b for b in blocks if "ŞANTİYE ŞEFİ ATAMA YAZISI" in (b[4] or ""))
        subj_b = next(b for b in blocks if "Konu:" in (b[4] or ""))
        sig_b = next(b for b in blocks if "Mehmet Demir" in (b[4] or ""))
        assert date_b[0] > 350 and date_b[1] < 100
        assert 100 < title_b[0] < 320
        assert subj_b[0] <= 75
        assert sig_b[0] > 300 and sig_b[1] > subj_b[1]

        # Sohbetten "PDF indir" (/api/export/pdf) yolu
        r_exp = client.post(
            "/api/export/pdf",
            json={
                "title": "Şantiye Şefi Atama Yazısı",
                "markdown_text": (
                    f"Tarih: ...../...../{datetime.now().year}\n"
                    "Konu: Şantiye Şefi Görevlendirmesi\n\n"
                    "Kuzey Zemin Mühendislik İnşaat A.Ş. tarafından Nuri Şahin, RAMS Ayazağa Şantiyesi’nde şantiye şefi olarak görevlendirilmiştir.\n\n"
                    "Kuzey Zemin Mühendislik İnşaat A.Ş.\n"
                    "Mehmet Demir\n"
                    "Genel Müdür\n"
                    "İmza: ........................\n"
                ),
                "layout_mode": "official_letter",
                "document_type": "official_letter",
                "user_request": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı",
                "save_to_desktop": False,
            },
        )
        assert r_exp.status_code == 200
        txt2, tables2, _ = _extract_pdf_text_and_tables(r_exp.json()["file_path"])
        assert tables2 == 0
        assert "ŞANTİYE ŞEFİ ATAMA YAZISI" in txt2
        assert "Kuzey Zemin Mühendislik İnşaat A.Ş." in txt2
        assert "Mehmet Demir" in txt2
        assert "İstanbulzemin Asistan" not in txt2
    finally:
        vm.close()


def test_scenario_2_missing_company_and_signatory_asks_and_supports_blank_draft(tmp_path: Path):
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        # Hiç kurum profili yok; arşivde sadece eski bir atama yazısı var (kanıt sayılmamalı!)
        _seed_archive_doc(
            vm,
            tmp_path,
            file_name="Eski_Atama_Yazisi_Nuri_Sahin.pdf",
            text="ŞANTİYE ŞEFİ ATAMA YAZISI\nNuri Şahin görevlendirilmiştir.",
        )

        # 1. Normal istek -> firma/yetkili tahmin etmez, tek kısa mesaj + soru kartı açar
        r1 = client.post(
            "/api/assistant/ask",
            json={
                "question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz, PDF olarak kaydet",
            },
        )
        assert r1.status_code == 200
        p1 = r1.json()
        assert p1["status"] == "needs_clarification"
        assert p1["pdf_export"] is None
        assert len(p1["interactive_cards"]) == 1
        card = p1["interactive_cards"][0]
        assert card["field_id"] == "issuing_company"
        assert any(o["option_id"] == "leave_blank" for o in card["options"])
        # Ürün adını veya proje adını işveren olarak uydurmamalı
        assert "RAMS Ayazağa Şantiyesi" not in (p1["provenance"].get("issuing_company", {}).get("value") or "")

        # 2. Kullanıcı hemen boşluklu taslak PDF isterse kullanılabilir taslak üretir ve eksikleri listeler
        r2 = client.post(
            "/api/assistant/ask",
            json={
                "question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı, eksik alanları boş bırakarak hemen PDF olarak kaydet",
            },
        )
        assert r2.status_code == 200
        p2 = r2.json()
        assert p2["status"] == "completed"
        assert p2["pdf_export"] is not None
        assert "Eksik / Boş Bırakılan Alanlar" in p2["answer_text"]
        txt, tables, _ = _extract_pdf_text_and_tables(p2["pdf_export"]["file_path"])
        assert tables == 0
        assert "ŞANTİYE ŞEFİ ATAMA YAZISI" in txt
        assert "Nuri Şahin" in txt
        assert "RAMS Ayazağa Şantiyesi" in txt
        assert "İstanbulzemin Asistan" not in txt
        assert "Yetkili İmza" in txt
        assert "T.C. Kimlik No" not in txt  # Şablon ve kullanıcı istemediyse otomatik eklenmemeli!
    finally:
        vm.close()


def test_scenario_3_two_homonyms_disambiguates_without_guessing_or_leaking_tc(tmp_path: Path):
    assert validate_tc_kimlik_no(VALID_TC_1)[0] and validate_tc_kimlik_no(VALID_TC_2)[0]
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Anadolu Geoteknik İnşaat A.Ş.",
                "signatory_name": "Selim Kaya",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": True,
                "is_default": True,
            },
        )
        # Aynı adlı iki farklı kişi (farklı proje ve farklı TC)
        _seed_archive_doc(
            vm,
            tmp_path,
            file_name="Personel_Listesi_2026.xlsx",
            text=f"Personel Kayıtları: Ayşe Yılmaz ({VALID_TC_1}) ve Ayşe Yılmaz ({VALID_TC_2})",
            cells=[
                {"sheet_name": "Liste", "row_index": 2, "col_index": 1, "header_name": "Ad_Soyad", "raw_value": "Ayşe Yılmaz"},
                {"sheet_name": "Liste", "row_index": 2, "col_index": 2, "header_name": "TC_Kimlik_No", "raw_value": VALID_TC_1},
                {"sheet_name": "Liste", "row_index": 2, "col_index": 3, "header_name": "Firma", "raw_value": "Anadolu Geoteknik İnşaat A.Ş."},
                {"sheet_name": "Liste", "row_index": 2, "col_index": 4, "header_name": "Proje", "raw_value": "Kartal Metro Şantiyesi"},
                {"sheet_name": "Liste", "row_index": 3, "col_index": 1, "header_name": "Ad_Soyad", "raw_value": "Ayşe Yılmaz"},
                {"sheet_name": "Liste", "row_index": 3, "col_index": 2, "header_name": "TC_Kimlik_No", "raw_value": VALID_TC_2},
                {"sheet_name": "Liste", "row_index": 3, "col_index": 3, "header_name": "Firma", "raw_value": "Ege Zemin A.Ş."},
                {"sheet_name": "Liste", "row_index": 3, "col_index": 4, "header_name": "Proje", "raw_value": "Ümraniye Vadi Şantiyesi"},
            ],
        )

        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        r = client.post(
            "/api/assistant/ask",
            json={
                "question": "Ayşe Yılmaz adına Beykoz Tünel Şantiyesi için şantiye şefi atama yazısı hazırla ve PDF kaydet",
                "session_id": sess["id"],
            },
        )
        assert r.status_code == 200
        p = r.json()
        assert p["status"] == "needs_clarification"
        assert len(p["interactive_cards"]) == 1
        card = p["interactive_cards"][0]
        assert card["field_id"] == "assigned_person_choice"
        assert len(card["options"]) == 2
        # Ayırt edici bilgi var ama ASLA tam TC yok!
        card_str = str(card) + " " + p["answer_text"]
        assert "Kartal Metro Şantiyesi" in card_str
        assert "Ümraniye Vadi Şantiyesi" in card_str
        assert VALID_TC_1 not in card_str
        assert VALID_TC_2 not in card_str

        # İkinci kişiyi seç -> doğru TC PDF'ye yazılır, firma belirsizliği yoksa veya çözülünce PDF üretilir
        opt2 = next(o for o in card["options"] if "Ümraniye" in o["label"])
        r_ans = client.post(
            f"/api/official-documents/{card['document_id']}/questions/{card['question_id']}/answer",
            json={"selected_option_id": opt2["option_id"], "action": "select"},
        )
        assert r_ans.status_code == 200
        ans_d = r_ans.json()
        assert ans_d["valid"] is True
        # İki aday firma (Anadolu + Ege) olduğu için firma seçimi gelebilir; varsa ilk profili seç
        if not ans_d["completed"]:
            next_c = ans_d["next_card"]
            assert next_c["field_id"] == "issuing_company"
            r_ans2 = client.post(
                f"/api/official-documents/{next_c['document_id']}/questions/{next_c['question_id']}/answer",
                json={"selected_option_id": next_c["options"][0]["option_id"], "action": "select"},
            )
            assert r_ans2.status_code == 200
            ans_d = r_ans2.json()
        assert ans_d["completed"] is True
        txt, _, _ = _extract_pdf_text_and_tables(ans_d["pdf_export"]["file_path"])
        assert VALID_TC_2 in txt
        assert VALID_TC_1 not in txt
        assert "Beykoz Tünel Şantiyesi" in txt
    finally:
        vm.close()


def test_scenario_4_explicit_date_start_date_and_today_date_rules(tmp_path: Path):
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Ege Geoteknik İnşaat A.Ş.",
                "signatory_name": "Hakan Özkan",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": False,
                "is_default": True,
            },
        )

        # A. Açık belge tarihi + ayrı göreve başlama tarihi
        r_exp = client.post(
            "/api/assistant/ask",
            json={
                "question": "Burak Aydın adına Ataşehir Kule Şantiyesi için şantiye şefi atama yazısı yaz, belge tarihi 15/05/2026 olsun, göreve başlama tarihi 01/06/2026 olsun, PDF olarak kaydet",
            },
        )
        assert r_exp.status_code == 200
        d_exp = r_exp.json()
        assert d_exp["status"] == "completed"
        txt_a, tables_a, _ = _extract_pdf_text_and_tables(d_exp["pdf_export"]["file_path"])
        assert tables_a == 0
        assert "Tarih: 15/05/2026" in txt_a
        assert "01/06/2026" in txt_a
        assert txt_a.count("Tarih:") == 1
        assert "{date.today" not in txt_a

        # B. "Bugünün tarihini yaz" -> GG/AA/YYYY
        r_today = client.post(
            "/api/assistant/ask",
            json={
                "question": "Burak Aydın adına Ataşehir Kule Şantiyesi için şantiye şefi atama yazısı yaz, bugünün tarihini yaz, PDF olarak kaydet",
            },
        )
        assert r_today.status_code == 200
        d_today = r_today.json()
        assert d_today["status"] == "completed"
        txt_b, _, _ = _extract_pdf_text_and_tables(d_today["pdf_export"]["file_path"])
        assert f"Tarih: {datetime.now().strftime('%d/%m/%Y')}" in txt_b
        assert txt_b.count("Tarih:") == 1
    finally:
        vm.close()


# ---------------------------------------------------------------------------
# 3. Etkileşimli Soru Kartları ve Otomatik Devam Kabul Testleri (Madde 8)
# ---------------------------------------------------------------------------


def test_interactive_card_two_firms_missing_tc_refresh_and_auto_pdf(tmp_path: Path):
    """Madde 8 ana kabul testi: TC girişi -> sayfa yenileme -> firma butonu -> tek otomatik PDF."""
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        # İki kurum profili ekle (her ikisinde de TC zorunlu)
        p1 = client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Boğaziçi Zemin Mühendislik A.Ş.",
                "signatory_name": "Ahmet Karahan",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": True,
                "is_default": False,
            },
        ).json()
        p2 = client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Marmara Geoteknik İnşaat Ltd. Şti.",
                "signatory_name": "Fatma Şen",
                "signatory_title": "Şirket Müdürü",
                "require_tc_kimlik": True,
                "is_default": False,
            },
        ).json()
        assert p1["id"] != p2["id"]

        # Sohbet oturumu başlat
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        r0 = client.post(
            "/api/assistant/ask",
            json={
                "question": "Nuri Şahin için RAMS Ayazağa Şantiyesi şantiye şefi atama yazısı hazırla ve PDF kaydet",
                "session_id": sid,
            },
        )
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["status"] == "needs_clarification"
        assert d0["pdf_export"] is None
        cards0 = d0["interactive_cards"]
        assert len(cards0) == 1
        tc_card = cards0[0]
        assert tc_card["field_id"] == "tc_kimlik_no"
        assert tc_card["allow_free_text"] is True
        assert any(o["option_id"] == "leave_blank" for o in tc_card["options"])

        # 1. Kartta doğrudan TC yaz ve gönder
        r1 = client.post(
            f"/api/official-documents/{tc_card['document_id']}/questions/{tc_card['question_id']}/answer",
            json={"free_text": VALID_TC_1, "action": "free_text", "idempotency_key": "k-tc-1"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["valid"] is True
        assert d1["completed"] is False
        assert d1["answered_card"]["status"] == "answered"
        assert d1["answered_card"]["display_answer"] == VALID_TC_1

        firm_card = d1["next_card"]
        assert firm_card["field_id"] == "issuing_company"
        assert firm_card["allow_free_text"] is True
        opt_labels = [o["label"] for o in firm_card["options"]]
        assert "Boğaziçi Zemin Mühendislik A.Ş." in opt_labels
        assert "Marmara Geoteknik İnşaat Ltd. Şti." in opt_labels

        # 2. Tam sayfa yenilemesi simülasyonu: GET /api/chats/{session_id}
        reloaded = client.get(f"/api/chats/{sid}").json()
        all_cards = [c for m in reloaded["messages"] for c in (m.get("interactive_cards") or [])]
        assert len(all_cards) == 2
        assert all_cards[0]["field_id"] == "tc_kimlik_no"
        assert all_cards[0]["status"] == "answered"
        assert all_cards[0]["display_answer"] == VALID_TC_1
        assert all_cards[1]["field_id"] == "issuing_company"
        assert all_cards[1]["status"] == "pending"

        # 3. Yenilemeden sonra 2. kartta firma butonuna tıkla -> EK KOMUT OLMADAN otomatik tek PDF üretilir!
        chosen_opt = next(o for o in all_cards[1]["options"] if o["label"] == "Boğaziçi Zemin Mühendislik A.Ş.")
        r2 = client.post(
            f"/api/official-documents/{all_cards[1]['document_id']}/questions/{all_cards[1]['question_id']}/answer",
            json={"selected_option_id": chosen_opt["option_id"], "action": "select", "idempotency_key": "k-firm-1"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["valid"] is True
        assert d2["completed"] is True
        assert d2["pdf_export"] is not None
        assert VALID_TC_1 in d2["payload"]["answer_text"]

        # Yalnızca 1 PDF üretildiğini doğrula
        pdf_files = list(vm.query_vm.assistant_service.pdf_export.export_dir.glob("*.pdf"))
        assert len(pdf_files) == 1

        # PDF metni doğru kişi, TC, firma ve imza yetkilisini içermeli
        txt, tables, _ = _extract_pdf_text_and_tables(d2["pdf_export"]["file_path"])
        assert tables == 0
        assert "ŞANTİYE ŞEFİ ATAMA YAZISI" in txt
        assert "Boğaziçi Zemin Mühendislik A.Ş." in txt
        assert "Nuri Şahin" in txt
        assert "RAMS Ayazağa Şantiyesi" in txt
        assert VALID_TC_1 in txt
        assert "Ahmet Karahan" in txt
        assert "Genel Müdür" in txt

        # Nihai sohbet durumu ve belge durumunda da açık T.C. görünmeli
        final_chat = client.get(f"/api/chats/{sid}").json()
        assert VALID_TC_1 in str(final_chat)
        assert any(m.get("file_exports") for m in final_chat["messages"])
        doc_state = client.get(f"/api/official-documents/{tc_card['document_id']}").json()
        assert doc_state["fields"]["tc_kimlik_no"] == VALID_TC_1
        assert doc_state["status"] == "completed"
        assert doc_state["provenance"]["tc_kimlik_no"]["source"] == "user_provided"
        assert doc_state["provenance"]["issuing_company"]["source"] == "org_profile"
    finally:
        vm.close()


def test_interactive_card_free_text_firm_leave_blank_invalid_tc_double_click_and_isolation(tmp_path: Path):
    """Serbest firma yazımı, 'PDF'de boş bırak', hatalı TC yeniden deneme, çift tıklama ve 2 belge izolasyonu."""
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        # 2 kurum profili (TC zorunlu)
        client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Alfa Zemin A.Ş.",
                "signatory_name": "Ali Öztürk",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": True,
            },
        )
        client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Beta Geoteknik Ltd. Şti.",
                "signatory_name": "Canan Arslan",
                "signatory_title": "Müdür",
                "require_tc_kimlik": True,
            },
        )

        # İki ayrı belge taslağını paralel aç (İzolasyon testi)
        s1 = client.post("/api/chats", json={"mode": "assistant"}).json()["id"]
        s2 = client.post("/api/chats", json={"mode": "assistant"}).json()["id"]

        doc_a = client.post(
            "/api/assistant/ask",
            json={"question": "Deniz Aksoy adına Proje Alfa Şantiyesi şantiye şefi atama yazısı, PDF kaydet", "session_id": s1},
        ).json()
        doc_b = client.post(
            "/api/assistant/ask",
            json={"question": "Emre Yıldız adına Proje Beta Şantiyesi şantiye şefi atama yazısı, PDF kaydet", "session_id": s2},
        ).json()

        card_a_tc = doc_a["interactive_cards"][0]
        card_b_tc = doc_b["interactive_cards"][0]
        assert card_a_tc["document_id"] != card_b_tc["document_id"]

        # A: Geçersiz TC -> aynı kartta HTTP 422 doğrulama hatası, kart hala pending
        r_bad = client.post(
            f"/api/official-documents/{card_a_tc['document_id']}/questions/{card_a_tc['question_id']}/answer",
            json={"free_text": INVALID_TC, "action": "free_text"},
        )
        assert r_bad.status_code == 422
        assert r_bad.json()["valid"] is False
        assert "geçersiz" in r_bad.json()["error"].lower()

        # A: Geçerli TC ile yeniden dene -> başarılı, firma kartı açılır
        r_ok = client.post(
            f"/api/official-documents/{card_a_tc['document_id']}/questions/{card_a_tc['question_id']}/answer",
            json={"free_text": VALID_TC_1, "action": "free_text"},
        )
        assert r_ok.status_code == 200
        card_a_firm = r_ok.json()["next_card"]

        # B'nin hâlâ etkilenmediğini doğrula
        state_b = client.get(f"/api/official-documents/{card_b_tc['document_id']}").json()
        assert state_b["status"] == "collecting"
        assert state_b["fields"]["assigned_person"] == "Emre Yıldız"
        assert not state_b["fields"].get("tc_kimlik_no")

        # A: Seçenek butonları varken "Diğer"e basmadan doğrudan serbest metinle yeni firma yaz
        r_free = client.post(
            f"/api/official-documents/{card_a_firm['document_id']}/questions/{card_a_firm['question_id']}/answer",
            json={"free_text": "Trakya Zemin İnşaat San. Tic. A.Ş.", "action": "free_text"},
        )
        assert r_free.status_code == 200
        card_a_sig = r_free.json()["next_card"]
        assert card_a_sig["field_id"] == "signatory_name"

        # A: Yetkili adını gönder + çift tıklama (idempotency) testi!
        r_sig1 = client.post(
            f"/api/official-documents/{card_a_sig['document_id']}/questions/{card_a_sig['question_id']}/answer",
            json={"free_text": "Kemal Aydın, Yönetim Kurulu Başkanı", "action": "free_text", "idempotency_key": "sig-1"},
        )
        r_sig2 = client.post(
            f"/api/official-documents/{card_a_sig['document_id']}/questions/{card_a_sig['question_id']}/answer",
            json={"free_text": "Kemal Aydın, Yönetim Kurulu Başkanı", "action": "free_text", "idempotency_key": "sig-2"},
        )
        assert r_sig1.status_code == 200 and r_sig2.status_code == 200
        assert r_sig1.json()["completed"] is True
        assert r_sig2.json()["idempotent_replay"] is True
        assert r_sig1.json()["pdf_export"]["export_id"] == r_sig2.json()["pdf_export"]["export_id"]

        # Şu ana kadar YALNIZCA 1 PDF üretilmiş olmalı (çift tıklama 2. PDF üretmemeli!)
        assert len(list(vm.query_vm.assistant_service.pdf_export.export_dir.glob("*.pdf"))) == 1
        txt_a, _, _ = _extract_pdf_text_and_tables(r_sig1.json()["pdf_export"]["file_path"])
        assert "Trakya Zemin İnşaat San. Tic. A.Ş." in txt_a
        assert "Kemal Aydın" in txt_a
        assert "Deniz Aksoy" in txt_a
        assert VALID_TC_1 in txt_a

        # B: "PDF'de boş bırak" ile TC'yi atla -> tekrar sorulmamalı!
        r_b_skip = client.post(
            f"/api/official-documents/{card_b_tc['document_id']}/questions/{card_b_tc['question_id']}/answer",
            json={"selected_option_id": "leave_blank", "action": "leave_blank"},
        )
        assert r_b_skip.status_code == 200
        card_b_firm = r_b_skip.json()["next_card"]
        assert card_b_firm["field_id"] == "issuing_company"

        # B: Beta Geoteknik seç -> otomatik tek PDF, TC noktalı boşlukla
        beta_opt = next(o for o in card_b_firm["options"] if "Beta Geoteknik" in o["label"])
        r_b_done = client.post(
            f"/api/official-documents/{card_b_firm['document_id']}/questions/{card_b_firm['question_id']}/answer",
            json={"selected_option_id": beta_opt["option_id"], "action": "select"},
        )
        assert r_b_done.status_code == 200
        assert r_b_done.json()["completed"] is True
        txt_b, _, _ = _extract_pdf_text_and_tables(r_b_done.json()["pdf_export"]["file_path"])
        assert "Beta Geoteknik Ltd. Şti." in txt_b
        assert "Emre Yıldız" in txt_b
        assert "Proje Beta Şantiyesi" in txt_b
        assert "T.C. Kimlik No: ........................" in txt_b
        assert "Deniz Aksoy" not in txt_b
    finally:
        vm.close()
