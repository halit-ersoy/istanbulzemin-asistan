"""İstanbulzemin AI — Kurumsal Excel (.xlsx) Biçimlendirme, Formül Bütünlüğü ve Doğrulama Yardımcısı.

Özellikler:
- Başlık bandı, kurumsal koyu yeşil/turkuaz tablo başlığı, ince kenarlıklar ve zebra satırlar uygular.
- Başlık satırı eklenirken satır/sütun kaymalarını yalnızca ilgili sayfayı hedefleyen formüller,
  mutlak/karma ($B$2, B$2, $B2) başvurular, sayfalar arası başvurular, adlandırılmış aralıklar,
  tablolar, koşullu biçimlendirmeler, veri doğrulamalar, birleştirilmiş hücreler ve grafiklerde
  `openpyxl.formula.Tokenizer` ile güvenli biçimde günceller.
- Duruma/metne göre otomatik renk vurgusu yapar.
- 10+ haneli T.C. Kimlik / Sicil / Fark / Tutar sayılarında Excel'in `3,67E+10` bilimsel gösterimini engeller;
  baştaki sıfırları (`001245`, `0532...`) ve açık `@` metin formatlı kimlik/kod alanlarını korur.
- Formülleri deterministic Python motoruyla (ve varsa LibreOffice ile) yeniden hesaplayıp OOXML önbellek
  değerlerini (`<v>`) günceller; hesaplanamayan formüllerde eski önbelleği siler ve açık uyarı üretir.
"""

from __future__ import annotations

import io
import math
import operator
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import openpyxl
from lxml import etree
from openpyxl.formula import Tokenizer
from openpyxl.formula.tokenizer import Token
from openpyxl.formatting.formatting import ConditionalFormattingList
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.worksheet import Worksheet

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

# Kurumsal renk paleti
HEADER_FILL = PatternFill(fill_type="solid", fgColor="1E4D40")
TITLE_FILL = PatternFill(fill_type="solid", fgColor="14362D")
SUBTITLE_FILL = PatternFill(fill_type="solid", fgColor="EDF4F0")
ZEBRA_FILL = PatternFill(fill_type="solid", fgColor="F5F8F6")
WHITE_FILL = PatternFill(fill_type="solid", fgColor="FFFFFF")

STATUS_POSITIVE_FILL = PatternFill(fill_type="solid", fgColor="E6F4EA")
STATUS_NEGATIVE_FILL = PatternFill(fill_type="solid", fgColor="FCE8E6")
STATUS_WARNING_FILL = PatternFill(fill_type="solid", fgColor="FEF7E0")
STATUS_HIGHLIGHT_FILL = PatternFill(fill_type="solid", fgColor="E8F1EE")

THIN_SIDE = Side(style="thin", color="CFDAD4")
HEADER_BOTTOM_SIDE = Side(style="medium", color="14362D")
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
HEADER_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=HEADER_BOTTOM_SIDE)

TITLE_FONT = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
SUBTITLE_FONT = Font(name="Calibri", size=10, italic=True, color="355148")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
BODY_FONT = Font(name="Calibri", size=10.5, bold=False, color="1E2B27")
MUTED_FONT = Font(name="Calibri", size=10.5, bold=False, color="7A8B85")
BOLD_FONT = Font(name="Calibri", size=10.5, bold=True, color="1E2B27")

POSITIVE_FONT = Font(name="Calibri", size=10.5, bold=True, color="137333")
NEGATIVE_FONT = Font(name="Calibri", size=10.5, bold=True, color="A50E0E")
WARNING_FONT = Font(name="Calibri", size=10.5, bold=True, color="9A5B00")
HIGHLIGHT_FONT = Font(name="Calibri", size=10.5, bold=True, color="14473A")

_POSITIVE_TOKENS = (
    "aktif",
    "ise giris",
    "saglikli",
    "tamamlandi",
    "onaylandi",
    "uygun",
    "basarili",
    "mevcut",
    "evet",
    "calisiyor",
    "odendi",
    "tam",
)
_NEGATIVE_TOKENS = (
    "isten ayrilis",
    "ayrildi",
    "ayrilis",
    "pasif",
    "hata",
    "hatali",
    "bozuk",
    "iptal",
    "reddedildi",
    "uygunsuz",
    "kritik",
    "risk",
    "hayir",
    "odenmedi",
    "sifreli",
    "erisim yok",
)
_WARNING_TOKENS = (
    "beklemede",
    "taslak",
    "uyari",
    "eksik",
    "kismi",
    "ocr gerekli",
    "inceleme",
    "bilinmiyor",
)
_ID_HEADER_TOKENS = (
    "tc",
    "t.c",
    "kimlik",
    "sicil",
    "iban",
    "telefon",
    "tel",
    "referans",
    "kod",
    "no",
)
_AMOUNT_HEADER_TOKENS = (
    "fark",
    "tutar",
    "maas",
    "ucret",
    "toplam",
    "maliyet",
    "fiyat",
    "bedel",
    "bakiye",
    "odeme",
)

_CELL_COORD_RE = re.compile(r"^(\$?)([A-Za-z]{1,3})(\$?)(\d+)$")
_ROW_ONLY_RE = re.compile(r"^(\$?)(\d+)$")
_COL_ONLY_RE = re.compile(r"^(\$?)([A-Za-z]{1,3})$")
_EXCEL_ERROR_TOKENS = {"#DIV/0!", "#N/A", "#NAME?", "#NULL!", "#NUM!", "#REF!", "#VALUE!"}

_SS_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


# ---------------------------------------------------------------------------
# Formül / Referans Kaydırma Yardımcıları (B02)
# ---------------------------------------------------------------------------


