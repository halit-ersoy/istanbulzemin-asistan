"""İstanbulzemin AI — Sohbete Dışarıdan Eklenen Dosyaların Depolama ve Metin Çıkarım Servisi."""

from __future__ import annotations

import hashlib
import mimetypes
import re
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

    def __init__(self, catalog: CatalogModel, upload_dir: Optional[Path] = None) -> None:
        self.catalog = catalog
        self.upload_dir = Path(upload_dir) if upload_dir is not None else self._resolve_upload_dir(catalog)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._extractor = ExtractorModel(chunk_size=4000, chunk_overlap=200)
        self._doc_struct: Any = None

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
    def _extract_xls_preview(saved_path: Path, raw_bytes: bytes) -> Optional[tuple[str, str, int]]:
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
                        return "healthy", "HTML/Tablo biçimli .xls önizlemesi:\n" + "\n".join(rows_out), 1
                else:
                    root_x = _etree.fromstring(raw_bytes)
                    texts = [t.strip() for t in root_x.itertext() if t and t.strip()][:300]
                    if texts:
                        return "healthy", "XML biçimli .xls önizlemesi:\n" + " | ".join(texts), 1
            except Exception:
                pass
        try:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(str(saved_path), on_demand=True)
            sheet_names = wb.sheet_names()
            lines = [f"Excel (.xls) — {len(sheet_names)} sayfa: {', '.join(sheet_names[:20])}"]
            for sname in sheet_names[:4]:
                sh = wb.sheet_by_name(sname)
                lines.append(f"\n[Sayfa: {sname} | satır={sh.nrows}, sütun={sh.ncols}]")
                for r_i in range(min(sh.nrows, 45)):
                    vals = [str(sh.cell_value(r_i, c_i) or "").strip() for c_i in range(min(sh.ncols, 16))]
                    if any(vals):
                        lines.append(" | ".join(vals))
            wb.release_resources()
            return "healthy", "\n".join(lines), len(sheet_names)
        except Exception:
            return None

    def _extract_any_file(
        self,
        saved_path: Path,
        raw_bytes: bytes,
        safe_name: str,
        ext: str,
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
            xls_res = self._extract_xls_preview(saved_path, raw_bytes)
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
            saved_path, data, safe_name, ext
        )
        if len(extracted_text) > MAX_STORED_TEXT_CHARS:
            extracted_text = (
                extracted_text[:MAX_STORED_TEXT_CHARS].rstrip()
                + f"\n\n[... İçerik uzunluğu nedeniyle ilk {MAX_STORED_TEXT_CHARS} karakter saklandı; tam dosya yolu: {saved_path}]"
            )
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
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            created_at=created_at,
        )
        return self.to_public_dto(record)

    @staticmethod
    def to_public_dto(record: dict[str, Any]) -> dict[str, Any]:
        att_id = str(record.get("attachment_id") or record.get("id") or "")
        ext = str(record.get("extension") or Path(str(record.get("file_name") or "")).suffix.lower())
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
            "created_at": str(record.get("created_at") or ""),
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
