"""İstanbulzemin AI — Kanıtlı Toplu Araştırma İçin Deterministik Excel Yazıcı ve Hücre Doğrulayıcı.

Tasarım ilkeleri:
- Her toplu liste isteğinde LLM'e openpyxl kodu yazdırmak yerine test edilmiş, deterministik bir yazıcı kullanır.
- Tüm sayfa adlarını geçerli Excel kurallarına uygun (`<= 31` karakter, yasaklı karakterler temizlenmiş, benzersiz) üretir.
- Önce tüm veriyi yazar, ardından biçimlendirir; başlık ve veri satırlarının içine ASLA birleştirilmiş hücre koymaz
  (`MergedCell` salt-okunur hatasını yapısal olarak imkânsız kılar).
- Arşiv metninden gelen değerleri metin olarak yazar; açıkça istenmedikçe formül üretmez ve formül enjeksiyonunu engeller.
- Dosyayı geçici konuma yazdıktan sonra tekrar açıp gerçek hücreleri doğrulanmış satır kümesiyle birebir karşılaştırır;
  kanıtsız veya sahte "Aktif / Tamamlandı" iddialarının yayımlanmasını engeller.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from models.catalog_model import normalize_turkish
from services.excel_formatter import (
    BODY_FONT,
    BOLD_FONT,
    CELL_BORDER,
    HEADER_BORDER,
    HEADER_FILL,
    HEADER_FONT,
    MUTED_FONT,
    NEGATIVE_FONT,
    POSITIVE_FONT,
    STATUS_NEGATIVE_FILL,
    STATUS_POSITIVE_FILL,
    STATUS_WARNING_FILL,
    WARNING_FONT,
    WHITE_FILL,
    ZEBRA_FILL,
)
from services.output_validator import compute_file_sha256, validate_output_file

_INVALID_SHEET_CHARS_RE = re.compile(r"[\[\]:*?/\\]")
_FORMULA_TRIGGER_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_FORBIDDEN_PLACEHOLDER_MARKERS = (
    "ornek sablon",
    "gercek veri yok",
    "malzeme 1",
    "belirtilecek",
)
_STRONG_POSITIVE_STATUS_MARKERS = (
    "egitimi tamamlandi",
    "egitim tamamlandi",
    "isg egitimi tamamlandi",
    "aktif",
    "gecerli",
    "uygun",
)


def sanitize_sheet_name(raw_name: str, existing: Optional[set[str]] = None) -> str:
    """Excel'in 31 karakter ve yasaklı karakter kurallarına uygun benzersiz sayfa adı üretir."""
    cleaned = _INVALID_SHEET_CHARS_RE.sub(" ", str(raw_name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" '")
    if not cleaned:
        cleaned = "Sayfa"
    base = cleaned[:31].strip(" '") or "Sayfa"
    if existing is None:
        return base
    lowered = {s.casefold() for s in existing}
    if base.casefold() not in lowered:
        existing.add(base)
        return base
    for idx in range(2, 100):
        suffix = f"_{idx}"
        cand = f"{base[: 31 - len(suffix)].rstrip()}{suffix}"
        if cand.casefold() not in lowered:
            existing.add(cand)
            return cand
    fallback = f"S_{len(existing) + 1}"[:31]
    existing.add(fallback)
    return fallback


def _safe_text_cell_value(val: Any, *, allow_formula: bool = False) -> Any:
    """Arşivden gelen değerleri metin olarak güvenle hazırlar; istenmeyen formül yorumunu engeller."""
    if val is None:
        return ""
    if isinstance(val, bool):
        return "Evet" if val else "Hayır"
    if isinstance(val, (int, float)):
        return val
    text = str(val).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    if not allow_formula and text.startswith(_FORMULA_TRIGGER_PREFIXES):
        # Tek tire ("-") veya negatif metin benzeri değerlerde formül yorumlanmasını önle
        if text.startswith("="):
            return f"'{text}"
    return text


def _write_cell_safe(ws: Worksheet, row_idx: int, col_idx: int, val: Any, *, allow_formula: bool = False) -> None:
    """Hücreyi birleşik hücre çakışması olmadan ve metin korumasıyla yazar."""
    cell: Any = ws.cell(row=row_idx, column=col_idx)
    safe_val = _safe_text_cell_value(val, allow_formula=allow_formula)
    if isinstance(safe_val, str):
        cell.number_format = "@"
        # openpyxl'in '=' ile başlayan metni formül sanmasını açıkça engelle
        if not allow_formula and safe_val.startswith("="):
            safe_val = f"'{safe_val}"
        cell.value = safe_val
        if cell.data_type == "f" and not allow_formula:
            cell.value = f"'{safe_val}"
            cell.data_type = "s"
    else:
        cell.value = safe_val


def _style_flat_table_sheet(
    ws: Worksheet,
    *,
    header_row: int = 1,
    status_col_indices: Optional[set[int]] = None,
    enable_filter: bool = True,
) -> None:
    """Veri yazıldıktan SONRA düz, filtrelenebilir tablo biçimlendirmesi uygular (ASLA hücre birleştirmez)."""
    max_row = ws.max_row
    max_col = ws.max_column
    if max_row < header_row or max_col < 1:
        return

    status_cols = status_col_indices or set()

    # Başlık satırı stili
    ws.row_dimensions[header_row].height = 24
    for c_idx in range(1, max_col + 1):
        cell: Any = ws.cell(row=header_row, column=c_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.border = HEADER_BORDER
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    # Veri satırları stili
    for r_idx in range(header_row + 1, max_row + 1):
        is_zebra = (r_idx - header_row) % 2 == 0
        row_fill = ZEBRA_FILL if is_zebra else WHITE_FILL
        ws.row_dimensions[r_idx].height = 20
        for c_idx in range(1, max_col + 1):
            cell: Any = ws.cell(row=r_idx, column=c_idx)
            cell.border = CELL_BORDER
            cell.fill = row_fill
            cell.font = BODY_FONT
            cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

            raw_s = str(cell.value or "").strip()
            norm_s = normalize_turkish(raw_s.lower())
            if raw_s in {"", "—", "Kayıtta belirtilmemiş"}:
                cell.font = MUTED_FONT
            elif c_idx in status_cols:
                if any(tok in norm_s for tok in ("dogrulanamadi", "imzasiz", "hata", "suresi dolmus", "reddedildi", "uygunsuz", "okunamadi", "kapsam disi")):
                    cell.fill = STATUS_NEGATIVE_FILL
                    cell.font = NEGATIVE_FONT
                elif any(tok in norm_s for tok in ("belirsiz", "celiskili", "kismi", "eksik", "bekliyor", "kayitta belirtilmemis")):
                    cell.fill = STATUS_WARNING_FILL
                    cell.font = WARNING_FONT
                elif any(tok in norm_s for tok in ("dogrulandi", "tamamlandi", "gecerli", "uygun", "katilim belgelendi", "kayitli")):
                    cell.fill = STATUS_POSITIVE_FILL
                    cell.font = POSITIVE_FONT

    # Otomatik sütun genişliği (güvenli alt/üst sınır)
    for c_idx in range(1, max_col + 1):
        col_letter = get_column_letter(c_idx)
        max_len = 10
        for r_idx in range(header_row, min(max_row, header_row + 400) + 1):
            v = ws.cell(row=r_idx, column=c_idx).value
            if v is not None:
                s = str(v)
                line_max = max((len(part) for part in s.splitlines()), default=0)
                if line_max > max_len:
                    max_len = line_max
        ws.column_dimensions[col_letter].width = min(52, max(12, max_len + 3))

    ws.freeze_panes = f"A{header_row + 1}"
    if enable_filter and max_row >= header_row:
        last_col = get_column_letter(max_col)
        ws.auto_filter.ref = f"A{header_row}:{last_col}{max_row}"


def _status_claim_is_grounded(row: dict[str, Any]) -> tuple[bool, str]:
    """Bir satırdaki olumlu/kesin durum iddiasının gerçek kanıtla desteklendiğini denetler."""
    status_text = str(row.get("status_value") or "").strip()
    norm_status = normalize_turkish(status_text.lower())
    evidence_list = list(row.get("evidence") or [])
    if not evidence_list:
        return False, f"'{row.get('display_name') or '?'}' satırı için hiç kanıt bağlantısı yok."

    # En az bir geçerli belge+sürüm+konum bağı olmalı
    valid_evs = [
        ev for ev in evidence_list
        if ev.get("doc_id") is not None
        and str(ev.get("file_name") or "").strip()
        and str(ev.get("location_label") or "").strip()
        and not bool(ev.get("is_template_or_blank"))
    ]
    if not valid_evs:
        return False, f"'{row.get('display_name') or '?'}' satırı geçerli (şablon olmayan) kaynak konumu içermiyor."

    # Olumlu / kesin durum iddiası (örn. "Aktif", "İSG Eğitimi Tamamlandı", "Geçerli") kanıt pasajıyla doğrulanmalı
    if any(tok in norm_status for tok in _STRONG_POSITIVE_STATUS_MARKERS):
        # İmzasız form veya salt şablon asla eğitim tamamlanmasına dönüşemez
        if "egitim" in norm_status and "tamamlandi" in norm_status:
            has_signed_training_ev = any(
                (ev.get("is_signed") is not False)
                and not bool(ev.get("is_template_or_blank"))
                and str(ev.get("role_in_doc") or "participant") not in {"trainer", "approver", "sample"}
                and any(
                    k in normalize_turkish(f"{ev.get('fact_type') or ''} {ev.get('fact_value') or ''} {ev.get('excerpt') or ''}".lower())
                    for k in ("tamamla", "katilim", "sertifika", "egitim", "oryantasyon", "belgelendi", "imza")
                )
                for ev in valid_evs
            )
            if not has_signed_training_ev:
                return (
                    False,
                    f"'{row.get('display_name') or '?'}' için '{status_text}' durumu imzalı eğitim katılım kanıtı ile desteklenmiyor.",
                )
        elif "aktif" in norm_status:
            has_active_ev = any(
                "aktif" in normalize_turkish(f"{ev.get('fact_value') or ''} {ev.get('excerpt') or ''}".lower())
                and not bool(ev.get("is_template_or_blank"))
                for ev in valid_evs
            )
            if not has_active_ev:
                return (
                    False,
                    f"'{row.get('display_name') or '?'}' için 'Aktif' durumu arşiv kanıt metninde doğrulanmadı.",
                )
        elif any(tok in norm_status for tok in ("gecerli", "uygun")):
            has_valid_ev = any(
                any(
                    k in normalize_turkish(f"{ev.get('fact_value') or ''} {ev.get('excerpt') or ''}".lower())
                    for k in ("gecerli", "uygun", "kalibre", "sertifika", "pass", "ok")
                )
                and not bool(ev.get("is_template_or_blank"))
                for ev in valid_evs
            )
            if not has_valid_ev:
                return (
                    False,
                    f"'{row.get('display_name') or '?'}' için '{status_text}' durumu kanıt metninde doğrulanmadı.",
                )

    return True, ""


def build_verified_bulk_excel(
    output_path: Path,
    *,
    dataset: dict[str, Any],
) -> dict[str, Any]:
    """Doğrulanmış toplu araştırma veri kümesinden filtrelenebilir, birleşik-hücresiz .xlsx yazar."""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    columns: list[dict[str, str]] = list(dataset.get("columns") or [])
    verified_rows: list[dict[str, Any]] = list(dataset.get("verified_rows") or [])
    event_rows: list[dict[str, Any]] = list(dataset.get("event_rows") or [])
    sources_rows: list[dict[str, Any]] = list(dataset.get("sources") or [])
    issues_rows: list[dict[str, Any]] = list(dataset.get("issues") or [])
    summary_meta: dict[str, Any] = dict(dataset.get("summary") or {})

    # Yazım öncesi kanıt kapısı: kanıtsız veya sahte olumlu durum varsa dosyayı üretmeden reddet
    pre_errors: list[str] = []
    for row in verified_rows:
        ok, err = _status_claim_is_grounded(row)
        if not ok:
            pre_errors.append(err)
        row_blob = normalize_turkish(" ".join(str(v or "") for v in (row.get("values") or {}).values()).lower())
        for marker in _FORBIDDEN_PLACEHOLDER_MARKERS:
            if marker in row_blob:
                pre_errors.append(
                    f"Doğrulanmış veri satırında yasaklı şablon/doldurma metni tespit edildi ('{marker}'): {row.get('display_name')}"
                )
    if pre_errors:
        raise ValueError("Kanıtsız veya tutarsız veri nedeniyle Excel üretimi reddedildi: " + " | ".join(pre_errors[:5]))

    wb = openpyxl.Workbook()
    used_names: set[str] = set()

    # 1) Özet sayfası
    ws_summary = wb.active
    if not isinstance(ws_summary, Worksheet):
        ws_summary = wb.create_sheet()
    ws_summary.title = sanitize_sheet_name("Özet", used_names)
    summary_headers = ["Alan", "Değer", "Açıklama"]
    for c_i, h in enumerate(summary_headers, start=1):
        _write_cell_safe(ws_summary, 1, c_i, h)

    summary_items = [
        ("Rapor Başlığı", summary_meta.get("title") or "Arşiv Toplu Araştırma Listesi", "Görev başlığı"),
        ("Görev Kimliği (task_id)", summary_meta.get("task_id") or "—", "Yeniden açılabilir görev kimliği"),
        ("Oluşturulma Zamanı", summary_meta.get("generated_at") or datetime.now().strftime("%Y-%m-%d %H:%M"), "Üretim zamanı"),
        ("Kullanılan Ölçüt", summary_meta.get("inclusion_criterion_label") or "—", "Ana listeye dahil edilme ölçütü"),
        ("Varlık Türü", summary_meta.get("entity_type_label") or "—", "Satır kapsamı"),
        ("Uygulanan Filtreler", summary_meta.get("filters_label") or "Filtre yok (tüm erişilebilir arşiv)", "Proje/tarih/firma filtreleri"),
        ("Tarama Kapsamı", summary_meta.get("coverage_label") or "—", "Tamamlanma ve kapsama durumu"),
        ("Toplam Erişilebilir Belge", int(summary_meta.get("total_accessible_docs") or 0), "Erişim yetkisi içindeki toplam katalog belgesi"),
        ("İncelenen Aday Belge", int(summary_meta.get("scanned_docs") or 0), "İki geçişte okunan/taranan aday belge sayısı"),
        ("İncelenen Ham Kayıt", int(summary_meta.get("inspected_records") or 0), "Belgelerden çıkarılan toplam aday/olay kaydı"),
        ("Doğrulanan Benzersiz Varlık", int(summary_meta.get("verified_entity_count") or len(verified_rows)), "Veriler sayfasındaki benzersiz doğrulanmış satır sayısı"),
        ("Doğrulanan Olay / Kayıt", int(summary_meta.get("verified_event_count") or len(event_rows)), "Olaylar sayfasındaki doğrulanmış olay/revizyon sayısı"),
        ("Belirsiz / Kapsam Dışı Kayıt", int(summary_meta.get("issue_record_count") or 0), "Eksikler sayfasında ayrılan kayıt sayısı"),
        ("Okunamayan / İndekslenmemiş Belge", int(summary_meta.get("unreadable_doc_count") or 0), "Eksikler sayfasında listelenen sorunlu belge sayısı"),
        ("İkinci Geçiş Hedefli Arama Sayısı", int(summary_meta.get("re_search_count") or 0), "Eksik alan / doğrulama için yapılan hedefli arama sayısı"),
        ("Veri Kümesi Sürümü", summary_meta.get("dataset_version") or "v1", "Sohbet özeti ile birebir aynı veri kümesi"),
    ]
    for r_i, (k_lbl, v_val, desc) in enumerate(summary_items, start=2):
        _write_cell_safe(ws_summary, r_i, 1, k_lbl)
        _write_cell_safe(ws_summary, r_i, 2, v_val)
        _write_cell_safe(ws_summary, r_i, 3, desc)
    _style_flat_table_sheet(ws_summary, header_row=1, status_col_indices=set(), enable_filter=False)
    for r_i in range(2, ws_summary.max_row + 1):
        ws_summary.cell(r_i, 1).font = BOLD_FONT

    # 2) Veriler sayfası (ana doğrulanmış varlık listesi — 1 satır = 1 benzersiz varlık, Satır Türü açık)
    ws_data = wb.create_sheet(title=sanitize_sheet_name("Veriler", used_names))
    col_keys = [c["key"] for c in columns]
    col_labels = [c["label"] for c in columns]
    for c_i, label in enumerate(col_labels, start=1):
        _write_cell_safe(ws_data, 1, c_i, label)

    status_col_idxs = {
        idx for idx, c in enumerate(columns, start=1)
        if any(tok in normalize_turkish(c["label"].lower()) for tok in ("durum", "dogrulama"))
    }
    for r_offset, row in enumerate(verified_rows, start=2):
        values_map = dict(row.get("values") or {})
        for c_i, key in enumerate(col_keys, start=1):
            _write_cell_safe(ws_data, r_offset, c_i, values_map.get(key, ""))
    _style_flat_table_sheet(ws_data, header_row=1, status_col_indices=status_col_idxs, enable_filter=True)

    # 3) Olaylar sayfası (aynı varlığa ait birden çok eğitim / revizyon / kalibrasyon kaydı ayrı olay satırları)
    event_sheet_name: Optional[str] = None
    event_columns: list[dict[str, str]] = list(dataset.get("event_columns") or [])
    if event_columns:
        ev_sheet_title = sanitize_sheet_name("Olaylar", used_names)
        event_sheet_name = ev_sheet_title
        ws_events = wb.create_sheet(title=ev_sheet_title)
        ev_keys = [c["key"] for c in event_columns]
        ev_labels = [c["label"] for c in event_columns]
        for c_i, label in enumerate(ev_labels, start=1):
            _write_cell_safe(ws_events, 1, c_i, label)
        ev_status_cols = {
            idx for idx, c in enumerate(event_columns, start=1)
            if any(tok in normalize_turkish(c["label"].lower()) for tok in ("durum", "imza"))
        }
        for r_offset, ev_row in enumerate(event_rows, start=2):
            ev_vals = dict(ev_row.get("values") or {})
            for c_i, key in enumerate(ev_keys, start=1):
                _write_cell_safe(ws_events, r_offset, c_i, ev_vals.get(key, ""))
        _style_flat_table_sheet(ws_events, header_row=1, status_col_indices=ev_status_cols, enable_filter=True)

    # 4) Kaynaklar sayfası
    ws_sources = wb.create_sheet(title=sanitize_sheet_name("Kaynaklar", used_names))
    src_headers = [
        "Belge ID",
        "Dosya Adı",
        "Sürüm ID",
        "SHA-256",
        "Sağlık Durumu",
        "Tarama Durumu",
        "Çıkarılan Kayıt",
        "İncelenen Konumlar",
        "Not / Hata Nedeni",
    ]
    for c_i, label in enumerate(src_headers, start=1):
        _write_cell_safe(ws_sources, 1, c_i, label)
    for r_offset, s in enumerate(sources_rows, start=2):
        _write_cell_safe(ws_sources, r_offset, 1, s.get("doc_id"))
        _write_cell_safe(ws_sources, r_offset, 2, s.get("file_name") or "")
        _write_cell_safe(ws_sources, r_offset, 3, s.get("version_id") if s.get("version_id") is not None else "—")
        _write_cell_safe(ws_sources, r_offset, 4, str(s.get("sha256") or "—")[:16])
        _write_cell_safe(ws_sources, r_offset, 5, s.get("health_status") or "")
        _write_cell_safe(ws_sources, r_offset, 6, s.get("scan_status") or "")
        _write_cell_safe(ws_sources, r_offset, 7, int(s.get("extracted_count") or 0))
        _write_cell_safe(ws_sources, r_offset, 8, s.get("locations_summary") or "—")
        _write_cell_safe(ws_sources, r_offset, 9, s.get("reason") or "")
    _style_flat_table_sheet(ws_sources, header_row=1, status_col_indices={5, 6}, enable_filter=True)

    # 5) Eksikler sayfası (belirsiz, çelişkili, kapsam dışı, imzasız, okunamayan belgeler)
    ws_issues = wb.create_sheet(title=sanitize_sheet_name("Eksikler", used_names))
    issue_headers = [
        "Kategori",
        "Kayıt / Belge Adı",
        "Durum",
        "Gerekçe / Açıklama",
        "Proje / Bağlam",
        "Kaynak Belge",
        "Sürüm ID",
        "Konum (Sayfa / Hücre)",
    ]
    for c_i, label in enumerate(issue_headers, start=1):
        _write_cell_safe(ws_issues, 1, c_i, label)
    for r_offset, iss in enumerate(issues_rows, start=2):
        _write_cell_safe(ws_issues, r_offset, 1, iss.get("category") or "")
        _write_cell_safe(ws_issues, r_offset, 2, iss.get("name") or "")
        _write_cell_safe(ws_issues, r_offset, 3, iss.get("status") or "")
        _write_cell_safe(ws_issues, r_offset, 4, iss.get("reason") or "")
        _write_cell_safe(ws_issues, r_offset, 5, iss.get("context") or "—")
        _write_cell_safe(ws_issues, r_offset, 6, iss.get("file_name") or "—")
        _write_cell_safe(ws_issues, r_offset, 7, iss.get("version_id") if iss.get("version_id") is not None else "—")
        _write_cell_safe(ws_issues, r_offset, 8, iss.get("location_label") or "—")
    _style_flat_table_sheet(ws_issues, header_row=1, status_col_indices={3}, enable_filter=True)

    wb.save(out_path)
    wb.close()

    sheet_names = [ws_summary.title, ws_data.title]
    if event_sheet_name:
        sheet_names.append(event_sheet_name)
    sheet_names.extend([ws_sources.title, ws_issues.title])

    return {
        "file_path": str(out_path),
        "file_name": out_path.name,
        "size_bytes": out_path.stat().st_size if out_path.exists() else 0,
        "sha256": compute_file_sha256(out_path),
        "sheets": sheet_names,
    }


def verify_bulk_excel_file(
    xlsx_path: Path,
    *,
    dataset: dict[str, Any],
) -> dict[str, Any]:
    """Geçici .xlsx dosyasını yeniden açıp gerçek hücreleri doğrulanmış satır kümesiyle karşılaştırır."""
    path = Path(xlsx_path)
    errors: list[str] = []
    warnings: list[str] = []

    columns: list[dict[str, str]] = list(dataset.get("columns") or [])
    verified_rows: list[dict[str, Any]] = list(dataset.get("verified_rows") or [])
    event_columns: list[dict[str, str]] = list(dataset.get("event_columns") or [])
    event_rows: list[dict[str, Any]] = list(dataset.get("event_rows") or [])
    required_sheets = ["Özet", "Veriler", "Kaynaklar", "Eksikler"]
    if event_columns:
        required_sheets.append("Olaylar")

    # 1) Yapısal temel doğrulama
    struct_val = validate_output_file(
        path,
        spec={
            "file_type": "xlsx",
            "required_sheets": required_sheets,
            "min_rows": 1,
        },
        expected_type="xlsx",
    )
    if not struct_val.get("valid"):
        errors.extend(struct_val.get("errors") or ["Temel XLSX yapısal doğrulaması başarısız."])
        return {
            "valid": False,
            "file_created": path.exists() and path.stat().st_size > 0,
            "content_verified": False,
            "errors": errors,
            "warnings": warnings,
            "checked_rows": 0,
            "checked_events": 0,
        }

    # 2) Kanıt kapısı yeniden kontrol
    for row in verified_rows:
        ok, err = _status_claim_is_grounded(row)
        if not ok:
            errors.append(err)

    # 3) Çalışma kitabını yeniden açıp gerçek hücreleri oku
    checked_rows = 0
    checked_events = 0
    wb = openpyxl.load_workbook(path, data_only=False)
    try:
        # Sayfa adı uzunluğu ve birleşik hücre kontrolü
        for ws in wb.worksheets:
            if len(ws.title) > 31:
                errors.append(f"Sayfa adı 31 karakterden uzun: '{ws.title}'")
            if ws.title in {"Veriler", "Olaylar", "Kaynaklar", "Eksikler"} and ws.merged_cells.ranges:
                errors.append(f"'{ws.title}' veri sayfasında yasaklı birleştirilmiş hücre bulundu.")

        # Veriler sayfası birebir hücre eşleşmesi
        ws_data = wb["Veriler"]
        expected_headers = [c["label"] for c in columns]
        actual_headers = [str(ws_data.cell(1, i).value or "").strip() for i in range(1, len(expected_headers) + 1)]
        if actual_headers != expected_headers:
            errors.append(f"Veriler sütun başlıkları uyuşmuyor: beklenen={expected_headers}, gerçek={actual_headers}")

        actual_data_row_count = max(0, ws_data.max_row - 1)
        if actual_data_row_count != len(verified_rows):
            errors.append(
                f"Veriler satır sayısı doğrulanmış küme ile uyuşmuyor: beklenen={len(verified_rows)}, gerçek={actual_data_row_count}"
            )
        else:
            col_keys = [c["key"] for c in columns]
            for idx, expected_row in enumerate(verified_rows, start=2):
                exp_vals = dict(expected_row.get("values") or {})
                for c_i, key in enumerate(col_keys, start=1):
                    actual_cell = ws_data.cell(idx, c_i)
                    actual_val = actual_cell.value
                    if actual_cell.data_type == "f":
                        errors.append(f"Veriler!{actual_cell.coordinate} beklenmeyen formül içeriyor: {actual_val}")
                    exp_clean = _safe_text_cell_value(exp_vals.get(key, ""), allow_formula=False)
                    act_str = "" if actual_val is None else str(actual_val).strip()
                    exp_str = "" if exp_clean is None else str(exp_clean).strip()
                    if act_str != exp_str:
                        errors.append(
                            f"Veriler satır {idx} sütun '{key}' uyuşmuyor: beklenen='{exp_str}', gerçek='{act_str}'"
                        )
                    norm_act = normalize_turkish(act_str.lower())
                    for marker in _FORBIDDEN_PLACEHOLDER_MARKERS:
                        if marker in norm_act:
                            errors.append(f"Veriler satır {idx} içinde şablon metni ('{marker}') bulundu.")
                checked_rows += 1

        # Olaylar sayfası birebir kontrol
        if event_columns and "Olaylar" in wb.sheetnames:
            ws_ev = wb["Olaylar"]
            actual_ev_count = max(0, ws_ev.max_row - 1)
            if actual_ev_count != len(event_rows):
                errors.append(
                    f"Olaylar satır sayısı uyuşmuyor: beklenen={len(event_rows)}, gerçek={actual_ev_count}"
                )
            else:
                ev_keys = [c["key"] for c in event_columns]
                for idx, ev_row in enumerate(event_rows, start=2):
                    exp_vals = dict(ev_row.get("values") or {})
                    for c_i, key in enumerate(ev_keys, start=1):
                        act_val = ws_ev.cell(idx, c_i).value
                        exp_clean = _safe_text_cell_value(exp_vals.get(key, ""), allow_formula=False)
                        if ("" if act_val is None else str(act_val).strip()) != ("" if exp_clean is None else str(exp_clean).strip()):
                            errors.append(f"Olaylar satır {idx} sütun '{key}' uyuşmuyor.")
                    checked_events += 1
    finally:
        wb.close()

    return {
        "valid": len(errors) == 0,
        "file_created": True,
        "content_verified": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checked_rows": checked_rows,
        "checked_events": checked_events,
        "sheets": struct_val.get("details", {}).get("sheets") or required_sheets,
        "sha256": struct_val.get("sha256") or compute_file_sha256(path),
        "size_bytes": struct_val.get("size_bytes") or path.stat().st_size,
    }