def _unquote_sheet_name(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s.startswith("'") and s.endswith("'"):
        return s[1:-1].replace("''", "'")
    return s


def _split_sheet_prefix(operand: str) -> tuple[Optional[str], str]:
    """`Sheet!A1:B2` veya `'Ana Sayfa'!$B$2` ifadesini `(sheet_part, ref_part)` olarak böler."""
    if "!" not in operand:
        return None, operand
    in_quotes = False
    i = 0
    while i < len(operand):
        ch = operand[i]
        if ch == "'":
            if in_quotes and i + 1 < len(operand) and operand[i + 1] == "'":
                i += 2
                continue
            in_quotes = not in_quotes
        elif ch == "!" and not in_quotes:
            return operand[:i], operand[i + 1 :]
        i += 1
    return None, operand


def _sheet_matches_target(
    sheet_part: Optional[str],
    *,
    target_sheet: str,
    current_sheet: str,
    sheet_order: Optional[list[str]] = None,
) -> bool:
    if sheet_part is None:
        return current_sheet.casefold() == target_sheet.casefold()
    if "[" in sheet_part or "]" in sheet_part:
        # Dış çalışma kitabı başvurusu ([other.xlsx]Sheet1!A1) — dokunma
        return False
    if ":" in sheet_part and not (sheet_part.startswith("'") and sheet_part.endswith("'")):
        # 3B sayfa aralığı: Sheet1:Sheet3
        parts = sheet_part.split(":", 1)
        s_start = _unquote_sheet_name(parts[0]).casefold()
        s_end = _unquote_sheet_name(parts[1]).casefold()
        if sheet_order:
            lowered = [s.casefold() for s in sheet_order]
            t_cf = target_sheet.casefold()
            if s_start in lowered and s_end in lowered and t_cf in lowered:
                lo, hi = sorted((lowered.index(s_start), lowered.index(s_end)))
                return lo <= lowered.index(t_cf) <= hi
        return target_sheet.casefold() in (s_start, s_end)
    return _unquote_sheet_name(sheet_part).casefold() == target_sheet.casefold()


def _shift_coord_part(part: str, *, row_delta: int, min_row: int) -> str:
    m_cell = _CELL_COORD_RE.match(part)
    if m_cell:
        col_abs, col, row_abs, row_s = m_cell.groups()
        row = int(row_s)
        if row >= min_row:
            row = max(1, row + row_delta)
        return f"{col_abs}{col}{row_abs}{row}"

    m_row = _ROW_ONLY_RE.match(part)
    if m_row:
        row_abs, row_s = m_row.groups()
        row = int(row_s)
        if row >= min_row:
            row = max(1, row + row_delta)
        return f"{row_abs}{row}"

    return part


def _shift_range_token_value(
    token_val: str,
    *,
    target_sheet: str,
    current_sheet: str,
    row_delta: int,
    min_row: int = 1,
    sheet_order: Optional[list[str]] = None,
) -> str:
    sheet_part, ref_part = _split_sheet_prefix(token_val)
    if "[" in ref_part or "]" in ref_part:
        # Yapısal tablo başvurusu (Table1[Kolon]) — satır numarası içermez
        return token_val
    if not _sheet_matches_target(
        sheet_part,
        target_sheet=target_sheet,
        current_sheet=current_sheet,
        sheet_order=sheet_order,
    ):
        return token_val

    if ":" in ref_part:
        left, right = ref_part.split(":", 1)
        new_ref = (
            f"{_shift_coord_part(left, row_delta=row_delta, min_row=min_row)}:"
            f"{_shift_coord_part(right, row_delta=row_delta, min_row=min_row)}"
        )
    else:
        new_ref = _shift_coord_part(ref_part, row_delta=row_delta, min_row=min_row)

    return f"{sheet_part}!{new_ref}" if sheet_part is not None else new_ref


def shift_formula_references(
    formula: str,
    *,
    target_sheet: str,
    current_sheet: str,
    row_delta: int,
    min_row: int = 1,
    sheet_order: Optional[list[str]] = None,
) -> str:
    """Bir Excel formülündeki hedef sayfa başvurularını `Tokenizer` ile güvenli biçimde kaydırır."""
    if not formula or row_delta == 0:
        return formula
    has_equals = formula.startswith("=")
    parse_input = formula if has_equals else f"={formula}"
    try:
        tok = Tokenizer(parse_input)
    except Exception:
        return formula

    rebuilt: list[str] = []
    for item in tok.items:
        val = item.value
        if item.type == Token.OPERAND and item.subtype == Token.RANGE:
            val = _shift_range_token_value(
                val,
                target_sheet=target_sheet,
                current_sheet=current_sheet,
                row_delta=row_delta,
                min_row=min_row,
                sheet_order=sheet_order,
            )
        rebuilt.append(val)

    result = "".join(rebuilt)
    return f"={result}" if has_equals else result


def shift_range_ref(
    ref_str: str,
    *,
    target_sheet: str,
    current_sheet: str,
    row_delta: int,
    min_row: int = 1,
    sheet_order: Optional[list[str]] = None,
) -> str:
    """Tekli/çoklu aralık veya grafik/tablo/birleştirme başvuru dizgesini kaydırır."""
    if not ref_str or row_delta == 0:
        return ref_str
    return shift_formula_references(
        ref_str,
        target_sheet=target_sheet,
        current_sheet=current_sheet,
        row_delta=row_delta,
        min_row=min_row,
        sheet_order=sheet_order,
    )


def _shift_series_ref(
    num_or_str_ref: Any,
    *,
    target_sheet: str,
    current_sheet: str,
    row_delta: int,
    min_row: int,
    sheet_order: list[str],
) -> None:
    if num_or_str_ref is None:
        return
    for attr in ("numRef", "strRef"):
        ref_obj = getattr(num_or_str_ref, attr, None)
        if ref_obj is not None and getattr(ref_obj, "f", None):
            ref_obj.f = shift_range_ref(
                ref_obj.f,
                target_sheet=target_sheet,
                current_sheet=current_sheet,
                row_delta=row_delta,
                min_row=min_row,
                sheet_order=sheet_order,
            )


def _insert_rows_and_shift_workbook(ws: Worksheet, amount: int, min_row: int = 1) -> None:
    """`ws` üzerinde `min_row` konumuna `amount` satır ekler ve çalışma kitabındaki tüm referansları kaydırır."""
    if amount <= 0:
        return

    wb = ws.parent
    target_sheet = ws.title
    sheet_order = [s.title for s in wb.worksheets] if wb is not None else [target_sheet]

    # 1. insert_rows öncesi birleştirme, tablo, filtre, koşullu biçimlendirme ve veri doğrulamayı al
    saved_merges = [str(rng) for rng in list(ws.merged_cells.ranges)]
    for rng_str in saved_merges:
        ws.unmerge_cells(rng_str)

    saved_freeze = ws.freeze_panes
    saved_auto_filter = ws.auto_filter.ref
    if saved_auto_filter:
        ws.auto_filter.ref = None

    saved_cf = [(str(cf.sqref), list(cf.rules)) for cf in ws.conditional_formatting]
    ws.conditional_formatting = ConditionalFormattingList()

    # 2. Fiziksel satır eklemesi
    ws.insert_rows(min_row, amount=amount)

    # 3. Sayfa içi yapıları kaydırılmış koordinatlarla geri kur
    for rng_str in saved_merges:
        shifted_rng = shift_range_ref(
            rng_str,
            target_sheet=target_sheet,
            current_sheet=target_sheet,
            row_delta=amount,
            min_row=min_row,
            sheet_order=sheet_order,
        )
        ws.merge_cells(shifted_rng)

    if saved_freeze:
        ws.freeze_panes = shift_range_ref(
            str(saved_freeze),
            target_sheet=target_sheet,
            current_sheet=target_sheet,
            row_delta=amount,
            min_row=min_row,
            sheet_order=sheet_order,
        )

    if saved_auto_filter:
        ws.auto_filter.ref = shift_range_ref(
            saved_auto_filter,
            target_sheet=target_sheet,
            current_sheet=target_sheet,
            row_delta=amount,
            min_row=min_row,
            sheet_order=sheet_order,
        )

    for tbl in list(ws.tables.values()):
        if tbl.ref:
            tbl.ref = shift_range_ref(
                tbl.ref,
                target_sheet=target_sheet,
                current_sheet=target_sheet,
                row_delta=amount,
                min_row=min_row,
                sheet_order=sheet_order,
            )
        if getattr(tbl, "autoFilter", None) is not None and getattr(tbl.autoFilter, "ref", None):
            tbl.autoFilter.ref = shift_range_ref(
                tbl.autoFilter.ref,
                target_sheet=target_sheet,
                current_sheet=target_sheet,
                row_delta=amount,
                min_row=min_row,
                sheet_order=sheet_order,
            )

    for sqref_str, rules in saved_cf:
        new_sqref = " ".join(
            shift_range_ref(
                part,
                target_sheet=target_sheet,
                current_sheet=target_sheet,
                row_delta=amount,
                min_row=min_row,
                sheet_order=sheet_order,
            )
            for part in str(sqref_str).split()
        )
        for rule in rules:
            if getattr(rule, "formula", None):
                rule.formula = [
                    shift_formula_references(
                        f,
                        target_sheet=target_sheet,
                        current_sheet=target_sheet,
                        row_delta=amount,
                        min_row=min_row,
                        sheet_order=sheet_order,
                    )
                    if isinstance(f, str)
                    else f
                    for f in rule.formula
                ]
            ws.conditional_formatting.add(new_sqref, rule)

    # 4. Tüm çalışma kitabındaki hücre formülleri, veri doğrulamaları ve grafikleri güncelle
    all_sheets = wb.worksheets if wb is not None else [ws]
    for sheet in all_sheets:
        cur_name = sheet.title
        for row in sheet.iter_rows():
            for cell in row:
                val = cell.value
                if isinstance(val, str) and val.startswith("="):
                    cell.value = shift_formula_references(
                        val,
                        target_sheet=target_sheet,
                        current_sheet=cur_name,
                        row_delta=amount,
                        min_row=min_row,
                        sheet_order=sheet_order,
                    )
                elif isinstance(val, ArrayFormula) and isinstance(val.text, str) and val.text.startswith("="):
                    val.text = shift_formula_references(
                        val.text,
                        target_sheet=target_sheet,
                        current_sheet=cur_name,
                        row_delta=amount,
                        min_row=min_row,
                        sheet_order=sheet_order,
                    )
                    if val.ref and cur_name.casefold() == target_sheet.casefold():
                        val.ref = shift_range_ref(
                            val.ref,
                            target_sheet=target_sheet,
                            current_sheet=cur_name,
                            row_delta=amount,
                            min_row=min_row,
                            sheet_order=sheet_order,
                        )

        dv_list = getattr(getattr(sheet, "data_validations", None), "dataValidation", None) or []
        for dv in dv_list:
            if cur_name.casefold() == target_sheet.casefold() and getattr(dv, "sqref", None):
                shifted_sq = " ".join(
                    shift_range_ref(
                        part,
                        target_sheet=target_sheet,
                        current_sheet=cur_name,
                        row_delta=amount,
                        min_row=min_row,
                        sheet_order=sheet_order,
                    )
                    for part in str(dv.sqref).split()
                )
                dv.sqref = shifted_sq
            for attr in ("formula1", "formula2"):
                f_val = getattr(dv, attr, None)
                if isinstance(f_val, str) and f_val:
                    setattr(
                        dv,
                        attr,
                        shift_formula_references(
                            f_val,
                            target_sheet=target_sheet,
                            current_sheet=cur_name,
                            row_delta=amount,
                            min_row=min_row,
                            sheet_order=sheet_order,
                        ),
                    )

        for chart in getattr(sheet, "_charts", []) or []:
            for series in getattr(chart, "series", []) or []:
                for attr in ("val", "cat", "xVal", "yVal", "bubbleSize"):
                    _shift_series_ref(
                        getattr(series, attr, None),
                        target_sheet=target_sheet,
                        current_sheet=cur_name,
                        row_delta=amount,
                        min_row=min_row,
                        sheet_order=sheet_order,
                    )
                title_obj = getattr(series, "title", None)
                if title_obj is not None:
                    _shift_series_ref(
                        title_obj,
                        target_sheet=target_sheet,
                        current_sheet=cur_name,
                        row_delta=amount,
                        min_row=min_row,
                        sheet_order=sheet_order,
                    )

    # 5. Adlandırılmış aralıklar (DefinedNames)
    if wb is not None and getattr(wb, "defined_names", None) is not None:
        target_idx = sheet_order.index(target_sheet) if target_sheet in sheet_order else None
        for dn in wb.defined_names.values():
            attr_text = getattr(dn, "attr_text", None)
            if not isinstance(attr_text, str) or not attr_text:
                continue
            local_id = getattr(dn, "localSheetId", None)
            if local_id is not None and 0 <= local_id < len(sheet_order):
                dn_current_sheet = sheet_order[local_id]
            elif target_idx is not None and "!" not in attr_text:
                # Kısmi/sayfa adı olmayan global adlandırılmış aralık dokunulmaz
                dn_current_sheet = "__none__"
            else:
                dn_current_sheet = "__none__"
            dn.attr_text = shift_formula_references(
                attr_text,
                target_sheet=target_sheet,
                current_sheet=dn_current_sheet,
                row_delta=amount,
                min_row=min_row,
                sheet_order=sheet_order,
            )


# ---------------------------------------------------------------------------
# Biçimlendirme Yardımcıları
# ---------------------------------------------------------------------------


def _has_custom_fill(cell: Any) -> bool:
    fill = getattr(cell, "fill", None)
    if fill is None:
        return False
    ftype = getattr(fill, "fill_type", None)
    if not ftype or str(ftype).lower() == "none":
        return False
    fg = getattr(fill, "fgColor", None)
    rgb = str(getattr(fg, "rgb", "") or "")
    return rgb not in {"", "00000000", "FFFFFFFF"}


def _get_fill_rgb(cell: Any) -> str:
    fill = getattr(cell, "fill", None)
    if fill is None:
        return ""
    fg = getattr(fill, "fgColor", None)
    return str(getattr(fg, "rgb", "") or "").upper()


def _has_title_banner(ws: Worksheet) -> bool:
    """Sayfanın 1. satırında zaten kurumsal başlık bandı olup olmadığını saptar."""
    if ws.max_row < 1 or ws.max_column < 1:
        return False
    rgb1 = _get_fill_rgb(ws.cell(1, 1))
    if rgb1.endswith("14362D"):
        return True
    for rng in ws.merged_cells.ranges:
        if rng.min_row == 1 and rng.max_col > rng.min_col and _has_custom_fill(ws.cell(1, 1)):
            return True
    return False


def _detect_header_row(ws: Worksheet) -> int:
    """Tablo başlık satırını (1-indeksli) bulur; kurumsal başlık/alt başlık bantlarını atlar."""
    merged_rows = {rng.min_row for rng in ws.merged_cells.ranges if rng.max_col > rng.min_col}
    banner_rows: set[int] = set()
    if _has_title_banner(ws):
        banner_rows.add(1)
        if ws.max_row >= 2 and (
            _get_fill_rgb(ws.cell(2, 1)).endswith("EDF4F0") or 2 in merged_rows
        ):
            banner_rows.add(2)

    first_non_empty_candidate: Optional[int] = None
    for row_idx in range(1, min(ws.max_row, 10) + 1):
        if row_idx in banner_rows or row_idx in merged_rows:
            continue
        non_empty = [
            ws.cell(row=row_idx, column=c).value
            for c in range(1, ws.max_column + 1)
            if ws.cell(row=row_idx, column=c).value not in (None, "")
        ]
        if non_empty and first_non_empty_candidate is None:
            first_non_empty_candidate = row_idx
        if len(non_empty) >= 2:
            return row_idx
    return first_non_empty_candidate or 1


def _classify_status(text_val: str, col_header: str) -> Optional[str]:
    norm_val = normalize_turkish((text_val or "").strip().lower())
    if not norm_val or norm_val in {"-", "—", "yok"}:
        return None
    norm_hdr = normalize_turkish((col_header or "").strip().lower())

    if any(tok in norm_val for tok in _NEGATIVE_TOKENS):
        return "negative"
    if any(tok in norm_val for tok in _WARNING_TOKENS):
        return "warning"
    if any(tok in norm_val for tok in _POSITIVE_TOKENS):
        return "positive"

    if "ayrilis" in norm_hdr and norm_val not in {"-", "—", "yok", "devam"}:
        return "negative"
    return None


def _fix_number_format(cell: Any, col_header: str) -> None:
    """Sayısal gösterimi düzeltir; açık metin biçimini (`@`) ve baştaki sıfırları (`001245`) korur."""
    existing_fmt = getattr(cell, "number_format", "General")
    if existing_fmt not in ("General", "", None):
        return

    val = cell.value
    norm_hdr = normalize_turkish((col_header or "").lower())
    is_id_col = any(tok in norm_hdr for tok in _ID_HEADER_TOKENS)
    is_amount_col = any(tok in norm_hdr for tok in _AMOUNT_HEADER_TOKENS)

    if isinstance(val, str):
        s = val.strip()
        if s.startswith("="):
            return
        if s.isascii() and s.isdigit():
            # Baştaki sıfırlı kod/telefon/sicil değerlerini metin (@) olarak koru
            if len(s) >= 2 and s.startswith("0"):
                cell.number_format = "@"
                return
            if 6 <= len(s) <= 14:
                val = int(s)
                cell.value = val
            else:
                return
        elif is_id_col and len(s) >= 4 and (s.startswith("+") or any(ch.isdigit() for ch in s)):
            # +90 532 ..., 001-245 gibi kimlik/telefon dizgelerini metin olarak koru
            if s.startswith("+") or "-" in s:
                cell.number_format = "@"
            return
        else:
            return

    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return

    if isinstance(val, int):
        if is_id_col:
            cell.number_format = "0"
        elif is_amount_col:
            cell.number_format = "#,##0"
        elif abs(val) >= 1_000_000:
            cell.number_format = "0"
    else:
        if is_id_col:
            cell.number_format = "0"
        elif is_amount_col or abs(val) >= 1_000_000:
            cell.number_format = "#,##0.00"


def _autofit_columns(ws: Worksheet, header_row: int) -> None:
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = 0
        for row_idx in range(header_row, ws.max_row + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            val = cell.value
            if val is None:
                continue
            s = val.text if isinstance(val, ArrayFormula) else str(val)
            if s.startswith("="):
                s_len = 14
            else:
                s_len = max((len(line) for line in s.splitlines()), default=0)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and abs(val) >= 1000:
                s_len += 3
            if s_len > max_len:
                max_len = s_len
        desired = min(max(max_len + 5, 13), 54)
        current = ws.column_dimensions[col_letter].width
        if current is None or current < desired:
            ws.column_dimensions[col_letter].width = desired


def style_worksheet(
    ws: Worksheet,
    *,
    title: Optional[str] = None,
    subtitle: Optional[str] = None,
    force_style: bool = False,
) -> Worksheet:
    """Bir çalışma sayfasını kurumsal renkler, durum vurgusu ve okunaklı sayı biçimleriyle düzenler.

    Satır eklendiğinde formüller, mutlak/karma/sayfalar arası başvurular, adlandırılmış aralıklar,
    tablolar, koşullu biçimlendirmeler, veri doğrulamalar, birleştirilmiş hücreler ve grafikler
    otomatik olarak güncellenir. İkinci çağrıda idempotent davranır.
    """
    if ws.max_row < 1 or ws.max_column < 1:
        return ws

    if title and not _has_title_banner(ws) and ws.cell(1, 1).value != title:
        shift_amount = 2 if subtitle else 1
        _insert_rows_and_shift_workbook(ws, amount=shift_amount, min_row=1)
        end_col = max(ws.max_column, 2)
        ws.cell(1, 1, title)
        for c in range(1, end_col + 1):
            tcell = ws.cell(1, c)
            tcell.fill = TITLE_FILL
            tcell.font = TITLE_FONT
            tcell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=end_col)
        ws.row_dimensions[1].height = 30
        if subtitle:
            ws.cell(2, 1, subtitle)
            for c in range(1, end_col + 1):
                scell = ws.cell(2, c)
                scell.fill = SUBTITLE_FILL
                scell.font = SUBTITLE_FONT
                scell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
            ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=end_col)
            ws.row_dimensions[2].height = 22

    header_row = _detect_header_row(ws)
    headers = [str(ws.cell(row=header_row, column=c).value or "") for c in range(1, ws.max_column + 1)]

    already_styled = not force_style and any(
        _has_custom_fill(ws.cell(row=header_row, column=c)) for c in range(1, ws.max_column + 1)
    )

    if not already_styled:
        ws.row_dimensions[header_row].height = max(ws.row_dimensions[header_row].height or 0, 26)
        for col_idx in range(1, ws.max_column + 1):
            hcell = ws.cell(row=header_row, column=col_idx)
            hcell.fill = HEADER_FILL
            hcell.font = HEADER_FONT
            hcell.border = HEADER_BORDER
            hcell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        data_seq = 0
        for row_idx in range(header_row + 1, ws.max_row + 1):
            row_vals = [ws.cell(row=row_idx, column=c).value for c in range(1, ws.max_column + 1)]
            if all(v in (None, "") for v in row_vals):
                continue
            data_seq += 1
            ws.row_dimensions[row_idx].height = max(ws.row_dimensions[row_idx].height or 0, 22)

            first_text = normalize_turkish(str(row_vals[0] or "").lower())
            is_summary_row = any(k in first_text for k in ("toplam", "genel", "ozet", "fark"))
            base_fill = STATUS_HIGHLIGHT_FILL if is_summary_row else (ZEBRA_FILL if data_seq % 2 == 0 else WHITE_FILL)

            for col_idx in range(1, ws.max_column + 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                col_hdr = headers[col_idx - 1]
                norm_hdr = normalize_turkish(col_hdr.lower())
                val = cell.value
                is_formula = (isinstance(val, str) and val.startswith("=")) or isinstance(val, ArrayFormula)

                cell.border = CELL_BORDER
                _fix_number_format(cell, col_hdr)
                val = cell.value

                if not _has_custom_fill(cell):
                    status_kind = (
                        _classify_status(str(val or ""), col_hdr)
                        if (isinstance(val, str) and not is_formula)
                        else None
                    )
                    if status_kind == "positive":
                        cell.fill = STATUS_POSITIVE_FILL
                        cell.font = POSITIVE_FONT
                    elif status_kind == "negative":
                        cell.fill = STATUS_NEGATIVE_FILL
                        cell.font = NEGATIVE_FONT
                    elif status_kind == "warning":
                        cell.fill = STATUS_WARNING_FILL
                        cell.font = WARNING_FONT
                    elif "fark" in norm_hdr and isinstance(val, (int, float)) and val != 0:
                        cell.fill = STATUS_HIGHLIGHT_FILL
                        cell.font = HIGHLIGHT_FONT
                    else:
                        cell.fill = base_fill
                        if is_summary_row:
                            cell.font = HIGHLIGHT_FONT
                        elif str(val or "").strip() in {"-", "—"}:
                            cell.font = MUTED_FONT
                        elif col_idx == 1:
                            cell.font = BOLD_FONT
                        else:
                            cell.font = BODY_FONT

                # Hizalama
                if is_formula or (isinstance(val, (int, float)) and not isinstance(val, bool)):
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                elif str(val or "").strip() in {"-", "—"}:
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif _classify_status(str(val or ""), col_hdr) is not None:
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        if ws.max_row > header_row and not ws.freeze_panes:
            ws.freeze_panes = f"A{header_row + 1}"
        if ws.max_row > header_row and ws.max_column >= 2 and not ws.auto_filter.ref:
            ws.auto_filter.ref = f"A{header_row}:{get_column_letter(ws.max_column)}{ws.max_row}"
    else:
        for row_idx in range(header_row + 1, ws.max_row + 1):
            for col_idx in range(1, ws.max_column + 1):
                _fix_number_format(ws.cell(row=row_idx, column=col_idx), headers[col_idx - 1])

    _autofit_columns(ws, header_row)
    ws.views.sheetView[0].showGridLines = True
    try:
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE if ws.max_column >= 5 else ws.ORIENTATION_PORTRAIT
        ws.print_title_rows = f"{header_row}:{header_row}"
    except Exception:
        pass
    return ws


# ---------------------------------------------------------------------------
# Formül Değerlendirici ve OOXML Önbellek Senkronizasyonu (B02 Adım 5-6)
# ---------------------------------------------------------------------------


class _FormulaError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _UnsupportedFormula(Exception):
    pass


class _WorkbookFormulaEvaluator:
    """Yaygın Excel formüllerini çalışma kitabı genelinde deterministic hesaplar."""

    def __init__(self, wb: openpyxl.Workbook) -> None:
        self.wb = wb
        self.sheet_map: dict[str, Worksheet] = {
            str(ws.title).casefold(): ws for ws in wb.worksheets if isinstance(ws, Worksheet)
        }
        self.cache: dict[tuple[str, str], Any] = {}
        self.visiting: set[tuple[str, str]] = set()

    @staticmethod
    def _to_number(val: Any) -> float:
        if val is None or val == "":
            return 0.0
        if isinstance(val, bool):
            return 1.0 if val else 0.0
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, str):
            s = val.strip()
            if s in _EXCEL_ERROR_TOKENS:
                raise _FormulaError(s, f"Excel hatası: {s}")
            try:
                return float(s)
            except ValueError as exc:
                raise _FormulaError("#VALUE!", f"Sayıya çevrilemedi: {val!r}") from exc
        raise _FormulaError("#VALUE!", f"Geçersiz sayısal değer: {val!r}")

    @staticmethod
    def _to_bool(val: Any) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        if val is None or val == "":
            return False
        if isinstance(val, str):
            u = val.strip().upper()
            if u == "TRUE" or u == "DOĞRU":
                return True
            if u == "FALSE" or u == "YANLIŞ":
                return False
        raise _FormulaError("#VALUE!", f"Mantıksal değere çevrilemedi: {val!r}")

    @staticmethod
    def _clean_number(num: float) -> int | float:
        if not math.isfinite(num):
            raise _FormulaError("#NUM!", "Sayısal taşma")
        if abs(num - round(num)) < 1e-12 and abs(num) < 1e15:
            return int(round(num))
        return num

    def _get_sheet(self, name: str) -> Worksheet:
        ws = self.sheet_map.get(name.casefold())
        if ws is None:
            raise _FormulaError("#REF!", f"Sayfa bulunamadı: {name}")
        return ws

    def _eval_cell(self, sheet_name: str, coord: str) -> Any:
        norm_coord = coord.replace("$", "").upper()
        ws = self._get_sheet(sheet_name)
        key = (ws.title.casefold(), norm_coord)
        if key in self.cache:
            return self.cache[key]
        if key in self.visiting:
            raise _FormulaError("#REF!", f"Döngüsel başvuru: {ws.title}!{norm_coord}")

        cell = ws[norm_coord]
        val = cell.value
        if isinstance(val, ArrayFormula):
            formula_text = str(val.text or "")
        elif isinstance(val, str) and val.startswith("="):
            formula_text = val
        else:
            return val

        self.visiting.add(key)
        try:
            computed = self.evaluate_formula(formula_text, str(ws.title))
            self.cache[key] = computed
            return computed
        finally:
            self.visiting.discard(key)

    def _expand_range(self, range_token: str, current_sheet: str) -> list[list[Any]]:
        sheet_part, ref_part = _split_sheet_prefix(range_token)
        if "[" in ref_part or (sheet_part and ("[" in sheet_part or ":" in sheet_part)):
            raise _UnsupportedFormula(f"Desteklenmeyen aralık: {range_token}")

        if sheet_part is None:
            target_ws = self._get_sheet(current_sheet)
        else:
            target_ws = self._get_sheet(_unquote_sheet_name(sheet_part))

        clean_ref = ref_part.replace("$", "")
        if ":" not in clean_ref:
            return [[self._eval_cell(target_ws.title, clean_ref)]]

        left, right = clean_ref.split(":", 1)
        m_left = _CELL_COORD_RE.match(left)
        m_right = _CELL_COORD_RE.match(right)
        if not m_left or not m_right:
            raise _UnsupportedFormula(f"Desteklenmeyen aralık biçimi: {range_token}")

        c1 = column_index_from_string(m_left.group(2).upper())
        r1 = int(m_left.group(4))
        c2 = column_index_from_string(m_right.group(2).upper())
        r2 = int(m_right.group(4))
        if c1 > c2:
            c1, c2 = c2, c1
        if r1 > r2:
            r1, r2 = r2, r1

        if (r2 - r1 + 1) * (c2 - c1 + 1) > 100_000:
            raise _UnsupportedFormula(f"Aşırı büyük aralık: {range_token}")

        matrix: list[list[Any]] = []
        for r in range(r1, r2 + 1):
            row_vals: list[Any] = []
            for c in range(c1, c2 + 1):
                coord = f"{get_column_letter(c)}{r}"
                row_vals.append(self._eval_cell(target_ws.title, coord))
            matrix.append(row_vals)
        return matrix

    def _resolve_range_or_name(self, token_val: str, current_sheet: str) -> Any:
        # Adlandırılmış aralık kontrolü
        if "!" not in token_val and ":" not in token_val and not _CELL_COORD_RE.match(token_val):
            dn = self.wb.defined_names.get(token_val)
            if dn is not None and getattr(dn, "attr_text", None):
                attr = str(dn.attr_text).strip()
                if "," in attr:
                    raise _UnsupportedFormula(f"Çok parçalı adlandırılmış aralık: {token_val}")
                return self._expand_range(attr, current_sheet)
            raise _UnsupportedFormula(f"Bilinmeyen ad/başvuru: {token_val}")

        if ":" in token_val.split("!", 1)[-1]:
            return _RangeValue(self._expand_range(token_val, current_sheet))

        sheet_part, ref_part = _split_sheet_prefix(token_val)
        if sheet_part and ("[" in sheet_part or ":" in sheet_part):
            raise _UnsupportedFormula(f"Dış/3B başvuru: {token_val}")
        target_sheet = current_sheet if sheet_part is None else _unquote_sheet_name(sheet_part)
        m = _CELL_COORD_RE.match(ref_part)
        if not m:
            raise _UnsupportedFormula(f"Bilinmeyen başvuru: {token_val}")
        return self._eval_cell(target_sheet, f"{m.group(2)}{m.group(4)}")

    def evaluate_formula(self, formula: str, current_sheet: str) -> Any:
        if not formula or not formula.startswith("="):
            return formula
        try:
            tok = Tokenizer(formula)
        except Exception as exc:
            raise _UnsupportedFormula(f"Formül ayrıştırılamadı: {formula}") from exc

        tokens = [t for t in tok.items if t.type != Token.WSPACE]
        pos = 0

        def peek() -> Optional[Token]:
            return tokens[pos] if pos < len(tokens) else None

        def consume() -> Token:
            nonlocal pos
            t = tokens[pos]
            pos += 1
            return t

        def parse_comparison() -> Any:
            left = parse_concat()
            while (t := peek()) is not None and t.type == Token.OP_IN and t.value in ("=", "<>", "<", "<=", ">", ">="):
                op = consume().value
                right = parse_concat()
                left = self._apply_comparison(op, left, right)
            return left

        def parse_concat() -> Any:
            left = parse_add()
            while (t := peek()) is not None and t.type == Token.OP_IN and t.value == "&":
                consume()
                right = parse_add()
                l_s = "" if left is None else str(left)
                r_s = "" if right is None else str(right)
                left = l_s + r_s
            return left

        def parse_add() -> Any:
            left = parse_mul()
            while (t := peek()) is not None and t.type == Token.OP_IN and t.value in ("+", "-"):
                op = consume().value
                right = parse_mul()
                a, b = self._to_number(left), self._to_number(right)
                left = self._clean_number(a + b if op == "+" else a - b)
            return left

        def parse_mul() -> Any:
            left = parse_pow()
            while (t := peek()) is not None and t.type == Token.OP_IN and t.value in ("*", "/"):
                op = consume().value
                right = parse_pow()
                a, b = self._to_number(left), self._to_number(right)
                if op == "/":
                    if b == 0:
                        raise _FormulaError("#DIV/0!", "Sıfıra bölme hatası")
                    left = self._clean_number(a / b)
                else:
                    left = self._clean_number(a * b)
            return left

        def parse_pow() -> Any:
            left = parse_unary()
            if (t := peek()) is not None and t.type == Token.OP_IN and t.value == "^":
                consume()
                right = parse_pow()
                a, b = self._to_number(left), self._to_number(right)
                left = self._clean_number(a**b)
            return left

        def parse_unary() -> Any:
            t = peek()
            if t is not None and t.type == Token.OP_PRE and t.value in ("+", "-"):
                op = consume().value
                val = parse_unary()
                num = self._to_number(val)
                return self._clean_number(-num if op == "-" else num)
            return parse_postfix()

        def parse_postfix() -> Any:
            val = parse_primary()
            while (t := peek()) is not None and t.type == Token.OP_POST and t.value == "%":
                consume()
                val = self._clean_number(self._to_number(val) / 100.0)
            return val

        def parse_primary() -> Any:
            t = peek()
            if t is None:
                raise _UnsupportedFormula("Beklenmeyen formül sonu")

            if t.type == Token.PAREN and t.subtype == Token.OPEN:
                consume()
                val = parse_comparison()
                closing = peek()
                if closing is None or closing.type != Token.PAREN or closing.subtype != Token.CLOSE:
                    raise _UnsupportedFormula("Kapanmamış parantez")
                consume()
                return val

            if t.type == Token.FUNC and t.subtype == Token.OPEN:
                func_name = consume().value[:-1].strip().upper()
                # IFERROR özel: hataları yakalayabilir
                if func_name == "IFERROR":
                    if (p := peek()) is not None and p.type == Token.FUNC and p.subtype == Token.CLOSE:
                        raise _UnsupportedFormula("IFERROR en az 2 argüman ister")
                    try:
                        first_val = parse_comparison()
                        first_err = None
                    except _FormulaError as fe:
                        first_val = None
                        first_err = fe
                    if (sep := peek()) is None or sep.type != Token.SEP:
                        raise _UnsupportedFormula("IFERROR ikinci argüman eksik")
                    consume()
                    fallback_val = parse_comparison()
                    closing = peek()
                    if closing is None or closing.type != Token.FUNC or closing.subtype != Token.CLOSE:
                        raise _UnsupportedFormula("IFERROR fazla argüman")
                    consume()
                    return fallback_val if first_err is not None else first_val

                args: list[Any] = []
                if (p := peek()) is not None and not (p.type == Token.FUNC and p.subtype == Token.CLOSE):
                    while True:
                        args.append(parse_comparison())
                        nxt = peek()
                        if nxt is not None and nxt.type == Token.SEP and nxt.subtype == Token.ARG:
                            consume()
                            continue
                        break
                closing = peek()
                if closing is None or closing.type != Token.FUNC or closing.subtype != Token.CLOSE:
                    raise _UnsupportedFormula(f"Fonksiyon kapanışı eksik: {func_name}")
                consume()
                return self._call_function(func_name, args)

            if t.type == Token.OPERAND:
                consume()
                if t.subtype == Token.NUMBER:
                    s = t.value
                    return float(s) if ("." in s or "e" in s.lower()) else int(s)
                if t.subtype == Token.TEXT:
                    raw = t.value
                    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
                        return raw[1:-1].replace('""', '"')
                    return raw
                if t.subtype == Token.LOGICAL:
                    return t.value.upper() == "TRUE"
                if t.subtype == Token.ERROR:
                    raise _FormulaError(t.value, f"Formül sabiti hatası: {t.value}")
                if t.subtype == Token.RANGE:
                    res = self._resolve_range_or_name(t.value, current_sheet)
                    if isinstance(res, list):
                        return _RangeValue(res)
                    return res

            raise _UnsupportedFormula(f"Desteklenmeyen simge: {t.value} ({t.type}/{t.subtype})")

        value = parse_comparison()
        if pos != len(tokens):
            raise _UnsupportedFormula(f"Ayrıştırılmayan kuyruk: {tokens[pos].value}")
        if isinstance(value, _RangeValue):
            # Tek hücre aralığıysa değerini döndür
            if len(value.matrix) == 1 and len(value.matrix[0]) == 1:
                return value.matrix[0][0]
            raise _UnsupportedFormula("Dizi/aralık tek hücreye sığmadı")
        return value

    @staticmethod
    def _apply_comparison(op: str, left: Any, right: Any) -> bool:
        if left is None and isinstance(right, (int, float)):
            left = 0
        elif right is None and isinstance(left, (int, float)):
            right = 0
        elif left is None and isinstance(right, str):
            left = ""
        elif right is None and isinstance(left, str):
            right = ""

        cmp_ops = {
            "=": operator.eq,
            "<>": operator.ne,
            "<": operator.lt,
            "<=": operator.le,
            ">": operator.gt,
            ">=": operator.ge,
        }
        fn = cmp_ops.get(op)
        if fn is None:
            raise _UnsupportedFormula(f"Karşılaştırma hatası: {op}")

        if isinstance(left, str) and isinstance(right, str):
            return bool(fn(left.casefold(), right.casefold()))
        if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool):
            return bool(fn(float(left), float(right)))
        try:
            lhs_any: Any = left
            rhs_any: Any = right
            return bool(fn(lhs_any, rhs_any))
        except TypeError:
            return op == "<>"

    def _iter_numeric_args(self, args: list[Any]) -> list[float]:
        nums: list[float] = []
        for a in args:
            if isinstance(a, _RangeValue):
                for cell_val in a.flat():
                    if isinstance(cell_val, (int, float)) and not isinstance(cell_val, bool):
                        nums.append(float(cell_val))
                    elif isinstance(cell_val, str) and cell_val.strip() in _EXCEL_ERROR_TOKENS:
                        raise _FormulaError(cell_val.strip(), "Aralıkta hata değeri var")
            elif a is None or a == "":
                continue
            else:
                nums.append(self._to_number(a))
        return nums

    def _matches_criteria(self, val: Any, criteria: Any) -> bool:
        if isinstance(criteria, str):
            crit = criteria.strip()
            for op in ("<>", "<=", ">=", "=", "<", ">"):
                if crit.startswith(op):
                    rhs_raw = crit[len(op) :].strip()
                    try:
                        rhs: Any = float(rhs_raw)
                    except ValueError:
                        rhs = rhs_raw
                    return self._apply_comparison(op, val, rhs)
            return self._apply_comparison("=", val, crit)
        return self._apply_comparison("=", val, criteria)

    def _call_function(self, name: str, args: list[Any]) -> Any:
        if name == "SUM":
            return self._clean_number(sum(self._iter_numeric_args(args)))
        if name in ("AVERAGE", "AVG"):
            nums = self._iter_numeric_args(args)
            if not nums:
                raise _FormulaError("#DIV/0!", "AVERAGE boş aralık")
            return self._clean_number(sum(nums) / len(nums))
        if name == "MIN":
            nums = self._iter_numeric_args(args)
            return self._clean_number(min(nums)) if nums else 0
        if name == "MAX":
            nums = self._iter_numeric_args(args)
            return self._clean_number(max(nums)) if nums else 0
        if name == "COUNT":
            return len(self._iter_numeric_args(args))
        if name == "COUNTA":
            cnt = 0
            for a in args:
                if isinstance(a, _RangeValue):
                    cnt += sum(1 for v in a.flat() if v not in (None, ""))
                elif a not in (None, ""):
                    cnt += 1
            return cnt
        if name == "COUNTBLANK":
            cnt = 0
            for a in args:
                if isinstance(a, _RangeValue):
                    cnt += sum(1 for v in a.flat() if v in (None, ""))
                elif a in (None, ""):
                    cnt += 1
            return cnt
        if name == "PRODUCT":
            nums = self._iter_numeric_args(args)
            if not nums:
                return 0
            prod = 1.0
            for n in nums:
                prod *= n
            return self._clean_number(prod)
        if name == "SUMPRODUCT":
            if not args:
                raise _UnsupportedFormula("SUMPRODUCT boş")
            arrays: list[Sequence[float]] = []
            for a in args:
                if isinstance(a, _RangeValue):
                    arrays.append([
                        float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
                        for v in a.flat()
                    ])
                else:
                    arrays.append([self._to_number(a)])
            length = len(arrays[0])
            if any(len(arr) != length for arr in arrays):
                raise _FormulaError("#VALUE!", "SUMPRODUCT boyut uyumsuzluğu")
            total = sum(math.prod(arr[i] for arr in arrays) for i in range(length))
            return self._clean_number(total)
        if name == "COUNTIF" and len(args) == 2:
            rng, crit = args[0], args[1]
            vals = rng.flat() if isinstance(rng, _RangeValue) else [rng]
            return sum(1 for v in vals if self._matches_criteria(v, crit))
        if name == "SUMIF" and len(args) in (2, 3):
            rng = args[0].flat() if isinstance(args[0], _RangeValue) else [args[0]]
            crit = args[1]
            sum_rng = (
                (args[2].flat() if isinstance(args[2], _RangeValue) else [args[2]])
                if len(args) == 3
                else rng
            )
            total = 0.0
            for v, sv in zip(rng, sum_rng):
                if self._matches_criteria(v, crit) and isinstance(sv, (int, float)) and not isinstance(sv, bool):
                    total += float(sv)
            return self._clean_number(total)
        if name == "ROUND" and len(args) == 2:
            val = self._to_number(args[0])
            digits = int(self._to_number(args[1]))
            # Excel yarımı sıfırdan uzağa yuvarlar
            factor = 10**digits
            shifted = val * factor
            rounded = math.floor(shifted + 0.5) if shifted >= 0 else math.ceil(shifted - 0.5)
            return self._clean_number(rounded / factor)
        if name == "ROUNDUP" and len(args) == 2:
            val = self._to_number(args[0])
            digits = int(self._to_number(args[1]))
            factor = 10**digits
            shifted = val * factor
            res = math.ceil(shifted) if shifted >= 0 else math.floor(shifted)
            return self._clean_number(res / factor)
        if name == "ROUNDDOWN" and len(args) == 2:
            val = self._to_number(args[0])
            digits = int(self._to_number(args[1]))
            factor = 10**digits
            return self._clean_number(math.trunc(val * factor) / factor)
        if name == "ABS" and len(args) == 1:
            return self._clean_number(abs(self._to_number(args[0])))
        if name == "INT" and len(args) == 1:
            return int(math.floor(self._to_number(args[0])))
        if name == "MOD" and len(args) == 2:
            a, b = self._to_number(args[0]), self._to_number(args[1])
            if b == 0:
                raise _FormulaError("#DIV/0!", "MOD sıfıra bölme")
            return self._clean_number(a % b)
        if name == "POWER" and len(args) == 2:
            return self._clean_number(self._to_number(args[0]) ** self._to_number(args[1]))
        if name == "SQRT" and len(args) == 1:
            v = self._to_number(args[0])
            if v < 0:
                raise _FormulaError("#NUM!", "Negatif SQRT")
            return self._clean_number(math.sqrt(v))
        if name == "LOG10" and len(args) == 1:
            v = self._to_number(args[0])
            if v <= 0:
                raise _FormulaError("#NUM!", "Pozitif olmayan LOG10")
            return self._clean_number(math.log10(v))
        if name == "IF" and len(args) in (2, 3):
            cond = self._to_bool(args[0])
            return args[1] if cond else (args[2] if len(args) == 3 else False)
        if name == "IFS" and len(args) >= 2 and len(args) % 2 == 0:
            for i in range(0, len(args), 2):
                if self._to_bool(args[i]):
                    return args[i + 1]
            raise _FormulaError("#N/A", "IFS hiçbir koşula uymadı")
        if name == "AND":
            flat: list[Any] = []
            for a in args:
                flat.extend(a.flat() if isinstance(a, _RangeValue) else [a])
            return all(self._to_bool(v) for v in flat if v is not None)
        if name == "OR":
            flat = []
            for a in args:
                flat.extend(a.flat() if isinstance(a, _RangeValue) else [a])
            return any(self._to_bool(v) for v in flat if v is not None)
        if name == "NOT" and len(args) == 1:
            return not self._to_bool(args[0])
        if name == "ISBLANK" and len(args) == 1:
            return args[0] is None or args[0] == ""
        if name == "ISNUMBER" and len(args) == 1:
            return isinstance(args[0], (int, float)) and not isinstance(args[0], bool)
        if name == "ISTEXT" and len(args) == 1:
            return isinstance(args[0], str)
        if name == "LEN" and len(args) == 1:
            return len("" if args[0] is None else str(args[0]))
        if name == "TRIM" and len(args) == 1:
            return " ".join(("" if args[0] is None else str(args[0])).split())
        if name == "UPPER" and len(args) == 1:
            return ("" if args[0] is None else str(args[0])).upper()
        if name == "LOWER" and len(args) == 1:
            return ("" if args[0] is None else str(args[0])).lower()
        if name in ("CONCAT", "CONCATENATE"):
            parts: list[str] = []
            for a in args:
                if isinstance(a, _RangeValue):
                    parts.extend("" if v is None else str(v) for v in a.flat())
                elif a is not None:
                    parts.append(str(a))
            return "".join(parts)

        raise _UnsupportedFormula(f"Desteklenmeyen fonksiyon: {name}")


