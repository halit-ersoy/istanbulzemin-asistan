"""Kabul testleri (008) — Açık kişi listesinden kaynaklı alan tablosu, kapsam üstünlüğü,
satır bazlı doğrulama, çelişki/adaşlık soru kartı, kesinti sonrası devam ve regresyonlar.

Tüm testler yalnızca geçici `tmp_path` kataloglarında çalışır; canlı `work/iz-test-eg2.db`
veritabanına veya gerçek kişisel verilere dokunmaz.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import openpyxl
import uvicorn
from fastapi.testclient import TestClient
from openpyxl.utils import get_column_letter

from models.catalog_model import CatalogModel
from models.schemas import (
    ConfidentialityLevel,
    ExtractedCell,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.bulk_research_service import is_bulk_research_request
from services.person_field_table_service import (
    STATUS_CONFLICT,
    STATUS_NOT_FOUND,
    STATUS_UNCHECKED,
    STATUS_UNREADABLE,
    STATUS_USER_DECLARED,
    STATUS_VERIFIED,
    parse_explicit_person_field_request,
)
from tests._mock_model_helpers import build_mock_assistant_response
from tests.test_browser_question_cards_e2e import _CDPBrowser, _find_free_port
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _DummyProvider:
    ollama_model = "qwen3:8b"
    gemini_model = "gemini-2.5-flash"
    think_enabled = False

    def get_think_enabled(self) -> bool:
        return self.think_enabled

    def call_ollama_api(self, prompt: str, **kwargs: Any) -> str:
        return ""

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        mock_out = build_mock_assistant_response(prompt)
        yield {"type": "token", "delta": mock_out if mock_out is not None else "Kısa test yanıtı."}

    def call_gemini_api(self, prompt: str, **kwargs: Any) -> str:
        return ""

    def stream_gemini_api(self, prompt: str, **kwargs: Any):
        mock_out = build_mock_assistant_response(prompt)
        yield {"type": "token", "delta": mock_out if mock_out is not None else "Kısa test yanıtı."}

    def _strip_thinking_trace(self, text: str) -> str:
        return str(text or "")


class _DummyOllama:
    def is_running(self) -> bool:
        return False

    def is_available(self) -> bool:
        return False

    def list_models(self) -> list[str]:
        return []

    def readiness(self) -> dict[str, Any]:
        return {"online": False}

    def embedding_readiness(self) -> dict[str, Any]:
        return {"ready": False, "service_available": False}


def _build_temp_app(tmp_path: Path, db_name: str = "pft_008_test.db") -> tuple[TestClient, MainViewModel, CatalogModel]:
    archive_dir = (tmp_path / "archive").resolve()
    archive_dir.mkdir(parents=True, exist_ok=True)
    export_dir = (tmp_path / "exports").resolve()
    desktop_dir = (tmp_path / "desktop").resolve()
    export_dir.mkdir(parents=True, exist_ok=True)
    desktop_dir.mkdir(parents=True, exist_ok=True)

    main_vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=(tmp_path / db_name).resolve(),
        qdrant_path=(tmp_path / "qdrant_data").resolve(),
        collection_name=f"test_008_{tmp_path.name[-8:]}",
        embedding_model="nomic-embed-text",
    )
    dummy_provider = _DummyProvider()
    dummy_ollama = _DummyOllama()
    main_vm.engine.provider = dummy_provider
    main_vm.engine.ollama = dummy_ollama

    asst = main_vm.query_vm.assistant_service
    asst.pdf_export.export_dir = export_dir
    asst.pdf_export.desktop_dir = desktop_dir
    asst.python_executor.export_dir = export_dir
    asst.python_executor.desktop_dir = desktop_dir
    asst.bulk_research_service.export_dir = export_dir
    asst.bulk_research_service.desktop_dir = desktop_dir
    asst.bulk_research_service.work_root = (tmp_path / "bulk_runs").resolve()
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
        if s:
            events.append(json.loads(s))
    return events


def _extract_done_payload(raw_text: str) -> dict[str, Any]:
    evs = _parse_ndjson(raw_text)
    done = [e for e in evs if e.get("type") == "done"]
    assert done, f"done olayı bulunamadı: {evs}"
    return dict(done[-1]["payload"])


def _seed_text_doc(
    catalog: CatalogModel,
    root_dir: Path,
    *,
    file_name: str,
    pages: list[tuple[int, str]],
    sha_tag: str,
    sha256_override: Optional[str] = None,
    category: FileCategory = FileCategory.PDF,
    health_status: FileHealthStatus = FileHealthStatus.HEALTHY,
    seed_empty_db_chunks: bool = False,
) -> tuple[int, int]:
    fp = (root_dir / file_name).resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    full_txt = "\n\n".join(txt for _, txt in pages)
    fp.write_text(full_txt or "CORRUPT_BINARY", encoding="utf-8")
    real_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    ext = fp.suffix.lower() or ".pdf"
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=ext,
        category=category,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 4, 1, 10, 0, 0).isoformat(),
        sha256=sha256_override or real_sha,
        health_status=health_status,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Test belgesi" if health_status == FileHealthStatus.HEALTHY else "Bozuk / şifreli PDF",
        page_or_sheet_count=len(pages),
    )
    chunks: list[ExtractedChunk] = []
    cursor = 0
    if health_status == FileHealthStatus.HEALTHY and not seed_empty_db_chunks:
        for idx, (page_no, content) in enumerate(pages):
            chunks.append(
                ExtractedChunk(
                    chunk_index=idx,
                    text=content,
                    char_start=cursor,
                    char_end=cursor + len(content),
                    page_number=page_no,
                    section_title=f"Sayfa {page_no}",
                )
            )
            cursor += len(content) + 2
    doc_id = catalog.upsert_document(rec, chunks, [])
    if health_status != FileHealthStatus.HEALTHY:
        catalog._conn.execute("UPDATE documents SET is_indexed = 0 WHERE id = ?", (doc_id,))
        catalog._conn.commit()
    ver = catalog.get_searchable_document_version(doc_id) or catalog.get_active_document_version(doc_id)
    version_id = int(ver["id"]) if ver else 0
    return doc_id, version_id


def _seed_excel_doc(
    catalog: CatalogModel,
    root_dir: Path,
    *,
    file_name: str,
    sheet_name: str,
    rows: list[list[tuple[str, str]]],
    sha_tag: str,
) -> tuple[int, int]:
    fp = (root_dir / file_name).resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(f"xlsx_placeholder_{sha_tag}", encoding="utf-8")
    real_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=".xlsx",
        category=FileCategory.EXCEL,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 4, 2, 11, 0, 0).isoformat(),
        sha256=real_sha,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Excel test belgesi",
        page_or_sheet_count=1,
    )
    cells: list[ExtractedCell] = []
    for r_idx, row_cols in enumerate(rows, start=2):
        for c_idx, (hdr, val) in enumerate(row_cols, start=1):
            col_letter = get_column_letter(c_idx)
            cells.append(
                ExtractedCell(
                    sheet_name=sheet_name,
                    cell_address=f"{col_letter}{r_idx}",
                    row_index=r_idx,
                    col_index=c_idx,
                    raw_value=val,
                    data_type="string",
                    column_header=hdr,
                )
            )
    doc_id = catalog.upsert_document(rec, [], cells)
    ver = catalog.get_searchable_document_version(doc_id) or catalog.get_active_document_version(doc_id)
    version_id = int(ver["id"]) if ver else 0
    return doc_id, version_id


def _seed_prior_9_docx_session(client: TestClient, catalog: CatalogModel, archive_dir: Path) -> tuple[str, list[int]]:
    prior_doc_ids: list[int] = []
    for idx in range(1, 10):
        did, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name=f"Onceki_Gorevlendirme_{idx}.docx",
            pages=[(1, f"Kuzey Zemin A.Ş. görevlendirme belgesi #{idx} (2026).")],
            sha_tag=f"prior_docx_{idx}",
            category=FileCategory.WORD,
        )
        prior_doc_ids.append(did)

    sess = client.post("/api/chats", json={"mode": "assistant", "title": "Önceki Görev"}).json()
    sid = sess["id"]

    catalog.append_chat_message(
        session_id=sid,
        role="user",
        content="Kuzey Zemin A.Ş. adına 2026 tarihli 9 DOCX görevlendirme yazısı üret.",
        mode="assistant",
    )
    catalog.append_chat_message(
        session_id=sid,
        role="assistant",
        content="Belge taslağı üretildi ancak kullanıcı tarafından reddedildi.",
        mode="assistant",
        provider_used="official_document_workflow",
        citations=[{"doc_id": did, "file_name": f"Onceki_Gorevlendirme_{i}.docx"} for i, did in enumerate(prior_doc_ids, 1)],
        status="rejected",
        coverage={"target_doc_ids": prior_doc_ids},
        interactive_cards=[{"card_type": "official_document_question", "status": "rejected", "field_id": "issuing_company"}],
    )
    return sid, prior_doc_ids


def _parse_markdown_table_rows(answer_text: str) -> list[dict[str, str]]:
    lines = [ln.strip() for ln in answer_text.splitlines() if ln.strip().startswith("|")]
    assert len(lines) >= 3, f"Markdown tablosu bulunamadı:\n{answer_text}"
    headers = [c.strip() for c in lines[0].strip("|").split("|")]
    data_rows: list[dict[str, str]] = []
    for ln in lines[2:]:
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if len(cells) != len(headers):
            continue
        data_rows.append(dict(zip(headers, cells)))
    return data_rows


def test_01_prefix_bug_pattern_and_explicit_scope_override(tmp_path: Path):
    """218-219 konuşmasındaki ön ek / sahte firma ve 9 eski dosya devralma hatasını önler."""
    client, main_vm, catalog = _build_temp_app(tmp_path)
    try:
        archive_dir = (tmp_path / "archive").resolve()
        sid, prior_doc_ids = _seed_prior_9_docx_session(client, catalog, archive_dir)

        doc_a, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="personel_1.pdf",
            pages=[(1, "Ad Soyad: Ahmet Karahan\nT.C. Kimlik No: 11111111110")],
            sha_tag="t1_a",
        )
        doc_b, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="personel_2.pdf",
            pages=[(1, "Ad Soyad: Burak Yalçın\nT.C. Kimlik No: 22222222220")],
            sha_tag="t1_b",
        )

        # 218 numaralı mesajdaki kritik kalıp: konuşma sitemi + satıra bağlı doc_id + yerel tarihler + SGK ipucu
        msg_218_like = (
            "ben senden bunu istemedim. bana aşağıdaki isimlerin T.C. kimlik numaralarını tablo olarak çıkar:\n"
            f"1. Ahmet Karahan - 06.12.2021 (doc_id={doc_a}) | SGK Sicil Numarası: 4000000011\n"
            f"2. Burak Yalçın - 09.11.2026 (doc_id={doc_b}) | SGK Sicil Numarası: 4000000022"
        )

        # Açık liste isteği genel tüm-arşiv toplu keşfe düşmemeli
        assert is_bulk_research_request(msg_218_like) is False
        parsed = parse_explicit_person_field_request(msg_218_like)
        assert parsed is not None
        assert parsed["explicit_doc_ids"] == [doc_a, doc_b]

        prior_msgs = catalog.get_session_context_messages(sid, limit_messages=None)
        prep = main_vm.query_vm.context_service.prepare(
            session_id=sid,
            current_query=msg_218_like,
            prior_messages=prior_msgs,
        )
        assert prep.context_used["explicit_scope"] is True
        assert prep.needs_clarification is False
        assert prep.active_filters == {}
        assert "company_name" not in prep.active_filters
        assert "year" not in prep.active_filters
        assert prep.target_doc_ids == [doc_a, doc_b]
        for old_did in prior_doc_ids:
            assert old_did not in prep.target_doc_ids
        assert "documents" in prep.context_used["overridden_filters"]
        assert "company_name" in prep.context_used["overridden_filters"]
        assert "year" in prep.context_used["overridden_filters"]

        # Normal sohbet girişinden (/api/assistant/stream) uçtan uca akış
        resp = client.post(
            "/api/assistant/stream",
            json={"question": msg_218_like, "session_id": sid, "allow_archive_search": True},
        )
        assert resp.status_code == 200
        payload = _extract_done_payload(resp.text)
        assert payload["provider_used"] == "person_field_table_workflow"
        assert payload["status"] == "completed"
        assert payload["abstained"] is False
        assert payload["coverage"]["context_used"]["explicit_scope"] is True
        assert "documents" in payload["coverage"]["context_used"]["overridden_filters"]

        tbl_rows = _parse_markdown_table_rows(payload["answer_text"])
        assert [r["Kişi"] for r in tbl_rows] == ["Ahmet Karahan", "Burak Yalçın"]
        assert tbl_rows[0]["T.C. Kimlik No"] == "11111111110"
        assert tbl_rows[1]["T.C. Kimlik No"] == "22222222220"
    finally:
        main_vm.close()


def test_02_twelve_person_e2e_synthetic_via_normal_chat_stream(tmp_path: Path):
    """12 kişilik sentetik senaryo: tüm edge-case'ler, soru kartı seçimi, kullanıcı beyanı ve sürüm bağlantısı."""
    client, main_vm, catalog = _build_temp_app(tmp_path)
    try:
        archive_dir = (tmp_path / "archive").resolve()
        sid, prior_doc_ids = _seed_prior_9_docx_session(client, catalog, archive_dir)

        # 1. Dosya adında 11 haneli sayı var ama metinde TC yok, yalnız SGK var
        doc_1, ver_1 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="29876543210_ayrilis_bildirgesi.pdf",
            pages=[(1, "SGK İşten Ayrılış Bildirgesi\nSigortalı: Ahmet Karahan\nSGK Sicil No: 4100000011")],
            sha_tag="row1",
        )

        # 2. Yalnız sade SGK Sicil Numarası (eşdeğerlik notu yok) -> TC sayılmaz
        doc_2, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="ise_giris_burak.pdf",
            pages=[(1, "Sigortalı İşe Giriş Bildirgesi\nAd Soyad: Burak Yalçın\nSGK Sicil Numarası: 20000000282\nNot: İşyeri sicil kaydı.")],
            sha_tag="row2",
        )

        # 3. Açık eşdeğerlik notu var -> kabul edilir
        doc_3, ver_3 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="sgk_esdegerlik_cemil.pdf",
            pages=[(1, "Sigortalı İşe Giriş Bildirgesi\nAdı Soyadı: Cemil Aydın\nSOSYAL GÜVENLİK SİCİL NUMARASI (T.C. KİMLİK NUMARASI): 21234567892")],
            sha_tag="row3",
        )

        # 4 & 5. Aynı dosyada 2 farklı kişi, satıra bölünmüş TC ve diğer kişiye sızmama
        doc_4, ver_4 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="coklu_personel_listesi.pdf",
            pages=[(
                1,
                "Personel Özlük Kaydı\n"
                "Ad Soyad: Deniz Arslan\n"
                "T.C. Kimlik No:\n"
                "31234\n"
                "567894\n"
                "Doğum Tarihi: 01.01.1990\n"
                "---\n"
                "Ad Soyad: Emre Şahin\n"
                "T.C. Kimlik No: 39876543216\n"
                "Şantiye: Tuzla"
            )],
            sha_tag="row4_5",
        )

        # 6. Aynı isimli iki kişi (adaşlık)
        doc_5, ver_5 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="adas_kayitlar.pdf",
            pages=[(
                1,
                "Personel Özlük Kaydı\n"
                "Ad Soyad: Fatih Çelik | Baba Adı: Ali | Doğum Tarihi: 12.03.1985 | T.C. Kimlik No: 41234567890\n"
                "---\n"
                "Ad Soyad: Fatih Çelik | Baba Adı: Veli | Doğum Tarihi: 19.08.1992 | T.C. Kimlik No: 49876543212"
            )],
            sha_tag="row6",
        )

        # 7. Atanmış belge Yüksekte Çalışma Katılım Sertifikası (TC yok); ikincil belgede TC bulunuyor
        doc_6, ver_6 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="yuksekte_calisma_sertifikasi.pdf",
            pages=[(1, "Yüksekte Çalışma Katılım Sertifikası\nKatılımcı: Gökhan Yıldız\nSertifika No: 55123456789")],
            sha_tag="row7_cert",
        )
        doc_7, ver_7 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="ozluk_kaydi_gokhan.txt",
            pages=[(1, "Personel Özlük Kaydı\nPersonel: Gökhan Yıldız\nT.C. Kimlik Numarası: 51234567896")],
            sha_tag="row7_sec",
            category=FileCategory.TEXT,
        )

        # 8. Çelişkili iki ikincil kaynak (atanmış doc_id yok)
        doc_8, ver_8 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="sube_a_listesi.txt",
            pages=[(1, "Hakan Öztürk | T.C. Kimlik No: 61234567898 | Şantiye: Anadolu")],
            sha_tag="row8_a",
            category=FileCategory.TEXT,
        )
        doc_9, ver_9 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="sube_b_listesi.txt",
            pages=[(1, "Hakan Öztürk | T.C. Kimlik No: 69876543210 | Şantiye: Avrupa")],
            sha_tag="row8_b",
            category=FileCategory.TEXT,
        )

        # 9. Bozuk / okunamayan belge
        doc_10, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="bozuk_dosya_ibrahim.pdf",
            pages=[],
            sha_tag="row9_corrupt",
            health_status=FileHealthStatus.CORRUPTED,
        )

        # 10. İki sürümlü belge: doc_id != searchable_version_id (v2 seçilmeli ve v2 metni okunmalı!)
        doc_11, ver_11_v1 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="guncel_ozluk_kemal.pdf",
            pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Kemal Doğan\nT.C. Kimlik No: 71111111110")],
            sha_tag="row10_v1",
        )
        doc_11_b, ver_11_v2 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="guncel_ozluk_kemal.pdf",
            pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Kemal Doğan\nT.C. Kimlik No: 72222222220")],
            sha_tag="row10_v2",
        )
        assert doc_11 == doc_11_b
        assert ver_11_v2 > ver_11_v1
        assert doc_11 != ver_11_v2

        # 11. DB'de metin katmanı boş ama dosya diskte mevcut -> OCR/extractor yedek yolu
        doc_12, ver_12 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="tarama_ocr_levent.pdf",
            pages=[(1, "TARAMA")],
            sha_tag="row11_ocr",
            seed_empty_db_chunks=True,
        )
        ocr_calls: list[str] = []

        class _MockOcrExtractor:
            def extract(self, path_obj: Path) -> Any:
                ocr_calls.append(path_obj.name)
                if path_obj.name == "tarama_ocr_levent.pdf":
                    return SimpleNamespace(
                        chunks=[
                            SimpleNamespace(
                                text="Personel Özlük Kaydı\nAd Soyad: Levent Kaya\nT.C. Kimlik Numarası: 81234567894",
                                page_number=1,
                            )
                        ]
                    )
                return SimpleNamespace(chunks=[])

        main_vm.query_vm.assistant_service.person_field_table_service.extractor = _MockOcrExtractor()

        # 12. Excel dosyasında "Soyad, Ad" biçiminde kişi
        doc_13, ver_13 = _seed_excel_doc(
            catalog,
            archive_dir,
            file_name="personel_tablosu.xlsx",
            sheet_name="Kadrolar",
            rows=[
                [("Personel", "Özkan, Murat"), ("T.C. Kimlik Numarası", "91234567896"), ("Şantiye", "Gebze")],
            ],
            sha_tag="row12_xlsx",
        )

        prompt_12 = (
            "ben senden bunu istemedim. bana aşağıdaki 12 kişinin T.C. kimlik numaralarını sırayla kontrol edip "
            "kaynaklı tablo olarak çıkar:\n"
            f"1. Ahmet Karahan - 06.12.2021 (doc_id={doc_1})\n"
            f"2. Burak Yalçın (doc_id={doc_2}) | SGK Sicil Numarası: 20000000282\n"
            f"3. Cemil Aydın (doc_id={doc_3})\n"
            f"4. Deniz Arslan (doc_id={doc_4})\n"
            f"5. Emre Şahin (doc_id={doc_4})\n"
            f"6. Fatih Çelik (doc_id={doc_5})\n"
            f"7. Gökhan Yıldız (doc_id={doc_6})\n"
            "8. Hakan Öztürk - 09.11.2026\n"
            f"9. İbrahim Şimşek (doc_id={doc_10})\n"
            f"10. Kemal Doğan (doc_id={doc_11})\n"
            f"11. Levent Kaya (doc_id={doc_12})\n"
            f"12. Murat Özkan (doc_id={doc_13})"
        )

        r_stream = client.post(
            "/api/assistant/stream",
            json={"question": prompt_12, "session_id": sid, "allow_archive_search": True},
        )
        assert r_stream.status_code == 200
        p1 = _extract_done_payload(r_stream.text)
        task_id = p1["task_id"]

        assert p1["provider_used"] == "person_field_table_workflow"
        assert p1["status"] == "needs_clarification"
        assert p1["abstained"] is False
        assert p1["coverage"]["context_used"]["explicit_scope"] is True
        for old_did in prior_doc_ids:
            assert f"Onceki_Gorevlendirme_" not in p1["answer_text"]

        rp = p1["coverage"]["row_progress"]
        assert rp["total_rows"] == 12
        assert rp["checked_count"] == 12
        assert rp["verified_count"] == 7  # satır 3, 4, 5, 7, 10, 11, 12
        assert rp["conflict_count"] == 2  # satır 6, 8
        assert rp["unreadable_count"] == 1  # satır 9
        assert rp["not_found_count"] == 2  # satır 1, 2
        assert rp["unchecked_count"] == 0

        # Görev izinde arama/okuma/doğrulama adımları ve birden çok okuma kaydedilmiş olmalı
        task_detail = client.get(f"/api/tasks/{task_id}").json()
        steps_by_name = {s["step_name"]: s for s in task_detail["steps"]}
        assert steps_by_name["search"]["status"] == "completed"
        assert steps_by_name["read"]["status"] == "completed"
        assert steps_by_name["validate"]["status"] == "completed"
        assert steps_by_name["read"]["output"]["documents_read_count"] >= 10

        # Tablo satırları sırayla kontrol et
        tbl = _parse_markdown_table_rows(p1["answer_text"])
        assert len(tbl) == 12
        expected_names = [
            "Ahmet Karahan", "Burak Yalçın", "Cemil Aydın", "Deniz Arslan",
            "Emre Şahin", "Fatih Çelik", "Gökhan Yıldız", "Hakan Öztürk",
            "İbrahim Şimşek", "Kemal Doğan", "Levent Kaya", "Murat Özkan",
        ]
        assert [r["Kişi"] for r in tbl] == expected_names

        # Satır 1: dosya adındaki sayı TC sayılmaz
        assert tbl[0]["T.C. Kimlik No"] == "—"
        assert tbl[0]["Durum"] == STATUS_NOT_FOUND
        assert "29876543210" != tbl[0]["T.C. Kimlik No"]
        assert tbl[0]["Belge Türü"] == "SGK İşten Ayrılış Bildirgesi"

        # Satır 2: sade SGK Sicil TC sayılmaz
        assert tbl[1]["T.C. Kimlik No"] == "—"
        assert tbl[1]["Durum"] == STATUS_NOT_FOUND

        # Satır 3: açık eşdeğerlik ile doğrulandı
        assert tbl[2]["T.C. Kimlik No"] == "21234567892"
        assert tbl[2]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_3}&ver={ver_3}" in tbl[2]["Kaynak"]

        # Satır 4 & 5: satır kırılmalı rakamlar ve aynı dosyada farklı kişiler
        assert tbl[3]["T.C. Kimlik No"] == "31234567894"
        assert tbl[3]["Durum"] == STATUS_VERIFIED
        assert tbl[4]["T.C. Kimlik No"] == "39876543216"
        assert tbl[4]["Durum"] == STATUS_VERIFIED
        assert tbl[3]["T.C. Kimlik No"] != tbl[4]["T.C. Kimlik No"]

        # Satır 6: adaşlık çelişkisi
        assert tbl[5]["T.C. Kimlik No"] == "—"
        assert tbl[5]["Durum"] == STATUS_CONFLICT

        # Satır 7: sertifika türü doğru + ikincil belgede bulundu
        assert tbl[6]["T.C. Kimlik No"] == "51234567896"
        assert tbl[6]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_7}&ver={ver_7}" in tbl[6]["Kaynak"]
        row7_db = client.get(f"/api/person-table/{task_id}").json()["rows"][6]
        assert row7_db["read_scope"]["documents_read"][0]["doc_type_label"] == "Yüksekte Çalışma Katılım Sertifikası"
        assert row7_db["read_scope"]["documents_read"][0]["doc_type_label"] != "SGK İşe Giriş Bildirgesi"

        # Satır 8: çelişkili ikincil kaynaklar
        assert tbl[7]["T.C. Kimlik No"] == "—"
        assert tbl[7]["Durum"] == STATUS_CONFLICT

        # Satır 9: bozuk/okunamayan belge
        assert tbl[8]["T.C. Kimlik No"] == "—"
        assert tbl[8]["Durum"] == STATUS_UNREADABLE

        # Satır 10: doc_id != searchable_version_id (v2 okuması ve v2 linki!)
        assert tbl[9]["T.C. Kimlik No"] == "72222222220"
        assert tbl[9]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_11}&ver={ver_11_v2}" in tbl[9]["Kaynak"]
        src_v2_resp = client.get(f"/api/archive/documents/{doc_11}/versions/{ver_11_v2}/source")
        assert src_v2_resp.status_code == 200
        assert "72222222220" in src_v2_resp.json()["extraction"]["full_text"]
        assert "71111111110" not in src_v2_resp.json()["extraction"]["full_text"]

        # Satır 11: OCR fallback
        assert "tarama_ocr_levent.pdf" in ocr_calls
        assert tbl[10]["T.C. Kimlik No"] == "81234567894"
        assert tbl[10]["Durum"] == STATUS_VERIFIED
        assert "OCR" in tbl[10]["Okunan Kapsam"]

        # Satır 12: Excel "Soyad, Ad" eşleşmesi
        assert tbl[11]["T.C. Kimlik No"] == "91234567896"
        assert tbl[11]["Durum"] == STATUS_VERIFIED
        assert "Kadrolar" in tbl[11]["Okunan Kapsam"]

        # Kart 1 (Satır 6 - Fatih Çelik): ham TC sızmaz, maskeli değer ve ayırt edici bilgi gösterir
        assert len(p1["interactive_cards"]) == 1
        card_1 = p1["interactive_cards"][0]
        assert card_1["card_type"] == "person_field_conflict_question"
        card1_dump = json.dumps(card_1, ensure_ascii=False)
        assert "41234567890" not in card1_dump
        assert "49876543212" not in card1_dump
        assert "Baba Adı" in card1_dump or "Veli" in card1_dump

        opt_veli = next(o for o in card_1["options"] if "Veli" in o["label"])
        ans_1 = client.post(
            f"/api/official-documents/{card_1['document_id']}/questions/{card_1['question_id']}/answer",
            json={"selected_option_id": opt_veli["option_id"], "idempotency_key": "k_row6"},
        )
        assert ans_1.status_code == 200
        a1 = ans_1.json()
        assert a1["valid"] is True
        assert a1["completed"] is False
        assert a1["next_card"] is not None
        card_2 = a1["next_card"]
        assert "Hakan Öztürk" in card_2["field_label"]

        # Diğer 11 satır değişmemiş, yalnız Satır 6 güncellenmiş olmalı
        state_mid = client.get(f"/api/person-table/{task_id}").json()
        assert state_mid["rows"][5]["status"] == STATUS_VERIFIED
        assert state_mid["rows"][5]["field_value"] == "49876543212"
        assert state_mid["rows"][2]["field_value"] == "21234567892"
        assert state_mid["rows"][8]["status"] == STATUS_UNREADABLE

        # Kart 2 (Satır 8 - Hakan Öztürk): önce geçersiz serbest yanıt -> 422
        ans_bad = client.post(
            f"/api/official-documents/{card_2['document_id']}/questions/{card_2['question_id']}/answer",
            json={"selected_option_id": "manual_tc", "free_text": "0123456789", "action": "manual_entry"},
        )
        assert ans_bad.status_code == 422
        assert ans_bad.json()["valid"] is False

        # Geçerli serbest yanıt -> "kullanıcı beyanı", kaynak hücresi "kullanıcı beyanı", görev tamamlanır
        ans_2 = client.post(
            f"/api/official-documents/{card_2['document_id']}/questions/{card_2['question_id']}/answer",
            json={
                "selected_option_id": "manual_tc",
                "free_text": "65554443322",
                "action": "manual_entry",
                "idempotency_key": "k_row8",
            },
        )
        assert ans_2.status_code == 200
        a2 = ans_2.json()
        assert a2["valid"] is True
        assert a2["completed"] is True
        final_payload = a2["payload"]
        assert final_payload["status"] == "completed"
        assert final_payload["abstained"] is False

        final_tbl = _parse_markdown_table_rows(final_payload["answer_text"])
        assert len(final_tbl) == 12
        assert final_tbl[5]["T.C. Kimlik No"] == "49876543212"
        assert final_tbl[5]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_5}&ver={ver_5}" in final_tbl[5]["Kaynak"]
        assert final_tbl[7]["T.C. Kimlik No"] == "65554443322"
        assert final_tbl[7]["Durum"] == STATUS_USER_DECLARED
        assert final_tbl[7]["Kaynak"] == STATUS_USER_DECLARED
        assert final_tbl[9]["T.C. Kimlik No"] == "72222222220"
        assert final_tbl[11]["T.C. Kimlik No"] == "91234567896"
        assert final_payload["coverage"]["row_progress"]["verified_count"] == 8
        assert final_payload["coverage"]["row_progress"]["user_declared_count"] == 1
        assert final_payload["coverage"]["row_progress"]["conflict_count"] == 0
    finally:
        main_vm.close()


