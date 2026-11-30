"""Belge hazırlama akışı etkileşimli soru kartları kabul testleri:
1. Çelişen T.C. kaynaklarında durma, komşu satır yalıtımı, serbest yanıt doğrulaması ve kaynak bağlama.
2. Eksik zorunlu T.C. için doğal Türkçe ifadeler, 'T.C. ekleme' önceliği ve gizlilik (ham TC tekrarsız).
3. Genel PDF isteklerinde yalnızca ilgili ve cevaplanmamış tercihleri sorma (Dil, Üslup, İmza, Tarih).
"""

from __future__ import annotations

import json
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
    OfficialDocumentService,
    detect_general_pdf_preferences,
    detect_tc_preference,
    validate_tc_kimlik_no,
)
from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app

VALID_TC_1 = "10000000146"
VALID_TC_2 = "20000000282"
VALID_TC_3 = "30000000328"
VALID_TC_4 = "40000000464"


def _make_test_vm(tmp_path: Path) -> MainViewModel:
    archive = tmp_path / "archive"
    archive.mkdir(exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "workflow_cards.db")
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


def _seed_doc(
    vm: MainViewModel,
    tmp_path: Path,
    *,
    file_name: str,
    chunks: list[tuple[int, str]],
    modified_at: str = "2026-03-10T10:00:00",
    version_number: int = 1,
    cells: list[dict[str, Any]] | None = None,
) -> tuple[int, int]:
    fpath = tmp_path / "archive" / file_name
    full_text = "\n".join(t for _, t in chunks)
    fpath.write_text(full_text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fpath),
        name=file_name,
        extension=fpath.suffix.lower() or ".pdf",
        category=FileCategory.EXCEL if cells else FileCategory.PDF,
        size_bytes=fpath.stat().st_size,
        modified_at=modified_at,
        sha256=f"sha-{file_name}-v{version_number}-{len(full_text)}",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Test belgesi",
    )
    doc_id = vm.engine.catalog.upsert_document(rec, [], [])
    ver = vm.engine.catalog.get_active_document_version(doc_id)
    assert ver is not None
    version_id = int(ver["id"])
    conn = vm.engine.catalog._conn
    conn.execute(
        "UPDATE document_versions SET version_number = ?, modified_at = ? WHERE id = ?",
        (int(version_number), modified_at, version_id),
    )
    conn.execute(
        "UPDATE documents SET modified_at = ? WHERE id = ?",
        (modified_at, doc_id),
    )
    offset = 0
    for idx, (page_no, txt) in enumerate(chunks):
        conn.execute(
            """
            INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                version_id,
                idx,
                txt,
                normalize_turkish(txt.lower()),
                offset,
                offset + len(txt),
                int(page_no),
            ),
        )
        offset += len(txt) + 1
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


def _post_stream_done(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    """Web arayüzünün gerçek sohbet akışı (/api/assistant/stream) üzerinden istek gönderir ve 'done' payload'unu döner."""
    resp = client.post("/api/assistant/stream", json=body)
    assert resp.status_code == 200
    events: list[dict[str, Any]] = []
    for line in resp.text.splitlines():
        line = line.strip()
        if not line:
            continue
        events.append(json.loads(line))
    done_ev = next((e for e in events if e.get("type") == "done"), None)
    assert done_ev is not None, f"'done' olayı dönmedi: {events}"
    return done_ev["payload"]


def _extract_pdf_text(pdf_path: str | Path) -> str:
    doc = pymupdf.open(str(pdf_path))
    try:
        return "\n".join((p.get_text("text") or "") for p in doc)
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Senaryo 1: Çelişen T.C. Kaynaklarında Durma + Komşu Satır Koruması + Seçim
# ---------------------------------------------------------------------------


def test_scenario_1_tc_conflict_stops_ignores_neighbor_row_and_binds_chosen_source(tmp_path: Path):
    for tc in (VALID_TC_1, VALID_TC_2, VALID_TC_3, VALID_TC_4):
        assert validate_tc_kimlik_no(tc)[0] is True

    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        # Web arayüzü ve dashboard.js erişilebilir olmalı
        r_home = client.get("/")
        assert r_home.status_code == 200
        r_js = client.get("/static/dashboard.js")
        assert r_js.status_code == 200
        assert "/api/official-documents/" in r_js.text

        # Varsayılan kurum profili (T.C. zorunlu)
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

        # Kaynak 1: Proje ve firma ile BİREBİR eşleşen kayıt (buna rağmen otomatik seçilmemeli!)
        doc1_id, ver1_id = _seed_doc(
            vm,
            tmp_path,
            file_name="SGK_Ise_Giris_2025.pdf",
            modified_at="2025-03-14T09:00:00",
            version_number=1,
            chunks=[
                (
                    2,
                    "SGK İşe Giriş Bildirgesi\n"
                    "Firma: Kuzey Zemin Mühendislik İnşaat A.Ş.\n"
                    "Proje: RAMS Ayazağa Şantiyesi\n"
                    f"Adı Soyadı: Nuri Şahin\nT.C. Kimlik No: {VALID_TC_1}\n"
                    "Görev: Şantiye Şefi",
                )
            ],
        )
        # Kaynak 2: Farklı şantiye adı taşıyan ama aynı kişi için farklı T.C. içeren yeni sürüm
        doc2_id, ver2_id = _seed_doc(
            vm,
            tmp_path,
            file_name="Personel_Kaydi_2026.pdf",
            modified_at="2026-04-18T11:30:00",
            version_number=2,
            chunks=[
                (
                    4,
                    "Personel Özlük Kaydı\n"
                    "Proje: Kartal Metro Şantiyesi\n"
                    f"Adı Soyadı: Nuri Şahin\nT.C. Kimlik No: {VALID_TC_2}\n"
                    "Görev: Şantiye Şefi",
                )
            ],
        )
        # Kaynak 3: Komşu personel satırlarında başka kişilerin T.C.'leri var; Nuri Şahin satırında T.C. YOK!
        _seed_doc(
            vm,
            tmp_path,
            file_name="Santiye_Personel_Listesi_2026.pdf",
            modified_at="2026-05-01T08:00:00",
            version_number=1,
            chunks=[
                (
                    1,
                    "Şantiye Personel Listesi\n"
                    f"1 | Ali Veli | {VALID_TC_3} | Saha Mühendisi\n"
                    "2 | Nuri Şahin | — | Şantiye Şefi\n"
                    f"3 | Hasan Kaya | {VALID_TC_4} | Forman",
                )
            ],
        )

        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        payload = _post_stream_done(
            client,
            {
                "question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz, PDF olarak kaydet",
                "session_id": sess["id"],
            },
        )

        # Çelişkide durmalı, nihai PDF üretmemeli!
        assert payload["status"] == "needs_clarification"
        assert payload["pdf_export"] is None
        assert payload["file_exports"] == []
        assert len(payload["interactive_cards"]) == 1

        card = payload["interactive_cards"][0]
        assert card["field_id"] == "tc_source_conflict"
        assert card["prompt"] == "Nuri Şahin için iki kaynakta farklı kimlik bilgisi var. Hangi kaynağı esas alayım?"
        assert card["allow_free_text"] is True

        # Seçenekler: 2 çelişen kaynak + "Numarayı kendim gireceğim" + "Belgede boş bırak"
        opts = card["options"]
        src_opts = [o for o in opts if o["option_id"].startswith("tc_src:")]
        assert len(src_opts) == 2
        labels_joined = " || ".join(o["label"] for o in src_opts)
        assert "SGK_Ise_Giris_2025.pdf" in labels_joined
        assert "v1" in labels_joined and "14.03.2025" in labels_joined and "Sayfa 2" in labels_joined
        assert VALID_TC_1 in labels_joined
        assert "Personel_Kaydi_2026.pdf" in labels_joined
        assert "v2" in labels_joined and "18.04.2026" in labels_joined and "Sayfa 4" in labels_joined
        assert VALID_TC_2 in labels_joined
        # Komşu satır T.C.'leri ASLA aday olmamalı!
        assert VALID_TC_3[-4:] not in labels_joined
        assert VALID_TC_4[-4:] not in labels_joined

        assert any(o["option_id"] == "manual_tc" and "Numarayı kendim gireceğim" in o["label"] for o in opts)
        assert any(o["option_id"] == "leave_blank" and "boş bırak" in o["label"].lower() for o in opts)

        # Komşu satır T.C.'leri yanıtta yer almamalı, aday kaynak T.C.'leri açık gösterilmeli
        raw_dump = json.dumps(payload, ensure_ascii=False)
        for neighbor_tc in (VALID_TC_3, VALID_TC_4):
            assert neighbor_tc not in raw_dump

        doc_id = card["document_id"]
        q_id = card["question_id"]

        # Belirsiz serbest yanıtlar çelişkiyi çözmemeli ve PDF üretmemeli!
        for vague in ("tamam devam et", "pdf", "ikisi de olur"):
            r_bad = client.post(
                f"/api/official-documents/{doc_id}/questions/{q_id}/answer",
                json={"free_text": vague, "action": "free_text"},
            )
            assert r_bad.status_code == 422
            bad_data = r_bad.json()
            assert bad_data["valid"] is False
            assert "çözülmedi" in bad_data["error"].lower() or "belirtmiyor" in bad_data["error"].lower()
            st_mid = client.get(f"/api/official-documents/{doc_id}").json()
            assert st_mid["status"] == "collecting"
            assert st_mid["pdf_export"] is None

        # İkinci kaynağı seç (proje benzerliği olmayan kaynak bile kullanıcı seçimiyle esas alınmalı!)
        opt_src2 = next(o for o in src_opts if "Personel_Kaydi_2026.pdf" in o["label"])
        r_ok = client.post(
            f"/api/official-documents/{doc_id}/questions/{q_id}/answer",
            json={"selected_option_id": opt_src2["option_id"], "action": "select"},
        )
        assert r_ok.status_code == 200
        ans_data = r_ok.json()
        assert ans_data["valid"] is True
        assert ans_data["completed"] is True
        assert ans_data["pdf_export"] is not None

        # Seçilen kaynak provenance'a tam olarak bağlanmalı (doc_id, version_id, version_number, page_number)
        st_done = client.get(f"/api/official-documents/{doc_id}").json()
        assert st_done["status"] == "completed"
        tc_prov = st_done["provenance"]["tc_kimlik_no"]
        assert tc_prov["source"] == "archive"
        assert tc_prov["doc_id"] == doc2_id
        assert tc_prov["version_id"] == ver2_id
        assert tc_prov["version_number"] == 2
        assert tc_prov["page_number"] == 4
        assert tc_prov["file_name"] == "Personel_Kaydi_2026.pdf"
        assert tc_prov["value"] == VALID_TC_2

        # Sohbet geçmişinde seçilen T.C. açık yer almalı ve TEK PDF olmalı
        chat = client.get(f"/api/chats/{sess['id']}").json()
        chat_dump = json.dumps(chat, ensure_ascii=False)
        assert VALID_TC_2 in chat_dump
        assert VALID_TC_3 not in chat_dump and VALID_TC_4 not in chat_dump
        exported_pdfs = [
            f
            for m in chat["messages"]
            for f in (m.get("file_exports") or [])
            if str(f.get("file_name", "")).lower().endswith(".pdf")
        ]
        assert len(exported_pdfs) == 1

        # PDF indirilebilir ve içinde YALNIZCA seçilen kaynağın T.C.'si bulunmalı!
        exp_id = ans_data["pdf_export"]["export_id"]
        r_dl = client.get(f"/api/export/pdf/{exp_id}")
        assert r_dl.status_code == 200
        pdf_txt = _extract_pdf_text(ans_data["pdf_export"]["file_path"])
        assert VALID_TC_2 in pdf_txt
        assert VALID_TC_1 not in pdf_txt
        assert VALID_TC_3 not in pdf_txt
        assert VALID_TC_4 not in pdf_txt
        assert doc1_id != doc2_id and ver1_id != ver2_id
    finally:
        vm.close()


def test_scenario_1b_tc_conflict_free_text_manual_and_leave_blank_for_any_person(tmp_path: Path):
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
        _seed_doc(
            vm,
            tmp_path,
            file_name="Bordro_2025.pdf",
            modified_at="2025-11-05T10:00:00",
            version_number=1,
            chunks=[(1, f"Bordro Kaydı\nAdı Soyadı: Kerem Aydın\nT.C. Kimlik No: {VALID_TC_1}")],
        )
        doc2_id, _ = _seed_doc(
            vm,
            tmp_path,
            file_name="SGK_Guncel_2026.pdf",
            modified_at="2026-02-20T14:00:00",
            version_number=3,
            chunks=[(3, f"SGK Bildirgesi\nAdı Soyadı: Kerem Aydın\nT.C. Kimlik No: {VALID_TC_2}")],
        )

        # A) Serbest yanıtla açıkça kaynak seçme (belge adıyla)
        p1 = _post_stream_done(
            client,
            {"question": "Kerem Aydın adına Ataşehir Finans Şantiyesi için şantiye şefi atama yazısı yaz, PDF ver"},
        )
        c1 = p1["interactive_cards"][0]
        assert c1["prompt"] == "Kerem Aydın için iki kaynakta farklı kimlik bilgisi var. Hangi kaynağı esas alayım?"
        r_ft = client.post(
            f"/api/official-documents/{c1['document_id']}/questions/{c1['question_id']}/answer",
            json={"free_text": "SGK_Guncel_2026 esas alınsın", "action": "free_text"},
        )
        assert r_ft.status_code == 200
        d_ft = r_ft.json()
        assert d_ft["completed"] is True
        assert d_ft["provenance"]["tc_kimlik_no"]["doc_id"] == doc2_id
        assert VALID_TC_2 in _extract_pdf_text(d_ft["pdf_export"]["file_path"])

        # B) "Numarayı kendim gireceğim" -> tc_kimlik_no kartı açılır -> elle girilince PDF oluşur
        p2 = _post_stream_done(
            client,
            {"question": "Kerem Aydın adına Ataşehir Finans Şantiyesi için şantiye şefi atama yazısı yaz, PDF ver"},
        )
        c2 = p2["interactive_cards"][0]
        r_man = client.post(
            f"/api/official-documents/{c2['document_id']}/questions/{c2['question_id']}/answer",
            json={"selected_option_id": "manual_tc", "action": "manual_entry"},
        )
        assert r_man.status_code == 200
        d_man = r_man.json()
        assert d_man["completed"] is False
        assert d_man["next_card"]["field_id"] == "tc_kimlik_no"

        r_man2 = client.post(
            f"/api/official-documents/{c2['document_id']}/questions/{d_man['next_card']['question_id']}/answer",
            json={"free_text": VALID_TC_3, "action": "free_text"},
        )
        assert r_man2.status_code == 200
        d_man2 = r_man2.json()
        assert d_man2["completed"] is True
        assert VALID_TC_3 in json.dumps(d_man2, ensure_ascii=False)
        assert VALID_TC_3 in _extract_pdf_text(d_man2["pdf_export"]["file_path"])

        # C) "Belgede boş bırak" -> boşluklu T.C. satırıyla PDF oluşur
        p3 = _post_stream_done(
            client,
            {"question": "Kerem Aydın adına Ataşehir Finans Şantiyesi için şantiye şefi atama yazısı yaz, PDF ver"},
        )
        c3 = p3["interactive_cards"][0]
        r_blk = client.post(
            f"/api/official-documents/{c3['document_id']}/questions/{c3['question_id']}/answer",
            json={"selected_option_id": "leave_blank", "action": "leave_blank"},
        )
        assert r_blk.status_code == 200
        d_blk = r_blk.json()
        assert d_blk["completed"] is True
        pdf_blk = _extract_pdf_text(d_blk["pdf_export"]["file_path"])
        assert "T.C. Kimlik No: ........................" in pdf_blk
        assert VALID_TC_1 not in pdf_blk and VALID_TC_2 not in pdf_blk
    finally:
        vm.close()


# ---------------------------------------------------------------------------
# Senaryo 2: Zorunlu/İstenen T.C. Bulunamadığında Doğrudan Kart + Doğal İfadeler
# ---------------------------------------------------------------------------


def test_scenario_2_missing_required_tc_natural_phrases_and_suppression(tmp_path: Path):
    # Doğal Türkçe T.C. ifadeleri birim kontrolü
    for phrase in (
        "TC numarasını kullan",
        "TC’sini ekle",
        "TC'sini ekle",
        "TCKN ekleyerek yaz",
        "kimlik numarası ile hazırla",
    ):
        tc_req, tc_sup = detect_tc_preference(phrase)
        assert tc_req is True and tc_sup is False, phrase

    for sup_phrase in ("T.C. ekleme", "TC ekleme", "kimlik numarası olmasın", "TC'siz hazırla"):
        tc_req, tc_sup = detect_tc_preference(sup_phrase)
        assert tc_sup is True and tc_req is False, sup_phrase

    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        # Kurum profili varsayılan olarak TC istemiyor -> kullanıcı doğal ifadeyle istiyor!
        prof = client.post(
            "/api/org-profiles",
            json={
                "legal_name": "Kuzey Zemin Mühendislik İnşaat A.Ş.",
                "signatory_name": "Mehmet Demir",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": False,
                "is_default": True,
            },
        ).json()

        # Arşivde yalnızca komşu satırda T.C. var; hedef kişinin kendi satırında T.C. YOK!
        _seed_doc(
            vm,
            tmp_path,
            file_name="Ekip_Listesi.pdf",
            chunks=[
                (
                    1,
                    f"1 - Veli Demir - {VALID_TC_4} - Teknisyen\n"
                    "2 - Nuri Şahin - Şantiye Şefi\n"
                    f"3 - Caner Öz - {VALID_TC_2} - Mühendis",
                )
            ],
        )

        # 2a. "TC’sini ekle" ile istek -> komşu satırdan TC çekmez, doğrudan tc_kimlik_no kartı açar!
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        p = _post_stream_done(
            client,
            {
                "question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz, TC’sini ekle ve PDF ver",
                "session_id": sess["id"],
            },
        )
        assert p["status"] == "needs_clarification"
        assert p["pdf_export"] is None
        assert len(p["interactive_cards"]) == 1
        card = p["interactive_cards"][0]
        assert card["field_id"] == "tc_kimlik_no"

        # Kartta T.C. girilince AYNI belge devam eder, açık T.C. sohbette ve PDF'de görünür!
        r_tc = client.post(
            f"/api/official-documents/{card['document_id']}/questions/{card['question_id']}/answer",
            json={"free_text": VALID_TC_1, "action": "free_text"},
        )
        assert r_tc.status_code == 200
        d_tc = r_tc.json()
        assert d_tc["completed"] is True
        assert d_tc["document_id"] == card["document_id"]
        assert VALID_TC_1 in d_tc["payload"]["answer_text"]

        chat = client.get(f"/api/chats/{sess['id']}").json()
        assert VALID_TC_1 in json.dumps(chat, ensure_ascii=False)
        pdf_txt = _extract_pdf_text(d_tc["pdf_export"]["file_path"])
        assert VALID_TC_1 in pdf_txt
        assert VALID_TC_4 not in pdf_txt and VALID_TC_2 not in pdf_txt

        # 2b. "TC numarasını kullan" ve "TCKN" ifadeleri de kartı açmalı
        for variant_q in (
            "Nuri Şahin için RAMS Ayazağa Şantiyesi şantiye şefi atama yazısı, TC numarasını kullan, PDF ver",
            "Nuri Şahin için RAMS Ayazağa Şantiyesi şantiye şefi atama yazısı, TCKN ile PDF kaydet",
        ):
            pv = _post_stream_done(client, {"question": variant_q})
            assert pv["status"] == "needs_clarification"
            assert pv["interactive_cards"][0]["field_id"] == "tc_kimlik_no"

        # 2c. Kurum profili require_tc_kimlik=True iken "T.C. ekleme" şablonu geçersiz kılmalı!
        client.put(f"/api/org-profiles/{prof['id']}", json={"require_tc_kimlik": True})
        p_no_tc = _post_stream_done(
            client,
            {
                "question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz, T.C. ekleme, PDF olarak kaydet",
            },
        )
        assert p_no_tc["status"] == "completed"
        assert p_no_tc["pdf_export"] is not None
        assert p_no_tc["interactive_cards"] == []
        pdf_no_tc = _extract_pdf_text(p_no_tc["pdf_export"]["file_path"])
        assert "T.C. Kimlik No" not in pdf_no_tc
    finally:
        vm.close()


# ---------------------------------------------------------------------------
# Senaryo 3: Genel PDF İsteklerinde Tercih Kartları (Dil, Üslup, İmza, Tarih)
# ---------------------------------------------------------------------------


def test_scenario_3_general_pdf_preference_cards_partial_and_simple_list(tmp_path: Path):
    # Basit sipariş listesi "önce bana sor" yoksa kesintiye uğramaz
    assert (
        OfficialDocumentService.is_general_pdf_preference_workflow_request(
            "20 kişilik etli pilav için malzeme sipariş listesi hazırla, PDF ver"
        )
        is False
    )
    # "İngilizce, imzasız ve tarihsiz" zaten verilenleri tekrar sormaz
    g_part = detect_general_pdf_preferences("İngilizce, imzasız ve tarihsiz müşteri bilgilendirme yazısı PDF hazırla")
    assert g_part["language"] == "en"
    assert g_part["include_signature"] is False
    assert g_part["date_pref"] == "none"
    assert g_part["missing_prefs"] == ["pdf_tone"]

    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))

        # 3a. "önce bana sor" ile genel PDF -> Dil -> Üslup -> İmza -> Tarih (seçenek + serbest tarih) -> TEK PDF!
        sess_a = client.post("/api/chats", json={"mode": "assistant"}).json()
        p0 = _post_stream_done(
            client,
            {
                "question": "Müşteri bilgilendirme yazısı hazırla, PDF ver, önce bana sor",
                "session_id": sess_a["id"],
            },
        )
        assert p0["status"] == "needs_clarification"
        assert p0["pdf_export"] is None
        c_lang = p0["interactive_cards"][0]
        assert c_lang["field_id"] == "pdf_language"
        assert {o["label"] for o in c_lang["options"]} == {"Türkçe", "İngilizce", "Diğer"}

        # Dil: İngilizce (seçenek tıklama)
        r_lang = client.post(
            f"/api/official-documents/{c_lang['document_id']}/questions/{c_lang['question_id']}/answer",
            json={"selected_option_id": "lang:en", "action": "select"},
        ).json()
        assert r_lang["completed"] is False
        c_tone = r_lang["next_card"]
        assert c_tone["field_id"] == "pdf_tone"
        assert {o["label"] for o in c_tone["options"]} == {"Resmî", "Sade"}

        # Üslup: Resmî (seçenek tıklama)
        r_tone = client.post(
            f"/api/official-documents/{c_tone['document_id']}/questions/{c_tone['question_id']}/answer",
            json={"selected_option_id": "tone:formal", "action": "select"},
        ).json()
        assert r_tone["completed"] is False
        c_sig = r_tone["next_card"]
        assert c_sig["field_id"] == "pdf_signature"
        assert {o["label"] for o in c_sig["options"]} == {"Ekle", "Ekleme"}

        # İmza: Ekle (seçenek tıklama)
        r_sig = client.post(
            f"/api/official-documents/{c_sig['document_id']}/questions/{c_sig['question_id']}/answer",
            json={"selected_option_id": "sig:yes", "action": "select"},
        ).json()
        assert r_sig["completed"] is False
        c_date = r_sig["next_card"]
        assert c_date["field_id"] == "pdf_date"
        assert {o["label"] for o in c_date["options"]} == {"Bugün", "Gün ve ay boş", "Tarihsiz", "Kendim yazacağım"}

        # Tarih: Serbest metinle özel tarih yaz ("15.06.2026") -> "devam et" demeden otomatik TEK PDF üret!
        r_date = client.post(
            f"/api/official-documents/{c_date['document_id']}/questions/{c_date['question_id']}/answer",
            json={"free_text": "15.06.2026", "action": "free_text"},
        ).json()
        assert r_date["valid"] is True
        assert r_date["completed"] is True
        assert r_date["pdf_export"] is not None

        pdf_a_txt = _extract_pdf_text(r_date["pdf_export"]["file_path"])
        assert "15.06.2026" in pdf_a_txt
        assert "Date:" in pdf_a_txt
        assert "Subject:" in pdf_a_txt
        assert "Authorized Signature" in pdf_a_txt

        # Sohbet oturumunda yalnızca TEK nihai PDF olmalı
        chat_a = client.get(f"/api/chats/{sess_a['id']}").json()
        pdfs_a = [
            f
            for m in chat_a["messages"]
            for f in (m.get("file_exports") or [])
            if str(f.get("file_name", "")).lower().endswith(".pdf")
        ]
        assert len(pdfs_a) == 1

        # 3b. "İngilizce, imzasız ve tarihsiz PDF hazırla" -> bunları TEKRAR SORMA, yalnızca Üslup sor!
        sess_b = client.post("/api/chats", json={"mode": "assistant"}).json()
        pb0 = _post_stream_done(
            client,
            {
                "question": "İngilizce, imzasız ve tarihsiz müşteri bilgilendirme yazısı PDF hazırla, önce bana sor",
                "session_id": sess_b["id"],
            },
        )
        assert pb0["status"] == "needs_clarification"
        assert pb0["pdf_export"] is None
        cb_tone = pb0["interactive_cards"][0]
        assert cb_tone["field_id"] == "pdf_tone"  # Dil, İmza, Tarih tekrar sorulmadı!

        rb_done = client.post(
            f"/api/official-documents/{cb_tone['document_id']}/questions/{cb_tone['question_id']}/answer",
            json={"free_text": "Sade", "action": "free_text"},
        ).json()
        assert rb_done["valid"] is True
        assert rb_done["completed"] is True
        assert rb_done["pdf_export"] is not None
        pdf_b_txt = _extract_pdf_text(rb_done["pdf_export"]["file_path"])
        assert "Date:" not in pdf_b_txt and "Tarih:" not in pdf_b_txt
        assert "Authorized Signature" not in pdf_b_txt and "Yetkili İmza" not in pdf_b_txt
        assert "plain document" in pdf_b_txt.lower() or "information note" in pdf_b_txt.lower()

        # 3c. Basit sipariş listesi ("önce bana sor" ile) -> gereksiz İmza sorusu ASLA açılmamalı!
        sess_c = client.post("/api/chats", json={"mode": "assistant"}).json()
        pc0 = _post_stream_done(
            client,
            {
                "question": "20 kişilik etli pilav sipariş listesi PDF hazırla, önce bana sor",
                "session_id": sess_c["id"],
            },
        )
        assert pc0["status"] == "needs_clarification"
        cc0 = pc0["interactive_cards"][0]
        assert cc0["field_id"] == "pdf_language"

        # Kullanıcı tek serbest yanıtla Türkçe + Sade + Tarihsiz verir -> İmza sorulmadan tek PDF oluşur!
        rc_done = client.post(
            f"/api/official-documents/{cc0['document_id']}/questions/{cc0['question_id']}/answer",
            json={"free_text": "Türkçe, sade ve tarihsiz olsun", "action": "free_text"},
        ).json()
        assert rc_done["valid"] is True
        assert rc_done["completed"] is True
        assert rc_done["next_card"] is None
        assert rc_done["pdf_export"] is not None

        doc_c_state = client.get(f"/api/official-documents/{cc0['document_id']}").json()
        asked_fields_c = [q["field_id"] for q in doc_c_state["questions"]]
        assert "pdf_signature" not in asked_fields_c
        pdf_c_txt = _extract_pdf_text(rc_done["pdf_export"]["file_path"])
        assert "Tarih:" not in pdf_c_txt
        assert "Yetkili İmza" not in pdf_c_txt
        assert "Authorized Signature" not in pdf_c_txt
        assert "Malzeme 1" not in pdf_c_txt
        assert "Belirtilecek" not in pdf_c_txt
    finally:
        vm.close()