class _RangeValue:
    def __init__(self, matrix: list[list[Any]]) -> None:
        self.matrix = matrix

    def flat(self) -> list[Any]:
        return [v for row in self.matrix for v in row]


def evaluate_workbook_formulas(wb: openpyxl.Workbook) -> dict[str, Any]:
    """Çalışma kitabındaki tüm formülleri değerlendirir ve özet durum döndürür."""
    evaluator = _WorkbookFormulaEvaluator(wb)
    values: dict[tuple[str, str], Any] = {}
    unrecalculated: list[dict[str, str]] = []
    formula_errors: list[dict[str, str]] = []
    formula_count = 0

    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                val = cell.value
                if isinstance(val, ArrayFormula) and isinstance(val.text, str) and val.text.startswith("="):
                    formula_text = val.text
                elif isinstance(val, str) and val.startswith("="):
                    formula_text = val
                else:
                    continue

                formula_count += 1
                coord = cell.coordinate
                try:
                    computed = evaluator._eval_cell(ws.title, coord)
                    if isinstance(computed, (datetime, date)):
                        computed = computed.isoformat()
                    values[(ws.title, coord)] = computed
                except _FormulaError as fe:
                    formula_errors.append({
                        "sheet": ws.title,
                        "cell": coord,
                        "formula": formula_text,
                        "error": fe.code,
                        "reason": fe.message,
                    })
                except _UnsupportedFormula as ue:
                    unrecalculated.append({
                        "sheet": ws.title,
                        "cell": coord,
                        "formula": formula_text,
                        "reason": str(ue),
                    })

    return {
        "formula_count": formula_count,
        "evaluated_count": len(values),
        "values": values,
        "unrecalculated_formulas": unrecalculated,
        "formula_errors": formula_errors,
    }


