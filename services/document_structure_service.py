"""İstanbulzemin AI — Profesyonel Belge Yapısı ve Section-Aware Chunking Servisi (Faz 1).

Faz 1 Gereksinimleri:
- Belge başlığı (TITLE), alt başlık (HEADING), sözleşme maddesi (CLAUSE), paragraf (PARAGRAPH),
  liste maddesi (LIST_ITEM), tablo (TABLE) ve dipnotları (FOOTNOTE) ayırt eder.
- Bölümün nerede başlayıp nerede bittiğini (`char_start`, `char_end`, `page_start`, `page_end`)
  ve üst başlık hiyerarşisini (`parent_section_id`, `section_path`) çıkarır.
- Sabit 1.400 karakterlik kör bölme yerine başlıkları ve tablo sınırlarını koruyan
  `section-aware chunking` uygular.
- Bir başlık veya sözleşme maddesi 5 parçaya bölünse bile bütün parçalar o başlıkla
  (`section_id`, `section_title`, `section_path`) ilişkilendirilir ve metin başına bağlam başlığı eklenir.
- PDF işleme için önce metin katmanını kontrol eder (pahalı OCR'ı gereksiz yere çalıştırmaz),
  yapısal çıkarıcı (sezgisel başlık/tablo ayrımı) ile ham çıkarımı karşılaştırır.
"""

from __future__ import annotations

from itertools import zip_longest
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import openpyxl
from docx import Document as DocxDocument
from pypdf import PdfReader

_ORIG_PDF_READER = PdfReader
try:
    import pymupdf as _pymupdf_mod
except ImportError:
    _pymupdf_mod = None
_pymupdf: Any = _pymupdf_mod

from models.extractor_model import ExtractorModel, IMAGE_OCR_EXTENSIONS
from models.schemas import (
    DocumentSection,
    ExcelSheetSchema,
    ExtractedCell,
    ExtractedChunk,
    ExtractedTable,
    ExtractionResult,
    FileHealthStatus,
    StructuralElementType,
)


# Markdown başlığı: # Başlık, ## Alt Başlık
RE_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
# Sözleşme maddesi: MADDE 1 - TARAFLAR, Madde 12:, MADDE 4.2 -
RE_CLAUSE_HEADING = re.compile(
    r"^(MADDE\s+\d+(?:\.\d+)*\s*[-–:—.]?\s*.*)$",
    re.IGNORECASE,
)
# Numaralı teknik başlık: 1. Proje Bilgileri, 2.1. Arazi Deneyleri, 3.2.1 Geoteknik Öneriler
RE_NUMBERED_HEADING = re.compile(
    r"^(\d+(?:\.\d+){0,3})\.?\s+([A-ZÇĞİÖŞÜ][^\n]{2,90})$"
)
# Tamamı büyük harf kısa başlık
RE_UPPER_HEADING = re.compile(r"^[A-ZÇĞİÖŞÜ0-9\s\-–—/()]{4,80}$")
# Liste öğesi: - madde, * madde, a) madde, 1) madde
RE_LIST_ITEM = re.compile(r"^(?:[-*•]|\d+\)|[a-zA-Z]\))\s+.+$")
# Dipnot: [1] Açıklama, * Dipnot:, Dipnot 1:, Not:
RE_FOOTNOTE = re.compile(
    r"^(?:\[\d+]|\*{1,2}\s*\w+|Dipnot\s*\d*[:.]|Not[:.])\s*.+$",
    re.IGNORECASE,
)
# Tablo başlığı (caption): Tablo 1:, Tablo 2.1 -
RE_TABLE_CAPTION = re.compile(r"^(Tablo\s+\d+(?:\.\d+)*\s*[-–:—.]?\s*.*)$", re.IGNORECASE)
# İçindekiler nokta satırı: 4.2. Kuruluşlar .............. 13
RE_TOC_DOT_LEADER = re.compile(r"\.{4,}|…{2,}|\.\s\.\s\.")
# 4 basamaklı yıl başlangıcı: 2024. YILINDA, 2019. MALİ REHBER
RE_YEAR_PREFIX = re.compile(r"^(?:19|20)\d{2}\.\s+")
_COMMON_SINGLE_HEADINGS = frozenset({
    "GİRİŞ",
    "ÖZET",
    "SONUÇ",
    "AMAÇ",
    "KAPSAM",
    "EKLER",
    "KAYNAKÇA",
    "İÇİNDEKİLER",
    "TANIMLAR",
    "KISALTMALAR",
})
_INVOICE_OR_ADDRESS_UPPER_RE = re.compile(
    r"\b(?:"
    r"MAH|MAHALLES[İI]|MH|SOK|SOKAK|SOKA[ĞG]I|SK|CAD|CADDE|CADDES[İI]|CD|BULVAR|BULVARI|BLV|NO|KAPI|DA[İI]RE|KAT|PK|POSTA|"
    r"BA[ĞG]CILAR|MAHMUTBEY|[İI]STANBUL|ANKARA|[İI]ZM[İI]R|TEL|FAX|FAKS|PBX|GSM|E-?POSTA|WEB|"
    r"LTD|[ŞS]T[İI]|A\.?[ŞS]|SAN|SANAY[İI]|T[İI]C|T[İI]CARET|L[İI]M[İI]TED|ANON[İI]M|[ŞS][İI]RKET[İI]|M[ÜU]H|[İI]N[ŞS]|"
    r"VERG[İI]|DA[İI]RES[İI]|VKN|TCKN|"
    r"MERS[İI]S|S[İI]C[İI]L|SAYIN|ALICI|SATICI|G[ÖO]NDEREN|FATURA|[İI]RSAL[İI]YE|ETTN|SENARYO|"
    r"MAL\s+H[İI]ZMET|KDV|MATRAH|TEVK[İI]FAT|[İI]SKONTO|[ÖO]DENECEK|GENEL\s+TOPLAM|ARA\s+TOPLAM|"
    r"BANKA|IBAN|[ŞS]UBE"
    r")\b",
    re.IGNORECASE,
)


@dataclass
class PdfBackendComparison:
    """Faz 1: Mevcut basit/OCR çıkarıcı ile sezgisel yapısal PDF çıkarıcı karşılaştırması."""
    file_path: str
    has_native_text_layer: bool
    needs_ocr: bool
    legacy_chunk_count: int
    structural_section_count: int
    structural_table_count: int
    structural_chunk_count: int
    heading_preservation_ratio: float
    legacy_time_ms: float
    structural_time_ms: float


