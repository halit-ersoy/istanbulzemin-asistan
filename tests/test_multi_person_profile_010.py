"""Kabul testleri (010) — Çok kişili profil araştırması, 'bu tarzda' stil devralma,
ayrı kişi başına araştırma, negatif halüsinasyon korumaları, heartbeat/ilerleme akışı,
kopma vs iptal ayrımı, tarayıcı (CDP) üzerinden yenileme/devam ve çift başlatma koruması.

Tüm testler yalnızca geçici `tmp_path` kataloglarında çalışır; canlı `work/iz-test-eg2.db`
veya `work/iz-test-eg2.qdrant` verilerine dokunmaz ve gerçek kimlik numarası içermez.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import openpyxl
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
from services.answer_validation import verify_answer_claims
from services.person_field_table_service import (
    OUTPUT_FORMAT_PROFILE,
    OUTPUT_FORMAT_TABLE,
    REQUESTED_FIELD_PROFILE,
    REQUESTED_FIELD_TCKN,
    STATUS_NOT_FOUND,
    STATUS_PARTIAL,
    STATUS_VERIFIED,
    parse_explicit_person_field_request,
    parse_multi_person_profile_request,
)
from tests._mock_model_helpers import build_mock_assistant_response
from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _DummyProvider:
    ollama_model = "qwen3:8b"
    gemini_model = "gemini-2.5-flash"
    think_enabled = False

    def get_think_enabled(self) -> bool:
        return self.think_enabled

    def call_ollama_api(self, prompt: str, **kwargs: Any) -> str:
        return "Yeterli doğrulanmış bilgi üretilemedi."

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        mock_out = build_mock_assistant_response(prompt)
        yield {"type": "token", "delta": mock_out if mock_out is not None else "Kısa tek-kişi test yanıtı."}

    def call_gemini_api(self, prompt: str, **kwargs: Any) -> str:
        return "Kısa test yanıtı."

    def stream_gemini_api(self, prompt: str, **kwargs: Any):
        mock_out = build_mock_assistant_response(prompt)
        yield {"type": "token", "delta": mock_out if mock_out is not None else "Kısa test yanıtı."}

    def _strip_thinking_trace(self, text: str) -> str:
        return str(text or "")

    def cloud_readiness(self) -> dict[str, Any]:
        return {"ready": False, "model": self.gemini_model}


class _DummyOllama:
    embedding_model = "nomic-embed-text"
    llm_model = "qwen3:8b"
    deep_think_enabled = False
    vector_dim = 64
    expected_model_digest = None

    def is_running(self) -> bool:
        return False

    def is_available(self) -> bool:
        return False

    def list_models(self) -> list[str]:
        return []

    def list_local_llm_models(self) -> list[str]:
        return []

    def readiness(self) -> dict[str, Any]:
        return {"online": False}

    def embedding_readiness(self) -> dict[str, Any]:
        return {"ready": False, "online": False}

    @staticmethod
    def is_embeddinggemma2_model(model_name: Optional[str] = None) -> bool:
        return False

    def embed_text(self, text: str, **kwargs: Any) -> list[float]:
        vec = [0.0] * self.vector_dim
        if self.vector_dim > 0:
            vec[0] = 1.0
        return vec

    def embed_texts(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        return [self.embed_text(t, **kwargs) for t in texts]


def _build_temp_app(tmp_path: Path, db_name: str = "pft_010_test.db") -> tuple[TestClient, MainViewModel, CatalogModel]:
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
        collection_name=f"test_010_{tmp_path.name[-8:]}",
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
    return [json.loads(line) for line in raw_text.splitlines() if line.strip()]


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
    category: FileCategory = FileCategory.PDF,
) -> tuple[int, int]:
    fp = (root_dir / file_name).resolve()
    fp.parent.mkdir(parents=True, exist_ok=True)
    full_txt = "\n\n".join(txt for _, txt in pages)
    fp.write_text(full_txt, encoding="utf-8")
    real_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=fp.suffix.lower() or ".pdf",
        category=category,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 5, 1, 9, 30, 0).isoformat(),
        sha256=real_sha or sha_tag,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="010 sentetik test belgesi",
        page_or_sheet_count=len(pages),
    )
    chunks: list[ExtractedChunk] = []
    cursor = 0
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
    ver = catalog.get_searchable_document_version(doc_id) or catalog.get_active_document_version(doc_id)
    return doc_id, (int(ver["id"]) if ver else 0)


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
    fp.write_text(f"xlsx_{sha_tag}", encoding="utf-8")
    real_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=".xlsx",
        category=FileCategory.EXCEL,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 5, 2, 10, 0, 0).isoformat(),
        sha256=real_sha,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="010 sentetik Excel belgesi",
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
    return doc_id, (int(ver["id"]) if ver else 0)


def _valid_tc(seed: int) -> str:
    """Sentetik 11 haneli geçerli TCKN algoritmasına uyan test numarası (canlı veri içermez)."""
    d = [((seed // (10**k)) % 9) + 1 for k in range(8, -1, -1)]
    d10 = ((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10
    d11 = (sum(d) + d10) % 10
    return "".join(str(x) for x in [*d, d10, d11])


def _extract_profile_section(answer_text: str, index_no: int) -> str:
    pattern = re.compile(
        rf"^###\s+{index_no}\.\s+.+?(?=^###\s+\d+\.|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    m = pattern.search(answer_text)
    assert m, f"Profil başlığı ### {index_no}. bulunamadı:\n{answer_text}"
    return m.group(0)


# ---------------------------------------------------------------------------
# 1. Niyet Ayrıştırma, Çok Satırlı & Tek Satıra Düzleştirilmiş 'bu tarzda'
# ---------------------------------------------------------------------------


def test_01_intent_parsing_multiline_flattened_and_008_regression():
    # A. Turn 1 küçük harfli iki kişili profil isteği
    q1 = "deniz kaya ve emre can arslan kimdir, bilgilerini alt alta yaz."
    assert parse_explicit_person_field_request(q1) is None
    p1 = parse_multi_person_profile_request(q1)
    assert p1 is not None
    assert p1["requested_field"] == REQUESTED_FIELD_PROFILE
    assert p1["output_format"] == OUTPUT_FORMAT_PROFILE
    assert [r["person_name"] for r in p1["rows"]] == ["Deniz Kaya", "Emre Can Arslan"]

    # B. Yalın 'yaz' + SGK/Eğitim ipuçları öncesinde profil yanıtı yoksa ASLA TCKN tablosu sanılmamalı
    q_bare_write = (
        "aşağıdaki isimleri yaz\n"
        "1. Selin Karahan (doc_id=11) | SGK Sicil Numarası: 4100000101\n"
        "2. Murat Demirci (doc_id=12) | Eğitim Tarihi: 10.04.2025"
    )
    assert parse_explicit_person_field_request(q_bare_write) is None

    # C. Önceki turda profil yanıtı varsa 'bu tarzda' takip isteği çok satırlı VE düzleştirilmiş biçimde çalışır
    prior_history = [
        {"role": "user", "content": q1},
        {
            "role": "assistant",
            "content": "### 1. Deniz Kaya\n- **Görev / Unvan:** İnşaat Mühendisi\n\n### 2. Emre Can Arslan\n- **T.C. Kimlik No:** 10000000146",
            "provider_used": "person_field_table_workflow",
            "coverage": {"requested_field": REQUESTED_FIELD_PROFILE, "output_format": OUTPUT_FORMAT_PROFILE},
        },
    ]

    people_specs = [
        ("Selin Karahan", 101, "4200000101", "11.01.2025", "02.02.2024"),
        ("Murat Demirci", 102, "4200000102", "12.02.2025", "03.03.2024"),
        ("Ayşe Yılmaz", 103, "4200000103", "13.03.2025", "04.04.2024"),
        ("Burak Şahin", 104, "4200000104", "14.04.2025", "05.05.2024"),
        ("Zeynep Acar", 105, "4200000105", "15.05.2025", "06.06.2024"),
        ("Kaan Çelik", 106, "4200000106", "16.06.2025", "07.07.2024"),
        ("Elif Aydın", 107, "4200000107", "17.07.2025", "08.08.2024"),
        ("Mert Öztürk", 108, "4200000108", "18.08.2025", "09.09.2024"),
        ("Cemre Doğan", 109, "4200000109", "19.09.2025", "10.10.2024"),
        ("Tuna Koçak", 110, "4200000110", "20.10.2025", "11.11.2024"),
        ("Derya Güneş", 111, "4200000111", "21.11.2025", "12.12.2024"),
        ("Ozan Polat", 112, "4200000112", "22.12.2025", "13.01.2025"),
    ]

    multiline_lines = ["aşağıdaki isimleri de bu tarzda yaz"]
    for idx, (nm, did, sgk, edu, hire) in enumerate(people_specs, start=1):
        multiline_lines.append(
            f"{idx}. {nm} (doc_id={did})\n"
            f"SGK Sicil Numarası: {sgk}\n"
            f"Eğitim Tarihi: {edu}\n"
            f"İşe Giriş Bildirgesi Tarihleri: {hire}"
        )
    q2_multiline = "\n".join(multiline_lines)
    q2_flattened = re.sub(r"\s+", " ", q2_multiline).strip()

    for variant_name, q_var in (("multiline", q2_multiline), ("flattened", q2_flattened)):
        assert parse_explicit_person_field_request(q_var) is None, f"{variant_name} yanlışlıkla TCKN tablosuna düştü"
        parsed = parse_multi_person_profile_request(q_var, prior_messages=prior_history)
        assert parsed is not None, f"{variant_name} ayrıştırılamadı"
        assert parsed["requested_field"] == REQUESTED_FIELD_PROFILE
        assert parsed["output_format"] == OUTPUT_FORMAT_PROFILE
        assert parsed["inherited_profile_style"] is True
        rows = parsed["rows"]
        assert len(rows) == 12
        assert [r["person_name"] for r in rows] == [s[0] for s in people_specs]
        assert [r["assigned_doc_id"] for r in rows] == [s[1] for s in people_specs]
        for row, (_, _, sgk, edu, hire) in zip(rows, people_specs):
            assert row["sgk_hint"] == sgk
            assert edu in (row["hints"].get("training_dates") or [])
            assert hire in (row["hints"].get("hire_dates") or [])
        # Turn 1 kişileri devralınmamalı
        assert all(r["person_name"] not in ("Deniz Kaya", "Emre Can Arslan") for r in rows)

    # D. Açık 008 TCKN tablosu ve tek kişilik sorgu korunmalı
    explicit_tc_q = (
        "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n"
        "1. Selin Karahan (doc_id=101)\n"
        "2. Murat Demirci (doc_id=102)"
    )
    p_tc = parse_explicit_person_field_request(explicit_tc_q)
    assert p_tc is not None
    assert p_tc["requested_field"] == REQUESTED_FIELD_TCKN
    assert p_tc["output_format"] == OUTPUT_FORMAT_TABLE

    single_q = "Deniz Kaya'nın T.C. kimlik numarası nedir?"
    assert parse_explicit_person_field_request(single_q) is None
    assert parse_multi_person_profile_request(single_q, prior_messages=prior_history) is None


# ---------------------------------------------------------------------------
# 2. Tur 1 Ayrı Araştırma + Negatif Halüsinasyon Korumaları + Doğrulama
# ---------------------------------------------------------------------------


def test_02_turn1_separate_search_profile_and_negative_guards(tmp_path: Path):
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_010_turn1.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # Deniz Kaya: 9 haneli bozuk TC + SGK sicil (eşdeğerlik notu yok) + unvan
        _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Deniz_Kaya_Ozluk.pdf",
            pages=[
                (
                    1,
                    "PERSONEL ÖZLÜK DOSYASI\n"
                    "Ad Soyad: Deniz Kaya\n"
                    "Görev: İnşaat Mühendisi\n"
                    "T.C. Kimlik No: 912345678\n"
                    "SGK Sicil No: 4100000101\n"
                    "İşe Giriş Tarihi: 04.05.2022",
                )
            ],
            sha_tag="deniz_ozluk",
        )

        # Emre Can Arslan: geçerli 11 haneli TC, doğum ve eğitim tarihi ayrı, Baba Adı/Doğum Yeri YOK
        _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Emre_Can_Arslan_Kart.pdf",
            pages=[
                (
                    2,
                    "İSG EĞİTİM KATILIM FORMU\n"
                    "Eğitim Tarihi: 18.08.2024\n"
                    "Katılımcı Ad Soyad: Emre Can Arslan\n"
                    "T.C. Kimlik No: 10000000146\n"
                    "Doğum Tarihi: 12.03.1991\n"
                    "Görev: Saha Mühendisi",
                )
            ],
            sha_tag="emre_kart",
        )

        # Ortak soyadlı ilgisiz kayıt (Ahmet Kaya) -> Deniz Kaya'ya asla sızmamalı
        _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Ahmet_Kaya_Ozluk.pdf",
            pages=[
                (
                    1,
                    "PERSONEL KARTI\n"
                    "Ad Soyad: Ahmet Kaya\n"
                    "T.C. Kimlik No: 20000000282\n"
                    "Doğum Yeri: Adana\n"
                    "Baba Adı: Hasan",
                )
            ],
            sha_tag="ahmet_kaya",
        )

        # Başka kişiye ait nüfus belgesi -> doğum yeri / baba adı sızmamalı
        _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Nufus_Kaydi_Bora_Demir.pdf",
            pages=[
                (
                    1,
                    "NÜFUS KAYIT ÖRNEĞİ\n"
                    "Ad Soyad: Bora Demir\n"
                    "Baba Adı: Kemal\n"
                    "Doğum Yeri: Sivas\n"
                    "T.C. Kimlik No: 30000000328",
                )
            ],
            sha_tag="bora_nufus",
        )

        # Bordro Excel: tutar kişi + dönem + sütun + birim ile eşleşmeli
        _seed_excel_doc(
            catalog,
            archive_dir,
            file_name="Bordro_2026_04.xlsx",
            sheet_name="Bordro",
            rows=[
                [
                    ("Ad Soyad", "Deniz Kaya"),
                    ("Dönem", "2026-04"),
                    ("Net Maaş", "38.500"),
                    ("Birim", "TL"),
                ],
                [
                    ("Ad Soyad", "Emre Can Arslan"),
                    ("Dönem", "2026-04"),
                    ("Net Maaş", "42.750"),
                    ("Birim", "TL"),
                ],
            ],
            sha_tag="bordro_04",
        )

        # Arama sorgularını izle -> her kişi ayrı tekil arama yapmalı
        pft_svc = main_vm.query_vm.assistant_service.person_field_table_service
        recorded_search_people: list[str] = []
        orig_find_cands = pft_svc._find_candidate_doc_ids_for_person

        def _spy_find_cands(person_name: str, *args: Any, **kwargs: Any) -> list[int]:
            recorded_search_people.append(person_name)
            return orig_find_cands(person_name, *args, **kwargs)

        pft_svc._find_candidate_doc_ids_for_person = _spy_find_cands  # type: ignore[method-assign]
        try:
            sess = client.post("/api/chats", json={"mode": "assistant"}).json()
            sid = sess["id"]
            resp = client.post(
                "/api/assistant/stream",
                json={
                    "question": "deniz kaya ve emre can arslan kimdir, bilgilerini alt alta yaz.",
                    "session_id": sid,
                    "allow_archive_search": True,
                },
            )
        finally:
            pft_svc._find_candidate_doc_ids_for_person = orig_find_cands  # type: ignore[method-assign]

        assert resp.status_code == 200
        payload = _extract_done_payload(resp.text)
        assert payload["provider_used"] == "person_field_table_workflow"
        cov = payload["coverage"]
        assert cov["output_format"] == OUTPUT_FORMAT_PROFILE
        assert cov["requested_field"] == REQUESTED_FIELD_PROFILE

        # Her kişi için ayrı arama izi olmalı (isimler birleştirilmemiş!)
        assert recorded_search_people == ["Deniz Kaya", "Emre Can Arslan"]
        # En az 2 farklı arşiv kaynağı doğrulanmış olmalı
        assert len(payload["citations"]) >= 2

        ans = payload["answer_text"]
        sec_1 = _extract_profile_section(ans, 1)
        sec_2 = _extract_profile_section(ans, 2)
        assert "### 1. Deniz Kaya" in sec_1
        assert "### 2. Emre Can Arslan" in sec_2

        # Deniz Kaya: 9 haneli TCKN tamamlanmaz, SGK TCKN'ye dönüştürülmez, İnşaat Mühendisi + bordro bağlanır
        assert "91234567800" not in sec_1
        assert "İnşaat Mühendisi" in sec_1
        assert "04.05.2022" in sec_1
        assert "38.500" in sec_1
        assert "20000000282" not in sec_1  # Ahmet Kaya sızıntısı yok
        assert "Adana" not in sec_1
        assert "Sivas" not in sec_1
        assert "Kemal" not in sec_1

        # Emre Can Arslan: Can baba adı olmaz, Sivas/Kemal sızmaz, 10000000146 + 18.08.2024 + 12.03.1991 doğru bağlı
        assert "10000000146" in sec_2
        assert "Baba Adı: Can" not in sec_2
        assert "Sivas" not in sec_2
        assert "Kemal" not in sec_2
        assert "18.08.2024" in sec_2
        assert "12.03.1991" in sec_2
        assert "42.750" in sec_2
        assert "38.500" not in sec_2  # Deniz Kaya bordrosu sızmaz
        assert "Sayfa" in ans or "Bordro!" in ans

        # Negatif alan eksikliği (Deniz'de geçerli 11 haneli TCKN yok) -> 'completed' / Doğrulandı olamaz!
        assert payload["status"] == "partial"

        # Doğrudan answer_validation negatif güvenlik ağını doğrula:
        bad_text = (
            "### 1. Emre Can Arslan\n"
            "- T.C. Kimlik No: 91234567800\n"
            "- Baba Adı: Can\n"
            "- Doğum Yeri: Sivas\n"
        )
        ver_check = verify_answer_claims(
            bad_text,
            evidence_entries=[
                {
                    "text": "Ad Soyad: Emre Can Arslan\nGörev: Saha Mühendisi\nDoğum Tarihi: 12.03.1991",
                    "file_name": "Emre_Can_Arslan_Kart.pdf",
                    "doc_id": 2,
                    "page_number": 2,
                }
            ],
        )
        assert ver_check.verified is False
        assert any("orta ad" in w.lower() or "91234567800" in w for w in ver_check.warnings)
    finally:
        main_vm.close()


# ---------------------------------------------------------------------------
# 3. Tur 2 'bu tarzda' + 12 Yeni Kişi + İlk Kişi Bütçe/Çelişki + Kalan 11 + Kart
# ---------------------------------------------------------------------------


def test_03_turn2_bu_tarzda_12_people_budget_conflict_isolation_and_metrics(tmp_path: Path):
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_010_turn2.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()

        # Tur 1 oturum tohumu (önceki kişiler: Deniz Kaya, Emre Can Arslan)
        d_prev, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Onceki_Tur_Deniz.pdf",
            pages=[(1, "Ad Soyad: Deniz Kaya\nT.C. Kimlik No: 99999999998\nGörev: Eski Kişi")],
            sha_tag="prev_deniz",
        )
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]
        catalog.append_chat_message(
            session_id=sid,
            role="user",
            content="deniz kaya kimdir, bilgilerini alt alta yaz.",
            mode="assistant",
        )
        catalog.append_chat_message(
            session_id=sid,
            role="assistant",
            content="### 1. Deniz Kaya\n- **T.C. Kimlik No:** 99999999998\n- **Görev / Unvan:** Eski Kişi",
            mode="assistant",
            provider_used="person_field_table_workflow",
            citations=[{"doc_id": d_prev, "file_name": "Onceki_Tur_Deniz.pdf", "page_number": 1}],
            status="completed",
            coverage={"requested_field": REQUESTED_FIELD_PROFILE, "output_format": OUTPUT_FORMAT_PROFILE},
        )

        # İlk kişi (Selin Karahan): çelişen 2 TCKN belgesi + bütçeyi zorlayacak ekstra adaylar
        p1_tc_a = _valid_tc(11)
        p1_tc_b = _valid_tc(12)
        p1_doc, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="01_Selin_Karahan_IseGiris.pdf",
            pages=[
                (
                    1,
                    "SGK İŞE GİRİŞ BİLDİRGESİ\n"
                    f"Ad Soyad: Selin Karahan\nT.C. Kimlik No: {p1_tc_a}\n"
                    "SGK Sicil Numarası: 4300000101\nİşe Giriş Tarihi: 02.02.2024\nGörev: Proje Mühendisi",
                )
            ],
            sha_tag="p1_a",
        )
        _seed_text_doc(
            catalog,
            archive_dir,
            file_name="01_Selin_Karahan_Egitim.pdf",
            pages=[
                (
                    2,
                    "İSG EĞİTİM KATILIM FORMU\nEğitim Tarihi: 11.01.2025\n"
                    f"Ad Soyad: Selin Karahan\nT.C. Kimlik No: {p1_tc_b}",
                )
            ],
            sha_tag="p1_b",
        )
        for extra_k in range(1, 10):
            _seed_text_doc(
                catalog,
                archive_dir,
                file_name=f"01_Selin_Karahan_Ek_{extra_k:02d}.pdf",
                pages=[(1, f"Ek Yoklama #{extra_k}\nAd Soyad: Selin Karahan\nProje: Kısım {extra_k}")],
                sha_tag=f"p1_extra_{extra_k}",
            )

        # Kişi 2..12 için temiz belgeler (Kişi 12'de eğitim tarihi kasıtlı eksik -> honest partial)
        other_names = [
            "Murat Demirci", "Ayşe Yılmaz", "Burak Şahin", "Zeynep Acar",
            "Kaan Çelik", "Elif Aydın", "Mert Öztürk", "Cemre Doğan",
            "Tuna Koçak", "Derya Güneş", "Ozan Polat",
        ]
        person_rows_specs: list[tuple[str, int, str, str, str, str]] = [
            ("Selin Karahan", p1_doc, "4300000101", "11.01.2025", "02.02.2024", p1_tc_a)
        ]
        for idx, nm in enumerate(other_names, start=2):
            tc_val = _valid_tc(20 + idx)
            sgk_val = f"43000001{idx:02d}"
            edu_val = f"{idx:02d}.05.2025"
            hire_val = f"{idx:02d}.03.2024"
            edu_line = f"Eğitim Tarihi: {edu_val}\n" if idx < 12 else ""
            did, _ = _seed_text_doc(
                catalog,
                archive_dir,
                file_name=f"{idx:02d}_{nm.replace(' ', '_')}.pdf",
                pages=[
                    (
                        1,
                        f"PERSONEL DOSYASI #{idx}\n"
                        f"Ad Soyad: {nm}\n"
                        f"T.C. Kimlik No: {tc_val}\n"
                        f"SGK Sicil Numarası: {sgk_val}\n"
                        f"{edu_line}"
                        f"İşe Giriş Tarihi: {hire_val}\n"
                        f"Görev: Teknik Uzman {idx}",
                    )
                ],
                sha_tag=f"person_{idx}",
            )
            person_rows_specs.append((nm, did, sgk_val, edu_val, hire_val, tc_val))

        # Sıkı bütçe testi (ilk kişi > max_docs_per_person belgede takılmasın)
        pft_svc = main_vm.query_vm.assistant_service.person_field_table_service
        orig_max_docs = pft_svc.max_docs_per_person
        pft_svc.max_docs_per_person = 5
        try:
            q_turn2_lines = ["aşağıdaki isimleri de bu tarzda yaz"]
            for idx, (nm, did, sgk, edu, hire, _) in enumerate(person_rows_specs, start=1):
                q_turn2_lines.append(
                    f"{idx}. {nm} (doc_id={did})\n"
                    f"SGK Sicil Numarası: {sgk}\n"
                    f"Eğitim Tarihi: {edu}\n"
                    f"İşe Giriş Bildirgesi Tarihleri: {hire}"
                )
            q_turn2 = "\n".join(q_turn2_lines)
            resp = client.post(
                "/api/assistant/stream",
                json={"question": q_turn2, "session_id": sid, "allow_archive_search": True},
            )
        finally:
            pft_svc.max_docs_per_person = orig_max_docs

        assert resp.status_code == 200
        payload = _extract_done_payload(resp.text)
        assert payload["provider_used"] == "person_field_table_workflow"
        cov = payload["coverage"]
        assert cov["output_format"] == OUTPUT_FORMAT_PROFILE
        assert cov["inherited_profile_style"] is True

        rp = cov["row_progress"]
        assert rp["total_rows"] == 12
        assert rp["checked_count"] == 12  # İlk kişideki çelişki ve çoklu aday kalan 11 kişiyi durdurmadı!
        assert rp["conflict_count"] == 1
        assert rp["verified_count"] >= 10
        assert rp["unchecked_count"] == 0

        # Eksik/çelişkili satır varken status 'completed' olamaz
        assert payload["status"] == "needs_clarification"

        # Kişi bazlı metrikler: search_count, read_count, duration_ms, max_eventless_gap_ms
        metrics = cov.get("person_metrics") or []
        assert len(metrics) == 12
        assert metrics[0]["person_name"] == "Selin Karahan"
        assert metrics[0]["read_count"] <= 5  # bütçe kısıtı çalışmış olmalı!
        assert all(m["duration_ms"] >= 0 for m in metrics)
        assert all("search_count" in m and "read_count" in m and "max_eventless_gap_ms" in m for m in metrics)

        ans = payload["answer_text"]
        # Eski tur kişisi 99999999998 / 'Eski Kişi' yeni yanıta taşınmamalı
        assert "99999999998" not in ans
        assert "Eski Kişi" not in ans

        # Tüm 12 başlık sırayla alt alta yer almalı
        for idx, (nm, _, sgk, edu, hire, tc_val) in enumerate(person_rows_specs, start=1):
            sec = _extract_profile_section(ans, idx)
            assert f"### {idx}. {nm}" in sec
            if idx >= 2:
                assert tc_val in sec
                assert sgk in sec
                assert hire in sec
                if idx < 12:
                    assert edu in sec
                else:
                    # 12. kişide Eğitim Tarihi kaynakta yok -> açık eksiklik uyarısı, uydurma yok
                    assert "kaynakta bulunamadı" in sec.lower() or "eksik" in sec.lower()

        # Yalnızca Selin Karahan için etkileşimli çelişki kartı üretilmiş olmalı
        cards = payload.get("interactive_cards") or []
        assert len(cards) == 1
        card = cards[0]
        assert card["card_type"] == "person_field_conflict_question"
        assert "Selin Karahan" in card["prompt"]

        opt = next(o for o in card["options"] if str(o.get("option_id") or "").startswith("pft_src:"))
        ans_resp = client.post(
            f"/api/official-documents/{card['document_id']}/questions/{card['question_id']}/answer",
            json={"selected_option_id": opt["option_id"], "idempotency_key": "010-conflict-resolve"},
        )
        assert ans_resp.status_code == 200
        ans_data = ans_resp.json()
        assert ans_data["completed"] is True
        resolved_payload = ans_data["payload"]
        # Kart çözüldükten sonra da 12. kişide eksik Eğitim Tarihi olduğundan status hala 'partial' kalır ('completed' değil!)
        assert resolved_payload["status"] == "partial"
        assert resolved_payload["coverage"]["row_progress"]["conflict_count"] == 0
        assert resolved_payload["coverage"]["row_progress"]["checked_count"] == 12
        # Kişi 2..12 korunmuş olmalı
        assert _valid_tc(22) in _extract_profile_section(resolved_payload["answer_text"], 2)
    finally:
        main_vm.close()


# ---------------------------------------------------------------------------
# 4. Tarayıcı (Gerçek Chrome CDP) — Yavaş Okuma, Heartbeat, Yenileme/Kopma,
#    Devam Et, Çift Başlatma Koruması ve Açık Kullanıcı İptali
# ---------------------------------------------------------------------------


def test_04_browser_slow_read_heartbeat_disconnect_reload_resume_and_cancel_e2e(tmp_path: Path):
    archive_dir = (tmp_path / "archive").resolve()
    archive_dir.mkdir(parents=True, exist_ok=True)
    export_dir = (tmp_path / "exports").resolve()
    desktop_dir = (tmp_path / "desktop").resolve()
    export_dir.mkdir(parents=True, exist_ok=True)
    desktop_dir.mkdir(parents=True, exist_ok=True)

    main_vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=(tmp_path / "browser_010.db").resolve(),
        qdrant_path=(tmp_path / "qdrant_010").resolve(),
        collection_name=f"test_010_cdp_{tmp_path.name[-8:]}",
        embedding_model="nomic-embed-text",
    )
    main_vm.engine.provider = _DummyProvider()
    main_vm.engine.ollama = _DummyOllama()
    asst = main_vm.query_vm.assistant_service
    asst.pdf_export.export_dir = export_dir
    asst.pdf_export.desktop_dir = desktop_dir
    asst.python_executor.export_dir = export_dir
    asst.python_executor.desktop_dir = desktop_dir
    asst.chat_title_service.provider = main_vm.engine.provider
    asst.chat_title_service.ollama = main_vm.engine.ollama

    catalog = main_vm.engine.catalog
    names = ["Birinci Kişi", "İkinci Kişi", "Üçüncü Kişi", "Dördüncü Kişi"]
    doc_ids: list[int] = []
    tcs = [_valid_tc(50 + i) for i in range(4)]
    for idx, (nm, tc) in enumerate(zip(names, tcs), start=1):
        did, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name=f"CDP_Person_{idx}.pdf",
            pages=[(1, f"Ad Soyad: {nm}\nT.C. Kimlik No: {tc}\nGörev: Uzman {idx}")],
            sha_tag=f"cdp_{idx}",
        )
        doc_ids.append(did)

    # Kasıtlı yavaş okuma + sık heartbeat (tarayıcıda canlı ilerleme & heartbeat ayrımı ölçümü için)
    pft_svc = asst.person_field_table_service
    pft_svc.heartbeat_interval_seconds = 0.25
    orig_read = pft_svc._read_document_cached
    sleep_per_read = {"sec": 0.45}

    def _slow_read_cached(*args: Any, **kwargs: Any):
        time.sleep(float(sleep_per_read["sec"]))
        return orig_read(*args, **kwargs)

    pft_svc._read_document_cached = _slow_read_cached  # type: ignore[method-assign]

    app = create_app(main_vm)
    try:
        with _TestServer(app) as srv, _CDPBrowser() as browser:
            browser.navigate(srv.base_url)
            assert browser.wait_for("Boolean(document.getElementById('query'))", timeout=10.0)

            prompt_4 = (
                "birinci kişi, ikinci kişi, üçüncü kişi ve dördüncü kişi kimdir, bilgilerini alt alta yaz.\n"
                + "\n".join(f"{i}. {nm} (doc_id={did})" for i, (nm, did) in enumerate(zip(names, doc_ids), 1))
            )

            # A. İlk akışı başlat -> ilk kişi bitmeden aşama/okunan belge + ayrı .stream-heartbeat görünmeli!
            browser.eval_js(
                f"""(() => {{
                    const q = document.getElementById('query');
                    q.value = {json.dumps(prompt_4)};
                    document.getElementById('query-form').requestSubmit();
                }})()"""
            )
            assert browser.wait_for(
                "Boolean(document.querySelector('.stream-status .stream-heartbeat:not([hidden])'))",
                timeout=8.0,
            ), "Canlı heartbeat göstergesi görünmedi"

            live_snapshot = browser.eval_js(
                """(() => {
                    const bar = document.querySelector('.stream-status');
                    const spans = bar ? Array.from(bar.querySelectorAll('span')) : [];
                    const stEl = bar ? bar.querySelector('[data-stage]') : null;
                    const hbEl = bar ? bar.querySelector('.stream-heartbeat') : null;
                    return {
                        stage: stEl ? stEl.dataset.stage : '',
                        statusText: stEl ? stEl.textContent : '',
                        hbText: hbEl ? hbEl.textContent : '',
                    };
                })()"""
            )
            assert live_snapshot["hbText"].startswith("Canlı")
            assert "Canlı" not in live_snapshot["statusText"]  # heartbeat metni statusText'i ezmemeli!

            # En az 1. kişi tamamlandıktan sonra sayfayı yenile (pagehide -> disconnect partial!)
            assert browser.wait_for(
                """(() => {
                    try {
                        const raw = localStorage.getItem('iz_active_pft_task');
                        return Boolean(raw && JSON.parse(raw).taskId);
                    } catch { return false; }
                })()""",
                timeout=6.0,
            )
            task_id_1 = browser.eval_js("JSON.parse(localStorage.getItem('iz_active_pft_task')).taskId")

            # İlk kişi biter bitmez (<= ~0.6s sonra) sayfayı yenile
            deadline = time.time() + 6.0
            while time.time() < deadline:
                st_now = catalog.get_person_field_job(task_id_1)
                if st_now and int(st_now.get("checked_count") or 0) >= 1:
                    break
                time.sleep(0.08)

            browser.reload()

            # B. Yenileme sonrası kısmi sonuç otomatik geri getirilmeli + tek 'Devam et' düğmesi olmalı
            assert browser.wait_for(
                """(() => {
                    const txt = document.body.innerText || '';
                    return txt.includes('Birinci Kişi') && Boolean(Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'Devam et'));
                })()""",
                timeout=10.0,
            ), "Yenileme sonrası kısmi sonuç veya 'Devam et' düğmesi geri gelmedi"

            job_after_reload = json.loads(
                urllib.request.urlopen(f"{srv.base_url}/api/person-table/{task_id_1}", timeout=3).read().decode()
            )
            assert job_after_reload["status"] == "partial"
            checked_before_resume = int(job_after_reload["checked_count"])
            assert 1 <= checked_before_resume < 4

            # Çift başlatma koruması: hızlı ikinci tıklama/resume reddedilmeli ve satırlar çoğalmamalı!
            sleep_per_read["sec"] = 0.25
            browser.eval_js(
                """(() => {
                    const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'Devam et');
                    btn.click();
                    btn.click();
                })()"""
            )
            assert browser.wait_for(
                """(() => {
                    if (document.querySelector('.stream-status')) return false;
                    const pill = document.querySelector('.chat-turn.assistant .status-pill.status-completed');
                    const txt = document.body.innerText || '';
                    return Boolean(pill) && txt.includes('Dördüncü Kişi') && !Array.from(document.querySelectorAll('button')).some(b => b.textContent.trim() === 'Devam et');
                })()""",
                timeout=12.0,
            ), "Devam işlemi tüm satırları tamamlamadı"

            job_done = json.loads(
                urllib.request.urlopen(f"{srv.base_url}/api/person-table/{task_id_1}", timeout=3).read().decode()
            )
            assert job_done["status"] == "completed"
            assert job_done["checked_count"] == 4

            # Tamamlanan satırlar DOM'da asla tekrar eklenmemeli (her kişi başlığı tam 1 kez!)
            dom_headings = browser.eval_js(
                "Array.from(document.querySelectorAll('.chat-turn.assistant .answer-content h3')).map(h => h.textContent.trim())"
            )
            assert len(dom_headings) == 4
            assert dom_headings == [
                "1. Birinci Kişi",
                "2. İkinci Kişi",
                "3. Üçüncü Kişi",
                "4. Dördüncü Kişi",
            ]
            # Tamamlanmış göreve tekrar /resume -> idempotent replay, row tekrar çalışmaz
            req_idem = urllib.request.Request(f"{srv.base_url}/api/person-table/{task_id_1}/resume", data=b"{}", method="POST")
            with urllib.request.urlopen(req_idem, timeout=5) as resp_idem:
                idem_evs = _parse_ndjson(resp_idem.read().decode("utf-8"))
            assert any(e.get("type") == "done" and e.get("idempotent_replay") is True for e in idem_evs)

            # C. Açık kullanıcı iptali (Durdur düğmesi) -> 'cancelled' durumu, 'partial' ile karışmamalı
            sleep_per_read["sec"] = 0.55
            browser.eval_js(
                """(() => {
                    document.getElementById('new-chat-btn').click();
                })()"""
            )
            assert browser.wait_for("document.querySelectorAll('.chat-turn.assistant').length === 0", timeout=5.0)
            browser.eval_js(
                f"""(() => {{
                    const q = document.getElementById('query');
                    q.value = {json.dumps(prompt_4)};
                    document.getElementById('query-form').requestSubmit();
                }})()"""
            )
            assert browser.wait_for(
                "Boolean(document.querySelector('.stream-status .stream-heartbeat:not([hidden])'))",
                timeout=8.0,
            )
            # İptal düğmesine bas
            browser.eval_js("document.getElementById('query-cancel-btn').click()")
            assert browser.wait_for(
                """(() => {
                    const pill = document.querySelector('.chat-turn.assistant .status-pill');
                    return Boolean(pill && pill.textContent.includes('İptal'));
                })()""",
                timeout=10.0,
            ), "Açık iptal sonrası 'İptal Edildi' rozeti görünmedi"

            # Sunucudaki en son görev durumu da 'cancelled' olmalı (partial değil!)
            cancel_deadline = time.time() + 3.0
            last_job = None
            while time.time() < cancel_deadline:
                last_job = catalog._conn.execute(
                    "SELECT task_id, status FROM person_field_table_jobs ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
                if last_job is not None and last_job["status"] != "running":
                    break
                time.sleep(0.08)
            assert last_job is not None
            assert last_job["status"] == "cancelled"
            assert browser.exceptions == []
    finally:
        pft_svc._read_document_cached = orig_read  # type: ignore[method-assign]
        main_vm.close()


# ---------------------------------------------------------------------------
# 5. API Düzeyi Eşzamanlı Çift Başlatma Koruması
# ---------------------------------------------------------------------------


def test_05_concurrent_double_resume_guard_and_doc_checkpoint_recovery(tmp_path: Path):
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_010_double.db")
    try:
        archive_dir = (tmp_path / "archive").resolve()
        d1, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Kisi1.pdf",
            pages=[(1, f"Ad Soyad: Deniz Kaya\nT.C. Kimlik No: {_valid_tc(81)}")],
            sha_tag="dbl_1",
        )
        d2, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Kisi2.pdf",
            pages=[(1, f"Ad Soyad: Emre Arslan\nT.C. Kimlik No: {_valid_tc(82)}")],
            sha_tag="dbl_2",
        )
        d3, _ = _seed_text_doc(
            catalog,
            archive_dir,
            file_name="Kisi3.pdf",
            pages=[(1, f"Ad Soyad: Selin Yılmaz\nT.C. Kimlik No: {_valid_tc(83)}")],
            sha_tag="dbl_3",
        )

        pft_svc = main_vm.query_vm.assistant_service.person_field_table_service
        cancel_ev = threading.Event()
        orig_eval = pft_svc._evaluate_person_row

        def _stop_after_one(row: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            res = orig_eval(row, **kwargs)
            if int(row["row_index"]) == 0:
                cancel_ev.set()
            return res

        pft_svc._evaluate_person_row = _stop_after_one  # type: ignore[method-assign]
        try:
            sess = client.post("/api/chats", json={"mode": "assistant"}).json()
            sid = sess["id"]
            evs = list(
                main_vm.query_vm.stream_assistant(
                    question=(
                        "deniz kaya, emre arslan ve selin yılmaz kimdir, bilgilerini alt alta yaz.\n"
                        f"1. Deniz Kaya (doc_id={d1})\n2. Emre Arslan (doc_id={d2})\n3. Selin Yılmaz (doc_id={d3})"
                    ),
                    session_id=sid,
                    allow_archive_search=True,
                    cancel_event=cancel_ev,
                )
            )
        finally:
            pft_svc._evaluate_person_row = orig_eval  # type: ignore[method-assign]

        done_ev = [e for e in evs if e.get("type") == "done"][-1]["payload"]
        task_id = done_ev["task_id"]
        assert done_ev["status"] == "partial"

        # Resume sırasında aynı task_id eşzamanlı ikinci kez başlatılamamalı
        orig_read = pft_svc._read_document_cached
        entered = threading.Event()

        def _slow_once(*args: Any, **kwargs: Any):
            entered.set()
            time.sleep(0.35)
            return orig_read(*args, **kwargs)

        pft_svc._read_document_cached = _slow_once  # type: ignore[method-assign]
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(lambda: list(pft_svc.stream_resume(task_id)))
                assert entered.wait(timeout=3.0)
                f2 = pool.submit(lambda: list(pft_svc.stream_resume(task_id)))
                r1 = f1.result()
                r2 = f2.result()
        finally:
            pft_svc._read_document_cached = orig_read  # type: ignore[method-assign]

        done_1 = [e for e in r1 if e.get("type") == "done"]
        assert done_1 and done_1[-1]["payload"]["status"] == "completed"
        r1_statuses = [e for e in r1 if e.get("type") == "status"]
        assert any(e.get("stage") == "read" and isinstance(e.get("phase_timings_ms"), dict) for e in r1_statuses)
        assert any(e.get("phase") == "answer_generation" and isinstance(e.get("phase_timings_ms"), dict) for e in r1_statuses)
        cov_1 = done_1[-1]["payload"]["coverage"]
        assert cov_1["elapsed_ms"] > 0
        assert {"document_read", "answer_generation"} <= set(cov_1["phase_timings_ms"])
        # İkinci çağrı aynı işi paralel başlatmamalı (ya hata/uyarı ya idempotent replay dönmeli)
        assert any(e.get("type") == "error" or e.get("idempotent_replay") for e in r2)
    finally:
        main_vm.close()


# ---------------------------------------------------------------------------
# 6. TCKN Uydurmayı Önleme, Rol/Kişi Sahipliği, 4 Tekli Örnek & Ters Bordro
# ---------------------------------------------------------------------------


def test_06_tckn_no_fabrication_cross_role_attribution_4_cases_and_reverse_payroll(tmp_path: Path):
    # A. Personel-Amir sentetik karşı örneği (normal POST /api/assistant/stream üzerinden)
    client, main_vm, catalog = _build_temp_app(tmp_path / "case_amir", db_name="pft_010_amir.db")
    try:
        arch = (tmp_path / "case_amir" / "archive").resolve()
        _seed_excel_doc(
            catalog,
            arch,
            file_name="Amir_Personel_Tablo.xlsx",
            sheet_name="Liste",
            rows=[
                [
                    ("Personel", "Deniz Kaya"),
                    ("Amir", "Can Demir"),
                    ("Amir Doğum Yeri", "TESTKENT"),
                    ("Amir Net Ücret", "8888 TL"),
                ]
            ],
            sha_tag="amir_repro",
        )
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        resp = client.post(
            "/api/assistant/stream",
            json={
                "question": "deniz kaya ve can demir kimdir, bilgilerini alt alta yaz.",
                "session_id": sess["id"],
                "allow_archive_search": True,
            },
        )
        assert resp.status_code == 200
        payload = _extract_done_payload(resp.text)
        assert payload["status"] == "partial"
        cov = payload["coverage"]
        assert cov["verified"] is False
        assert cov["row_progress"]["verified_count"] == 0
        assert cov["profile_complete_count"] == 0

        rows = catalog.get_person_field_rows(payload["task_id"])
        assert rows[0]["status"] == STATUS_NOT_FOUND
        assert rows[0]["field_value"] is None
        assert rows[1]["status"] == STATUS_PARTIAL
        assert rows[1]["field_value"] is None

        ans = payload["answer_text"]
        sec_1 = _extract_profile_section(ans, 1)
        sec_2 = _extract_profile_section(ans, 2)
        assert "T.C. Kimlik No" not in sec_1
        assert "TESTKENT" not in sec_1
        assert "8888" not in sec_1
        assert "T.C. Kimlik No" not in sec_2
        assert "TESTKENT" in sec_2
        assert "8888" in sec_2
    finally:
        main_vm.close()

    # B. 4 tekli kabul deneyi: yalnız görev, yalnız ücret, 9 haneli SGK, gerçek 11 haneli TCKN
    client_b, vm_b, cat_b = _build_temp_app(tmp_path / "case_4", db_name="pft_010_four.db")
    try:
        arch_b = (tmp_path / "case_4" / "archive").resolve()
        valid_tc_tolga = _valid_tc(91)
        _seed_text_doc(
            cat_b,
            arch_b,
            file_name="Veli_Tekin_Gorev.pdf",
            pages=[(1, "PERSONEL KARTI\nAd Soyad: Veli Tekin\nGörev: Sondaj Operatörü")],
            sha_tag="four_1",
        )
        _seed_excel_doc(
            cat_b,
            arch_b,
            file_name="Hakan_Ari_Bordro.xlsx",
            sheet_name="Bordro",
            rows=[[("Ad Soyad", "Hakan Arı"), ("Net Ücret", "44.500 TL")]],
            sha_tag="four_2",
        )
        _seed_text_doc(
            cat_b,
            arch_b,
            file_name="Sema_Kurt_SGK.pdf",
            pages=[(1, "SİGORTA KAYDI\nAd Soyad: Sema Kurt\nSGK Sicil No: 410000019")],
            sha_tag="four_3",
        )
        _seed_text_doc(
            cat_b,
            arch_b,
            file_name="Tolga_Eren_Kimlik.pdf",
            pages=[(1, f"KİMLİK KARTI\nAd Soyad: Tolga Eren\nT.C. Kimlik No: {valid_tc_tolga}")],
            sha_tag="four_4",
        )

        single_cases = [
            ("veli tekin ve bilinmeyen biri kimdir, bilgilerini alt alta yaz.", "Veli Tekin", STATUS_PARTIAL, "Görev / Ünvan:", "Sondaj Operatörü", False, 0),
            ("hakan arı ve bilinmeyen biri kimdir, bilgilerini alt alta yaz.", "Hakan Arı", STATUS_PARTIAL, "Bordro / Ücret:", "44.500", False, 0),
            ("sema kurt ve bilinmeyen biri kimdir, bilgilerini alt alta yaz.", "Sema Kurt", STATUS_PARTIAL, "SGK Sicil No:", "410000019", False, 0),
            ("tolga eren ve bilinmeyen biri kimdir, bilgilerini alt alta yaz.", "Tolga Eren", STATUS_VERIFIED, "T.C. Kimlik No:", valid_tc_tolga, True, 1),
        ]
        for q_txt, p_name, exp_row_status, exp_lbl, exp_val, exp_tc_shown, exp_verified_cnt in single_cases:
            s_res = cat_b and client_b.post("/api/chats", json={"mode": "assistant"}).json()
            r_res = client_b.post(
                "/api/assistant/stream",
                json={"question": q_txt, "session_id": s_res["id"], "allow_archive_search": True},
            )
            assert r_res.status_code == 200
            pl = _extract_done_payload(r_res.text)
            rows_b = cat_b.get_person_field_rows(pl["task_id"])
            assert rows_b[0]["person_name"] == p_name
            assert rows_b[0]["status"] == exp_row_status
            sec = _extract_profile_section(pl["answer_text"], 1)
            assert exp_lbl in sec
            assert exp_val in sec
            if exp_tc_shown:
                assert rows_b[0]["field_value"] == valid_tc_tolga
                assert pl["coverage"]["row_progress"]["verified_count"] == exp_verified_cnt
                assert pl["coverage"]["profile_complete_count"] == exp_verified_cnt
                assert pl["coverage"]["row_progress"]["not_found_count"] == 1
                assert pl["status"] == "partial"
            else:
                assert rows_b[0]["field_value"] is None
                assert "T.C. Kimlik No:" not in sec
                assert pl["coverage"]["row_progress"]["verified_count"] == 0
                assert pl["coverage"]["profile_complete_count"] == 0
                assert pl["coverage"]["verified"] is False
                assert pl["status"] == "partial"
    finally:
        vm_b.close()

    # C. İki kişi + ters sütun sırası + aynı soyadı + 2 dönem bordro + 008 açık TCKN regresyonu + doğrulama reddi
    client_c, vm_c, cat_c = _build_temp_app(tmp_path / "case_rev", db_name="pft_010_rev.db")
    try:
        arch_c = (tmp_path / "case_rev" / "archive").resolve()
        tc_deniz = _valid_tc(92)
        tc_can = _valid_tc(93)
        _seed_text_doc(
            cat_c,
            arch_c,
            file_name="Kaya_Ailesi_Ozluk.pdf",
            pages=[
                (
                    1,
                    f"PERSONEL 1\nAd Soyad: Deniz Kaya\nT.C. Kimlik No: {tc_deniz}\n\n"
                    f"PERSONEL 2\nAd Soyad: Can Kaya\nT.C. Kimlik No: {tc_can}",
                )
            ],
            sha_tag="kaya_tc",
        )
        _seed_excel_doc(
            cat_c,
            arch_c,
            file_name="Bordro_Iki_Donem.xlsx",
            sheet_name="Ozet",
            rows=[
                [("Dönem", "2026-04"), ("Net Maaş", "31.200"), ("Birim", "TL"), ("Ad Soyad", "Deniz Kaya")],
                [("Dönem", "2026-04"), ("Net Maaş", "47.900"), ("Birim", "TL"), ("Ad Soyad", "Can Kaya")],
                [("Dönem", "2026-05"), ("Net Maaş", "33.600"), ("Birim", "TL"), ("Ad Soyad", "Deniz Kaya")],
                [("Dönem", "2026-05"), ("Net Maaş", "49.100"), ("Birim", "TL"), ("Ad Soyad", "Can Kaya")],
            ],
            sha_tag="rev_bordro",
        )

        s_c = client_c.post("/api/chats", json={"mode": "assistant"}).json()
        r_prof = client_c.post(
            "/api/assistant/stream",
            json={
                "question": "deniz kaya ve can kaya kimdir, bilgilerini alt alta yaz.",
                "session_id": s_c["id"],
                "allow_archive_search": True,
            },
        )
        assert r_prof.status_code == 200
        pl_prof = _extract_done_payload(r_prof.text)
        assert pl_prof["status"] == "completed"
        assert pl_prof["coverage"]["profile_complete_count"] == 2

        sec_d = _extract_profile_section(pl_prof["answer_text"], 1)
        sec_c = _extract_profile_section(pl_prof["answer_text"], 2)
        assert tc_deniz in sec_d and "31.200" in sec_d and "33.600" in sec_d and "2026-04" in sec_d and "2026-05" in sec_d
        assert "47.900" not in sec_d and "49.100" not in sec_d and tc_can not in sec_d
        assert tc_can in sec_c and "47.900" in sec_c and "49.100" in sec_c and "2026-04" in sec_c and "2026-05" in sec_c
        assert "31.200" not in sec_c and "33.600" not in sec_c and tc_deniz not in sec_c
        assert "Bordro_Iki_Donem.xlsx" in sec_d and "Ozet" in sec_d

        # 008 açık TCKN tablosu regresyonu aynı katalogda
        r_tc = client_c.post(
            "/api/assistant/stream",
            json={
                "question": "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n1. Deniz Kaya\n2. Can Kaya",
                "session_id": s_c["id"],
                "allow_archive_search": True,
            },
        )
        assert r_tc.status_code == 200
        pl_tc = _extract_done_payload(r_tc.text)
        assert pl_tc["coverage"]["output_format"] == OUTPUT_FORMAT_TABLE
        assert pl_tc["coverage"]["row_progress"]["verified_count"] == 2
        assert tc_deniz in pl_tc["answer_text"] and tc_can in pl_tc["answer_text"]

        # answer_validation sızıntı/SGK reddi doğrulamaları
        bad_role = (
            "### 1. Deniz Kaya\n"
            "- **Doğum Yeri:** TESTKENT\n"
            "- **Bordro / Ücret:** 8888 TL (Amir Net Ücret)\n"
        )
        rep_role = verify_answer_claims(
            bad_role,
            evidence_entries=[{
                "text": "Personel: Deniz Kaya | Amir: Can Demir | Amir Doğum Yeri: TESTKENT | Amir Net Ücret: 8888 TL",
                "file_name": "Amir_Personel_Tablo.xlsx",
                "doc_id": 1,
                "person_name": "Deniz Kaya",
            }],
        )
        assert rep_role.verified is False
        assert any("başka bir role" in w.lower() or "uyuşmazlı" in w.lower() for w in rep_role.warnings)

        bad_sgk_as_tc = (
            "### 1. Deniz Kaya\n"
            "- **T.C. Kimlik No:** 41000001012\n"
        )
        rep_sgk = verify_answer_claims(
            bad_sgk_as_tc,
            evidence_entries=[{
                "text": "Ad Soyad: Deniz Kaya\nSGK Sicil No: 41000001012",
                "file_name": "Deniz_SGK.pdf",
                "doc_id": 2,
                "person_name": "Deniz Kaya",
            }],
        )
        assert rep_sgk.verified is False
        assert any("sgk" in w.lower() for w in rep_sgk.warnings)
    finally:
        vm_c.close()


# ---------------------------------------------------------------------------
# 7. Gerçek İki Turlu Uçtan Uca Sohbet Testi (Aynı session_id, İki Liste Biçimi)
# ---------------------------------------------------------------------------


def test_07_real_two_turn_e2e_same_session_both_formats(tmp_path: Path):
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_010_real_2turn.db")
    try:
        arch = (tmp_path / "archive").resolve()

        # Tur 1 belgeleri
        tc_t1_a = _valid_tc(101)
        tc_t1_b = _valid_tc(102)
        _seed_text_doc(
            catalog,
            arch,
            file_name="Tur1_Deniz_Kaya.pdf",
            pages=[(1, f"Ad Soyad: Deniz Kaya\nT.C. Kimlik No: {tc_t1_a}\nGörev: Baş Mühendis")],
            sha_tag="r2t_1",
        )
        _seed_text_doc(
            catalog,
            arch,
            file_name="Tur1_Emre_Arslan.pdf",
            pages=[(1, f"Ad Soyad: Emre Can Arslan\nT.C. Kimlik No: {tc_t1_b}\nGörev: Saha Şefi")],
            sha_tag="r2t_2",
        )

        # Tur 2 (12 yeni kişi): ilk kişi çelişkili, 12. kişi eğitim tarihi eksik
        p1_tc_x = _valid_tc(111)
        p1_tc_y = _valid_tc(112)
        p1_doc, _ = _seed_text_doc(
            catalog,
            arch,
            file_name="01_Selin_Karahan_IseGiris.pdf",
            pages=[(1, f"Ad Soyad: Selin Karahan\nT.C. Kimlik No: {p1_tc_x}\nSGK Sicil Numarası: 5100000101\nİşe Giriş Tarihi: 01.02.2024")],
            sha_tag="r2t_s1",
        )
        _seed_text_doc(
            catalog,
            arch,
            file_name="01_Selin_Karahan_Egitim.pdf",
            pages=[(2, f"Ad Soyad: Selin Karahan\nT.C. Kimlik No: {p1_tc_y}\nEğitim Tarihi: 10.01.2025")],
            sha_tag="r2t_s2",
        )
        specs_12: list[tuple[str, int, str, str, str, str]] = [
            ("Selin Karahan", p1_doc, "5100000101", "10.01.2025", "01.02.2024", p1_tc_x)
        ]
        names_rest = [
            "Murat Demirci", "Ayşe Yılmaz", "Burak Şahin", "Zeynep Acar",
            "Kaan Çelik", "Elif Aydın", "Mert Öztürk", "Cemre Doğan",
            "Tuna Koçak", "Derya Güneş", "Ozan Polat",
        ]
        for idx, nm in enumerate(names_rest, start=2):
            tcv = _valid_tc(120 + idx)
            sgkv = f"51000001{idx:02d}"
            eduv = f"{idx:02d}.06.2025"
            hirev = f"{idx:02d}.04.2024"
            edu_line = f"Eğitim Tarihi: {eduv}\n" if idx < 12 else ""
            did, _ = _seed_text_doc(
                catalog,
                arch,
                file_name=f"{idx:02d}_{nm.replace(' ', '_')}_Kart.pdf",
                pages=[(1, f"Ad Soyad: {nm}\nT.C. Kimlik No: {tcv}\nSGK Sicil Numarası: {sgkv}\n{edu_line}İşe Giriş Tarihi: {hirev}")],
                sha_tag=f"r2t_p{idx}",
            )
            specs_12.append((nm, did, sgkv, eduv, hirev, tcv))

        turn2_lines = ["aşağıdaki isimleri de bu tarzda yaz"]
        for idx, (nm, did, sgk, edu, hire, _) in enumerate(specs_12, start=1):
            turn2_lines.append(
                f"{idx}. {nm} (doc_id={did})\n"
                f"SGK Sicil Numarası: {sgk}\n"
                f"Eğitim Tarihi: {edu}\n"
                f"İşe Giriş Bildirgesi Tarihleri: {hire}"
            )
        q2_multiline = "\n".join(turn2_lines)
        q2_flattened = re.sub(r"\s+", " ", q2_multiline).strip()

        for fmt_name, q2_text in (("multiline", q2_multiline), ("flattened", q2_flattened)):
            sess = client.post("/api/chats", json={"mode": "assistant"}).json()
            sid = sess["id"]

            # GERÇEK TUR 1 (elle mesaj ekleme yok!)
            r1 = client.post(
                "/api/assistant/stream",
                json={
                    "question": "deniz kaya ve emre can arslan kimdir, bilgilerini alt alta yaz.",
                    "session_id": sid,
                    "allow_archive_search": True,
                },
            )
            assert r1.status_code == 200
            pl1 = _extract_done_payload(r1.text)
            assert pl1["status"] == "completed", f"{fmt_name} Turn 1 failed"
            assert tc_t1_a in pl1["answer_text"] and tc_t1_b in pl1["answer_text"]

            # GERÇEK TUR 2 ('bu tarzda' + 12 yeni kişi aynı session_id üzerinden!)
            r2 = client.post(
                "/api/assistant/stream",
                json={
                    "question": q2_text,
                    "session_id": sid,
                    "allow_archive_search": True,
                },
            )
            assert r2.status_code == 200
            pl2 = _extract_done_payload(r2.text)
            assert pl2["provider_used"] == "person_field_table_workflow"
            cov2 = pl2["coverage"]
            assert cov2["output_format"] == OUTPUT_FORMAT_PROFILE
            assert cov2["inherited_profile_style"] is True
            assert cov2["row_progress"]["total_rows"] == 12
            assert cov2["row_progress"]["checked_count"] == 12
            assert cov2["row_progress"]["conflict_count"] == 1
            assert cov2["row_progress"]["verified_count"] == 11
            assert cov2["profile_complete_count"] == 10

            # Eski tur kişileri ve değerleri taşınmamalı
            ans2 = pl2["answer_text"]
            assert "Deniz Kaya" not in ans2 and "Emre Can Arslan" not in ans2
            assert tc_t1_a not in ans2 and tc_t1_b not in ans2
            assert "Baş Mühendis" not in ans2 and "Saha Şefi" not in ans2

            # Her yeni kişinin adı, doc_id ve kendi SGK/tarih ipuçları doğru satırda kalmalı
            db_rows = catalog.get_person_field_rows(pl2["task_id"])
            assert len(db_rows) == 12
            for row, (nm, did, sgk, edu, hire, tc_val) in zip(db_rows, specs_12):
                assert row["person_name"] == nm
                assert int(row["assigned_doc_id"]) == int(did)
                hints = row.get("hints") or (row.get("read_scope") or {}).get("hints") or {}
                assert hints.get("sgk_hint") == sgk
                assert edu in (hints.get("training_dates") or [])
                assert hire in (hints.get("hire_dates") or [])
                sec = _extract_profile_section(ans2, int(row["row_index"]) + 1)
                assert f"{nm}" in sec
                if int(row["row_index"]) >= 1:
                    assert tc_val in sec
                    assert sgk in sec
                    assert hire in sec
    finally:
        main_vm.close()


# ---------------------------------------------------------------------------
# 8. Tembel Aday Keşfi (Ön Tam Tarama Yok), Yavaş Alakasız Arşiv, Akış/İptal Metrikleri
# ---------------------------------------------------------------------------


def test_08_lazy_discovery_no_upfront_scan_stream_metrics_and_cancel(tmp_path: Path):
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="pft_010_lazy.db")
    try:
        arch = (tmp_path / "archive").resolve()

        # İzole geçici yolların proje work/ dışında olduğunu doğrula
        work_root = (Path(__file__).resolve().parent.parent / "work").resolve()
        resolved_db = Path(catalog.db_path).resolve()
        resolved_qdrant = Path(main_vm.engine.vector_store.storage_path).resolve()
        assert str(resolved_db).startswith(str(tmp_path.resolve()))
        assert str(resolved_qdrant).startswith(str(tmp_path.resolve()))
        assert work_root not in resolved_db.parents
        assert work_root not in resolved_qdrant.parents

        tc_1 = _valid_tc(201)
        tc_2 = _valid_tc(202)
        d_target1, _ = _seed_text_doc(
            catalog,
            arch,
            file_name="Hedef_Personel_01.pdf",
            pages=[(1, f"Ad Soyad: Deniz Kaya\nT.C. Kimlik No: {tc_1}\nGörev: İnşaat Mühendisi")],
            sha_tag="lazy_t1",
        )
        d_target2, _ = _seed_text_doc(
            catalog,
            arch,
            file_name="Hedef_Personel_02.pdf",
            pages=[(1, f"Ad Soyad: Can Demir\nT.C. Kimlik No: {tc_2}\nGörev: Saha Şefi")],
            sha_tag="lazy_t2",
        )
        irrelevant_ids: set[int] = set()
        for k in range(36):
            did_irr, _ = _seed_text_doc(
                catalog,
                arch,
                file_name=f"Alakasiz_Tutanak_{k:02d}.pdf",
                pages=[(1, f"Şantiye Beton Döküm Tutanağı #{k}\nAçıklama: Genel saha denetim kaydı.\n" + ("kalite " * 60))],
                sha_tag=f"lazy_irr_{k}",
            )
            irrelevant_ids.add(did_irr)

        pft_svc = main_vm.query_vm.assistant_service.person_field_table_service
        canon_reads: list[int] = []
        cell_reads: list[int] = []
        orig_canon = catalog.get_document_canonical_text
        orig_cells = catalog.get_document_cells_page

        def _spy_canon(doc_id: int, version_id: Optional[int] = None):
            canon_reads.append(int(doc_id))
            if int(doc_id) in irrelevant_ids:
                time.sleep(0.05)
            return orig_canon(doc_id, version_id=version_id)

        def _spy_cells(doc_id: int, *args: Any, **kwargs: Any):
            cell_reads.append(int(doc_id))
            if int(doc_id) in irrelevant_ids:
                time.sleep(0.05)
            return orig_cells(doc_id, *args, **kwargs)

        def _forbid_build_cache(*args: Any, **kwargs: Any):
            raise AssertionError("_build_run_index_cache kesinlikle çağrılmamalı!")

        catalog.get_document_canonical_text = _spy_canon  # type: ignore[method-assign]
        catalog.get_document_cells_page = _spy_cells  # type: ignore[method-assign]
        pft_svc._build_run_index_cache = _forbid_build_cache  # type: ignore[method-assign]

        try:
            # A. Doğrudan atanan doc_id + atanmamış doc_id karışık, 36 alakasız belge gövdesi ASLA açılmamalı
            sess = client.post("/api/chats", json={"mode": "assistant"}).json()
            sid = sess["id"]
            ev_times: list[tuple[float, dict[str, Any]]] = []
            t0 = time.perf_counter()
            for ev in main_vm.query_vm.stream_assistant(
                question=(
                    "deniz kaya ve can demir kimdir, bilgilerini alt alta yaz.\n"
                    f"1. Deniz Kaya (doc_id={d_target1})\n"
                    "2. Can Demir"
                ),
                session_id=sid,
                allow_archive_search=True,
            ):
                ev_times.append(((time.perf_counter() - t0) * 1000.0, ev))

            done_ev = [ev["payload"] for _, ev in ev_times if ev.get("type") == "done"][-1]
            assert done_ev["status"] == "completed"
            assert not (set(canon_reads) & irrelevant_ids)
            assert not (set(cell_reads) & irrelevant_ids)
            assert {d_target1, d_target2}.issubset(set(canon_reads))
            assert len(set(canon_reads)) == 2

            first_event_ms = ev_times[0][0]
            p1_progress_ms = next(
                (ts for ts, ev in ev_times if ev.get("type") == "status" and ev.get("person_index") == 1),
                first_event_ms,
            )
            assert first_event_ms < 2000.0
            assert p1_progress_ms < 2000.0
            gaps = [ev_times[i][0] - ev_times[i - 1][0] for i in range(1, len(ev_times))]
            assert max(gaps or [0.0]) < 2000.0

            # B. Yavaş aday keşfi/okuma sırasında açık iptal gecikmesi ve status='cancelled'
            sub_chk = subprocess.run(
                [sys.executable, "-c", "import tempfile, pathlib; print(pathlib.Path(tempfile.gettempdir()).resolve())"],
                capture_output=True,
                text=True,
                check=True,
            )
            sub_tmp = Path(sub_chk.stdout.strip()).resolve()
            assert work_root not in sub_tmp.parents and sub_tmp != work_root

            orig_find = pft_svc._find_candidate_doc_ids_for_person

            def _slow_discover(person_name: str, **kwargs: Any) -> list[int]:
                cb = kwargs.get("cancel_check")
                p_cb = kwargs.get("progress_cb")
                if p_cb is not None:
                    p_cb({"stage": "search", "person_name": person_name, "query": person_name})
                for _ in range(20):
                    if cb is not None and cb():
                        return []
                    time.sleep(0.05)
                return orig_find(person_name, **kwargs)

            pft_svc._find_candidate_doc_ids_for_person = _slow_discover  # type: ignore[method-assign]
            try:
                cancel_ev = threading.Event()
                cancel_req_at: list[float] = []
                seen_tid: list[str] = []
                evs_c: list[dict[str, Any]] = []
                t_c0 = time.perf_counter()

                def _trigger_cancel() -> None:
                    for _ in range(100):
                        if seen_tid:
                            break
                        time.sleep(0.02)
                    cancel_req_at.append(time.perf_counter())
                    if seen_tid:
                        pft_svc.task_registry.request_cancel(seen_tid[0])
                    cancel_ev.set()

                thr = threading.Thread(target=_trigger_cancel, daemon=True)
                thr.start()
                for ev in main_vm.query_vm.stream_assistant(
                    question="can demir ve deniz kaya kimdir, bilgilerini alt alta yaz.",
                    session_id=sid,
                    allow_archive_search=True,
                    cancel_event=cancel_ev,
                ):
                    if ev.get("task_id") and not seen_tid:
                        seen_tid.append(str(ev["task_id"]))
                    evs_c.append(ev)
                cancel_latency_ms = (time.perf_counter() - cancel_req_at[0]) * 1000.0 if cancel_req_at else 0.0
                thr.join(timeout=2.0)

                last_ev = evs_c[-1]
                assert last_ev.get("type") == "cancelled"
                pl_c = last_ev["payload"]
                assert pl_c["status"] == "cancelled"
                assert cancel_latency_ms < 2000.0
                assert (time.perf_counter() - t_c0) < 3.0
            finally:
                pft_svc._find_candidate_doc_ids_for_person = orig_find  # type: ignore[method-assign]
        finally:
            catalog.get_document_canonical_text = orig_canon  # type: ignore[method-assign]
            catalog.get_document_cells_page = orig_cells  # type: ignore[method-assign]
    finally:
        main_vm.close()


def _extract_done_from_stream(raw_text: str) -> dict[str, Any]:
    for raw_line in str(raw_text or "").splitlines():
        ln = raw_line.strip()
        if not ln:
            continue
        ev = json.loads(ln)
        if ev.get("type") in ("done", "cancelled"):
            return dict(ev.get("payload") or {})
    raise AssertionError(f"Stream yanıtında done/cancelled olayı bulunamadı:\n{raw_text[:800]}")


def test_09_bordro_currency_period_scoping_and_row_location(tmp_path: Path):
    """010-INCELEME Bölüm 6 (Bulgu 1 ve Bulgu 3): Para birimi/dönem rol kapsamı + gerçek Excel satır konumu."""
    from models.extractor_model import ExtractorModel

    # --- A. Bordro para birimi ve dönem rol kapsamı (sıra A, ters sıra B, ortak birim, belirsiz birim + verify_answer_claims) ---
    p1 = tmp_path / "case_currency"
    p1.mkdir()
    client, main_vm, catalog = _build_temp_app(p1, db_name="curr_010.db")
    try:
        arch = main_vm.security_policy.allowed_roots[0]
        did_a, _ = _seed_excel_doc(
            catalog,
            arch,
            file_name="Bordro_Ornek.xlsx",
            sheet_name="Liste",
            rows=[[
                ("Personel", "Deniz Kaya"),
                ("Amir", "Can Demir"),
                ("Personel Net Ücret", "1000"),
                ("Personel Para Birimi", "TL"),
                ("Personel Dönem", "2026-01"),
                ("Amir Net Ücret", "9000"),
                ("Amir Para Birimi", "EUR"),
                ("Amir Dönem", "2026-02"),
            ]],
            sha_tag="b6_curr_order_a",
        )
        sid = client.post("/api/chats", json={"mode": "assistant", "title": "Curr-A"}).json()["id"]
        resp_a = client.post(
            "/api/assistant/stream",
            json={"session_id": sid, "question": "Deniz Kaya ve Can Demir kimdir, bilgilerini alt alta yaz."},
        )
        pl_a = _extract_done_from_stream(resp_a.text)
        ans_a = str(pl_a.get("answer_text") or "")
        assert "1000 TL (Personel Net Ücret · 2026-01)" in ans_a
        assert "Liste · Satır 2 (C2, D2, E2)" in ans_a
        assert "9000 EUR (Amir Net Ücret · 2026-02)" in ans_a
        assert "Liste · Satır 2 (F2, G2, H2)" in ans_a
        assert "1000 EUR" not in ans_a

        # Doğrulama kapısı swapped currency iddiasını reddetmeli
        ver_bad = verify_answer_claims(
            (
                "### 1. Deniz Kaya\n"
                f"- **Bordro / Ücret:** 1000 EUR (Personel Net Ücret · 2026-01) — [Bordro_Ornek.xlsx (v{did_a})](#source:doc={did_a}&ver={did_a})"
            ),
            evidence_entries=[{
                "text": (
                    "Personel: Deniz Kaya | Amir: Can Demir | Personel Net Ücret: 1000 | "
                    "Personel Para Birimi: TL | Personel Dönem: 2026-01 | "
                    "Amir Net Ücret: 9000 | Amir Para Birimi: EUR | Amir Dönem: 2026-02"
                ),
                "file_name": "Bordro_Ornek.xlsx",
                "doc_id": did_a,
                "person_name": "Deniz Kaya",
            }],
        )
        assert ver_bad.verified is False
    finally:
        client.close()
        main_vm.close()

    # Ters sütun sırası + Ortak vs Belirsiz birim
    p1b = tmp_path / "case_currency_b"
    p1b.mkdir()
    client, main_vm, catalog = _build_temp_app(p1b, db_name="curr_b_010.db")
    try:
        arch = main_vm.security_policy.allowed_roots[0]
        _seed_excel_doc(
            catalog,
            arch,
            file_name="Bordro_Ters.xlsx",
            sheet_name="Liste",
            rows=[[
                ("Amir Dönem", "2026-02"),
                ("Amir Para Birimi", "EUR"),
                ("Amir Net Ücret", "9000"),
                ("Amir", "Can Demir"),
                ("Personel Dönem", "2026-01"),
                ("Personel Para Birimi", "TL"),
                ("Personel Net Ücret", "1000"),
                ("Personel", "Deniz Kaya"),
            ]],
            sha_tag="b6_curr_order_b",
        )
        sid_b = client.post("/api/chats", json={"mode": "assistant", "title": "Curr-B"}).json()["id"]
        resp_b = client.post(
            "/api/assistant/stream",
            json={"session_id": sid_b, "question": "Deniz Kaya ve Can Demir kimdir, bilgilerini alt alta yaz."},
        )
        ans_b = str(_extract_done_from_stream(resp_b.text).get("answer_text") or "")
        assert "1000 TL (Personel Net Ücret · 2026-01)" in ans_b
        assert "9000 EUR (Amir Net Ücret · 2026-02)" in ans_b
        assert "1000 EUR" not in ans_b

        _seed_excel_doc(
            catalog,
            arch,
            file_name="Bordro_Ortak.xlsx",
            sheet_name="Ortak",
            rows=[[
                ("Personel", "Elif Ak"),
                ("Amir", "Mert Kara"),
                ("Personel Net Ücret", "2500"),
                ("Amir Net Ücret", "7500"),
                ("Ortak Para Birimi", "TL"),
                ("Ortak Dönem", "2026-03"),
            ]],
            sha_tag="b6_curr_shared",
        )
        _seed_excel_doc(
            catalog,
            arch,
            file_name="Bordro_Belirsiz.xlsx",
            sheet_name="Belirsiz",
            rows=[[
                ("Personel", "Burak Tan"),
                ("Amir", "Selim Ozan"),
                ("Personel Net Ücret", "1000"),
                ("Amir Net Ücret", "9000"),
                ("Para Birimi", "EUR"),
            ]],
            sha_tag="b6_curr_ambig",
        )
        sid_s = client.post("/api/chats", json={"mode": "assistant", "title": "Curr-S"}).json()["id"]
        ans_s = str(
            _extract_done_from_stream(
                client.post(
                    "/api/assistant/stream",
                    json={"session_id": sid_s, "question": "Elif Ak ve Mert Kara kimdir, bilgilerini alt alta yaz."},
                ).text
            ).get("answer_text")
            or ""
        )
        assert "2500 TL (Personel Net Ücret · 2026-03)" in ans_s
        assert "7500 TL (Amir Net Ücret · 2026-03)" in ans_s

        sid_amb = client.post("/api/chats", json={"mode": "assistant", "title": "Curr-Amb"}).json()["id"]
        pl_amb = _extract_done_from_stream(
            client.post(
                "/api/assistant/stream",
                json={"session_id": sid_amb, "question": "Burak Tan ve Selim Ozan kimdir, bilgilerini alt alta yaz."},
            ).text
        )
        ans_amb = str(pl_amb.get("answer_text") or "")
        assert "1000 (Personel Net Ücret · para birimi belirsiz)" in ans_amb
        assert "9000 (Amir Net Ücret · para birimi belirsiz)" in ans_amb
        assert "1000 EUR" not in ans_amb and "9000 EUR" not in ans_amb
        assert pl_amb["coverage"]["profile_complete_count"] == 0
        assert pl_amb["status"] == "partial"
    finally:
        client.close()
        main_vm.close()

    # --- B. Gerçek openpyxl Satır 2 konumu, reddedilen alan konumu, 008 konumu ve adresiz 0-tabanlı yedek ---
    p3 = tmp_path / "case_row_loc"
    p3.mkdir()
    client, main_vm, catalog = _build_temp_app(p3, db_name="row_loc_010.db")
    try:
        arch3 = main_vm.security_policy.allowed_roots[0]
        ext = ExtractorModel()

        wb_path = (arch3 / "Gercek_Bordro.xlsx").resolve()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Liste"
        ws.append(["Personel", "T.C. Kimlik No", "Net Ücret"])
        ws.append(["Deniz Kaya", "123456789", "25000 TL"])
        wb.save(wb_path)
        res = ext.extract(wb_path)
        rec = FileInventoryRecord(
            path=str(wb_path), name=wb_path.name, extension=".xlsx", category=FileCategory.EXCEL,
            size_bytes=wb_path.stat().st_size, modified_at="2026-05-02T10:00:00",
            sha256=hashlib.sha256(wb_path.read_bytes()).hexdigest(),
            health_status=FileHealthStatus.HEALTHY, confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail="real openpyxl row2", page_or_sheet_count=1,
        )
        catalog.upsert_document(rec, res.chunks, res.cells)

        tc_a = "11111116238"
        tc_b = "11111116306"
        wb2_path = (arch3 / "Gercek_Kimlik_008.xlsx").resolve()
        wb2 = openpyxl.Workbook()
        ws2 = wb2.active
        ws2.title = "Kimlik"
        ws2.append(["Personel", "T.C. Kimlik No"])
        ws2.append(["Can Demir", tc_a])
        ws2.append(["Mehmet Yılmaz", tc_b])
        wb2.save(wb2_path)
        res2 = ext.extract(wb2_path)
        rec2 = FileInventoryRecord(
            path=str(wb2_path), name=wb2_path.name, extension=".xlsx", category=FileCategory.EXCEL,
            size_bytes=wb2_path.stat().st_size, modified_at="2026-05-02T10:00:00",
            sha256=hashlib.sha256(wb2_path.read_bytes()).hexdigest(),
            health_status=FileHealthStatus.HEALTHY, confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail="real openpyxl 008", page_or_sheet_count=1,
        )
        catalog.upsert_document(rec2, res2.chunks, res2.cells)

        fp_noaddr = (arch3 / "Adresiz_0Taban.xlsx").resolve()
        fp_noaddr.write_text("noaddr", encoding="utf-8")
        rec3 = FileInventoryRecord(
            path=str(fp_noaddr), name=fp_noaddr.name, extension=".xlsx", category=FileCategory.EXCEL,
            size_bytes=fp_noaddr.stat().st_size, modified_at="2026-05-02T10:00:00",
            sha256=hashlib.sha256(b"noaddr_0taban").hexdigest(),
            health_status=FileHealthStatus.HEALTHY, confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail="no cell_address 0-based", page_or_sheet_count=1,
        )
        cells_noaddr = [
            ExtractedCell(sheet_name="Sayfa1", cell_address="", row_index=0, col_index=0, raw_value="Ad Soyad", column_header="Ad Soyad"),
            ExtractedCell(sheet_name="Sayfa1", cell_address="", row_index=0, col_index=1, raw_value="Net Ücret", column_header="Net Ücret"),
            ExtractedCell(sheet_name="Sayfa1", cell_address="", row_index=1, col_index=0, raw_value="Hakan Yurt", column_header="Ad Soyad"),
            ExtractedCell(sheet_name="Sayfa1", cell_address="", row_index=1, col_index=1, raw_value="18000 TL", column_header="Net Ücret"),
        ]
        catalog.upsert_document(rec3, [], cells_noaddr)

        sid_p3 = client.post("/api/chats", json={"mode": "assistant", "title": "RowLoc-Prof"}).json()["id"]
        pl_p3 = _extract_done_from_stream(
            client.post(
                "/api/assistant/stream",
                json={"session_id": sid_p3, "question": "Deniz Kaya ve Hakan Yurt kimdir, bilgilerini alt alta yaz."},
            ).text
        )
        ans_p3 = str(pl_p3.get("answer_text") or "")
        assert "Liste · Satır 2 (C2)" in ans_p3
        assert "Liste · Satır 3 (C2)" not in ans_p3
        assert "Liste · Satır 2 (B2)" in ans_p3
        assert "Sayfa1 · Satır 2 (R2C2)" in ans_p3
        rows_p3 = catalog.get_person_field_rows(pl_p3["task_id"])
        rej_locs = [rj.get("location_label") for r in rows_p3 for rj in ((r.get("read_scope") or {}).get("rejected_claims") or [])]
        assert rej_locs == ["Liste · Satır 2 (B2)"]

        sid_008 = client.post("/api/chats", json={"mode": "assistant", "title": "RowLoc-008"}).json()["id"]
        pl_008 = _extract_done_from_stream(
            client.post(
                "/api/assistant/stream",
                json={"session_id": sid_008, "question": "Aşağıdaki kişilerin T.C. kimlik numaralarını tablo olarak çıkar:\n1. Can Demir\n2. Mehmet Yılmaz"},
            ).text
        )
        rows_008 = catalog.get_person_field_rows(pl_008["task_id"])
        assert [r["read_scope"].get("matched_location") for r in rows_008] == ["Kimlik · Satır 2 (B2)", "Kimlik · Satır 3 (B3)"]
    finally:
        client.close()
        main_vm.close()


def test_10_turkish_cell_fts_index_legacy_backfill_and_dense_cancel(tmp_path: Path):
    """010-INCELEME Bölüm 6 (Bulgu 2): Türkçe normalize cells_fts indeksi, eski katalog geçişi ve yoğun hücre iptali."""
    import sqlite3

    # A. Yalnız hücrede geçen Türkçe isimli Kayit1.xlsx (doc_id / dosya adı ipucu olmadan)
    p2a = tmp_path / "cell_tr"
    p2a.mkdir()
    client, main_vm, catalog = _build_temp_app(p2a, db_name="cell_tr_010.db")
    try:
        arch = main_vm.security_policy.allowed_roots[0]
        did1, _ = _seed_excel_doc(
            catalog,
            arch,
            file_name="Kayit1.xlsx",
            sheet_name="Sayfa1",
            rows=[[("Ad Soyad", "Şükrü Çağlar"), ("Görev", "Teknisyen")]],
            sha_tag="b6_sukru",
        )
        _seed_excel_doc(
            catalog,
            arch,
            file_name="Kayit2.xlsx",
            sheet_name="Sayfa1",
            rows=[[("Ad Soyad", "Ali Veli"), ("Görev", "Tekniker")]],
            sha_tag="b6_aliveli",
        )
        assert did1 in catalog.search_cells_doc_ids(["sukru", "caglar"], require_all_tokens=True)
        assert did1 in catalog.search_cells_doc_ids(["şükrü", "çağlar"], require_all_tokens=True)
        plan = catalog.explain_cells_search_plan(["sukru", "caglar"], require_all_tokens=True)
        plan_text = " | ".join(str(r.get("detail") or "") for r in plan)
        assert "cells_fts VIRTUAL TABLE INDEX" in plan_text
        assert "SCAN cl USING INDEX" not in plan_text

        for q in (
            "Şükrü Çağlar ve Ali Veli kimdir, bilgilerini alt alta yaz.",
            "Sukru Caglar ve Ali Veli kimdir, bilgilerini alt alta yaz.",
        ):
            sid = client.post("/api/chats", json={"mode": "assistant", "title": "CellTR"}).json()["id"]
            pl = _extract_done_from_stream(client.post("/api/assistant/stream", json={"session_id": sid, "question": q}).text)
            ans = str(pl.get("answer_text") or "")
            assert "Teknisyen" in ans
            assert "Kayit1.xlsx" in ans
            assert "Sayfa1 · Satır 2 (B2)" in ans
            assert pl["coverage"]["row_progress"]["not_found_count"] == 0
    finally:
        client.close()
        main_vm.close()

    # B. Geçmiş sürümle oluşturulmuş (cells_fts ve tetikleyicileri olmayan) katalog geçişi
    p2b = tmp_path / "cell_legacy"
    p2b.mkdir()
    legacy_db = p2b / "legacy_cells.db"
    cat_leg = CatalogModel(legacy_db)
    arch_leg = p2b / "arch"
    arch_leg.mkdir()
    _seed_excel_doc(
        cat_leg,
        arch_leg,
        file_name="Eski_Kayit.xlsx",
        sheet_name="Sayfa1",
        rows=[[("Ad Soyad", "İbrahim Güneş"), ("Görev", "Harita Teknikeri")]],
        sha_tag="b6_legacy_cells",
    )
    cat_leg.close()
    raw_conn = sqlite3.connect(legacy_db)
    raw_conn.execute("DROP TRIGGER IF EXISTS cells_fts_ai")
    raw_conn.execute("DROP TRIGGER IF EXISTS cells_fts_au")
    raw_conn.execute("DROP TRIGGER IF EXISTS cells_fts_ad")
    raw_conn.execute("DROP TABLE IF EXISTS cells_fts")
    raw_conn.commit()
    raw_conn.close()

    cat_reopen = CatalogModel(legacy_db)
    try:
        assert 1 in cat_reopen.search_cells_doc_ids(["ibrahim", "gunes"], require_all_tokens=True)
        assert 1 in cat_reopen.search_cells_doc_ids(["İBRAHİM", "GÜNEŞ"], require_all_tokens=True)
    finally:
        cat_reopen.close()

    # C. Çok sayıda (~5.760) alakasız hücre + 12 Türkçe kişi + canlı iptal gecikmesi
    p2c = tmp_path / "cell_dense"
    p2c.mkdir()
    client, main_vm, catalog = _build_temp_app(p2c, db_name="cell_dense_010.db")
    try:
        arch_d = main_vm.security_policy.allowed_roots[0]
        for b_i in range(12):
            rows_irr = [
                [("Kod", f"K-{b_i}-{r}"), ("Malzeme", f"Numune Çimento Tip {r}"), ("Tutar", f"{1000 + r} TL")]
                for r in range(160)
            ]
            _seed_excel_doc(
                catalog,
                arch_d,
                file_name=f"Alakasiz_Envanter_{b_i + 1}.xlsx",
                sheet_name="Stok",
                rows=rows_irr,
                sha_tag=f"b6_irr_{b_i}",
            )
        names_12 = [
            "Şükrü Çağlar", "İsmail Çetin", "Özgür Şahin", "Gülşen Aydın",
            "Çiğdem Yılmaz", "Ümit Erdoğan", "Büşra Özdemir", "Çağatay Doğan",
            "Hülya Arslan", "İlker Yıldız", "Kürşat Demir", "Yağmur Kaya",
        ]
        for idx_n, nm in enumerate(names_12):
            _seed_excel_doc(
                catalog,
                arch_d,
                file_name=f"Kayit_Liste_{idx_n + 1}.xlsx",
                sheet_name="Personel",
                rows=[[("Ad Soyad", nm), ("Görev", f"Uzman {idx_n + 1}"), ("Net Ücret", f"{30000 + idx_n * 500} TL")]],
                sha_tag=f"b6_real12_{idx_n}",
            )
        dense_plan = " | ".join(str(r.get("detail") or "") for r in catalog.explain_cells_search_plan(["sukru", "caglar"], require_all_tokens=True))
        assert "cells_fts VIRTUAL TABLE INDEX" in dense_plan

        sid_d = client.post("/api/chats", json={"mode": "assistant", "title": "Dense12"}).json()["id"]
        q_12 = "Aşağıdaki kişilerin bilgilerini alt alta yaz:\n" + "\n".join(f"{i + 1}. {nm}" for i, nm in enumerate(names_12))
        t0 = time.perf_counter()
        first_person_ms: Optional[float] = None
        done_pl: Optional[dict[str, Any]] = None
        with client.stream("POST", "/api/assistant/stream", json={"session_id": sid_d, "question": q_12}) as resp:
            for ln in resp.iter_lines():
                if not ln:
                    continue
                ev = json.loads(ln)
                if ev.get("type") == "status" and int(ev.get("checked_count") or 0) >= 1 and first_person_ms is None:
                    first_person_ms = (time.perf_counter() - t0) * 1000.0
                if ev.get("type") == "done":
                    done_pl = ev["payload"]
                    break
        assert first_person_ms is not None and first_person_ms < 2000.0
        assert done_pl is not None and done_pl["coverage"]["row_progress"]["checked_count"] == 12

        # İptal gecikmesi doğrulaması
        pft = main_vm.query_vm.assistant_service.person_field_table_service
        orig_eval = pft._evaluate_person_row
        slow_lock = threading.Event()

        def _slow_eval(row: dict[str, Any], **kw: Any) -> dict[str, Any]:
            cc = kw.get("cancel_check")
            if int(row.get("row_index") or 0) == 1:
                slow_lock.set()
                for _ in range(40):
                    if cc and cc():
                        break
                    time.sleep(0.05)
            return orig_eval(row, **kw)

        pft._evaluate_person_row = _slow_eval  # type: ignore[method-assign]
        try:
            sid_can = client.post("/api/chats", json={"mode": "assistant", "title": "DenseCancel"}).json()["id"]
            ev_stream: list[dict[str, Any]] = []
            cancel_sent_t: list[float] = []
            cancel_done_t: list[float] = []

            def _run_stream() -> None:
                with client.stream("POST", "/api/assistant/stream", json={"session_id": sid_can, "question": q_12}) as rc:
                    for ln in rc.iter_lines():
                        if ln:
                            ev = json.loads(ln)
                            ev_stream.append(ev)
                            if ev.get("type") in ("done", "cancelled"):
                                cancel_done_t.append(time.perf_counter())

            thr = threading.Thread(target=_run_stream, daemon=True)
            thr.start()
            assert slow_lock.wait(timeout=5.0)
            tid = next((ev["task_id"] for ev in ev_stream if ev.get("task_id")), None)
            assert tid
            cancel_sent_t.append(time.perf_counter())
            c_resp = client.post(f"/api/tasks/{tid}/cancel")
            thr.join(timeout=5.0)
            assert c_resp.status_code == 200
            cancel_ms = (cancel_done_t[0] - cancel_sent_t[0]) * 1000.0
            assert cancel_ms < 2000.0
            assert ev_stream[-1]["type"] == "cancelled"
            assert ev_stream[-1]["payload"]["status"] == "cancelled"
        finally:
            pft._evaluate_person_row = orig_eval  # type: ignore[method-assign]
    finally:
        client.close()
        main_vm.close()


def test_11_offline_ollama_api_status_fast_fail(tmp_path: Path, monkeypatch):
    """010-INCELEME Bölüm 6 (Sunucu hazırlığı /api/status): Kapalı Ollama portunda /api/status hızlı 200 dönmeli."""
    import socket
    from models.ollama_model import OllamaModel

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        unused_port = int(s.getsockname()[1])

    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_URL", f"http://127.0.0.1:{unused_port}")
    om = OllamaModel()
    t0 = time.perf_counter()
    assert om.is_available() is False
    assert (time.perf_counter() - t0) < 0.4

    t1 = time.perf_counter()
    emb = om.embedding_readiness()
    assert emb["ready"] is False and emb["service_available"] is False
    assert (time.perf_counter() - t1) < 0.4

    t2 = time.perf_counter()
    llms = om.list_local_llm_models()
    assert len(llms) >= 1
    assert (time.perf_counter() - t2) < 0.4

    arch = (tmp_path / "archive").resolve()
    arch.mkdir()
    main_vm = MainViewModel(
        allowed_roots=[arch],
        db_path=(tmp_path / "status_offline.db").resolve(),
        qdrant_path=(tmp_path / "qdrant_offline").resolve(),
        collection_name="test_010_offline_status",
    )
    client = TestClient(create_app(main_vm))
    try:
        t3 = time.perf_counter()
        resp = client.get("/api/status")
        elapsed_ms = (time.perf_counter() - t3) * 1000.0
        assert resp.status_code == 200
        assert resp.json()["ollama_online"] is False
        assert elapsed_ms < 500.0
    finally:
        client.close()
        main_vm.close()


def test_12_bordro_negative_sign_leading_currency_and_validation(tmp_path: Path):
    """010-INCELEME Bölüm 7: Bordroda eksi işareti, baştaki para birimi, okunamayan/çelişkili reddi ve doğrulama kapısı."""
    import hashlib
    import openpyxl
    from models.extractor_model import ExtractorModel
    from models.schemas import ConfidentialityLevel, FileCategory, FileHealthStatus, FileInventoryRecord
    from services.person_field_table_service import (
        OUTPUT_FORMAT_PROFILE,
        PersonFieldTableService,
        REQUESTED_FIELD_PROFILE,
        STATUS_VERIFIED,
    )
    from services.task_registry_service import TaskRegistryService

    def _tc(seed: int) -> str:
        d = [1 + ((seed + i) % 8) for i in range(9)]
        d.append(((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10)
        d.append(sum(d) % 10)
        return "".join(str(x) for x in d)

    def _person_section(md: str, person_name: str) -> str:
        m = re.search(
            rf"(?ms)^###\s+\d+\.\s+{re.escape(person_name)}\b.*?(?=^###\s+\d+\.|\Z)",
            md,
        )
        assert m, f"{person_name} bölümü yanıtta bulunamadı:\n{md}"
        return m.group(0)

    tc_deniz = _tc(71)
    tc_elif = _tc(72)
    tc_zeynep = _tc(73)
    tc_can = _tc(74)
    tc_selin = _tc(75)
    tc_mert = _tc(76)
    tc_hakan = _tc(77)
    tc_burak = _tc(78)
    tc_seda = _tc(79)

    p7 = tmp_path / "bordro_b7"
    p7.mkdir()
    client, main_vm, catalog = _build_temp_app(p7, db_name="bordro_b7_010.db")
    try:
        arch = main_vm.security_policy.allowed_roots[0]

        # A. Gerçek openpyxl dosyasında: negatif sayı + ayrı TL, '-1.000,50 TL', '€9000', pozitif '9000 EUR'
        wb_path = (arch / "Gercek_Bordro_Karma_B7.xlsx").resolve()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Liste"
        ws.append(["Personel", "T.C. Kimlik No", "Net Ücret", "Para Birimi"])
        ws.append(["Deniz Kaya", tc_deniz, -1000.5, "TL"])
        ws.append(["Elif Ak", tc_elif, "-1.000,50 TL", ""])
        ws.append(["Zeynep Mor", tc_zeynep, "€9000", ""])
        ws.append(["Can Demir", tc_can, 9000, "EUR"])
        wb.save(wb_path)

        ext = ExtractorModel()
        ext_res = ext.extract(wb_path)
        rec = FileInventoryRecord(
            path=str(wb_path),
            name=wb_path.name,
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=wb_path.stat().st_size,
            modified_at="2026-05-03T10:00:00",
            sha256=hashlib.sha256(wb_path.read_bytes()).hexdigest(),
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail="b7 openpyxl",
            page_or_sheet_count=1,
        )
        catalog.upsert_document(rec, ext_res.chunks, ext_res.cells)

        sid1 = client.post("/api/chats", json={"mode": "assistant", "title": "B7-RealXlsx"}).json()["id"]
        pl1 = _extract_done_from_stream(
            client.post(
                "/api/assistant/stream",
                json={"session_id": sid1, "question": "Deniz Kaya, Elif Ak, Zeynep Mor ve Can Demir kimdir, bilgilerini alt alta yaz."},
            ).text
        )
        ans1 = str(pl1.get("answer_text") or "")
        assert pl1["status"] == "completed"
        assert pl1["coverage"]["verified"] is True
        assert pl1["coverage"]["profile_complete_count"] == 4
        assert "para birimi belirsiz" not in ans1

        sec_deniz = _person_section(ans1, "Deniz Kaya")
        sec_elif = _person_section(ans1, "Elif Ak")
        sec_zeynep = _person_section(ans1, "Zeynep Mor")
        sec_can = _person_section(ans1, "Can Demir")
        assert "-1000.5 TL (Net Ücret)" in sec_deniz and "Liste · Satır 2 (C2, D2)" in sec_deniz
        assert "-1.000,50 TL (Net Ücret)" in sec_elif and "Liste · Satır 3 (C3)" in sec_elif
        assert "9000 € (Net Ücret)" in sec_zeynep and "Liste · Satır 4 (C4)" in sec_zeynep
        assert "9000 EUR (Net Ücret)" in sec_can and "Liste · Satır 5 (C5, D5)" in sec_can

        # B. Rol bazlı sütunlarda (Amir €9000, Personel -1.000,50 TL ve pozitif 3250 TL)
        _seed_excel_doc(
            catalog,
            arch,
            file_name="Rol_Metin_Bordro_B7.xlsx",
            sheet_name="Liste",
            rows=[
                [
                    ("Personel", "Selin Yıldız"),
                    ("Personel T.C. Kimlik No", tc_selin),
                    ("Personel Net Ücret", "-1.000,50 TL"),
                    ("Amir", "Mert Kara"),
                    ("Amir T.C. Kimlik No", tc_mert),
                    ("Amir Net Ücret", "€9000"),
                ],
                [
                    ("Personel", "Hakan Yurt"),
                    ("Personel T.C. Kimlik No", tc_hakan),
                    ("Personel Net Ücret", "3250 TL"),
                    ("Amir", "Mert Kara"),
                    ("Amir T.C. Kimlik No", tc_mert),
                    ("Amir Net Ücret", "€9000"),
                ],
            ],
            sha_tag="b7_role_text",
        )
        sid2 = client.post("/api/chats", json={"mode": "assistant", "title": "B7-RoleText"}).json()["id"]
        pl2 = _extract_done_from_stream(
            client.post(
                "/api/assistant/stream",
                json={"session_id": sid2, "question": "Selin Yıldız, Mert Kara ve Hakan Yurt kimdir, bilgilerini alt alta yaz."},
            ).text
        )
        ans2 = str(pl2.get("answer_text") or "")
        assert pl2["status"] == "completed"
        assert pl2["coverage"]["verified"] is True
        assert pl2["coverage"]["profile_complete_count"] == 3
        assert "-1.000,50 TL (Personel Net Ücret)" in _person_section(ans2, "Selin Yıldız")
        assert "9000 € (Amir Net Ücret)" in _person_section(ans2, "Mert Kara")
        assert "3250 TL (Personel Net Ücret)" in _person_section(ans2, "Hakan Yurt")

        # C. Okunamayan / çelişkili ücret değerleri asla "tam kanıtlı" veya "completed" olmaz
        _seed_excel_doc(
            catalog,
            arch,
            file_name="Celiskili_Okunamayan_B7.xlsx",
            sheet_name="Liste",
            rows=[
                [("Personel", "Burak Çelik"), ("T.C. Kimlik No", tc_burak), ("Net Ücret", "1000 TL / EUR")],
                [("Personel", "Seda Aydın"), ("T.C. Kimlik No", tc_seda), ("Net Ücret", "100-200 TL")],
            ],
            sha_tag="b7_bad_values",
        )
        sid3 = client.post("/api/chats", json={"mode": "assistant", "title": "B7-Bad"}).json()["id"]
        pl3 = _extract_done_from_stream(
            client.post(
                "/api/assistant/stream",
                json={"session_id": sid3, "question": "Burak Çelik ve Seda Aydın kimdir, bilgilerini alt alta yaz."},
            ).text
        )
        ans3 = str(pl3.get("answer_text") or "")
        assert pl3["status"] == "partial"
        assert pl3["coverage"]["verified"] is False
        assert pl3["coverage"]["profile_complete_count"] == 0
        assert "0 tam kanıtlı profil" in ans3
        assert "Doğrulama Reddi" in ans3

        # D. Doğrulama kapısı: doğru negatif geçer, eksi işaretini kaybeden her iddia reddedilir
        ev_neg = [{
            "text": f"Personel: Deniz Kaya | T.C. Kimlik No: {tc_deniz} | Net Ücret: -1000.5 | Para Birimi: TL",
            "person_name": "Deniz Kaya",
            "file_name": "Gercek_Bordro_Karma_B7.xlsx",
            "doc_id": 1,
        }]
        ok_rep = verify_answer_claims(
            f"### 1. Deniz Kaya\n- **T.C. Kimlik No:** {tc_deniz}\n- **Bordro / Ücret:** -1000.5 TL (Net Ücret)",
            evidence_entries=ev_neg,
            knowledge_type="archive",
        )
        assert ok_rep.verified is True

        lost_prof_rep = verify_answer_claims(
            f"### 1. Deniz Kaya\n- **T.C. Kimlik No:** {tc_deniz}\n- **Bordro / Ücret:** 1000.5 TL (Net Ücret)",
            evidence_entries=ev_neg,
            knowledge_type="archive",
        )
        assert lost_prof_rep.verified is False

        lost_prose_rep = verify_answer_claims(
            "Deniz Kaya için net ücret 1000.5 TL olarak kayıtlıdır.",
            evidence_entries=ev_neg,
            knowledge_type="archive",
        )
        assert lost_prose_rep.verified is False

        svc = PersonFieldTableService(catalog=catalog, task_registry=TaskRegistryService(catalog))
        tampered = svc._build_final_payload(
            task_id="t_sign_lost",
            user_request="Deniz Kaya kimdir?",
            field_label="Profil",
            output_format=OUTPUT_FORMAT_PROFILE,
            requested_field=REQUESTED_FIELD_PROFILE,
            status="completed",
            rows=[{
                "row_index": 0,
                "person_name": "Deniz Kaya",
                "field_value": tc_deniz,
                "status": STATUS_VERIFIED,
                "source_doc_id": 1,
                "source_version_id": 1,
                "source_file_name": "Gercek_Bordro_Karma_B7.xlsx",
                "doc_type_label": "Excel Çalışma Kitabı",
                "read_scope": {
                    "claims": {
                        "tc_kimlik_no": [{
                            "value": tc_deniz,
                            "doc_id": 1,
                            "version_id": 1,
                            "file_name": "Gercek_Bordro_Karma_B7.xlsx",
                            "location_label": "Liste · Satır 2 (B2)",
                            "excerpt": ev_neg[0]["text"],
                        }],
                        "bordro_ucret": [{
                            "value": "1000.5 TL (Net Ücret)",
                            "doc_id": 1,
                            "version_id": 1,
                            "file_name": "Gercek_Bordro_Karma_B7.xlsx",
                            "location_label": "Liste · Satır 2 (C2, D2)",
                            "excerpt": ev_neg[0]["text"],
                        }],
                    },
                    "documents_read": [{"doc_id": 1, "version_id": 1, "file_name": "Gercek_Bordro_Karma_B7.xlsx", "readable": True, "char_end": 120, "total_chars": 120}],
                },
            }],
        )
        assert tampered["status"] == "partial"
        assert tampered["coverage"]["verified"] is False
        assert tampered["coverage"]["profile_complete_count"] == 0
        assert tampered["coverage"]["profile_gap_count"] == 1
        assert "kaynakla doğrulandı" not in str(tampered.get("answer_text") or "")
    finally:
        client.close()
        main_vm.close()


def test_13_bordro_multi_period_opposite_sign_and_published_cell_grounding(tmp_path: Path):
    """010-INCELEME Bölüm 8: Aynı kişide eşit büyüklükte ters işaretli iki dönem + yayımlanmış hücre bağı."""
    import copy
    from models.extractor_model import ExtractorModel
    from services.person_field_table_service import PersonFieldTableService
    from services.task_registry_service import TaskRegistryService

    def _tc(seed: int) -> str:
        d = [1 + ((seed + i) % 8) for i in range(9)]
        d.append(((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10)
        d.append(sum(d) % 10)
        return "".join(str(x) for x in d)

    def _person_section(md: str, person_name: str) -> str:
        m = re.search(
            rf"(?ms)^###\s+\d+\.\s+{re.escape(person_name)}\b.*?(?=^###\s+\d+\.|\Z)",
            md,
        )
        assert m, f"{person_name} bölümü yanıtta bulunamadı:\n{md}"
        return m.group(0)

    tc_deniz = _tc(81)
    tc_can = _tc(82)

    p8 = tmp_path / "bordro_b8"
    p8.mkdir()
    client, main_vm, catalog = _build_temp_app(p8, db_name="bordro_b8_010.db")
    try:
        arch = main_vm.security_policy.allowed_roots[0]
        wb_path = (arch / "Iki_Donem_Bordro_B8.xlsx").resolve()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Liste"
        ws.append(["Personel", "T.C. Kimlik No", "Net Ücret", "Para Birimi", "Dönem"])
        ws.append(["Deniz Kaya", tc_deniz, -1000.5, "TL", "2026-01"])
        ws.append(["Deniz Kaya", tc_deniz, 1000.5, "TL", "2026-02"])
        ws.append(["Can Demir", tc_can, 9000, "EUR", "2026-02"])
        wb.save(wb_path)

        ext_res = ExtractorModel().extract(wb_path)
        rec = FileInventoryRecord(
            path=str(wb_path),
            name=wb_path.name,
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=wb_path.stat().st_size,
            modified_at="2026-05-03T10:00:00",
            sha256=hashlib.sha256(wb_path.read_bytes()).hexdigest(),
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail="b8 two period opposite signs",
            page_or_sheet_count=1,
        )
        catalog.upsert_document(rec, ext_res.chunks, ext_res.cells)

        sid = client.post("/api/chats", json={"mode": "assistant", "title": "B8-TwoPeriod"}).json()["id"]
        q = "Deniz Kaya ve Can Demir kimdir, bilgilerini alt alta yaz."
        pl = _extract_done_from_stream(
            client.post("/api/assistant/stream", json={"session_id": sid, "question": q}).text
        )
        ans = str(pl.get("answer_text") or "")
        assert pl["status"] == "completed"
        assert pl["coverage"]["verified"] is True
        assert pl["coverage"]["profile_complete_count"] == 2
        assert pl.get("warnings") == []

        sec_deniz = _person_section(ans, "Deniz Kaya")
        sec_can = _person_section(ans, "Can Demir")
        assert "-1000.5 TL (Net Ücret · 2026-01)" in sec_deniz and "Liste · Satır 2 (C2, D2, E2)" in sec_deniz
        assert "1000.5 TL (Net Ücret · 2026-02)" in sec_deniz and "Liste · Satır 3 (C3, D3, E3)" in sec_deniz
        assert "9000 EUR (Net Ücret · 2026-02)" in sec_can and "Liste · Satır 4 (C4, D4, E4)" in sec_can

        task_id = str(pl.get("task_id") or "")
        persisted_rows = catalog.get_person_field_rows(task_id)
        svc = PersonFieldTableService(catalog=catalog, task_registry=TaskRegistryService(catalog))

        def _run_tampered(mutator) -> dict[str, Any]:
            t_rows = copy.deepcopy(persisted_rows)
            mutator(t_rows)
            return svc._build_final_payload(
                task_id=task_id,
                user_request=q,
                field_label="Profil",
                output_format=OUTPUT_FORMAT_PROFILE,
                requested_field=REQUESTED_FIELD_PROFILE,
                status="completed",
                rows=t_rows,
            )

        # 1. Yalnız Ocak (2026-01) iddiasındaki eksi işareti kaldırıldığında Şubat'ın +1000.5'i bunu doğrulayamamalı
        def _strip_jan_sign(t_rows):
            for r in t_rows:
                if r.get("person_name") == "Deniz Kaya":
                    for cl in (r.get("read_scope") or {}).get("claims", {}).get("bordro_ucret") or []:
                        if "2026-01" in str(cl.get("value") or ""):
                            cl["value"] = str(cl["value"]).lstrip("-")

        pl_strip = _run_tampered(_strip_jan_sign)
        ans_strip = str(pl_strip.get("answer_text") or "")
        assert pl_strip["status"] == "partial"
        assert pl_strip["coverage"]["verified"] is False
        assert pl_strip["coverage"]["profile_complete_count"] == 1
        assert pl_strip["coverage"]["profile_gap_count"] == 1
        assert "Durum:** kısmi kanıt" in _person_section(ans_strip, "Deniz Kaya")
        assert "Durum:** kaynakla doğrulandı" in _person_section(ans_strip, "Can Demir")
        assert "9000 EUR (Net Ücret · 2026-02)" in _person_section(ans_strip, "Can Demir")

        # 2. Yayımlanmamış/yanlış sürüm, yanlış hücre, yanlış para birimi ve yanlış dönem bağları da reddedilmeli
        for mutator in (
            lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"version_id": 999}),
            lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"location_label": "Liste · Satır 2 (C99, D2, E2)", "evidence_cells": ["C99", "D2", "E2"], "fee_cell_address": "C99"}),
            lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"location_label": "BaskaSayfa · Satır 2 (C2, D2, E2)", "sheet_name": "BaskaSayfa"}),
            lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"value": "-1000.5 EUR (Net Ücret · 2026-01)"}),
            lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"value": "-1000.5 TL (Net Ücret · 2026-03)"}),
        ):
            pl_bad = _run_tampered(mutator)
            assert pl_bad["status"] == "partial"
            assert pl_bad["coverage"]["verified"] is False
            assert pl_bad["coverage"]["profile_complete_count"] == 1

        # 3. Doğrudan verify_answer_claims iki dönemli kanıt üzerinde (bağlantılı ve bağlantısız)
        two_period_ev = [
            {
                "text": f"Personel: Deniz Kaya | T.C. Kimlik No: {tc_deniz} | Net Ücret: -1000.5 | Para Birimi: TL | Dönem: 2026-01",
                "person_name": "Deniz Kaya",
                "file_name": "Iki_Donem_Bordro_B8.xlsx",
                "doc_id": 1,
                "version_id": 1,
                "location_label": "Liste · Satır 2 (C2, D2, E2)",
            },
            {
                "text": f"Personel: Deniz Kaya | T.C. Kimlik No: {tc_deniz} | Net Ücret: 1000.5 | Para Birimi: TL | Dönem: 2026-02",
                "person_name": "Deniz Kaya",
                "file_name": "Iki_Donem_Bordro_B8.xlsx",
                "doc_id": 1,
                "version_id": 1,
                "location_label": "Liste · Satır 3 (C3, D3, E3)",
            },
        ]
        ok_direct = verify_answer_claims(
            "### 1. Deniz Kaya\n- **Bordro / Ücret:** -1000.5 TL (Net Ücret · 2026-01) | 1000.5 TL (Net Ücret · 2026-02)",
            evidence_entries=two_period_ev,
            knowledge_type="archive",
        )
        assert ok_direct.verified is True

        bad_direct = verify_answer_claims(
            "### 1. Deniz Kaya\n- **Bordro / Ücret:** 1000.5 TL (Net Ücret · 2026-01) | 1000.5 TL (Net Ücret · 2026-02)",
            evidence_entries=two_period_ev,
            knowledge_type="archive",
        )
        assert bad_direct.verified is False
    finally:
        client.close()
        main_vm.close()


def test_14_bordro_filename_period_and_addressless_coord_grounding(tmp_path: Path):
    """010-INCELEME Bölüm 9: Dosya adından türetilen dönem + A1'siz 0/1-tabanlı hücre ve yardımcı hücre bağı."""
    import copy
    from models.extractor_model import ExtractorModel
    from services.person_field_table_service import PersonFieldTableService
    from services.task_registry_service import TaskRegistryService

    def _tc(seed: int) -> str:
        d = [1 + ((seed + i) % 8) for i in range(9)]
        d.append(((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10)
        d.append(sum(d) % 10)
        return "".join(str(x) for x in d)

    def _person_section(md: str, person_name: str) -> str:
        m = re.search(
            rf"(?ms)^###\s+\d+\.\s+{re.escape(person_name)}\b.*?(?=^###\s+\d+\.|\Z)",
            md,
        )
        assert m, f"{person_name} bölümü yanıtta bulunamadı:\n{md}"
        return m.group(0)

    tc_deniz = _tc(91)
    tc_can = _tc(92)
    q = "Deniz Kaya ve Can Demir kimdir, bilgilerini alt alta yaz."

    def _run_scenario(subdir: str, file_name: str, *, mode: str = "normal", explicit_periods: bool = False):
        p = tmp_path / subdir
        p.mkdir()
        client, main_vm, catalog = _build_temp_app(p, db_name=f"{subdir}.db")
        arch = main_vm.security_policy.allowed_roots[0]
        wb_path = (arch / file_name).resolve()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Liste"
        if explicit_periods:
            ws.append(["Personel", "T.C. Kimlik No", "Net Ücret", "Para Birimi", "Dönem"])
            ws.append(["Deniz Kaya", tc_deniz, -1000.5, "TL", "2026-02"])
            ws.append(["Can Demir", tc_can, 9000, "EUR", "2026-03"])
        else:
            ws.append(["Personel", "T.C. Kimlik No", "Net Ücret", "Para Birimi"])
            ws.append(["Deniz Kaya", tc_deniz, -1000.5, "TL"])
            ws.append(["Can Demir", tc_can, 9000, "EUR"])
        wb.save(wb_path)

        ext_res = ExtractorModel().extract(wb_path)
        cells = list(ext_res.cells)
        if mode == "zero_based_no_a1":
            cells = [
                ExtractedCell(
                    sheet_name=c.sheet_name,
                    cell_address="",
                    row_index=int(c.row_index) - 1,
                    col_index=int(c.col_index) - 1,
                    raw_value=c.raw_value,
                    cached_value=c.cached_value,
                    column_header=c.column_header,
                )
                for c in cells
            ]
        elif mode == "one_based_no_a1":
            cells = [
                ExtractedCell(
                    sheet_name=c.sheet_name,
                    cell_address="",
                    row_index=int(c.row_index),
                    col_index=int(c.col_index),
                    raw_value=c.raw_value,
                    cached_value=c.cached_value,
                    column_header=c.column_header,
                )
                for c in cells
            ]
        rec = FileInventoryRecord(
            path=str(wb_path),
            name=wb_path.name,
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=wb_path.stat().st_size,
            modified_at="2026-05-04T10:00:00",
            sha256=hashlib.sha256(wb_path.read_bytes()).hexdigest(),
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail=subdir,
            page_or_sheet_count=1,
        )
        catalog.upsert_document(rec, ext_res.chunks, cells)
        sid = client.post("/api/chats", json={"mode": "assistant", "title": subdir}).json()["id"]
        pl = _extract_done_from_stream(
            client.post("/api/assistant/stream", json={"session_id": sid, "question": q}).text
        )
        return client, main_vm, catalog, pl

    # 1-4. İncelemedeki dört senaryo normal sohbetten 2/2 geçmeli
    c1, vm1, _, pl1 = _run_scenario("s1_norm", "Bordro.xlsx", mode="normal")
    try:
        assert pl1["status"] == "completed" and pl1["coverage"]["verified"] is True
        assert pl1["coverage"]["profile_complete_count"] == 2 and pl1.get("warnings") == []
        assert "-1000.5 TL (Net Ücret)" in _person_section(pl1["answer_text"], "Deniz Kaya")
        assert "9000 EUR (Net Ücret)" in _person_section(pl1["answer_text"], "Can Demir")
    finally:
        c1.close()
        vm1.close()

    c2, vm2, _, pl2 = _run_scenario("s2_fnper", "Bordro_2026-01.xlsx", mode="normal")
    try:
        assert pl2["status"] == "completed" and pl2["coverage"]["verified"] is True
        assert pl2["coverage"]["profile_complete_count"] == 2 and pl2.get("warnings") == []
        sec_d2 = _person_section(pl2["answer_text"], "Deniz Kaya")
        sec_c2 = _person_section(pl2["answer_text"], "Can Demir")
        assert "-1000.5 TL (Net Ücret · 2026-01 · dosya adından)" in sec_d2 and "Liste · Satır 2 (C2, D2)" in sec_d2
        assert "9000 EUR (Net Ücret · 2026-01 · dosya adından)" in sec_c2 and "Liste · Satır 3 (C3, D3)" in sec_c2
    finally:
        c2.close()
        vm2.close()

    for sc_name, sc_mode in (("s3_zero", "zero_based_no_a1"), ("s4_one", "one_based_no_a1")):
        cx, vmx, catx, plx = _run_scenario(sc_name, "Bordro.xlsx", mode=sc_mode)
        try:
            assert plx["status"] == "completed" and plx["coverage"]["verified"] is True
            assert plx["coverage"]["profile_complete_count"] == 2 and plx.get("warnings") == []
            sec_dx = _person_section(plx["answer_text"], "Deniz Kaya")
            sec_cx = _person_section(plx["answer_text"], "Can Demir")
            assert "-1000.5 TL (Net Ücret)" in sec_dx and "Liste · Satır 2 (R2C3, R2C4)" in sec_dx
            assert "9000 EUR (Net Ücret)" in sec_cx and "Liste · Satır 3 (R3C3, R3C4)" in sec_cx

            # Komşu satır veya bozuk hücre bağı asla kabul edilmemeli
            svc = PersonFieldTableService(catalog=catx, task_registry=TaskRegistryService(catx))
            rows_x = catx.get_person_field_rows(str(plx["task_id"]))
            for mutator in (
                lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"location_label": "Liste · Satır 2 (R3C3, R2C4)", "evidence_cells": ["R3C3", "R2C4"], "fee_cell_address": "R3C3"}),
                lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"location_label": "Liste · Satır 2 (R1C3, R2C4)", "evidence_cells": ["R1C3", "R2C4"], "fee_cell_address": "R1C3"}),
                lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"location_label": "Liste · Satır 2 (R2C3, R3C4)", "evidence_cells": ["R2C3", "R3C4"]}),
                lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"location_label": "Liste · Satır 2 (R2C3)", "evidence_cells": ["R2C3"], "evidence_cell_ids": [tr[0]["read_scope"]["claims"]["bordro_ucret"][0]["fee_cell_id"]]}),
                lambda tr: tr[0]["read_scope"]["claims"]["bordro_ucret"][0].update({"value": "1000.5 TL (Net Ücret)"}),
            ):
                bad_rows = copy.deepcopy(rows_x)
                mutator(bad_rows)
                pl_bad = svc._build_final_payload(
                    task_id=str(plx["task_id"]),
                    user_request=q,
                    field_label="Profil",
                    output_format=OUTPUT_FORMAT_PROFILE,
                    requested_field=REQUESTED_FIELD_PROFILE,
                    status="completed",
                    rows=bad_rows,
                )
                assert pl_bad["status"] == "partial"
                assert pl_bad["coverage"]["verified"] is False
                assert pl_bad["coverage"]["profile_complete_count"] == 1
                assert "Durum:** kaynakla doğrulandı" in _person_section(pl_bad["answer_text"], "Can Demir")
        finally:
            cx.close()
            vmx.close()

    # 5. Hücreye yazılmış açık dönem dosya adından gelen döneme göre önceliğini korumalı
    c5, vm5, cat5, pl5 = _run_scenario("s5_prio", "Bordro_2026-01.xlsx", mode="normal", explicit_periods=True)
    try:
        assert pl5["status"] == "completed" and pl5["coverage"]["verified"] is True
        assert pl5["coverage"]["profile_complete_count"] == 2 and pl5.get("warnings") == []
        sec_d5 = _person_section(pl5["answer_text"], "Deniz Kaya")
        sec_c5 = _person_section(pl5["answer_text"], "Can Demir")
        assert "-1000.5 TL (Net Ücret · 2026-02)" in sec_d5
        assert "9000 EUR (Net Ücret · 2026-03)" in sec_c5
        assert "dosya adından" not in pl5["answer_text"]

        svc5 = PersonFieldTableService(catalog=cat5, task_registry=TaskRegistryService(cat5))
        bad_rows5 = copy.deepcopy(cat5.get_person_field_rows(str(pl5["task_id"])))
        bad_rows5[0]["read_scope"]["claims"]["bordro_ucret"][0]["value"] = "-1000.5 TL (Net Ücret · 2026-01)"
        pl5_bad = svc5._build_final_payload(
            task_id=str(pl5["task_id"]),
            user_request=q,
            field_label="Profil",
            output_format=OUTPUT_FORMAT_PROFILE,
            requested_field=REQUESTED_FIELD_PROFILE,
            status="completed",
            rows=bad_rows5,
        )
        assert pl5_bad["status"] == "partial"
        assert pl5_bad["coverage"]["verified"] is False
        assert pl5_bad["coverage"]["profile_complete_count"] == 1
    finally:
        c5.close()
        vm5.close()