def test_03_interruption_preserves_completed_rows_and_resume_finishes_remaining(tmp_path: Path):
    """İşlem yarıda durduğunda tamamlanan satırlar korunur, kalanlar 'Kontrol edilmedi' kalır ve resume devam eder."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_resume.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()
        docs: list[int] = []
        people = ["Deniz Kaya", "Elif Demir", "Fırat Acar", "Gizem Kurt", "Hasan Tunç"]
        tcs = ["11111111110", "22222222220", "33333333330", "44444444440", "55555555550"]
        for idx, (name, tc) in enumerate(zip(people, tcs), start=1):
            did, _ = _seed_text_doc(
                catalog,
                archive_dir,
                file_name=f"kisi_{idx}.pdf",
                pages=[(1, f"Personel Özlük Kaydı\nAd Soyad: {name}\nT.C. Kimlik No: {tc}")],
                sha_tag=f"res_{idx}",
            )
            docs.append(did)

        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]
        prompt = "Şu kişilerin T.C. kimlik numaralarını tablo çıkar:\n" + "\n".join(
            f"{i}. {name} (doc_id={did})" for i, (name, did) in enumerate(zip(people, docs), start=1)
        )

        pft_svc = main_vm.query_vm.assistant_service.person_field_table_service
        orig_eval = pft_svc._evaluate_person_row
        cancel_ev = threading.Event()
        evaluated_indices: list[int] = []

        def _cancelling_eval(row: dict[str, Any]) -> dict[str, Any]:
            res = orig_eval(row)
            evaluated_indices.append(int(row["row_index"]))
            if len(evaluated_indices) >= 2:
                cancel_ev.set()
            return res

        pft_svc._evaluate_person_row = _cancelling_eval  # type: ignore[method-assign]
        try:
            events = list(
                main_vm.query_vm.stream_assistant(
                    question=prompt,
                    session_id=sid,
                    allow_archive_search=True,
                    cancel_event=cancel_ev,
                )
            )
        finally:
            pft_svc._evaluate_person_row = orig_eval  # type: ignore[method-assign]

        done_evs = [e for e in events if e.get("type") == "done"]
        assert done_evs
        partial_payload = done_evs[-1]["payload"]
        task_id = partial_payload["task_id"]

        assert partial_payload["status"] == "partial"
        assert partial_payload["abstained"] is False
        assert partial_payload["coverage"]["resumable_person_table_task_id"] == task_id
        rp = partial_payload["coverage"]["row_progress"]
        assert rp["total_rows"] == 5
        assert rp["checked_count"] == 2
        assert rp["verified_count"] == 2
        assert rp["unchecked_count"] == 3

        part_tbl = _parse_markdown_table_rows(partial_payload["answer_text"])
        assert part_tbl[0]["Durum"] == STATUS_VERIFIED
        assert part_tbl[1]["Durum"] == STATUS_VERIFIED
        assert part_tbl[2]["Durum"] == STATUS_UNCHECKED
        assert part_tbl[3]["Durum"] == STATUS_UNCHECKED
        assert part_tbl[4]["Durum"] == STATUS_UNCHECKED

        # Resume sırasında ilk 2 satır tekrar işlenmemeli!
        resumed_indices: list[int] = []
        orig_eval2 = pft_svc._evaluate_person_row

        def _tracking_eval(row: dict[str, Any]) -> dict[str, Any]:
            resumed_indices.append(int(row["row_index"]))
            return orig_eval2(row)

        pft_svc._evaluate_person_row = _tracking_eval  # type: ignore[method-assign]
        try:
            r_res = client.post(f"/api/person-table/{task_id}/resume")
        finally:
            pft_svc._evaluate_person_row = orig_eval2  # type: ignore[method-assign]

        assert r_res.status_code == 200
        res_payload = _extract_done_payload(r_res.text)
        assert resumed_indices == [2, 3, 4]
        assert res_payload["status"] == "completed"
        rp_done = res_payload["coverage"]["row_progress"]
        assert rp_done["total_rows"] == 5
        assert rp_done["checked_count"] == 5
        assert rp_done["verified_count"] == 5
        assert rp_done["unchecked_count"] == 0

        res_tbl = _parse_markdown_table_rows(res_payload["answer_text"])
        assert [r["T.C. Kimlik No"] for r in res_tbl] == tcs
    finally:
        main_vm.close()


def test_04_regressions_single_person_followup_and_open_ended_bulk(tmp_path: Path):
    """Tek kişi sorgusu, önceki belge takip düzenlemesi ve açık uçlu tüm-arşiv toplu keşfi bozulmamalı."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_reg.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()
        doc_a, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Tek_Kisi_Ozluk.pdf",
            pages=[(1, "Ad Soyad: Ahmet Karahan\nT.C. Kimlik No: 11111111110")],
            sha_tag="reg_1",
        )
        _seed_excel_doc(
            catalog,
            archive_dir,
            file_name="Tum_Personel_2026.xlsx",
            sheet_name="Liste",
            rows=[
                [("Ad Soyad", "Ahmet Karahan"), ("Görevi", "Mühendis"), ("T.C. Kimlik No", "11111111110")],
                [("Ad Soyad", "Burak Yalçın"), ("Görevi", "Tekniker"), ("T.C. Kimlik No", "22222222220")],
            ],
            sha_tag="reg_2",
        )

        # 1. Tek kişi sorgusu -> explicit person list sayılmaz
        single_q = "Ahmet Karahan'ın T.C. kimlik numarası nedir?"
        assert parse_explicit_person_field_request(single_q) is None

        # 2. Gerçek önceki belgeye yönelen takip düzenlemesi -> önceki belge hedefini korur
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]
        catalog.append_chat_message(
            session_id=sid,
            role="user",
            content="Ahmet Karahan için atama yazısı hazırla",
            mode="assistant",
        )
        catalog.append_chat_message(
            session_id=sid,
            role="assistant",
            content="ŞANTİYE ŞEFİ ATAMA YAZISI\nTarih: 10.05.2026\nBirinci paragraf.\nİkinci paragraf uzun metin.",
            mode="assistant",
            provider_used="official_document_workflow",
            citations=[{"doc_id": doc_a, "file_name": "Tek_Kisi_Ozluk.pdf"}],
            coverage={"target_doc_ids": [doc_a]},
        )
        followup_q = "ilk yazdığın yazının ikinci paragrafını kısalt ve tarihi kaldır"
        assert parse_explicit_person_field_request(followup_q) is None
        prior_msgs = catalog.get_session_context_messages(sid, limit_messages=None)
        prep_fu = main_vm.query_vm.context_service.prepare(
            session_id=sid,
            current_query=followup_q,
            prior_messages=prior_msgs,
        )
        assert prep_fu.context_used["applied"] is True
        assert prep_fu.context_used.get("explicit_scope") is not True
        assert prep_fu.target_draft is not None
        assert prep_fu.context_used.get("target_draft_version") is not None

        doc_followup_q = "bu belgedeki numara nedir?"
        assert parse_explicit_person_field_request(doc_followup_q) is None
        prep_doc_fu = main_vm.query_vm.context_service.prepare(
            session_id=sid,
            current_query=doc_followup_q,
            prior_messages=prior_msgs,
        )
        assert doc_a in prep_doc_fu.target_doc_ids
        assert prep_doc_fu.context_used.get("explicit_scope") is not True

        # 3. Açık uçlu tüm arşiv taraması -> BulkResearchService yolu korunur
        bulk_q = "Arşivdeki tüm personellerin listesini çıkar ve Excel olarak kaydet"
        assert parse_explicit_person_field_request(bulk_q) is None
        assert is_bulk_research_request(bulk_q) is True
        resp_bulk = client.post(
            "/api/assistant/stream",
            json={"question": bulk_q, "allow_archive_search": True},
        )
        assert resp_bulk.status_code == 200
        p_bulk = _extract_done_payload(resp_bulk.text)
        assert p_bulk["provider_used"] == "bulk_research_pipeline"
    finally:
        main_vm.close()


