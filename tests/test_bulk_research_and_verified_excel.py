"""Kabul testleri — Kanıtlı toplu arşiv araştırması, kalıcı duraklat/devam et ve hücre doğrulamalı Excel teslimi.

Tüm testler yalnızca geçici `tmp_path` kataloglarında çalışır; canlı 3 GB pilot arşive dokunmaz.
"""

from __future__ import annotations

import io
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
import pytest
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
from services.bulk_excel_writer import (
    build_verified_bulk_excel,
    sanitize_sheet_name,
    verify_bulk_excel_file,
)
from services.bulk_research_service import (
    classify_bulk_research_plan,
    is_bulk_research_request,
)
from tests._mock_model_helpers import build_mock_assistant_response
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

    stream_gemini_api = stream_ollama_api

    def _strip_thinking_trace(self, text: str) -> str:
        return str(text or "")


class _DummyOllama:
    def is_running(self) -> bool:
        return False

    def list_models(self) -> list[str]:
        return []

    def readiness(self) -> dict[str, Any]:
        return {"online": False}


def _build_temp_app(tmp_path: Path, db_name: str = "bulk_test.db") -> tuple[TestClient, MainViewModel, CatalogModel]:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    export_dir.mkdir(parents=True, exist_ok=True)
    desktop_dir.mkdir(parents=True, exist_ok=True)

    main_vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / db_name)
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
    asst.bulk_research_service.work_root = tmp_path / "bulk_runs"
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
    category: FileCategory = FileCategory.PDF,
    health_status: FileHealthStatus = FileHealthStatus.HEALTHY,
) -> int:
    fp = root_dir / file_name
    fp.parent.mkdir(parents=True, exist_ok=True)
    full_txt = "\n\n".join(txt for _, txt in pages)
    fp.write_text(full_txt or "CORRUPT_BINARY", encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=fp.suffix.lower() or ".pdf",
        category=category,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 4, 1, 10, 0, 0).isoformat(),
        sha256=f"sha_{sha_tag}".ljust(64, "0")[:64],
        health_status=health_status,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Test belgesi" if health_status == FileHealthStatus.HEALTHY else "Bozuk / okunamayan PDF",
        page_or_sheet_count=len(pages),
    )
    chunks: list[ExtractedChunk] = []
    cursor = 0
    if health_status == FileHealthStatus.HEALTHY:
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
    return doc_id


def _seed_excel_doc(
    catalog: CatalogModel,
    root_dir: Path,
    *,
    file_name: str,
    sheet_name: str,
    rows: list[list[tuple[str, str]]],
    sha_tag: str,
) -> int:
    fp = root_dir / file_name
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text("xlsx_placeholder", encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fp),
        name=file_name,
        extension=".xlsx",
        category=FileCategory.EXCEL,
        size_bytes=fp.stat().st_size,
        modified_at=datetime(2026, 4, 2, 11, 0, 0).isoformat(),
        sha256=f"sha_{sha_tag}".ljust(64, "0")[:64],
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
    return catalog.upsert_document(rec, [], cells)


