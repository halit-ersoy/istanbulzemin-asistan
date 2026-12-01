"""İstanbulzemin AI — Belge Metin/Tablo Çıkarıcı ve Sabit Parçalama Modeli (Faz 0).

Faz 0 prensipleri:
- Mevcut 1.400 karakterlik sabit parçalama (chunking) sistemini temel ölçüm (baseline) için uygular.
- Bir belgeyi okuyamadığında 'başarıyla indekslendi' olarak göstermez; EMPTY, ENCRYPTED,
  CORRUPTED, PARTIAL_NEEDS_OCR ve UNSUPPORTED durumlarını açıkça raporlar.
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from pathlib import Path
from typing import Optional

import openpyxl
import logging
from docx import Document as DocxDocument
from pypdf import PdfReader
from pypdf.errors import FileNotDecryptedError, PdfReadError

_ORIG_PDF_READER = PdfReader
try:
    import pymupdf as _pymupdf
except ImportError:
    _pymupdf = None

logging.getLogger("pypdf").setLevel(logging.ERROR)

from models.schemas import (
    ExtractedCell,
    ExtractedChunk,
    ExtractionResult,
    FileCategory,
    FileHealthStatus,
)


EXTENSION_CATEGORY_MAP: dict[str, FileCategory] = {
    ".pdf": FileCategory.PDF,
    ".docx": FileCategory.WORD,
    ".doc": FileCategory.WORD,
    ".xlsx": FileCategory.EXCEL,
    ".xls": FileCategory.EXCEL,
    ".csv": FileCategory.EXCEL,
    ".txt": FileCategory.TEXT,
    ".md": FileCategory.TEXT,
    ".json": FileCategory.TEXT,
    ".log": FileCategory.TEXT,
    ".png": FileCategory.IMAGE,
    ".jpg": FileCategory.IMAGE,
    ".jpeg": FileCategory.IMAGE,
    ".tiff": FileCategory.IMAGE,
    ".tif": FileCategory.IMAGE,
    ".bmp": FileCategory.IMAGE,
    ".webp": FileCategory.IMAGE,
    ".dwg": FileCategory.CAD,
    ".dxf": FileCategory.CAD,
    ".zip": FileCategory.ARCHIVE,
    ".rar": FileCategory.ARCHIVE,
    ".7z": FileCategory.ARCHIVE,
}

SUPPORTED_EXTRACTION_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md", ".json", ".log"}
IMAGE_OCR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"}


class ExtractorModel:
    """Belge metin/hücre çıkarımı ve Faz 0 sabit (1.400 karakter) parçalayıcı."""

    def __init__(self, chunk_size: int = 1400, chunk_overlap: int = 200) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    @staticmethod
    def categorize_extension(ext: str) -> FileCategory:
        return EXTENSION_CATEGORY_MAP.get(ext.lower(), FileCategory.UNSUPPORTED)

    def extract(self, file_path: Path) -> ExtractionResult:
        """Dosyadan metin ve hücreleri çıkarır, sağlık durumunu (health_status) belirler."""
        start_t = time.perf_counter()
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

        ext = file_path.suffix.lower()
        if ext not in SUPPORTED_EXTRACTION_EXTENSIONS:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.UNSUPPORTED,
                status_detail=f"Uzantı ({ext}) Faz 0 metin çıkarıcı tarafından desteklenmiyor.",
            )

        if ext == ".pdf":
            res = self._extract_pdf(file_path)
        elif ext == ".docx":
            res = self._extract_docx(file_path)
        elif ext == ".xlsx":
            res = self._extract_xlsx(file_path)
        elif ext == ".csv":
            res = self._extract_csv(file_path)
        else:
            res = self._extract_text(file_path)

        res.extraction_time_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
        return res

    def chunk_text(
        self,
        text: str,
        page_number: Optional[int] = None,
        section_title: Optional[str] = None,
        start_chunk_index: int = 0,
    ) -> list[ExtractedChunk]:
        """Faz 0 temel (baseline) 1.400 karakterlik sabit pencere parçalama sistemi."""
        cleaned = text.strip()
        if not cleaned:
            return []

        chunks: list[ExtractedChunk] = []
        step = max(1, self.chunk_size - self.chunk_overlap)
        n = len(cleaned)
        idx = start_chunk_index
        pos = 0

        while pos < n:
            end = min(pos + self.chunk_size, n)
            piece = cleaned[pos:end].strip()
            if piece:
                chunks.append(
                    ExtractedChunk(
                        chunk_index=idx,
                        text=piece,
                        char_start=pos,
                        char_end=end,
                        page_number=page_number,
                        section_title=section_title,
                    )
                )
                idx += 1
            if end >= n:
                break
            pos += step

        return chunks

    def _extract_pdf(self, file_path: Path) -> ExtractionResult:
        path_str = str(file_path)
        try:
            with file_path.open("rb") as f:
                header = f.read(1024)
                if b"%PDF-" not in header:
                    return ExtractionResult(
                        file_path=path_str,
                        health_status=FileHealthStatus.CORRUPTED,
                        status_detail="Geçersiz PDF başlığı (%PDF- bulunamadı).",
                    )
            use_fitz = _pymupdf is not None and PdfReader is _ORIG_PDF_READER
            all_chunks: list[ExtractedChunk] = []
            page_texts: list[str] = []
            empty_pages = 0
            chunk_idx = 0
            num_pages = 0

            if use_fitz:
                doc = _pymupdf.open(path_str)
                try:
                    if doc.needs_pass and doc.authenticate("") == 0:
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
                    for page_num in range(1, num_pages + 1):
                        page = doc.load_page(page_num - 1)
                        page_txt = (page.get_text("text") or "").strip()
                        if len(page_txt) < 15:
                            empty_pages += 1
                        else:
                            page_texts.append(page_txt)
                            page_chunks = self.chunk_text(
                                page_txt,
                                page_number=page_num,
                                start_chunk_index=chunk_idx,
                            )
                            all_chunks.extend(page_chunks)
                            chunk_idx += len(page_chunks)
                finally:
                    doc.close()
            else:
                with file_path.open("rb") as f:
                    reader = PdfReader(f, strict=False)
                    if reader.is_encrypted:
                        try:
                            decrypt_res = reader.decrypt("")
                            if decrypt_res == 0:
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

                    for page_num, page in enumerate(reader.pages, start=1):
                        page_txt = (page.extract_text() or "").strip()
                        if len(page_txt) < 15:
                            empty_pages += 1
                        else:
                            page_texts.append(page_txt)
                            page_chunks = self.chunk_text(
                                page_txt,
                                page_number=page_num,
                                start_chunk_index=chunk_idx,
                            )
                            all_chunks.extend(page_chunks)
                            chunk_idx += len(page_chunks)

            full_text = "\n\n".join(page_texts)
            if not full_text.strip():
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.PARTIAL_NEEDS_OCR,
                    status_detail=f"Taranmış veya metin katmanı olmayan PDF ({num_pages} sayfa). OCR gerekli.",
                    page_or_sheet_count=num_pages,
                )

            if empty_pages > 0:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.PARTIAL_NEEDS_OCR,
                    status_detail=f"Kısmi metin çıkarımı: {num_pages} sayfanın {empty_pages} tanesinde metin katmanı yok.",
                    full_text=full_text,
                    page_or_sheet_count=num_pages,
                    chunks=all_chunks,
                )

            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.HEALTHY,
                status_detail="PDF metin katmanı başarıyla çıkarıldı.",
                full_text=full_text,
                page_or_sheet_count=num_pages,
                chunks=all_chunks,
            )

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

    def _extract_docx(self, file_path: Path) -> ExtractionResult:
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

            doc = DocxDocument(str(file_path))
            parts: list[str] = []
            for p in doc.paragraphs:
                if p.text and p.text.strip():
                    parts.append(p.text.strip())
            for table in doc.tables:
                for row in table.rows:
                    row_vals = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                    if row_vals:
                        parts.append(" | ".join(row_vals))

            full_text = "\n".join(parts).strip()
            if not full_text:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="DOCX belgesi metin veya tablo verisi içermiyor.",
                )

            chunks = self.chunk_text(full_text, page_number=1)
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.HEALTHY,
                status_detail="DOCX başarıyla çıkarıldı.",
                full_text=full_text,
                page_or_sheet_count=1,
                chunks=chunks,
            )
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

    def _extract_xlsx(self, file_path: Path) -> ExtractionResult:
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

            wb = openpyxl.load_workbook(filename=str(file_path), data_only=False, read_only=True)
            sheet_names = wb.sheetnames
            if not sheet_names:
                wb.close()
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="Excel dosyasında çalışma sayfası yok.",
                )

            cells: list[ExtractedCell] = []
            sheet_texts: list[str] = []
            all_chunks: list[ExtractedChunk] = []
            chunk_idx = 0

            for sheet_idx, sheet_name in enumerate(sheet_names, start=1):
                ws = wb[sheet_name]
                row_lines: list[str] = []
                for r_idx, row in enumerate(ws.iter_rows(values_only=False), start=1):
                    row_strs: list[str] = []
                    for c_idx, cell in enumerate(row, start=1):
                        val = cell.value
                        if val is not None and str(val).strip() != "":
                            val_str = str(val).strip()
                            coord = getattr(cell, "coordinate", None) or f"R{r_idx}C{c_idx}"
                            dtype = type(val).__name__
                            cells.append(
                                ExtractedCell(
                                    sheet_name=sheet_name,
                                    cell_address=coord,
                                    row_index=r_idx,
                                    col_index=c_idx,
                                    raw_value=val_str,
                                    data_type=dtype,
                                )
                            )
                            row_strs.append(f"{coord}: {val_str}")
                    if row_strs:
                        row_lines.append(" | ".join(row_strs))

                if row_lines:
                    sheet_block = f"[Sayfa: {sheet_name}]\n" + "\n".join(row_lines)
                    sheet_texts.append(sheet_block)
                    s_chunks = self.chunk_text(
                        sheet_block,
                        page_number=sheet_idx,
                        section_title=sheet_name,
                        start_chunk_index=chunk_idx,
                    )
                    all_chunks.extend(s_chunks)
                    chunk_idx += len(s_chunks)

            wb.close()
            full_text = "\n\n".join(sheet_texts).strip()
            if not cells:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="Excel çalışma sayfalarında dolu hücre bulunamadı.",
                    page_or_sheet_count=len(sheet_names),
                )

            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.HEALTHY,
                status_detail=f"Excel başarıyla çıkarıldı ({len(sheet_names)} sayfa, {len(cells)} hücre).",
                full_text=full_text,
                page_or_sheet_count=len(sheet_names),
                chunks=all_chunks,
                cells=cells,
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

    def _extract_csv(self, file_path: Path) -> ExtractionResult:
        path_str = str(file_path)
        try:
            raw_bytes = file_path.read_bytes()
            text = self._decode_bytes(raw_bytes)
            if text is None:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.CORRUPTED,
                    status_detail="CSV karakter kodlaması çözülemedi.",
                )
            reader = csv.reader(io.StringIO(text))
            cells: list[ExtractedCell] = []
            lines: list[str] = []
            for r_idx, row in enumerate(reader, start=1):
                row_items: list[str] = []
                for c_idx, val in enumerate(row, start=1):
                    v = val.strip()
                    if v:
                        coord = f"R{r_idx}C{c_idx}"
                        cells.append(
                            ExtractedCell(
                                sheet_name="CSV",
                                cell_address=coord,
                                row_index=r_idx,
                                col_index=c_idx,
                                raw_value=v,
                                data_type="str",
                            )
                        )
                        row_items.append(v)
                if row_items:
                    lines.append(" | ".join(row_items))

            full_text = "\n".join(lines).strip()
            if not full_text:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="CSV dosyası boş.",
                )
            chunks = self.chunk_text(full_text, page_number=1, section_title="CSV")
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.HEALTHY,
                status_detail="CSV başarıyla çıkarıldı.",
                full_text=full_text,
                page_or_sheet_count=1,
                chunks=chunks,
                cells=cells,
            )
        except Exception as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail=f"CSV okuma hatası: {exc}",
            )

    def _extract_text(self, file_path: Path) -> ExtractionResult:
        path_str = str(file_path)
        try:
            raw_bytes = file_path.read_bytes()
            if b"\x00" in raw_bytes[:1024]:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.CORRUPTED,
                    status_detail="Metin dosyasında ikili (binary/null) baytlar tespit edildi.",
                )
            text = self._decode_bytes(raw_bytes)
            if text is None:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.CORRUPTED,
                    status_detail="Metin karakter kodlaması (UTF-8 / CP1254) çözülemedi.",
                )
            cleaned = text.strip()
            if not cleaned:
                return ExtractionResult(
                    file_path=path_str,
                    health_status=FileHealthStatus.EMPTY,
                    status_detail="Metin dosyası yalnızca boşluk içeriyor.",
                )
            chunks = self.chunk_text(cleaned, page_number=1)
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.HEALTHY,
                status_detail="Metin dosyası başarıyla çıkarıldı.",
                full_text=cleaned,
                page_or_sheet_count=1,
                chunks=chunks,
            )
        except Exception as exc:
            return ExtractionResult(
                file_path=path_str,
                health_status=FileHealthStatus.CORRUPTED,
                status_detail=f"Metin okuma hatası: {exc}",
            )

    @staticmethod
    def _decode_bytes(raw_bytes: bytes) -> Optional[str]:
        for enc in ("utf-8-sig", "utf-8", "cp1254", "iso-8859-9", "latin-1"):
            try:
                return raw_bytes.decode(enc)
            except UnicodeDecodeError:
                continue
        return None
