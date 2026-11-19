"""İstanbulzemin AI — Kurumsal Excel (.xlsx) Biçimlendirme ve Durum Renklendirme Yardımcısı.

Özellikler:
- Başlık bandı, kurumsal koyu yeşil/turkuaz tablo başlığı, ince kenarlıklar ve zebra satırlar uygular.
- Duruma/metne göre otomatik renk vurgusu yapar (örn. Aktif/Giriş/Tamamlandı -> yeşil,
  Ayrılış/Hata/Kritik -> kırmızı, Beklemede/Uyarı/Eksik -> kehribar, Toplam/Fark -> vurgu mavisi/yeşili).
- 10+ haneli T.C. Kimlik / Sicil / Fark / Tutar sayılarında Excel'in `3,67E+10` bilimsel gösterimini engeller.
- Tüm sütun genişliklerini içeriğe göre otomatik ayarlar, başlık satırını dondurur ve filtre ekler.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from models.catalog_model import normalize_turkish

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


def _detect_header_row(ws: Worksheet) -> int:
    """Tablo başlık satırını (1-indeksli) bulur."""
    merged_rows = {rng.min_row for rng in ws.merged_cells.ranges if rng.max_col > rng.min_col}
    for row_idx in range(1, min(ws.max_row, 8) + 1):
        if row_idx in merged_rows:
            continue
        non_empty = [
            ws.cell(row=row_idx, column=c).value
            for c in range(1, ws.max_column + 1)
            if ws.cell(row=row_idx, column=c).value not in (None, "")
        ]
        if len(non_empty) >= 2:
            return row_idx
    return 1


def _classify_status(text_val: str, col_header: str) -> Optional[str]:
    norm_val = normalize_turkish((text_val or "").strip().lower())
    if not norm_val or norm_val in {"-", "—", "yok"}:
        return None
    norm_hdr = normalize_turkish((col_header or "").strip().lower())

    # Uzun açıklamalarda yanlış pozitif olmaması için kısa/orta durum veya tarih içeren ayrılış alanları
    if any(tok in norm_val for tok in _NEGATIVE_TOKENS):
        return "negative"
    if any(tok in norm_val for tok in _WARNING_TOKENS):
        return "warning"
    if any(tok in norm_val for tok in _POSITIVE_TOKENS):
        return "positive"

    # İşten ayrılış tarihi doluysa kırmızı/uyarı vurgusu
    if "ayrilis" in norm_hdr and norm_val not in {"-", "—", "yok", "devam"}:
        return "negative"
    return None


def _fix_number_format(cell: Any, col_header: str) -> None:
    val = cell.value
    norm_hdr = normalize_turkish((col_header or "").lower())
    is_id_col = any(tok in norm_hdr for tok in _ID_HEADER_TOKENS)
    is_amount_col = any(tok in norm_hdr for tok in _AMOUNT_HEADER_TOKENS)

    if isinstance(val, str):
        s = val.strip()
        if s.isascii() and s.isdigit() and 6 <= len(s) <= 14 and not s.startswith("0"):
            val = int(s)
            cell.value = val
        else:
            return

    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return
    if getattr(cell, "number_format", "General") not in ("General", "", None):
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
            s = str(val)
            if s.startswith("="):
                s_len = 14
            else:
                # Çok satırlı hücrelerde en uzun satırı ölç
                s_len = max((len(line) for line in s.splitlines()), default=0)
            # Binlik ayraçlı sayılar için biraz pay ekle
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
    """Bir çalışma sayfasını kurumsal renkler, durum vurgusu ve okunaklı sayı biçimleriyle düzenler."""
    if ws.max_row < 1 or ws.max_column < 1:
        return ws

    if title and not ws.merged_cells.ranges and ws.cell(1, 1).value != title:
        ws.insert_rows(1, amount=2 if subtitle else 1)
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

    # Zaten YZ tarafından renkli biçimlendirilmiş mi kontrol et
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

                cell.border = CELL_BORDER
                _fix_number_format(cell, col_hdr)
                val = cell.value

                if not _has_custom_fill(cell):
                    status_kind = _classify_status(str(val or ""), col_hdr) if isinstance(val, str) else None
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
                if isinstance(val, (int, float)) and not isinstance(val, bool):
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
        # YZ kendi stilini kurmuşsa renkleri bozmadan yalnızca bilimsel gösterim ve eksik kenarlıkları koru
        for row_idx in range(header_row + 1, ws.max_row + 1):
            for col_idx in range(1, ws.max_column + 1):
                _fix_number_format(ws.cell(row=row_idx, column=col_idx), headers[col_idx - 1])

    _autofit_columns(ws, header_row)
    ws.views.sheetView[0].showGridLines = True
    return ws


def polish_excel_file(xlsx_path: Path) -> bool:
    """Diskteki bir .xlsx dosyasını okur, gerekiyorsa kurumsal stil ve sayı formatı uygular."""
    path = Path(xlsx_path)
    if not path.exists() or path.suffix.lower() != ".xlsx":
        return False
    wb = openpyxl.load_workbook(path)
    try:
        for ws in wb.worksheets:
            style_worksheet(ws, force_style=False)
        wb.save(path)
        return True
    finally:
        wb.close()