def test_15_bordro_multi_month_filename_period_ambiguity(tmp_path: Path):
    """010-INCELEME Bölüm 10 sonrası: Dosya adında birden fazla farklı ay varken tahmin yapılmamalı, açık kanıt korunmalı."""
    import copy
    from models.extractor_model import ExtractorModel
    from services.answer_validation import resolve_filename_period
    from services.person_field_table_service import PersonFieldTableService
    from services.task_registry_service import TaskRegistryService

    assert resolve_filename_period("Bordro_2026-01_2026-02.xlsx") == ("", ["2026-01", "2026-02"], True)
    assert resolve_filename_period("Bordro_2026-02_2026-01.xlsx") == ("", ["2026-02", "2026-01"], True)
    assert resolve_filename_period("Bordro_2026-01_2026-01.xlsx") == ("2026-01", ["2026-01"], False)
    assert resolve_filename_period("Bordro_01.2026_Ocak_2026.xlsx") == ("2026-01", ["2026-01"], False)
    assert resolve_filename_period("Bordro.xlsx") == ("", [], False)

    def _tc(seed: int) -> str:
        d = [1 + ((seed + i) % 8) for i in range(9)]
        d.append(((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10)
        d.append(sum(d) % 10)
        return "".join(str(x) for x in d)

    def _person_section(md: str, person_name: str) -> str:
        m = re.search(
            rf"(?ms)^###\s+\d+\.\s+{re.escape(person_name)}\b.*?(?=^###\s+\d+\.|\Z)",
            md,
        )
        assert m, f"{person_name} bölümü yanıtta bulunamadı:\n{md}"
        return m.group(0)

    tc_deniz = _tc(101)
    tc_can = _tc(102)
    q = "Deniz Kaya ve Can Demir kimdir, bilgilerini alt alta yaz."

    def _run_case(subdir: str, file_name: str, *, mode: str = "no_period_col"):
        p = tmp_path / subdir
        p.mkdir()
        client, main_vm, catalog = _build_temp_app(p, db_name=f"{subdir}.db")
        arch = main_vm.security_policy.allowed_roots[0]
        wb_path = (arch / file_name).resolve()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Liste"
        if mode == "one_cell_explicit":
            ws.append(["Personel", "T.C. Kimlik No", "Net Ücret", "Para Birimi", "Dönem"])
            ws.append(["Deniz Kaya", tc_deniz, -500, "TL", ""])
            ws.append(["Can Demir", tc_can, 800, "EUR", "2026-01"])
        elif mode == "header_period":
            ws.append(["Personel", "T.C. Kimlik No", "2026-02 Net Ücret", "Para Birimi"])
            ws.append(["Deniz Kaya", tc_deniz, -500, "TL"])
            ws.append(["Can Demir", tc_can, 800, "EUR"])
        else:
            ws.append(["Personel", "T.C. Kimlik No", "Net Ücret", "Para Birimi"])
            ws.append(["Deniz Kaya", tc_deniz, -500, "TL"])
            ws.append(["Can Demir", tc_can, 800, "EUR"])
        wb.save(wb_path)

        ext_res = ExtractorModel().extract(wb_path)
        rec = FileInventoryRecord(
            path=str(wb_path),
            name=wb_path.name,
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=wb_path.stat().st_size,
            modified_at="2026-05-05T10:00:00",
            sha256=hashlib.sha256(wb_path.read_bytes()).hexdigest(),
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail=subdir,
            page_or_sheet_count=1,
        )
        catalog.upsert_document(rec, ext_res.chunks, list(ext_res.cells))
        sid = client.post("/api/chats", json={"mode": "assistant", "title": subdir}).json()["id"]
        pl = _extract_done_from_stream(
            client.post("/api/assistant/stream", json={"session_id": sid, "question": q}).text
        )
        return client, main_vm, catalog, pl

    # 1-2. İki farklı ay (her iki sırada da) açık satır kanıtı yoksa partial, verified=False, 0/2
    for sub, fn in (
        ("amb_asc", "Bordro_2026-01_2026-02.xlsx"),
        ("amb_desc", "Bordro_2026-02_2026-01.xlsx"),
    ):
        cx, vmx, catx, plx = _run_case(sub, fn)
        try:
            assert plx["status"] == "partial"
            assert plx["coverage"]["verified"] is False
            assert plx["coverage"]["profile_complete_count"] == 0
            assert plx["coverage"]["profile_gap_count"] == 2
            sec_d = _person_section(plx["answer_text"], "Deniz Kaya")
            sec_c = _person_section(plx["answer_text"], "Can Demir")
            assert "Durum:** kısmi kanıt" in sec_d
            assert "Durum:** kısmi kanıt" in sec_c
            assert "-500 TL (Net Ücret · dönem belirsiz)" in sec_d and "Liste · Satır 2 (C2, D2)" in sec_d
            assert "800 EUR (Net Ücret · dönem belirsiz)" in sec_c and "Liste · Satır 3 (C3, D3)" in sec_c
            assert "dosya adından" not in plx["answer_text"]

            # Doğrulama kapısı dosya adından ilk ayı uyduran mutasyonu da reddetmeli
            svc = PersonFieldTableService(catalog=catx, task_registry=TaskRegistryService(catx))
            rows_orig = catx.get_person_field_rows(str(plx["task_id"]))
            for guessed_p in ("2026-01", "2026-02"):
                bad_rows = copy.deepcopy(rows_orig)
                bad_rows[0]["read_scope"]["claims"]["bordro_ucret"][0]["value"] = f"-500 TL (Net Ücret · {guessed_p})"
                pl_bad = svc._build_final_payload(
                    task_id=str(plx["task_id"]),
                    user_request=q,
                    field_label="Profil",
                    output_format=OUTPUT_FORMAT_PROFILE,
                    requested_field=REQUESTED_FIELD_PROFILE,
                    status="completed",
                    rows=bad_rows,
                )
                assert pl_bad["status"] == "partial"
                assert pl_bad["coverage"]["verified"] is False
                assert pl_bad["coverage"]["profile_complete_count"] == 0
        finally:
            cx.close()
            vmx.close()

    # 3. Aynı ay iki kez yazılmışsa tek farklı ay kuralı geçerli kalmalı -> 2/2, "dosya adından"
    c_dup, vm_dup, _, pl_dup = _run_case("dup_same", "Bordro_2026-01_2026-01.xlsx")
    try:
        assert pl_dup["status"] == "completed"
        assert pl_dup["coverage"]["verified"] is True
        assert pl_dup["coverage"]["profile_complete_count"] == 2
        assert pl_dup.get("warnings") == []
        sec_dd = _person_section(pl_dup["answer_text"], "Deniz Kaya")
        sec_cd = _person_section(pl_dup["answer_text"], "Can Demir")
        assert "-500 TL (Net Ücret · 2026-01 · dosya adından)" in sec_dd and "Liste · Satır 2 (C2, D2)" in sec_dd
        assert "800 EUR (Net Ücret · 2026-01 · dosya adından)" in sec_cd and "Liste · Satır 3 (C3, D3)" in sec_cd
    finally:
        c_dup.close()
        vm_dup.close()

    # 4. İki aylı dosyada yalnız bir kişinin dönemi hücrede açıksa: partial, verified=False, 1/2
    c_mix, vm_mix, cat_mix, pl_mix = _run_case("one_explicit", "Bordro_2026-01_2026-02.xlsx", mode="one_cell_explicit")
    try:
        assert pl_mix["status"] == "partial"
        assert pl_mix["coverage"]["verified"] is False
        assert pl_mix["coverage"]["profile_complete_count"] == 1
        assert pl_mix["coverage"]["profile_gap_count"] == 1
        sec_dm = _person_section(pl_mix["answer_text"], "Deniz Kaya")
        sec_cm = _person_section(pl_mix["answer_text"], "Can Demir")
        assert "Durum:** kısmi kanıt" in sec_dm
        assert "-500 TL (Net Ücret · dönem belirsiz)" in sec_dm and "Liste · Satır 2 (C2, D2)" in sec_dm
        assert "Durum:** kaynakla doğrulandı" in sec_cm
        assert "800 EUR (Net Ücret · 2026-01)" in sec_cm and "Liste · Satır 3 (C3, D3, E3)" in sec_cm

        # Can Demir için açık dönem varken "dönem belirsiz" sahteleştirmesi de reddedilmeli
        svc_m = PersonFieldTableService(catalog=cat_mix, task_registry=TaskRegistryService(cat_mix))
        bad_mix = copy.deepcopy(cat_mix.get_person_field_rows(str(pl_mix["task_id"])))
        bad_mix[1]["read_scope"]["claims"]["bordro_ucret"][0]["value"] = "800 EUR (Net Ücret · dönem belirsiz)"
        pl_mbad = svc_m._build_final_payload(
            task_id=str(pl_mix["task_id"]),
            user_request=q,
            field_label="Profil",
            output_format=OUTPUT_FORMAT_PROFILE,
            requested_field=REQUESTED_FIELD_PROFILE,
            status="completed",
            rows=bad_mix,
        )
        assert pl_mbad["status"] == "partial"
        assert pl_mbad["coverage"]["verified"] is False
        assert pl_mbad["coverage"]["profile_complete_count"] == 0
    finally:
        c_mix.close()
        vm_mix.close()

    # 5. İki aylı dosyada ücret sütunu başlığı dönemi açıklıyorsa sütun başlığı kullanılmalı -> 2/2
    c_hdr, vm_hdr, _, pl_hdr = _run_case("hdr_period", "Bordro_2026-01_2026-02.xlsx", mode="header_period")
    try:
        assert pl_hdr["status"] == "completed"
        assert pl_hdr["coverage"]["verified"] is True
        assert pl_hdr["coverage"]["profile_complete_count"] == 2
        assert pl_hdr.get("warnings") == []
        assert "-500 TL (2026-02 Net Ücret · 2026-02)" in _person_section(pl_hdr["answer_text"], "Deniz Kaya")
        assert "800 EUR (2026-02 Net Ücret · 2026-02)" in _person_section(pl_hdr["answer_text"], "Can Demir")
        assert "dönem belirsiz" not in pl_hdr["answer_text"]
    finally:
        c_hdr.close()
        vm_hdr.close()

