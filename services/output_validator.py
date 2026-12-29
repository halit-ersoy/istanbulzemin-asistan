"""İstanbulzemin AI — Python Görev Çıktısı Yapısal ve Tür Doğrulayıcı (B03/B04).

Üretilen dosyaların masaüstüne veya dışa aktarma klasörüne yayımlanmadan önce:
1. Boş veya yarım kalmış olmadığını,
2. İstenen dosya türüyle (`.pdf`, `.xlsx`, `.docx`, `.csv`, vb.) uyumlu olduğunu,
3. İlgili kütüphane ile gerçekten açılabildiğini (sayfa, tablo/satır, kolon, bölüm veya
   beklenen metin/şema beklentilerini sağladığını) doğrular.
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any, Optional

import openpyxl
import pymupdf

try:
    from models.catalog_model import normalize_turkish
except (ImportError, PermissionError):
    _FALLBACK_TURKISH_CHAR_MAP = str.maketrans(
        "çğıöşüÇĞİÖŞÜâîûÂÎÛ",
        "cgiosuCGIOSUaiuAIU",
    )

    def normalize_turkish(text: str) -> str:
        """Sandbox ortamında models.* kapalıyken Türkçe karakterleri ASCII karşılıklarıyla normalize eder."""
        return text.translate(_FALLBACK_TURKISH_CHAR_MAP).replace("\u0307", "").lower()


def compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _norm(text: Any) -> str:
    return normalize_turkish(str(text or "").strip().lower())


def _normalize_ext(ext_or_type: Optional[str]) -> str:
    s = str(ext_or_type or "").strip().lower()
    if s.startswith("."):
        s = s[1:]
    aliases = {
        "excel": "xlsx",
        "word": "docx",
        "markdown": "md",
        "text": "txt",
    }
    return aliases.get(s, s)


def _check_required_texts(haystack: str, required_items: list[str]) -> list[str]:
    missing: list[str] = []
    norm_hay = _norm(haystack)
    for item in required_items:
        needle = _norm(item)
        if needle and needle not in norm_hay:
            missing.append(str(item))
    return missing


def validate_output_file(
    file_path: Path,
    spec: Optional[dict[str, Any]] = None,
    *,
    expected_type: Optional[str] = None,
) -> dict[str, Any]:
    """Tek bir çıktı dosyasını açarak yapısal ve şema doğrulamasından geçirir."""
    path = Path(file_path)
    spec = dict(spec or {})
    errors: list[str] = []
    warnings: list[str] = []
    details: dict[str, Any] = {}

    if not path.exists() or not path.is_file():
        return {
            "valid": False,
            "file_name": path.name,
            "extension": path.suffix.lower(),
            "size_bytes": 0,
            "sha256": "",
            "errors": [f"Çıktı dosyası bulunamadı: {path.name}"],
            "warnings": [],
            "details": details,
        }

    size_bytes = path.stat().st_size
    if size_bytes <= 0:
        return {
            "valid": False,
            "file_name": path.name,
            "extension": path.suffix.lower(),
            "size_bytes": 0,
            "sha256": compute_file_sha256(path),
            "errors": [f"Üretilen dosya boş (0 bayt): {path.name}"],
            "warnings": [],
            "details": details,
        }

    sha256 = compute_file_sha256(path)
    actual_ext = path.suffix.lower().lstrip(".")
    wanted_type = _normalize_ext(spec.get("file_type") or spec.get("type") or expected_type)
    if wanted_type and actual_ext != wanted_type:
        errors.append(
            f"Tür uyuşmazlığı: beklenen '.{wanted_type}', üretilen '.{actual_ext or 'uzantisiz'}' ({path.name})."
        )
        return {
            "valid": False,
            "file_name": path.name,
            "extension": path.suffix.lower(),
            "size_bytes": size_bytes,
            "sha256": sha256,
            "errors": errors,
            "warnings": warnings,
            "details": details,
        }

    required_text = [str(x) for x in (spec.get("required_text") or []) if str(x).strip()]
    if spec.get("expected_title"):
        required_text.append(str(spec["expected_title"]))

    if actual_ext == "pdf":
        min_pages = max(1, int(spec.get("min_pages") or 1))
        try:
            doc = pymupdf.open(str(path))
            try:
                page_count = len(doc)
                details["page_count"] = page_count
                if page_count < min_pages:
                    errors.append(f"PDF sayfa sayısı yetersiz: {page_count} < {min_pages}.")
                texts = [page.get_text("text") or "" for page in doc]
                full_text = "\n".join(texts).strip()
                has_drawings = any(
                    bool(page.get_images(full=False)) or bool(page.get_drawings())
                    for page in doc
                )
                details["text_chars"] = len(full_text)
                if not full_text and not has_drawings:
                    errors.append("PDF açıldı ancak hiç metin veya çizim içeriği bulunmuyor.")
                if required_text:
                    missing = _check_required_texts(full_text, required_text)
                    if missing:
                        errors.append(f"PDF içinde beklenen içerik eksik: {', '.join(missing)}")
            finally:
                doc.close()
        except Exception as exc:
            errors.append(f"PDF açılamadı / geçersiz PDF yapısı ({type(exc).__name__}): {exc}")

    elif actual_ext == "xlsx":
        required_sheets = [str(x) for x in (spec.get("required_sheets") or []) if str(x).strip()]
        required_cols = [str(x) for x in (spec.get("required_columns") or []) if str(x).strip()]
        min_rows = int(spec.get("min_rows") or 1)
        try:
            wb = openpyxl.load_workbook(path, data_only=False)
            try:
                sheet_names = list(wb.sheetnames)
                details["sheets"] = sheet_names
                if not sheet_names:
                    errors.append("Excel dosyasında hiç çalışma sayfası yok.")

                if required_sheets:
                    norm_sheets = {_norm(s) for s in sheet_names}
                    missing_sheets = [s for s in required_sheets if _norm(s) not in norm_sheets]
                    if missing_sheets:
                        errors.append(f"Excel içinde beklenen sayfa eksik: {', '.join(missing_sheets)}")

                total_non_empty_rows = 0
                all_cells_text: list[str] = []
                matched_cols = False
                for ws in wb.worksheets:
                    ws_non_empty_rows = 0
                    for row in ws.iter_rows(values_only=True):
                        non_empty_vals = [v for v in row if v not in (None, "")]
                        if non_empty_vals:
                            ws_non_empty_rows += 1
                            row_strs = [str(v) for v in non_empty_vals]
                            all_cells_text.extend(row_strs)
                            if required_cols:
                                norm_row = {_norm(v) for v in non_empty_vals}
                                if all(_norm(c) in norm_row for c in required_cols):
                                    matched_cols = True
                    total_non_empty_rows += ws_non_empty_rows

                details["non_empty_rows"] = total_non_empty_rows
                if total_non_empty_rows < min_rows:
                    errors.append(
                        f"Excel veri satırı sayısı yetersiz: {total_non_empty_rows} < {min_rows}."
                    )
                if required_cols and not matched_cols:
                    errors.append(f"Excel içinde beklenen kolonlar bulunamadı: {', '.join(required_cols)}")
                if required_text:
                    missing = _check_required_texts("\n".join(all_cells_text), required_text)
                    if missing:
                        errors.append(f"Excel içinde beklenen içerik eksik: {', '.join(missing)}")
            finally:
                wb.close()
        except Exception as exc:
            errors.append(f"Excel (.xlsx) açılamadı / geçersiz yapı ({type(exc).__name__}): {exc}")

    elif actual_ext in {"xls", "xlsm"}:
        required_sheets = [str(x) for x in (spec.get("required_sheets") or []) if str(x).strip()]
        try:
            from services.workbook_edit_service import (
                WorkbookEditService,
                WorkbookEditorUnavailableError,
                check_workbook_container_magic,
            )

            magic_ok, magic_err = check_workbook_container_magic(path)
            if not magic_ok:
                errors.append(magic_err)
            else:
                wb_service = WorkbookEditService()
                inspected = wb_service.inspect_workbook(path)
                snap = inspected.get("snapshot") or {}
                sheet_names = [str(s.get("name") or "") for s in (snap.get("sheets") or [])]
                details["sheet_count"] = snap.get("sheet_count") or len(sheet_names)
                details["sheet_names"] = sheet_names
                details["has_vb_project"] = snap.get("has_vb_project")
                if not sheet_names:
                    errors.append(f"Excel (.{actual_ext}) içinde hiç çalışma sayfası bulunamadı.")
                if required_sheets:
                    norm_sheets = {_norm(s) for s in sheet_names}
                    missing_sheets = [s for s in required_sheets if _norm(s) not in norm_sheets]
                    if missing_sheets:
                        errors.append(f"Excel içinde beklenen sayfa eksik: {', '.join(missing_sheets)}")
        except WorkbookEditorUnavailableError as exc:
            errors.append(str(exc))
        except Exception as exc:
            errors.append(f"Excel (.{actual_ext}) açılamadı / geçersiz yapı ({type(exc).__name__}): {exc}")

    elif actual_ext == "docx":
        required_sections = [str(x) for x in (spec.get("required_sections") or []) if str(x).strip()]
        try:
            from services.word_edit_service import validate_word_ooxml
            import docx  # type: ignore

            ooxml_chk = validate_word_ooxml(path)
            if not ooxml_chk.get("valid"):
                errors.extend(ooxml_chk.get("errors") or ["Word (.docx) OOXML doğrulamasından geçemedi."])
            if isinstance(ooxml_chk.get("details"), dict):
                details.update(ooxml_chk["details"])

            document = docx.Document(str(path))
            para_texts = [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]
            table_texts = [
                cell.text.strip()
                for tbl in document.tables
                for row in tbl.rows
                for cell in row.cells
                if cell.text and cell.text.strip()
            ]
            combined = "\n".join(para_texts + table_texts).strip()
            details["paragraph_count"] = len(para_texts)
            details["table_count"] = len(document.tables)
            if not combined and int(details.get("media_count") or 0) == 0:
                errors.append("Word (.docx) belgesi boş; hiç paragraf, tablo metni veya medya içermiyor.")
            if required_sections:
                missing_sec = _check_required_texts(combined, required_sections)
                if missing_sec:
                    errors.append(f"Word (.docx) beklenen bölümler eksik: {', '.join(missing_sec)}")
            if required_text:
                missing = _check_required_texts(combined, required_text)
                if missing:
                    errors.append(f"Word (.docx) beklenen içerik eksik: {', '.join(missing)}")
        except Exception as exc:
            errors.append(f"Word (.docx) açılamadı / geçersiz yapı ({type(exc).__name__}): {exc}")

    elif actual_ext == "csv":
        encoding = str(spec.get("encoding") or "utf-8-sig")
        required_cols = [str(x) for x in (spec.get("required_columns") or []) if str(x).strip()]
        min_rows = int(spec.get("min_rows") or 1)
        try:
            raw_text = path.read_text(encoding=encoding)
            sample = raw_text[:4096]
            delimiter = str(spec.get("delimiter") or (";" if sample.count(";") > sample.count(",") else ","))
            rows = [r for r in csv.reader(raw_text.splitlines(), delimiter=delimiter) if any(c.strip() for c in r)]
            details["row_count"] = len(rows)
            if len(rows) < min_rows:
                errors.append(f"CSV satır sayısı yetersiz: {len(rows)} < {min_rows}.")
            if required_cols:
                header_cells = {_norm(c) for c in (rows[0] if rows else [])}
                missing_cols = [c for c in required_cols if _norm(c) not in header_cells]
                if missing_cols:
                    errors.append(f"CSV beklenen kolonlar eksik: {', '.join(missing_cols)}")
            if required_text:
                missing = _check_required_texts(raw_text, required_text)
                if missing:
                    errors.append(f"CSV beklenen içerik eksik: {', '.join(missing)}")
        except UnicodeDecodeError as exc:
            errors.append(f"CSV beklenen kodlama ({encoding}) ile okunamadı: {exc}")
        except Exception as exc:
            errors.append(f"CSV doğrulanamadı ({type(exc).__name__}): {exc}")

    elif actual_ext == "json":
        try:
            raw_text = path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if parsed in (None, "", [], {}):
                errors.append("JSON dosyası boş içerik barındırıyor.")
            if required_text:
                missing = _check_required_texts(raw_text, required_text)
                if missing:
                    errors.append(f"JSON beklenen içerik eksik: {', '.join(missing)}")
        except Exception as exc:
            errors.append(f"JSON geçersiz ({type(exc).__name__}): {exc}")

    else:
        try:
            raw_text = path.read_text(encoding="utf-8")
            if not raw_text.strip():
                errors.append(f"Metin dosyası ({path.name}) yalnızca boşluklardan oluşuyor.")
            elif required_text:
                missing = _check_required_texts(raw_text, required_text)
                if missing:
                    errors.append(f"Dosyada beklenen içerik eksik: {', '.join(missing)}")
        except UnicodeDecodeError:
            # İkili dosya türleri için sıfırdan büyük boyut yeterlidir
            pass

    return {
        "valid": len(errors) == 0,
        "file_name": path.name,
        "extension": path.suffix.lower(),
        "size_bytes": size_bytes,
        "sha256": sha256,
        "errors": errors,
        "warnings": warnings,
        "details": details,
    }
