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


def _read_styles_catalog(package: ZipFile) -> tuple[dict[str, str], dict[int, str], set[str]]:
    """word/styles.xml içinden stil adı haritasını, başlık seviyesi->styleId eşlemesini ve numaralı stilleri okur."""
    if "word/styles.xml" not in package.namelist():
        return {}, {}, set()
    try:
        root = etree.fromstring(package.read("word/styles.xml"), _safe_xml_parser())
    except Exception:
        return {}, {}, set()
    styles: dict[str, str] = {}
    heading_ids: dict[int, str] = {}
    heading_scores: dict[int, int] = {}
    numbered_ids: set[str] = set()
    for st in root.findall("w:style", NS):
        sid = st.get(_wtag("styleId"))
        if not sid:
            continue
        name_el = st.find("w:name", NS)
        sname = str((name_el.get(_wtag("val")) if name_el is not None else sid) or sid)
        styles[sid] = sname
        if str(st.get(_wtag("type")) or "paragraph").lower() != "paragraph":
            continue
        p_pr = st.find("w:pPr", NS)
        if p_pr is not None:
            num_pr = p_pr.find("w:numPr", NS)
            if num_pr is not None:
                nid_el = num_pr.find("w:numId", NS)
                nid_val = str(nid_el.get(_wtag("val")) or "").strip() if nid_el is not None else ""
                if nid_val and nid_val != "0":
                    numbered_ids.add(sid)
        if _is_toc_style(sid, sname):
            continue
        lvl: Optional[int] = None
        score = 0
        for cand_txt, base_sc in ((sname, 3), (sid, 2)):
            low = str(cand_txt or "").strip().casefold()
            m = re.match(r"^(?:heading|baslik|başlık|balk)\s*(\d+)$", low)
            if m:
                parsed = int(m.group(1))
                if 1 <= parsed <= 9:
                    lvl = parsed
                    score = base_sc + (1 if low.startswith("heading") else 0)
                    break
        if lvl is None and p_pr is not None:
            ol_el = p_pr.find("w:outlineLvl", NS)
            if ol_el is not None and str(ol_el.get(_wtag("val")) or "").isdigit():
                parsed = int(ol_el.get(_wtag("val"))) + 1
                if 1 <= parsed <= 9:
                    lvl = parsed
                    score = 1
        if lvl is not None and score > heading_scores.get(lvl, 0):
            heading_scores[lvl] = score
            heading_ids[lvl] = sid
    return styles, heading_ids, numbered_ids


def _read_styles_map(package: ZipFile) -> dict[str, str]:
    styles, _, _ = _read_styles_catalog(package)
    return styles


def _parse_requested_heading_level(style: Optional[str]) -> Optional[int]:
    low = str(style or "").strip().casefold()
    if not low:
        return None
    m = re.match(r"^(?:heading|baslik|başlık|balk)\s*(\d+)$", low)
    if m:
        lvl = int(m.group(1))
        if 1 <= lvl <= 9:
            return lvl
    return None


def _resolve_heading_style_and_level(
    style: Optional[str],
    styles_map: dict[str, str],
    heading_style_ids: dict[int, str],
) -> tuple[Optional[str], Optional[int]]:
    """İstenen başlık/paragraf stilini belgenin gerçek styles.xml styleId değerine çözümler."""
    raw = str(style or "").strip()
    if not raw:
        return None, None
    req_lvl = _parse_requested_heading_level(raw)
    if req_lvl is not None:
        if raw in styles_map:
            return raw, req_lvl
        if req_lvl in heading_style_ids:
            return heading_style_ids[req_lvl], req_lvl
        return (raw if not styles_map else None), req_lvl
    if raw in styles_map:
        return raw, None


def _ensure_heading_style_in_styles_xml(
    original: ZipFile,
    extra_xml_parts: dict[str, etree._Element],
    styles_map: dict[str, str],
    heading_style_ids: dict[int, str],
    level: int,
) -> Optional[str]:
    """word/styles.xml içinde istenen Heading seviyesi yoksa geçerli OOXML stil tanımını ekler."""
    if level in heading_style_ids:
        return heading_style_ids[level]
    if "word/styles.xml" not in original.namelist():
        return None
    styles_root = extra_xml_parts.get("word/styles.xml")
    if styles_root is None:
        try:
            styles_root = etree.fromstring(original.read("word/styles.xml"), _safe_xml_parser())
        except Exception:
            return None
        extra_xml_parts["word/styles.xml"] = styles_root

    style_id = f"Heading{level}"
    if style_id in styles_map:
        style_id = f"IZHeading{level}"

    st = etree.SubElement(styles_root, _wtag("style"))
    st.set(_wtag("type"), "paragraph")
    st.set(_wtag("styleId"), style_id)
    name_el = etree.SubElement(st, _wtag("name"))
    name_el.set(_wtag("val"), f"heading {level}")
    if "Normal" in styles_map:
        based_el = etree.SubElement(st, _wtag("basedOn"))
        based_el.set(_wtag("val"), "Normal")
        next_el = etree.SubElement(st, _wtag("next"))
        next_el.set(_wtag("val"), "Normal")
    ui_el = etree.SubElement(st, _wtag("uiPriority"))
    ui_el.set(_wtag("val"), "9")
    etree.SubElement(st, _wtag("qFormat"))

    p_pr = etree.SubElement(st, _wtag("pPr"))
    etree.SubElement(p_pr, _wtag("keepNext"))
    etree.SubElement(p_pr, _wtag("keepLines"))
    sp = etree.SubElement(p_pr, _wtag("spacing"))
    before_tw = {1: "280", 2: "200"}.get(level, "140")
    after_tw = {1: "80", 2: "60"}.get(level, "40")
    sp.set(_wtag("before"), before_tw)
    sp.set(_wtag("after"), after_tw)
    ol = etree.SubElement(p_pr, _wtag("outlineLvl"))
    ol.set(_wtag("val"), str(max(0, min(8, level - 1))))

    r_pr = etree.SubElement(st, _wtag("rPr"))
    etree.SubElement(r_pr, _wtag("b"))
    etree.SubElement(r_pr, _wtag("bCs"))
    sz_half_pt = {1: "28", 2: "24", 3: "22"}.get(level, "22")
    sz = etree.SubElement(r_pr, _wtag("sz"))
    sz.set(_wtag("val"), sz_half_pt)
    sz_cs = etree.SubElement(r_pr, _wtag("szCs"))
    sz_cs.set(_wtag("val"), sz_half_pt)

    styles_map[style_id] = f"heading {level}"
    heading_style_ids[level] = style_id
    return style_id
    low = raw.casefold()
    for sid, sname in styles_map.items():
        if sid.casefold() == low or sname.casefold() == low:
            return sid, None
    return raw, None