def test_acceptance_two_pdfs_same_card_preferences_preserve_distinct_items(tmp_path: Path):
    """Kabul Testi 1 & 2:
    Aynı tercihleri kullanarak normal sohbet ekranından iki PDF üret:
    biri '3 çuval pirinç', diğeri '8 kutu eldiven' içersin.
    Son kartı cevapladıktan sonra indirilen iki PDF'nin metnini oku:
    - Her dosyada yalnız kendi kalemi ve miktarı bulunmalı
    - 'Malzeme 1 / Belirtilecek' görünmemeli
    - 'resmî üslup' seçmek sipariş kalemlerini silmemeli
    """
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        dl_counter = 0

        def _run_card_flow_with_same_preferences(prompt_text: str) -> str:
            nonlocal dl_counter
            dl_counter += 1
            sess = client.post("/api/chats", json={"mode": "assistant"}).json()
            p0 = _post_stream_done(
                client,
                {
                    "question": prompt_text,
                    "session_id": sess["id"],
                },
            )
            assert p0["status"] == "needs_clarification"
            card = p0["interactive_cards"][0]

            # Aynı tercih dizisi: Türkçe -> Resmî üslup -> İmza Ekleme (sorulursa) -> Tarihsiz
            pref_answers = {
                "pdf_language": {"selected_option_id": "lang:tr", "action": "select"},
                "pdf_tone": {"selected_option_id": "tone:formal", "action": "select"},
                "pdf_signature": {"selected_option_id": "sig:no", "action": "select"},
                "pdf_date": {"selected_option_id": "date:none", "action": "select"},
            }
            last_res: dict[str, Any] = {}
            while card is not None:
                fid = card["field_id"]
                assert fid in pref_answers, f"Beklenmeyen kart alanı: {fid}"
                last_res = client.post(
                    f"/api/official-documents/{card['document_id']}/questions/{card['question_id']}/answer",
                    json=pref_answers[fid],
                ).json()
                assert last_res["valid"] is True
                card = last_res.get("next_card")

            assert last_res.get("completed") is True
            assert last_res.get("pdf_export") is not None
            pdf_url = last_res["pdf_export"]["download_url"]
            dl_resp = client.get(pdf_url)
            assert dl_resp.status_code == 200
            dl_path = tmp_path / f"downloaded_{dl_counter}.pdf"
            dl_path.write_bytes(dl_resp.content)
            return _extract_pdf_text(str(dl_path))

        pdf1_text = _run_card_flow_with_same_preferences(
            "3 çuval pirinç için sipariş listesi hazırla, PDF olarak ver, önce bana sor"
        )
        pdf2_text = _run_card_flow_with_same_preferences(
            "8 kutu eldiven için sipariş listesi hazırla, PDF olarak ver, önce bana sor"
        )

        norm1 = normalize_turkish(pdf1_text.lower())
        norm2 = normalize_turkish(pdf2_text.lower())

        # 1. PDF yalnız kendi kalemi ve miktarını ("3 çuval pirinç") içermeli
        assert "3 cuval pirinc" in norm1
        assert "8 kutu" not in norm1
        assert "eldiven" not in norm1
        assert "malzeme 1" not in norm1
        assert "belirtilecek" not in norm1

        # 2. PDF yalnız kendi kalemi ve miktarını ("8 kutu eldiven") içermeli
        assert "8 kutu eldiven" in norm2
        assert "3 cuval" not in norm2
        assert "pirinc" not in norm2
        assert "malzeme 1" not in norm2
        assert "belirtilecek" not in norm2
    finally:
        vm.close()


