"""Direct Office Open XML (OOXML) inspection, patching, and validation for DOCX packages."""

from __future__ import annotations

from copy import copy, deepcopy
import difflib
import hashlib
import posixpath
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional, Sequence
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

WORD = f"{{{W_NS}}}"
R_ATTR = f"{{{R_NS}}}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

NS = {"w": W_NS, "r": R_NS, "a": A_NS, "wp": WP_NS}

STORY = re.compile(r"word/(?:document|header\d+|footer\d+)\.xml$")
BLOCKED = {WORD + tag for tag in ("fldChar", "fldSimple", "instrText", "ins", "del", "moveFrom", "moveTo")}

_ALIGN_MAP = {"left", "center", "right", "both", "distribute", "start", "end"}


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _wtag(name: str) -> str:
    return f"{WORD}{name}"


def _element_text(el: etree._Element) -> str:
    return "".join(t.text for t in el.findall(".//w:t", NS) if t.text)


def _stories(package: ZipFile) -> dict[str, etree._Element]:
    names = package.namelist()
    if len(names) != len(set(names)):
        raise ValueError("Word dosyasında yinelenen paket parçaları var.")
    if any(name.startswith("_xmlsignatures/") for name in names):
        raise ValueError("Dijital imzalı Word dosyası düzenlenemiyor.")
    parser = _safe_xml_parser()
    return {
        name: etree.fromstring(package.read(name), parser)
        for name in names
        if STORY.fullmatch(name)
    }


def _read_relationships(package: ZipFile, rels_part: str = "word/_rels/document.xml.rels") -> dict[str, dict[str, str]]:
    if rels_part not in package.namelist():
        return {}
    root = etree.fromstring(package.read(rels_part), _safe_xml_parser())
    out: dict[str, dict[str, str]] = {}
    for rel in root:
        rid = str(rel.get("Id") or "")
        if not rid:
            continue
        target = str(rel.get("Target") or "")
        norm_target = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath(posixpath.join("word", target))
        )
        out[rid] = {
            "id": rid,
            "target": target,
            "part_path": norm_target,
            "type": str(rel.get("Type") or ""),
            "target_mode": str(rel.get("TargetMode") or ""),
        }
    return out


def _read_styles_map(package: ZipFile) -> dict[str, str]:
    if "word/styles.xml" not in package.namelist():
        return {}
    try:
        root = etree.fromstring(package.read("word/styles.xml"), _safe_xml_parser())
    except Exception:
        return {}
    styles: dict[str, str] = {}
    for st in root.findall("w:style", NS):
        sid = st.get(_wtag("styleId"))
        name_el = st.find("w:name", NS)
        sname = name_el.get(_wtag("val")) if name_el is not None else sid
        if sid:
            styles[sid] = str(sname or sid)
    return styles


def _text_groups(root: etree._Element):
    for index, paragraph in enumerate(root.iter(WORD + "p"), start=1):
        # Fields, tracked revisions and content controls need their own editing semantics.
        if any(node.tag in BLOCKED for node in paragraph.iter()) or any(
            node.tag in BLOCKED for node in paragraph.iterancestors()
        ):
            continue
        group = []
        for child in paragraph:
            if child.tag == WORD + "pPr":
                continue
            if child.tag == WORD + "r" and all(node.tag in {WORD + "rPr", WORD + "t"} for node in child):
                group.extend(child.findall(WORD + "t"))
                continue
            if group:
                yield index, group
                group = []
        if group:
            yield index, group


def _paragraph_text_groups(paragraph: etree._Element) -> list[list[etree._Element]]:
    if any(node.tag in BLOCKED for node in paragraph.iter()) or any(
        node.tag in BLOCKED for node in paragraph.iterancestors()
    ):
        return []
    groups: list[list[etree._Element]] = []
    group: list[etree._Element] = []
    for child in paragraph:
        if child.tag == WORD + "pPr":
            continue
        if child.tag == WORD + "r" and all(node.tag in {WORD + "rPr", WORD + "t"} for node in child):
            group.extend(child.findall(WORD + "t"))
            continue
        if group:
            groups.append(group)
            group = []
    if group:
        groups.append(group)
    return groups


def _media_hashes(package: ZipFile) -> dict[str, str]:
    return {
        name: _sha256_bytes(package.read(name))
        for name in sorted(package.namelist())
        if name.startswith("word/media/") and not name.endswith("/")
    }


def _extract_plain_text_lines(package: ZipFile) -> list[str]:
    stories = _stories(package)
    lines: list[str] = []
    for part in sorted(stories):
        root = stories[part]
        for p in root.iter(_wtag("p")):
            txt = _element_text(p).strip()
            if txt:
                lines.append(f"[{part}] {txt}")
    return lines