def _ensure_heading_style_in_styles_xml(
    original: ZipFile,
    extra_xml_parts: dict[str, etree._Element],
    styles_map: dict[str, str],
    heading_style_ids: dict[int, str],
    level: int,
) -> Optional[str]:
    """word/styles.xml içinde istenen Heading seviyesi yoksa geçerli OOXML stil tanımını ekler."""
    if level in heading_style_ids:
        return heading_style_ids[level]
    if "word/styles.xml" not in original.namelist():
        return None
    styles_root = extra_xml_parts.get("word/styles.xml")
    if styles_root is None:
        try:
            styles_root = etree.fromstring(original.read("word/styles.xml"), _safe_xml_parser())
        except Exception:
            return None
        extra_xml_parts["word/styles.xml"] = styles_root

    style_id = f"Heading{level}"
    if style_id in styles_map:
        style_id = f"IZHeading{level}"

    st = etree.SubElement(styles_root, _wtag("style"))
    st.set(_wtag("type"), "paragraph")
    st.set(_wtag("styleId"), style_id)
    name_el = etree.SubElement(st, _wtag("name"))
    name_el.set(_wtag("val"), f"heading {level}")
    if "Normal" in styles_map:
        based_el = etree.SubElement(st, _wtag("basedOn"))
        based_el.set(_wtag("val"), "Normal")
        next_el = etree.SubElement(st, _wtag("next"))
        next_el.set(_wtag("val"), "Normal")
    ui_el = etree.SubElement(st, _wtag("uiPriority"))
    ui_el.set(_wtag("val"), "9")
    etree.SubElement(st, _wtag("qFormat"))

    p_pr = etree.SubElement(st, _wtag("pPr"))
    etree.SubElement(p_pr, _wtag("keepNext"))
    etree.SubElement(p_pr, _wtag("keepLines"))
    sp = etree.SubElement(p_pr, _wtag("spacing"))
    before_tw = {1: "280", 2: "200"}.get(level, "140")
    after_tw = {1: "80", 2: "60"}.get(level, "40")
    sp.set(_wtag("before"), before_tw)
    sp.set(_wtag("after"), after_tw)
    ol = etree.SubElement(p_pr, _wtag("outlineLvl"))
    ol.set(_wtag("val"), str(max(0, min(8, level - 1))))

    r_pr = etree.SubElement(st, _wtag("rPr"))
    etree.SubElement(r_pr, _wtag("b"))
    etree.SubElement(r_pr, _wtag("bCs"))
    sz_half_pt = {1: "28", 2: "24", 3: "22"}.get(level, "22")
    sz = etree.SubElement(r_pr, _wtag("sz"))
    sz.set(_wtag("val"), sz_half_pt)
    sz_cs = etree.SubElement(r_pr, _wtag("szCs"))
    sz_cs.set(_wtag("val"), sz_half_pt)

    styles_map[style_id] = f"heading {level}"
    heading_style_ids[level] = style_id
    return style_id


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


_TOC_TITLE_SET = {"içindekiler", "icindekiler", "contents", "table of contents"}


def _is_toc_title_text(text: str) -> bool:
    norm = " ".join(str(text or "").strip().casefold().split())
    return norm in _TOC_TITLE_SET


def _is_toc_style(style_id: str, style_name: str) -> bool:
    sid = str(style_id or "").strip().casefold()
    sname = str(style_name or "").strip().casefold()
    if sid.startswith("toc"):
        return True
    return sname.startswith(("toc", "table of contents", "içindekiler", "icindekiler"))


def _extract_heading_level(
    style_id: str,
    style_name: str,
    outline_el: Optional[etree._Element],
) -> Optional[int]:
    if _is_toc_style(style_id, style_name):
        return None
    if outline_el is not None:
        val = str(outline_el.get(_wtag("val")) or "").strip()
        if val.isdigit():
            lvl = int(val)
            if 0 <= lvl <= 8:
                return lvl + 1
    for candidate in (style_id, style_name):
        low = str(candidate or "").strip().casefold()
        m = re.search(r"(?:heading|baslik|başlık|balk)\s*(\d+)$", low)
        if m:
            lvl = int(m.group(1))
            if 1 <= lvl <= 9:
                return lvl
    return None


def _is_bold_paragraph(p_el: etree._Element) -> bool:
    runs = [r for r in p_el.findall("./w:r", NS) if _element_text(r).strip()]
    if not runs:
        return False
    bold_runs = 0
    for r in runs:
        r_pr = r.find("w:rPr", NS)
        b_el = r_pr.find("w:b", NS) if r_pr is not None else None
        if b_el is not None and str(b_el.get(_wtag("val")) or "1").lower() not in {"0", "false", "off"}:
            bold_runs += 1
    return bold_runs == len(runs)


def _extract_paragraph_visual_hints(p_el: etree._Element) -> tuple[bool, Optional[float]]:
    is_bold = _is_bold_paragraph(p_el)
    max_pt: Optional[float] = None
    for r in p_el.findall("./w:r", NS):
        if not _element_text(r).strip():
            continue
        r_pr = r.find("w:rPr", NS)
        if r_pr is None:
            continue
        for tag_name in ("sz", "szCs"):
            sz_el = r_pr.find(f"w:{tag_name}", NS)
            if sz_el is not None:
                raw_val = str(sz_el.get(_wtag("val")) or "").strip()
                if raw_val.isdigit():
                    pt = int(raw_val) / 2.0
                    if max_pt is None or pt > max_pt:
                        max_pt = pt
    return is_bold, max_pt


_CAPTION_OR_META_PREFIX_RE = re.compile(
    r"^(?:tablo|şekil|sekil|grafik|resim|ek|not|kaynak|sayfa)\s*\d*\s*[:.\-–—]",
    re.IGNORECASE,
)


def _detect_numbered_heading_candidate(p_el: etree._Element, text: str) -> Optional[int]:
    clean = " ".join(str(text or "").split())
    if not (2 <= len(clean) <= 115) or _is_toc_title_text(clean):
        return None
    if clean.endswith((".", ",", ";", ":")) and not re.match(r"^\d+(?:\.\d+)+\.?$", clean):
        return None
    m = re.match(r"^(?:BÖLÜM\s+)?(\d+(?:\.\d+){0,3})\.?\s+(.+)$", clean, re.IGNORECASE)
    if m:
        num_token = m.group(1)
        body_part = m.group(2).strip()
        if len(body_part) >= 2 and not body_part.endswith("."):
            if "." in num_token or _is_bold_paragraph(p_el) or clean.upper() == clean:
                return min(4, num_token.count(".") + 1)
    if _is_bold_paragraph(p_el) and clean.upper() == clean and len(clean) <= 60 and any(ch.isalpha() for ch in clean):
        if clean.casefold() not in {"not", "kaynak", "tablo", "şekil", "ozet"}:
            return 1
    return None


def _detect_unnumbered_heading_candidate(
    p_el: etree._Element,
    text: str,
    *,
    is_bold: Optional[bool] = None,
    font_size_pt: Optional[float] = None,
    keep_next: bool = False,
) -> Optional[int]:
    clean = " ".join(str(text or "").split())
    if not (3 <= len(clean) <= 95) or _is_toc_title_text(clean):
        return None
    if clean.endswith((".", ",", ";", ":", "?", "!")):
        return None
    if clean.startswith(("•", "▪", "- ", "* ")) or "\t" in text or "|" in clean or "http" in clean.lower():
        return None
    if _CAPTION_OR_META_PREFIX_RE.match(clean):
        return None
    if not any(ch.isalpha() for ch in clean):
        return None
    if is_bold is None or font_size_pt is None:
        b_flag, sz_pt = _extract_paragraph_visual_hints(p_el)
        if is_bold is None:
            is_bold = b_flag
        if font_size_pt is None:
            font_size_pt = sz_pt
    has_signal = (
        (bool(is_bold) and len(clean) <= 85)
        or (font_size_pt is not None and font_size_pt >= 12.5)
        or (keep_next and len(clean) <= 80)
    )
    if not has_signal:
        return None
    if (font_size_pt is not None and font_size_pt >= 14.0) or (
        bool(is_bold) and clean.upper() == clean and clean.lower() != clean and len(clean) <= 60
    ):
        return 1
    return 2