def test_05_frontend_contract_wiring_in_dashboard_js():
    """Statik JS/CSS sözleşme kontrolü (gerçek tarayıcı tıklama testi test_09 içinde ayrıca yürütülür)."""
    root = Path(__file__).resolve().parent.parent
    js_txt = (root / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")
    css_txt = (root / "views" / "static" / "dashboard.css").read_text(encoding="utf-8")

    assert "#source:doc=" in js_txt
    assert "inline-source-link" in js_txt
    assert "openSource(docId,verId)" in js_txt
    assert "person_field_conflict_question" in js_txt
    assert "Kişi kapsamı:" in js_txt
    assert "Belge kapsamı:" in js_txt
    assert "resumable_person_table_task_id" in js_txt
    assert "/api/person-table/" in js_txt
    assert ".inline-source-link" in css_txt


def test_06_person_ownership_isolation_and_field_before_name(tmp_path: Path):
    """Önceki kişinin TCKN'sinin sonraki kişiye sızmasını önler; ayrı/ortak sorgu ve ad-öncesi alanları doğrular."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_ownership.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # İnceleme Bulgu 1 ile bire bir aynı yapı: Deniz'in TCKN'si var, Can'ın eğitim notunda TCKN yok
        doc_shared, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="isg_egitim_kaydi.pdf",
            pages=[(
                1,
                "Ad Soyad: Deniz Aslan\n"
                "T.C. Kimlik No: 11111111110\n"
                "Ad Soyad: Can Demir\n"
                "Katıldığı eğitim: İSG Eğitimi (kimlik numarası içermez)",
            )],
            sha_tag="own_shared",
        )

        # 1a. Normal sohbetten birleşik 2 kişilik sorgu -> Deniz doğrulanır, Can ASLA Deniz'in numarasını almaz!
        q_both = (
            "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n"
            f"Deniz Aslan (doc_id={doc_shared})\n"
            f"Can Demir (doc_id={doc_shared})"
        )
        r_both = client.post(
            "/api/assistant/stream",
            json={"question": q_both, "allow_archive_search": True},
        )
        assert r_both.status_code == 200
        p_both = _extract_done_payload(r_both.text)
        tbl_both = _parse_markdown_table_rows(p_both["answer_text"])
        assert [r["Kişi"] for r in tbl_both] == ["Deniz Aslan", "Can Demir"]
        assert tbl_both[0]["T.C. Kimlik No"] == "11111111110"
        assert tbl_both[0]["Durum"] == STATUS_VERIFIED
        assert tbl_both[1]["T.C. Kimlik No"] == "—"
        assert tbl_both[1]["Durum"] == STATUS_NOT_FOUND
        assert "11111111110" not in tbl_both[1]["T.C. Kimlik No"]

        # 1b. Can Demir için tek kişilik ayrı sorgu -> _evaluate_person_row + normal sohbet yolu Deniz'in numarasını vermemeli!
        pft_svc = main_vm.query_vm.assistant_service.person_field_table_service
        can_single_res = pft_svc._evaluate_person_row({"person_name": "Can Demir", "assigned_doc_id": doc_shared})
        assert can_single_res["status"] == STATUS_NOT_FOUND
        assert can_single_res["field_value"] is None

        deniz_single_res = pft_svc._evaluate_person_row({"person_name": "Deniz Aslan", "assigned_doc_id": doc_shared})
        assert deniz_single_res["status"] == STATUS_VERIFIED
        assert deniz_single_res["field_value"] == "11111111110"

        # Ayrı HTTP /api/assistant/stream sorguları: Can Demir ayrı listede bulunamaz, Deniz Aslan ayrı listede doğrulanır
        r_can_sep = client.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo çıkar:\n"
                    f"1. Can Demir (doc_id={doc_shared})\n"
                    f"2. Olmayan Kişi (doc_id={doc_shared})"
                ),
                "allow_archive_search": True,
            },
        )
        assert r_can_sep.status_code == 200
        p_can_sep = _extract_done_payload(r_can_sep.text)
        tbl_can_sep = _parse_markdown_table_rows(p_can_sep["answer_text"])
        assert tbl_can_sep[0]["Kişi"] == "Can Demir"
        assert tbl_can_sep[0]["T.C. Kimlik No"] == "—"
        assert tbl_can_sep[0]["Durum"] == STATUS_NOT_FOUND
        assert "11111111110" not in p_can_sep["answer_text"]

        r_deniz_sep = client.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo çıkar:\n"
                    f"1. Deniz Aslan (doc_id={doc_shared})\n"
                    f"2. Olmayan Kişi (doc_id={doc_shared})"
                ),
                "allow_archive_search": True,
            },
        )
        assert r_deniz_sep.status_code == 200
        p_deniz_sep = _extract_done_payload(r_deniz_sep.text)
        tbl_deniz_sep = _parse_markdown_table_rows(p_deniz_sep["answer_text"])
        assert tbl_deniz_sep[0]["Kişi"] == "Deniz Aslan"
        assert tbl_deniz_sep[0]["T.C. Kimlik No"] == "11111111110"
        assert tbl_deniz_sep[0]["Durum"] == STATUS_VERIFIED

        # 2. Tek kişilik formda adlardan önce alan yazılan düzen -> doğrulanır
        doc_before_single, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="once_alan_tek_kisi.pdf",
            pages=[(1, "T.C. Kimlik No: 22222222220\nAd Soyad: Can Demir")],
            sha_tag="own_before_single",
        )
        # 3. Boş satırlarla ayrılmış çok kişili ad-öncesi-alan formu -> herkes kendi numarasını alır
        doc_before_blank, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="once_alan_bos_satirli.pdf",
            pages=[(
                1,
                "T.C. Kimlik No: 33333333330\nAd Soyad: Efe Yılmaz\n\n"
                "T.C. Kimlik No: 44444444440\nAd Soyad: Mert Kılıç",
            )],
            sha_tag="own_before_blank",
        )
        # 4. Boş satır veya ayraç olmadan karışık yerleşimde aidiyet belirsiz -> doğrulanmış değer ÜRETMEZ
        doc_ambig, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="aidiyet_belirsiz_karisik.pdf",
            pages=[(
                1,
                "T.C. Kimlik No: 55555555550\n"
                "Ad Soyad: Ozan Tekin\n"
                "T.C. Kimlik No: 66666666660\n"
                "Ad Soyad: Pınar Şen",
            )],
            sha_tag="own_ambig",
        )

        # Önce doc_shared'i ikincil aramada kirletmemesi için yeni bir test isteğiyle doğrulama:
        # doc_before_single içindeki Can Demir için atanmış sorgu -> 22222222220 doğrulanır
        q_forms = (
            "Şu kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n"
            f"Can Demir (doc_id={doc_before_single})\n"
            f"Efe Yılmaz (doc_id={doc_before_blank})\n"
            f"Mert Kılıç (doc_id={doc_before_blank})\n"
            f"Ozan Tekin (doc_id={doc_ambig})\n"
            f"Pınar Şen (doc_id={doc_ambig})"
        )
        r_forms = client.post(
            "/api/assistant/stream",
            json={"question": q_forms, "allow_archive_search": True},
        )
        assert r_forms.status_code == 200
        p_forms = _extract_done_payload(r_forms.text)
        tbl_forms = _parse_markdown_table_rows(p_forms["answer_text"])
        assert tbl_forms[0]["Kişi"] == "Can Demir"
        assert tbl_forms[0]["T.C. Kimlik No"] == "22222222220"
        assert tbl_forms[0]["Durum"] == STATUS_VERIFIED

        assert tbl_forms[1]["Kişi"] == "Efe Yılmaz"
        assert tbl_forms[1]["T.C. Kimlik No"] == "33333333330"
        assert tbl_forms[1]["Durum"] == STATUS_VERIFIED

        assert tbl_forms[2]["Kişi"] == "Mert Kılıç"
        assert tbl_forms[2]["T.C. Kimlik No"] == "44444444440"
        assert tbl_forms[2]["Durum"] == STATUS_VERIFIED

        # Karışık / aidiyeti belirsiz formda Ozan Tekin ve Pınar Şen doğrulanmış değer ALMAZ
        assert tbl_forms[3]["Kişi"] == "Ozan Tekin"
        assert tbl_forms[3]["T.C. Kimlik No"] == "—"
        assert tbl_forms[3]["Durum"] == STATUS_NOT_FOUND
        assert "aidiyeti belirsiz" in tbl_forms[3]["Okunan Kapsam"]

        assert tbl_forms[4]["Kişi"] == "Pınar Şen"
        assert tbl_forms[4]["T.C. Kimlik No"] == "—"
        assert tbl_forms[4]["Durum"] == STATUS_NOT_FOUND
        assert "aidiyeti belirsiz" in tbl_forms[4]["Okunan Kapsam"]
    finally:
        main_vm.close()


def test_07_published_version_only_activation_pending_rollback_and_ocr_sha_mismatch(tmp_path: Path):
    """Yayımlanmamış/activation_pending sürümden değer gösterilmez; eski yayımlanmış v1 korunur; toparlanınca v2 açılır; disk SHA uyuşmazlığında OCR atlanır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_pubver.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # 1. İlk yayın bekleyen belge: vector_status='activation_pending', searchable_version_id=NULL
        doc_pending_init, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="yayin_bekleyen_ilk.pdf",
            pages=[(1, "Ad Soyad: Selin Aksoy\nT.C. Kimlik No: 12345678902")],
            sha_tag="pend_init",
        )
        catalog._conn.execute(
            "UPDATE documents SET vector_status = 'activation_pending', searchable_version_id = NULL WHERE id = ?",
            (doc_pending_init,),
        )
        catalog._conn.commit()
        assert catalog.get_searchable_document_version(doc_pending_init) is None

        # 2. v1 yayımlanmış, v2 etkinleştirme bekliyor: arama v1'e düşmeli!
        doc_v1_v2, ver_1 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="surum_gecis_tamer.pdf",
            pages=[(1, "Ad Soyad: Tamer Koç\nT.C. Kimlik No: 21111111110")],
            sha_tag="pub_v1",
        )
        catalog._conn.execute(
            "UPDATE documents SET vector_status = 'verified', searchable_version_id = ? WHERE id = ?",
            (ver_1, doc_v1_v2),
        )
        catalog._conn.commit()

        _seed_text_doc(
            catalog,
            archive_dir,
            file_name="surum_gecis_tamer.pdf",
            pages=[(1, "Ad Soyad: Tamer Koç\nT.C. Kimlik No: 22222222220")],
            sha_tag="pub_v2",
        )
        ver_2 = int(catalog.get_active_document_version(doc_v1_v2)["id"])
        assert ver_2 > ver_1
        # v2 aktivasyon bekliyor, searchable_version_id hâlâ v1'de kalıyor
        catalog._conn.execute(
            "UPDATE documents SET vector_status = 'activation_pending', searchable_version_id = ? WHERE id = ?",
            (ver_1, doc_v1_v2),
        )
        catalog._conn.commit()
        assert int(catalog.get_searchable_document_version(doc_v1_v2)["id"]) == ver_1

        # 3. DB metin katmanı boş ama diskteki dosya yayımlanmış SHA-256 ile uyuşmuyor -> OCR çalıştırılmamalı!
        doc_sha_bad, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="ocr_sha_uyumsuz.pdf",
            pages=[(1, "DISK_ICERIGI_DEGISTI")],
            sha_tag="sha_bad",
            sha256_override="f" * 64,
            seed_empty_db_chunks=True,
        )
        ocr_invocations: list[str] = []

        class _SpyOcrExtractor:
            def extract(self, path_obj: Path) -> Any:
                ocr_invocations.append(path_obj.name)
                return SimpleNamespace(
                    chunks=[SimpleNamespace(text="Ad Soyad: Umut Aras\nT.C. Kimlik No: 33333333330", page_number=1)]
                )

        main_vm.query_vm.assistant_service.person_field_table_service.extractor = _SpyOcrExtractor()

        q_pending = (
            "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo çıkar:\n"
            f"Selin Aksoy (doc_id={doc_pending_init})\n"
            f"Tamer Koç (doc_id={doc_v1_v2})\n"
            f"Umut Aras (doc_id={doc_sha_bad})"
        )
        r_1 = client.post("/api/assistant/stream", json={"question": q_pending, "allow_archive_search": True})
        assert r_1.status_code == 200
        p_1 = _extract_done_payload(r_1.text)
        tbl_1 = _parse_markdown_table_rows(p_1["answer_text"])

        # İlk yayını bekleyen belge ASLA doğrulanmaz
        assert tbl_1[0]["Kişi"] == "Selin Aksoy"
        assert tbl_1[0]["T.C. Kimlik No"] == "—"
        assert tbl_1[0]["Durum"] == STATUS_UNREADABLE
        assert "12345678902" not in p_1["answer_text"]
        assert "yayımlanmış" in tbl_1[0]["Okunan Kapsam"].lower()

        # Eski yayımlanmış v1 mevcutken v2'ye geçilmez -> v1 değeri ve v1 linki döner
        assert tbl_1[1]["Kişi"] == "Tamer Koç"
        assert tbl_1[1]["T.C. Kimlik No"] == "21111111110"
        assert tbl_1[1]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_v1_v2}&ver={ver_1}" in tbl_1[1]["Kaynak"]
        assert "22222222220" not in p_1["answer_text"]

        # SHA-256 uyuşmazlığında OCR çağrılmaz ve belge okunamadı kalır
        assert "ocr_sha_uyumsuz.pdf" not in ocr_invocations
        assert tbl_1[2]["Kişi"] == "Umut Aras"
        assert tbl_1[2]["T.C. Kimlik No"] == "—"
        assert tbl_1[2]["Durum"] == STATUS_UNREADABLE

        # Atanmış doc_id VERİLMEDEN (ikincil arşiv araması) da activation_pending belgesi görünmemeli!
        r_sec = client.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "Tablo olarak T.C. kimlik numaralarını bul:\n"
                    "Selin Aksoy\n"
                    f"Tamer Koç (doc_id={doc_v1_v2})"
                ),
                "allow_archive_search": True,
            },
        )
        assert r_sec.status_code == 200
        p_sec = _extract_done_payload(r_sec.text)
        assert "12345678902" not in p_sec["answer_text"]

        # Toparlanma: v2 ve ilk bekleyen belge etkinleştirilip yayımlandıktan sonraki yeni sorguda v2 görünür!
        v_init_row = catalog.get_active_document_version(doc_pending_init)
        catalog._conn.execute(
            "UPDATE documents SET vector_status = 'verified', searchable_version_id = ? WHERE id = ?",
            (int(v_init_row["id"]), doc_pending_init),
        )
        catalog._conn.execute(
            "UPDATE documents SET vector_status = 'verified', searchable_version_id = ? WHERE id = ?",
            (ver_2, doc_v1_v2),
        )
        catalog._conn.commit()

        r_2 = client.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "Şimdi tekrar kontrol edip T.C. kimlik numaralarını tablo çıkar:\n"
                    f"Selin Aksoy (doc_id={doc_pending_init})\n"
                    f"Tamer Koç (doc_id={doc_v1_v2})"
                ),
                "allow_archive_search": True,
            },
        )
        assert r_2.status_code == 200
        p_2 = _extract_done_payload(r_2.text)
        tbl_2 = _parse_markdown_table_rows(p_2["answer_text"])
        assert tbl_2[0]["T.C. Kimlik No"] == "12345678902"
        assert tbl_2[0]["Durum"] == STATUS_VERIFIED
        assert tbl_2[1]["T.C. Kimlik No"] == "22222222220"
        assert tbl_2[1]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_v1_v2}&ver={ver_2}" in tbl_2[1]["Kaynak"]
    finally:
        main_vm.close()