def test_acceptance_appointment_letter_preserves_unique_duty_sentence_after_cards(tmp_path: Path):
    """Kabul Testi 3:
    Atama yazısına özgün bir görev cümlesi ekle; kart akışından (kaynak seçimi ve 'tarihsiz' tercihi dahil)
    sonra bu cümlenin ve doğrulanmış kişi/firma alanlarının PDF'de korunduğunu doğrula.
    Kaynaktaki hiçbir seçeneğin önceden işaretlenmediğini ve yalnızca seçilen kaydın kullanıldığını doğrula.
    """
    vm = _make_test_vm(tmp_path)
    try:
        client = TestClient(create_app(vm))
        client.post(
            "/api/org-profiles",
            json={
                "legal_name": "İSTANBUL ZEMİN MÜHENDİSLİK İNŞAAT SAN. VE TİC. A.Ş.",
                "address": "Sarıyer / İstanbul",
                "signatory_name": "Halit Yılmaz",
                "signatory_title": "Genel Müdür",
                "require_tc_kimlik": True,
                "is_default": True,
            },
        )
        _seed_doc(
            vm,
            tmp_path,
            file_name="Santiye_Kadro_2025.pdf",
            modified_at="2025-03-10T09:00:00",
            version_number=1,
            chunks=[
                (
                    2,
                    "Personel Kadro Kaydı\n"
                    f"Adı Soyadı: Nuri Şahin\nT.C. Kimlik No: {VALID_TC_1}\n"
                    "Görev: Şantiye Şefi\nProje: RAMS Ayazağa Şantiyesi",
                )
            ],
        )
        _seed_doc(
            vm,
            tmp_path,
            file_name="Personel_Sozlesme_2026.pdf",
            modified_at="2026-02-15T14:30:00",
            version_number=2,
            chunks=[
                (
                    5,
                    "Personel Sözleşmesi\n"
                    f"Adı Soyadı: Nuri Şahin\nT.C. Kimlik No: {VALID_TC_2}\n"
                    "Görev: Şantiye Şefi\nProje: RAMS Ayazağa Şantiyesi",
                )
            ],
        )

        sess = client.post("/api/chats", json={"mode": "assistant"}).json()

        unique_duty_sentence = (
            "Saha iksa ve fore kazık imalatlarının günlük deformasyon okumalarını "
            "denetlemek ve haftalık geoteknik ilerleme raporunu onaylamakla yetkilidir."
        )
        prompt = (
            f"Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı hazırla, "
            f"TC numarasını ekle, önce bana sor, PDF ver. {unique_duty_sentence}"
        )

        p0 = _post_stream_done(
            client,
            {
                "question": prompt,
                "session_id": sess["id"],
            },
        )
        assert p0["status"] == "needs_clarification"
        card_tc = p0["interactive_cards"][0]
        assert card_tc["field_id"] == "tc_source_conflict"

        # Hiçbir kaynak seçeneği önceden işaretlenmiş (selected/checked/default) olmamalı
        for opt in card_tc["options"]:
            assert not opt.get("selected")
            assert not opt.get("checked")
            assert not opt.get("default")

        # 2. kaynağı (Personel_Sozlesme_2026.pdf -> VALID_TC_2) seç
        src_opt_2 = next(
            o for o in card_tc["options"] if "Personel_Sozlesme_2026.pdf" in o["label"]
        )
        r1 = client.post(
            f"/api/official-documents/{card_tc['document_id']}/questions/{card_tc['question_id']}/answer",
            json={"selected_option_id": src_opt_2["option_id"], "action": "select"},
        ).json()
        assert r1["valid"] is True
        assert r1["completed"] is False

        # Sıradaki kart: "önce bana sor" nedeniyle tarih tercihi kartı ("Tarihsiz" seçmek görev tanımını değiştirmemeli!)
        card_date = r1["next_card"]
        assert card_date is not None
        assert card_date["field_id"] == "pdf_date"

        r2 = client.post(
            f"/api/official-documents/{card_date['document_id']}/questions/{card_date['question_id']}/answer",
            json={"selected_option_id": "date:none", "action": "select"},
        ).json()
        assert r2["valid"] is True
        assert r2["completed"] is True
        assert r2["pdf_export"] is not None

        pdf_txt = _extract_pdf_text(r2["pdf_export"]["file_path"])
        flat_pdf_txt = " ".join(pdf_txt.split())
        norm_pdf = normalize_turkish(flat_pdf_txt.lower())

        # Standart doğrulanmış kişi/firma/proje alanları ve seçilen kaynak kaydı korunmalı
        assert "ŞANTİYE ŞEFİ ATAMA YAZISI" in flat_pdf_txt
        assert "İSTANBUL ZEMİN MÜHENDİSLİK İNŞAAT SAN. VE TİC. A.Ş." in flat_pdf_txt
        assert "Nuri Şahin" in flat_pdf_txt
        assert "RAMS Ayazağa Şantiyesi" in flat_pdf_txt
        assert VALID_TC_2 in flat_pdf_txt
        assert VALID_TC_1 not in flat_pdf_txt
        # Tarihsiz seçildiği için Tarih satırı olmamalı
        assert "Tarih:" not in flat_pdf_txt
        # Özgün görev cümlesi eksiksiz korunmalı
        assert "fore kazik imalatlarinin gunluk deformasyon okumalarini denetlemek" in norm_pdf
        assert "haftalik geoteknik ilerleme raporunu onaylamakla yetkilidir" in norm_pdf

    finally:
        vm.close()