def _detect_dominant_font(body: etree._Element, package: Optional[ZipFile] = None) -> str:
    counts: dict[str, int] = {}
    for p in list(body)[:120]:
        if p.tag != _wtag("p"):
            continue
        for r in p.findall("./w:r", NS):
            r_pr = r.find("w:rPr", NS)
            rf = r_pr.find("w:rFonts", NS) if r_pr is not None else None
            if rf is None:
                continue
            fn = str(rf.get(_wtag("ascii")) or rf.get(_wtag("hAnsi")) or rf.get(_wtag("cs")) or "").strip()
            if fn:
                counts[fn] = counts.get(fn, 0) + 1
    if counts:
        return max(counts.items(), key=lambda kv: kv[1])[0]
    if package is not None and "word/styles.xml" in package.namelist():
        try:
            s_root = etree.fromstring(package.read("word/styles.xml"), _safe_xml_parser())
            for xp in (
                ".//w:docDefaults//w:rFonts",
                ".//w:style[@w:styleId='Normal']//w:rFonts",
            ):
                rf = s_root.find(xp, NS)
                if rf is not None:
                    fn = str(rf.get(_wtag("ascii")) or rf.get(_wtag("hAnsi")) or "").strip()
                    if fn:
                        return fn
        except Exception:
            pass
    return "Times New Roman"


def _is_sdt_toc(sdt_el: etree._Element) -> bool:
    sdt_pr = sdt_el.find("w:sdtPr", NS)
    if sdt_pr is not None:
        gallery = sdt_pr.find(".//w:docPartGallery", NS)
        if gallery is not None:
            g_val = str(gallery.get(_wtag("val")) or "").casefold()
            if "table of contents" in g_val or "içindekiler" in g_val or g_val == "toc":
                return True
        for tag_name in ("alias", "tag"):
            el = sdt_pr.find(f"w:{tag_name}", NS)
            if el is not None:
                v = str(el.get(_wtag("val")) or "").casefold()
                if "içindekiler" in v or "icindekiler" in v or "table of contents" in v or v == "toc":
                    return True
    for instr in sdt_el.findall(".//w:instrText", NS):
        if instr.text and re.search(r"\bTOC\b", instr.text, re.IGNORECASE):
            return True
    return False


def _find_static_toc_range(body_children: list[etree._Element], raw_texts: list[str], styles_map: dict[str, str]) -> Optional[tuple[int, int]]:
    toc_start = None
    for idx, child in enumerate(body_children):
        if etree.QName(child).localname == "p" and _is_toc_title_text(raw_texts[idx]):
            toc_start = idx
            break
    if toc_start is None:
        return None
    end_idx = toc_start
    for idx in range(toc_start + 1, min(len(body_children), toc_start + 85)):
        el = body_children[idx]
        tag = etree.QName(el).localname
        if tag == "sectPr":
            break
        if tag == "tbl":
            break
        if tag == "sdt":
            if _is_sdt_toc(el):
                end_idx = idx
                continue
            break
        if tag != "p":
            break
        p_pr = el.find("w:pPr", NS)
        p_style_el = p_pr.find("w:pStyle", NS) if p_pr is not None else None
        style_id = str(p_style_el.get(_wtag("val")) or "") if p_style_el is not None else ""
        style_name = styles_map.get(style_id, style_id)
        outline_el = p_pr.find("w:outlineLvl", NS) if p_pr is not None else None
        has_fld = any(
            it.text and re.search(r"\b(?:TOC|PAGEREF|HYPERLINK)\b", it.text, re.IGNORECASE)
            for it in el.findall(".//w:instrText", NS)
        )
        txt = raw_texts[idx]
        h_lvl = _extract_heading_level(style_id, style_name, outline_el)
        if h_lvl is not None and not _is_toc_title_text(txt):
            break
        if _is_toc_style(style_id, style_name) or has_fld:
            end_idx = idx
            if el.find(".//w:br[@w:type='page']", NS) is not None:
                break
            continue
        # Statik içindekiler satırı (nokta/sekme/sayfa no sonu) veya boş ara paragraf
        if not txt or re.search(r"(?:\.{2,}|\t)\s*\d*\s*$", txt) or re.match(r"^(?:\d+(?:\.\d+)*\.?\s+).{2,90}\s+\d{1,3}$", txt):
            end_idx = idx
            if el.find(".//w:br[@w:type='page']", NS) is not None or el.find(".//w:lastRenderedPageBreak", NS) is not None:
                break
            continue
        break
    return (toc_start, end_idx)


def _extract_num_pr(p_pr: Optional[etree._Element]) -> tuple[Optional[str], Optional[str]]:
    if p_pr is None:
        return None, None
    num_pr = p_pr.find("w:numPr", NS)
    if num_pr is None:
        return None, None
    num_id_el = num_pr.find("w:numId", NS)
    ilvl_el = num_pr.find("w:ilvl", NS)
    num_id = str(num_id_el.get(_wtag("val")) or "") if num_id_el is not None else None
    ilvl = str(ilvl_el.get(_wtag("val")) or "") if ilvl_el is not None else None
    return (num_id or None), (ilvl or None)


def _read_update_fields_flag(package: ZipFile) -> bool:
    if "word/settings.xml" not in package.namelist():
        return False
    try:
        root = etree.fromstring(package.read("word/settings.xml"), _safe_xml_parser())
    except Exception:
        return False
    uf = root.find("w:updateFields", NS)
    if uf is None:
        return False
    val = str(uf.get(_wtag("val")) or "true").strip().lower()
    return val in {"1", "true", "on", "yes"}