def analyze_word_structure(
    source: Path,
    *,
    query: str = "",
    max_elements: int = 240,
) -> dict[str, Any]:
    """DOCX belgesinin OOXML gövde ağacını, tablolarını, görsellerini ve çevre bağlamını analiz eder."""
    with ZipFile(source) as package:
        names = package.namelist()
        stories = _stories(package)
        rels = _read_relationships(package)
        styles_map = _read_styles_map(package)
        media_files = sorted(n for n in names if n.startswith("word/media/") and not n.endswith("/"))

        doc_root = stories.get("word/document.xml")
        if doc_root is None:
            raise ValueError("Word dosyasında 'word/document.xml' bulunamadı.")
        body = doc_root.find("w:body", NS)
        if body is None:
            raise ValueError("Word dosyasında 'w:body' gövdesi bulunamadı.")

        body_children = list(body)
        q_cf = str(query or "").strip().casefold()

        # Ön geçiş: her gövde düğümü için kısa metin özeti çıkar (bağlam tabanlı görsel/tablo/SDT tanıma için)
        raw_texts: list[str] = []
        for child in body_children:
            tag = etree.QName(child).localname
            if tag == "p":
                raw_texts.append(_element_text(child).strip())
            elif tag == "tbl":
                cells = [t.strip() for t in (_element_text(tc) for tc in child.findall(".//w:tc", NS)) if t.strip()]
                raw_texts.append(" | ".join(cells[:8])[:240])
            elif tag == "sdt":
                raw_texts.append(_element_text(child).strip()[:320])
            else:
                raw_texts.append("")

        def _neighbor_context(idx: int) -> dict[str, list[dict[str, Any]]]:
            before: list[dict[str, Any]] = []
            after: list[dict[str, Any]] = []
            for j in range(max(0, idx - 3), idx):
                if raw_texts[j]:
                    before.append({"body_index": j, "text": raw_texts[j][:220]})
            for j in range(idx + 1, min(len(body_children), idx + 4)):
                if raw_texts[j]:
                    after.append({"body_index": j, "text": raw_texts[j][:220]})
            return {"before": before, "after": after}

        elements: list[dict[str, Any]] = []
        images_with_context: list[dict[str, Any]] = []
        tables_summary: list[dict[str, Any]] = []
        sdt_summary: list[dict[str, Any]] = []
        all_sdts = list(body.iter(_wtag("sdt")))
        sdt_index_by_el = {el: i for i, el in enumerate(all_sdts)}
        p_counter = 0
        tbl_counter = 0
        headings_count = 0

        for idx, child in enumerate(body_children):
            tag = etree.QName(child).localname
            if tag == "sectPr":
                continue
            if tag == "p":
                p_counter += 1
                p_pr = child.find("w:pPr", NS)
                p_style_el = p_pr.find("w:pStyle", NS) if p_pr is not None else None
                style_id = str(p_style_el.get(_wtag("val")) or "") if p_style_el is not None else ""
                style_name = styles_map.get(style_id, style_id)
                outline_el = p_pr.find("w:outlineLvl", NS) if p_pr is not None else None
                keep_next = p_pr is not None and p_pr.find("w:keepNext", NS) is not None
                has_lrpb = child.find(".//w:lastRenderedPageBreak", NS) is not None
                has_page_br = has_lrpb or any(
                    br.get(_wtag("type")) == "page" for br in child.findall(".//w:br", NS)
                ) or (p_pr is not None and p_pr.find("w:pageBreakBefore", NS) is not None)
                run_count = len(child.findall("./w:r", NS))
                text = raw_texts[idx]

                blips = child.findall(".//a:blip", NS)
                img_items: list[dict[str, str]] = []
                for b in blips:
                    rid = str(b.get(f"{R_ATTR}embed") or b.get(f"{R_ATTR}link") or "")
                    rel_info = rels.get(rid, {})
                    img_items.append({
                        "rId": rid,
                        "target": rel_info.get("target") or "",
                        "part_path": rel_info.get("part_path") or "",
                    })
                if img_items:
                    ctx = _neighbor_context(idx)
                    images_with_context.append({
                        "body_index": idx,
                        "paragraph": p_counter,
                        "images": img_items,
                        "caption_or_text": text[:240],
                        "context_before": ctx["before"],
                        "context_after": ctx["after"],
                    })

                if style_id.lower().startswith(("heading", "baslik", "başlık")) or outline_el is not None:
                    headings_count += 1

                include_item = True
                if q_cf:
                    include_item = q_cf in text.casefold() or bool(img_items)
                if include_item and len(elements) < max_elements:
                    item: dict[str, Any] = {
                        "body_index": idx,
                        "paragraph": p_counter,
                        "type": "p",
                        "run_count": run_count,
                        "text": text[:400],
                    }
                    if style_id:
                        item["style"] = style_id
                    if style_name and style_name != style_id:
                        item["style_name"] = style_name
                    if outline_el is not None:
                        item["outline_level"] = outline_el.get(_wtag("val"))
                    if keep_next:
                        item["keep_next"] = True
                    if has_page_br:
                        item["has_page_break"] = True
                    if img_items:
                        item["images"] = img_items
                    elements.append(item)

            elif tag == "tbl":
                rows_el = child.findall("./w:tr", NS)
                sample_rows: list[list[str]] = []
                rows_preview: list[dict[str, Any]] = []
                max_c = 0
                for r_i, tr in enumerate(rows_el[:16]):
                    cells = [_element_text(tc).strip()[:160] for tc in tr.findall("./w:tc", NS)]
                    max_c = max(max_c, len(cells))
                    if r_i < 6:
                        sample_rows.append(cells[:8])
                    rows_preview.append({"row": r_i, "cells": cells[:8]})
                    for c_i, tc in enumerate(tr.findall("./w:tc", NS)):
                        for nested_sdt in tc.iter(_wtag("sdt")):
                            sdt_pr = nested_sdt.find("w:sdtPr", NS)
                            alias_el = sdt_pr.find("w:alias", NS) if sdt_pr is not None else None
                            tag_el = sdt_pr.find("w:tag", NS) if sdt_pr is not None else None
                            sdt_summary.append({
                                "sdt_index": sdt_index_by_el.get(nested_sdt),
                                "body_index": idx,
                                "in_table": True,
                                "table_index": tbl_counter,
                                "row": r_i,
                                "col": c_i,
                                "alias": str(alias_el.get(_wtag("val")) or "") if alias_el is not None else "",
                                "tag": str(tag_el.get(_wtag("val")) or "") if tag_el is not None else "",
                                "text": _element_text(nested_sdt).strip()[:280],
                            })
                if not max_c and rows_el:
                    max_c = len(rows_el[0].findall("./w:tc", NS))
                ctx = _neighbor_context(idx)
                tbl_info = {
                    "body_index": idx,
                    "table_index": tbl_counter,
                    "rows": len(rows_el),
                    "cols": max_c,
                    "sample_rows": sample_rows,
                    "rows_preview": rows_preview,
                    "context_before": ctx["before"],
                    "context_after": ctx["after"],
                }
                tables_summary.append(tbl_info)
                if (not q_cf or q_cf in raw_texts[idx].casefold()) and len(elements) < max_elements:
                    elements.append({
                        "body_index": idx,
                        "table_index": tbl_counter,
                        "type": "tbl",
                        "rows": len(rows_el),
                        "cols": max_c,
                        "sample_rows": sample_rows[:4],
                    })
                tbl_counter += 1
            elif tag == "sdt":
                sdt_pr = child.find("w:sdtPr", NS)
                alias_el = sdt_pr.find("w:alias", NS) if sdt_pr is not None else None
                tag_el = sdt_pr.find("w:tag", NS) if sdt_pr is not None else None
                alias_val = str(alias_el.get(_wtag("val")) or "") if alias_el is not None else ""
                tag_val = str(tag_el.get(_wtag("val")) or "") if tag_el is not None else ""
                sdt_txt = _element_text(child).strip()
                sdt_items = [
                    ln
                    for ln in (_element_text(p).strip() for p in child.iter(_wtag("p")))
                    if ln
                ][:10]
                s_idx = sdt_index_by_el.get(child)
                sdt_summary.append({
                    "sdt_index": s_idx,
                    "body_index": idx,
                    "in_table": False,
                    "alias": alias_val,
                    "tag": tag_val,
                    "text": sdt_txt[:320],
                    "items": sdt_items,
                })
                if (not q_cf or q_cf in sdt_txt.casefold() or q_cf in alias_val.casefold() or q_cf in tag_val.casefold()) and len(elements) < max_elements:
                    elements.append({
                        "body_index": idx,
                        "sdt_index": s_idx,
                        "type": "sdt",
                        "alias": alias_val,
                        "tag": tag_val,
                        "text": sdt_txt[:400],
                        "items": sdt_items,
                    })
            else:
                if not q_cf and len(elements) < max_elements:
                    elements.append({"body_index": idx, "type": tag, "text": raw_texts[idx][:200]})

        header_footer_parts = sorted(p for p in stories if p != "word/document.xml")
        return {
            "total_body_children": len(body_children),
            "paragraphs_count": p_counter,
            "tables_count": tbl_counter,
            "sdt_count": len(all_sdts),
            "headings_count": headings_count,
            "media_count": len(media_files),
            "media_files": media_files[:60],
            "header_footer_parts": header_footer_parts,
            "images_with_context": images_with_context[:40],
            "tables_summary": tables_summary[:30],
            "sdt_summary": sdt_summary[:40],
            "elements": elements,
            "truncated": len(elements) >= max_elements and len(body_children) > max_elements,
        }