def _find_libreoffice_bin() -> Optional[str]:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    for cand in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if Path(cand).exists():
            return cand
    return None


def _try_libreoffice_recalc(
    xlsx_path: Path,
    targets: list[dict[str, str]],
) -> Optional[dict[tuple[str, str], Any]]:
    """LibreOffice mevcutsa Python motorunun çözemediği formülleri başsız kipte hesaplar."""
    soffice = _find_libreoffice_bin()
    if not soffice:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="iz_calc_") as tmp_dir:
            tmp_out = Path(tmp_dir)
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", "xlsx", "--outdir", str(tmp_out), str(xlsx_path)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            converted = tmp_out / xlsx_path.name
            if proc.returncode != 0 or not converted.exists():
                return None
            wb_val = openpyxl.load_workbook(converted, data_only=True)
            try:
                resolved: dict[tuple[str, str], Any] = {}
                for item in targets:
                    ws = wb_val[item["sheet"]] if item["sheet"] in wb_val.sheetnames else None
                    if ws is None:
                        continue
                    v = ws[item["cell"]].value
                    if v is None or (isinstance(v, str) and v.strip() in _EXCEL_ERROR_TOKENS):
                        return None
                    resolved[(item["sheet"], item["cell"])] = v
                return resolved
            finally:
                wb_val.close()
    except Exception:
        return None


