"""Direct Office Open XML (SpreadsheetML) inspection, patching, and validation for XLSX/XLSM packages."""

from __future__ import annotations

from copy import copy
import hashlib
import posixpath
import re
from pathlib import Path
from typing import Any, Optional, Sequence
from zipfile import ZIP_DEFLATED, ZipFile

import openpyxl
from lxml import etree
from openpyxl.utils import column_index_from_string, get_column_letter

SS_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

SS = f"{{{SS_NS}}}"
R_ATTR = f"{{{R_NS}}}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
NS = {"s": SS_NS, "r": R_NS}

_EXCEL_ERROR_TOKENS = {"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!", "#SPILL!", "#CALC!"}
_CELL_COORD_RE = re.compile(r"^([A-Z]{1,3})(\d{1,7})$")
_A1_CELL_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_.$])"
    r"(?P<sheet>(?:'(?:[^']|'')+'!|[A-Za-z0-9_ÇĞİÖŞÜçğıöşü.]+!))?"
    r"(?P<col>\$?[A-Za-z]{1,3})(?P<row>\$?\d{1,7})"
    r"(?![A-Za-z0-9_(])"
)


def _a1_formula_to_r1c1(formula_txt: str, base_row: int, base_col: int) -> str:
    """A1 biçimindeki Excel formülünü verilen hücre konumuna göre R1C1 biçimine çevirir."""
    raw = str(formula_txt or "")
    if not raw.startswith("=") or base_row < 1 or base_col < 1:
        return ""

    # Tırnak içi string sabitlerini ("..." ve kaçışlı "") dokunmadan koru
    segments: list[tuple[bool, str]] = []
    in_str = False
    buf: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == '"':
            if in_str and i + 1 < n and raw[i + 1] == '"':
                buf.append('""')
                i += 2
                continue
            if in_str:
                buf.append('"')
                segments.append((True, "".join(buf)))
                buf = []
                in_str = False
            else:
                if buf:
                    segments.append((False, "".join(buf)))
                    buf = []
                buf.append('"')
                in_str = True
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        segments.append((in_str, "".join(buf)))

    def _repl(match: re.Match[str]) -> str:
        sheet_prefix = match.group("sheet") or ""
        col_tok = match.group("col")
        row_tok = match.group("row")
        col_abs = col_tok.startswith("$")
        row_abs = row_tok.startswith("$")
        col_letters = col_tok.lstrip("$").upper()
        try:
            col_idx = column_index_from_string(col_letters)
            row_num = int(row_tok.lstrip("$"))
        except Exception:
            return match.group(0)
        if col_idx < 1 or col_idx > 16384 or row_num < 1 or row_num > 1048576:
            return match.group(0)
        if row_abs:
            r_part = f"R{row_num}"
        else:
            dr = row_num - base_row
            r_part = "R" if dr == 0 else f"R[{dr}]"
        if col_abs:
            c_part = f"C{col_idx}"
        else:
            dc = col_idx - base_col
            c_part = "C" if dc == 0 else f"C[{dc}]"
        return f"{sheet_prefix}{r_part}{c_part}"

    parts = [seg if is_lit else _A1_CELL_REF_RE.sub(_repl, seg) for is_lit, seg in segments]
    return "".join(parts)


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_cell_ref(addr: str) -> tuple[str, int]:
    clean = str(addr or "").strip().replace("$", "").upper()
    m = _CELL_COORD_RE.fullmatch(clean)
    if not m:
        raise ValueError(f"Geçersiz hücre adresi: {addr}")
    return m.group(1), int(m.group(2))


def _resolve_zip_target(base_dir: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, target))