def inspect_word_document(source: Path, query: str = "") -> list[dict]:
    with ZipFile(source) as package:
        matches = []
        for part, root in _stories(package).items():
            for paragraph, nodes in _text_groups(root):
                content = "".join(node.text or "" for node in nodes)
                if not content.strip():
                    continue
                offset = content.casefold().find(query.casefold()) if query else 0
                if offset >= 0:
                    start = max(0, offset - 180)
                    matches.append({"part": part, "paragraph": paragraph, "text": content[start:start + 360]})
                    if len(matches) == 30:
                        return matches
        return matches


def _set_preserve_space_if_needed(node: etree._Element) -> None:
    txt = node.text or ""
    if txt != txt.strip() or "  " in txt:
        node.set(XML_SPACE, "preserve")


def _replace_in_nodes(nodes: list[etree._Element], old: str, new: str) -> int:
    content = "".join(node.text or "" for node in nodes)
    offsets = [m.start() for m in re.finditer(re.escape(old), content)]
    if not offsets:
        return 0
    for start in reversed(offsets):
        position = 0
        remaining = new
        match_end = start + len(old)
        for node in nodes:
            node_text = node.text or ""
            end = position + len(node_text)
            if position < match_end and end > start:
                left = max(0, start - position)
                right = min(len(node_text), match_end - position)
                take = len(remaining) if end >= match_end else right - left
                node.text = node_text[:left] + remaining[:take] + node_text[right:]
                remaining = remaining[take:]
                _set_preserve_space_if_needed(node)
            position = end
    return len(offsets)


def _replace_paragraph_preserving_style(p_el: etree._Element, new_text: str) -> None:
    if p_el.tag != _wtag("p"):
        raise ValueError("Hedef öğe bir Word paragrafı (<w:p>) değil.")
    first_r = p_el.find("w:r", NS)
    r_pr_copy = deepcopy(first_r.find("w:rPr", NS)) if first_r is not None and first_r.find("w:rPr", NS) is not None else None
    has_lrpb = p_el.find(".//w:lastRenderedPageBreak", NS) is not None
    for child in list(p_el):
        if child.tag != _wtag("pPr"):
            p_el.remove(child)
    r = etree.SubElement(p_el, _wtag("r"))
    if r_pr_copy is not None:
        r.append(r_pr_copy)
    if has_lrpb:
        etree.SubElement(r, _wtag("lastRenderedPageBreak"))
    t = etree.SubElement(r, _wtag("t"))
    t.text = new_text
    _set_preserve_space_if_needed(t)


def _ensure_child(parent: etree._Element, tag_local: str, *, prepend: bool = False) -> etree._Element:
    tag = _wtag(tag_local)
    el = parent.find(tag)
    if el is None:
        el = etree.Element(tag)
        if prepend:
            parent.insert(0, el)
        else:
            parent.append(el)
    return el


def _apply_paragraph_formatting(
    p_el: etree._Element,
    *,
    style: Optional[str] = None,
    outline_level: Optional[int] = None,
    keep_next: Optional[bool] = None,
    align: Optional[str] = None,
    space_before_pt: Optional[float] = None,
    space_after_pt: Optional[float] = None,
    line_spacing: Optional[float] = None,
    font_name: Optional[str] = None,
    font_size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    italic: Optional[bool] = None,
    color_hex: Optional[str] = None,
) -> None:
    p_pr = _ensure_child(p_el, "pPr", prepend=True)
    if style is not None and str(style).strip():
        ps = _ensure_child(p_pr, "pStyle")
        ps.set(_wtag("val"), str(style).strip())
    if outline_level is not None:
        lvl = max(0, min(9, int(outline_level)))
        ol = _ensure_child(p_pr, "outlineLvl")
        ol.set(_wtag("val"), str(lvl))
    if keep_next is True:
        _ensure_child(p_pr, "keepNext")
    elif keep_next is False:
        kn = p_pr.find(_wtag("keepNext"))
        if kn is not None:
            p_pr.remove(kn)
    if align is not None:
        al = str(align).strip().lower()
        if al not in _ALIGN_MAP:
            raise ValueError(f"Geçersiz paragraf hizalama değeri: {align}")
        jc = _ensure_child(p_pr, "jc")
        jc.set(_wtag("val"), al)
    if space_before_pt is not None or space_after_pt is not None or line_spacing is not None:
        sp = _ensure_child(p_pr, "spacing")
        if space_before_pt is not None:
            sp.set(_wtag("before"), str(max(0, int(round(float(space_before_pt) * 20)))))
        if space_after_pt is not None:
            sp.set(_wtag("after"), str(max(0, int(round(float(space_after_pt) * 20)))))
        if line_spacing is not None:
            sp.set(_wtag("line"), str(max(120, int(round(float(line_spacing) * 240)))))
            sp.set(_wtag("lineRule"), "auto")

    has_run_fmt = any(x is not None for x in (font_name, font_size_pt, bold, italic, color_hex))
    if has_run_fmt:
        runs = p_el.findall(_wtag("r"))
        for r in runs:
            r_pr = _ensure_child(r, "rPr", prepend=True)
            if font_name is not None and str(font_name).strip():
                rf = _ensure_child(r_pr, "rFonts")
                fn = str(font_name).strip()
                rf.set(_wtag("ascii"), fn)
                rf.set(_wtag("hAnsi"), fn)
                rf.set(_wtag("cs"), fn)
            if font_size_pt is not None:
                half_pts = str(max(2, int(round(float(font_size_pt) * 2))))
                sz = _ensure_child(r_pr, "sz")
                sz.set(_wtag("val"), half_pts)
                sz_cs = _ensure_child(r_pr, "szCs")
                sz_cs.set(_wtag("val"), half_pts)
            if bold is True:
                _ensure_child(r_pr, "b")
            elif bold is False:
                b_el = r_pr.find(_wtag("b"))
                if b_el is not None:
                    r_pr.remove(b_el)
            if italic is True:
                _ensure_child(r_pr, "i")
            elif italic is False:
                i_el = r_pr.find(_wtag("i"))
                if i_el is not None:
                    r_pr.remove(i_el)
            if color_hex is not None and str(color_hex).strip():
                col = _ensure_child(r_pr, "color")
                col.set(_wtag("val"), str(color_hex).strip().lstrip("#").upper())