def test_acceptance_unrecognized_doc_type_archive_delivery_time_comparison_pdf(tmp_path: Path):
    """Kabul Testi 4:
    Kodda özel şablonu olmayan bir belge türü:
    'Bu iki belgedeki teslim sürelerini karşılaştır; farkın işe etkisini bir paragrafla açıkla ve kaynak sayfalarını göster.'
    Özel bir 'teslim süresi karşılaştırma şablonu' olmadan, arşiv kaynaklarından süreleri okuyup,
    farkın işe etkisini açıklayan paragrafı ve kaynak sayfalarını (Sayfa X) içeren PDF üretmeli.
    Hem soru kartlı ('önce bana sor') hem de doğrudan PDF üretim yolunda doğrulanır.
    """
    vm = _make_test_vm(tmp_path)
    try:
        _seed_doc(
            vm,
            tmp_path,
            file_name="Teklif_Sartnamesi_V1.pdf",
            modified_at="2026-01-10T10:00:00",
            version_number=1,
            chunks=[
                (
                    4,
                    "Madde 6 - İşin Teslim Süresi: İksa ve zemin iyileştirme imalatlarının toplam teslim süresi yer tesliminden itibaren 45 takvim günü olarak belirlenmiştir.",
                )
            ],
        )
        _seed_doc(
            vm,
            tmp_path,
            file_name="Revize_Uygulama_Sozlesmesi_V2.pdf",
            modified_at="2026-02-20T15:30:00",
            version_number=2,
            chunks=[
                (
                    9,
                    "Madde 8 - Teslim Süresi ve Takvim: İlave fore kazık imalatları nedeniyle işin toplam teslim süresi 75 takvim günü olarak revize edilmiştir.",
                )
            ],
        )

        client = TestClient(create_app(vm))

        # 4a. Soru kartlarından geçerek ('önce bana sor' ile) üretim
        sess1 = client.post("/api/chats", json={"mode": "assistant"}).json()
        q_cards = (
            "Bu iki belgedeki teslim sürelerini karşılaştır; farkın işe etkisini bir paragrafla açıkla "
            "ve kaynak sayfalarını göster. PDF olarak ver, önce bana sor."
        )
        p0 = _post_stream_done(
            client,
            {
                "question": q_cards,
                "session_id": sess1["id"],
            },
        )
        assert p0["status"] == "needs_clarification"
        c0 = p0["interactive_cards"][0]
        r_done = client.post(
            f"/api/official-documents/{c0['document_id']}/questions/{c0['question_id']}/answer",
            json={"free_text": "Türkçe, resmî, imzasız ve tarihsiz olsun", "action": "free_text"},
        ).json()
        assert r_done["valid"] is True
        assert r_done["completed"] is True
        assert r_done["pdf_export"] is not None

        pdf_card_txt = _extract_pdf_text(r_done["pdf_export"]["file_path"])
        norm_card_pdf = normalize_turkish(pdf_card_txt.lower())

        assert "Teklif_Sartnamesi_V1.pdf" in pdf_card_txt
        assert "Revize_Uygulama_Sozlesmesi_V2.pdf" in pdf_card_txt
        assert "45 takvim gunu" in norm_card_pdf
        assert "75 takvim gunu" in norm_card_pdf
        assert "30 takvim gunu" in norm_card_pdf
        assert "sayfa 4" in norm_card_pdf
        assert "sayfa 9" in norm_card_pdf
        assert "is programinin" in norm_card_pdf or "saha kaynak" in norm_card_pdf
        assert "malzeme 1" not in norm_card_pdf
        assert "belirtilecek" not in norm_card_pdf

        # 4b. Doğrudan sohbetten PDF üretim yolu (kart olmadan)
        sess2 = client.post("/api/chats", json={"mode": "assistant"}).json()
        q_direct = (
            "Bu iki belgedeki teslim sürelerini karşılaştır; farkın işe etkisini bir paragrafla açıkla "
            "ve kaynak sayfalarını göster."
        )
        p_direct = _post_stream_done(
            client,
            {
                "question": q_direct,
                "session_id": sess2["id"],
                "export_pdf": True,
            },
        )
        assert p_direct["pdf_export"] is not None
        pdf_direct_txt = _extract_pdf_text(p_direct["pdf_export"]["file_path"])
        norm_direct_pdf = normalize_turkish(pdf_direct_txt.lower())

        assert "45 takvim gunu" in norm_direct_pdf
        assert "75 takvim gunu" in norm_direct_pdf
        assert "30 takvim gunu" in norm_direct_pdf
        assert "sayfa 4" in norm_direct_pdf
        assert "sayfa 9" in norm_direct_pdf
    finally:
        vm.close()