def test_08_original_msg218_layout_exact_12_rows_and_sgk_bildirge_plus_columnar_form(tmp_path: Path):
    """Özgün 218 mesaj düzeninde tam 12 satır (15 değil!), 3 çok satırlı tarih + SGK ve sütunlu gerçekçi form düzeni doğrulanır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_msg218_forms.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # Sentetik Doc A: SGK İşe Giriş Bildirgesi (docs 18-19 ile birebir yapı: kırılmış etiket + dikey 11 tek rakam + [Bölüm: ...] Adı/Soyad)
        doc_sgk_1, ver_sgk_1 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="sgk_ise_giris_form_1.pdf",
            pages=[(
                1,
                "SOSYAL GÜVENLİK KURUMU\n"
                "SİGORTALI İŞE GİRİŞ BİLDİRGESİ\n"
                "REFERANS KODU: 998877665544\n"
                "SOSYAL GÜVENLİK SİCİL NUMARASI (T.C.Kimlik\n"
                "Numarası)\n"
                "3\n1\n2\n3\n4\n5\n6\n7\n8\n9\n0\n"
                "Adı\n"
                "[Bölüm: Belge Girişi > CEMİL]\n"
                "1\n"
                "Soyad\n"
                "[Bölüm: Belge Girişi > AYDIN]\n"
                "2\n"
                "İlk Soyadı\n"
                "Baba Adı\n"
                "[Bölüm: Belge Girişi > ALİ]\n"
                "Ana Adı\n"
                "[Bölüm: Belge Girişi > FATMA]",
            )],
            sha_tag="m218_sgk1",
        )

        # Sentetik Doc B: İkinci SGK İşe Giriş Bildirgesi (ayrı kişi + alakasız sayfa rakamları birleştirilmez)
        doc_sgk_2, ver_sgk_2 = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="sgk_ise_giris_form_2.pdf",
            pages=[(
                1,
                "SİGORTALI İŞE GİRİŞ BİLDİRGESİ\n"
                "REFERANS KODU: 887766554433\n"
                "SOSYAL GÜVENLİK SİCİL NUMARASI (T.C.Kimlik\n"
                "Numarası)\n"
                "4\n1\n2\n3\n4\n5\n6\n7\n8\n9\n2\n"
                "Adı\n"
                "[Bölüm: Belge Girişi > ORHAN]\n"
                "1\n"
                "Soyad\n"
                "[Bölüm: Belge Girişi > GÜNEŞ]\n"
                "Baba Adı\n"
                "[Bölüm: Belge Girişi > HASAN]",
            )],
            sha_tag="m218_sgk2",
        )

        # Sentetik Doc C: Düz metin sütunlu liste (doc 21 ile birebir yapı)
        doc_col, ver_col = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="sutunlu_katilim_listesi.pdf",
            pages=[(
                1,
                "YÜKSEKTE ÇALIŞMA EĞİTİMİ KATILIM LİSTESİ\n"
                "TC Kimlik No. Adı Soyadı İşi İmza\n"
                "1. 51234567894 HÜSEYİN KARTAL FORMEN\n"
                "2. 61234567896 KEREM DOĞRU TEKNİKER\n"
                "3. 71234567898 MUSA ŞAHİN OPERATÖR",
            )],
            sha_tag="m218_col",
        )

        # Sentetik Doc D: Bildirgede kişinin adı YOK ve başka sayfa rakamları var -> rastgele birleştirme yapmaz, bulunamadı döner
        doc_no_match, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="eksik_bildirge_ornek.pdf",
            pages=[(
                1,
                "Eğitim Yoklama Tutanağı\n"
                "Katılımcı: Veli Kaya\n"
                "Sıra: 12\nTelefon: 0555 111 22 33\n"
                "Belge Kodu: 1 2 3 4 5 6 7 8 9 0 1",
            )],
            sha_tag="m218_nomatch",
        )

        # Kişi 1..12: Özgün 218 mesajının bire bir düzeni (numarasız ham isim + doc_id satırları, boş satırlar,
        # 'Eğitim Tarihi:', 'SGK Sicil Numarası:', 'İşe Giriş Bildirgesi Tarihleri:' alt satırları)
        other_people = [
            ("Burak Taş", "4000000001", "81111111110"),
            ("Deniz Kurt", "4000000002", "82222222220"),
            ("Emre Yavuz", "4000000003", "83333333330"),
            ("Fatih Acar", "4000000004", "84444444440"),
            ("Gökhan Şen", "4000000005", "85555555550"),
            ("İlker Tunç", "4000000006", "86666666660"),
            ("Nihat Polat", "4000000007", "87777777770"),
            ("Serkan Erol", "4000000008", "88888888880"),
        ]
        other_docs: list[int] = []
        for idx, (pname, _, ptc) in enumerate(other_people, start=1):
            did, _ = _seed_text_doc(
                catalog,
                archive_dir,
                file_name=f"ozluk_sentetik_{idx}.pdf",
                pages=[(1, f"Personel Özlük Kaydı\nAd Soyad: {pname}\nT.C. Kimlik No: {ptc}")],
                sha_tag=f"m218_o_{idx}",
            )
            other_docs.append(did)

        # Özgün 218 mesaj düzeni (sentetik kişisizleştirilmiş kopya — tam 12 kişi + 3 çok satırlı SGK/tarih bloğu)
        msg_218_verbatim_layout = (
            "ben senin üretmeni istemedim arşivdeki belgelerden aşağıdaki isimlerin t.c. kimlik numaralarını tablo halinde çıkar:\n\n"
            f"Cemil Aydın (doc_id={doc_sgk_1})\n"
            "Eğitim Tarihi: 06.12.2021\n"
            "SGK Sicil Numarası: 4000000011\n"
            "İşe Giriş Bildirgesi Tarihleri: 09.11.2026\n\n"
            f"Orhan Güneş (doc_id={doc_sgk_2})\n"
            "Eğitim Tarihi: 20.11.2021\n"
            "SGK Sicil Numarası: 4000000022\n"
            "İşe Giriş Bildirgesi Tarihleri: 09.11.2026\n\n"
            f"Hüseyin Kartal (doc_id={doc_col})\n"
            "Eğitim Tarihi: 06.12.2021\n\n"
            f"Kerem Doğru (doc_id={doc_col})\n"
            "Eğitim Tarihi: 20.11.2021\n"
            "SGK Sicil Numarası: 4000000033\n"
            "İşe Giriş Bildirgesi Tarihleri: 09.11.2026\n\n"
            f"Veli Kaya (doc_id={doc_no_match})\n"
            "Eğitim Tarihi: 06.12.2021\n\n"
            f"Burak Taş (doc_id={other_docs[0]})\n"
            "Eğitim Tarihi: 06.12.2021\n"
            f"Deniz Kurt (doc_id={other_docs[1]})\n"
            "Eğitim Tarihi: 20.11.2021\n"
            f"Emre Yavuz (doc_id={other_docs[2]})\n"
            f"Fatih Acar (doc_id={other_docs[3]})\n"
            f"Gökhan Şen (doc_id={other_docs[4]})\n"
            f"İlker Tunç (doc_id={other_docs[5]})\n"
            f"Nihat Polat (doc_id={other_docs[6]})\n"
            f"Serkan Erol (doc_id={other_docs[7]})"
        )
        # 12 kişi satırı: Cemil, Orhan, Hüseyin, Kerem, Veli + 7 kişi -> tam 12 kişi olsun diye Serkan'ı çıkarıp kontrol edelim:
        msg_12_lines = msg_218_verbatim_layout.rsplit("\n", 1)[0]
        parsed = parse_explicit_person_field_request(msg_12_lines)
        assert parsed is not None
        parsed_names = [r["person_name"] for r in parsed["rows"]]
        assert len(parsed["rows"]) == 12, f"12 satır bekleniyordu, çıkan ({len(parsed['rows'])}): {parsed_names}"
        expected_12 = [
            "Cemil Aydın", "Orhan Güneş", "Hüseyin Kartal", "Kerem Doğru",
            "Veli Kaya", "Burak Taş", "Deniz Kurt", "Emre Yavuz",
            "Fatih Acar", "Gökhan Şen", "İlker Tunç", "Nihat Polat",
        ]
        assert parsed_names == expected_12
        # Üç 'İşe Giriş Bildirgesi Tarihleri: 09.11.2026' alt satırı kendi kişilerine bağlanmış olmalı
        for idx_check, expected_dt in ((0, "06.12.2021, 09.11.2026"), (1, "20.11.2021, 09.11.2026"), (3, "20.11.2021, 09.11.2026")):
            assert parsed["rows"][idx_check]["date_hint"] == expected_dt
            assert "09.11.2026" in parsed["rows"][idx_check]["date_hints"]
            assert parsed["rows"][idx_check]["sgk_hint"] is not None

        # Normal sohbet akışından (/api/assistant/stream) uçtan uca doğrula
        r_stream = client.post(
            "/api/assistant/stream",
            json={"question": msg_12_lines, "allow_archive_search": True},
        )
        assert r_stream.status_code == 200
        p = _extract_done_payload(r_stream.text)
        assert p["provider_used"] == "person_field_table_workflow"
        rp = p["coverage"]["row_progress"]
        assert rp["total_rows"] == 12
        assert rp["checked_count"] == 12
        assert rp["verified_count"] == 11
        assert rp["not_found_count"] == 1

        tbl = _parse_markdown_table_rows(p["answer_text"])
        assert len(tbl) == 12
        assert [r["Kişi"] for r in tbl] == expected_12

        # SGK Bildirgesi (dikey 11 rakam + [Bölüm: Belge Girişi > ...] Adı/Soyad) doğrulamaları
        assert tbl[0]["T.C. Kimlik No"] == "31234567890"
        assert tbl[0]["Durum"] == STATUS_VERIFIED
        assert tbl[0]["Belge Türü"] == "SGK İşe Giriş Bildirgesi"
        assert f"#source:doc={doc_sgk_1}&ver={ver_sgk_1}" in tbl[0]["Kaynak"]

        assert tbl[1]["T.C. Kimlik No"] == "41234567892"
        assert tbl[1]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_sgk_2}&ver={ver_sgk_2}" in tbl[1]["Kaynak"]

        # Düz metin sütunlu liste doğrulamaları
        assert tbl[2]["T.C. Kimlik No"] == "51234567894"
        assert tbl[2]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_col}&ver={ver_col}" in tbl[2]["Kaynak"]

        assert tbl[3]["T.C. Kimlik No"] == "61234567896"
        assert tbl[3]["Durum"] == STATUS_VERIFIED

        # Yetkisiz 'Belge Kodu: 1 2 3 ...' rastgele birleştirilmedi -> bulunamadı + okunan kapsam gösterildi
        assert tbl[4]["Kişi"] == "Veli Kaya"
        assert tbl[4]["T.C. Kimlik No"] == "—"
        assert tbl[4]["Durum"] == STATUS_NOT_FOUND
        assert f"doc={doc_no_match}" in tbl[4]["Okunan Kapsam"]
    finally:
        main_vm.close()


def test_09_browser_ui_click_source_link_opens_correct_version(tmp_path: Path):
    """Gerçek tarayıcıda (CDP) tablo hücresindeki #source:doc=...&ver=... linkine tıklandığında doğru sürüm açılır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_browser_ui.db")
    del client
    archive_dir = (tmp_path / "archive").resolve()

    # doc_multi için v1 ve v2 üret (doc_id != ver_2!)
    doc_multi, ver_1 = _seed_text_doc(
        catalog,
        archive_dir,
        file_name="ui_surum_kontrol_kemal.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Kemal Doğan\nT.C. Kimlik No: 71111111110\nSürüm Notu: İLK SÜRÜM")],
        sha_tag="ui_v1",
    )
    _, ver_2 = _seed_text_doc(
        catalog,
        archive_dir,
        file_name="ui_surum_kontrol_kemal.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Kemal Doğan\nT.C. Kimlik No: 72222222220\nSürüm Notu: GÜNCEL İKİNCİ SÜRÜM")],
        sha_tag="ui_v2",
    )
    assert ver_2 > ver_1
    assert doc_multi != ver_2

    doc_other, ver_other = _seed_text_doc(
        catalog,
        archive_dir,
        file_name="ui_diger_burak.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Burak Yalçın\nT.C. Kimlik No: 22222222220")],
        sha_tag="ui_other",
    )

    app = create_app(main_vm)
    port = _find_free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()
    try:
        # Sunucunun dinlemeye başlamasını bekle
        deadline = time.time() + 10.0
        while time.time() < deadline and not server.started:
            time.sleep(0.05)
        assert server.started, "Yerel uvicorn sunucusu başlamadı."

        prompt = (
            "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n"
            f"Kemal Doğan (doc_id={doc_multi})\n"
            f"Burak Yalçın (doc_id={doc_other})"
        )

        with _CDPBrowser() as browser:
            browser.navigate(f"http://127.0.0.1:{port}/")
            assert browser.wait_for("Boolean(document.querySelector('#query'))", timeout=10.0)

            browser.eval_js(
                f"""(() => {{
                    const q = document.querySelector('#query');
                    q.value = {json.dumps(prompt, ensure_ascii=False)};
                    q.dispatchEvent(new Event('input', {{bubbles: true}}));
                    document.querySelector('#query-form button[type="submit"]').click();
                }})()"""
            )

            assert browser.wait_for(
                "!document.querySelector('#answer .draft-badge') && Boolean(document.querySelector('#answer .inline-source-link') && (document.querySelector('#answer')?.textContent || '').includes('72222222220'))",
                timeout=15.0,
            ), "Tablo ve satır içi kaynak linki tarayıcıda oluşmadı."

            answer_text_dom = browser.eval_js("document.querySelector('#answer')?.textContent || ''")
            assert "Kişi kapsamı: 2/2 kontrol edildi" in answer_text_dom
            assert "72222222220" in answer_text_dom

            links_meta = browser.eval_js(
                "Array.from(document.querySelectorAll('#answer .inline-source-link')).map(el => el.textContent)"
            )
            assert any(f"(v{ver_2})" in txt for txt in links_meta), f"v2 linki bulunamadı: {links_meta}"
            assert any(f"(v{ver_other})" in txt for txt in links_meta), f"other linki bulunamadı: {links_meta}"

            # v2 kaynak bağlantısına tıkla ve modal içeriğinin tam olarak v2 olduğunu doğrula!
            clicked = browser.eval_js(
                f"""(() => {{
                    const link = Array.from(document.querySelectorAll('#answer .inline-source-link'))
                        .find(el => (el.textContent || '').includes('(v{ver_2})'));
                    if (!link) return false;
                    link.click();
                    return true;
                }})()"""
            )
            assert clicked is True

            assert browser.wait_for(
                "Boolean(document.querySelector('#source-dialog')?.open && (document.querySelector('#source-text')?.textContent || '').includes('72222222220'))",
                timeout=10.0,
            ), "Kaynak penceresi v2 içeriği ile açılmadı."

            dlg_state = browser.eval_js(
                """(() => ({
                    open: Boolean(document.querySelector('#source-dialog')?.open),
                    selectedVer: document.querySelector('#source-version')?.value || '',
                    info: document.querySelector('#source-info')?.textContent || '',
                    body: document.querySelector('#source-text')?.textContent || ''
                }))()"""
            )
            assert dlg_state["open"] is True
            assert dlg_state["selectedVer"] == str(ver_2)
            assert "Sürüm 2" in dlg_state["info"]
            assert "72222222220" in dlg_state["body"]
            assert "71111111110" not in dlg_state["body"]
            assert not browser.exceptions, f"JS hataları oluştu: {browser.exceptions}"
    finally:
        server.should_exit = True
        srv_thread.join(timeout=5)
        main_vm.close()