def _resolve_sheet_xml_paths(zf: zipfile.ZipFile) -> dict[str, str]:
    """`workbook.xml` ve `workbook.xml.rels` üzerinden sayfa adını ZIP iç yoluna eşler."""
    mapping: dict[str, str] = {}
    if "xl/workbook.xml" not in zf.namelist() or "xl/_rels/workbook.xml.rels" not in zf.namelist():
        return mapping

    rels_root = etree.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_targets: dict[str, str] = {}
    for rel in rels_root.xpath(".//r:Relationship", namespaces={"r": _PKG_REL_NS}):
        rid = rel.get("Id")
        target = rel.get("Target") or ""
        if rid and target:
            clean = target.lstrip("/")
            if not clean.startswith("xl/"):
                clean = f"xl/{clean}"
            rel_targets[rid] = clean

    wb_root = etree.fromstring(zf.read("xl/workbook.xml"))
    for sh in wb_root.xpath(".//s:sheet", namespaces={"s": _SS_NS}):
        name = sh.get("name")
        rid = sh.get(f"{{{_R_NS}}}id")
        if name and rid and rid in rel_targets:
            mapping[name] = rel_targets[rid]
    return mapping


def _sync_ooxml_cached_values(
    xlsx_path: Path,
    eval_values: dict[tuple[str, str], Any],
) -> None:
    """Hesaplanan değerleri `<v>` olarak yazar; hesaplanamayan formüllerden eski `<v>` önbelleğini temizler."""
    raw_bytes = xlsx_path.read_bytes()
    in_buf = io.BytesIO(raw_bytes)
    out_buf = io.BytesIO()
    ns = {"s": _SS_NS}

    with zipfile.ZipFile(in_buf, "r") as zin:
        sheet_xml_map = _resolve_sheet_xml_paths(zin)
        path_to_sheet = {v: k for k, v in sheet_xml_map.items()}

        with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                sheet_name = path_to_sheet.get(item.filename)
                if sheet_name is not None:
                    root = etree.fromstring(data)
                    changed = False
                    for c in root.xpath(".//s:c", namespaces=ns):
                        f_node = c.find("s:f", namespaces=ns)
                        if f_node is None:
                            continue
                        coord = c.get("r")
                        if not coord:
                            continue
                        key = (sheet_name, coord)
                        v_node = c.find("s:v", namespaces=ns)
                        if key in eval_values:
                            val = eval_values[key]
                            if v_node is None:
                                v_node = etree.SubElement(c, f"{{{_SS_NS}}}v")
                            if isinstance(val, bool):
                                c.set("t", "b")
                                v_node.text = "1" if val else "0"
                            elif isinstance(val, (int, float)):
                                c.set("t", "n")
                                v_node.text = repr(val) if isinstance(val, float) else str(val)
                            elif val is None:
                                c.set("t", "str")
                                v_node.text = ""
                            else:
                                c.set("t", "str")
                                v_node.text = str(val)
                            changed = True
                        else:
                            # Hesaplanamayan/hatalı formülde eski önbellek değerini doğrulanmış gibi saklama
                            if v_node is not None:
                                c.remove(v_node)
                                if c.get("t") in {"n", "b", "str", "e"}:
                                    del c.attrib["t"]
                                changed = True
                    if changed:
                        data = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
                zout.writestr(item, data)

    xlsx_path.write_bytes(out_buf.getvalue())