def _synth_person_name(index: int) -> str:
    """Rakam içermeyen, sentetik fakat geçerli iki kelimeli Türkçe kişi adı üretir."""
    first_names = ("Deniz", "Emre", "Caner", "Burcu", "Merve", "Serkan", "Kaan", "Pınar", "Tolga", "Selma")
    last_letters = "ABCDEFGHJKLMNPRSTUVYZ"
    f = first_names[index % len(first_names)]
    c1 = last_letters[(index // len(first_names)) % len(last_letters)]
    c2 = last_letters[index % len(last_letters)]
    return f"{f} Kaya{c1}{c2.lower()}"


# ---------------------------------------------------------------------------
# 1. >50 belge ölçeği + son belgedeki benzersiz kayıt + tüm 9 İSG uç durumu
# ---------------------------------------------------------------------------


def test_bulk_isg_scale_over_50_docs_and_all_edge_cases_with_verified_xlsx(tmp_path: Path) -> None:
    client, main_vm, catalog = _build_temp_app(tmp_path)
    arch = tmp_path / "archive"

    # 66 ayrı İSG belgesi (>50 sınırı testi); 1. belgede Ahmet Demirci, 66. belgede Zeynep Karahan
    for i in range(1, 67):
        proj = "Kuzey Marmara Otoyolu" if i % 2 == 1 else "RAMS Ayazağa"
        if i == 1:
            person_line = "Katılımcı: Ahmet Demirci | Eğitim Durumu: İSG Temel Eğitimi Tamamlandı | İmza: İmzalı | Tarih: 12.01.2026"
        elif i == 66:
            person_line = "Katılımcı: Zeynep Karahan | Eğitim Durumu: Yüksekte Çalışma Eğitimi Tamamlandı | İmza: İmzalı | Tarih: 28.03.2026"
        else:
            person_line = f"Katılımcı: {_synth_person_name(i)} | Eğitim Durumu: İSG Eğitimi Tamamlandı | İmza: İmzalı | Tarih: 15.02.2026"
        _seed_text_doc(
            catalog,
            arch,
            file_name=f"ISG_Egitim_Katilim_{i:03d}.pdf",
            pages=[
                (
                    1,
                    f"Proje: {proj}\nFirma: İstanbulzemin Mühendislik\n"
                    f"İSG Eğitim Katılım Tutanağı\n{person_line}",
                )
            ],
            sha_tag=f"isg_{i:03d}",
        )

    # Uç durum A: Aynı kişi ("Elif Arslan") 2 farklı eğitim kaydı -> 1 Veriler satırı + 2 Olaylar satırı
    _seed_text_doc(
        catalog,
        arch,
        file_name="ISG_Egitim_Elif_1.pdf",
        pages=[
            (
                1,
                "Proje: Kuzey Marmara Otoyolu\nİSG Eğitim Tutanağı\n"
                "Katılımcı: Elif Arslan | Eğitim: Temel İSG Eğitimi | Durum: Eğitim Tamamlandı | İmza: İmzalı | Tarih: 10.01.2026 | Rev.0",
            )
        ],
        sha_tag="elif_1",
    )
    _seed_text_doc(
        catalog,
        arch,
        file_name="ISG_Egitim_Elif_2_Rev1.pdf",
        pages=[
            (
                1,
                "Proje: Kuzey Marmara Otoyolu\nİSG Eğitim Tutanağı Rev.1\n"
                "Katılımcı: Elif Arslan | Eğitim: Yangın ve Acil Durum Eğitimi | Durum: Eğitim Tamamlandı | İmza: İmzalı | Tarih: 20.03.2026 | Rev.1",
            )
        ],
        sha_tag="elif_2",
    )

    # Uç durum B: İki adaş ("Ahmet Yılmaz") iki farklı projede -> ayrı satır olarak korunmalı
    _seed_excel_doc(
        catalog,
        arch,
        file_name="ISG_Katilim_Adas_Projeler.xlsx",
        sheet_name="Katılımcılar",
        rows=[
            [
                ("Ad Soyad", "Ahmet Yılmaz"),
                ("Rol", "Katılımcı"),
                ("Proje", "Kuzey Marmara Otoyolu"),
                ("Durum", "Eğitim Tamamlandı"),
                ("İmza", "İmzalı"),
                ("Tarih", "05.02.2026"),
            ],
            [
                ("Ad Soyad", "Ahmet Yılmaz"),
                ("Rol", "Katılımcı"),
                ("Proje", "RAMS Ayazağa"),
                ("Durum", "Eğitim Tamamlandı"),
                ("İmza", "İmzalı"),
                ("Tarih", "14.02.2026"),
            ],
            # Uç durum C: Yalnızca eğitmen -> Veriler'den hariç tutulmalı, Eksikler'de gösterilmeli
            [
                ("Ad Soyad", "Hakan Güler"),
                ("Rol", "Eğitmen"),
                ("Proje", "RAMS Ayazağa"),
                ("Durum", "Eğitim Tamamlandı"),
                ("İmza", "İmzalı"),
                ("Tarih", "14.02.2026"),
            ],
        ],
        sha_tag="adas_excel",
    )

    # Uç durum D: Boş şablon / örnek form -> hariç tutulmalı
    _seed_text_doc(
        catalog,
        arch,
        file_name="Ornek_ISG_Katilim_Formu_Sablonu.pdf",
        pages=[(1, "Örnek İSG Eğitim Katılım Formu Şablonu\nKatılımcı: Örnek Personel | İmza: İmzalı | Tarih: 01.01.2026")],
        sha_tag="template_1",
    )

    # Uç durum E: Yalnızca SGK işe giriş bildirgesi (İSG eğitimi yok) -> eğitim listesine girmemeli
    _seed_text_doc(
        catalog,
        arch,
        file_name="SGK_Ise_Giris_Burak_Kaya.pdf",
        pages=[(1, "SGK İşe Giriş Bildirgesi\nProje: RAMS Ayazağa\nAd Soyad: Burak Kaya\nİşe Giriş Tarihi: 03.02.2026")],
        sha_tag="sgk_only",
    )

    # Uç durum F: İmzasız eğitim formu -> "Eğitim Tamamlandı" olarak işaretlenmemeli / Eksikler'de kalmalı
    _seed_text_doc(
        catalog,
        arch,
        file_name="ISG_Egitim_Imzasiz_Murat_Cetin.pdf",
        pages=[
            (
                1,
                "Proje: RAMS Ayazağa\nİSG Eğitim Tutanağı\n"
                "Katılımcı: Murat Çetin | İmza: İmzasız (İmza yok) | Tarih: 11.03.2026",
            )
        ],
        sha_tag="unsigned_1",
    )

    # Uç durum G: Bozuk / okunamayan PDF -> Eksikler sayfasında ve unreadable_doc_count'ta sayılmalı
    _seed_text_doc(
        catalog,
        arch,
        file_name="Bozuk_ISG_Tutanagi.pdf",
        pages=[],
        sha_tag="corrupt_1",
        health_status=FileHealthStatus.CORRUPTED,
    )

    # İlgisiz belgeler (kapsama girmemeli)
    for j in range(1, 10):
        _seed_text_doc(
            catalog,
            arch,
            file_name=f"Beton_Fatura_{j:02d}.pdf",
            pages=[(1, f"Fatura No: FT-{j:03d} | Tutar: {1000 * j} TL | Hazır Beton Teslimatı")],
            sha_tag=f"unrelated_{j}",
        )

    prompt = "Tüm projelerde İSG eğitimini tamamlayan tüm kişileri belgelere dayanarak listele ve Excel olarak kaydet."
    resp = client.post(
        "/api/assistant/stream",
        json={"question": prompt, "session_id": "sess_bulk_isg_1"},
    )
    assert resp.status_code == 200
    payload = _extract_done_payload(resp.text)
    assert payload["status"] == "completed"
    assert payload["provider_used"] == "bulk_research_pipeline"

    ds_summary = payload["coverage"]["dataset_summary"]
    # 50 belge sınırını aşmalı
    assert ds_summary["candidate_docs_total"] >= 70
    assert ds_summary["scanned_docs"] >= 70
    assert ds_summary["unreadable_doc_count"] >= 1

    # Excel indir ve openpyxl ile oku
    exports = payload["file_exports"]
    assert len(exports) == 1
    dl = client.get(exports[0]["download_url"])
    assert dl.status_code == 200

    wb = openpyxl.load_workbook(io.BytesIO(dl.content), data_only=False)
    try:
        assert "Özet" in wb.sheetnames
        assert "Veriler" in wb.sheetnames
        assert "Olaylar" in wb.sheetnames
        assert "Kaynaklar" in wb.sheetnames
        assert "Eksikler" in wb.sheetnames
        for sname in wb.sheetnames:
            assert len(sname) <= 31

        ws_veriler = wb["Veriler"]
        assert list(ws_veriler.merged_cells.ranges) == []
        headers = [ws_veriler.cell(row=1, column=c).value for c in range(1, ws_veriler.max_column + 1)]
        name_col = headers.index("Ad Soyad") + 1
        proj_col = headers.index("Proje / Şantiye") + 1
        event_cnt_col = headers.index("Olay Sayısı") + 1
        status_col = headers.index("Doğrulanan Durum") + 1

        veriler_rows = [
            {
                "name": ws_veriler.cell(row=r, column=name_col).value,
                "project": ws_veriler.cell(row=r, column=proj_col).value,
                "event_count": ws_veriler.cell(row=r, column=event_cnt_col).value,
                "status": ws_veriler.cell(row=r, column=status_col).value,
            }
            for r in range(2, ws_veriler.max_row + 1)
        ]
        veriler_names = [r["name"] for r in veriler_rows]

        # İlk ve 66. belgedeki benzersiz kişiler bulunmalı
        assert "Ahmet Demirci" in veriler_names
        assert "Zeynep Karahan" in veriler_names
        # İki proje de yer almalı (tek projeye daraltma yok)
        projects_found = {str(r["project"]) for r in veriler_rows if r["project"]}
        assert "Kuzey Marmara Otoyolu" in projects_found
        assert "RAMS Ayazağa" in projects_found

        # İki adaş Ahmet Yılmaz ayrı satırlar halinde kalmalı
        ahmet_yilmaz_rows = [r for r in veriler_rows if r["name"] == "Ahmet Yılmaz"]
        assert len(ahmet_yilmaz_rows) == 2
        assert {str(r["project"]) for r in ahmet_yilmaz_rows} == {"Kuzey Marmara Otoyolu", "RAMS Ayazağa"}

        # Elif Arslan Veriler'de 1 satır, Olaylar'da 2 satır (son revizyon tercihli)
        elif_rows = [r for r in veriler_rows if r["name"] == "Elif Arslan"]
        assert len(elif_rows) == 1
        assert int(str(elif_rows[0]["event_count"] or 0)) == 2
        ws_events = wb["Olaylar"]
        ev_headers = [ws_events.cell(row=1, column=c).value for c in range(1, ws_events.max_column + 1)]
        ev_name_col = ev_headers.index("Ad Soyad") + 1
        elif_events = [
            r for r in range(2, ws_events.max_row + 1)
            if ws_events.cell(row=r, column=ev_name_col).value == "Elif Arslan"
        ]
        assert len(elif_events) == 2

        # Hariç tutulması gerekenler Veriler'de OLMAMALI, Eksikler'de OLMALI
        assert "Hakan Güler" not in veriler_names
        assert "Örnek Personel" not in veriler_names
        assert "Burak Kaya" not in veriler_names
        assert "Murat Çetin" not in veriler_names

        ws_eksikler = wb["Eksikler"]
        eksik_blob = "\n".join(
            str(ws_eksikler.cell(row=r, column=c).value or "")
            for r in range(2, ws_eksikler.max_row + 1)
            for c in range(1, ws_eksikler.max_column + 1)
        )
        assert "Bozuk_ISG_Tutanagi.pdf" in eksik_blob
        assert "Murat Çetin" in eksik_blob
        assert "Hakan Güler" in eksik_blob

        # Sohbet özeti ile Excel satır sayısı birebir aynı olmalı ve eğitim ölçütü uygulanmalı
        assert f"{len(veriler_rows)} benzersiz" in payload["answer_text"]
        assert f"{len(veriler_rows)} ana satır" in payload["answer_text"]
        assert "Yalnızca imzalı İSG eğitim katılımı belgelenen kişiler" in payload["answer_text"]
        assert len(veriler_rows) == ds_summary["verified_entity_count"]
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# 2. Yarıda kesme + uygulama yeniden başlatma + kaldığı yerden devam + çift-devam koruması
# ---------------------------------------------------------------------------


def test_bulk_interrupt_restart_and_idempotent_resume(tmp_path: Path) -> None:
    _, main_vm1, catalog1 = _build_temp_app(tmp_path, db_name="resume_restart.db")
    arch = tmp_path / "archive"
    for i in range(1, 36):
        _seed_text_doc(
            catalog1,
            arch,
            file_name=f"ISG_Resume_{i:03d}.pdf",
            pages=[
                (
                    1,
                    f"Proje: Marmara Sahası\nİSG Eğitim Tutanağı\n"
                    f"Katılımcı: {_synth_person_name(i)} | Durum: Eğitim Tamamlandı | İmza: İmzalı | Tarih: 18.03.2026",
                )
            ],
            sha_tag=f"res_{i:03d}",
        )

    bulk1 = main_vm1.query_vm.assistant_service.bulk_research_service
    evs_part = list(
        bulk1.stream_execute(
            question="Tüm projelerdeki İSG eğitimini tamamlayan kişileri listele ve Excel olarak kaydet.",
            session_id="sess_resume_1",
            pause_after_docs=15,
        )
    )
    part_statuses = [e for e in evs_part if e.get("type") == "status"]
    assert any(e.get("stage") == "search" for e in part_statuses)
    assert any(e.get("stage") == "read" and isinstance(e.get("phase_timings_ms"), dict) for e in part_statuses)
    part_done = [e["payload"] for e in evs_part if e.get("type") == "done"][-1]
    assert part_done["status"] == "partial"
    task_id = part_done["task_id"]
    assert part_done["coverage"]["resumable_bulk_task_id"] == task_id
    assert part_done["coverage"]["scanned_docs"] == 15
    assert part_done["coverage"]["elapsed_ms"] > 0
    assert {"archive_search", "document_read"} <= set(part_done["coverage"]["phase_timings_ms"])
    assert part_done["file_exports"] == []
    catalog1.close()

    # Uygulama yeniden başlatıldı: aynı SQLite DB ile sıfırdan MainViewModel + FastAPI TestClient
    client2, main_vm2, catalog2 = _build_temp_app(tmp_path, db_name="resume_restart.db")
    res_resume = client2.post(f"/api/bulk-research/{task_id}/resume", json={"save_to_desktop": False})
    assert res_resume.status_code == 200
    resume_events = [json.loads(line) for line in res_resume.text.splitlines() if line.strip()]
    resume_statuses = [e for e in resume_events if e.get("type") == "status"]
    assert {"read", "calculate", "validate", "produce"} <= {e.get("stage") for e in resume_statuses}
    assert all(isinstance(e.get("phase_timings_ms"), dict) for e in resume_statuses)
    done2 = _extract_done_payload(res_resume.text)
    assert done2["status"] == "completed"
    assert done2["coverage"]["dataset_summary"]["scanned_docs"] == 35
    assert done2["coverage"]["dataset_summary"]["verified_entity_count"] == 35
    assert done2["coverage"]["elapsed_ms"] > 0
    assert {"document_read", "verification", "answer_generation"} <= set(done2["coverage"]["phase_timings_ms"])
    assert len(done2["file_exports"]) == 1

    # İdempotent çift-devam: kanıt satırı veya dosya çoğalması olmamalı
    ev_count_after_first = len(catalog2.list_bulk_evidence_records(task_id))
    res_resume_again = client2.post(f"/api/bulk-research/{task_id}/resume", json={"save_to_desktop": False})
    assert res_resume_again.status_code == 200
    done3 = _extract_done_payload(res_resume_again.text)
    assert done3.get("idempotent_replay") is True
    assert len(catalog2.list_bulk_evidence_records(task_id)) == ev_count_after_first

    dl = client2.get(done2["file_exports"][0]["download_url"])
    assert dl.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(dl.content))
    try:
        assert wb["Veriler"].max_row - 1 == 35
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# 3. Excel adımında hata enjeksiyonu -> kaynak taraması tekrarsız yalnız Excel kurtarma
# ---------------------------------------------------------------------------


def test_bulk_excel_failure_recovery_without_rescanning(tmp_path: Path) -> None:
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="excel_fail.db")
    arch = tmp_path / "archive"
    for i in range(1, 12):
        _seed_text_doc(
            catalog,
            arch,
            file_name=f"ISG_ExFail_{i:02d}.pdf",
            pages=[
                (
                    1,
                    f"Proje: Kuzey Şantiyesi\nİSG Eğitim Tutanağı\n"
                    f"Katılımcı: {_synth_person_name(i)} | Durum: Eğitim Tamamlandı | İmza: İmzalı | Tarih: 22.02.2026",
                )
            ],
            sha_tag=f"exf_{i:02d}",
        )

    bulk = main_vm.query_vm.assistant_service.bulk_research_service
    evs = list(
        bulk.stream_execute(
            question="İSG eğitimini tamamlayan tüm kişileri listele ve Excel olarak kaydet.",
            session_id="sess_exf",
            fail_excel_step=True,
        )
    )
    done_fail = [e["payload"] for e in evs if e.get("type") == "done"][-1]
    assert done_fail["status"] == "partial"
    assert done_fail["file_exports"] == []
    assert any("Araştırma hazır, Excel üretilemedi" in w for w in done_fail["warnings"])
    assert {"archive_search", "document_read", "verification", "answer_generation"} <= set(done_fail["coverage"]["phase_timings_ms"])
    assert list((tmp_path / "exports").glob("*.xlsx")) == []

    task_id = done_fail["task_id"]
    plan_mid = catalog.get_bulk_research_plan(task_id)
    assert plan_mid is not None and plan_mid["phase"] == "export_failed"

    # Yeniden dene sırasında belge okuma metodu HİÇ çağrılmamalı!
    def _must_not_scan(*args, **kwargs):
        raise AssertionError("export_failed durumunda belge taraması tekrarlanmamalı!")

    bulk._process_single_queued_document = _must_not_scan  # type: ignore[method-assign]
    res_retry = client.post(f"/api/bulk-research/{task_id}/resume", json={"save_to_desktop": False})
    assert res_retry.status_code == 200
    done_ok = _extract_done_payload(res_retry.text)
    assert done_ok["status"] == "completed"
    assert "answer_generation" in done_ok["coverage"]["phase_timings_ms"]
    assert len(done_ok["file_exports"]) == 1

    # Ayrıca sohbetten "Excel İndir" (/api/export/excel) doğrudan kalıcı veri kümesini kullanmalı
    dl_via_button = client.post(
        "/api/export/excel",
        json={"title": "İSG Raporu", "task_id": task_id, "coverage": done_ok["coverage"]},
    )
    assert dl_via_button.status_code == 200
    assert dl_via_button.json()["download_url"].startswith("/api/export/file/")