def _read_shared_strings(package: ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in package.namelist():
        return []
    root = etree.fromstring(package.read("xl/sharedStrings.xml"), _safe_xml_parser())
    out: list[str] = []
    for si in root.findall("s:si", NS):
        texts = [t.text for t in si.findall(".//s:t", NS) if t.text]
        out.append("".join(texts))
    return out


def _read_styles_numfmts(package: ZipFile) -> tuple[list[int], dict[int, str]]:
    builtin = {
        0: "General",
        1: "0",
        2: "0.00",
        3: "#,##0",
        4: "#,##0.00",
        9: "0%",
        10: "0.00%",
        14: "mm-dd-yy",
        49: "@",
    }
    if "xl/styles.xml" not in package.namelist():
        return [], builtin
    try:
        root = etree.fromstring(package.read("xl/styles.xml"), _safe_xml_parser())
    except Exception:
        return [], builtin
    num_fmts = dict(builtin)
    nf_parent = root.find("s:numFmts", NS)
    if nf_parent is not None:
        for nf in nf_parent.findall("s:numFmt", NS):
            try:
                fid = int(nf.get("numFmtId") or -1)
            except ValueError:
                continue
            if fid >= 0:
                num_fmts[fid] = str(nf.get("formatCode") or "General")
    xf_ids: list[int] = []
    cell_xfs = root.find("s:cellXfs", NS)
    if cell_xfs is not None:
        for xf in cell_xfs.findall("s:xf", NS):
            try:
                xf_ids.append(int(xf.get("numFmtId") or 0))
            except ValueError:
                xf_ids.append(0)
    return xf_ids, num_fmts


def _read_workbook_sheets(package: ZipFile) -> tuple[etree._Element, list[dict[str, Any]], list[dict[str, str]]]:
    wb_root = etree.fromstring(package.read("xl/workbook.xml"), _safe_xml_parser())
    rels_root = etree.fromstring(package.read("xl/_rels/workbook.xml.rels"), _safe_xml_parser())
    rel_map = {str(r.get("Id") or ""): str(r.get("Target") or "") for r in rels_root}

    names_meta: list[dict[str, str]] = []
    print_areas: dict[str, str] = {}
    def_names = wb_root.find("s:definedNames", NS)
    if def_names is not None:
        for dn in def_names.findall("s:definedName", NS):
            nm = str(dn.get("name") or "")
            ref = str(dn.text or "")
            names_meta.append({"name": nm, "refers_to": ref})
            if nm == "_xlnm.Print_Area" and "!" in ref:
                sh_part, area = ref.split("!", 1)
                print_areas[sh_part.strip("'\"")] = area

    sheets_meta: list[dict[str, Any]] = []
    sheets_el = wb_root.find("s:sheets", NS)
    if sheets_el is not None:
        for idx, sh in enumerate(sheets_el.findall("s:sheet", NS), start=1):
            name = str(sh.get("name") or "")
            rid = str(sh.get(f"{R_ATTR}id") or "")
            target = rel_map.get(rid, "")
            xml_path = _resolve_zip_target("xl", target) if target else ""
            state = str(sh.get("state") or "visible").lower()
            visible_code = -1 if state == "visible" else (2 if state == "veryhidden" else 0)
            sheets_meta.append({
                "index": idx,
                "name": name,
                "sheet_id": str(sh.get("sheetId") or idx),
                "rid": rid,
                "xml_path": xml_path,
                "visible": visible_code,
                "print_area": print_areas.get(name, ""),
            })
    return wb_root, sheets_meta, names_meta


def _count_sheet_shapes(package: ZipFile, sheet_xml_path: str) -> int:
    if not sheet_xml_path:
        return 0
    dirname, basename = posixpath.split(sheet_xml_path)
    rels_path = posixpath.join(dirname, "_rels", f"{basename}.rels")
    if rels_path not in package.namelist():
        return 0
    rels_root = etree.fromstring(package.read(rels_path), _safe_xml_parser())
    parser = _safe_xml_parser()
    shapes = 0
    for rel in rels_root:
        rtype = str(rel.get("Type") or "")
        if rtype.endswith("/drawing"):
            d_path = _resolve_zip_target(dirname, str(rel.get("Target") or ""))
            if d_path in package.namelist():
                d_root = etree.fromstring(package.read(d_path), parser)
                for child in d_root:
                    local = etree.QName(child).localname
                    if local in {"twoCellAnchor", "oneCellAnchor", "absoluteAnchor"}:
                        shapes += 1
    return shapes


def _read_cell_payload(
    c_el: etree._Element,
    shared_strings: list[str],
    xf_ids: list[int],
    num_fmts: dict[int, str],
) -> dict[str, Any]:
    ref = str(c_el.get("r") or "").upper()
    col_l, row_n = _parse_cell_ref(ref)
    c_type = str(c_el.get("t") or "")
    s_attr = c_el.get("s")
    num_fmt = "General"
    if s_attr is not None:
        try:
            s_idx = int(s_attr)
            if 0 <= s_idx < len(xf_ids):
                num_fmt = num_fmts.get(xf_ids[s_idx], "General")
        except ValueError:
            pass

    f_el = c_el.find("s:f", NS)
    v_el = c_el.find("s:v", NS)
    is_el = c_el.find("s:is", NS)

    has_formula = f_el is not None
    formula_txt = f"={f_el.text or ''}" if f_el is not None else ""

    text_val = ""
    if c_type == "inlineStr" and is_el is not None:
        text_val = "".join(t.text for t in is_el.findall(".//s:t", NS) if t.text)
    elif v_el is not None and v_el.text is not None:
        raw_v = str(v_el.text)
        if c_type == "s":
            try:
                text_val = shared_strings[int(raw_v)]
            except (ValueError, IndexError):
                text_val = raw_v
        elif c_type == "b":
            text_val = "TRUE" if raw_v == "1" else "FALSE"
        else:
            text_val = raw_v

    display = formula_txt if has_formula else text_val
    is_error = (c_type == "e") or (text_val.strip() in _EXCEL_ERROR_TOKENS)
    col_idx = column_index_from_string(col_l)
    r1c1_txt = _a1_formula_to_r1c1(formula_txt, row_n, col_idx) if has_formula else ""
    return {
        "cell": ref,
        "address": ref,
        "column": col_l,
        "col_index": col_idx,
        "row": row_n,
        "formula": display,
        "r1c1": r1c1_txt,
        "has_formula": has_formula,
        "text": text_val,
        "value_str": text_val,
        "is_error": is_error,
        "number_format": num_fmt,
        "style_id": int(s_attr) if s_attr is not None and s_attr.isdigit() else None,
    }


def _extract_sheet_snapshot(
    package: ZipFile,
    sheet_meta: dict[str, Any],
    shared_strings: list[str],
    xf_ids: list[int],
    num_fmts: dict[int, str],
    *,
    scan_start_row: int,
    scan_end_row: int,
    max_cols: int,
    sentinel_cells: Sequence[str],
    include_focus: bool,
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    xml_path = sheet_meta["xml_path"]
    root = etree.fromstring(package.read(xml_path), _safe_xml_parser())
    shapes_count = _count_sheet_shapes(package, xml_path)

    dim_el = root.find("s:dimension", NS)
    used_range = str(dim_el.get("ref") or "") if dim_el is not None else ""
    ps_el = root.find("s:pageSetup", NS)
    orient_raw = str(ps_el.get("orientation") or "").lower() if ps_el is not None else ""
    orientation = 2 if orient_raw == "landscape" else (1 if orient_raw == "portrait" else None)

    summary = {
        "index": sheet_meta["index"],
        "name": sheet_meta["name"],
        "visible": sheet_meta["visible"],
        "shapes_count": shapes_count,
        "used_range": used_range,
        "print_area": sheet_meta["print_area"],
        "orientation": orientation,
    }
    if not include_focus:
        return summary, None

    col_widths: dict[str, float] = {}
    cols_el = root.find("s:cols", NS)
    if cols_el is not None:
        for col_el in cols_el.findall("s:col", NS):
            try:
                cmin = int(col_el.get("min") or 1)
                cmax = int(col_el.get("max") or cmin)
                width = float(col_el.get("width") or 8.43)
            except ValueError:
                continue
            for c_idx in range(max(1, cmin), min(max_cols, cmax) + 1):
                col_widths[get_column_letter(c_idx)] = width

    merged_map: set[str] = set()
    mc_parent = root.find("s:mergeCells", NS)
    if mc_parent is not None:
        for mc in mc_parent.findall("s:mergeCell", NS):
            ref = str(mc.get("ref") or "")
            if ref:
                merged_map.add(ref)

    row_heights: dict[str, float] = {}
    cells_by_row: dict[int, dict[str, dict[str, Any]]] = {}
    all_cells_by_addr: dict[str, dict[str, Any]] = {}
    used_last_row = 1
    used_last_col = 1

    sheet_data = root.find("s:sheetData", NS)
    if sheet_data is not None:
        for row_el in sheet_data.findall("s:row", NS):
            try:
                r_num = int(row_el.get("r") or 0)
            except ValueError:
                continue
            if r_num <= 0:
                continue
            used_last_row = max(used_last_row, r_num)
            ht = row_el.get("ht")
            if ht is not None:
                try:
                    row_heights[str(r_num)] = float(ht)
                except ValueError:
                    pass
            row_dict = cells_by_row.setdefault(r_num, {})
            for c_el in row_el.findall("s:c", NS):
                payload = _read_cell_payload(c_el, shared_strings, xf_ids, num_fmts)
                used_last_col = max(used_last_col, payload["col_index"])
                payload["row_height"] = row_heights.get(str(r_num), 15.0)
                payload["col_width"] = col_widths.get(payload["column"], 8.43)
                payload["merge_cells"] = any(payload["address"] in m for m in merged_map)
                row_dict[payload["address"]] = payload
                all_cells_by_addr[payload["address"]] = payload

    eff_start = max(1, int(scan_start_row))
    eff_end = min(max(eff_start, int(scan_end_row)), max(int(scan_end_row), used_last_row))
    rows_to_scan = list(range(eff_start, eff_end + 1))
    for r_tail in range(max(1, used_last_row - 6), used_last_row + 1):
        if r_tail not in rows_to_scan:
            rows_to_scan.append(r_tail)

    band_rows: list[dict[str, Any]] = []
    error_cells: list[dict[str, Any]] = []
    for r_num in rows_to_scan:
        r_cells = cells_by_row.get(r_num, {})
        non_empty = [
            cell_obj
            for cell_obj in sorted(r_cells.values(), key=lambda x: x["col_index"])
            if cell_obj["col_index"] <= max_cols and (cell_obj["formula"] != "" or cell_obj["text"] != "")
        ]
        for cell_obj in non_empty:
            if cell_obj["is_error"]:
                error_cells.append({
                    "sheet": sheet_meta["name"],
                    "cell": cell_obj["cell"],
                    "text": cell_obj["text"],
                    "formula": cell_obj["formula"],
                })
        band_rows.append({
            "row": r_num,
            "non_empty": non_empty,
            "row_height": row_heights.get(str(r_num), 15.0),
        })

    sentinels: dict[str, Any] = {}
    for s_addr in sentinel_cells:
        key = str(s_addr).strip().upper()
        if not key:
            continue
        col_l, row_n = _parse_cell_ref(key)
        existing = all_cells_by_addr.get(key)
        if existing:
            sentinels[key] = dict(existing)
        else:
            sentinels[key] = {
                "address": key,
                "row": row_n,
                "column": column_index_from_string(col_l),
                "formula": "",
                "r1c1": "",
                "has_formula": False,
                "text": "",
                "value_str": "",
                "is_error": False,
                "number_format": "General",
                "merge_cells": False,
                "row_height": row_heights.get(str(row_n), 15.0),
                "col_width": col_widths.get(col_l, 8.43),
            }

    focus_meta = {
        "sheet_name": sheet_meta["name"],
        "used_range": used_range,
        "used_last_row": used_last_row,
        "used_last_col": used_last_col,
        "shapes_count": shapes_count,
        "col_widths": col_widths,
        "row_heights": row_heights,
        "band_rows": band_rows,
        "error_cells": error_cells,
        "sentinels": sentinels,
    }
    return summary, focus_meta


def _package_asset_hashes(package: ZipFile) -> dict[str, str]:
    prefixes = ("xl/media/", "xl/drawings/", "xl/charts/", "xl/theme/", "xl/printerSettings/")
    return {
        name: _sha256_bytes(package.read(name))
        for name in sorted(package.namelist())
        if (name.startswith(prefixes) or name == "xl/vbaProject.bin") and not name.endswith("/")
    }


def inspect_xlsx_ooxml(
    source: Path,
    *,
    focus_sheet: Optional[str] = None,
    scan_start_row: int = 1,
    scan_end_row: int = 40,
    max_cols: int = 24,
    sentinel_cells: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """XLSX/XLSM paketini doğrudan SpreadsheetML XML üzerinden inceler."""
    path = Path(source)
    ext = path.suffix.lower()
    if ext not in {".xlsx", ".xlsm"}:
        raise ValueError(f"Doğrudan SpreadsheetML motoru yalnız .xlsx/.xlsm destekler: {ext}")

    with ZipFile(path) as package:
        names = package.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Excel OOXML paketinde yinelenen parçalar var.")
        shared_strings = _read_shared_strings(package)
        xf_ids, num_fmts = _read_styles_numfmts(package)
        _, sheets_meta, names_meta = _read_workbook_sheets(package)
        has_vba = "xl/vbaProject.bin" in names

        target_name = str(focus_sheet or "").strip()
        if not target_name and sheets_meta:
            target_name = sheets_meta[0]["name"]

        resolved_focus = None
        if target_name:
            resolved_focus = next((s["name"] for s in sheets_meta if s["name"] == target_name), None)
            if resolved_focus is None:
                resolved_focus = next((s["name"] for s in sheets_meta if s["name"].casefold() == target_name.casefold()), None)
            if resolved_focus is None:
                raise RuntimeError(f"SHEET_NOT_FOUND:{target_name}")

        out_sheets: list[dict[str, Any]] = []
        focus_snap: Optional[dict[str, Any]] = None
        for sm in sheets_meta:
            is_focus = bool(resolved_focus and sm["name"] == resolved_focus)
            summary, fmeta = _extract_sheet_snapshot(
                package,
                sm,
                shared_strings,
                xf_ids,
                num_fmts,
                scan_start_row=scan_start_row,
                scan_end_row=scan_end_row,
                max_cols=max_cols,
                sentinel_cells=list(sentinel_cells or []),
                include_focus=is_focus,
            )
            out_sheets.append(summary)
            if fmeta is not None:
                focus_snap = fmeta

        media_count = sum(1 for n in names if n.startswith("xl/media/") and not n.endswith("/"))
        drawings_count = sum(1 for n in names if n.startswith("xl/drawings/") and not n.endswith("/"))
        charts_count = sum(1 for n in names if n.startswith("xl/charts/") and not n.endswith("/"))

    return {
        "file_format": 52 if ext == ".xlsm" else 51,
        "has_vb_project": has_vba,
        "vb_count": 1 if has_vba else 0,
        "sheet_count": len(out_sheets),
        "worksheet_count": len(out_sheets),
        "names_count": len(names_meta),
        "sheets": out_sheets,
        "names": names_meta,
        "focus_sheet": focus_snap,
        "media_count": media_count,
        "drawings_count": drawings_count,
        "charts_count": charts_count,
        "engine": "ooxml_direct",
    }


def _find_or_create_row(sheet_data: etree._Element, row_num: int) -> etree._Element:
    for row_el in sheet_data.findall("s:row", NS):
        try:
            if int(row_el.get("r") or 0) == row_num:
                return row_el
        except ValueError:
            continue
    new_row = etree.Element(f"{SS}row")
    new_row.set("r", str(row_num))
    for existing in sheet_data.findall("s:row", NS):
        try:
            if int(existing.get("r") or 0) > row_num:
                existing.addprevious(new_row)
                return new_row
        except ValueError:
            continue
    sheet_data.append(new_row)
    return new_row


def _find_or_create_cell(row_el: etree._Element, addr: str, col_idx: int, *, style_id: Optional[int] = None) -> etree._Element:
    for c_el in row_el.findall("s:c", NS):
        if str(c_el.get("r") or "").upper() == addr:
            return c_el
    new_c = etree.Element(f"{SS}c")
    new_c.set("r", addr)
    if style_id is not None:
        new_c.set("s", str(style_id))
    for existing in row_el.findall("s:c", NS):
        e_ref = str(existing.get("r") or "")
        try:
            e_col, _ = _parse_cell_ref(e_ref)
            if column_index_from_string(e_col) > col_idx:
                existing.addprevious(new_c)
                return new_c
        except ValueError:
            continue
    row_el.append(new_c)
    return new_c


def _write_cell_formula(c_el: etree._Element, formula_with_eq: str) -> None:
    expr = formula_with_eq[1:] if formula_with_eq.startswith("=") else formula_with_eq
    if "t" in c_el.attrib:
        del c_el.attrib["t"]
    for tag in ("f", "v", "is"):
        old_el = c_el.find(f"s:{tag}", NS)
        if old_el is not None:
            c_el.remove(old_el)
    f_el = etree.SubElement(c_el, f"{SS}f")
    f_el.text = expr


def _write_cell_value(c_el: etree._Element, val: Any) -> None:
    for tag in ("f", "v", "is"):
        old_el = c_el.find(f"s:{tag}", NS)
        if old_el is not None:
            c_el.remove(old_el)
    if val is None or val == "":
        if "t" in c_el.attrib:
            del c_el.attrib["t"]
        return
    if isinstance(val, bool):
        c_el.set("t", "b")
        v_el = etree.SubElement(c_el, f"{SS}v")
        v_el.text = "1" if val else "0"
    elif isinstance(val, (int, float)):
        if "t" in c_el.attrib:
            del c_el.attrib["t"]
        v_el = etree.SubElement(c_el, f"{SS}v")
        v_el.text = str(val)
    else:
        c_el.set("t", "inlineStr")
        is_el = etree.SubElement(c_el, f"{SS}is")
        t_el = etree.SubElement(is_el, f"{SS}t")
        s_val = str(val)
        t_el.text = s_val
        if s_val != s_val.strip() or "  " in s_val:
            t_el.set(XML_SPACE, "preserve")


def edit_xlsx_ooxml(
    source: Path,
    output: Path,
    operations: Sequence[dict[str, Any]],
    *,
    focus_sheet: Optional[str] = None,
    scan_start_row: int = 1,
    scan_end_row: int = 40,
    max_cols: int = 24,
    sentinel_cells: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """XLSX/XLSM çalışma kitabını doğrudan SpreadsheetML XML üzerinde düzenler ve doğrular."""
    from services.workbook_edit_service import shift_excel_formula

    src_path = Path(source)
    out_path = Path(output)
    ext = src_path.suffix.lower()
    if ext not in {".xlsx", ".xlsm"}:
        raise ValueError(f"Doğrudan SpreadsheetML motoru yalnız .xlsx/.xlsm destekler: {ext}")
    if not operations:
        raise ValueError("Uygulanacak yapılandırılmış değişiklik planı boş.")

    before_snap = inspect_xlsx_ooxml(
        src_path,
        focus_sheet=focus_sheet or str(operations[0].get("sheet_name") or ""),
        scan_start_row=scan_start_row,
        scan_end_row=scan_end_row,
        max_cols=max_cols,
        sentinel_cells=sentinel_cells,
    )

    applied_changes: list[dict[str, Any]] = []
    format_diffs: list[str] = []
    changed_parts: dict[str, bytes] = {}
    removed_parts: set[str] = set()

    with ZipFile(src_path) as original:
        shared_strings = _read_shared_strings(original)
        xf_ids, num_fmts = _read_styles_numfmts(original)
        wb_root, sheets_meta, _ = _read_workbook_sheets(original)
        before_assets = _package_asset_hashes(original)
        sheet_by_cf = {s["name"].casefold(): s for s in sheets_meta}
        sheet_roots: dict[str, etree._Element] = {}
        sheet_cells_cache: dict[str, dict[str, etree._Element]] = {}

        def _get_sheet_root(sh_name: str) -> tuple[dict[str, Any], etree._Element]:
            sm = next((s for s in sheets_meta if s["name"] == sh_name), None) or sheet_by_cf.get(sh_name.casefold())
            if sm is None:
                raise RuntimeError(f"SHEET_NOT_FOUND:{sh_name}")
            x_path = sm["xml_path"]
            if x_path not in sheet_roots:
                root = etree.fromstring(original.read(x_path), _safe_xml_parser())
                sheet_roots[x_path] = root
                c_map: dict[str, etree._Element] = {}
                sd = root.find("s:sheetData", NS)
                if sd is not None:
                    for c_el in sd.findall("s:row/s:c", NS):
                        r_attr = str(c_el.get("r") or "").upper()
                        if r_attr:
                            c_map[r_attr] = c_el
                sheet_cells_cache[x_path] = c_map
            return sm, sheet_roots[x_path]

        for op in operations:
            sh_req = str(op.get("sheet_name") or focus_sheet or "").strip()
            sm, sh_root = _get_sheet_root(sh_req)
            sh_actual = sm["name"]
            x_path = sm["xml_path"]
            c_map = sheet_cells_cache[x_path]
            sheet_data = sh_root.find("s:sheetData", NS)
            if sheet_data is None:
                sheet_data = etree.SubElement(sh_root, f"{SS}sheetData")

            op_kind = str(op.get("operation") or "").strip().lower()
            allow_overwrite = bool(op.get("allow_overwrite", False))
            src_addr = str(op.get("source_cell") or "").strip().upper()
            src_formula = ""
            src_style_id: Optional[int] = None

            if op_kind == "extend_formulas":
                if not src_addr:
                    raise RuntimeError("MISSING_SOURCE_CELL")
                src_el = c_map.get(src_addr)
                if src_el is None:
                    raise RuntimeError(f"SOURCE_CELL_NOT_FORMULA:{sh_actual}!{src_addr}")
                src_payload = _read_cell_payload(src_el, shared_strings, xf_ids, num_fmts)
                if not src_payload["has_formula"]:
                    raise RuntimeError(f"SOURCE_CELL_NOT_FORMULA:{sh_actual}!{src_addr}")
                src_formula = src_payload["formula"]
                src_style_id = src_payload.get("style_id")
                _, src_row_n = _parse_cell_ref(src_addr)
                src_col_l, _ = _parse_cell_ref(src_addr)
                src_col_idx = column_index_from_string(src_col_l)

            for raw_t in op.get("target_cells") or []:
                t_addr = str(raw_t).strip().upper()
                t_col_l, t_row_n = _parse_cell_ref(t_addr)
                t_col_idx = column_index_from_string(t_col_l)
                existing_el = c_map.get(t_addr)
                before_payload = (
                    _read_cell_payload(existing_el, shared_strings, xf_ids, num_fmts)
                    if existing_el is not None
                    else {"formula": "", "text": "", "has_formula": False, "style_id": None, "number_format": "General"}
                )
                if not allow_overwrite and (before_payload["formula"] != "" or str(before_payload["text"]).strip() != ""):
                    raise RuntimeError(f"NON_EMPTY_TARGET_CELL:{sh_actual}!{t_addr}")

                row_el = _find_or_create_row(sheet_data, t_row_n)
                c_el = _find_or_create_cell(
                    row_el,
                    t_addr,
                    t_col_idx,
                    style_id=before_payload.get("style_id") if before_payload.get("style_id") is not None else src_style_id,
                )
                c_map[t_addr] = c_el

                if op_kind == "extend_formulas":
                    new_formula = shift_excel_formula(
                        src_formula,
                        row_delta=(t_row_n - src_row_n),
                        col_delta=(t_col_idx - src_col_idx),
                    )
                    _write_cell_formula(c_el, new_formula)
                    expected_after = new_formula
                elif op_kind == "set_formula":
                    f_raw = str(op.get("formula") or "")
                    new_formula = f_raw if f_raw.startswith("=") else f"={f_raw}"
                    _write_cell_formula(c_el, new_formula)
                    expected_after = new_formula
                elif op_kind == "set_value":
                    _write_cell_value(c_el, op.get("value"))
                    expected_after = str(op.get("value") if op.get("value") is not None else "")
                else:
                    raise RuntimeError(f"UNSUPPORTED_OPERATION:{op_kind}")

                after_payload = _read_cell_payload(c_el, shared_strings, xf_ids, num_fmts)
                applied_changes.append({
                    "sheet": sh_actual,
                    "cell": t_addr,
                    "operation": op_kind,
                    "source_cell": src_addr,
                    "before_formula": before_payload["formula"],
                    "after_formula": after_payload["formula"],
                    "after_r1c1": after_payload["r1c1"],
                    "after_text": after_payload["text"],
                    "after_value": after_payload["value_str"],
                    "number_format": after_payload["number_format"],
                    "is_error": after_payload["is_error"],
                    "expected_after_formula": expected_after,
                })

        for x_path, sh_root in sheet_roots.items():
            changed_parts[x_path] = etree.tostring(sh_root, encoding="UTF-8", xml_declaration=True, standalone=True)

        # Excel'in açılışta formülleri yeniden hesaplaması için fullCalcOnLoad="1" ayarla
        calc_pr = wb_root.find("s:calcPr", NS)
        if calc_pr is None:
            calc_pr = etree.SubElement(wb_root, f"{SS}calcPr")
        calc_pr.set("fullCalcOnLoad", "1")
        changed_parts["xl/workbook.xml"] = etree.tostring(wb_root, encoding="UTF-8", xml_declaration=True, standalone=True)

        # Eski calcChain.xml varsa ve formül değiştiyse tutarsız önbelleği temizle
        if "xl/calcChain.xml" in original.namelist():
            removed_parts.add("xl/calcChain.xml")
            if "[Content_Types].xml" in original.namelist():
                ct_root = etree.fromstring(original.read("[Content_Types].xml"), _safe_xml_parser())
                for ov in list(ct_root):
                    if etree.QName(ov).localname == "Override" and ov.get("PartName") == "/xl/calcChain.xml":
                        ct_root.remove(ov)
                changed_parts["[Content_Types].xml"] = etree.tostring(ct_root, encoding="UTF-8", xml_declaration=True, standalone=True)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(out_path, "w", ZIP_DEFLATED) as edited:
            for item in original.infolist():
                if item.filename in removed_parts:
                    continue
                edited.writestr(copy(item), changed_parts[item.filename] if item.filename in changed_parts else original.read(item))

        with ZipFile(out_path) as verify_zip:
            parser = _safe_xml_parser()
            for part in changed_parts:
                etree.fromstring(verify_zip.read(part), parser)
            after_assets = _package_asset_hashes(verify_zip)
            if after_assets != before_assets:
                raise RuntimeError("FX_STRUCTURE:Medya, çizim, grafik veya VBA proje varlıklarının bütünlüğü değişti.")

    # openpyxl ile yapısal açılış doğrulaması
    wb_chk = openpyxl.load_workbook(out_path, keep_vba=(ext == ".xlsm"), read_only=False)
    wb_chk.close()

    after_snap = inspect_xlsx_ooxml(
        out_path,
        focus_sheet=focus_sheet or str(operations[0].get("sheet_name") or ""),
        scan_start_row=scan_start_row,
        scan_end_row=scan_end_row,
        max_cols=max_cols,
        sentinel_cells=sentinel_cells,
    )
    return {
        "ok": True,
        "engine": "ooxml_direct",
        "before_snapshot": before_snap,
        "after_snapshot": after_snap,
        "applied_changes": applied_changes,
        "format_diffs": format_diffs,
        "cell_formula_errors": [
            c for c in applied_changes if c.get("is_error")
        ],
    }