def polish_excel_file_with_report(xlsx_path: Path) -> dict[str, Any]:
    """Diskteki bir `.xlsx` dosyasını biçimlendirir, formülleri yeniden hesaplar ve doğrulama raporu döner."""
    path = Path(xlsx_path)
    if not path.exists() or path.suffix.lower() != ".xlsx":
        return {
            "ok": False,
            "path": str(path),
            "formula_count": 0,
            "recalculated": False,
            "evaluated_count": 0,
            "unrecalculated_formulas": [],
            "formula_errors": [],
            "warnings": ["Geçerli bir .xlsx dosyası bulunamadı."],
            "engine": "none",
        }

    wb = openpyxl.load_workbook(path)
    try:
        for ws in wb.worksheets:
            style_worksheet(ws, force_style=False)

        eval_info = evaluate_workbook_formulas(wb)
        wb.calculation.calcMode = "auto"
        wb.calculation.fullCalcOnLoad = True
        wb.save(path)
    finally:
        wb.close()

    values: dict[tuple[str, str], Any] = dict(eval_info["values"])
    unrecalculated: list[dict[str, str]] = list(eval_info["unrecalculated_formulas"])
    formula_errors: list[dict[str, str]] = list(eval_info["formula_errors"])
    engine = "python_evaluator" if eval_info["formula_count"] > 0 else "none"

    if unrecalculated and not formula_errors:
        lo_values = _try_libreoffice_recalc(path, unrecalculated)
        if lo_values is not None:
            values.update(lo_values)
            unrecalculated = []
            engine = "libreoffice"

    if eval_info["formula_count"] > 0:
        _sync_ooxml_cached_values(path, values)

    warnings: list[str] = []
    if unrecalculated:
        sample = ", ".join(f"{x['sheet']}!{x['cell']} ({x['formula']})" for x in unrecalculated[:3])
        warnings.append(
            f"Excel'deki {len(unrecalculated)} formül ortamda desteklenen bir hesaplama motoruyla "
            f"yeniden hesaplanamadı; eski önbellek değerleri temizlendi: {sample}"
        )
    if formula_errors:
        sample = ", ".join(f"{x['sheet']}!{x['cell']}: {x['error']}" for x in formula_errors[:3])
        warnings.append(f"Excel formüllerinde {len(formula_errors)} hesaplama hatası saptandı: {sample}")

    recalculated = (eval_info["formula_count"] == 0) or (not unrecalculated and not formula_errors)
    return {
        "ok": True,
        "path": str(path),
        "formula_count": eval_info["formula_count"],
        "recalculated": recalculated,
        "evaluated_count": len(values),
        "unrecalculated_formulas": unrecalculated,
        "formula_errors": formula_errors,
        "warnings": warnings,
        "engine": engine,
    }


def polish_excel_file(xlsx_path: Path) -> bool:
    """Diskteki bir .xlsx dosyasını okur, gerekiyorsa kurumsal stil ve sayı formatı uygular."""
    return bool(polish_excel_file_with_report(xlsx_path).get("ok"))


def _currency_number_format(unit: str) -> str:
    u = (unit or "").strip().upper()
    if u in {"TL", "TRY", "₺"}:
        return '#,##0.00 "TL"'
    if u in {"USD", "$"}:
        return '#,##0.00 "USD"'
    if u in {"EUR", "€"}:
        return '#,##0.00 "EUR"'
    if u in {"%", "YUZDE"}:
        return "0.00%"
    return "#,##0.00"