def _seed_real_xlsx_doc(
    main_vm: MainViewModel,
    catalog: CatalogModel,
    root_dir: Path,
    *,
    file_name: str,
    sheet_name: str,
    headers: list[str],
    data_rows: list[list[str]],
) -> tuple[int, int]:
    """Gerçek .xlsx dosyası oluşturup DocumentStructureService ile hem hücre hem metin katmanı çıkararak kataloglar."""
    fp = (root_dir / file_name).resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(headers)
    for r in data_rows:
        ws.append(r)
    wb.save(str(fp))
    wb.close()

    ext = main_vm.engine.structure_service.extract_structured(fp)
    assert ext.health_status == FileHealthStatus.HEALTHY
    real_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=".xlsx",
        category=FileCategory.EXCEL,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 4, 3, 12, 0, 0).isoformat(),
        sha256=real_sha,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail=ext.status_detail,
        page_or_sheet_count=ext.page_or_sheet_count,
    )
    doc_id = catalog.upsert_document(rec, ext.chunks, ext.cells, sections=ext.sections)
    ver = catalog.get_searchable_document_version(doc_id) or catalog.get_active_document_version(doc_id)
    version_id = int(ver["id"]) if ver else 0
    return doc_id, version_id


def test_10_excel_and_text_table_role_ownership_supervisor_isolated_via_chat(tmp_path: Path):
    """Codex yeniden üretim deneyi: Excel ve metne dönüştürülmüş tablolarda personelin TCKN'si amire doğrulanmış atanmaz."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_role_neg.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # 1a. Gerçek .xlsx (hem cells hem DocumentStructureService metin katmanı: 'Personel (A2): ... | Amir (C2): ...')
        doc_xlsx_real, ver_xlsx_real = _seed_real_xlsx_doc(
            main_vm,
            catalog,
            archive_dir,
            file_name="personel_ve_amir.xlsx",
            sheet_name="Ekip",
            headers=["Personel", "T.C. Kimlik No", "Amir"],
            data_rows=[["Deniz Aslan", "11111111110", "Can Demir"]],
        )

        # 1b. Farklı sütun sırasıyla hücre tabanlı Excel ('Amir | T.C. Kimlik No | Personel')
        doc_xlsx_reord, ver_xlsx_reord = _seed_excel_doc(
            catalog,
            archive_dir,
            file_name="amir_once_tablo.xlsx",
            sheet_name="Liste",
            rows=[[("Amir", "Can Demir"), ("T.C. Kimlik No", "11111111110"), ("Personel", "Deniz Aslan")]],
            sha_tag="reord_xlsx",
        )

        # 2a. Markdown tablosuna dönüştürülmüş biçim
        doc_md, ver_md = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="tablo_markdown.txt",
            pages=[(
                1,
                "| Personel | T.C. Kimlik No | Amir |\n"
                "|---|---|---|\n"
                "| Deniz Aslan | 11111111110 | Can Demir |",
            )],
            sha_tag="tbl_md",
            category=FileCategory.TEXT,
        )

        # 2b. Ayraç satırsız '|'-sütunlu ve ters sıralı tablo
        doc_piped_nosep, ver_piped_nosep = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="tablo_boru_ayracsiz.txt",
            pages=[(
                1,
                "| Amir | T.C. Kimlik No | Personel |\n"
                "| Can Demir | 11111111110 | Deniz Aslan |",
            )],
            sha_tag="tbl_nosep",
            category=FileCategory.TEXT,
        )

        # 2c. Çoklu boşluk / sekme ayraçlı düz metin tablosu (pdftotext / CSV dönüşümü)
        doc_tsv, ver_tsv = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="tablo_sekme_bosluk.txt",
            pages=[(
                1,
                "Personel\tT.C. Kimlik No\tAmir\n"
                "Deniz Aslan\t11111111110\tCan Demir",
            )],
            sha_tag="tbl_tsv",
            category=FileCategory.TEXT,
        )

        # 2d. Tek boşlukla hizalanmış düz sütunlu metin tablosu
        doc_inline, ver_inline = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="tablo_duz_sutun.txt",
            pages=[(
                1,
                "Personel T.C. Kimlik No Amir\n"
                "Deniz Aslan 11111111110 Can Demir",
            )],
            sha_tag="tbl_inline",
            category=FileCategory.TEXT,
        )

        for label, did, vid in (
            ("real_xlsx", doc_xlsx_real, ver_xlsx_real),
            ("reordered_xlsx", doc_xlsx_reord, ver_xlsx_reord),
            ("markdown_table", doc_md, ver_md),
            ("piped_nosep_table", doc_piped_nosep, ver_piped_nosep),
            ("tsv_table", doc_tsv, ver_tsv),
            ("inline_columnar", doc_inline, ver_inline),
        ):
            prompt = (
                f"[{label}] Aşağıdaki kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n"
                f"1. Deniz Aslan (doc_id={did})\n"
                f"2. Can Demir (doc_id={did})"
            )
            resp = client.post(
                "/api/assistant/stream",
                json={"question": prompt, "allow_archive_search": True},
            )
            assert resp.status_code == 200, label
            payload = _extract_done_payload(resp.text)
            tbl = _parse_markdown_table_rows(payload["answer_text"])
            assert [r["Kişi"] for r in tbl] == ["Deniz Aslan", "Can Demir"], label

            # Personel doğrulanmalı
            assert tbl[0]["T.C. Kimlik No"] == "11111111110", label
            assert tbl[0]["Durum"] == STATUS_VERIFIED, label
            assert f"#source:doc={did}&ver={vid}" in tbl[0]["Kaynak"], label

            # Amir personelin numarasını ASLA devralmamalı!
            assert tbl[1]["T.C. Kimlik No"] == "—", label
            assert tbl[1]["Durum"] == STATUS_NOT_FOUND, label

            db_state = client.get(f"/api/person-table/{payload['task_id']}").json()
            assert db_state["rows"][0]["status"] == STATUS_VERIFIED, label
            assert db_state["rows"][0]["field_value"] == "11111111110", label
            assert db_state["rows"][1]["status"] == STATUS_NOT_FOUND, label
            assert db_state["rows"][1]["field_value"] is None, label
    finally:
        main_vm.close()


def test_11_positive_explicit_supervisor_tc_column_in_excel_and_text_via_chat(tmp_path: Path):
    """Ayrı 'Amir T.C. Kimlik No' sütunu varsa personel ve amir kendi sütunlarından ayrı ayrı doğrulanır (sütun sırasından bağımsız)."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_role_pos.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # 1. Gerçek .xlsx — ters sıralı ayrı Amir T.C. Kimlik No sütunu
        doc_xlsx, ver_xlsx = _seed_real_xlsx_doc(
            main_vm,
            catalog,
            archive_dir,
            file_name="personel_ve_amir_tc_ayri.xlsx",
            sheet_name="Kadrolar",
            headers=["Amir T.C. Kimlik No", "Amir", "Personel", "T.C. Kimlik No"],
            data_rows=[["22222222220", "Can Demir", "Deniz Aslan", "11111111110"]],
        )

        # 2. Metne dönüştürülmüş Markdown tablo
        doc_md, ver_md = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="ayri_amir_tc_markdown.txt",
            pages=[(
                1,
                "| Personel | T.C. Kimlik No | Amir | Amir T.C. Kimlik No |\n"
                "|---|---|---|---|\n"
                "| Deniz Aslan | 11111111110 | Can Demir | 22222222220 |",
            )],
            sha_tag="pos_md",
            category=FileCategory.TEXT,
        )

        # 3. Düz metin tek boşluklu sütunlu liste (iki ayrı kimlik sütunu)
        doc_inline, ver_inline = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="ayri_amir_tc_duz.txt",
            pages=[(
                1,
                "Personel T.C. Kimlik No Amir Amir T.C. Kimlik No\n"
                "Deniz Aslan 11111111110 Can Demir 22222222220",
            )],
            sha_tag="pos_inline",
            category=FileCategory.TEXT,
        )

        # 4. Bölünmüş Adı + Soyadı + Amir Excel tablosu (Adı + Soyadı yalnız subject ile birleşir; Amire atanmaz)
        doc_split_xlsx, ver_split_xlsx = _seed_real_xlsx_doc(
            main_vm,
            catalog,
            archive_dir,
            file_name="bolunmus_ad_soyad_amir.xlsx",
            sheet_name="Sayfa1",
            headers=["Adı", "Soyadı", "T.C. Kimlik No", "Amir"],
            data_rows=[["Elif", "Yılmaz", "33333333330", "Selim Kurt"]],
        )

        for label, did, vid in (
            ("xlsx_separate_tc", doc_xlsx, ver_xlsx),
            ("md_separate_tc", doc_md, ver_md),
            ("inline_separate_tc", doc_inline, ver_inline),
        ):
            prompt = (
                f"[{label}] Aşağıdaki kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n"
                f"1. Deniz Aslan (doc_id={did})\n"
                f"2. Can Demir (doc_id={did})"
            )
            resp = client.post("/api/assistant/stream", json={"question": prompt, "allow_archive_search": True})
            assert resp.status_code == 200, label
            payload = _extract_done_payload(resp.text)
            tbl = _parse_markdown_table_rows(payload["answer_text"])
            assert tbl[0]["Kişi"] == "Deniz Aslan" and tbl[0]["T.C. Kimlik No"] == "11111111110" and tbl[0]["Durum"] == STATUS_VERIFIED, label
            assert tbl[1]["Kişi"] == "Can Demir" and tbl[1]["T.C. Kimlik No"] == "22222222220" and tbl[1]["Durum"] == STATUS_VERIFIED, label
            assert f"#source:doc={did}&ver={vid}" in tbl[0]["Kaynak"], label
            assert f"#source:doc={did}&ver={vid}" in tbl[1]["Kaynak"], label

        # Bölünmüş Adı + Soyadı durumunda yalnız Elif Yılmaz doğrulanır, Selim Kurt doğrulanmaz
        resp_sp = client.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "T.C. kimlik numaralarını tablo çıkar:\n"
                    f"1. Elif Yılmaz (doc_id={doc_split_xlsx})\n"
                    f"2. Selim Kurt (doc_id={doc_split_xlsx})"
                ),
                "allow_archive_search": True,
            },
        )
        assert resp_sp.status_code == 200
        tbl_sp = _parse_markdown_table_rows(_extract_done_payload(resp_sp.text)["answer_text"])
        assert tbl_sp[0]["T.C. Kimlik No"] == "33333333330"
        assert tbl_sp[0]["Durum"] == STATUS_VERIFIED
        assert f"#source:doc={doc_split_xlsx}&ver={ver_split_xlsx}" in tbl_sp[0]["Kaynak"]
        assert tbl_sp[1]["T.C. Kimlik No"] == "—"
        assert tbl_sp[1]["Durum"] == STATUS_NOT_FOUND
    finally:
        main_vm.close()