def analyze_word_structure(
    source: Path,
    *,
    query: str = "",
    offset: int = 0,
    limit: Optional[int] = None,
    view: str = "",
    max_elements: int = 240,
) -> dict[str, Any]:
    """DOCX belgesinin OOXML gövde ağacını, başlık anahattını, içindekileri, tablolarını ve görsellerini analiz eder."""
    safe_offset = max(0, int(offset or 0))
    page_limit = max(1, int(limit)) if limit is not None else max(1, int(max_elements or 240))
    view_norm = str(view or "").strip().lower()

    with ZipFile(source) as package:
        names = package.namelist()
        stories = _stories(package)
        rels = _read_relationships(package)
        styles_map = _read_styles_map(package)
        update_fields_enabled = _read_update_fields_flag(package)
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

        static_toc_range = _find_static_toc_range(body_children, raw_texts, styles_map)
        matched_elements: list[dict[str, Any]] = []
        headings_outline: list[dict[str, Any]] = []
        numbered_candidates: list[dict[str, Any]] = []
        unnumbered_candidates: list[dict[str, Any]] = []
        is_outline_view = view_norm in {"outline", "compact"}
        toc_sdt_list: list[dict[str, Any]] = []
        toc_field_indices: list[int] = []
        toc_styled_indices: list[int] = []
        toc_heading_idx: Optional[int] = static_toc_range[0] if static_toc_range is not None else None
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
            in_static_toc = static_toc_range is not None and static_toc_range[0] <= idx <= static_toc_range[1]
            if tag == "p":
                p_counter += 1
                p_pr = child.find("w:pPr", NS)
                p_style_el = p_pr.find("w:pStyle", NS) if p_pr is not None else None
                style_id = str(p_style_el.get(_wtag("val")) or "") if p_style_el is not None else ""
                style_name = styles_map.get(style_id, style_id)
                outline_el = p_pr.find("w:outlineLvl", NS) if p_pr is not None else None
                num_id, ilvl = _extract_num_pr(p_pr)
                keep_next = p_pr is not None and p_pr.find("w:keepNext", NS) is not None
                has_lrpb = child.find(".//w:lastRenderedPageBreak", NS) is not None
                has_page_br = has_lrpb or any(
                    br.get(_wtag("type")) == "page" for br in child.findall(".//w:br", NS)
                ) or (p_pr is not None and p_pr.find("w:pageBreakBefore", NS) is not None)
                has_toc_field = any(
                    it.text and re.search(r"\bTOC\b", it.text, re.IGNORECASE)
                    for it in child.findall(".//w:instrText", NS)
                )
                has_field = has_toc_field or (child.find(".//w:fldChar", NS) is not None)
                run_count = len(child.findall("./w:r", NS))
                text = raw_texts[idx]
                h_level = _extract_heading_level(style_id, style_name, outline_el)
                is_toc_s = _is_toc_style(style_id, style_name)
                is_bold_p, font_sz_pt = _extract_paragraph_visual_hints(child)

                if has_toc_field:
                    toc_field_indices.append(idx)
                if is_toc_s or in_static_toc:
                    toc_styled_indices.append(idx)
                if toc_heading_idx is None and _is_toc_title_text(text):
                    toc_heading_idx = idx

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
                    if not q_cf or q_cf in text.casefold() or any(q_cf in x["text"].casefold() for x in ctx["before"] + ctx["after"]):
                        images_with_context.append({
                            "body_index": idx,
                            "paragraph": p_counter,
                            "images": img_items,
                            "caption_or_text": text[:240],
                            "context_before": ctx["before"],
                            "context_after": ctx["after"],
                        })

                if h_level is not None and not in_static_toc:
                    headings_count += 1
                    if len(headings_outline) < 250 and (text or num_id):
                        h_entry: dict[str, Any] = {
                            "body_index": idx,
                            "level": h_level,
                            "kind": "heading",
                            "style": style_id or style_name,
                            "text": text[:160],
                        }
                        if num_id:
                            h_entry["num_id"] = num_id
                            if ilvl is not None:
                                h_entry["ilvl"] = ilvl
                        headings_outline.append(h_entry)
                elif not in_static_toc and not is_toc_s and not img_items:
                    cand_lvl = _detect_numbered_heading_candidate(child, text)
                    if cand_lvl is not None and len(numbered_candidates) < 200:
                        cand_entry: dict[str, Any] = {
                            "body_index": idx,
                            "level": cand_lvl,
                            "kind": "numbered_candidate",
                            "style": style_id or "Normal",
                            "text": text[:160],
                        }
                        if is_bold_p:
                            cand_entry["bold"] = True
                        if font_sz_pt is not None:
                            cand_entry["font_size_pt"] = font_sz_pt
                        if num_id:
                            cand_entry["num_id"] = num_id
                            if ilvl is not None:
                                cand_entry["ilvl"] = ilvl
                        numbered_candidates.append(cand_entry)
                    else:
                        un_lvl = _detect_unnumbered_heading_candidate(
                            child, text, is_bold=is_bold_p, font_size_pt=font_sz_pt, keep_next=keep_next
                        )
                        if un_lvl is not None and len(unnumbered_candidates) < 200:
                            un_entry: dict[str, Any] = {
                                "body_index": idx,
                                "level": un_lvl,
                                "kind": "heading_candidate",
                                "style": style_id or "Normal",
                                "text": text[:160],
                            }
                            if is_bold_p:
                                un_entry["bold"] = True
                            if font_sz_pt is not None:
                                un_entry["font_size_pt"] = font_sz_pt
                            if num_id:
                                un_entry["num_id"] = num_id
                            unnumbered_candidates.append(un_entry)

                include_item = True
                if q_cf:
                    include_item = q_cf in text.casefold() or bool(img_items) or (h_level is not None and q_cf in text.casefold())
                if view_norm == "toc":
                    include_item = include_item and (in_static_toc or has_toc_field or is_toc_s or idx == toc_heading_idx)
                elif view_norm == "headings":
                    include_item = False
                elif view_norm == "tables":
                    include_item = False
                elif view_norm == "images":
                    include_item = bool(img_items)
                elif is_outline_view:
                    include_item = include_item and bool(text or num_id or img_items)

                if include_item:
                    if is_outline_view:
                        compact_item: dict[str, Any] = {"body_index": idx, "t": text[:110]}
                        if style_id and style_id != "Normal":
                            compact_item["s"] = style_id
                        if h_level is not None:
                            compact_item["h"] = h_level
                        if is_bold_p:
                            compact_item["b"] = 1
                        if font_sz_pt is not None and font_sz_pt >= 12.0:
                            compact_item["sz"] = font_sz_pt
                        if keep_next:
                            compact_item["kn"] = 1
                        if num_id is not None:
                            compact_item["num"] = num_id
                        matched_elements.append(compact_item)
                    else:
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
                        if h_level is not None:
                            item["heading_level"] = h_level
                        if outline_el is not None:
                            item["outline_level"] = outline_el.get(_wtag("val"))
                        if num_id is not None:
                            item["num_id"] = num_id
                            if ilvl is not None:
                                item["ilvl"] = ilvl
                        if keep_next:
                            item["keep_next"] = True
                        if has_page_br:
                            item["has_page_break"] = True
                        if has_field:
                            item["has_field"] = True
                        if img_items:
                            item["images"] = img_items
                        matched_elements.append(item)

            elif tag == "tbl":
                rows_el = child.findall("./w:tr", NS)
                sample_rows: list[list[str]] = []
                rows_preview: list[dict[str, Any]] = []
                max_c = 0
                for r_i, tr in enumerate(rows_el[:12]):
                    cells = [_element_text(tc).strip()[:120] for tc in tr.findall("./w:tc", NS)]
                    max_c = max(max_c, len(cells))
                    if r_i < 4:
                        sample_rows.append(cells[:6])
                    rows_preview.append({"row": r_i, "cells": cells[:6]})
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
                                "text": _element_text(nested_sdt).strip()[:200],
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
                if not q_cf or q_cf in raw_texts[idx].casefold():
                    tables_summary.append(tbl_info)
                include_tbl = (not q_cf or q_cf in raw_texts[idx].casefold()) and view_norm not in {"headings", "toc", "images"}
                if include_tbl:
                    if is_outline_view:
                        matched_elements.append({
                            "body_index": idx,
                            "type": "tbl",
                            "rows": len(rows_el),
                            "cols": max_c,
                            "t": raw_texts[idx][:90],
                        })
                    else:
                        matched_elements.append({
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
                ][:12]
                s_idx = sdt_index_by_el.get(child)
                is_toc = _is_sdt_toc(child)
                sdt_entry = {
                    "sdt_index": s_idx,
                    "body_index": idx,
                    "in_table": False,
                    "is_toc": is_toc,
                    "alias": alias_val,
                    "tag": tag_val,
                    "text": sdt_txt[:260],
                    "items": sdt_items,
                }
                sdt_summary.append(sdt_entry)
                if is_toc:
                    toc_sdt_list.append({
                        "sdt_index": s_idx,
                        "body_index": idx,
                        "alias": alias_val,
                        "tag": tag_val,
                        "has_toc_field": any(
                            it.text and re.search(r"\bTOC\b", it.text, re.IGNORECASE)
                            for it in child.findall(".//w:instrText", NS)
                        ),
                        "entries_count": len(sdt_items),
                        "sample_entries": sdt_items[:12],
                    })
                include_sdt = (not q_cf or q_cf in sdt_txt.casefold() or q_cf in alias_val.casefold() or q_cf in tag_val.casefold())
                if view_norm == "toc":
                    include_sdt = include_sdt and (is_toc or in_static_toc)
                elif view_norm in {"headings", "tables", "images"}:
                    include_sdt = False
                if include_sdt:
                    matched_elements.append({
                        "body_index": idx,
                        "sdt_index": s_idx,
                        "type": "sdt",
                        "is_toc": is_toc,
                        "alias": alias_val,
                        "tag": tag_val,
                        "text": sdt_txt[:360],
                        "items": sdt_items,
                    })
            else:
                if not q_cf and view_norm in {"", "all", "elements"}:
                    matched_elements.append({"body_index": idx, "type": tag, "text": raw_texts[idx][:200]})

        all_candidates = numbered_candidates + unnumbered_candidates
        if all_candidates:
            merged = headings_outline + all_candidates
            seen_bidx = set()
            deduped: list[dict[str, Any]] = []
            for entry in sorted(merged, key=lambda x: x["body_index"]):
                if entry["body_index"] not in seen_bidx:
                    seen_bidx.add(entry["body_index"])
                    deduped.append(entry)
            headings_outline = deduped[:250]

        header_footer_parts = sorted(p for p in stories if p != "word/document.xml")
        total_elements = len(matched_elements)
        elements = [] if view_norm == "headings" else matched_elements[safe_offset : safe_offset + page_limit]
        has_more = False if view_norm == "headings" else (safe_offset + len(elements)) < total_elements
        next_offset = (safe_offset + len(elements)) if has_more else None

        toc_summary: dict[str, Any] = {
            "has_toc_sdt": bool(toc_sdt_list),
            "toc_sdt": toc_sdt_list,
            "toc_heading_body_index": toc_heading_idx,
            "toc_field_body_indices": toc_field_indices[:20],
            "toc_styled_body_indices": toc_styled_indices[:60],
            "static_toc_range": list(static_toc_range) if static_toc_range is not None else None,
            "update_fields_enabled": update_fields_enabled,
        }

        include_heavy = safe_offset == 0 and view_norm not in {"headings", "elements", "outline", "compact"}
        result: dict[str, Any] = {
            "total_body_children": len(body_children),
            "paragraphs_count": p_counter,
            "tables_count": tbl_counter,
            "sdt_count": len(all_sdts),
            "headings_count": headings_count,
            "media_count": len(media_files),
            "header_footer_parts": header_footer_parts,
            "toc_summary": toc_summary,
            "headings_outline": headings_outline if (safe_offset == 0 or view_norm in {"headings", "toc", "outline", "compact"}) else [],
            "total_elements": total_elements,
            "offset": 0 if view_norm == "headings" else safe_offset,
            "limit": 0 if view_norm == "headings" else page_limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "truncated": has_more,
            "elements": elements,
        }
        if view_norm in {"headings", "toc"} and safe_offset == 0:
            first_paras: list[dict[str, Any]] = []
            for idx, child in enumerate(body_children):
                if etree.QName(child).localname == "p" and raw_texts[idx]:
                    p_pr_fp = child.find("w:pPr", NS)
                    ps_fp = p_pr_fp.find("w:pStyle", NS) if p_pr_fp is not None else None
                    first_paras.append({
                        "body_index": idx,
                        "style": str(ps_fp.get(_wtag("val")) or "") if ps_fp is not None else "",
                        "text": raw_texts[idx][:120],
                    })
                    if len(first_paras) >= 8:
                        break
            result["first_paragraphs"] = first_paras
            if static_toc_range is not None:
                s_i, e_i = static_toc_range
                result["static_toc_preview"] = [
                    {"body_index": k, "text": raw_texts[k][:140]}
                    for k in range(s_i, min(e_i + 1, s_i + 25))
                    if raw_texts[k]
                ]
        if include_heavy:
            if view_norm in {"", "all", "images"}:
                result["media_files"] = media_files[:40]
                result["images_with_context"] = images_with_context[:30]
            if view_norm in {"", "all", "tables"}:
                result["tables_summary"] = tables_summary[:25]
            if view_norm in {"", "all", "toc"}:
                result["sdt_summary"] = sdt_summary[:30]
        return result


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
    bookmark_starts: list[etree._Element] = []
    bookmark_ends: list[etree._Element] = []
    for child in list(p_el):
        if child.tag == _wtag("pPr"):
            continue
        if child.tag == _wtag("bookmarkStart"):
            bookmark_starts.append(child)
            p_el.remove(child)
            continue
        if child.tag == _wtag("bookmarkEnd"):
            bookmark_ends.append(child)
            p_el.remove(child)
            continue
        p_el.remove(child)
    for bm in bookmark_starts:
        p_el.append(bm)
    r = etree.SubElement(p_el, _wtag("r"))
    if r_pr_copy is not None:
        r.append(r_pr_copy)
    if has_lrpb:
        etree.SubElement(r, _wtag("lastRenderedPageBreak"))
    t = etree.SubElement(r, _wtag("t"))
    t.text = new_text
    _set_preserve_space_if_needed(t)
    for bm in bookmark_ends:
        p_el.append(bm)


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
    clear_outline_level: bool = False,
    clear_numbering: bool = False,
    suppress_style_numbering: bool = False,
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
        ps = _ensure_child(p_pr, "pStyle", prepend=True)
        ps.set(_wtag("val"), str(style).strip())
    if clear_numbering:
        for old_np in list(p_pr.findall(_wtag("numPr"))):
            p_pr.remove(old_np)
        if suppress_style_numbering:
            np_el = etree.SubElement(p_pr, _wtag("numPr"))
            nid_el = etree.SubElement(np_el, _wtag("numId"))
            nid_el.set(_wtag("val"), "0")
    if clear_outline_level:
        for old_ol in list(p_pr.findall(_wtag("outlineLvl"))):
            p_pr.remove(old_ol)
    elif outline_level is not None:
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


_HEADING_NUMBER_PREFIX_PATTERNS = (
    re.compile(r"^(?:BÖLÜM|Bölüm|bölüm)\s+\d+(?:\.\d+)*\.?\s*[:\-–—.]?\s+"),
    re.compile(r"^\d{1,2}(?:\.\d{1,2})+\.?(?:\)|\s*[:\-–—])?\s+"),
    re.compile(r"^\d{1,2}(?:\.|\))\s+"),
    re.compile(r"^\d{1,2}\s*[-–—:]\s+"),
)


def _strip_leading_heading_number(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return ""
    for pat in _HEADING_NUMBER_PREFIX_PATTERNS:
        candidate = pat.sub("", clean, count=1).strip()
        if candidate and candidate != clean and any(ch.isalnum() for ch in candidate):
            return candidate
    return clean


def _format_heading_number(counters: list[int], level: int, trailing_dot: Any) -> str:
    nums = ".".join(str(counters[i]) for i in range(level))
    if trailing_dot is True or str(trailing_dot or "").strip().lower() in {"all", "true"}:
        return f"{nums}."
    if trailing_dot is False or str(trailing_dot or "").strip().lower() in {"none", "false"}:
        return nums
    return f"{nums}." if level == 1 else nums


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


def _collect_toc_entries_from_body(
    body: etree._Element,
    styles_map: dict[str, str],
    *,
    max_level: int = 3,
) -> list[dict[str, Any]]:
    body_children = list(body)
    raw_texts = [_element_text(el).strip() if etree.QName(el).localname == "p" else "" for el in body_children]
    static_toc_range = _find_static_toc_range(body_children, raw_texts, styles_map)
    styled_entries: list[dict[str, Any]] = []
    candidate_entries: list[dict[str, Any]] = []

    for idx, child in enumerate(body_children):
        if etree.QName(child).localname != "p":
            continue
        if static_toc_range is not None and static_toc_range[0] <= idx <= static_toc_range[1]:
            continue
        text = raw_texts[idx]
        if not text or _is_toc_title_text(text):
            continue
        p_pr = child.find("w:pPr", NS)
        p_style_el = p_pr.find("w:pStyle", NS) if p_pr is not None else None
        style_id = str(p_style_el.get(_wtag("val")) or "") if p_style_el is not None else ""
        style_name = styles_map.get(style_id, style_id)
        if _is_toc_style(style_id, style_name):
            continue
        outline_el = p_pr.find("w:outlineLvl", NS) if p_pr is not None else None
        lvl = _extract_heading_level(style_id, style_name, outline_el)
        if lvl is not None and lvl <= max_level:
            styled_entries.append({"text": text[:200], "level": lvl, "body_index": idx})
        elif child.find(".//a:blip", NS) is None:
            cand = _detect_numbered_heading_candidate(child, text)
            if cand is not None and cand <= max_level:
                candidate_entries.append({"text": text[:200], "level": cand, "body_index": idx})

    if not styled_entries:
        return candidate_entries
    if len(styled_entries) < 2:
        seen_idx = {e["body_index"] for e in styled_entries}
        merged = styled_entries + [c for c in candidate_entries if c["body_index"] not in seen_idx]
        return sorted(merged, key=lambda x: x["body_index"])
    explicit_num_cands = [
        c for c in candidate_entries
        if re.match(r"^(?:BÖLÜM\s+)?\d+(?:\.\d+)*\.?\s+\S", c["text"], re.IGNORECASE)
    ]
    if explicit_num_cands:
        seen_idx = {e["body_index"] for e in styled_entries}
        merged = styled_entries + [c for c in explicit_num_cands if c["body_index"] not in seen_idx]
        return sorted(merged, key=lambda x: x["body_index"])
    return styled_entries


def _build_toc_entry_paragraphs(
    entries: list[dict[str, Any]],
    *,
    include_toc_field: bool = True,
    max_level: int = 3,
    font_name: str = "Times New Roman",
) -> list[etree._Element]:
    paragraphs: list[etree._Element] = []
    if not entries:
        p = etree.Element(_wtag("p"))
        if include_toc_field:
            r_b = etree.SubElement(p, _wtag("r"))
            fc_b = etree.SubElement(r_b, _wtag("fldChar"))
            fc_b.set(_wtag("fldCharType"), "begin")
            r_i = etree.SubElement(p, _wtag("r"))
            it = etree.SubElement(r_i, _wtag("instrText"))
            it.set(XML_SPACE, "preserve")
            it.text = f' TOC \\o "1-{max_level}" \\h \\z \\u '
            r_s = etree.SubElement(p, _wtag("r"))
            fc_s = etree.SubElement(r_s, _wtag("fldChar"))
            fc_s.set(_wtag("fldCharType"), "separate")
        r_t = etree.SubElement(p, _wtag("r"))
        t = etree.SubElement(r_t, _wtag("t"))
        t.text = "İçindekiler (Word'de Alanları Güncelle ile sayfa numaraları yenilenebilir)"
        if include_toc_field:
            r_e = etree.SubElement(p, _wtag("r"))
            fc_e = etree.SubElement(r_e, _wtag("fldChar"))
            fc_e.set(_wtag("fldCharType"), "end")
        paragraphs.append(p)
        return paragraphs

    for i, raw_entry in enumerate(entries):
        if isinstance(raw_entry, str):
            title_txt = raw_entry.strip()
            lvl = 1
            page_txt = ""
        else:
            title_txt = str(raw_entry.get("text") or raw_entry.get("title") or "").strip()
            lvl = max(1, min(6, int(raw_entry.get("level") or 1)))
            page_val = raw_entry.get("page")
            page_txt = str(page_val).strip() if page_val is not None and str(page_val).strip() else ""
        if not title_txt:
            continue

        p = etree.Element(_wtag("p"))
        p_pr = etree.SubElement(p, _wtag("pPr"))
        ind_twips = (lvl - 1) * 260
        if ind_twips > 0:
            ind = etree.SubElement(p_pr, _wtag("ind"))
            ind.set(_wtag("left"), str(ind_twips))
        if page_txt:
            tabs = etree.SubElement(p_pr, _wtag("tabs"))
            tab = etree.SubElement(tabs, _wtag("tab"))
            tab.set(_wtag("val"), "right")
            tab.set(_wtag("leader"), "dot")
            tab.set(_wtag("pos"), "9000")
        spacing = etree.SubElement(p_pr, _wtag("spacing"))
        spacing.set(_wtag("before"), "40" if lvl == 1 else "0")
        spacing.set(_wtag("after"), "60")

        if include_toc_field and not paragraphs:
            r_b = etree.SubElement(p, _wtag("r"))
            fc_b = etree.SubElement(r_b, _wtag("fldChar"))
            fc_b.set(_wtag("fldCharType"), "begin")
            r_i = etree.SubElement(p, _wtag("r"))
            it = etree.SubElement(r_i, _wtag("instrText"))
            it.set(XML_SPACE, "preserve")
            it.text = f' TOC \\o "1-{max_level}" \\h \\z \\u '
            r_s = etree.SubElement(p, _wtag("r"))
            fc_s = etree.SubElement(r_s, _wtag("fldChar"))
            fc_s.set(_wtag("fldCharType"), "separate")

        r = etree.SubElement(p, _wtag("r"))
        r_pr = etree.SubElement(r, _wtag("rPr"))
        rf = etree.SubElement(r_pr, _wtag("rFonts"))
        rf.set(_wtag("ascii"), font_name)
        rf.set(_wtag("hAnsi"), font_name)
        rf.set(_wtag("cs"), font_name)
        if lvl == 1:
            etree.SubElement(r_pr, _wtag("b"))
        sz_val = "22" if lvl == 1 else "20"
        sz = etree.SubElement(r_pr, _wtag("sz"))
        sz.set(_wtag("val"), sz_val)
        sz_cs = etree.SubElement(r_pr, _wtag("szCs"))
        sz_cs.set(_wtag("val"), sz_val)
        t = etree.SubElement(r, _wtag("t"))
        t.text = title_txt
        _set_preserve_space_if_needed(t)

        if page_txt:
            r_tab = etree.SubElement(p, _wtag("r"))
            etree.SubElement(r_tab, _wtag("tab"))
            r_pg = etree.SubElement(p, _wtag("r"))
            r_pg_pr = deepcopy(r_pr)
            r_pg.append(r_pg_pr)
            t_pg = etree.SubElement(r_pg, _wtag("t"))
            t_pg.text = page_txt

        paragraphs.append(p)

    if include_toc_field and paragraphs:
        r_e = etree.SubElement(paragraphs[-1], _wtag("r"))
        fc_e = etree.SubElement(r_e, _wtag("fldChar"))
        fc_e.set(_wtag("fldCharType"), "end")
    return paragraphs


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
    extra_xml_parts: dict[str, etree._Element] = {}
    applied_ops: list[dict[str, Any]] = []

    with ZipFile(source) as original:
        stories = _stories(original)
        styles_map, heading_style_ids, numbered_style_ids = _read_styles_catalog(original)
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
                for cand_s in (sv, styles_map.get(sv, "")):
                    m = re.search(r"(\d+)$", cand_s)
                    if m and any(k in cand_s.lower() for k in ("heading", "baslik", "başlık", "balk", "title")):
                        return int(m.group(1))
            return None

        def _resolve_or_create_style(req_style: Optional[str]) -> tuple[Optional[str], Optional[int]]:
            resolved_style, resolved_lvl = _resolve_heading_style_and_level(
                req_style, styles_map, heading_style_ids
            )
            if resolved_style is None and resolved_lvl is not None:
                resolved_style = _ensure_heading_style_in_styles_xml(
                    original, extra_xml_parts, styles_map, heading_style_ids, resolved_lvl
                )
            return resolved_style, resolved_lvl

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
                resolved_style, resolved_lvl = _resolve_or_create_style(raw_op.get("style"))
                outline_lvl = raw_op.get("outline_level")
                if outline_lvl is None and action == "update_heading" and resolved_lvl is not None:
                    outline_lvl = resolved_lvl - 1
                clear_outline_lvl = bool(raw_op.get("clear_heading")) or (
                    action == "update_heading"
                    and resolved_style is not None
                    and str(resolved_style).casefold() in {"normal", "bodytext"}
                    and outline_lvl is None
                )
                has_manual_num = isinstance(new_text, str) and bool(
                    re.match(r"^\d{1,2}(?:\.\d{1,2})*\.?\s+\S", new_text.strip())
                )
                clear_num = raw_op.get("clear_numbering") is True or (
                    action == "update_heading"
                    and raw_op.get("preserve_numbering") is not True
                    and has_manual_num
                )
                suppress_style_num = bool(clear_num and resolved_style and resolved_style in numbered_style_ids)
                _apply_paragraph_formatting(
                    target_el,
                    style=resolved_style,
                    outline_level=outline_lvl,
                    clear_outline_level=clear_outline_lvl,
                    clear_numbering=clear_num,
                    suppress_style_numbering=suppress_style_num,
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
                op_rec: dict[str, Any] = {"action": action, "body_index": int(body_idx)}
                if isinstance(new_text, str):
                    op_rec["new_text"] = new_text[:100]
                if resolved_style:
                    op_rec["style"] = resolved_style
                applied_ops.append(op_rec)

            elif action in {"renumber_headings", "normalize_headings"}:
                has_explicit_key = any(k in raw_op for k in ("headings", "items", "entries"))
                raw_items = raw_op.get("headings")
                if raw_items is None:
                    raw_items = raw_op.get("items")
                if raw_items is None:
                    raw_items = raw_op.get("entries")
                if has_explicit_key:
                    if not isinstance(raw_items, list) or not raw_items:
                        raise ValueError("renumber_headings için geçerli ve boş olmayan 'headings' listesi belirtin.")
                else:
                    raw_items = _collect_toc_entries_from_body(
                        body,
                        styles_map,
                        max_level=max(1, min(6, int(raw_op.get("max_level") or 6))),
                    )
                    if not raw_items:
                        raise ValueError("Yeniden numaralandırılacak başlık bulunamadı; 'headings' listesi belirtin.")

                by_index: dict[int, dict[str, Any]] = {}
                for item in raw_items:
                    if not isinstance(item, dict):
                        raise ValueError("renumber_headings içindeki her başlık öğesi sözlük (dict) olmalıdır.")
                    b_raw = item.get("body_index") if item.get("body_index") is not None else item.get("target_id")
                    t_el = _resolve_body_element(body_refs, b_raw)
                    if t_el.tag != _wtag("p"):
                        raise ValueError(f"Başlık hedefi bir Word paragrafı (<w:p>) değil (body_index={b_raw}).")
                    b_idx = int(b_raw)
                    by_index[b_idx] = item

                trailing_dot = raw_op.get("trailing_dot", "top_only")
                separator = str(raw_op.get("separator") if raw_op.get("separator") is not None else " ")
                strip_existing = raw_op.get("strip_existing_numbers") is not False
                apply_styles = raw_op.get("apply_styles") is not False
                clear_num = raw_op.get("preserve_numbering") is not True
                default_keep_next = raw_op.get("keep_next", True)

                counters = [0] * 6
                renumbered_count = 0
                sample_headings: list[str] = []
                for b_idx in sorted(by_index):
                    item = by_index[b_idx]
                    t_el = body_refs[b_idx]
                    raw_lvl = item.get("level")
                    if raw_lvl is None:
                        p_pr_cur = t_el.find("w:pPr", NS)
                        ps_cur = p_pr_cur.find("w:pStyle", NS) if p_pr_cur is not None else None
                        sid_cur = str(ps_cur.get(_wtag("val")) or "") if ps_cur is not None else ""
                        ol_cur = p_pr_cur.find("w:outlineLvl", NS) if p_pr_cur is not None else None
                        raw_lvl = _extract_heading_level(sid_cur, styles_map.get(sid_cur, sid_cur), ol_cur)
                        if raw_lvl is None:
                            raw_lvl = _detect_numbered_heading_candidate(t_el, _element_text(t_el)) or 1
                    lvl = max(1, min(6, int(raw_lvl)))

                    raw_title = (
                        item["new_text"]
                        if isinstance(item.get("new_text"), str)
                        else item["title"]
                        if isinstance(item.get("title"), str)
                        else _element_text(t_el)
                    )
                    clean_title = " ".join(str(raw_title or "").split())
                    if not clean_title:
                        raise ValueError(f"Başlık metni boş (body_index={b_idx}).")
                    if strip_existing:
                        clean_title = _strip_leading_heading_number(clean_title)

                    is_numbered = item.get("numbered") is not False and item.get("skip_numbering") is not True
                    if is_numbered:
                        for p_i in range(lvl - 1):
                            if counters[p_i] == 0:
                                counters[p_i] = 1
                        counters[lvl - 1] += 1
                        for r_i in range(lvl, 6):
                            counters[r_i] = 0
                        num_prefix = _format_heading_number(counters, lvl, trailing_dot)
                        final_text = f"{num_prefix}{separator}{clean_title}"
                    else:
                        final_text = clean_title

                    _replace_paragraph_preserving_style(t_el, final_text)

                    if apply_styles:
                        req_style = item.get("style") or f"Heading{lvl}"
                        resolved_style, resolved_lvl = _resolve_or_create_style(req_style)
                        outline_lvl = (resolved_lvl - 1) if resolved_lvl is not None else (lvl - 1)
                        suppress_style_num = bool(clear_num and resolved_style and resolved_style in numbered_style_ids)
                    else:
                        resolved_style = None
                        outline_lvl = lvl - 1
                        suppress_style_num = False

                    _apply_paragraph_formatting(
                        t_el,
                        style=resolved_style,
                        outline_level=outline_lvl,
                        clear_numbering=clear_num,
                        suppress_style_numbering=suppress_style_num,
                        keep_next=item.get("keep_next", default_keep_next),
                        align=item.get("align", raw_op.get("align")),
                        space_before_pt=item.get("space_before_pt", raw_op.get("space_before_pt")),
                        space_after_pt=item.get("space_after_pt", raw_op.get("space_after_pt")),
                        line_spacing=item.get("line_spacing", raw_op.get("line_spacing")),
                        font_name=item.get("font_name", raw_op.get("font_name")),
                        font_size_pt=item.get("font_size_pt", raw_op.get("font_size_pt")),
                        bold=item.get("bold", raw_op.get("bold")),
                        italic=item.get("italic", raw_op.get("italic")),
                        color_hex=item.get("color_hex", raw_op.get("color_hex")),
                    )
                    renumbered_count += 1
                    if len(sample_headings) < 8:
                        sample_headings.append(final_text[:100])

                changed_parts.add("word/document.xml")
                changed += renumbered_count
                applied_ops.append({
                    "action": "renumber_headings",
                    "count": renumbered_count,
                    "sample_headings": sample_headings,
                })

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

            elif action in {"rebuild_toc", "update_toc"}:
                max_level = max(1, min(6, int(raw_op.get("max_level") or 3)))
                toc_title = str(raw_op.get("title") or "İÇİNDEKİLER").strip() or "İÇİNDEKİLER"
                include_toc_field = raw_op.get("include_toc_field") is not False
                explicit_pb = raw_op.get("page_break_after")
                page_break_after = explicit_pb is True
                font_name = str(raw_op.get("font_name") or "").strip() or _detect_dominant_font(body, original)

                explicit_entries = raw_op.get("entries")
                if isinstance(explicit_entries, list) and explicit_entries:
                    toc_entries = explicit_entries
                else:
                    toc_entries = _collect_toc_entries_from_body(body, styles_map, max_level=max_level)
                if not toc_entries and not include_toc_field:
                    raise ValueError("İçindekiler tablosu için belgede başlık stili veya açık başlık listesi ('entries') bulunamadı.")

                built_paras = _build_toc_entry_paragraphs(
                    toc_entries,
                    include_toc_field=include_toc_field,
                    max_level=max_level,
                    font_name=font_name,
                )
                if page_break_after:
                    br_p = etree.Element(_wtag("p"))
                    br_r = etree.SubElement(br_p, _wtag("r"))
                    br_el = etree.SubElement(br_r, _wtag("br"))
                    br_el.set(_wtag("type"), "page")
                    built_paras.append(br_p)

                target_sdt = None
                if raw_op.get("sdt_index") is not None:
                    s_idx = int(raw_op["sdt_index"])
                    if not (0 <= s_idx < len(sdt_refs)):
                        raise ValueError(f"Geçersiz SDT indeksi: {s_idx}")
                    target_sdt = sdt_refs[s_idx]
                elif raw_op.get("body_index") is not None:
                    cand_el = _resolve_body_element(body_refs, raw_op["body_index"])
                    if cand_el.tag == _wtag("sdt"):
                        target_sdt = cand_el
                else:
                    target_sdt = next((s for s in sdt_refs if _is_sdt_toc(s) and s.getparent() is not None), None)

                toc_mode = ""
                if target_sdt is not None:
                    sdt_content = target_sdt.find("w:sdtContent", NS)
                    if sdt_content is None:
                        sdt_content = etree.SubElement(target_sdt, _wtag("sdtContent"))
                    existing_title_p = next(
                        (
                            p
                            for p in list(sdt_content)
                            if etree.QName(p).localname == "p" and _is_toc_title_text(_element_text(p))
                        ),
                        None,
                    )
                    preserved_title_p = deepcopy(existing_title_p) if existing_title_p is not None else None
                    for child_el in list(sdt_content):
                        sdt_content.remove(child_el)
                    if preserved_title_p is not None:
                        sdt_content.append(preserved_title_p)
                    else:
                        sdt_content.append(
                            _build_styled_paragraph(
                                toc_title,
                                keep_next=True,
                                space_before_pt=6,
                                space_after_pt=6,
                                font_name=font_name,
                                font_size_pt=13,
                                bold=True,
                            )
                        )
                    for p_el in built_paras:
                        sdt_content.append(p_el)
                    toc_mode = "sdt"
                else:
                    curr_children = list(body)
                    curr_texts = [_element_text(el).strip() if etree.QName(el).localname == "p" else "" for el in curr_children]
                    static_range = _find_static_toc_range(curr_children, curr_texts, styles_map)
                    if static_range is not None:
                        start_i, end_i = static_range
                        title_el = curr_children[start_i]
                        for old_el in curr_children[start_i + 1 : end_i + 1]:
                            if old_el.getparent() is body:
                                body.remove(old_el)
                        anchor = title_el
                        for p_el in built_paras:
                            anchor.addnext(p_el)
                            anchor = p_el
                        toc_mode = "static_replaced"
                    else:
                        # Yeni İçindekiler bölümü ekle
                        insert_anchor = None
                        if raw_op.get("insert_before_body_index") is not None:
                            insert_anchor = _resolve_body_element(body_refs, raw_op["insert_before_body_index"])
                            anchor_pos = "before"
                        elif raw_op.get("insert_after_body_index") is not None:
                            insert_anchor = _resolve_body_element(body_refs, raw_op["insert_after_body_index"])
                            anchor_pos = "after"
                        else:
                            # İlk başlık veya numbered candidate öncesine yerleştir
                            anchor_pos = "before"
                            for el in list(body):
                                if el.tag == _wtag("p"):
                                    p_pr = el.find("w:pPr", NS)
                                    ps_el = p_pr.find("w:pStyle", NS) if p_pr is not None else None
                                    s_id = str(ps_el.get(_wtag("val")) or "") if ps_el is not None else ""
                                    ol_el = p_pr.find("w:outlineLvl", NS) if p_pr is not None else None
                                    if _extract_heading_level(s_id, styles_map.get(s_id, s_id), ol_el) is not None or _detect_numbered_heading_candidate(el, _element_text(el)):
                                        insert_anchor = el
                                        break
                        title_p = _build_styled_paragraph(
                            toc_title,
                            keep_next=True,
                            space_before_pt=6,
                            space_after_pt=6,
                            font_name=font_name,
                            font_size_pt=13,
                            bold=True,
                        )
                        all_new_nodes = [title_p, *built_paras]
                        if explicit_pb is None and len(toc_entries) >= 4:
                            br_p = etree.Element(_wtag("p"))
                            br_r = etree.SubElement(br_p, _wtag("r"))
                            br_el = etree.SubElement(br_r, _wtag("br"))
                            br_el.set(_wtag("type"), "page")
                            all_new_nodes.append(br_p)
                        if insert_anchor is not None and insert_anchor.getparent() is body:
                            if anchor_pos == "before":
                                for p_el in all_new_nodes:
                                    insert_anchor.addprevious(p_el)
                            else:
                                cur = insert_anchor
                                for p_el in all_new_nodes:
                                    cur.addnext(p_el)
                                    cur = p_el
                        else:
                            # sectPr öncesine veya gövde başına ekle
                            sect = body.find(_wtag("sectPr"))
                            if sect is not None and len(list(body)) <= 1:
                                for p_el in all_new_nodes:
                                    sect.addprevious(p_el)
                            else:
                                insert_at = 0
                                for offset_i, p_el in enumerate(all_new_nodes):
                                    body.insert(insert_at + offset_i, p_el)
                        toc_mode = "inserted"

                # Word açıldığında TOC sayfa numaralarını güncellemeye hazırla
                if include_toc_field and "word/settings.xml" in original.namelist():
                    settings_root = extra_xml_parts.get("word/settings.xml")
                    if settings_root is None:
                        settings_root = etree.fromstring(original.read("word/settings.xml"), _safe_xml_parser())
                        extra_xml_parts["word/settings.xml"] = settings_root
                    uf_el = _ensure_child(settings_root, "updateFields")
                    uf_el.set(_wtag("val"), "true")

                changed_parts.add("word/document.xml")
                changed += len(built_paras)
                applied_ops.append({
                    "action": "rebuild_toc",
                    "mode": toc_mode,
                    "title": toc_title,
                    "font_name": font_name,
                    "entries_count": len(toc_entries),
                    "max_level": max_level,
                    "include_toc_field": include_toc_field,
                    "sample_entries": [
                        str((e.get("text") or e.get("title")) if isinstance(e, dict) else e)[:90]
                        for e in toc_entries[:5]
                    ],
                })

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
            if part in stories
        }
        for part, root_el in extra_xml_parts.items():
            updated[part] = etree.tostring(root_el, encoding="UTF-8", xml_declaration=True)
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
            for part in updated:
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
