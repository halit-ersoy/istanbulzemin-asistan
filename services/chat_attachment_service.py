"""İstanbulzemin AI — Sohbete Dışarıdan Eklenen Dosyaların Depolama ve Metin Çıkarım Servisi."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import mimetypes
import os
import re
import shutil
import stat
import struct
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from models.catalog_model import CatalogModel
from models.extractor_model import (
    IMAGE_OCR_EXTENSIONS,
    SUPPORTED_EXTRACTION_EXTENSIONS,
    ExtractorModel,
)
from models.schemas import FileHealthStatus

MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_STORED_TEXT_CHARS = 120_000

RUNTIME_ATTACHMENT_MANIFEST_FIELDS: tuple[str, ...] = (
    "attachment_id",
    "file_name",
    "extension",
    "stored_path",
    "path",
    "file_path",
    "sha256",
    "size_bytes",
)


def resolve_staged_attachment_names(attachments: Optional[Sequence[Any]]) -> list[str]:
    """Görev içi `inputs/` klasörü için ek dosya adlarını deterministik ve çakışma-güvenli biçimde üretir."""
    used_names: set[str] = set()
    names: list[str] = []
    for idx, item in enumerate(attachments or (), start=1):
        if not isinstance(item, dict):
            names.append(f"ek_{idx}.bin")
            continue
        raw_path = str(
            item.get("stored_path") or item.get("path") or item.get("file_path") or ""
        ).strip()
        raw_name = str(item.get("file_name") or (Path(raw_path).name if raw_path else "") or f"ek_{idx}.bin").strip()
        base_safe = sanitize_attachment_filename(raw_name)
        candidate = base_safe
        if candidate.casefold() in used_names:
            stem = Path(base_safe).stem or f"ek_{idx}"
            suffix = Path(base_safe).suffix
            candidate = sanitize_attachment_filename(f"{stem}_{idx}{suffix}")
        used_names.add(candidate.casefold())
        names.append(candidate)
    return names


def _copy_file_readonly(src: Path, dest: Path, *, read_only: bool = True) -> None:
    """Ekli dosyayı görev içi inputs/ altına güvenli ve salt-okunur biçimde kopyalar."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        try:
            os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)
    if read_only:
        try:
            os.chmod(dest, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            try:
                os.chmod(dest, stat.S_IREAD)
            except OSError:
                pass


def build_runtime_attachment_manifest(
    attachments: Optional[Sequence[Any]],
    *,
    input_dir: Optional[Path] = None,
    read_only: bool = True,
) -> list[dict[str, Any]]:
    """run_python (IZ_ATTACHMENTS_JSON) için ek dosya manifestini tek merkezde normalize eder."""
    manifest: list[dict[str, Any]] = []
    staged_names = resolve_staged_attachment_names(attachments) if input_dir is not None else []
    if input_dir is not None:
        input_dir.mkdir(parents=True, exist_ok=True)

    for idx, item in enumerate(attachments or ()):
        if not isinstance(item, dict):
            continue
        raw_path = str(
            item.get("stored_path") or item.get("path") or item.get("file_path") or ""
        ).strip()
        if not raw_path and input_dir is None:
            continue

        file_name = str(item.get("file_name") or (Path(raw_path).name if raw_path else "") or "").strip()
        ext = str(item.get("extension") or Path(file_name or raw_path).suffix or "").strip().lower()
        if ext and not ext.startswith("."):
            ext = f".{ext}"

        if input_dir is not None:
            safe_name = staged_names[idx] if idx < len(staged_names) else sanitize_attachment_filename(file_name)
            staged_path = (input_dir / safe_name).resolve()
            if raw_path:
                src_path = Path(raw_path).resolve()
                if src_path.is_file():
                    _copy_file_readonly(src_path, staged_path, read_only=read_only)
            if not file_name:
                file_name = safe_name
            if not ext:
                ext = staged_path.suffix.lower()
            effective_path = str(staged_path)
            size_val = int(item.get("size_bytes") or (staged_path.stat().st_size if staged_path.is_file() else 0))
        else:
            effective_path = os.path.abspath(raw_path)
            if not file_name:
                file_name = Path(effective_path).name
            size_val = int(item.get("size_bytes") or 0)

        manifest.append(
            {
                "attachment_id": str(item.get("attachment_id") or item.get("id") or ""),
                "file_name": file_name,
                "extension": ext,
                "stored_path": effective_path,
                "path": effective_path,
                "file_path": effective_path,
                "sha256": str(item.get("sha256") or ""),
                "size_bytes": size_val,
            }
        )
    return manifest

_UNSAFE_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_PRINTABLE_STRINGS_RE = re.compile(rb"[\x20-\x7e]{6,}")

_TEXT_LIKE_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".json", ".jsonl", ".csv", ".tsv", ".log",
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".html", ".htm", ".css", ".scss", ".less",
    ".xml", ".svg", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".sql", ".sh", ".bash", ".ps1", ".bat", ".cmd",
    ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".r",
    ".tex", ".rst", ".adoc",
}