def build_corporate_excel_report(
    output_path: Path | str,
    *,
    report_title: str,
    project_name: str = "İstanbulzemin Kurumsal Arşiv Analizi",
    task_id: Optional[str] = None,
    version_label: str = "v1.0",
    status: str = "completed",
    currency_or_unit: str = "TL",
    scope_summary: str = "Aktif arşiv belgeleri ve doğrulanmış kaynak kayıtları",
    filters: Optional[list[str]] = None,
    data_rows: Optional[list[dict[str, Any]]] = None,
    assumptions: Optional[list[dict[str, Any]]] = None,
    calculation_specs: Optional[list[dict[str, Any]]] = None,
    citations: Optional[list[dict[str, Any]]] = None,
    warnings: Optional[list[str]] = None,
    inconsistencies: Optional[list[str]] = None,
    coverage: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """§12.2 & §12.5 Kurumsal 5 sayfalı Excel (.xlsx) raporu üretir, formülleri hesaplar ve manifest döner.

    Sayfalar:
    1. Özet        — Ana sonuçlar (dinamik formüller), grafik, kapsam/filtreler ve renk anahtarı
    2. Veriler     — Kaynak ham veriler ve satır bazlı kaynak kimliği (belirsiz değer sessizce 0 yapılmaz)
    3. Hesaplamalar — Kaynak veri, varsayım ve hesaplanan değerin ayrı sütunlarda gösterimi + kontrol toplamı
    4. Kaynaklar   — Dosya / Sürüm / SHA-256 / Sayfa-Hücre / Web URL ve Erişim Tarihi eşleştirmesi
    5. Kontroller  — Eksik alanlar, tutarsızlıklar, formül yeniden hesaplama ve manifest durumu
    """
    from openpyxl.chart import BarChart, Reference
    from services.output_validator import validate_output_file
    from services.report_manifest import build_report_manifest, normalize_manifest_sources

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    date_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    clean_filters = [str(f).strip() for f in (filters or []) if str(f).strip()]
    clean_warnings = [str(w).strip() for w in (warnings or []) if str(w).strip()]
    clean_incons = [str(x).strip() for x in (inconsistencies or []) if str(x).strip()]
    norm_sources = normalize_manifest_sources(citations)

    # 1) Veriler girdilerini hazırla (varsayılan veya gelen satırlar)
    rows_input: list[dict[str, Any]] = list(data_rows or [])
    if not rows_input:
        rows_input = [
            {
                "item": "Kayıtlı Veri Satırı Bulunmadı",
                "unit": currency_or_unit,
                "value": None,
                "kind": "Kaynak Veri",
                "source_ref": norm_sources[0]["source_ref"] if norm_sources else "—",
                "source_detail": norm_sources[0]["file_name"] if norm_sources else "Kaynak belirtilmedi",
                "note": "Belirsiz / Eksik — sessiz sıfır doldurulmadı",
            }
        ]

    wb = openpyxl.Workbook()
    ws_ozet = wb.active
    if not isinstance(ws_ozet, Worksheet):
        ws_ozet = wb.create_sheet("Özet", 0)
    ws_ozet.title = "Özet"
    ws_veriler = wb.create_sheet("Veriler")
    ws_hesap = wb.create_sheet("Hesaplamalar")
    ws_kaynak = wb.create_sheet("Kaynaklar")
    ws_kontrol = wb.create_sheet("Kontroller")

    # ------------------------------------------------------------------
    # Sayfa 2: Veriler
    # ------------------------------------------------------------------
    _STANDARD_ROW_KEYS = {
        "item", "label", "unit", "value", "kind", "source_ref", "source_detail",
        "note", "multiplier", "calc_note",
    }
    extra_cols: list[str] = []
    for item in rows_input:
        for k in item.keys():
            ks = str(k).strip()
            if ks and ks not in _STANDARD_ROW_KEYS and ks not in extra_cols:
                extra_cols.append(ks)

    veriler_headers = [
        "Sıra",
        "Kalem / Konu",
        "Birim / Para Birimi",
        "Kaynak Değer",
        "Veri Türü",
        "Kaynak ID",
        "Belge / Sürüm / Hücre Konumu",
        "Veri Durumu / Not",
        *extra_cols,
    ]
    ws_veriler.append(veriler_headers)
    missing_fields: list[str] = []
    data_row_map: dict[str, int] = {}
    veriler_numeric_rows: list[int] = []

    for idx, item in enumerate(rows_input, start=1):
        label = str(item.get("item") or item.get("label") or f"Kalem {idx}").strip()
        unit = str(item.get("unit") or currency_or_unit).strip()
        raw_val = item.get("value")
        is_missing = raw_val is None or (isinstance(raw_val, str) and not raw_val.strip())
        if is_missing:
            # Belirsiz veriyi sessizce 0 yapma; None bırak ve eksik kaydına ekle
            cell_val: Any = None
            status_note = str(item.get("note") or "Belirsiz / Eksik (Sıfırla doldurulmadı)")
            missing_fields.append(f"Veriler!D{idx + 1} ({label}): Değer belirsiz/eksik; 0 ile doldurulmadı.")
        else:
            cell_val = raw_val
            status_note = str(item.get("note") or "Doğrulandı / Kaynaklı")

        v_kind = str(item.get("kind") or "Kaynak Veri")
        s_ref = str(item.get("source_ref") or (norm_sources[0]["source_ref"] if norm_sources else "K-00"))
        s_det = str(
            item.get("source_detail")
            or (
                f"{norm_sources[0]['file_name']} · {norm_sources[0]['location_label']}"
                if norm_sources
                else "Kaynak konumu belirtilmedi"
            )
        )
        row_cells: list[Any] = [idx, label, unit, cell_val, v_kind, s_ref, s_det, status_note]
        extra_formats: dict[int, str] = {}
        for offset_col, ek in enumerate(extra_cols, start=9):
            ev = item.get(ek)
            if isinstance(ev, str):
                s_ev = ev.strip()
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s_ev) and ("tarih" in ek.casefold() or "date" in ek.casefold()):
                    try:
                        ev = date.fromisoformat(s_ev)
                        extra_formats[offset_col] = "dd.mm.yyyy"
                    except ValueError:
                        pass
                elif s_ev.isascii() and s_ev.isdigit() and len(s_ev) >= 2 and s_ev.startswith("0"):
                    extra_formats[offset_col] = "@"
            elif isinstance(ev, (date, datetime)):
                extra_formats[offset_col] = "dd.mm.yyyy"
            row_cells.append(ev)

        ws_veriler.append(row_cells)
        cur_row = ws_veriler.max_row
        data_row_map[label] = cur_row
        if isinstance(cell_val, (int, float)) and not isinstance(cell_val, bool):
            ws_veriler.cell(cur_row, 4).number_format = _currency_number_format(unit)
            veriler_numeric_rows.append(cur_row)
        for c_i, fmt_str in extra_formats.items():
            ws_veriler.cell(cur_row, c_i).number_format = fmt_str

    style_worksheet(
        ws_veriler,
        title=f"{report_title} — Ham Kaynak Verileri",
        subtitle=f"Proje: {project_name} · Görev: {task_id or '—'} · Belirsiz değerler sıfırla doldurulmaz",
    )
    # Kurumsal başlık eklenince Veriler satırları 2 satır kayar (başlık+alt başlık -> veri başlığı 3. satır, ilk veri 4. satır)
    veriler_header_r = _detect_header_row(ws_veriler)
    veriler_first_data_r = veriler_header_r + 1
    veriler_last_data_r = ws_veriler.max_row

    # ------------------------------------------------------------------
    # Sayfa 3: Hesaplamalar (Kaynak Veri, Varsayım, Hesaplanan Değer ayrı)
    # ------------------------------------------------------------------
    hesap_headers = [
        "Sıra",
        "Hesaplama Kalemi",
        "Kaynak Veri (Referans)",
        "Varsayım / Çarpan",
        "Hesaplanan Değer",
        "Birim / Para Birimi",
        "Yöntem ve Açıklama",
        "Doğrulama Durumu",
    ]
    ws_hesap.append(hesap_headers)

    assumption_lookup: dict[str, tuple[Any, str]] = {}
    for a in assumptions or []:
        if isinstance(a, dict) and a.get("name"):
            assumption_lookup[str(a["name"]).strip()] = (
                a.get("value", 1),
                str(a.get("note") or a.get("unit") or ""),
            )

    calc_list = list(calculation_specs or [])
    if not calc_list:
        # Veriler sayfasındaki satırlardan otomatik satır-referanslı hesaplama oluştur
        for offset in range(len(rows_input)):
            src_r = veriler_first_data_r + offset
            item = rows_input[offset]
            label = str(item.get("item") or item.get("label") or f"Kalem {offset + 1}").strip()
            unit = str(item.get("unit") or currency_or_unit).strip()
            raw_val = item.get("value")
            has_num = isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool)
            mult = item.get("multiplier", 1)
            calc_list.append(
                {
                    "item": label,
                    "source_ref_cell": f"=Veriler!D{src_r}" if has_num else None,
                    "assumption": mult if has_num else None,
                    "formula": f"=C{{ROW}}*D{{ROW}}" if has_num else None,
                    "unit": unit,
                    "description": str(item.get("calc_note") or "Kaynak değer × katsayı/varsayım"),
                    "missing": not has_num,
                }
            )

    hesap_data_rows: list[int] = []
    for idx, spec in enumerate(calc_list, start=1):
        row_num_raw = idx + 1  # Başlık eklenmeden önceki satır no; style_worksheet 2 satır ekleyecek
        # Gerçek satır numarası style_worksheet sonrası +2 olacak; formülü doğrudan nihai koordinatlara değil,
        # mevcut satıra yazıp style_worksheet ile otomatik kaydıracağız!
        label = str(spec.get("item") or f"Hesap {idx}")
        unit = str(spec.get("unit") or currency_or_unit)
        is_miss = bool(spec.get("missing")) or spec.get("source_ref_cell") in (None, "")
        src_expr = spec.get("source_ref_cell")
        assump_val = spec.get("assumption", 1)
        raw_formula = spec.get("formula")
        if is_miss:
            formula_cell = None
            status_lbl = "Eksik — Hesaplanmadı"
        else:
            if isinstance(raw_formula, str) and raw_formula.strip():
                formula_cell = raw_formula.replace("{ROW}", str(row_num_raw))
            else:
                formula_cell = f"=C{row_num_raw}*D{row_num_raw}"
            status_lbl = "Formül Doğrulanacak"

        ws_hesap.append(
            [
                idx,
                label,
                src_expr,
                assump_val if not is_miss else None,
                formula_cell,
                unit,
                str(spec.get("description") or "Doğrulanmış kaynak hesaplaması"),
                status_lbl,
            ]
        )
        cur_r = ws_hesap.max_row
        hesap_data_rows.append(cur_r)
        if not is_miss:
            ws_hesap.cell(cur_r, 3).number_format = _currency_number_format(unit)
            ws_hesap.cell(cur_r, 5).number_format = _currency_number_format(unit)

    # Kontrol toplamı satırı
    first_h_raw = 2
    last_h_raw = max(first_h_raw, ws_hesap.max_row)
    has_any_calc_formula = any(
        isinstance(ws_hesap.cell(r, 5).value, str) and str(ws_hesap.cell(r, 5).value).startswith("=")
        for r in range(first_h_raw, last_h_raw + 1)
    )
    total_src_formula = f"=SUM(C{first_h_raw}:C{last_h_raw})" if has_any_calc_formula else None
    total_calc_formula = f"=SUM(E{first_h_raw}:E{last_h_raw})" if has_any_calc_formula else None
    ws_hesap.append(
        [
            "",
            "Kontrol Toplamı",
            total_src_formula,
            "",
            total_calc_formula,
            currency_or_unit,
            "Hesaplama satırları kontrol toplamı",
            "Kontrol Toplamı" if has_any_calc_formula else "Sayısal Toplam Yok",
        ]
    )
    total_h_raw = ws_hesap.max_row
    ws_hesap.cell(total_h_raw, 3).number_format = _currency_number_format(currency_or_unit)
    ws_hesap.cell(total_h_raw, 5).number_format = _currency_number_format(currency_or_unit)

    style_worksheet(
        ws_hesap,
        title=f"{report_title} — Hesaplamalar ve Varsayımlar",
        subtitle=f"Kaynak veri, varsayım ve hesaplanan değer ayrı sütunlardadır · Birim: {currency_or_unit}",
    )
    hesap_header_r = _detect_header_row(ws_hesap)
    hesap_first_r = hesap_header_r + 1
    hesap_total_r = ws_hesap.max_row
    hesap_last_data_r = max(hesap_first_r, hesap_total_r - 1)

    # ------------------------------------------------------------------
    # Sayfa 4: Kaynaklar
    # ------------------------------------------------------------------
    kaynak_headers = [
        "Kaynak ID",
        "Tür",
        "Dosya Adı / Başlık",
        "Sürüm ID",
        "SHA-256",
        "Sayfa / Bölüm / Hücre Konumu",
        "Web URL",
        "Erişim Tarihi",
    ]
    ws_kaynak.append(kaynak_headers)
    if norm_sources:
        for s in norm_sources:
            ws_kaynak.append(
                [
                    s["source_ref"],
                    "Web" if s["source_type"] == "web" else "Arşiv",
                    str(s["file_name"]),
                    str(s["version_id"]) if s["version_id"] is not None else "—",
                    str(s["sha256"] or "—"),
                    s["location_label"],
                    str(s["url"] or "—"),
                    str(s["accessed_at"] or "—"),
                ]
            )
    else:
        ws_kaynak.append(["—", "Yok", "Bağlı kaynak bulunamadı", "—", "—", "—", "—", "—"])
        missing_fields.append("Kaynaklar: Hiç arşiv veya web kaynak kaydı bağlanmadı.")

    style_worksheet(
        ws_kaynak,
        title=f"{report_title} — Kaynakça ve Sürüm İzleme",
        subtitle="Her satır dosya/sürüm/SHA ve sayfa/bölüm/hücre konumunu içerir",
    )

    # ------------------------------------------------------------------
    # Sayfa 1: Özet (Ana sonuçlar + Kapsam/Filtreler + Renk Anahtarı + Grafik)
    # ------------------------------------------------------------------
    ws_ozet.append(["Bölüm / Kalem", "Değer / Sonuç", "Birim / Referans", "Açıklama"])
    ws_ozet.append(["Proje", project_name, "—", "Çalışma kapsamı"])
    ws_ozet.append(["Tarih / Sürüm", f"{date_str} · {version_label}", version_label, "Rapor sürüm etiketi"])
    ws_ozet.append(["Görev Kimliği (task_id)", task_id or "—", "Manifest", "İzlenebilir görev kimliği"])
    ws_ozet.append(
        [
            "Kapsam ve Filtreler",
            scope_summary,
            ", ".join(clean_filters) if clean_filters else "Filtre yok",
            "Kullanılan sorgu/filtre kapsamı",
        ]
    )
    ws_ozet.append(
        [
            "Toplam Kaynak Değeri",
            f"=Hesaplamalar!C{hesap_total_r}" if has_any_calc_formula else None,
            currency_or_unit,
            "Hesaplamalar sayfasından kontrol toplamı",
        ]
    )
    if has_any_calc_formula:
        ws_ozet.cell(ws_ozet.max_row, 2).number_format = _currency_number_format(currency_or_unit)
    ws_ozet.append(
        [
            "Toplam Hesaplanan Sonuç",
            f"=Hesaplamalar!E{hesap_total_r}" if has_any_calc_formula else None,
            currency_or_unit,
            "Hesaplamalar sayfası nihai toplamı",
        ]
    )
    if has_any_calc_formula:
        ws_ozet.cell(ws_ozet.max_row, 2).number_format = _currency_number_format(currency_or_unit)
    ws_ozet.append(["Kayıtlı Kaynak Sayısı", len(norm_sources), "Adet", "Kaynaklar sayfası ile eşleşir"])
    if isinstance(coverage, dict) and coverage.get("provider_used"):
        ws_ozet.append(["Yanıt Sağlayıcısı", str(coverage.get("provider_used")), "Model / Yol", "Sohbet ve dışa aktarım tutarlılık kaydı"])
    ws_ozet.append(["Eksik / Uyarı Sayısı", len(missing_fields) + len(clean_warnings), "Adet", "Kontroller sayfasında listelenir"])
    ws_ozet.append(["", "", "", ""])
    ws_ozet.append(["Renk Anahtarı (Legend)", "Durum Sınıfı", "Örnek Etiket", "Anlamı"])
    ws_ozet.append(["Yeşil Dolgu", "Doğrulandı / Olumlu", "Doğrulandı", "Tüm kaynak/formül kontrolleri geçti"])
    ws_ozet.append(["Sarı Dolgu", "Uyarı / Kısmi", "Kısmi / Beklemede", "Eksik alan veya uyarı içeriyor"])
    ws_ozet.append(["Kırmızı Dolgu", "Hata / Olumsuz", "Hata / Uygunsuz", "Başarısız kontrol veya tutarsızlık"])
    ws_ozet.append(["Açık Gri / Boş", "Belirsiz / Eksik", "—", "Sessizce sıfırla doldurulmaz"])

    style_worksheet(
        ws_ozet,
        title=f"{report_title} — Yönetici Özeti",
        subtitle=f"Proje: {project_name} · Tarih: {date_str} · Durum: {status}",
    )

    # Renk anahtarı satırlarına gerçek örnek dolguları uygula
    legend_colors = {
        "Yesil Dolgu": (STATUS_POSITIVE_FILL, POSITIVE_FONT),
        "Sari Dolgu": (STATUS_WARNING_FILL, WARNING_FONT),
        "Kirmizi Dolgu": (STATUS_NEGATIVE_FILL, NEGATIVE_FONT),
        "Acik Gri / Bos": (ZEBRA_FILL, MUTED_FONT),
    }
    for r_i in range(1, ws_ozet.max_row + 1):
        k = normalize_turkish(str(ws_ozet.cell(r_i, 1).value or "").strip())
        if k in legend_colors:
            fill_obj, font_obj = legend_colors[k]
            ws_ozet.cell(r_i, 1).fill = fill_obj
            ws_ozet.cell(r_i, 1).font = font_obj

    # Özet sayfasına grafik ekle (Hesaplamalar sayfasındaki sayısal değerlerden)
    if has_any_calc_formula and hesap_last_data_r >= hesap_first_r:
        chart = BarChart()
        chart.type = "col"
        chart.style = 10
        chart.title = f"{report_title[:42]} — Kalem Karşılaştırması"
        chart.y_axis.title = currency_or_unit
        chart.x_axis.title = "Kalem"
        data_ref = Reference(ws_hesap, min_col=5, min_row=hesap_header_r, max_row=hesap_last_data_r)
        cats_ref = Reference(ws_hesap, min_col=2, min_row=hesap_first_r, max_row=hesap_last_data_r)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        chart.width = 16
        chart.height = 9
        ws_ozet.add_chart(chart, anchor="F4")

    # ------------------------------------------------------------------
    # Sayfa 5: Kontroller (Eksik alanlar, tutarsızlıklar, doğrulama)
    # ------------------------------------------------------------------
    ws_kontrol.append(["Kontrol No", "Kontrol Başlığı", "Durum", "Ayrıntı / Bulgu"])
    checks_rows: list[tuple[str, str, str]] = []
    checks_rows.append(
        (
            "Eksik Alan Denetimi",
            "Uyarı" if missing_fields else "Uygun",
            "; ".join(missing_fields) if missing_fields else "Eksik sayısal veri yok; belirsiz değer sessizce sıfırlanmadı.",
        )
    )
    checks_rows.append(
        (
            "Tutarsızlık / Uyarı Denetimi",
            "Uyarı" if (clean_incons or clean_warnings) else "Uygun",
            "; ".join(clean_incons + clean_warnings) if (clean_incons or clean_warnings) else "Rapor içi tutarsızlık saptanmadı.",
        )
    )
    checks_rows.append(
        (
            "Kaynak Bağlantı Denetimi",
            "Uygun" if norm_sources else "Hata",
            f"{len(norm_sources)} kaynak sürüm/konum kaydı Kaynaklar sayfasına yazıldı." if norm_sources else "Hiç kaynak kaydı bağlanmadı.",
        )
    )
    checks_rows.append(
        (
            "Görev Kimliği (task_id)",
            "Uygun" if task_id else "Uyarı",
            f"task_id={task_id}" if task_id else "Görev kimliği belirtilmedi.",
        )
    )
    for idx, (title_c, st_c, det_c) in enumerate(checks_rows, start=1):
        ws_kontrol.append([idx, title_c, st_c, det_c])

    style_worksheet(
        ws_kontrol,
        title=f"{report_title} — Doğrulama ve Tutarlılık Kontrolleri",
        subtitle="Eksik alanlar, tutarsızlıklar ve kaynak/formül doğrulama kayıtları",
    )

    wb.save(out_path)
    wb.close()

    # Tüm formülleri yeniden hesapla + OOXML önbelleğini senkronize et
    recalc_report = polish_excel_file_with_report(out_path)
    val_res = validate_output_file(
        out_path,
        spec={
            "file_type": "xlsx",
            "required_sheets": ["Özet", "Veriler", "Hesaplamalar", "Kaynaklar", "Kontroller"],
        },
        expected_type="xlsx",
    )
    if recalc_report.get("formula_errors"):
        val_res["valid"] = False
        err_list = list(val_res.get("errors") or [])
        for fe in recalc_report["formula_errors"]:
            err_list.append(f"Formül hatası ({fe.get('sheet')}!{fe.get('cell')}): {fe.get('error')}")
        val_res["errors"] = err_list

    manifest = build_report_manifest(
        report_title=report_title,
        file_path=out_path,
        task_id=task_id,
        project_name=project_name,
        version_label=version_label,
        status=status,
        citations=citations,
        calculations=[],
        warnings=clean_warnings + clean_incons + missing_fields,
        coverage=coverage,
        validation_result=val_res,
        recalculation_report=recalc_report,
    )

    return {
        "file_path": str(out_path),
        "file_name": out_path.name,
        "size_bytes": out_path.stat().st_size if out_path.exists() else 0,
        "sha256": manifest["file"]["sha256"],
        "status": status,
        "sheets": ["Özet", "Veriler", "Hesaplamalar", "Kaynaklar", "Kontroller"],
        "recalculated": bool(recalc_report.get("recalculated", False)),
        "formula_count": int(recalc_report.get("formula_count", 0)),
        "formula_errors": list(recalc_report.get("formula_errors") or []),
        "validation": val_res,
        "verified_badge": manifest["verification"]["verified_badge"],
        "verification": manifest["verification"],
        "report_manifest": manifest,
    }