class DocumentStructureService:
    """Faz 1 yapısal belge ayrıştırma ve section-aware parçalama servisi."""

    def __init__(
        self,
        max_chunk_chars: int = 1000,
        chunk_overlap_chars: int = 120,
        pdf_backend: Optional[str] = None,
        docling_adapter=None,
        ocr_device: Optional[str] = None,
        ocr_threads: Optional[int] = None,
    ) -> None:
        import os
        import json
        config_path=Path(__file__).resolve().parents[1]/'extraction-settings.json'
        config=json.loads(config_path.read_text(encoding='utf-8-sig')) if config_path.exists() else {}
        pdf_backend = pdf_backend or os.environ.get("ISTANBULZEMIN_PDF_BACKEND") or config.get('pdf_backend','native')
        if pdf_backend not in {"native", "docling", "auto"}:
            raise ValueError("Bilinmeyen PDF çıkarıcısı")
        self.pdf_backend = pdf_backend
        self.docling_adapter = docling_adapter
        self.ocr_device = (ocr_device or os.environ.get("ISTANBULZEMIN_OCR_DEVICE") or config.get("ocr_device", "auto")).strip().lower()
        self.ocr_threads = ocr_threads
        self.max_chunk_chars = max_chunk_chars
        self.chunk_overlap_chars = chunk_overlap_chars
        self.base_extractor = ExtractorModel(chunk_size=1400, chunk_overlap=200)

    def _fast_file_precheck(self, file_path: Path) -> Optional[ExtractionResult]:
        """Dosya erişilebilirliği ve 0-bayt kontrolünü tam ayrıştırma yapmadan hızlıca gerçekleştirir."""
        path_str = str(file_path)
        try:
            if not file_path.exists():
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.ACCESS_DENIED,
                    status_detail="Dosya bulunamadı veya erişilemiyor.",
                )
            size_bytes = file_path.stat().st_size
        except PermissionError:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.ACCESS_DENIED,
                status_detail="Dosya okuma izni reddedildi.",
            )
        except OSError as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.ACCESS_DENIED,
                status_detail=f"OS hatası: {exc}",
            )
        if size_bytes == 0:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.EMPTY,
                status_detail="Dosya boyutu 0 bayt.",
            )
        return None

    def extract_structured(self, file_path: Path) -> ExtractionResult:
        """Dosyayı yapısal olarak (bölümler, maddeler, tablolar, dipnotlar, hücre şemaları) ayrıştırır."""
        t0 = time.perf_counter()
        ext = file_path.suffix.lower()

        if ext in {".docx", ".xlsx", ".pdf"} or ext in IMAGE_OCR_EXTENSIONS:
            early = self._fast_file_precheck(file_path)
            if early is not None:
                early.extraction_strategy = "structural_section_aware"
                early.extraction_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return early

            base_stub = ExtractionResult(
                file_path=str(file_path),
                health_status=FileHealthStatus.HEALTHY,
                status_detail="",
            )
            if ext == ".docx":
                res = self._parse_docx_structured(file_path, base_stub)
            elif ext == ".xlsx":
                res = self._parse_xlsx_structured(file_path, base_stub)
            elif ext == ".pdf":
                res = self._parse_pdf_structured_single_pass(file_path)
            else:
                res = self._parse_image_structured(file_path, base_stub)
        else:
            base_res = self.base_extractor.extract(file_path)
            if base_res.health_status not in (
                FileHealthStatus.HEALTHY,
                FileHealthStatus.PARTIAL_NEEDS_OCR,
            ):
                base_res.extraction_strategy = "structural_section_aware"
                base_res.extraction_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return base_res
            res = self._parse_text_or_markdown_structured(base_res, page_number=0)

        if (
            res.health_status in (FileHealthStatus.HEALTHY, FileHealthStatus.PARTIAL_NEEDS_OCR)
            and not res.extraction_strategy.startswith("docling")
        ):
            res.extraction_strategy = "structural_section_aware"
        elif not res.extraction_strategy:
            res.extraction_strategy = "structural_section_aware"
        res.extraction_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return res

    def classify_line(self, line: str) -> tuple[StructuralElementType, int, str]:
        """Tek bir metin satırının yapısal türünü, hiyerarşi seviyesini (level) ve temiz başlığını belirler."""
        stripped = line.strip()
        if not stripped:
            return StructuralElementType.PARAGRAPH, 0, ""

        md_match = RE_MD_HEADING.match(stripped)
        if md_match:
            hashes, title_txt = md_match.groups()
            lvl = len(hashes)
            el_type = StructuralElementType.TITLE if lvl == 1 else StructuralElementType.HEADING
            return el_type, lvl, title_txt.strip()

        clause_match = RE_CLAUSE_HEADING.match(stripped)
        if clause_match:
            # Eğer "MADDE 1 - TARAFLAR: İşbu sözleşme..." şeklinde aynı satırda gövde varsa başlığı ayır
            if ":" in stripped:
                head_part, _ = stripped.split(":", 1)
                if len(head_part.strip()) <= 80:
                    return StructuralElementType.CLAUSE, 2, head_part.strip()
            return StructuralElementType.CLAUSE, 2, stripped

        if RE_TOC_DOT_LEADER.search(stripped):
            return StructuralElementType.LIST_ITEM, 0, stripped

        num_match = RE_NUMBERED_HEADING.match(stripped)
        if num_match and not stripped.endswith(".") and not RE_YEAR_PREFIX.match(stripped):
            num_str, rest = num_match.groups()
            depth = num_str.count(".") + 1
            lvl = min(4, depth + 1)
            return StructuralElementType.HEADING, lvl, f"{num_str}. {rest.strip()}"

        if RE_FOOTNOTE.match(stripped):
            return StructuralElementType.FOOTNOTE, 0, stripped

        if RE_LIST_ITEM.match(stripped):
            return StructuralElementType.LIST_ITEM, 0, stripped

        upper_words = stripped.split()
        if (
            RE_UPPER_HEADING.match(stripped)
            and any(c.isalpha() for c in stripped)
            and 1 <= len(upper_words) <= 10
            and not RE_YEAR_PREFIX.match(stripped)
            and not _INVOICE_OR_ADDRESS_UPPER_RE.search(stripped)
            and not re.search(r"\b\d{3,}\b", stripped)
            and (len(upper_words) >= 2 or stripped in _COMMON_SINGLE_HEADINGS)
        ):
            return StructuralElementType.HEADING, 2, stripped

        return StructuralElementType.PARAGRAPH, 0, stripped

    def _parse_text_or_markdown_structured(
        self, base_res: ExtractionResult, page_number: int = 1,
        page_blocks: Optional[list[tuple[int, str]]] = None,
        coalesce_micro_sections: bool = False,
    ) -> ExtractionResult:
        """Build canonical extracted text and exact offsets with page provenance.

        Page 0 denotes unknown/non-paginated content; chunks expose it as None.
        Offsets refer to this canonical full_text, never PDF bytes or Word pages.
        """
        sections, tables, footnotes = [], [], []
        elements = []
        stack = {}
        current = None
        caption = None

        def open_section(title: str, level: int, kind: StructuralElementType, page: int) -> DocumentSection:
            nonlocal current
            parent = next((stack[n] for n in range(level - 1, 0, -1) if n in stack), None)
            for n in list(stack):
                if n >= level:
                    del stack[n]
            current = DocumentSection(
                section_id=f"SEC-{len(sections)+1:03d}", title=title, level=level,
                parent_section_id=parent.section_id if parent else None,
                section_path=f"{parent.section_path} > {title}" if parent else title,
                element_type=kind, page_start=page, page_end=page,
                char_start=0, char_end=0, content="")
            sections.append(current)
            stack[level] = current
            return current

        def append_body(text: str, page: int, kind: str = "paragraph") -> None:
            sec = current if current is not None else open_section("Belge Girişi", 1, StructuralElementType.TITLE, page)
            start = len(sec.content)
            sec.content += text + "\n"
            sec.page_spans.append({"start": start, "end": len(sec.content), "page": page})
            sec.page_end = page
            elements.append({"type": kind, "section_id": sec.section_id, "page_number": page or None,
                             "char_start": start, "char_end": start + len(text), "text": text})

        for page, content in page_blocks or [(page_number, base_res.full_text)]:
            lines = content.splitlines()
            i = 0
            while i < len(lines):
                line = lines[i].strip()
                i += 1
                if not line:
                    continue
                if RE_TABLE_CAPTION.match(line):
                    caption = line
                    append_body(line, page, "table_caption")
                    continue
                if line.count('|') >= 2:
                    block = [line]
                    while i < len(lines) and lines[i].count('|') >= 2:
                        block.append(lines[i].strip()); i += 1
                    rows = []
                    for row in block:
                        values = [v.strip() for v in row.strip('|').split('|')]
                        if not all(v and set(v) <= {'-', ':'} for v in values):
                            rows.append(values)
                    if rows:
                        sec_tbl = current if current is not None else open_section("Tablo", 1, StructuralElementType.TABLE, page)
                        table_text = "\n".join(" | ".join(row) for row in rows)
                        start = len(sec_tbl.content)
                        append_body(table_text, page, "table")
                        tables.append(ExtractedTable(
                            table_id=f"TBL-{len(tables)+1:03d}", caption=caption,
                            headers=rows[0], rows=rows[1:], page_number=page,
                            section_id=sec_tbl.section_id, markdown_text=table_text,
                            char_start=start, char_end=start + len(table_text)))
                        caption = None
                    continue
                kind, level, title = self.classify_line(line)
                if kind in (StructuralElementType.TITLE, StructuralElementType.HEADING, StructuralElementType.CLAUSE):
                    open_section(title, level, kind, page)
                    if kind == StructuralElementType.CLAUSE and ':' in line:
                        append_body(line.split(':', 1)[1].strip(), page)
                else:
                    if kind == StructuralElementType.FOOTNOTE:
                        footnotes.append(line)
                    append_body(line, page, kind.value)
        if coalesce_micro_sections and len(sections) > 1:
            table_sec_ids = {t.section_id for t in tables}
            merged_sections: list[DocumentSection] = []
            id_remap: dict[str, str] = {}
            for sec in sections:
                sec_body = sec.content.strip()
                is_micro = (
                    sec.section_id not in table_sec_ids
                    and sec.element_type != StructuralElementType.CLAUSE
                    and len(sec_body) < 160
                    and len(sec.title) < 120
                )
                prev = merged_sections[-1] if merged_sections else None
                can_merge = (
                    prev is not None
                    and is_micro
                    and prev.section_id not in table_sec_ids
                    and (
                        not prev.content.strip()
                        or len(prev.content.strip()) < 160
                        or not sec_body
                    )
                    and (len(prev.content) + len(sec.title) + len(sec.content) + 4) <= 2200
                )
                if can_merge and prev is not None:
                    if prev.content and not prev.content.endswith("\n"):
                        prev.content += "\n"
                    title_offset = len(prev.content)
                    prev.content += sec.title + "\n"
                    prev.page_spans.append({
                        "start": title_offset,
                        "end": len(prev.content),
                        "page": sec.page_start,
                    })
                    elements.append({
                        "type": sec.element_type.value,
                        "section_id": prev.section_id,
                        "page_number": sec.page_start or None,
                        "char_start": title_offset,
                        "char_end": title_offset + len(sec.title),
                        "text": sec.title,
                    })
                    if sec.content:
                        body_offset = len(prev.content)
                        prev.content += sec.content
                        for sp in sec.page_spans:
                            prev.page_spans.append({
                                "start": body_offset + int(sp["start"]),
                                "end": body_offset + int(sp["end"]),
                                "page": sp["page"],
                            })
                        for el in elements:
                            if el["section_id"] == sec.section_id:
                                el["section_id"] = prev.section_id
                                el["char_start"] += body_offset
                                el["char_end"] += body_offset
                    if sec.page_end:
                        prev.page_end = max(prev.page_end, sec.page_end) if prev.page_end else sec.page_end
                    id_remap[sec.section_id] = prev.section_id
                else:
                    parent_id = sec.parent_section_id
                    while parent_id in id_remap:
                        parent_id = id_remap[parent_id]
                    sec.parent_section_id = parent_id
                    merged_sections.append(sec)
            sections = merged_sections

        tables_by_sec: dict[str, list[ExtractedTable]] = {}
        for table in tables:
            tables_by_sec.setdefault(table.section_id, []).append(table)
        elements_by_sec: dict[str, list[dict[str, Any]]] = {}
        for element in elements:
            elements_by_sec.setdefault(element["section_id"], []).append(element)

        canonical_parts: list[str] = []
        cursor = 0
        for section in sections:
            title_start = cursor
            canonical_parts.append(section.title + "\n")
            cursor += len(section.title) + 1
            section.char_start = cursor
            section.content = section.content.rstrip('\n')
            canonical_parts.append(section.content)
            cursor += len(section.content)
            section.char_end = cursor
            for table in tables_by_sec.get(section.section_id, ()):
                table.char_start += section.char_start
                table.char_end += section.char_start
            for element in elements_by_sec.get(section.section_id, ()):
                element["char_start"] += section.char_start
                element["char_end"] += section.char_start
            elements.append({"type":section.element_type.value,"section_id":section.section_id,
                "page_number":section.page_start or None,"char_start":title_start,
                "char_end":title_start+len(section.title),"text":section.title})
            canonical_parts.append("\n\n")
            cursor += 2
        canonical = "".join(canonical_parts)
        return ExtractionResult(
            file_path=base_res.file_path, health_status=base_res.health_status,
            status_detail=base_res.status_detail + " (Yapısal bölümleme tamamlandı)",
            full_text=canonical, page_or_sheet_count=base_res.page_or_sheet_count,
            chunks=self.build_section_aware_chunks(sections, tables), cells=base_res.cells,
            sections=sections, tables=tables, footnotes=footnotes,
            structural_elements=sorted(elements,key=lambda item:item["char_start"]),
            extraction_strategy="structural_section_aware")

    def _parse_docx_structured(self, file_path: Path, base_res: ExtractionResult) -> ExtractionResult:
        """Word (.docx) belgelerinde paragraf stillerini, sözleşme maddelerini ve tabloları ayrıştırır."""
        import zipfile
        from docx.text.paragraph import Paragraph
        from docx.oxml.ns import qn
        from xml.etree import ElementTree as ET

        path_str = str(file_path)
        try:
            with file_path.open("rb") as f:
                magic = f.read(8)
            if magic.startswith(b"\xd0\xcf\x11\xe0"):
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.ENCRYPTED,
                    status_detail="OLE2 konteyneri tespit edildi (Şifreli DOCX veya eski DOC formatı).",
                )

            doc = DocxDocument(path_str)
            lines: list[str] = []
            table_number = 0
            footnote_map = {}
            spans = []
            with zipfile.ZipFile(file_path) as package:
                if 'word/footnotes.xml' in package.namelist():
                    for note in ET.fromstring(package.read('word/footnotes.xml')):
                        note_id = note.get(qn('w:id'))
                        if note_id and int(note_id) > 0:
                            footnote_map[note_id] = ' '.join(t.text or '' for t in note.iter(qn('w:t')))
            for block in doc.iter_inner_content():
                if isinstance(block, Paragraph):
                    txt = (block.text or '').strip()
                    if not txt:
                        continue
                    style = (block.style.name if block.style else '').lower()
                    match = re.search(r'heading ([1-6])', style)
                    if match:
                        lines.append('#' * int(match.group(1)) + ' ' + txt)
                    elif 'title' in style:
                        lines.append('# ' + txt)
                    else:
                        lines.append(txt)
                    for ref in block._p.xpath(".//w:footnoteReference"):
                        note_id=ref.get(qn("w:id"))
                        if note_id in footnote_map:
                            lines.append(f"[{note_id}] {footnote_map[note_id]}")
                else:
                    table_number += 1
                    lines.append(f'Tablo {table_number}: Word Tablosu')
                    merged = {}
                    for ri,row in enumerate(block.rows):
                        for ci,c in enumerate(row.cells):
                            merged.setdefault(c._tc, {"row_start":ri,"row_end":ri+1,"col_start":ci,"col_end":ci+1})
                            merged[c._tc]["row_end"] = ri+1
                            merged[c._tc]["col_end"] = max(merged[c._tc]["col_end"],ci+1)
                        vals = [c.text.strip().replace('\n', ' ') for c in row.cells]
                        if any(vals):
                            lines.append('| ' + ' | '.join(vals) + ' |')
                    spans.append([v for v in merged.values() if v["row_end"]-v["row_start"]>1 or v["col_end"]-v["col_start"]>1])

            structured_text = "\n".join(lines)
            if not structured_text.strip():
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="DOCX belgesi metin veya tablo verisi içermiyor.",
                )
            base_res.status_detail = "DOCX başarıyla çıkarıldı."
            base_res.page_or_sheet_count = base_res.page_or_sheet_count or 1
            base_res.full_text = structured_text
            result = self._parse_text_or_markdown_structured(base_res, page_number=0, page_blocks=[(0, structured_text)])
            for table, merges in zip(result.tables, spans):
                table.cell_spans = merges
            return result
        except zipfile.BadZipFile:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail="Bozuk DOCX (geçersiz ZIP arşivi).",
            )
        except Exception as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail=f"DOCX okuma hatası: {exc}",
            )

    def _parse_pdf_structured_single_pass(self, file_path: Path) -> ExtractionResult:
        """PDF dosyasını tek seferde doğrular, metin katmanını okur ve yapısal ayrıma iletir."""
        from pypdf.errors import FileNotDecryptedError, PdfReadError

        path_str = str(file_path)
        try:
            with file_path.open("rb") as stream:
                header = stream.read(1024)
                if b"%PDF-" not in header:
                    return ExtractionResult(
                        file_path=path_str,
                        health_status=FileHealthStatus.CORRUPTED,
                        status_detail="Geçersiz PDF başlığı (%PDF- bulunamadı).",
                    )
                use_fitz = _pymupdf is not None and PdfReader is _ORIG_PDF_READER
                if use_fitz:
                    doc = _pymupdf.open(path_str)
                    try:
                        if doc.needs_pass:
                            if doc.authenticate("") == 0:
                                return ExtractionResult(
                                    file_path=path_str,
                                    health_status=FileHealthStatus.ENCRYPTED,
                                    status_detail="PDF parola korumalı / şifreli.",
                                )
                        num_pages = doc.page_count
                        if num_pages == 0:
                            return ExtractionResult(
                                file_path=path_str,
                                health_status=FileHealthStatus.EMPTY,
                                status_detail="PDF içerisinde sayfa bulunmuyor.",
                            )
                        native_pages: list[tuple[int, str]] = []
                        empty_pages = 0
                        has_any_text = False
                        for number in range(1, num_pages + 1):
                            page = doc.load_page(number - 1)
                            txt = (page.get_text("text") or "").strip()
                            native_pages.append((number, txt))
                            if len(txt) < 15:
                                empty_pages += 1
                            else:
                                has_any_text = True
                    finally:
                        doc.close()
                else:
                    stream.seek(0)
                    reader = PdfReader(stream, strict=False)
                    if reader.is_encrypted:
                        try:
                            if reader.decrypt("") == 0:
                                return ExtractionResult(
                                    file_path=path_str,
                                    health_status=FileHealthStatus.ENCRYPTED,
                                    status_detail="PDF parola korumalı / şifreli.",
                                )
                        except Exception:
                            return ExtractionResult(
                                file_path=path_str,
                                health_status=FileHealthStatus.ENCRYPTED,
                                status_detail="PDF parola korumalı / şifreli.",
                            )

                    num_pages = len(reader.pages)
                    if num_pages == 0:
                        return ExtractionResult(
                            file_path=path_str,
                            health_status=FileHealthStatus.EMPTY,
                            status_detail="PDF içerisinde sayfa bulunmuyor.",
                        )

                    native_pages = []
                    empty_pages = 0
                    has_any_text = False
                    for number, page in enumerate(reader.pages, 1):
                        txt = (page.extract_text() or "").strip()
                        native_pages.append((number, txt))
                        if len(txt) < 15:
                            empty_pages += 1
                        else:
                            has_any_text = True

            if not has_any_text:
                status = FileHealthStatus.PARTIAL_NEEDS_OCR
                detail = f"Taranmış veya metin katmanı olmayan PDF ({num_pages} sayfa). OCR gerekli."
            elif empty_pages > 0:
                status = FileHealthStatus.PARTIAL_NEEDS_OCR
                detail = f"Kısmi metin çıkarımı: {num_pages} sayfanın {empty_pages} tanesinde metin katmanı yok."
            else:
                status = FileHealthStatus.HEALTHY
                detail = "PDF metin katmanı başarıyla çıkarıldı."

            base_res = ExtractionResult(
                file_path=path_str,
                health_status=status,
                status_detail=detail,
                page_or_sheet_count=num_pages,
            )
            return self._parse_pdf_structured(file_path, base_res, native_pages=native_pages)
        except FileNotDecryptedError:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.ENCRYPTED,
                status_detail="PDF şifresi çözülemedi.",
            )
        except PdfReadError as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail=f"Bozuk PDF yapısı: {exc}",
            )
        except Exception as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail=f"PDF okuma hatası: {exc}",
            )

    def _call_docling_convert(self, adapter: Any, file_path: Path, **kwargs: Any) -> dict[str, Any]:
        import inspect
        fn = getattr(adapter, "convert")
        try:
            params = inspect.signature(fn).parameters
            if "device" in params and getattr(self, "ocr_device", None):
                kwargs["device"] = self.ocr_device
            if "num_threads" in params and getattr(self, "ocr_threads", None):
                kwargs["num_threads"] = self.ocr_threads
        except (TypeError, ValueError):
            pass
        return fn(file_path, **kwargs)

    def _parse_image_structured(self, file_path: Path, base_res: ExtractionResult) -> ExtractionResult:
        """Görsel dosyaları (.png, .jpg, .tiff, .bmp, .webp) yerel OCR ile ayrıştırır."""
        from services.docling_adapter import DoclingAdapter
        adapter = self.docling_adapter or DoclingAdapter(
            device=getattr(self, "ocr_device", "auto"),
            num_threads=getattr(self, "ocr_threads", None),
        )
        path_str = str(file_path)
        try:
            if hasattr(adapter, "convert_image"):
                import inspect
                fn = getattr(adapter, "convert_image")
                kw: dict[str, Any] = {}
                try:
                    sig = inspect.signature(fn)
                    if "device" in sig.parameters:
                        kw["device"] = getattr(self, "ocr_device", "auto")
                    if "num_threads" in sig.parameters and getattr(self, "ocr_threads", None):
                        kw["num_threads"] = self.ocr_threads
                except (TypeError, ValueError):
                    pass
                result = fn(file_path, **kw)
            else:
                result = self._call_docling_convert(adapter, file_path, needs_ocr=True, page_numbers=[1])

            page_blocks = [(int(p), str(t or "")) for p, t in (result.get("pages") or [])]
            has_text = any(t.strip() for _, t in page_blocks)
            device_used = str(result.get("device_used") or getattr(self, "ocr_device", "cpu")).upper()

            if has_text:
                ocr_base = ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.PARTIAL_NEEDS_OCR,
                    status_detail=f"Görsel OCR metni çıkarıldı ({device_used}).",
                    page_or_sheet_count=1,
                )
                parsed = self._parse_text_or_markdown_structured(
                    ocr_base,
                    page_blocks=page_blocks,
                    coalesce_micro_sections=True,
                )
                parsed.extraction_strategy = "docling_image_ocr"
                doc_prov = result.get("document")
                parsed.layout_provenance = dict(doc_prov) if isinstance(doc_prov, dict) else {}
                parsed.quality_warnings.extend(result.get("errors", []))
                parsed.quality_warnings.append("Görselden OCR metni otomatik çıkarıldı; görsel kaynakla doğrulama önerilir.")
                return parsed

            doc_prov = result.get("document")
            empty_ocr = ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.PARTIAL_NEEDS_OCR,
                status_detail=f"Görsel tarandı ({device_used}), ancak okunabilir metin tespit edilmedi.",
                page_or_sheet_count=1,
                extraction_strategy="docling_image_ocr",
                layout_provenance=dict(doc_prov) if isinstance(doc_prov, dict) else {},
            )
            empty_ocr.quality_warnings.extend(result.get("errors", []))
            empty_ocr.quality_warnings.append("Görselde OCR ile okunabilir metin tespit edilmedi.")
            return empty_ocr
        except Exception as exc:
            err_res = ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.PARTIAL_NEEDS_OCR,
                status_detail=f"Görsel OCR çalıştırılamadı: {exc}",
                page_or_sheet_count=1,
                extraction_strategy="docling_image_ocr_failed",
            )
            err_res.quality_warnings.append(str(exc))
            return err_res

    def _parse_pdf_structured(
        self,
        file_path: Path,
        base_res: ExtractionResult,
        native_pages: Optional[list[tuple[int, str]]] = None,
    ) -> ExtractionResult:
        """PDF belgesinde önce metin katmanını kontrol eder; varsa sayfa ve başlık yapısını koruyarak böler."""
        if native_pages is None:
            native_pages = self._native_pdf_pages(file_path)
        missing_pages=[page for page,text in native_pages if not text.strip()]
        if self.pdf_backend == "docling" or (self.pdf_backend == "auto" and missing_pages):
            from services.docling_adapter import DoclingAdapter
            adapter = self.docling_adapter or DoclingAdapter(
                device=getattr(self, "ocr_device", "auto"),
                num_threads=getattr(self, "ocr_threads", None),
            )
            try:
                if self.pdf_backend == 'auto':
                    result=self._call_docling_convert(adapter, file_path, needs_ocr=True, page_numbers=missing_pages)
                    recovered={int(page):text for page,text in result['pages']}
                    result['pages']=[(page,text if text.strip() else recovered.get(page,'')) for page,text in native_pages]
                else:
                    result=self._call_docling_convert(adapter, file_path, needs_ocr=bool(missing_pages))
                parsed = self._parse_text_or_markdown_structured(
                    base_res,
                    page_blocks=[(int(p), text) for p, text in result['pages']],
                    coalesce_micro_sections=True,
                )
                parsed.extraction_strategy = "docling_local"
                parsed.layout_provenance = result['document']
                parsed.quality_warnings.extend(result.get('errors', []))
                if result.get('ocr_enabled'):
                    parsed.quality_warnings.append('OCR metni otomatik çıkarıldı; görsel kaynakla doğrulama gerekiyor.')
                # OCR is kept partial until visual validation, even on successful conversion.
                if result['status'] != 'success' or not parsed.full_text.strip():
                    parsed.health_status = FileHealthStatus.PARTIAL_NEEDS_OCR
                if not parsed.full_text.strip():
                    parsed.quality_warnings.append('OCR kullanılabilir metin üretmedi; yön ve görüntü kalitesi kontrol edilmeli.')
                return parsed
            except Exception as exc:
                base_res.quality_warnings.append(str(exc))
                base_res.status_detail += ' Docling pilotu başarısız; yerel metin katmanı kullanıldı.'
                fallback = self._parse_text_or_markdown_structured(
                    base_res,
                    page_blocks=native_pages,
                    coalesce_micro_sections=True,
                )
                fallback.quality_warnings = base_res.quality_warnings
                fallback.extraction_strategy = 'docling_failed_native_fallback'
                return fallback

        if base_res.health_status == FileHealthStatus.PARTIAL_NEEDS_OCR and not any(t.strip() for _, t in native_pages):
            return base_res

        return self._parse_text_or_markdown_structured(
            base_res,
            page_blocks=native_pages,
            coalesce_micro_sections=True,
        )

    def _native_pdf_pages(self, file_path):
        if _pymupdf is not None and globals().get("PdfReader") is _ORIG_PDF_READER:
            doc = _pymupdf.open(str(file_path))
            try:
                if doc.needs_pass:
                    doc.authenticate("")
                return [
                    (number, (doc.load_page(number - 1).get_text("text") or "").strip())
                    for number in range(1, doc.page_count + 1)
                ]
            finally:
                doc.close()
        blocks = []
        with file_path.open("rb") as stream:
            reader = PdfReader(stream, strict=False)
            if reader.is_encrypted:
                reader.decrypt("")
            for number, page in enumerate(reader.pages, 1):
                blocks.append((number, (page.extract_text() or '').strip()))
        return blocks

    def _parse_xlsx_structured(self, file_path: Path, base_res: ExtractionResult) -> ExtractionResult:
        """Excel çalışma sayfalarını, sütun başlıklarını (`column_headers`) ve hücre adreslerini yapısal çıkarır."""
        import zipfile
        path_str = str(file_path)
        try:
            with file_path.open("rb") as f:
                magic = f.read(8)
            if magic.startswith(b"\xd0\xcf\x11\xe0"):
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.ENCRYPTED,
                    status_detail="Şifreli Excel dosyası (OLE2 Compound Document).",
                )
        except OSError as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.ACCESS_DENIED,
                status_detail=f"OS hatası: {exc}",
            )

        wb = None
        cached_wb = None
        full_wb = None
        full_cached_wb = None
        try:
            # Keep formulas distinguishable. Uncalculated formulas must not become zero.
            wb = openpyxl.load_workbook(filename=path_str, data_only=False, read_only=True)
            cached_wb = openpyxl.load_workbook(filename=path_str, data_only=True, read_only=True)
            if not wb.sheetnames:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="Excel dosyasında çalışma sayfası yok.",
                )

            from services.xlsx_metadata import merged_ranges
            sheet_merges = merged_ranges(file_path)
            warnings = []
            excel_schemas: list[ExcelSheetSchema] = []
            enriched_cells: list[ExtractedCell] = []
            sections: list[DocumentSection] = []
            tables: list[ExtractedTable] = []
            chunks: list[ExtractedChunk] = []

            chunk_idx = 0
            char_cursor = 0

            def _reset_sheet_dimensions(sheet_obj: Any) -> None:
                reset_fn = getattr(sheet_obj, "reset_dimensions", None)
                if not callable(reset_fn):
                    return
                try:
                    reset_fn(force=True)
                except TypeError:
                    reset_fn()

            def _read_sheet(ws_obj: Any, cached_ws_obj: Any, s_name: str) -> tuple[
                dict[str, str], list[str], list[list[str]], int, int, list[ExtractedCell], list[str]
            ]:
                col_headers_l: dict[str, str] = {}
                table_headers_l: list[str] = []
                table_rows_l: list[list[str]] = []
                max_r_l = 0
                max_c_l = 0
                cells_l: list[ExtractedCell] = []
                warns_l: list[str] = []

                for r_idx, (row, cached_row) in enumerate(
                    zip_longest(ws_obj.iter_rows(values_only=False), cached_ws_obj.iter_rows(values_only=True), fillvalue=()),
                    start=1,
                ):
                    if not row:
                        continue
                    max_r_l = max(max_r_l, r_idx)
                    row_vals: list[str] = []
                    for c_idx, cell in enumerate(row, start=1):
                        max_c_l = max(max_c_l, c_idx)
                        val = cell.value
                        coord = getattr(cell, "coordinate", None) or f"R{r_idx}C{c_idx}"
                        col_letter = "".join(ch for ch in coord if ch.isalpha()) or f"C{c_idx}"

                        if val is not None and str(val).strip() != "":
                            val_str = str(val).strip()
                            if r_idx == 1:
                                col_headers_l[col_letter] = val_str
                                table_headers_l.append(val_str)
                            formula = val_str if cell.data_type == "f" else None
                            cached = cached_row[c_idx - 1] if (formula and c_idx - 1 < len(cached_row)) else None
                            if formula and cached is None:
                                warns_l.append(f"{s_name}!{coord}: formülün kaydedilmiş sonucu yok; hesaplanmadı")
                            header_name = col_headers_l.get(col_letter, col_letter)
                            cells_l.append(
                                ExtractedCell(
                                    sheet_name=s_name,
                                    cell_address=coord,
                                    row_index=r_idx,
                                    col_index=c_idx,
                                    raw_value=val_str,
                                    data_type=type(val).__name__,
                                    column_header=header_name,
                                    formula=formula,
                                    cached_value=str(cached) if cached is not None else None,
                                )
                            )
                            if r_idx > 1:
                                row_vals.append(f"{header_name} ({coord}): {val_str}")
                    if r_idx > 1 and row_vals:
                        table_rows_l.append(row_vals)
                return col_headers_l, table_headers_l, table_rows_l, max_r_l, max_c_l, cells_l, warns_l

            for sheet_idx, sheet_name in enumerate(wb.sheetnames, start=1):
                ws = wb[sheet_name]
                cached_ws = cached_wb[sheet_name]
                col_headers, table_headers, table_rows, max_r, max_c, sheet_cells, sheet_warns = _read_sheet(
                    ws, cached_ws, sheet_name
                )
                if max_r <= 1:
                    # Dar <dimension> etiketi read_only iterasyonu erken kesebileceği için boyut sıfırlayıp gerekirse tam okumaya düş
                    _reset_sheet_dimensions(ws)
                    _reset_sheet_dimensions(cached_ws)
                    r_res = _read_sheet(ws, cached_ws, sheet_name)
                    if r_res[3] > max_r or len(r_res[5]) > len(sheet_cells):
                        col_headers, table_headers, table_rows, max_r, max_c, sheet_cells, sheet_warns = r_res
                if max_r <= 1:
                    if full_wb is None:
                        full_wb = openpyxl.load_workbook(filename=path_str, data_only=False, read_only=False)
                        full_cached_wb = openpyxl.load_workbook(filename=path_str, data_only=True, read_only=False)
                    if sheet_name in full_wb.sheetnames and sheet_name in full_cached_wb.sheetnames:
                        f_res = _read_sheet(full_wb[sheet_name], full_cached_wb[sheet_name], sheet_name)
                        if f_res[3] > max_r or len(f_res[5]) > len(sheet_cells):
                            col_headers, table_headers, table_rows, max_r, max_c, sheet_cells, sheet_warns = f_res
                enriched_cells.extend(sheet_cells)
                warnings.extend(sheet_warns)

                excel_schemas.append(
                    ExcelSheetSchema(
                        sheet_name=sheet_name,
                        row_count=max_r,
                        col_count=max_c,
                        column_headers=col_headers,
                        merged_ranges=sheet_merges.get(sheet_name, []),
                    )
                )

                sec_id = f"SEC-XLS-{sheet_idx:02d}"
                sec_title = f"Çalışma Sayfası: {sheet_name}"
                sheet_md_lines = [f"[{sec_title}] Sütunlar: {', '.join(table_headers)}"]
                for r_list in table_rows:
                    sheet_md_lines.append(" | ".join(r_list))
                sheet_content = "\n".join(sheet_md_lines)

                sec = DocumentSection(
                    section_id=sec_id,
                    title=sec_title,
                    level=1,
                    parent_section_id=None,
                    section_path=sec_title,
                    element_type=StructuralElementType.TABLE,
                    page_start=0,
                    page_end=0,
                    char_start=char_cursor,
                    char_end=char_cursor + len(sheet_content),
                    content=sheet_content,
                )
                sections.append(sec)
                tables.append(
                    ExtractedTable(
                        table_id=f"TBL-XLS-{sheet_idx:02d}",
                        caption=sec_title,
                        headers=table_headers,
                        rows=table_rows,
                        page_number=0,
                        section_id=sec_id,
                        markdown_text=sheet_content,
                        char_start=char_cursor, char_end=char_cursor+len(sheet_content),
                    )
                )

                sec_chunks = self._table_chunks(sec, tables[-1], chunk_idx)
                chunks.extend(sec_chunks)
                chunk_idx += len(sec_chunks)
                char_cursor += len(sheet_content) + 2

            if not enriched_cells:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="Excel çalışma sayfalarında dolu hücre bulunamadı.",
                    page_or_sheet_count=len(excel_schemas),
                )

            return ExtractionResult(
                file_path=path_str,
                health_status=base_res.health_status,
                status_detail=f"Excel yapısal çıkarıldı ({len(excel_schemas)} sayfa, {len(enriched_cells)} hücre).",
                full_text="\n\n".join(s.content for s in sections),
                page_or_sheet_count=len(excel_schemas),
                chunks=chunks,
                cells=enriched_cells,
                sections=sections,
                tables=tables,
                excel_schemas=excel_schemas,
                quality_warnings=warnings,
                extraction_strategy="structural_section_aware",
            )
        except zipfile.BadZipFile:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail="Bozuk XLSX (geçersiz ZIP yapısı).",
            )
        except Exception as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail=f"Excel okuma hatası: {exc}",
            )
        finally:
            for wb_ref in (wb, cached_wb, full_wb, full_cached_wb):
                if wb_ref is not None:
                    try:
                        wb_ref.close()
                    except Exception:
                        pass

    def build_section_aware_chunks(self, sections, tables):
        from dataclasses import replace
        tables_by_sec: dict[str, list[ExtractedTable]] = {}
        for table in tables:
            tables_by_sec.setdefault(table.section_id, []).append(table)
        chunks = []
        for section in sections:
            cursor = section.char_start
            for table in sorted(tables_by_sec.get(section.section_id, ()), key=lambda t: t.char_start):
                if table.char_start > cursor:
                    start, end = cursor-section.char_start, table.char_start-section.char_start
                    part = replace(section, content=section.content[start:end], char_start=cursor,
                                   char_end=table.char_start,
                                   page_spans=[dict(p, start=p['start']-start, end=p['end']-start) for p in section.page_spans])
                    chunks.extend(self._split_section_into_chunks(part, len(chunks)))
                chunks.extend(self._table_chunks(section, table, len(chunks)))
                cursor = table.char_end
            if cursor < section.char_end:
                offset = cursor-section.char_start
                part = replace(section, content=section.content[offset:], char_start=cursor,
                               page_spans=[dict(p, start=p['start']-offset, end=p['end']-offset) for p in section.page_spans])
                chunks.extend(self._split_section_into_chunks(part, len(chunks)))
        return chunks

    def _table_chunks(self, section, table, start_index):
        """Keep rows intact, repeat column context, and retain exact source ranges.

        A single oversized row is intentionally not cut; it may exceed the budget.
        """
        prefix = f"[Bölüm: {section.section_path}]\n[{table.caption or 'Tablo'}]\n[Tablo Sütunları: {' | '.join(table.headers)}]\n"
        budget = max(200, self.max_chunk_chars-len(prefix))
        result, group, start, cursor = [], '', table.char_start, table.char_start
        def emit():
            text = group.rstrip('\n')
            result.append(ExtractedChunk(chunk_index=start_index+len(result),
                text=prefix+text, char_start=start, char_end=start+len(text),
                page_number=table.page_number or None, section_title=section.title,
                section_id=section.section_id, section_path=section.section_path,
                element_type='table', is_table=True))
        for row in table.markdown_text.splitlines(keepends=True):
            if group and len(group)+len(row) > budget:
                emit(); group = ''; start = cursor
            group += row
            cursor += len(row)
        if group:
            emit()
        return result

    def _split_section_into_chunks(
        self,
        section: DocumentSection,
        start_chunk_index: int = 0,
        is_table: bool = False,
    ) -> list[ExtractedChunk]:
        """Tek bir bölümü, üst başlık bilgisini her parçada koruyarak anlamlı alt parçalara böler."""
        # Never assign a single page number to body text spanning physical pages.
        if len({p['page'] for p in section.page_spans if p['page']}) > 1:
            from dataclasses import replace
            groups = []
            for span in section.page_spans:
                start, end = max(0, span['start']), min(len(section.content), span['end'])
                if end <= start:
                    continue
                if groups and groups[-1][2] == span['page'] and groups[-1][1] == start:
                    groups[-1] = (groups[-1][0], end, span['page'])
                else:
                    groups.append((start, end, span['page']))
            result = []
            for start, end, page in groups:
                part = replace(section, content=section.content[start:end],
                    char_start=section.char_start+start, char_end=section.char_start+end,
                    page_start=page, page_end=page, page_spans=[])
                result.extend(self._split_section_into_chunks(part,start_chunk_index+len(result),is_table))
            return result
        header_prefix = f"[Bölüm: {section.section_path}]\n"
        leading = len(section.content) - len(section.content.lstrip())
        body = section.content.strip()
        def source_page(offset):
            return next((p['page'] or None for p in section.page_spans
                         if p['start'] <= leading + offset < p['end']), section.page_start or None)
        if not body:
            return []

        available_chars = max(200, self.max_chunk_chars - len(header_prefix))
        if len(body) <= available_chars:
            full_chunk_text = f"{header_prefix}{body}"
            return [
                ExtractedChunk(
                    chunk_index=start_chunk_index,
                    text=full_chunk_text,
                    char_start=section.char_start + leading,
                    char_end=section.char_start + leading + len(body),
                    page_number=source_page(0),
                    section_title=section.title,
                    section_id=section.section_id,
                    section_path=section.section_path,
                    element_type=section.element_type.value,
                    is_table=is_table,
                )
            ]

        # Uzun bölümü cümle/satır sınırlarına dikkat ederek böl, her parçaya aynı section_id ve section_path ata
        chunks: list[ExtractedChunk] = []
        step = max(100, available_chars - self.chunk_overlap_chars)
        pos = 0
        idx = start_chunk_index
        n = len(body)

        while pos < n:
            end = min(pos + available_chars, n)
            if end < n:
                # Kelimeyi ortadan bölmemek için en yakın boşluk/satır sonuna çek
                last_space = body.rfind(" ", pos + int(available_chars * 0.6), end)
                if last_space != -1:
                    end = last_space

            piece = body[pos:end].strip()
            if piece:
                part_no = (idx - start_chunk_index) + 1
                part_header = f"[Bölüm: {section.section_path} (Parça {part_no})]\n"
                chunks.append(
                    ExtractedChunk(
                        chunk_index=idx,
                        text=f"{part_header}{piece}",
                        char_start=section.char_start + leading + pos + len(body[pos:end])-len(body[pos:end].lstrip()),
                        char_end=section.char_start + leading + pos + len(body[pos:end].rstrip()),
                        page_number=source_page(pos),
                        section_title=section.title,
                        section_id=section.section_id,
                        section_path=section.section_path,
                        element_type=section.element_type.value,
                        is_table=is_table,
                    )
                )
                idx += 1
            if end >= n:
                break
            pos = max(pos + 1, end - self.chunk_overlap_chars)

        return chunks

    def compare_pdf_backends(self, pdf_path: Path) -> PdfBackendComparison:
        """Faz 1: PDF'te metin katmanı kontrolü ve sabit (legacy) vs sezgisel yapısal çıkarım karşılaştırması."""
        t0 = time.perf_counter()
        legacy_res = self.base_extractor.extract(pdf_path)
        legacy_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        t1 = time.perf_counter()
        struct_res = self.extract_structured(pdf_path)
        struct_ms = round((time.perf_counter() - t1) * 1000.0, 2)

        has_text_layer = len(legacy_res.full_text.strip()) > 0
        needs_ocr = struct_res.health_status == FileHealthStatus.PARTIAL_NEEDS_OCR

        if struct_res.chunks:
            with_heading = sum(1 for c in struct_res.chunks if c.section_id and c.section_title)
            heading_ratio = round(with_heading / len(struct_res.chunks), 4)
        else:
            heading_ratio = 0.0

        return PdfBackendComparison(
            file_path=str(pdf_path),
            has_native_text_layer=has_text_layer,
            needs_ocr=needs_ocr,
            legacy_chunk_count=len(legacy_res.chunks),
            structural_section_count=len(struct_res.sections),
            structural_table_count=len(struct_res.tables),
            structural_chunk_count=len(struct_res.chunks),
            heading_preservation_ratio=heading_ratio,
            legacy_time_ms=legacy_ms,
            structural_time_ms=struct_ms,
        )