# ---------------------------------------------------------------------------
# 4. Hücre doğrulama ve uydurma/etiket reddi (Anti-fabrication Excel gate)
# ---------------------------------------------------------------------------


def test_bulk_excel_writer_rejects_ungrounded_status_and_placeholders(tmp_path: Path) -> None:
    out_fp = tmp_path / "unverified.xlsx"
    cols = [
        {"key": "display_name", "label": "Ad Soyad"},
        {"key": "project", "label": "Proje / Şantiye"},
        {"key": "status", "label": "Durum"},
        {"key": "source_doc", "label": "Kaynak Belge"},
        {"key": "source_location", "label": "Kanıt Konumu"},
    ]
    bad_dataset: dict[str, Any] = {
        "columns": cols,
        "verified_rows": [
            {
                "candidate_key": "k1",
                "display_name": "Deneme Kişi",
                "status_value": "Eğitim Tamamlandı",
                "values": {
                    "display_name": "Deneme Kişi",
                    "project": "RAMS",
                    "status": "Eğitim Tamamlandı",
                    "source_doc": "sahte.pdf",
                    "source_location": "Sayfa 1",
                },
                "evidence": [],  # Kanıt yokken tamamlandı iddiası!
            }
        ],
        "event_columns": [],
        "event_rows": [],
        "sources": [],
        "issues": [],
        "summary": {
            "title": "Test Uydurma Reddi",
            "task_id": "t_bad_1",
            "total_accessible_docs": 1,
            "scanned_docs": 1,
            "unreadable_doc_count": 0,
            "inspected_records": 1,
            "verified_entity_count": 1,
            "verified_event_count": 0,
            "issue_record_count": 0,
            "re_search_count": 0,
            "dataset_version": "v1",
        },
    }
    with pytest.raises(ValueError):
        build_verified_bulk_excel(out_fp, dataset=bad_dataset)
    assert not out_fp.exists()

    # İmzasız eğitim kanıtı varken "İSG Eğitimi Tamamlandı" yazmaya çalışmak da reddedilmeli
    bad_dataset["verified_rows"][0]["evidence"] = [
        {
            "doc_id": 1,
            "file_name": "imzasiz.pdf",
            "location_label": "Sayfa 1",
            "is_signed": False,
            "fact_type": "isg_training",
            "fact_value": "İSG Eğitimi",
            "excerpt": "Katılımcı: Deneme Kişi | İmzasız",
        }
    ]
    with pytest.raises(ValueError):
        build_verified_bulk_excel(out_fp, dataset=bad_dataset)
    assert not out_fp.exists()

    # Yer tutucu metin de reddedilmeli
    bad_dataset["verified_rows"][0]["status_value"] = "Kayıtlı"
    bad_dataset["verified_rows"][0]["values"]["status"] = "Gerçek Veri Yok - Örnek Şablon"
    with pytest.raises(ValueError):
        build_verified_bulk_excel(out_fp, dataset=bad_dataset)
    assert not out_fp.exists()

    # Sayfa adı 31 karakter ve benzersizlik garantisi
    seen: set[str] = set()
    s1 = sanitize_sheet_name("Çok Uzun Proje/Sayfa Adı: [2026] *Deneme?", seen)
    s2 = sanitize_sheet_name("Çok Uzun Proje/Sayfa Adı: [2026] *Deneme?", seen)
    assert len(s1) <= 31 and len(s2) <= 31 and s1 != s2

    # Formül enjeksiyonu güvenli metin olarak kaçırılmalı ve verify_bulk_excel_file geçmeli
    good_fp = tmp_path / "safe.xlsx"
    good_ds = dict(bad_dataset)
    good_ds["verified_rows"] = [
        {
            "candidate_key": "k2",
            "display_name": "=CMD|'/C calc'!A0",
            "status_value": "Kayıtlı",
            "values": {
                "display_name": "=CMD|'/C calc'!A0",
                "project": "RAMS",
                "status": "Kayıtlı",
                "source_doc": "gercek.pdf",
                "source_location": "Sayfa 1",
            },
            "evidence": [
                {
                    "doc_id": 1,
                    "file_name": "gercek.pdf",
                    "location_label": "Sayfa 1",
                    "is_signed": True,
                    "fact_type": "isg_roster",
                    "fact_value": "Kayıtlı",
                    "excerpt": "İSG Personel Kaydı",
                }
            ],
        }
    ]
    build_verified_bulk_excel(good_fp, dataset=good_ds)
    verify = verify_bulk_excel_file(good_fp, dataset=good_ds)
    assert verify["valid"] is True