def _build_styled_paragraph(
    text: str,
    *,
    p_pr_template: Optional[etree._Element] = None,
    r_pr_template: Optional[etree._Element] = None,
    style: Optional[str] = None,
    outline_level: Optional[int] = None,
    keep_next: Optional[bool] = None,
    align: Optional[str] = None,
    space_before_pt: Optional[float] = None,
    space_after_pt: Optional[float] = None,
    line_spacing: Optional[float] = None,
    font_name: Optional[str] = None,
    font_size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    italic: Optional[bool] = None,
    color_hex: Optional[str] = None,
) -> etree._Element:
    p = etree.Element(_wtag("p"))
    if p_pr_template is not None:
        p.append(deepcopy(p_pr_template))
    r = etree.SubElement(p, _wtag("r"))
    if r_pr_template is not None:
        r.append(deepcopy(r_pr_template))
    t = etree.SubElement(r, _wtag("t"))
    t.text = text
    _set_preserve_space_if_needed(t)
    _apply_paragraph_formatting(
        p,
        style=style,
        outline_level=outline_level,
        keep_next=keep_next,
        align=align,
        space_before_pt=space_before_pt,
        space_after_pt=space_after_pt,
        line_spacing=line_spacing,
        font_name=font_name,
        font_size_pt=font_size_pt,
        bold=bold,
        italic=italic,
        color_hex=color_hex,
    )
    return p


def _resolve_body_element(body_refs: list[etree._Element], body_index: Any) -> etree._Element:
    if body_index is None:
        raise ValueError("Hedef öğe için 'body_index' belirtilmelidir.")
    idx = int(body_index)
    if not (0 <= idx < len(body_refs)):
        raise ValueError(f"Geçersiz gövde indeksi: {idx} (geçerli aralık: 0..{max(0, len(body_refs) - 1)}).")
    return body_refs[idx]