def sanitize_attachment_filename(raw_name: str) -> str:
    base = Path(str(raw_name or "").replace("\\", "/")).name.strip()
    cleaned = _UNSAFE_FILENAME_CHARS_RE.sub("_", base).strip(". ")
    if not cleaned:
        return "ek_dosya.bin"
    if len(cleaned) > 140:
        stem = Path(cleaned).stem[:110].rstrip("._ ")
        suffix = Path(cleaned).suffix[:24]
        cleaned = f"{stem or 'ek_dosya'}{suffix}"
    return cleaned


class ChatAttachmentService:
    """Kullanıcının sohbete eklediği veya sürükleyip bıraktığı her türlü dosyayı kaydeder ve içerik çıkarır."""

    RUNTIME_ATTACHMENT_MANIFEST_FIELDS = RUNTIME_ATTACHMENT_MANIFEST_FIELDS

    @staticmethod
    def build_runtime_attachment_manifest(
        attachments: Optional[Sequence[Any]],
        *,
        input_dir: Optional[Path] = None,
        read_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Çalışma zamanı (IZ_ATTACHMENTS_JSON) için normalize edilmiş ek dosya listesini döndürür."""
        return build_runtime_attachment_manifest(attachments, input_dir=input_dir, read_only=read_only)

    def __init__(self, catalog: CatalogModel, upload_dir: Optional[Path] = None) -> None:
        self.catalog = catalog
        self.upload_dir = Path(upload_dir) if upload_dir is not None else self._resolve_upload_dir(catalog)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._extractor = ExtractorModel(chunk_size=4000, chunk_overlap=200)
        self._doc_struct: Any = None
        self._xls_cache_lock = threading.Lock()
        self._xls_memory_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._xls_cache_dir = self.upload_dir / "_xls_cache"
        self._full_text_lock = threading.Lock()
        self._full_text_cache: OrderedDict[str, str] = OrderedDict()

    @staticmethod
    def _resolve_upload_dir(catalog: CatalogModel) -> Path:
        raw_db = str(getattr(catalog, "db_path", "") or "").strip()
        if raw_db and raw_db != ":memory:":
            try:
                return Path(raw_db).resolve().parent / "chat_uploads"
            except Exception:
                pass
        return Path.cwd() / "work" / "chat_uploads"

    def _get_doc_struct(self) -> Any:
        if self._doc_struct is None:
            from services.document_structure_service import DocumentStructureService

            self._doc_struct = DocumentStructureService(max_chunk_chars=2400, chunk_overlap_chars=160)
        return self._doc_struct

    @staticmethod
    def _build_preview(text: str, *, fallback: str = "") -> str:
        clean = " ".join(str(text or "").split())
        if not clean:
            clean = " ".join(str(fallback or "").split())
        if len(clean) <= 180:
            return clean
        return clean[:177].rstrip() + "…"

    @staticmethod
    def _decode_text_bytes(raw_bytes: bytes) -> Optional[str]:
        if not raw_bytes:
            return ""
        sample = raw_bytes[:8192]
        has_utf16_bom = sample.startswith((b"\xff\xfe", b"\xfe\xff"))
        if not has_utf16_bom and sample.count(b"\x00") > max(2, len(sample) // 50):
            return None

        encodings = ("utf-16", "utf-8-sig", "utf-8", "cp1254", "latin-1") if has_utf16_bom else (
            "utf-8-sig", "utf-8", "cp1254", "latin-1"
        )
        for enc in encodings:
            try:
                text = raw_bytes.decode(enc)
            except UnicodeDecodeError:
                continue
            probe = text[:4000]
            if not probe:
                return ""
            printable = sum(1 for ch in probe if ch.isprintable() or ch in "\n\r\t")
            if (printable / max(1, len(probe))) >= 0.85:
                return text
        return None

    @staticmethod
    def _extract_zip_summary(saved_path: Path) -> tuple[str, int]:
        try:
            with zipfile.ZipFile(saved_path, "r") as zf:
                infos = zf.infolist()
                lines = [f"ZIP Arşivi — Toplam {len(infos)} öğe:"]
                text_previews: list[str] = []
                budget = 30_000
                for info in infos[:200]:
                    lines.append(f"- {info.filename} ({info.file_size} bayt)")
                    if (
                        not info.is_dir()
                        and info.file_size > 0
                        and info.file_size <= 250_000
                        and budget > 0
                        and Path(info.filename).suffix.lower() in _TEXT_LIKE_EXTENSIONS
                    ):
                        try:
                            raw_inner = zf.read(info.filename)
                            decoded = raw_inner.decode("utf-8", errors="ignore").strip()
                            if decoded:
                                snippet = decoded[: min(len(decoded), budget, 6000)]
                                budget -= len(snippet)
                                text_previews.append(f"\n--- {info.filename} ---\n{snippet}")
                        except Exception:
                            pass
                if len(infos) > 200:
                    lines.append(f"... ve {len(infos) - 200} ek öğe daha.")
                return "\n".join(lines) + "".join(text_previews), len(infos)
        except Exception as exc:
            return f"ZIP arşivi açılamadı veya bozuk: {exc}", 0

    @staticmethod
    def _extract_pdf_fallback_text(saved_path: Path) -> tuple[str, int]:
        try:
            import pymupdf  # type: ignore
        except Exception:
            return "", 0
        try:
            doc = pymupdf.open(str(saved_path))
            pages: list[str] = []
            for idx, page in enumerate(doc, start=1):
                txt = (page.get_text("text") or "").strip()
                if txt:
                    pages.append(f"[Sayfa {idx}]\n{txt}")
            count = len(doc)
            doc.close()
            return "\n\n".join(pages), count
        except Exception:
            return "", 0

    @staticmethod
    def _extract_ole2_biff_sheets(raw_bytes: bytes) -> list[str]:
        """xlrd bulunmadığında OLE2/BIFF .xls dosyasından sayfa adlarını saf Python ile okur."""
        if len(raw_bytes) < 512 or raw_bytes[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            return []
        try:
            sec_shift = struct.unpack_from("<H", raw_bytes, 30)[0]
            if not 7 <= sec_shift <= 16:
                return []
            sec_size = 1 << sec_shift
            first_dir_sec = struct.unpack_from("<I", raw_bytes, 48)[0]
            fat_secs: list[int] = []
            for i in range(109):
                val = struct.unpack_from("<I", raw_bytes, 76 + i * 4)[0]
                if val < 0xFFFFFFFC:
                    fat_secs.append(val)
            fat: list[int] = []
            for fsec in fat_secs:
                off = (fsec + 1) * sec_size
                if off + sec_size <= len(raw_bytes):
                    fat.extend(struct.unpack_from(f"<{sec_size // 4}I", raw_bytes, off))

            def _read_chain(start_sec: int, max_bytes: int = 16_000_000) -> bytes:
                out = bytearray()
                cur = start_sec
                seen: set[int] = set()
                while cur < len(fat) and cur < 0xFFFFFFFC and cur not in seen and len(out) < max_bytes:
                    seen.add(cur)
                    off = (cur + 1) * sec_size
                    if off + sec_size > len(raw_bytes):
                        break
                    out.extend(raw_bytes[off:off + sec_size])
                    cur = fat[cur]
                return bytes(out)

            dir_bytes = _read_chain(first_dir_sec)
            wb_start = None
            wb_size = 0
            for off in range(0, len(dir_bytes) - 127, 128):
                name_len = struct.unpack_from("<H", dir_bytes, off + 64)[0]
                if name_len <= 2 or name_len > 64:
                    continue
                name = dir_bytes[off:off + name_len - 2].decode("utf-16-le", errors="ignore")
                if name.lower() in {"workbook", "book"}:
                    wb_start = struct.unpack_from("<I", dir_bytes, off + 116)[0]
                    wb_size = struct.unpack_from("<I", dir_bytes, off + 120)[0]
                    break
            if wb_start is None:
                return []
            stream = _read_chain(wb_start, max_bytes=max(sec_size, wb_size or 16_000_000))
            if wb_size > 0:
                stream = stream[:wb_size]
            sheets: list[str] = []
            pos = 0
            while pos + 4 <= len(stream):
                rec_id, rec_len = struct.unpack_from("<HH", stream, pos)
                pos += 4
                if pos + rec_len > len(stream):
                    break
                if rec_id == 0x0085 and rec_len >= 8:  # BOUNDSHEET
                    cch = stream[pos + 6]
                    flags = stream[pos + 7]
                    raw_name = stream[pos + 8:pos + 8 + cch * (2 if (flags & 0x01) else 1)]
                    sname = raw_name.decode("utf-16-le" if (flags & 0x01) else "latin-1", errors="ignore").strip()
                    if sname:
                        sheets.append(sname)
                elif rec_id == 0x000A and sheets:  # EOF of globals
                    break
                pos += rec_len
            return sheets
        except Exception:
            return []

    @staticmethod
    def _extract_xls_preview(
        saved_path: Path,
        raw_bytes: bytes,
        *,
        sha256: Optional[str] = None,
        cache_dir: Optional[Path] = None,
        memory_cache: Optional[OrderedDict[str, dict[str, Any]]] = None,
        cache_lock: Optional[threading.Lock] = None,
    ) -> Optional[tuple[str, str, int]]:
        eff_sha = (sha256 or "").strip()
        if not eff_sha and (cache_dir is not None or memory_cache is not None):
            eff_sha = hashlib.sha256(raw_bytes).hexdigest()

        if eff_sha and memory_cache is not None:
            if cache_lock is not None:
                with cache_lock:
                    cached = memory_cache.get(eff_sha)
                    if cached is not None:
                        memory_cache.move_to_end(eff_sha)
                        return (
                            str(cached.get("health_status") or "healthy"),
                            str(cached.get("preview_text") or ""),
                            int(cached.get("page_or_sheet_count") or 0),
                        )
            elif eff_sha in memory_cache:
                cached = memory_cache[eff_sha]
                return (
                    str(cached.get("health_status") or "healthy"),
                    str(cached.get("preview_text") or ""),
                    int(cached.get("page_or_sheet_count") or 0),
                )

        cache_file = (cache_dir / f"{eff_sha}.json") if (eff_sha and cache_dir is not None) else None
        if cache_file is not None and cache_file.is_file():
            try:
                loaded = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("preview_text") and int(loaded.get("page_or_sheet_count") or 0) > 0:
                    if memory_cache is not None:
                        def _put_mem() -> None:
                            memory_cache[eff_sha] = loaded
                            memory_cache.move_to_end(eff_sha)
                            while len(memory_cache) > 128:
                                memory_cache.popitem(last=False)
                        if cache_lock is not None:
                            with cache_lock:
                                _put_mem()
                        else:
                            _put_mem()
                    return (
                        str(loaded.get("health_status") or "healthy"),
                        str(loaded.get("preview_text") or ""),
                        int(loaded.get("page_or_sheet_count") or 0),
                    )
            except Exception:
                pass

        def _store_cache(health_val: str, preview_txt: str, sheet_cnt: int, sheets_meta: list[dict[str, Any]]) -> None:
            if not eff_sha or sheet_cnt <= 0:
                return
            payload = {
                "sha256": eff_sha,
                "health_status": health_val,
                "page_or_sheet_count": int(sheet_cnt),
                "sheets": sheets_meta,
                "preview_text": preview_txt,
            }
            if memory_cache is not None:
                def _put_mem() -> None:
                    memory_cache[eff_sha] = payload
                    memory_cache.move_to_end(eff_sha)
                    while len(memory_cache) > 128:
                        memory_cache.popitem(last=False)
                if cache_lock is not None:
                    with cache_lock:
                        _put_mem()
                else:
                    _put_mem()
            if cache_file is not None:
                try:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass

        head_low = raw_bytes[:2048].lstrip().lower()
        # Bazı ERP/muhasebe sistemleri HTML tablo veya SpreadsheetML XML çıktısını .xls uzantısıyla kaydeder
        if head_low.startswith((b"<html", b"<!doctype", b"<table", b"<?xml", b"<workbook")):
            try:
                from lxml import etree as _etree, html as _lxml_html

                if b"<table" in raw_bytes[:65536].lower():
                    doc_h = _lxml_html.fromstring(raw_bytes)
                    rows_out: list[str] = []
                    for tr in doc_h.xpath(".//tr")[:120]:
                        cells = [" ".join(td.itertext()).strip() for td in tr.xpath("./th|./td")]
                        if any(cells):
                            rows_out.append(" | ".join(cells[:16]))
                    if rows_out:
                        txt = "HTML/Tablo biçimli .xls önizlemesi:\n" + "\n".join(rows_out)
                        _store_cache("healthy", txt, 1, [{"name": "HTML", "nrows": len(rows_out), "ncols": 0}])
                        return "healthy", txt, 1
                else:
                    root_x = _etree.fromstring(raw_bytes)
                    texts = [t.strip() for t in root_x.itertext() if t and t.strip()][:300]
                    if texts:
                        txt = "XML biçimli .xls önizlemesi:\n" + " | ".join(texts)
                        _store_cache("healthy", txt, 1, [{"name": "XML", "nrows": 0, "ncols": 0}])
                        return "healthy", txt, 1
            except Exception:
                pass
        try:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(str(saved_path), on_demand=True)
            sheet_names = wb.sheet_names()
            lines = [
                f"Excel (.xls) — {len(sheet_names)} sayfa: {', '.join(sheet_names)}",
                "Not: `xlrd` .xls hücre formüllerini okuyamaz (yalnızca önbelleğe alınmış değerleri gösterir). "
                "Formül/hata incelemesi için `edit_uploaded_workbook(operation=\"inspect\")` kullanın; "
                "veri toplama/özetleme döngülerinde dip toplam/ara toplam satırlarını hariç tutun.",
            ]
            sheets_meta: list[dict[str, Any]] = []
            char_budget = 22_000
            for idx, sname in enumerate(sheet_names):
                sh = wb.sheet_by_name(sname)
                nrows, ncols = int(sh.nrows), int(sh.ncols)
                header_vals: list[str] = []
                sample_rows: list[list[str]] = []
                sample_cap = 15 if idx < 4 else (4 if idx < 12 else 2)
                max_scan = min(nrows, 45 if idx < 4 else 12)
                for r_i in range(max_scan):
                    vals = [str(sh.cell_value(r_i, c_i) or "").strip() for c_i in range(min(ncols, 16))]
                    if not any(vals):
                        continue
                    if not header_vals and (sum(1 for v in vals if v) >= 2 or r_i == max_scan - 1):
                        header_vals = vals
                    elif len(sample_rows) < sample_cap:
                        sample_rows.append(vals)

                # Olası dip toplam / son dolu satır bilgisini tara (2 katına çıkma hatasını önlemek için)
                last_non_empty_row: Optional[int] = None
                footer_total_rows: list[dict[str, Any]] = []
                tail_start = max(0, nrows - 15)
                for r_tail in range(nrows - 1, tail_start - 1, -1):
                    t_vals = [str(sh.cell_value(r_tail, c_i) or "").strip() for c_i in range(min(ncols, 16))]
                    if not any(t_vals):
                        continue
                    if last_non_empty_row is None:
                        last_non_empty_row = r_tail + 1
                    joined_low = " ".join(t_vals).lower()
                    has_total_kw = any(k in joined_low for k in ("toplam", "yekün", "yekun", "subtotal", "total"))
                    first_empty_with_nums = (not t_vals[0]) and sum(1 for v in t_vals[1:] if v) >= 2
                    if has_total_kw or (r_tail + 1 == last_non_empty_row and first_empty_with_nums):
                        footer_total_rows.append({
                            "row_1based": r_tail + 1,
                            "row_0based": r_tail,
                            "preview": " | ".join(v for v in t_vals if v)[:240],
                        })
                    if len(footer_total_rows) >= 3:
                        break
                footer_total_rows.reverse()

                sheets_meta.append({
                    "name": sname,
                    "nrows": nrows,
                    "ncols": ncols,
                    "last_non_empty_row": last_non_empty_row,
                    "footer_total_rows": footer_total_rows,
                    "headers": header_vals,
                    "samples": sample_rows[:3],
                })
                if char_budget > 0:
                    last_row_part = f", son_dolu_satır={last_non_empty_row}" if last_non_empty_row else ""
                    block_lines = [
                        f"\n[Sayfa {idx + 1}/{len(sheet_names)}: {sname} | satır={nrows}, sütun={ncols}{last_row_part}]"
                    ]
                    if header_vals:
                        block_lines.append("Başlıklar: " + " | ".join(header_vals))
                    for srow in sample_rows:
                        block_lines.append(" | ".join(srow))
                    for ft in footer_total_rows:
                        block_lines.append(
                            f"Olası dip toplam / özet satırı (veri döngüsüne katmayın): "
                            f"satır={ft['row_1based']} (0-tabanlı={ft['row_0based']}): {ft['preview']}"
                        )
                    block = "\n".join(block_lines)
                    if len(block) <= char_budget or idx < 4:
                        lines.append(block[:char_budget])
                        char_budget = max(0, char_budget - len(block))
            wb.release_resources()
            summary_txt = "\n".join(lines)
            _store_cache("healthy", summary_txt, len(sheet_names), sheets_meta)
            return "healthy", summary_txt, len(sheet_names)
        except ImportError:
            ole_sheets = ChatAttachmentService._extract_ole2_biff_sheets(raw_bytes)
            if ole_sheets:
                summary_txt = (
                    f"Excel (.xls) — {len(ole_sheets)} sayfa: {', '.join(ole_sheets)}\n"
                    "Not: `xlrd` .xls hücre formüllerini okuyamaz; formül/hata incelemesi için "
                    "`edit_uploaded_workbook(operation=\"inspect\")`, değer/toplam analizi için "
                    "dip toplam satırlarını hariç tutarak `run_python` kullanabilirsiniz."
                )
                sheets_meta = [{"name": s, "nrows": None, "ncols": None} for s in ole_sheets]
                _store_cache("healthy", summary_txt, len(ole_sheets), sheets_meta)
                return "healthy", summary_txt, len(ole_sheets)
            return None
        except Exception:
            return None

    def _extract_any_file(
        self,
        saved_path: Path,
        raw_bytes: bytes,
        safe_name: str,
        ext: str,
        *,
        sha256: Optional[str] = None,
    ) -> tuple[str, str, int]:
        size_bytes = len(raw_bytes)
        if size_bytes == 0:
            return (
                "empty",
                f"Dosya eklendi ({safe_name}, 0 bayt). İçerik boş.",
                0,
            )

        if ext in SUPPORTED_EXTRACTION_EXTENSIONS or ext in IMAGE_OCR_EXTENSIONS:
            health = "healthy"
            text_out = ""
            page_count = 0
            try:
                if ext in {".pdf", ".docx", ".xlsx"} or ext in IMAGE_OCR_EXTENSIONS:
                    res = self._get_doc_struct().extract_structured(saved_path)
                else:
                    res = self._extractor.extract(saved_path)
                page_count = int(getattr(res, "page_or_sheet_count", 0) or 0)
                if getattr(res, "full_text", None) and res.full_text.strip():
                    text_out = res.full_text.strip()
                elif getattr(res, "chunks", None):
                    text_out = "\n\n".join(
                        str(c.text or "").strip() for c in res.chunks if str(c.text or "").strip()
                    )
                raw_status = getattr(res, "health_status", FileHealthStatus.HEALTHY)
                health = raw_status.value if hasattr(raw_status, "value") else str(raw_status)
                if ext == ".pdf" and not text_out:
                    fb_text, fb_pages = self._extract_pdf_fallback_text(saved_path)
                    if fb_text:
                        text_out = fb_text
                        page_count = max(page_count, fb_pages)
                        health = "healthy"
                if not text_out:
                    detail = str(getattr(res, "status_detail", "") or "").strip()
                    if ext in IMAGE_OCR_EXTENSIONS:
                        text_out = (
                            f"Görüntü dosyası eklendi ({safe_name}, {size_bytes} bayt). "
                            + (detail or "Otomatik metin tanıma (OCR) metin çıkaramadı.")
                        )
                    else:
                        text_out = (
                            f"Dosya eklendi ({safe_name}, {size_bytes} bayt, durum: {health}). "
                            + (detail or "Doğrudan metin içeriği okunamadı.")
                        )
                return health, text_out, page_count
            except Exception as exc:
                if ext == ".pdf":
                    fb_text, fb_pages = self._extract_pdf_fallback_text(saved_path)
                    if fb_text:
                        return "healthy", fb_text, fb_pages
                return (
                    "corrupted",
                    f"Dosya eklendi ({safe_name}, {size_bytes} bayt) ancak içerik ayrıştırılırken hata oluştu: {exc}",
                    0,
                )

        if ext == ".zip":
            summary, count = self._extract_zip_summary(saved_path)
            return "healthy", summary, count

        if ext == ".xls":
            xls_res = self._extract_xls_preview(
                saved_path,
                raw_bytes,
                sha256=sha256,
                cache_dir=self._xls_cache_dir,
                memory_cache=self._xls_memory_cache,
                cache_lock=self._xls_cache_lock,
            )
            if xls_res is not None:
                return xls_res

        decoded_text = self._decode_text_bytes(raw_bytes)
        if decoded_text is not None:
            clean = decoded_text.strip()
            if not clean:
                return "empty", f"Dosya eklendi ({safe_name}, {size_bytes} bayt) — yalnızca boşluk içeriyor.", 1
            return "healthy", clean, max(1, clean.count("\n") + 1)

        # İkili / özel biçimli dosya (ör. .dwg, .dxf, .bin, .exe vb.)
        ascii_snippets: list[str] = []
        total_snip = 0
        for m in _PRINTABLE_STRINGS_RE.finditer(raw_bytes[:512_000]):
            s = m.group(0).decode("ascii", errors="ignore").strip()
            if s:
                ascii_snippets.append(s)
                total_snip += len(s) + 1
            if total_snip >= 6000 or len(ascii_snippets) >= 120:
                break
        meta_lines = [
            f"İkili / özel biçimli dosya eklendi: {safe_name}",
            f"Uzantı: {ext or '(yok)'} | Boyut: {size_bytes} bayt",
        ]
        if ascii_snippets:
            meta_lines.append("Okunabilir üstbilgi/metin dizileri:")
            meta_lines.append("\n".join(ascii_snippets))
        else:
            meta_lines.append("Doğrudan metin katmanı bulunmuyor; gerekiyorsa Python aracı ile dosya baytları incelenebilir.")
        return "binary", "\n".join(meta_lines), 0

    def save_uploaded_file(
        self,
        *,
        file_name: str,
        data: bytes,
        mime_type: Optional[str] = None,
        session_id: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
    ) -> dict[str, Any]:
        if data is None:
            raise ValueError("Dosya verisi boş olamaz.")
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise ValueError("Dosya boyutu 50 MB sınırını aşıyor.")

        safe_name = sanitize_attachment_filename(file_name)
        ext = Path(safe_name).suffix.lower()
        guessed_mime = (mime_type or "").split(";", 1)[0].strip() or (
            mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        )
        attachment_id = uuid.uuid4().hex
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        saved_path = self.upload_dir / f"{attachment_id}_{safe_name}"
        saved_path.write_bytes(data)

        sha256 = hashlib.sha256(data).hexdigest()
        health_status, extracted_text, page_or_sheet_count = self._extract_any_file(
            saved_path, data, safe_name, ext, sha256=sha256
        )
        raw_extracted_text = extracted_text or ""
        total_extracted_chars = len(raw_extracted_text)
        text_truncated = total_extracted_chars > MAX_STORED_TEXT_CHARS
        if text_truncated:
            stored_body = raw_extracted_text[:MAX_STORED_TEXT_CHARS].rstrip()
            stored_chars = len(stored_body)
            extracted_text = (
                stored_body
                + f"\n\n[... İçerik uzunluğu nedeniyle ilk {MAX_STORED_TEXT_CHARS} karakter saklandı (toplam {total_extracted_chars} karakter); tam içerik için `read_chat_attachment` veya `run_python` (`IZ_ATTACHMENTS_JSON` / `inputs/{safe_name}`) kullanın.]"
            )
        else:
            stored_chars = total_extracted_chars
        preview = self._build_preview(extracted_text, fallback=safe_name)
        created_at = datetime.now(timezone.utc).isoformat()

        record = self.catalog.save_chat_attachment(
            attachment_id=attachment_id,
            session_id=(session_id or "").strip() or None,
            file_name=safe_name,
            stored_path=str(saved_path),
            extension=ext,
            mime_type=guessed_mime,
            size_bytes=len(data),
            sha256=sha256,
            health_status=health_status,
            extracted_text=extracted_text,
            preview=preview,
            page_or_sheet_count=page_or_sheet_count,
            total_extracted_chars=total_extracted_chars,
            stored_chars=stored_chars,
            text_truncated=text_truncated,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            created_at=created_at,
        )
        return self.to_public_dto(record)

    @staticmethod
    def to_public_dto(record: dict[str, Any]) -> dict[str, Any]:
        att_id = str(record.get("attachment_id") or record.get("id") or "")
        ext = str(record.get("extension") or Path(str(record.get("file_name") or "")).suffix.lower())
        raw_ext_len = len(str(record.get("extracted_text") or ""))
        stored_chars = int(record.get("stored_chars") or 0) or raw_ext_len
        total_extracted_chars = int(record.get("total_extracted_chars") or 0) or stored_chars
        return {
            "attachment_id": att_id,
            "id": att_id,
            "session_id": record.get("session_id"),
            "file_name": str(record.get("file_name") or "ek_dosya"),
            "extension": ext,
            "mime_type": str(record.get("mime_type") or "application/octet-stream"),
            "size_bytes": int(record.get("size_bytes") or 0),
            "sha256": str(record.get("sha256") or ""),
            "health_status": str(record.get("health_status") or "healthy"),
            "preview": str(record.get("preview") or ""),
            "page_or_sheet_count": int(record.get("page_or_sheet_count") or 0),
            "has_text": bool(str(record.get("extracted_text") or "").strip()),
            "total_extracted_chars": total_extracted_chars,
            "stored_chars": stored_chars,
            "text_truncated": bool(record.get("text_truncated")),
            "created_at": str(record.get("created_at") or ""),
        }

    def read_attachment_content(
        self,
        attachment: dict[str, Any],
        *,
        offset: int = 0,
        limit: int = 36_000,
        query: str = "",
    ) -> dict[str, Any]:
        """Ekli dosyanın tam metnini (gerekirse diskten yeniden ayrıştırarak) sayfa/ofset veya sorguyla okur."""
        att_id = str(attachment.get("attachment_id") or attachment.get("id") or "").strip()
        fname = str(attachment.get("file_name") or "ek_dosya").strip()
        h_status = str(attachment.get("health_status") or "healthy").strip() or "healthy"
        stored_text = str(attachment.get("extracted_text") or "")
        stored_chars = int(attachment.get("stored_chars") or 0) or len(stored_text)
        total_meta = int(attachment.get("total_extracted_chars") or 0) or len(stored_text)
        text_truncated = bool(attachment.get("text_truncated")) or (total_meta > stored_chars)
        raw_path = str(
            attachment.get("stored_path") or attachment.get("path") or attachment.get("file_path") or ""
        ).strip()

        full_text = stored_text
        if text_truncated and raw_path:
            cache_key = f"{att_id}:{attachment.get('sha256') or ''}:{raw_path}"
            cached_full: Optional[str] = None
            with self._full_text_lock:
                cached_full = self._full_text_cache.get(cache_key)
                if cached_full is not None:
                    self._full_text_cache.move_to_end(cache_key)
            if cached_full is not None:
                full_text = cached_full
            else:
                path_obj = Path(raw_path)
                if path_obj.is_file():
                    try:
                        raw_bytes = path_obj.read_bytes()
                        ext = str(attachment.get("extension") or path_obj.suffix or "").strip().lower()
                        sha = str(attachment.get("sha256") or hashlib.sha256(raw_bytes).hexdigest())
                        ext_h, ext_txt, _ = self._extract_any_file(
                            path_obj, raw_bytes, fname, ext, sha256=sha
                        )
                        if ext_txt:
                            full_text = ext_txt
                            h_status = ext_h or h_status
                            with self._full_text_lock:
                                self._full_text_cache[cache_key] = full_text
                                self._full_text_cache.move_to_end(cache_key)
                                while len(self._full_text_cache) > 16:
                                    self._full_text_cache.popitem(last=False)
                    except Exception:
                        pass
        elif text_truncated and stored_chars > 0 and len(stored_text) > stored_chars:
            full_text = stored_text[:stored_chars]

        total_chars = max(len(full_text), total_meta if text_truncated and len(full_text) <= stored_chars else len(full_text))
        eff_limit = max(200, min(60_000, int(limit or 36_000)))
        eff_offset = max(0, int(offset or 0))
        q_clean = str(query or "").strip()

        if q_clean:
            from models.catalog_model import normalize_turkish

            q_norm = normalize_turkish(q_clean.lower())
            q_terms = [t for t in re.findall(r"[a-z0-9]+", q_norm) if len(t) >= 2] or [q_norm]
            windows: list[tuple[int, int, str]] = []
            search_pos = 0
            for ln in full_text.splitlines(keepends=True):
                ln_start = search_pos
                search_pos += len(ln)
                ln_norm = normalize_turkish(ln.lower())
                if any(t in ln_norm for t in q_terms):
                    w_start = max(0, ln_start - 300)
                    w_end = min(len(full_text), search_pos + 700)
                    if windows and w_start <= windows[-1][1]:
                        prev_s, prev_e, _ = windows[-1]
                        new_s, new_e = prev_s, max(prev_e, w_end)
                        windows[-1] = (new_s, new_e, full_text[new_s:new_e])
                    else:
                        windows.append((w_start, w_end, full_text[w_start:w_end]))
            collected: list[str] = []
            cov_ranges: list[list[int]] = []
            used = 0
            for w_s, w_e, w_txt in windows:
                if used + len(w_txt) > eff_limit and collected:
                    break
                piece = w_txt[: max(0, eff_limit - used)]
                if not piece:
                    break
                collected.append(f"[ofset {w_s}..{w_s + len(piece)}]\n{piece}")
                cov_ranges.append([w_s, w_s + len(piece)])
                used += len(piece)
            out_txt = "\n\n---\n\n".join(collected) if collected else ""
            c_start = cov_ranges[0][0] if cov_ranges else 0
            c_end = cov_ranges[-1][1] if cov_ranges else 0
            return {
                "attachment_id": att_id,
                "file_name": fname,
                "health_status": h_status,
                "total_chars": total_chars,
                "char_start": c_start,
                "char_end": c_end,
                "text": out_txt,
                "has_more": total_chars > 0 and (not cov_ranges or (cov_ranges[0][0] > 0 or cov_ranges[-1][1] < total_chars)),
                "next_offset": None,
                "covered_ranges": cov_ranges,
            }

        if eff_offset >= len(full_text):
            return {
                "attachment_id": att_id,
                "file_name": fname,
                "health_status": h_status,
                "total_chars": total_chars,
                "char_start": len(full_text),
                "char_end": len(full_text),
                "text": "",
                "has_more": total_chars > len(full_text),
                "next_offset": None,
                "covered_ranges": [],
            }
        c_end = min(len(full_text), eff_offset + eff_limit)
        slice_txt = full_text[eff_offset:c_end]
        has_more = c_end < total_chars
        return {
            "attachment_id": att_id,
            "file_name": fname,
            "health_status": h_status,
            "total_chars": total_chars,
            "char_start": eff_offset,
            "char_end": c_end,
            "text": slice_txt,
            "has_more": has_more,
            "next_offset": c_end if has_more else None,
            "covered_ranges": [[eff_offset, c_end]] if c_end > eff_offset else [],
        }

    def get_attachments(
        self,
        attachment_ids: Optional[Sequence[str]],
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        allow_admin_read: bool = False,
        enforce_scope: bool = False,
    ) -> list[dict[str, Any]]:
        clean_ids = [str(x).strip() for x in (attachment_ids or []) if str(x or "").strip()]
        if not clean_ids:
            return []
        return self.catalog.get_chat_attachments_by_ids(
            clean_ids,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            allow_admin_read=allow_admin_read or is_admin,
            enforce_scope=enforce_scope,
        )

    def bind_to_session(
        self,
        attachment_ids: Sequence[str],
        session_id: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> None:
        clean_ids = [str(x).strip() for x in (attachment_ids or []) if str(x or "").strip()]
        if clean_ids and session_id:
            self.catalog.bind_chat_attachments_to_session(
                clean_ids,
                session_id,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