# ---------------------------------------------------------------------------
# 5. Eşzamanlı görev yalıtımı
# ---------------------------------------------------------------------------


def test_bulk_concurrent_tasks_isolated(tmp_path: Path) -> None:
    _, main_vm, catalog = _build_temp_app(tmp_path, db_name="concurrent.db")
    arch = tmp_path / "archive"
    _seed_text_doc(
        catalog,
        arch,
        file_name="ISG_Conc_Personel.pdf",
        pages=[
            (
                1,
                "Proje: Saha-A\nİSG Eğitim Tutanağı\n"
                "Katılımcı: Kemal Aydın | Durum: Eğitim Tamamlandı | İmza: İmzalı | Tarih: 02.02.2026",
            )
        ],
        sha_tag="conc_isg",
    )
    _seed_text_doc(
        catalog,
        arch,
        file_name="Kalibrasyon_Conc_Cihaz.pdf",
        pages=[
            (
                1,
                "Proje: Saha-B\nKalibrasyon Sertifikası\n"
                "Cihaz: Lazer Nivelman NL-9 | Seri No: LN-9988 | Kalibrasyon Tarihi: 05.03.2026 | Geçerlilik: 05.03.2027 | Rev.0",
            )
        ],
        sha_tag="conc_kal",
    )

    bulk = main_vm.query_vm.assistant_service.bulk_research_service
    barrier = threading.Barrier(2)
    results: dict[str, dict[str, Any]] = {}

    def _run(key: str, q: str, sid: str) -> None:
        barrier.wait(timeout=5)
        evs = list(bulk.stream_execute(question=q, session_id=sid))
        results[key] = [e["payload"] for e in evs if e.get("type") == "done"][-1]

    t1 = threading.Thread(
        target=_run,
        args=("isg", "Tüm projelerde İSG eğitimini tamamlayan kişileri listele ve Excel olarak kaydet", "s_c1"),
    )
    t2 = threading.Thread(
        target=_run,
        args=("kal", "Tüm projelerdeki kalibrasyon belgelerini listele ve Excel olarak kaydet", "s_c2"),
    )
    t1.start()
    t2.start()
    t1.join(timeout=20)
    t2.join(timeout=20)

    assert results["isg"]["status"] == "completed"
    assert results["kal"]["status"] == "completed"
    assert results["isg"]["task_id"] != results["kal"]["task_id"]

    wb1 = openpyxl.load_workbook(results["isg"]["file_exports"][0]["file_path"])
    wb2 = openpyxl.load_workbook(results["kal"]["file_exports"][0]["file_path"])
    try:
        v1 = "\n".join(
            str(wb1["Veriler"].cell(row=r, column=c).value or "")
            for r in range(2, wb1["Veriler"].max_row + 1)
            for c in range(1, wb1["Veriler"].max_column + 1)
        )
        v2 = "\n".join(
            str(wb2["Veriler"].cell(row=r, column=c).value or "")
            for r in range(2, wb2["Veriler"].max_row + 1)
            for c in range(1, wb2["Veriler"].max_column + 1)
        )
        assert "Kemal Aydın" in v1 and "Lazer Nivelman" not in v1
        assert "Lazer Nivelman NL-9" in v2 and "Kemal Aydın" not in v2
    finally:
        wb1.close()
        wb2.close()