def edit_word_document_detailed(
    source: Path,
    output: Path,
    operations: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """DOCX dosyasını doğrudan OOXML üzerinde düzenler, medya/stil bütünlüğünü ve yapıyı doğrular."""
    if source.resolve() == output.resolve():
        raise ValueError("Word düzenlemesi ayrı bir çalışma kopyası gerektirir.")
    if not operations:
        raise ValueError("Uygulanacak en az bir Word düzenleme adımı belirtin.")

    changed = 0
    changed_parts: set[str] = set()
    applied_ops: list[dict[str, Any]] = []

    with ZipFile(source) as original:
        stories = _stories(original)
        doc_root = stories.get("word/document.xml")
        if doc_root is None:
            raise ValueError("Word dosyasında 'word/document.xml' bulunamadı.")
        body = doc_root.find("w:body", NS)
        if body is None:
            raise ValueError("Word dosyasında 'w:body' gövdesi bulunamadı.")

        before_media = _media_hashes(original)
        before_lines = _extract_plain_text_lines(original)
        # İndeks kaymasını önlemek için başlangıç gövde, tablo ve SDT nesne referanslarını sakla.
        body_refs = list(body)
        table_refs = [el for el in body_refs if el.tag == _wtag("tbl")]
        sdt_refs = list(body.iter(_wtag("sdt")))

        def _safe_remove_node(el: etree._Element) -> bool:
            if el.tag == _wtag("sectPr"):
                raise ValueError("Belgenin bölüm sonu özellikleri (<w:sectPr>) silinemez.")
            parent = el.getparent()
            if parent is None:
                return False
            parent.remove(el)
            # Word OOXML gereği her tablo hücresi (<w:tc>) veya <w:sdtContent> boşsa en az bir <w:p> içermelidir.
            if parent.tag == _wtag("tc") and parent.find(_wtag("p")) is None:
                etree.SubElement(parent, _wtag("p"))
            return True

        def _heading_rank(el: etree._Element) -> Optional[int]:
            if el.tag != _wtag("p"):
                return None
            p_pr = el.find("w:pPr", NS)
            if p_pr is None:
                return None
            ol = p_pr.find("w:outlineLvl", NS)
            if ol is not None and str(ol.get(_wtag("val")) or "").isdigit():
                return int(ol.get(_wtag("val"))) + 1
            ps = p_pr.find("w:pStyle", NS)
            if ps is not None:
                sv = str(ps.get(_wtag("val")) or "")
                m = re.search(r"(\d+)$", sv)
                if m and any(k in sv.lower() for k in ("heading", "baslik", "başlık", "title")):
                    return int(m.group(1))
            return None

        for raw_op in operations:
            if not isinstance(raw_op, dict):
                raise ValueError("Her düzenleme adımı sözlük (dict) biçiminde olmalıdır.")
            action = str(raw_op.get("action") or raw_op.get("operation") or "replace_text").strip().lower()

            if action == "replace_text":
                old = raw_op.get("old_text")
                new = raw_op.get("new_text")
                if not isinstance(old, str) or not old.strip() or not isinstance(new, str) or old == new:
                    raise ValueError("Her metin değişikliği için farklı eski ve yeni metin belirtin.")
                if any(char in old or char in new for char in "\r\n\t"):
                    raise ValueError("Metin değişiklikleri tek paragraf içindeki düz metni kapsamalı.")
                part_filter = raw_op.get("part")
                paragraph_filter = raw_op.get("paragraph")
                body_idx = raw_op.get("body_index")
                if body_idx is None and raw_op.get("target_id") is not None:
                    body_idx = raw_op.get("target_id")
                target_el = _resolve_body_element(body_refs, body_idx) if body_idx is not None else None

                hits: list[tuple[str, list[etree._Element], int]] = []
                if target_el is not None:
                    if part_filter and part_filter != "word/document.xml":
                        raise ValueError("body_index yalnızca 'word/document.xml' gövdesinde kullanılabilir.")
                    if target_el.tag == _wtag("p"):
                        for nodes in _paragraph_text_groups(target_el):
                            content = "".join(node.text or "" for node in nodes)
                            cnt = len(list(re.finditer(re.escape(old), content)))
                            if cnt:
                                hits.append(("word/document.xml", nodes, cnt))
                    else:
                        for p_el in target_el.iter(_wtag("p")):
                            for nodes in _paragraph_text_groups(p_el):
                                content = "".join(node.text or "" for node in nodes)
                                cnt = len(list(re.finditer(re.escape(old), content)))
                                if cnt:
                                    hits.append(("word/document.xml", nodes, cnt))
                else:
                    for part, root in stories.items():
                        if part_filter and part != part_filter:
                            continue
                        for paragraph, nodes in _text_groups(root):
                            if paragraph_filter is not None and paragraph != int(paragraph_filter):
                                continue
                            content = "".join(node.text or "" for node in nodes)
                            cnt = len(list(re.finditer(re.escape(old), content)))
                            if cnt:
                                hits.append((part, nodes, cnt))

                total_count = sum(cnt for _, _, cnt in hits)
                if total_count == 0 and target_el is not None and target_el.tag == _wtag("p"):
                    # Biçimlendirilmiş/parçalanmış run'larda veya özel alt düğümlerde paragraf metnini kontrol et
                    full_txt = _element_text(target_el)
                    cnt_full = len(list(re.finditer(re.escape(old), full_txt)))
                    if cnt_full == 1 or (cnt_full > 1 and raw_op.get("replace_all") is True):
                        _replace_paragraph_preserving_style(target_el, full_txt.replace(old, new))
                        changed_parts.add("word/document.xml")
                        changed += cnt_full
                        applied_ops.append({"action": "replace_text", "body_index": int(body_idx), "occurrences": cnt_full})
                        continue
                if total_count == 0:
                    raise ValueError(f"Eski metin seçilen Word alanında düzenlenebilir düz metin olarak bulunamadı: {old!r}")
                if total_count > 1 and raw_op.get("replace_all") is not True:
                    raise ValueError(
                        f"Eski metin {total_count} yerde geçiyor. Hedef paragrafı seçin veya tümünü değiştirmeyi belirtin."
                    )
                for part, nodes, _ in hits:
                    _replace_in_nodes(nodes, old, new)
                    changed_parts.add(part)
                changed += total_count
                applied_ops.append({"action": "replace_text", "occurrences": total_count, "old_text": old[:80]})

            elif action == "replace_paragraph":
                body_idx = raw_op.get("body_index") if raw_op.get("body_index") is not None else raw_op.get("target_id")
                new_text = raw_op.get("new_text") if raw_op.get("new_text") is not None else raw_op.get("text")
                if not isinstance(new_text, str) or any(c in new_text for c in "\r\n\t"):
                    raise ValueError("replace_paragraph için geçerli tek satır metin ('new_text') belirtin.")
                target_el = _resolve_body_element(body_refs, body_idx)
                _replace_paragraph_preserving_style(target_el, new_text)
                changed_parts.add("word/document.xml")
                changed += 1
                applied_ops.append({"action": "replace_paragraph", "body_index": int(body_idx)})

            elif action == "insert_caption":
                pos = str(raw_op.get("position") or "before").strip().lower()
                if pos not in {"before", "after"}:
                    raise ValueError("insert_caption için position 'before' veya 'after' olmalıdır.")
                body_idx = raw_op.get("body_index") if raw_op.get("body_index") is not None else raw_op.get("target_id")
                if body_idx is not None:
                    target_el = _resolve_body_element(body_refs, body_idx)
                elif raw_op.get("table_index") is not None:
                    t_idx = int(raw_op["table_index"])
                    if not (0 <= t_idx < len(table_refs)):
                        raise ValueError(f"Geçersiz tablo indeksi: {t_idx}")
                    target_el = table_refs[t_idx]
                else:
                    raise ValueError("insert_caption için 'body_index' veya 'table_index' belirtin.")

                is_table = target_el.tag == _wtag("tbl")
                has_drawing = target_el.tag == _wtag("p") and (
                    target_el.find(".//w:drawing", NS) is not None or target_el.find(".//a:blip", NS) is not None
                )
                if not (is_table or has_drawing or raw_op.get("allow_paragraph_target") is True):
                    raise ValueError("Başlık hedefi bir tablo veya görsel paragrafı değil.")

                cap_text = str(raw_op.get("text") or raw_op.get("new_text") or "").strip()
                if not cap_text:
                    label = str(raw_op.get("label") or "").strip()
                    title = str(raw_op.get("title") or "").strip()
                    cap_text = f"{label}: {title}" if (label and title) else (label or title)
                if not cap_text or any(c in cap_text for c in "\r\n\t"):
                    raise ValueError("insert_caption için geçerli bir başlık metni belirtin.")

                cap_p = _build_styled_paragraph(
                    cap_text,
                    style=raw_op.get("style"),
                    keep_next=bool(raw_op.get("keep_next", pos == "before")),
                    align=raw_op.get("align", "left"),
                    space_before_pt=float(raw_op.get("space_before_pt", 6.0)),
                    space_after_pt=float(raw_op.get("space_after_pt", 3.0)),
                    line_spacing=float(raw_op.get("line_spacing", 1.0)),
                    font_name=str(raw_op.get("font_name") or "Times New Roman"),
                    font_size_pt=float(raw_op.get("font_size_pt", 11.0)),
                    bold=bool(raw_op.get("bold", True)),
                    italic=raw_op.get("italic"),
                    color_hex=raw_op.get("color_hex"),
                )
                if pos == "before":
                    target_el.addprevious(cap_p)
                else:
                    target_el.addnext(cap_p)
                changed_parts.add("word/document.xml")
                changed += 1
                applied_ops.append({"action": "insert_caption", "text": cap_text[:100], "position": pos})

            elif action == "insert_paragraph":
                text = raw_op.get("text") if raw_op.get("text") is not None else raw_op.get("new_text")
                if not isinstance(text, str) or any(c in text for c in "\r\n\t"):
                    raise ValueError("insert_paragraph için geçerli tek satır metin ('text') belirtin.")
                pos = str(raw_op.get("position") or "after").strip().lower()
                if pos not in {"before", "after", "end"}:
                    raise ValueError("insert_paragraph için position 'before', 'after' veya 'end' olmalıdır.")

                clone_idx = raw_op.get("clone_from_body_index")
                p_pr_tmpl = None
                r_pr_tmpl = None
                if clone_idx is not None:
                    ref_el = _resolve_body_element(body_refs, clone_idx)
                    if ref_el.tag == _wtag("p"):
                        p_pr_tmpl = ref_el.find("w:pPr", NS)
                        first_r = ref_el.find("w:r", NS)
                        r_pr_tmpl = first_r.find("w:rPr", NS) if first_r is not None else None

                new_p = _build_styled_paragraph(
                    text,
                    p_pr_template=p_pr_tmpl,
                    r_pr_template=r_pr_tmpl,
                    style=raw_op.get("style"),
                    outline_level=raw_op.get("outline_level"),
                    keep_next=raw_op.get("keep_next"),
                    align=raw_op.get("align"),
                    space_before_pt=raw_op.get("space_before_pt"),
                    space_after_pt=raw_op.get("space_after_pt"),
                    line_spacing=raw_op.get("line_spacing"),
                    font_name=raw_op.get("font_name"),
                    font_size_pt=raw_op.get("font_size_pt"),
                    bold=raw_op.get("bold"),
                    italic=raw_op.get("italic"),
                    color_hex=raw_op.get("color_hex"),
                )
                body_idx = raw_op.get("body_index") if raw_op.get("body_index") is not None else raw_op.get("target_id")
                if pos == "end" or body_idx is None:
                    sect_pr = body.find(_wtag("sectPr"))
                    if sect_pr is not None:
                        sect_pr.addprevious(new_p)
                    else:
                        body.append(new_p)
                else:
                    target_el = _resolve_body_element(body_refs, body_idx)
                    if target_el.tag == _wtag("sectPr"):
                        target_el.addprevious(new_p)
                    elif pos == "before":
                        target_el.addprevious(new_p)
                    else:
                        target_el.addnext(new_p)
                changed_parts.add("word/document.xml")
                changed += 1
                applied_ops.append({"action": "insert_paragraph", "text": text[:100], "position": pos})

            elif action in {"update_heading", "format_paragraph"}:
                body_idx = raw_op.get("body_index") if raw_op.get("body_index") is not None else raw_op.get("target_id")
                target_el = _resolve_body_element(body_refs, body_idx)
                if target_el.tag != _wtag("p"):
                    raise ValueError("Hedef öğe bir paragraf (<w:p>) değil.")
                new_text = raw_op.get("new_text") if raw_op.get("new_text") is not None else raw_op.get("text")
                if isinstance(new_text, str):
                    if any(c in new_text for c in "\r\n\t"):
                        raise ValueError("Başlık/paragraf metni tek satır olmalıdır.")
                    _replace_paragraph_preserving_style(target_el, new_text)
                _apply_paragraph_formatting(
                    target_el,
                    style=raw_op.get("style"),
                    outline_level=raw_op.get("outline_level"),
                    keep_next=raw_op.get("keep_next"),
                    align=raw_op.get("align"),
                    space_before_pt=raw_op.get("space_before_pt"),
                    space_after_pt=raw_op.get("space_after_pt"),
                    line_spacing=raw_op.get("line_spacing"),
                    font_name=raw_op.get("font_name"),
                    font_size_pt=raw_op.get("font_size_pt"),
                    bold=raw_op.get("bold"),
                    italic=raw_op.get("italic"),
                    color_hex=raw_op.get("color_hex"),
                )
                changed_parts.add("word/document.xml")
                changed += 1
                applied_ops.append({"action": action, "body_index": int(body_idx)})

            elif action == "update_table_cell":
                if raw_op.get("body_index") is not None:
                    tbl_el = _resolve_body_element(body_refs, raw_op["body_index"])
                elif raw_op.get("table_index") is not None:
                    t_idx = int(raw_op["table_index"])
                    if not (0 <= t_idx < len(table_refs)):
                        raise ValueError(f"Geçersiz tablo indeksi: {t_idx}")
                    tbl_el = table_refs[t_idx]
                else:
                    raise ValueError("update_table_cell için 'table_index' veya 'body_index' belirtin.")
                if tbl_el.tag != _wtag("tbl"):
                    raise ValueError("Hedef öğe bir Word tablosu (<w:tbl>) değil.")
                r_idx = int(raw_op.get("row", -1))
                c_idx = int(raw_op.get("col", -1))
                rows_el = tbl_el.findall("./w:tr", NS)
                if not (0 <= r_idx < len(rows_el)):
                    raise ValueError(f"Geçersiz tablo satır indeksi: {r_idx}")
                cells_el = rows_el[r_idx].findall("./w:tc", NS)
                if not (0 <= c_idx < len(cells_el)):
                    raise ValueError(f"Geçersiz tablo sütun indeksi: {c_idx}")
                tc_el = cells_el[c_idx]
                new_text = raw_op.get("new_text") if raw_op.get("new_text") is not None else raw_op.get("text")
                if not isinstance(new_text, str) or any(c in new_text for c in "\r\n\t"):
                    raise ValueError("update_table_cell için geçerli tek satır metin ('new_text') belirtin.")
                if raw_op.get("clear_cell") is True or new_text == "":
                    for child_el in list(tc_el):
                        if child_el.tag != _wtag("tcPr"):
                            tc_el.remove(child_el)
                    p_in_cell = etree.SubElement(tc_el, _wtag("p"))
                    if new_text:
                        _replace_paragraph_preserving_style(p_in_cell, new_text)
                else:
                    p_in_cell = tc_el.find("./w:p", NS)
                    if p_in_cell is None:
                        p_in_cell = etree.SubElement(tc_el, _wtag("p"))
                    _replace_paragraph_preserving_style(p_in_cell, new_text)
                changed_parts.add("word/document.xml")
                changed += 1
                applied_ops.append({"action": "update_table_cell", "row": r_idx, "col": c_idx})

            elif action in {"delete_paragraph", "delete_element"}:
                if raw_op.get("sdt_index") is not None:
                    s_idx = int(raw_op["sdt_index"])
                    if not (0 <= s_idx < len(sdt_refs)):
                        raise ValueError(f"Geçersiz SDT indeksi: {s_idx}")
                    if _safe_remove_node(sdt_refs[s_idx]):
                        changed += 1
                    changed_parts.add("word/document.xml")
                    applied_ops.append({"action": action, "sdt_index": s_idx})
                elif isinstance(raw_op.get("body_indices"), list) and raw_op["body_indices"]:
                    removed_cnt = 0
                    for bi in raw_op["body_indices"]:
                        t_el = _resolve_body_element(body_refs, bi)
                        if _safe_remove_node(t_el):
                            removed_cnt += 1
                    changed_parts.add("word/document.xml")
                    changed += removed_cnt
                    applied_ops.append({"action": action, "body_indices": list(raw_op["body_indices"])})
                else:
                    body_idx = raw_op.get("body_index") if raw_op.get("body_index") is not None else raw_op.get("target_id")
                    target_el = _resolve_body_element(body_refs, body_idx)
                    if _safe_remove_node(target_el):
                        changed += 1
                    changed_parts.add("word/document.xml")
                    applied_ops.append({"action": action, "body_index": int(body_idx)})

            elif action == "delete_table_row":
                if raw_op.get("body_index") is not None:
                    tbl_el = _resolve_body_element(body_refs, raw_op["body_index"])
                elif raw_op.get("table_index") is not None:
                    t_idx = int(raw_op["table_index"])
                    if not (0 <= t_idx < len(table_refs)):
                        raise ValueError(f"Geçersiz tablo indeksi: {t_idx}")
                    tbl_el = table_refs[t_idx]
                else:
                    raise ValueError("delete_table_row için 'table_index' veya 'body_index' belirtin.")
                if tbl_el.tag != _wtag("tbl"):
                    raise ValueError("Hedef öğe bir Word tablosu (<w:tbl>) değil.")
                rows_el = tbl_el.findall("./w:tr", NS)
                if isinstance(raw_op.get("rows"), list):
                    row_indices = sorted({int(r) for r in raw_op["rows"]}, reverse=True)
                elif raw_op.get("row") is not None:
                    row_indices = [int(raw_op["row"])]
                else:
                    raise ValueError("delete_table_row için 'row' veya 'rows' belirtin.")
                for r_i in row_indices:
                    if not (0 <= r_i < len(rows_el)):
                        raise ValueError(f"Geçersiz tablo satır indeksi: {r_i}")
                    _safe_remove_node(rows_el[r_i])
                    changed += 1
                if tbl_el.find("./w:tr", NS) is None:
                    _safe_remove_node(tbl_el)
                changed_parts.add("word/document.xml")
                applied_ops.append({"action": "delete_table_row", "rows": row_indices})

            elif action == "delete_section":
                heading_q = str(raw_op.get("heading_text") or raw_op.get("section_title") or raw_op.get("query") or "").strip()
                body_idx = raw_op.get("body_index") if raw_op.get("body_index") is not None else raw_op.get("target_id")
                removed_cnt = 0

                if body_idx is not None:
                    start_el = _resolve_body_element(body_refs, body_idx)
                    if start_el.tag == _wtag("sdt"):
                        if _safe_remove_node(start_el):
                            removed_cnt += 1
                    elif start_el.tag == _wtag("p"):
                        start_rank = _heading_rank(start_el)
                        start_pos = body_refs.index(start_el)
                        if _safe_remove_node(start_el):
                            removed_cnt += 1
                        for nxt in body_refs[start_pos + 1 :]:
                            if nxt.tag == _wtag("sectPr"):
                                break
                            nxt_rank = _heading_rank(nxt)
                            if nxt_rank is not None and (start_rank is None or nxt_rank <= start_rank):
                                break
                            if _safe_remove_node(nxt):
                                removed_cnt += 1
                    else:
                        if _safe_remove_node(start_el):
                            removed_cnt += 1
                elif heading_q:
                    q_cf = heading_q.casefold()
                    # 1) Eşleşen <w:sdt> varsa doğrudan onu kaldır
                    matched_sdt = None
                    for sdt_el in sdt_refs:
                        sdt_pr = sdt_el.find("w:sdtPr", NS)
                        al = str(sdt_pr.find("w:alias", NS).get(_wtag("val")) or "") if sdt_pr is not None and sdt_pr.find("w:alias", NS) is not None else ""
                        tg = str(sdt_pr.find("w:tag", NS).get(_wtag("val")) or "") if sdt_pr is not None and sdt_pr.find("w:tag", NS) is not None else ""
                        first_p = next((_element_text(p).strip() for p in sdt_el.iter(_wtag("p")) if _element_text(p).strip()), "")
                        if q_cf in al.casefold() or q_cf in tg.casefold() or (first_p and q_cf in first_p.casefold()):
                            matched_sdt = sdt_el
                            break
                    if matched_sdt is not None:
                        if _safe_remove_node(matched_sdt):
                            removed_cnt += 1
                    else:
                        # 2) Gövdede başlık paragrafı ara
                        matched_p = None
                        for el in body_refs:
                            if el.tag == _wtag("p") and q_cf in _element_text(el).strip().casefold():
                                matched_p = el
                                break
                        if matched_p is not None:
                            start_rank = _heading_rank(matched_p)
                            start_pos = body_refs.index(matched_p)
                            if _safe_remove_node(matched_p):
                                removed_cnt += 1
                            for nxt in body_refs[start_pos + 1 :]:
                                if nxt.tag == _wtag("sectPr"):
                                    break
                                nxt_rank = _heading_rank(nxt)
                                if nxt_rank is not None and (start_rank is None or nxt_rank <= start_rank):
                                    break
                                if _safe_remove_node(nxt):
                                    removed_cnt += 1
                        else:
                            # 3) Tablo hücresi içinde başlık paragrafı ara (örn. iki sütunlu CV tablosu)
                            for tc_el in body.iter(_wtag("tc")):
                                children = list(tc_el)
                                hit_i = next(
                                    (i for i, ch in enumerate(children) if ch.tag == _wtag("p") and q_cf in _element_text(ch).strip().casefold()),
                                    None,
                                )
                                if hit_i is not None:
                                    hit_rank = _heading_rank(children[hit_i])
                                    if _safe_remove_node(children[hit_i]):
                                        removed_cnt += 1
                                    for nxt in children[hit_i + 1 :]:
                                        nxt_rank = _heading_rank(nxt)
                                        if nxt_rank is not None and (hit_rank is None or nxt_rank <= hit_rank):
                                            break
                                        if _safe_remove_node(nxt):
                                            removed_cnt += 1
                                    break
                else:
                    raise ValueError("delete_section için 'body_index' veya 'heading_text' belirtin.")

                if removed_cnt == 0:
                    raise ValueError(f"Silinecek bölüm bulunamadı: {heading_q or body_idx}")
                changed_parts.add("word/document.xml")
                changed += removed_cnt
                applied_ops.append({"action": "delete_section", "removed_elements": removed_cnt})

            else:
                raise ValueError(f"Desteklenmeyen Word düzenleme işlemi: {action}")

        updated = {
            part: etree.tostring(
                stories[part],
                encoding="UTF-8",
                xml_declaration=True,
                standalone=True if part == "word/document.xml" else None,
            )
            for part in changed_parts
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(output, "w", ZIP_DEFLATED) as edited:
            for item in original.infolist():
                edited.writestr(copy(item), updated[item.filename] if item.filename in updated else original.read(item))

        with ZipFile(output) as edited:
            if edited.namelist() != original.namelist() or any(
                edited.read(name) != (updated[name] if name in updated else original.read(name))
                for name in original.namelist()
            ):
                raise ValueError("Word kopyasında beklenmeyen paket değişikliği saptandı.")
            # XML sözdizimi ve medya bütünlüğü doğrulaması
            parser = _safe_xml_parser()
            for part in changed_parts:
                etree.fromstring(edited.read(part), parser)
            after_media = _media_hashes(edited)
            if after_media != before_media:
                raise ValueError("Word kopyasındaki gömülü medya dosyalarının SHA-256 bütünlüğü korunamadı.")
            after_lines = _extract_plain_text_lines(edited)

    doc_check = Document(output)
    diff_lines = [
        ln
        for ln in difflib.unified_diff(before_lines, after_lines, fromfile="orijinal", tofile="duzenlenmis", lineterm="", n=1)
    ]
    return {
        "valid": True,
        "changed_count": changed,
        "changed_parts": sorted(changed_parts),
        "applied_operations": applied_ops,
        "paragraphs_count": len(doc_check.paragraphs),
        "tables_count": len(doc_check.tables),
        "media_count": len(after_media),
        "media_preserved": True,
        "diff_preview": diff_lines[:60],
    }


def edit_word_document(source: Path, output: Path, operations: list[dict]) -> int:
    report = edit_word_document_detailed(source, output, operations)
    return int(report["changed_count"])


def compare_word_documents(source: Path, target: Path) -> dict[str, Any]:
    """İki DOCX belgesinin medya bütünlüğünü, yapısal sayılarını ve metin farklarını karşılaştırır."""
    with ZipFile(source) as zs, ZipFile(target) as zt:
        s_media = _media_hashes(zs)
        t_media = _media_hashes(zt)
        s_lines = _extract_plain_text_lines(zs)
        t_lines = _extract_plain_text_lines(zt)
        s_parts = set(zs.namelist())
        t_parts = set(zt.namelist())
    doc_s = Document(source)
    doc_t = Document(target)
    diff = list(difflib.unified_diff(s_lines, t_lines, fromfile=source.name, tofile=target.name, lineterm="", n=1))
    return {
        "media_preserved": s_media == t_media,
        "source_media_count": len(s_media),
        "target_media_count": len(t_media),
        "source_paragraphs": len(doc_s.paragraphs),
        "target_paragraphs": len(doc_t.paragraphs),
        "source_tables": len(doc_s.tables),
        "target_tables": len(doc_t.tables),
        "added_parts": sorted(t_parts - s_parts),
        "removed_parts": sorted(s_parts - t_parts),
        "text_diff_lines": diff[:80],
    }


def validate_word_ooxml(path: Path) -> dict[str, Any]:
    """DOCX paketinin ZIP, OOXML XML ayrıştırma, medya ve python-docx bütünlüğünü doğrular."""
    errors: list[str] = []
    details: dict[str, Any] = {}
    try:
        with ZipFile(path) as zf:
            names = zf.namelist()
            parser = _safe_xml_parser()
            if "word/document.xml" not in names:
                errors.append("Word paketinde 'word/document.xml' bulunamadı.")
            else:
                etree.fromstring(zf.read("word/document.xml"), parser)
            for rel_part in (n for n in names if n.endswith(".rels")):
                etree.fromstring(zf.read(rel_part), parser)
            for story_part in (n for n in names if STORY.fullmatch(n)):
                etree.fromstring(zf.read(story_part), parser)
            details["media_count"] = sum(1 for n in names if n.startswith("word/media/") and not n.endswith("/"))
            details["zip_entries"] = len(names)
    except Exception as exc:
        errors.append(f"Word OOXML doğrulama hatası ({type(exc).__name__}): {exc}")

    try:
        doc = Document(str(path))
        details["paragraphs_count"] = len(doc.paragraphs)
        details["tables_count"] = len(doc.tables)
    except Exception as exc:
        errors.append(f"python-docx açılış hatası ({type(exc).__name__}): {exc}")

    return {"valid": len(errors) == 0, "errors": errors, "details": details}


def render_word_preview_pages(docx_path: Path, out_dir: Path, *, max_pages: int = 8) -> dict[str, Any]:
    """LibreOffice mevcutsa DOCX dosyasını PDF/PNG sayfa önizlemelerine dönüştürür."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        for cand in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if Path(cand).exists():
                soffice = cand
                break
    if not soffice:
        return {"available": False, "reason": "LibreOffice (soffice) bu ortamda kurulu değil.", "pages": []}

    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(docx_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    pdf_path = out_dir / f"{docx_path.stem}.pdf"
    if proc.returncode != 0 or not pdf_path.is_file():
        return {
            "available": False,
            "reason": f"LibreOffice PDF dönüştürme başarısız (kod={proc.returncode}).",
            "pages": [],
        }

    import pymupdf

    pages: list[dict[str, Any]] = []
    with pymupdf.open(str(pdf_path)) as pdf_doc:
        total = len(pdf_doc)
        for i in range(min(total, max_pages)):
            page = pdf_doc[i]
            pix = page.get_pixmap(dpi=120)
            png_path = out_dir / f"page_{i + 1}.png"
            pix.save(str(png_path))
            pages.append({"page": i + 1, "png_path": str(png_path), "text_chars": len((page.get_text("text") or "").strip())})
    return {"available": True, "pdf_path": str(pdf_path), "total_pages": total, "pages": pages}
