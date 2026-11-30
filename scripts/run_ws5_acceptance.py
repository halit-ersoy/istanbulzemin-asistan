r"""İstanbulzemin AI — WS5 (İndirilen PDF ve Excel Doğrulama) Kabul Koşucusu.

Kullanım:
  .\.venv\Scripts\python.exe -u scripts\run_ws5_acceptance.py
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

from fastapi.testclient import TestClient
import openpyxl
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.settings_model import archive_roots, resolve_runtime_profile
from scripts.run_ws2_ws3_acceptance import ensure_local_ollama
from services.pdf_export_service import inspect_pdf_visual_layout
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


WS5_OUT = ROOT / "reports" / "accept_ws5_downloaded_exports_2026-11-20.json"
WS5_RENDER_DIR = ROOT / "reports" / "ws5_rendered_pdf"
WS5_PDF_PATH = ROOT / "reports" / "ws5_downloaded_report.pdf"
WS5_XLSX_PATH = ROOT / "reports" / "ws5_downloaded_report.xlsx"


def main() -> int:
    prof = resolve_runtime_profile()
    with ensure_local_ollama(), tempfile.TemporaryDirectory(prefix="ws5_accept_") as td:
        td_path = Path(td)
        tmp_db = td_path / "pilot_ws5_copy.db"
        tmp_qd = td_path / "pilot_ws5_copy.qdrant"
        shutil.copy2(prof["db_path"], tmp_db)
        shutil.copytree(prof["qdrant_path"], tmp_qd)

        tmp_cfg = td_path / "ws5_profile.json"
        tmp_cfg.write_text(
            json.dumps(
                {
                    "active_profile": "ws5_pilot_copy",
                    "profiles": {
                        "ws5_pilot_copy": {
                            "db_path": str(tmp_db),
                            "qdrant_path": str(tmp_qd),
                            "collection_name": prof["collection_name"],
                            "embedding_model": prof["embedding_model"],
                            "query_format": prof.get("query_format"),
                            "document_format": prof.get("document_format"),
                            "expected_dim": prof.get("expected_dim") or 768,
                            "model_digest": prof.get("model_digest"),
                        }
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        old_env_prof = os.environ.get("ISTANBULZEMIN_PROFILE_PATH")
        os.environ["ISTANBULZEMIN_PROFILE_PATH"] = str(tmp_cfg)
        try:
            vm = MainViewModel(
                allowed_roots=archive_roots(),
                db_path=tmp_db,
                qdrant_path=tmp_qd,
                collection_name=prof["collection_name"],
                embedding_model=prof["embedding_model"],
                profile_name="ws5_pilot_copy",
            )
        finally:
            if old_env_prof is None:
                os.environ.pop("ISTANBULZEMIN_PROFILE_PATH", None)
            else:
                os.environ["ISTANBULZEMIN_PROFILE_PATH"] = old_env_prof
        export_dir = td_path / "exports"
        desktop_dir = td_path / "desktop"
        export_dir.mkdir(parents=True, exist_ok=True)
        desktop_dir.mkdir(parents=True, exist_ok=True)
        vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
        vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        vm.query_vm.assistant_service.python_executor.export_dir = export_dir
        vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        try:
            app = create_app(vm)
            client = TestClient(app)

            # 1) Normal arayüz akışı: /api/chats -> /api/query (U005 fatura sorusu - FTS5 + LLM ile doğrulanmış yanıt)
            chat_resp = client.post("/api/chats", json={"title": "WS5 İndirme Doğrulama", "mode": "cloud"})
            assert chat_resp.status_code == 200, chat_resp.text
            session_id = chat_resp.json()["id"]

            q_text = (
                "Bos Dekorasyon tarafından 07-11-2026 tarihinde kesilen ilk e-Arşiv faturasında "
                "(11 Bos dekorasyon 07 11 26 1.pdf) mal hizmet toplam tutarı, KDV tutarı ve "
                "ödenecek toplam tutar kaç TL'dir?"
            )
            q_resp = client.post(
                "/api/query",
                json={"question": q_text, "top_k": 5, "prefer_cloud": True, "session_id": session_id},
            )
            assert q_resp.status_code == 200, q_resp.text
            q_data = q_resp.json()
            cites = q_data.get("citations") or []
            assert len(cites) >= 1, f"Kaynak bulunamadı: {q_data}"
            assert q_data["status"] == "completed", f"Sorgu completed olmadı: {q_data}"

            approved_citations = cites
            first_cite = approved_citations[0]
            expected_sha_prefix = str(first_cite.get("sha256") or "")[:10]
            expected_fname = str(first_cite.get("file_name") or "")

            # 2) Çok sayfalı + >=6 sütunlu geniş tablo + 38 satırlı uzun tablo + Türkçe + negatif tutar PDF
            wide_rows = [
                "| Kalem | Kaynak Belge | Önceki Teklif | Fatura Tutarı | Fark | Doğrulama Durumu |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
                f"| Mal / Hizmet Toplamı | {expected_fname} | 4.250,00 TL | 4.000,00 TL | -250,00 TL | Doğrulandı |",
                f"| Hesaplanan KDV (%20) | {expected_fname} | 850,00 TL | 800,00 TL | -50,00 TL | Doğrulandı |",
                f"| Ödenecek Toplam Tutar | {expected_fname} | 5.100,00 TL | 4.800,00 TL | -300,00 TL | Doğrulandı |",
                "| Ek Revizyon Bedeli (ğüşıöçĞÜŞİÖÇ) | ek_protokol_2026_rev1.pdf | 125.450,50 TL | 0,00 TL | -125.450,50 TL | İncelenen kaynakta bulunamadı |",
            ]
            tall_rows = [
                "| Sıra | Kontrol Kalemi | Birim | Sapma Tutarı |",
                "| :--- | :--- | :--- | :--- |",
            ]
            for i in range(1, 39):
                tall_rows.append(
                    f"| {i:02d} | Saha İmalat Kalemi-{i:02d} (ğüşıöç) | TL | -{1000 + i * 25:,} TL |".replace(",", ".")
                )

            pdf_md = (
                "### Onaylı Sohbet Özeti\n"
                + str(q_data["answer_text"])
                + "\n\n### Geniş Maliyet ve Fark Tablosu\n\n"
                + "\n".join(wide_rows)
                + "\n\n### Çok Sayfalı Saha Kontrol Dökümü\n\n"
                + "\n".join(tall_rows)
            )

            pdf_export_resp = client.post(
                "/api/export/pdf",
                json={
                    "title": "Bos Dekorasyon Fatura ve Saha Sapma Raporu (ğüşıöçĞÜŞİÖÇ)",
                    "project_name": "PRJ-IZ-BOS-2026",
                    "task_id": q_data.get("coverage", {}).get("task_id") or "tsk-ws5-pdf",
                    "version_label": "v1.0",
                    "status": q_data["status"],
                    "warnings": q_data.get("warnings") or [],
                    "coverage": q_data.get("coverage"),
                    "citations": approved_citations,
                    "markdown_text": pdf_md,
                    "methodology": "Kesin Decimal aritmetik ve birebir fatura satırı doğrulaması.",
                    "filters": ["Sadece aktif sürümler", "Belge ID doğrulandı"],
                    "units": ["TL", "%"],
                    "save_to_desktop": True,
                    "enforce_verified": True,
                },
            )
            assert pdf_export_resp.status_code == 200, pdf_export_resp.text
            pdf_meta = pdf_export_resp.json()
            pdf_dl = client.get(pdf_meta["download_url"])
            assert pdf_dl.status_code == 200, f"PDF indirme başarısız: {pdf_dl.status_code}"
            assert len(pdf_dl.content) > 2000

            WS5_PDF_PATH.parent.mkdir(parents=True, exist_ok=True)
            WS5_PDF_PATH.write_bytes(pdf_dl.content)
            pdf_dl_sha = hashlib.sha256(pdf_dl.content).hexdigest()
            assert pdf_dl_sha == pdf_meta["sha256"]

            if WS5_RENDER_DIR.exists():
                shutil.rmtree(WS5_RENDER_DIR)
            WS5_RENDER_DIR.mkdir(parents=True, exist_ok=True)
            visual_pdf = inspect_pdf_visual_layout(WS5_PDF_PATH, render_dir=WS5_RENDER_DIR)

            doc = pymupdf.open(str(WS5_PDF_PATH))
            try:
                page_texts = [p.get_text("text") for p in doc]
                full_pdf_text = "\n".join(page_texts)
            finally:
                doc.close()

            clean_pdf_txt = " ".join(
                full_pdf_text.replace("\u2010", "-").replace("\u200b", "").split()
            )
            pages_with_saha_hdr = sum(1 for pt in page_texts if "Kontrol Kalemi" in pt)
            orientations = sorted({p["orientation"] for p in visual_pdf["pages"]})

            pdf_checks = {
                "http_export_status": pdf_export_resp.status_code,
                "http_download_status": pdf_dl.status_code,
                "sha256_match": pdf_dl_sha == pdf_meta["sha256"],
                "verified_badge": bool(pdf_meta.get("verified_badge")),
                "page_count": visual_pdf["page_count"],
                "orientations": orientations,
                "has_portrait_and_landscape": ("portrait" in orientations and "landscape" in orientations),
                "valid_layout": bool(visual_pdf["valid_layout"]),
                "layout_issues": visual_pdf.get("issues") or [],
                "turkish_chars_preserved": ("ğüşıöçĞÜŞİÖÇ" in clean_pdf_txt),
                "approved_amounts_present": all(a in clean_pdf_txt for a in ("4.000,00", "800,00", "4.800,00", "-125.450,50 TL")),
                "approved_source_present": (expected_fname in clean_pdf_txt) and (expected_sha_prefix in clean_pdf_txt if expected_sha_prefix else True),
                "repeated_table_headers_pages": pages_with_saha_hdr,
                "repeated_table_headers_ok": pages_with_saha_hdr >= 2,
                "rendered_pngs": [str(Path(p).relative_to(ROOT)).replace("\\", "/") for p in visual_pdf["rendered_images"]],
            }

            # 3) 5 sayfalı kurumsal Excel: SUM + % formülleri, baştaki sıfır ('0048105'), Türkçe sayı/tarih biçimi
            xlsx_export_resp = client.post(
                "/api/export/excel",
                json={
                    "title": "Bos Dekorasyon Fatura Hesaplama Raporu",
                    "project_name": "PRJ-IZ-BOS-2026",
                    "task_id": q_data.get("coverage", {}).get("task_id") or "tsk-ws5-xlsx",
                    "version_label": "v1.0",
                    "status": q_data["status"],
                    "currency_or_unit": "TL",
                    "scope_summary": "Onaylı fatura kalemleri ve yüzde dağılımı",
                    "filters": ["Sadece aktif sürümler"],
                    "data_rows": [
                        {
                            "Belge_Kodu": "0048105",
                            "Fatura_Tarihi": "2026-11-07",
                            "item": "Mal / Hizmet Toplamı",
                            "unit": "TL",
                            "value": 4000.0,
                            "multiplier": 1.0,
                            "source_ref": "K-01",
                            "source_detail": f"{expected_fname} · Sayfa 1",
                        },
                        {
                            "Belge_Kodu": "0048106",
                            "Fatura_Tarihi": "2026-11-07",
                            "item": "Hesaplanan KDV (%20)",
                            "unit": "TL",
                            "value": 800.0,
                            "multiplier": 1.0,
                            "source_ref": "K-01",
                            "source_detail": f"{expected_fname} · Sayfa 1",
                        },
                        {
                            "Belge_Kodu": "0048107",
                            "Fatura_Tarihi": "2026-11-07",
                            "item": "Ek Teminat Belirsiz Kalemi",
                            "unit": "TL",
                            "value": None,
                            "source_ref": "K-02",
                            "source_detail": "Kaynakta belirsiz (0 yapılmamalı)",
                        },
                    ],
                    "calculation_specs": [
                        {
                            "item": "KDV Hariç Payı (%)",
                            "source_ref_cell": "=Veriler!D4",
                            "assumption": 4800.0,
                            "formula": "=ROUND((C{ROW}/D{ROW})*100, 2)",
                            "unit": "%",
                            "note": "4000 / 4800 oranı",
                        },
                        {
                            "item": "KDV Payı (%)",
                            "source_ref_cell": "=Veriler!D5",
                            "assumption": 4800.0,
                            "formula": "=ROUND((C{ROW}/D{ROW})*100, 2)",
                            "unit": "%",
                            "note": "800 / 4800 oranı",
                        },
                    ],
                    "citations": approved_citations,
                    "warnings": q_data.get("warnings") or [],
                    "coverage": q_data.get("coverage"),
                    "save_to_desktop": True,
                    "enforce_verified": True,
                },
            )
            assert xlsx_export_resp.status_code == 200, xlsx_export_resp.text
            xlsx_meta = xlsx_export_resp.json()
            xlsx_dl = client.get(xlsx_meta["download_url"])
            assert xlsx_dl.status_code == 200
            assert len(xlsx_dl.content) > 2000

            WS5_XLSX_PATH.write_bytes(xlsx_dl.content)
            xlsx_dl_sha = hashlib.sha256(xlsx_dl.content).hexdigest()
            assert xlsx_dl_sha == xlsx_meta["sha256"]

            wb_f = openpyxl.load_workbook(WS5_XLSX_PATH, data_only=False)
            wb_v = openpyxl.load_workbook(WS5_XLSX_PATH, data_only=True)
            try:
                sheet_names = wb_f.sheetnames
                ws_ver_f = wb_f["Veriler"]
                ws_ver_v = wb_v["Veriler"]
                ws_hes_f = wb_f["Hesaplamalar"]
                ws_hes_v = wb_v["Hesaplamalar"]
                ws_kay_v = wb_v["Kaynaklar"]

                # Başlık satırını dinamik bul ve baştaki sıfır + eksik değer + Türkçe sayı/tarih kontrolü yap
                hdr_row = next(r for r in range(1, 10) if ws_ver_v.cell(r, 1).value == "Sıra")
                headers_ver = [ws_ver_v.cell(hdr_row, c).value for c in range(1, ws_ver_v.max_column + 1)]
                col_code = headers_ver.index("Belge_Kodu") + 1 if "Belge_Kodu" in headers_ver else None
                col_date = headers_ver.index("Fatura_Tarihi") + 1 if "Fatura_Tarihi" in headers_ver else None
                col_val = next(
                    (i + 1 for i, h in enumerate(headers_ver) if str(h or "").strip() == "Kaynak Değer"),
                    None,
                )

                code_cell = ws_ver_v.cell(hdr_row + 1, col_code) if col_code else None
                leading_zero_ok = bool(
                    code_cell is not None
                    and isinstance(code_cell.value, str)
                    and code_cell.value == "0048105"
                    and code_cell.number_format == "@"
                )
                date_cell = ws_ver_v.cell(hdr_row + 1, col_date) if col_date else None
                turkish_date_format = str(date_cell.number_format) if date_cell else ""
                turkish_date_ok = bool(
                    date_cell is not None
                    and date_cell.value is not None
                    and turkish_date_format == "dd.mm.yyyy"
                )

                val_cell_1 = ws_ver_v.cell(hdr_row + 1, col_val) if col_val else None
                turkish_num_fmt = str(val_cell_1.number_format) if val_cell_1 else ""
                missing_val_none = (ws_ver_v.cell(hdr_row + 3, col_val).value is None) if col_val else False

                # Hesaplamalar: % formülleri + SUM toplam satırı
                hes_hdr_row = next(r for r in range(1, 10) if ws_hes_v.cell(r, 1).value == "Sıra")
                sum_formula_str = str(ws_hes_f.cell(ws_hes_f.max_row, 5).value or "")
                pct_formula_1 = str(ws_hes_f.cell(hes_hdr_row + 1, 5).value or "")
                pct_val_1 = ws_hes_v.cell(hes_hdr_row + 1, 5).value
                pct_val_2 = ws_hes_v.cell(hes_hdr_row + 2, 5).value
                sum_val = ws_hes_v.cell(ws_hes_v.max_row, 5).value
                c_sum_val = ws_hes_v.cell(ws_hes_v.max_row, 3).value

                kaynak_text = "\n".join(
                    str(ws_kay_v.cell(r, c).value or "")
                    for r in range(1, ws_kay_v.max_row + 1)
                    for c in range(1, ws_kay_v.max_column + 1)
                )
            finally:
                wb_f.close()
                wb_v.close()

            def _as_float(cell_val: Any) -> float:
                if isinstance(cell_val, (int, float)) and not isinstance(cell_val, bool):
                    return float(cell_val)
                return 0.0

            excel_checks = {
                "http_export_status": xlsx_export_resp.status_code,
                "http_download_status": xlsx_dl.status_code,
                "sha256_match": xlsx_dl_sha == xlsx_meta["sha256"],
                "verified_badge": bool(xlsx_meta.get("verified_badge")),
                "sheets": sheet_names,
                "five_sheets_ok": sheet_names == ["Özet", "Veriler", "Hesaplamalar", "Kaynaklar", "Kontroller"],
                "leading_zero_preserved": leading_zero_ok,
                "leading_zero_value": code_cell.value if code_cell else None,
                "leading_zero_numfmt": code_cell.number_format if code_cell else None,
                "turkish_date_value": str(date_cell.value) if date_cell else None,
                "turkish_date_numfmt": turkish_date_format,
                "turkish_date_ok": turkish_date_ok,
                "turkish_numeric_numfmt": turkish_num_fmt,
                "missing_not_zero": missing_val_none,
                "sum_formula": sum_formula_str,
                "pct_formula_row1": pct_formula_1,
                "pct_values": [pct_val_1, pct_val_2],
                "pct_sum_cached": sum_val,
                "source_col_sum_cached": c_sum_val,
                "formulas_and_values_ok": (
                    sum_formula_str.startswith("=SUM(")
                    and abs(_as_float(pct_val_1) - 83.33) < 0.05
                    and abs(_as_float(pct_val_2) - 16.67) < 0.05
                    and abs(_as_float(sum_val) - 100.0) < 0.1
                    and abs(_as_float(c_sum_val) - 4800.0) < 0.1
                ),
                "formula_errors": xlsx_meta.get("formula_errors") or [],
                "approved_source_in_kaynaklar": (expected_fname in kaynak_text) and (expected_sha_prefix in kaynak_text if expected_sha_prefix else True),
            }

            # 4) Negatif kapılar: kısmi rapor / formül hatası enforce_verified=True iken 422 dönmeli ve indirme bağlantısı vermemeli
            partial_pdf_rej = client.post(
                "/api/export/pdf",
                json={
                    "title": "Kısmi PDF Engel Testi",
                    "markdown_text": "Eksik içerik",
                    "status": "partial",
                    "enforce_verified": True,
                },
            )
            partial_xlsx_rej = client.post(
                "/api/export/excel",
                json={
                    "title": "Kısmi Excel Engel Testi",
                    "status": "partial",
                    "enforce_verified": True,
                },
            )
            formula_err_rej = client.post(
                "/api/export/excel",
                json={
                    "title": "Formül Hatalı Excel Engel Testi",
                    "status": "completed",
                    "data_rows": [{"item": "Sıfıra Bölme", "unit": "TL", "value": 1000}],
                    "calculation_specs": [
                        {
                            "item": "Bölme Hatası",
                            "source_ref_cell": "=Veriler!D4",
                            "assumption": 0,
                            "formula": "=C{ROW}/D{ROW}",
                        }
                    ],
                    "citations": approved_citations,
                    "enforce_verified": True,
                },
            )
            negative_gates = {
                "partial_pdf_rejected_422": (partial_pdf_rej.status_code == 422) and ("download_url" not in partial_pdf_rej.json()),
                "partial_xlsx_rejected_422": (partial_xlsx_rej.status_code == 422) and ("download_url" not in partial_xlsx_rej.json()),
                "formula_error_rejected_422": (formula_err_rej.status_code == 422) and ("download_url" not in formula_err_rej.json()),
            }

            all_passed = (
                pdf_checks["http_export_status"] == 200
                and pdf_checks["http_download_status"] == 200
                and pdf_checks["sha256_match"]
                and pdf_checks["verified_badge"]
                and pdf_checks["has_portrait_and_landscape"]
                and pdf_checks["valid_layout"]
                and pdf_checks["turkish_chars_preserved"]
                and pdf_checks["approved_amounts_present"]
                and pdf_checks["approved_source_present"]
                and pdf_checks["repeated_table_headers_ok"]
                and excel_checks["http_export_status"] == 200
                and excel_checks["http_download_status"] == 200
                and excel_checks["sha256_match"]
                and excel_checks["verified_badge"]
                and excel_checks["five_sheets_ok"]
                and excel_checks["leading_zero_preserved"]
                and excel_checks["turkish_date_ok"]
                and excel_checks["missing_not_zero"]
                and excel_checks["formulas_and_values_ok"]
                and excel_checks["formula_errors"] == []
                and excel_checks["approved_source_in_kaynaklar"]
                and all(negative_gates.values())
            )

            report = {
                "workstream": "WS5",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "environment": "isolated_temp_pilot_db_copy + FastAPI TestClient",
                "approved_query_baseline": {
                    "question": q_text,
                    "status": q_data["status"],
                    "provider_used": q_data["provider_used"],
                    "citations_count": len(approved_citations),
                    "primary_file": expected_fname,
                },
                "pdf_checks": pdf_checks,
                "excel_checks": excel_checks,
                "negative_gates": negative_gates,
                "status": "geçti" if all_passed else "kaldı",
            }
            WS5_OUT.parent.mkdir(parents=True, exist_ok=True)
            WS5_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(
                f"[WS5] status={report['status']} PDF_pages={pdf_checks['page_count']} "
                f"PDF_layout={pdf_checks['valid_layout']} Excel_formulas={excel_checks['formulas_and_values_ok']} "
                f"NegGates={all(negative_gates.values())}",
                flush=True,
            )
            return 0 if all_passed else 1
        finally:
            vm.close()


if __name__ == "__main__":
    raise SystemExit(main())