# ---------------------------------------------------------------------------
# 6. İkinci alan senaryosu (Kalibrasyon belgeleri) + Belirsizlik kartı + Regresyon yokluğu
# ---------------------------------------------------------------------------


def test_bulk_second_domain_calibration_and_ambiguity_card_and_non_regression(tmp_path: Path) -> None:
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="kal_ambig.db")
    arch = tmp_path / "archive"

    # İkinci alan: iki proje + iki revizyonlu kalibrasyon sertifikaları
    _seed_text_doc(
        catalog,
        arch,
        file_name="Kalibrasyon_Pres_Rev0.pdf",
        pages=[
            (
                1,
                "Proje: Sabiha Gökçen Metro\nKalibrasyon Sertifikası Rev.0\n"
                "Cihaz: Beton Test Presi BP-200 | Seri No: BP-200-01 | Kalibrasyon Tarihi: 10.01.2025 | Geçerlilik Tarihi: 10.01.2026 | Firma: TÜV Kalibrasyon | Durum: Geçerli",
            )
        ],
        sha_tag="kal_r0",
    )
    _seed_text_doc(
        catalog,
        arch,
        file_name="Kalibrasyon_Pres_Rev1.pdf",
        pages=[
            (
                1,
                "Proje: Sabiha Gökçen Metro\nKalibrasyon Sertifikası Rev.1\n"
                "Cihaz: Beton Test Presi BP-200 | Seri No: BP-200-01 | Kalibrasyon Tarihi: 15.01.2026 | Geçerlilik Tarihi: 15.01.2027 | Firma: TÜV Kalibrasyon | Durum: Geçerli",
            )
        ],
        sha_tag="kal_r1",
    )
    _seed_excel_doc(
        catalog,
        arch,
        file_name="Kalibrasyon_Listesi_Ankara.xlsx",
        sheet_name="Cihazlar",
        rows=[
            [
                ("Cihaz Adı", "Sondaj Tork Ölçer TK-50"),
                ("Seri No", "TK-50-88"),
                ("Proje", "Ankara Gar Sahası"),
                ("Firma", "Mettler Lab"),
                ("Kalibrasyon Tarihi", "01.03.2026"),
                ("Geçerlilik Tarihi", "01.03.2027"),
                ("Revizyon", "Rev.0"),
            ]
        ],
        sha_tag="kal_ank",
    )
    # İSG belgesi de ekleyelim
    _seed_text_doc(
        catalog,
        arch,
        file_name="ISG_Ambig_Personel.pdf",
        pages=[
            (
                1,
                "Proje: Ankara Gar Sahası\nİSG Eğitim Tutanağı\n"
                "Katılımcı: Selin Korkmaz | Durum: Eğitim Tamamlandı | İmza: İmzalı | Tarih: 19.02.2026",
            )
        ],
        sha_tag="isg_ambig",
    )

    # 1) Kalibrasyon toplu listeleme -> soru kartı OLMADAN doğrudan Excel üretmeli
    res_kal = client.post(
        "/api/assistant/stream",
        json={
            "question": "Tüm projelerdeki kalibrasyon belgelerini listele ve Excel olarak kaydet.",
            "session_id": "sess_kal_1",
        },
    )
    assert res_kal.status_code == 200
    p_kal = _extract_done_payload(res_kal.text)
    assert p_kal["status"] == "completed"
    assert not p_kal.get("interactive_cards")
    dl_kal = client.get(p_kal["file_exports"][0]["download_url"])
    assert dl_kal.status_code == 200
    wb_kal = openpyxl.load_workbook(io.BytesIO(dl_kal.content))
    try:
        ws = wb_kal["Veriler"]
        assert ws.max_row - 1 == 2  # Beton Test Presi (Rev.1 tercihli 1 satır) + Sondaj Tork Ölçer
        v_txt = "\n".join(
            str(ws.cell(row=r, column=c).value or "")
            for r in range(2, ws.max_row + 1)
            for c in range(1, ws.max_column + 1)
        )
        assert "BP-200-01" in v_txt
        assert "15.01.2027" in v_txt
        assert "TK-50-88" in v_txt
    finally:
        wb_kal.close()

    # 2) Belirsiz kapsamlı İSG isteği -> TEK bir bulk_scope soru kartı açmalı, cevaplanınca Excel vermeli
    res_ambig = client.post(
        "/api/assistant/stream",
        json={
            "question": "Bana İSG için kayıtlı kişileri listele ve Excel olarak kaydet.",
            "session_id": "sess_ambig_1",
        },
    )
    assert res_ambig.status_code == 200
    p_ambig = _extract_done_payload(res_ambig.text)
    assert p_ambig["status"] == "needs_clarification"
    cards = p_ambig.get("interactive_cards") or []
    assert len(cards) == 1
    assert cards[0]["field_id"] == "bulk_scope"

    ans_card = client.post(
        f"/api/official-documents/{cards[0]['document_id']}/questions/{cards[0]['question_id']}/answer",
        json={"selected_option_id": "scope:training_completed", "action": "select"},
    )
    assert ans_card.status_code == 200
    ans_json = ans_card.json()
    assert ans_json["completed"] is True
    assert len(ans_json["file_exports"]) == 1

    # 3) GET /api/tasks/{task_id} ve GET /api/bulk-research/{task_id} ilerleme özetini döndürmeli
    bulk_tid = ans_json["task_id"]
    task_resp = client.get(f"/api/tasks/{bulk_tid}")
    assert task_resp.status_code == 200
    assert task_resp.json()["bulk_progress"]["status"] == "completed"
    bulk_resp = client.get(f"/api/bulk-research/{bulk_tid}")
    assert bulk_resp.status_code == 200
    assert bulk_resp.json()["dataset_summary"]["verified_entity_count"] >= 1

    # 4) Normal tekil arama isteği toplu yola sapmamalı
    assert is_bulk_research_request("Ankara Gar Sahası İSG belgesini bul ve özetle") is False
    assert is_bulk_research_request("Nuri Şahin adına atama yazısı yaz pdf yap") is False
    plan_kal = classify_bulk_research_plan("Tüm projelerdeki kalibrasyon belgelerini listele ve Excel olarak kaydet")
    assert plan_kal["entity_type"] == "calibration"
    assert plan_kal["needs_clarification"] is False