def test_12_guardian_witness_signatory_note_exclusion_and_ambiguous_ownership_rejected(tmp_path: Path):
    """Veli, tanık, imzacı ve açıklama alanlarındaki isimler TCKN almaz; çoklu sahip veya belirsiz başlık varsa doğrulanmış sayılmaz."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_roles_ambig.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # 1. Veli / Tanık / İmzacı / Açıklama alanlarının tamamının Excel'de dışlanması
        doc_roles_xlsx, _ = _seed_real_xlsx_doc(
            main_vm,
            catalog,
            archive_dir,
            file_name="roller_ve_aciklama.xlsx",
            sheet_name="Kayitlar",
            headers=["Personel", "T.C. Kimlik No", "Veli", "Tanık", "İmzacı", "Açıklama"],
            data_rows=[["Deniz Aslan", "11111111110", "Ali Kaya", "Burak Şen", "Cem Yavuz", "Murat Acar teslim aldı"]],
        )

        # 2. Aynı senaryo metne dönüştürülmüş çoklu boşluk / Markdown tablo + 'İşi İmza' sonundaki imza sahibi
        doc_roles_md, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="roller_ve_aciklama_md.txt",
            pages=[(
                1,
                "| Personel | T.C. Kimlik No | Veli | Tanık | İmzacı | Açıklama |\n"
                "|---|---|---|---|---|---|\n"
                "| Deniz Aslan | 11111111110 | Ali Kaya | Burak Şen | Cem Yavuz | Murat Acar notu |\n\n"
                "TC Kimlik No. Adı Soyadı İşi İmza\n"
                "1. 51234567894 HÜSEYİN KARTAL FORMEN CAN DEMİR",
            )],
            sha_tag="roles_md",
            category=FileCategory.TEXT,
        )

        for label, did in (("xlsx_roles", doc_roles_xlsx), ("md_roles", doc_roles_md)):
            resp = client.post(
                "/api/assistant/stream",
                json={
                    "question": (
                        f"[{label}] T.C. kimlik numaralarını tablo çıkar:\n"
                        f"1. Deniz Aslan (doc_id={did})\n"
                        f"2. Ali Kaya (doc_id={did})\n"
                        f"3. Burak Şen (doc_id={did})\n"
                        f"4. Cem Yavuz (doc_id={did})\n"
                        f"5. Murat Acar (doc_id={did})"
                    ),
                    "allow_archive_search": True,
                },
            )
            assert resp.status_code == 200, label
            tbl = _parse_markdown_table_rows(_extract_done_payload(resp.text)["answer_text"])
            assert tbl[0]["T.C. Kimlik No"] == "11111111110" and tbl[0]["Durum"] == STATUS_VERIFIED, label
            for row_idx in (1, 2, 3, 4):
                assert tbl[row_idx]["T.C. Kimlik No"] == "—", (label, tbl[row_idx])
                assert tbl[row_idx]["Durum"] == STATUS_NOT_FOUND, (label, tbl[row_idx])

        # 'TC Kimlik No. Adı Soyadı İşi İmza' içinde yalnız baştaki Adı Soyadı doğrulanır, İmza alanındaki CAN DEMİR doğrulanmaz
        resp_sig = client.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "T.C. kimlik numaralarını tablo çıkar:\n"
                    f"1. Hüseyin Kartal (doc_id={doc_roles_md})\n"
                    f"2. Can Demir (doc_id={doc_roles_md})"
                ),
                "allow_archive_search": True,
            },
        )
        assert resp_sig.status_code == 200
        tbl_sig = _parse_markdown_table_rows(_extract_done_payload(resp_sig.text)["answer_text"])
        assert tbl_sig[0]["T.C. Kimlik No"] == "51234567894" and tbl_sig[0]["Durum"] == STATUS_VERIFIED
        assert tbl_sig[1]["T.C. Kimlik No"] == "—" and tbl_sig[1]["Durum"] == STATUS_NOT_FOUND

        # 3. Belirsiz sahiplik senaryoları (Excel ve metin): ayrı katalogda doğrulanmış yedek belge olmadan hiçbiri doğrulanmamalı!
        ambig_dir = (tmp_path / "ambig_iso").resolve()
        ambig_dir.mkdir(parents=True, exist_ok=True)
        client_a, main_vm_a, catalog_a = _build_temp_app(ambig_dir, db_name="pft_roles_ambig_only.db")
        try:
            arch_a = (ambig_dir / "archive").resolve()
            ambig_cases = [
                (
                    "xlsx_two_subjects",
                    _seed_real_xlsx_doc(
                        main_vm_a,
                        catalog_a,
                        arch_a,
                        file_name="belirsiz_iki_personel.xlsx",
                        sheet_name="Sayfa1",
                        headers=["Personel", "Yedek Personel", "T.C. Kimlik No"],
                        data_rows=[["Deniz Aslan", "Can Demir", "11111111110"]],
                    )[0],
                ),
                (
                    "xlsx_no_subject_generic_tc",
                    _seed_real_xlsx_doc(
                        main_vm_a,
                        catalog_a,
                        arch_a,
                        file_name="belirsiz_amir_veli_genel_tc.xlsx",
                        sheet_name="Sayfa1",
                        headers=["Amir", "Veli", "T.C. Kimlik No"],
                        data_rows=[["Can Demir", "Deniz Aslan", "11111111110"]],
                    )[0],
                ),
                (
                    "xlsx_ambig_tc_header",
                    _seed_real_xlsx_doc(
                        main_vm_a,
                        catalog_a,
                        arch_a,
                        file_name="belirsiz_tc_baslik.xlsx",
                        sheet_name="Sayfa1",
                        headers=["Personel", "Amir", "Personel / Amir T.C. Kimlik No"],
                        data_rows=[["Deniz Aslan", "Can Demir", "11111111110"]],
                    )[0],
                ),
                (
                    "md_two_generic_people",
                    _seed_text_doc(
                        catalog_a,
                        arch_a,
                        file_name="belirsiz_kisi1_kisi2.txt",
                        pages=[(
                            1,
                            "| Kişi 1 | Kişi 2 | T.C. Kimlik No |\n"
                            "|---|---|---|\n"
                            "| Deniz Aslan | Can Demir | 11111111110 |",
                        )],
                        sha_tag="ambig_md",
                        category=FileCategory.TEXT,
                    )[0],
                ),
                (
                    "inline_undelimited_same_side",
                    _seed_text_doc(
                        catalog_a,
                        arch_a,
                        file_name="belirsiz_ayracsiz_ayni_taraf.txt",
                        pages=[(
                            1,
                            "Personel Amir T.C. Kimlik No\n"
                            "Deniz Aslan Can Demir 11111111110",
                        )],
                        sha_tag="ambig_inline",
                        category=FileCategory.TEXT,
                    )[0],
                ),
            ]

            for label, did in ambig_cases:
                resp_a = client_a.post(
                    "/api/assistant/stream",
                    json={
                        "question": (
                            f"[{label}] T.C. kimlik numaralarını tablo çıkar:\n"
                            f"1. Deniz Aslan (doc_id={did})\n"
                            f"2. Can Demir (doc_id={did})"
                        ),
                        "allow_archive_search": True,
                    },
                )
                assert resp_a.status_code == 200, label
                p_a = _extract_done_payload(resp_a.text)
                tbl_a = _parse_markdown_table_rows(p_a["answer_text"])
                assert tbl_a[0]["T.C. Kimlik No"] == "—" and tbl_a[0]["Durum"] == STATUS_NOT_FOUND, (label, tbl_a[0])
                assert tbl_a[1]["T.C. Kimlik No"] == "—" and tbl_a[1]["Durum"] == STATUS_NOT_FOUND, (label, tbl_a[1])
                state_a = client_a.get(f"/api/person-table/{p_a['task_id']}").json()
                assert state_a["rows"][0]["read_scope"].get("ownership_ambiguous") is True, label
        finally:
            main_vm_a.close()
    finally:
        main_vm.close()


def test_13_unrecognized_owner_qualifier_tc_header_binding_via_chat(tmp_path: Path) -> None:
    """Tanınmayan sahiplik niteleyicili kimlik başlıkları varsayılan olarak personele bağlanmamalıdır.

    - Gerçek Excel (.xlsx) ve metin tablolarında:
      1) 'Personel | Kefil | Kefil T.C. Kimlik No': Kefil numarası yalnız Can'a verilmeli, Deniz'e asla atanmamalı.
      2) İkinci yeni niteleyici ('Refakatçi Adı Soyadı' / 'Refakatçisinin T.C. Kimlik No'): her kişi yalnız kendi numarasını almalı.
      3) Karşılık gelen isim sütunu yokken ('Personel | Kefil T.C. Kimlik No' veya 'Refakatçi T.C. Kimlik No'):
         Değer belirsiz kalmalı (ownership_ambiguous=True) ve ana personele bağlanmamalı.
      4) Yalnız pozitif genel varyantlar ('TC Kimlik Numarası', 'T.C.K.N.', 'T.C. Kimlik No (11 Hane)') personele bağlanmalı.
    """
    # 1. Her senaryo kendi yalıtılmış kataloğunda çalıştırılır (ikincil arşiv aramasından bulaşma olmaması için)
    c1_dir = (tmp_path / "case_kefil_xlsx").resolve()
    c1_dir.mkdir(parents=True, exist_ok=True)
    cl1, vm1, cat1 = _build_temp_app(c1_dir, db_name="pft_kefil_xlsx.db")
    try:
        doc_id, ver_id = _seed_real_xlsx_doc(
            vm1,
            cat1,
            (c1_dir / "archive").resolve(),
            file_name="personel_kefil_tc.xlsx",
            sheet_name="Kayitlar",
            headers=["Personel", "Kefil", "Kefil T.C. Kimlik No"],
            data_rows=[["Deniz Aslan", "Can Demir", "22222222220"]],
        )
        r1 = cl1.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "T.C. kimlik numaralarını tablo çıkar:\n"
                    f"1. Deniz Aslan (doc_id={doc_id})\n"
                    f"2. Can Demir (doc_id={doc_id})"
                ),
                "allow_archive_search": True,
            },
        )
        assert r1.status_code == 200
        p1 = _extract_done_payload(r1.text)
        t1 = _parse_markdown_table_rows(p1["answer_text"])
        assert len(t1) == 2
        assert t1[0]["T.C. Kimlik No"] == "—" and t1[0]["Durum"] == STATUS_NOT_FOUND, t1[0]
        assert t1[1]["T.C. Kimlik No"] == "22222222220" and t1[1]["Durum"] == STATUS_VERIFIED, t1[1]
        assert f"#source:doc={doc_id}&ver={ver_id}" in t1[1]["Kaynak"]
        assert "22222222220" not in t1[0]["Kaynak"]
        s1 = cl1.get(f"/api/person-table/{p1['task_id']}").json()
        assert s1["rows"][0]["status"] == STATUS_NOT_FOUND and s1["rows"][0]["field_value"] is None
        assert s1["rows"][1]["status"] == STATUS_VERIFIED and s1["rows"][1]["field_value"] == "22222222220"
    finally:
        vm1.close()

    # 2. İkinci tanınmayan rol (çekimli başlık): Refakatçi Adı Soyadı + Refakatçisinin T.C. Kimlik No (Gerçek Excel)
    c2_dir = (tmp_path / "case_refakatci_xlsx").resolve()
    c2_dir.mkdir(parents=True, exist_ok=True)
    cl2, vm2, cat2 = _build_temp_app(c2_dir, db_name="pft_refakatci_xlsx.db")
    try:
        doc_id2, ver_id2 = _seed_real_xlsx_doc(
            vm2,
            cat2,
            (c2_dir / "archive").resolve(),
            file_name="personel_refakatci_tc.xlsx",
            sheet_name="Kayitlar",
            headers=["Personel", "T.C. Kimlik No", "Refakatçi Adı Soyadı", "Refakatçisinin T.C. Kimlik No"],
            data_rows=[["Deniz Aslan", "11111111110", "Can Demir", "33333333330"]],
        )
        r2 = cl2.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "T.C. kimlik numaralarını tablo çıkar:\n"
                    f"1. Deniz Aslan (doc_id={doc_id2})\n"
                    f"2. Can Demir (doc_id={doc_id2})"
                ),
                "allow_archive_search": True,
            },
        )
        assert r2.status_code == 200
        p2 = _extract_done_payload(r2.text)
        t2 = _parse_markdown_table_rows(p2["answer_text"])
        assert t2[0]["T.C. Kimlik No"] == "11111111110" and t2[0]["Durum"] == STATUS_VERIFIED, t2[0]
        assert t2[1]["T.C. Kimlik No"] == "33333333330" and t2[1]["Durum"] == STATUS_VERIFIED, t2[1]
        assert f"#source:doc={doc_id2}&ver={ver_id2}" in t2[0]["Kaynak"]
        assert f"#source:doc={doc_id2}&ver={ver_id2}" in t2[1]["Kaynak"]
    finally:
        vm2.close()

    # 3. Metin tabloları: Markdown (Kefil), Sekme ayraçlı (Kefil), Markdown (Refakatçi çekimli)
    text_two_person_specs = [
        (
            "md_kefil",
            (
                "| Personel | Kefil | Kefil T.C. Kimlik No |\n"
                "|---|---|---|\n"
                "| Deniz Aslan | Can Demir | 22222222220 |"
            ),
            "—",
            STATUS_NOT_FOUND,
            "22222222220",
        ),
        (
            "tab_kefil",
            "Personel\tKefil\tKefil T.C. Kimlik No\nDeniz Aslan\tCan Demir\t22222222220",
            "—",
            STATUS_NOT_FOUND,
            "22222222220",
        ),
        (
            "md_refakatci",
            (
                "| Personel | T.C. Kimlik No | Refakatçi Adı Soyadı | Refakatçisinin T.C. Kimlik No |\n"
                "|---|---|---|---|\n"
                "| Deniz Aslan | 11111111110 | Can Demir | 33333333330 |"
            ),
            "11111111110",
            STATUS_VERIFIED,
            "33333333330",
        ),
    ]
    for label, text_body, expected_deniz_val, expected_deniz_status, expected_can_val in text_two_person_specs:
        c_dir = (tmp_path / f"case_{label}").resolve()
        c_dir.mkdir(parents=True, exist_ok=True)
        cl_t, vm_t, cat_t = _build_temp_app(c_dir, db_name=f"pft_{label}.db")
        try:
            did_t, vid_t = _seed_text_doc(
                cat_t,
                (c_dir / "archive").resolve(),
                file_name=f"{label}.txt",
                pages=[(1, text_body)],
                sha_tag=label,
                category=FileCategory.TEXT,
            )
            r_t = cl_t.post(
                "/api/assistant/stream",
                json={
                    "question": (
                        f"[{label}] T.C. kimlik numaralarını tablo çıkar:\n"
                        f"1. Deniz Aslan (doc_id={did_t})\n"
                        f"2. Can Demir (doc_id={did_t})"
                    ),
                    "allow_archive_search": True,
                },
            )
            assert r_t.status_code == 200, label
            p_t = _extract_done_payload(r_t.text)
            tbl_t = _parse_markdown_table_rows(p_t["answer_text"])
            assert tbl_t[0]["T.C. Kimlik No"] == expected_deniz_val and tbl_t[0]["Durum"] == expected_deniz_status, (label, tbl_t[0])
            assert tbl_t[1]["T.C. Kimlik No"] == expected_can_val and tbl_t[1]["Durum"] == STATUS_VERIFIED, (label, tbl_t[1])
            assert f"#source:doc={did_t}&ver={vid_t}" in tbl_t[1]["Kaynak"], label
        finally:
            vm_t.close()

    # 4. Karşılık gelen isim sütunu yokken (Gerçek Excel + Markdown + Tek boşluk düz sütun): belirsizlik kaydedilmeli, personele bağlanmamalı
    missing_name_specs: list[tuple[str, str, Any, str]] = [
        ("xlsx_missing_kefil_col", "xlsx", (["Personel", "Kefil T.C. Kimlik No"], [["Deniz Aslan", "22222222220"]]), "22222222220"),
        ("xlsx_missing_refakatci_col", "xlsx", (["Personel", "Refakatçi T.C. Kimlik No"], [["Deniz Aslan", "33333333330"]]), "33333333330"),
        (
            "md_missing_refakatci_col",
            "text",
            "| Personel | Refakatçi T.C. Kimlik No |\n|---|---|\n| Deniz Aslan | 33333333330 |",
            "33333333330",
        ),
        (
            "inline_missing_kefil_col",
            "text",
            "Personel Kefil T.C. Kimlik No\nDeniz Aslan 22222222220",
            "22222222220",
        ),
    ]
    for label, kind, payload_spec, forbidden_val in missing_name_specs:
        c_dir = (tmp_path / f"case_{label}").resolve()
        c_dir.mkdir(parents=True, exist_ok=True)
        cl_m, vm_m, cat_m = _build_temp_app(c_dir, db_name=f"pft_{label}.db")
        try:
            arch_m = (c_dir / "archive").resolve()
            if kind == "xlsx":
                hdrs, rows = payload_spec
                did_m, _ = _seed_real_xlsx_doc(
                    vm_m,
                    cat_m,
                    arch_m,
                    file_name=f"{label}.xlsx",
                    sheet_name="Sayfa1",
                    headers=hdrs,
                    data_rows=rows,
                )
            else:
                did_m, _ = _seed_text_doc(
                    cat_m,
                    arch_m,
                    file_name=f"{label}.txt",
                    pages=[(1, payload_spec)],
                    sha_tag=label,
                    category=FileCategory.TEXT,
                )
            r_m = cl_m.post(
                "/api/assistant/stream",
                json={
                    "question": (
                        f"[{label}] T.C. kimlik numaralarını tablo çıkar:\n"
                        f"1. Deniz Aslan (doc_id={did_m})\n"
                        f"2. Can Demir (doc_id={did_m})"
                    ),
                    "allow_archive_search": True,
                },
            )
            assert r_m.status_code == 200, label
            p_m = _extract_done_payload(r_m.text)
            tbl_m = _parse_markdown_table_rows(p_m["answer_text"])
            assert tbl_m[0]["T.C. Kimlik No"] == "—" and tbl_m[0]["Durum"] == STATUS_NOT_FOUND, (label, tbl_m[0])
            assert tbl_m[1]["T.C. Kimlik No"] == "—" and tbl_m[1]["Durum"] == STATUS_NOT_FOUND, (label, tbl_m[1])
            assert forbidden_val not in p_m["answer_text"], (label, p_m["answer_text"])
            state_m = cl_m.get(f"/api/person-table/{p_m['task_id']}").json()
            assert state_m["rows"][0]["read_scope"].get("ownership_ambiguous") is True, (label, state_m["rows"][0])
        finally:
            vm_m.close()

    # 5. Pozitif genel kimlik başlığı varyantları ('TC Kimlik Numarası', 'T.C.K.N.', 'T.C. Kimlik No (11 Hane)') hâlâ personele bağlanmalı
    for idx_g, generic_hdr in enumerate(["TC Kimlik Numarası", "T.C.K.N.", "T.C. Kimlik No (11 Hane)"]):
        c_dir = (tmp_path / f"case_generic_{idx_g}").resolve()
        c_dir.mkdir(parents=True, exist_ok=True)
        cl_g, vm_g, cat_g = _build_temp_app(c_dir, db_name=f"pft_gen_{idx_g}.db")
        try:
            did_g, vid_g = _seed_real_xlsx_doc(
                vm_g,
                cat_g,
                (c_dir / "archive").resolve(),
                file_name=f"genel_tc_{idx_g}.xlsx",
                sheet_name="Sayfa1",
                headers=["Personel", generic_hdr],
                data_rows=[["Deniz Aslan", "11111111110"], ["Can Demir", "22222222220"]],
            )
            r_g = cl_g.post(
                "/api/assistant/stream",
                json={
                    "question": (
                        "T.C. kimlik numaralarını tablo çıkar:\n"
                        f"1. Deniz Aslan (doc_id={did_g})\n"
                        f"2. Can Demir (doc_id={did_g})"
                    ),
                    "allow_archive_search": True,
                },
            )
            assert r_g.status_code == 200, generic_hdr
            p_g = _extract_done_payload(r_g.text)
            tbl_g = _parse_markdown_table_rows(p_g["answer_text"])
            assert tbl_g[0]["T.C. Kimlik No"] == "11111111110" and tbl_g[0]["Durum"] == STATUS_VERIFIED, (generic_hdr, tbl_g[0])
            assert tbl_g[1]["T.C. Kimlik No"] == "22222222220" and tbl_g[1]["Durum"] == STATUS_VERIFIED, (generic_hdr, tbl_g[1])
            assert f"#source:doc={did_g}&ver={vid_g}" in tbl_g[0]["Kaynak"]
        finally:
            vm_g.close()




