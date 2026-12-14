"""İstanbulzemin AI — Mail Ekleri, Google Drive Bağlantı İnceleme, Belge Üretimi ve İmza Görseli Servisi."""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import mimetypes
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from docx import Document
from docx.shared import Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from models.schemas import ConfidentialityLevel, FileHealthStatus
from services.pdf_export_service import PdfExportService, sanitize_pdf_filename
from services.web_search_service import is_safe_public_url

_MAX_LINK_DOWNLOAD_BYTES = 15 * 1024 * 1024
_MAX_DRAFT_UPLOAD_BYTES = 15 * 1024 * 1024
_MAX_SIGNATURE_IMAGE_BYTES = 2 * 1024 * 1024

_SIGNATURE_MIME_BY_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
)

_EXT_TO_MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

_DIRECT_DOC_EXTENSIONS = (".pdf", ".docx", ".xlsx", ".csv", ".txt")
_EXTRACTABLE_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


def sanitize_mail_filename(raw_name: str, default_ext: str = "") -> str:
    base = Path(str(raw_name or "").replace("\\", "/")).name.strip()
    if not base:
        base = "ek_dosya"
    stem = Path(base).stem
    ext = Path(base).suffix.lower() or default_ext
    stem_clean = re.sub(r"[^A-Za-z0-9çğıöşüÇĞİÖŞÜ._ -]+", "_", stem).strip(" ._")
    if not stem_clean:
        stem_clean = "ek_dosya"
    stem_clean = re.sub(r"\s+", "_", stem_clean)[:90]
    ext_clean = re.sub(r"[^.a-z0-9]+", "", ext)[:12]
    return f"{stem_clean}{ext_clean}"


def detect_signature_image_type(raw_bytes: bytes) -> tuple[str, str]:
    if not raw_bytes:
        raise ValueError("İmza görseli boş olamaz.")
    if len(raw_bytes) > _MAX_SIGNATURE_IMAGE_BYTES:
        raise ValueError("İmza görseli en fazla 2 MB olabilir.")
    for magic, mime, ext in _SIGNATURE_MIME_BY_MAGIC:
        if raw_bytes.startswith(magic):
            return mime, ext
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ValueError("Yalnızca PNG, JPEG, WEBP veya GIF formatında imza görseli yüklenebilir.")


def resolve_mail_assets_dir(catalog: Any) -> Path:
    db_path = str(getattr(catalog, "db_path", "") or "").strip()
    if db_path and db_path != ":memory:":
        root = Path(db_path).resolve().parent / "mail_assets"
    else:
        tag = hashlib.sha1(f"{id(catalog)}".encode("utf-8")).hexdigest()[:12]
        root = Path(tempfile.gettempdir()) / f"iz_mail_assets_{tag}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_under_dir(base_dir: Path, target_path: Path) -> Optional[Path]:
    try:
        resolved_base = base_dir.resolve()
        resolved_target = target_path.resolve()
        resolved_target.relative_to(resolved_base)
        return resolved_target
    except Exception:
        return None


def classify_mail_url(url: str) -> Optional[dict[str, Any]]:
    raw = str(url or "").strip()
    if not raw.lower().startswith(("http://", "https://")):
        return None
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    qs = parse_qs(parsed.query or "")

    if host in {"drive.google.com", "www.drive.google.com"}:
        m_folder = re.search(r"/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]{8,})", path)
        if m_folder:
            fid = m_folder.group(1)
            return {
                "url": raw,
                "kind": "google_drive_folder",
                "file_id": fid,
                "download_url": raw,
                "default_ext": "",
            }
        m_file = re.search(r"/file/d/([A-Za-z0-9_-]{8,})", path)
        if m_file:
            fid = m_file.group(1)
            return {
                "url": raw,
                "kind": "google_drive_file",
                "file_id": fid,
                "download_url": f"https://drive.google.com/uc?export=download&id={fid}",
                "default_ext": "",
            }
        fid = (qs.get("id") or [""])[0].strip()
        if fid and re.fullmatch(r"[A-Za-z0-9_-]{8,}", fid):
            return {
                "url": raw,
                "kind": "google_drive_file",
                "file_id": fid,
                "download_url": f"https://drive.google.com/uc?export=download&id={fid}",
                "default_ext": "",
            }

    if host in {"docs.google.com", "www.docs.google.com"}:
        m_doc = re.search(r"/document/(?:u/\d+/)?d/([A-Za-z0-9_-]{8,})", path)
        if m_doc:
            fid = m_doc.group(1)
            return {
                "url": raw,
                "kind": "google_doc",
                "file_id": fid,
                "download_url": f"https://docs.google.com/document/d/{fid}/export?format=docx",
                "fallback_download_url": f"https://docs.google.com/document/d/{fid}/export?format=pdf",
                "default_ext": ".docx",
            }
        m_sheet = re.search(r"/spreadsheets/(?:u/\d+/)?d/([A-Za-z0-9_-]{8,})", path)
        if m_sheet:
            fid = m_sheet.group(1)
            return {
                "url": raw,
                "kind": "google_sheet",
                "file_id": fid,
                "download_url": f"https://docs.google.com/spreadsheets/d/{fid}/export?format=xlsx",
                "fallback_download_url": f"https://docs.google.com/spreadsheets/d/{fid}/export?format=csv",
                "default_ext": ".xlsx",
            }
        m_slides = re.search(r"/presentation/(?:u/\d+/)?d/([A-Za-z0-9_-]{8,})", path)
        if m_slides:
            fid = m_slides.group(1)
            return {
                "url": raw,
                "kind": "google_slides",
                "file_id": fid,
                "download_url": f"https://docs.google.com/presentation/d/{fid}/export?format=pdf",
                "default_ext": ".pdf",
            }

    low_path = path.lower()
    for ext in _DIRECT_DOC_EXTENSIONS:
        if low_path.endswith(ext):
            return {
                "url": raw,
                "kind": "direct_document",
                "file_id": "",
                "download_url": raw,
                "default_ext": ext,
            }
    return None


def extract_candidate_mail_urls(body_text: str, headers_obj: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    raw_urls: list[str] = []
    if isinstance(headers_obj, dict):
        ext_list = headers_obj.get("extracted_urls")
        if isinstance(ext_list, list):
            for u in ext_list:
                if isinstance(u, str) and u.strip():
                    raw_urls.append(u.strip())
    for m in re.findall(r"https?://[^\s<>\"'\]\)]+", str(body_text or ""), flags=re.IGNORECASE):
        raw_urls.append(m.rstrip(").,;]>'\""))

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for u in raw_urls:
        info = classify_mail_url(u)
        if not info:
            continue
        dedup_key = f"{info['kind']}:{info.get('file_id') or info['url']}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        out.append(info)
        if len(out) >= 8:
            break
    return out


def _filename_from_content_disposition(hdr: str) -> str:
    raw = str(hdr or "")
    m_star = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)", raw)
    if m_star:
        return unquote(m_star.group(1).strip().strip('"'))
    m_std = re.search(r'filename\s*=\s*"([^"]+)"', raw) or re.search(r"filename\s*=\s*([^;\r\n]+)", raw)
    if m_std:
        return m_std.group(1).strip().strip('"')
    return ""


def _looks_like_google_login_html(raw_bytes: bytes, final_url: str, content_type: str) -> bool:
    low_url = str(final_url or "").lower()
    if "accounts.google.com" in low_url or "servicelogin" in low_url:
        return True
    low_ct = str(content_type or "").lower()
    if "text/html" not in low_ct and not raw_bytes.lstrip().lower().startswith((b"<!doctype html", b"<html")):
        return False
    text = raw_bytes[:12000].decode("utf-8", errors="ignore").lower()
    return any(
        marker in text
        for marker in (
            "accounts.google.com",
            "sign in - google",
            "oturum açın",
            "erişim izni isteyin",
            "you need access",
            "request access",
            "sorry, the file you have requested does not exist",
        )
    )


def _extract_drive_confirm_url(raw_bytes: bytes, current_url: str) -> Optional[str]:
    text = raw_bytes[:24000].decode("utf-8", errors="ignore")
    if "download-form" not in text and "confirm=" not in text:
        return None
    m_action = re.search(r'<form[^>]+id=["\']download-form["\'][^>]+action=["\']([^"\']+)["\']', text, flags=re.I)
    action_url = html_lib.unescape(m_action.group(1)) if m_action else current_url
    hidden_params: list[str] = []
    for inp in re.finditer(r'<input[^>]+type=["\']hidden["\'][^>]*>', text, flags=re.I):
        tag = inp.group(0)
        n_m = re.search(r'name=["\']([^"\']+)["\']', tag, flags=re.I)
        v_m = re.search(r'value=["\']([^"\']*)["\']', tag, flags=re.I)
        if n_m:
            hidden_params.append(f"{n_m.group(1)}={v_m.group(1) if v_m else ''}")
    if hidden_params:
        sep = "&" if "?" in action_url else "?"
        return f"{action_url}{sep}{'&'.join(hidden_params)}"
    m_conf = re.search(r'confirm=([0-9A-Za-z_-]+)', text)
    if m_conf:
        sep = "&" if "?" in current_url else "?"
        return f"{current_url}{sep}confirm={m_conf.group(1)}"
    return None


def _parse_markdown_tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    tables: list[tuple[list[str], list[list[str]]]] = []
    lines = [ln.rstrip() for ln in str(text or "").splitlines()]
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if ln.startswith("|") and "|" in ln[1:]:
            block: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            if len(block) >= 2:
                def _cells(row_str: str) -> list[str]:
                    parts = row_str.strip("|").split("|")
                    return [c.strip() for c in parts]
                headers = _cells(block[0])
                sep_idx = 1 if re.fullmatch(r"[\s|:-]+", block[1]) else -1
                data_start = 2 if sep_idx == 1 else 1
                rows = [_cells(r) for r in block[data_start:]]
                if headers and rows:
                    tables.append((headers, rows))
            continue
        i += 1
    return tables


def build_email_body_with_signature(
    body_text: str,
    *,
    signature_block: str = "",
    signature_image_bytes: Optional[bytes] = None,
    signature_image_mime: str = "",
    signature_image_name: str = "",
    include_signature: bool = True,
    append_text_signature: bool = False,
) -> tuple[str, str, list[dict[str, Any]]]:
    """Düz metin + HTML gövde ve inline CID imza görselini oluşturur."""
    clean_body = str(body_text or "").rstrip()
    clean_sig = str(signature_block or "").strip()

    eff_plain = clean_body
    if include_signature and append_text_signature and clean_sig:
        body_tail_norm = re.sub(r"\s+", " ", clean_body[-max(len(clean_sig) * 2, 120):]).lower()
        sig_norm = re.sub(r"\s+", " ", clean_sig).lower()
        if sig_norm and sig_norm not in body_tail_norm:
            eff_plain = f"{clean_body}\n\n{clean_sig}" if clean_body else clean_sig

    has_sig_img = bool(include_signature and signature_image_bytes)
    inline_images: list[dict[str, Any]] = []
    cid = "iz-mail-signature"

    # Eğer düz HTML gövde gerekliyse (imza görseli varsa veya kurumsal imza istenmişse)
    paragraphs = [p for p in re.split(r"\n{2,}", eff_plain) if p.strip()]
    html_blocks: list[str] = []
    for p in paragraphs:
        escaped_lines = "<br>".join(html_lib.escape(line) for line in p.splitlines())
        html_blocks.append(f'<p style="margin:0 0 12px 0;line-height:1.55;">{escaped_lines}</p>')
    if not html_blocks:
        html_blocks.append('<p style="margin:0 0 12px 0;line-height:1.55;"></p>')

    if has_sig_img and signature_image_bytes is not None:
        mime = str(signature_image_mime or "image/png").strip().lower() or "image/png"
        fname = sanitize_mail_filename(signature_image_name or "imza.png", ".png")
        inline_images.append(
            {
                "cid": cid,
                "content": bytes(signature_image_bytes),
                "mime_type": mime,
                "filename": fname,
            }
        )
        alt_txt = html_lib.escape(clean_sig.splitlines()[0] if clean_sig else "İmza")
        html_blocks.append(
            f'<div style="margin-top:14px;"><img src="cid:{cid}" alt="{alt_txt}" '
            f'style="max-width:360px;max-height:180px;height:auto;display:block;border:0;"></div>'
        )

    body_html = (
        '<div style="font-family:Segoe UI,Arial,Helvetica,sans-serif;font-size:14px;color:#1b2430;">'
        + "".join(html_blocks)
        + "</div>"
    )
    return eff_plain, body_html, inline_images


class MailAttachmentDriveService:
    """Gelen mail eklerini/Drive linklerini okur; taslak için dosya üretir, ekler ve imza görsellerini yönetir."""

    def __init__(
        self,
        engine: Any,
        *,
        http_client_factory: Optional[Callable[[], httpx.Client]] = None,
        ocr_fn: Optional[Callable[[Path], str]] = None,
    ) -> None:
        self.engine = engine
        self.catalog = engine.catalog
        self._http_client_factory = http_client_factory
        self._ocr_fn = ocr_fn
        self.assets_dir = resolve_mail_assets_dir(self.catalog)
        self.signatures_dir = self.assets_dir / "signatures"
        self.draft_attachments_dir = self.assets_dir / "draft_attachments"
        self.signatures_dir.mkdir(parents=True, exist_ok=True)
        self.draft_attachments_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # İmza Görseli Yönetimi
    # ------------------------------------------------------------------

    def save_signature_image(
        self,
        account_id: str,
        *,
        file_name: str,
        raw_bytes: bytes,
    ) -> dict[str, Any]:
        mime, ext = detect_signature_image_type(raw_bytes)
        safe_name = sanitize_mail_filename(file_name or f"imza{ext}", ext)
        if not safe_name.lower().endswith(ext):
            safe_name = f"{Path(safe_name).stem}{ext}"
        acc_dir = self.signatures_dir / re.sub(r"[^A-Za-z0-9_-]", "_", str(account_id))
        acc_dir.mkdir(parents=True, exist_ok=True)
        for old_f in acc_dir.glob("*"):
            if old_f.is_file():
                try:
                    old_f.unlink()
                except OSError:
                    pass
        target = acc_dir / f"signature_{uuid.uuid4().hex[:8]}{ext}"
        target.write_bytes(raw_bytes)
        rel_path = str(target.relative_to(self.assets_dir)).replace("\\", "/")
        return {
            "signature_image_path": rel_path,
            "signature_image_mime": mime,
            "signature_image_name": safe_name,
        }

    def read_signature_image(self, rel_path: str) -> Optional[Path]:
        clean = str(rel_path or "").strip()
        if not clean:
            return None
        candidate = _safe_under_dir(self.assets_dir, self.assets_dir / clean)
        if candidate and candidate.is_file():
            return candidate
        return None

    def delete_signature_image(self, account_id: str, rel_path: str = "") -> None:
        if rel_path:
            p = self.read_signature_image(rel_path)
            if p and p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
        acc_dir = self.signatures_dir / re.sub(r"[^A-Za-z0-9_-]", "_", str(account_id))
        if acc_dir.is_dir():
            for f in acc_dir.glob("*"):
                if f.is_file():
                    try:
                        f.unlink()
                    except OSError:
                        pass

    # ------------------------------------------------------------------
    # Google Drive & Harici Bağlantı İnceleme
    # ------------------------------------------------------------------

    def _new_http_client(self) -> httpx.Client:
        if self._http_client_factory is not None:
            return self._http_client_factory()
        return httpx.Client(
            timeout=20.0,
            follow_redirects=False,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                )
            },
        )

    def _safe_http_get(
        self,
        url: str,
        *,
        bearer_token: str = "",
        max_bytes: int = _MAX_LINK_DOWNLOAD_BYTES,
    ) -> tuple[int, str, dict[str, str], bytes]:
        cur_url = str(url or "").strip()
        headers: dict[str, str] = {}
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"

        with self._new_http_client() as client:
            for _hop in range(6):
                if not is_safe_public_url(cur_url):
                    raise ValueError("Bağlantı güvenlik doğrulamasından geçemedi (yalnızca herkese açık HTTP/HTTPS).")
                resp = client.get(cur_url, headers=headers)
                if resp.status_code in {301, 302, 303, 307, 308}:
                    loc = str(resp.headers.get("location") or "").strip()
                    if not loc:
                        break
                    next_url = urljoin(cur_url, loc)
                    # Authorization başlığını yalnızca Google alan adlarında koru
                    if headers.get("Authorization") and not (urlparse(next_url).hostname or "").lower().endswith("google.com") and not (urlparse(next_url).hostname or "").lower().endswith("googleapis.com"):
                        headers.pop("Authorization", None)
                    cur_url = next_url
                    continue
                content = bytes(resp.content or b"")
                if len(content) > max_bytes:
                    raise ValueError("Bağlantıdaki dosya 15 MB inceleme sınırını aşıyor.")
                norm_hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                return int(resp.status_code), str(resp.url or cur_url), norm_hdrs, content
        raise RuntimeError("Çok fazla yönlendirme nedeniyle bağlantı açılamadı.")

    def _extract_text_from_bytes(self, raw_bytes: bytes, *, filename: str, default_ext: str = "") -> tuple[str, str]:
        ext = (Path(filename).suffix.lower() or default_ext or ".txt").lower()
        if ext not in _EXTRACTABLE_EXTENSIONS:
            return "", ext
        with tempfile.TemporaryDirectory(prefix="iz_mail_link_") as tmp_dir:
            path = Path(tmp_dir) / f"item{ext}"
            path.write_bytes(raw_bytes)
            text = ""
            if ext in _IMAGE_EXTENSIONS and self._ocr_fn is not None:
                try:
                    text = str(self._ocr_fn(path) or "").strip()
                except Exception:
                    text = ""
            if not text:
                try:
                    res = self.engine.structure_service.extract_structured(path)
                    if res.health_status == FileHealthStatus.HEALTHY or (
                        ext in _IMAGE_EXTENSIONS and res.extraction_strategy == "docling_image_ocr"
                    ):
                        text = "\n".join(c.text for c in res.chunks if c.text).strip()
                except Exception:
                    text = ""
            if not text and ext in {".txt", ".csv"}:
                try:
                    text = raw_bytes.decode("utf-8", errors="replace").strip()
                except Exception:
                    text = ""
        if len(text) > 10000:
            text = text[:10000].rstrip() + "\n…[kırpıldı]"
        return text, ext

    def inspect_link_item(
        self,
        link_info: dict[str, Any],
        *,
        google_oauth_token: str = "",
    ) -> dict[str, Any]:
        kind = str(link_info.get("kind") or "external")
        url = str(link_info.get("url") or "")
        fid = str(link_info.get("file_id") or "")
        download_url = str(link_info.get("download_url") or url)
        default_ext = str(link_info.get("default_ext") or "")

        if kind == "google_drive_folder":
            try:
                status, final_url, hdrs, content = self._safe_http_get(download_url)
                ctype = hdrs.get("content-type", "")
                if status in {401, 403} or _looks_like_google_login_html(content, final_url, ctype):
                    return {
                        "url": url,
                        "kind": kind,
                        "file_id": fid,
                        "title": "Google Drive Klasörü",
                        "status": "requires_auth",
                        "summary": "Klasör özel/paylaşıma kapalı görünüyor; erişim izni gerekiyor.",
                        "excerpt": "",
                    }
                html_txt = content.decode("utf-8", errors="ignore")
                m_title = re.search(r"<title>(.*?)</title>", html_txt, flags=re.I | re.S)
                title = html_lib.unescape(re.sub(r"\s*-\s*Google Drive\s*$", "", (m_title.group(1) if m_title else "").strip())) or "Google Drive Klasörü"
                return {
                    "url": url,
                    "kind": kind,
                    "file_id": fid,
                    "title": title[:160],
                    "status": "folder_link",
                    "summary": f"Herkese açık Google Drive klasör bağlantısı tespit edildi ({title[:80]}).",
                    "excerpt": "",
                }
            except Exception as exc:
                return {
                    "url": url,
                    "kind": kind,
                    "file_id": fid,
                    "title": "Google Drive Klasörü",
                    "status": "error",
                    "summary": f"Klasör bağlantısı okunamadı: {str(exc)[:180]}",
                    "excerpt": "",
                }

        candidate_urls = [download_url]
        if link_info.get("fallback_download_url"):
            candidate_urls.append(str(link_info["fallback_download_url"]))

        last_err = ""
        for idx, target_url in enumerate(candidate_urls):
            try:
                status, final_url, hdrs, content = self._safe_http_get(target_url)
                ctype = hdrs.get("content-type", "").split(";", 1)[0].strip().lower()
                if status in {401, 403} and google_oauth_token and fid:
                    # Opsiyonel olarak aynı Google hesabında Drive API izni varsa dene
                    api_url = (
                        f"https://www.googleapis.com/drive/v3/files/{fid}?alt=media"
                        if kind == "google_drive_file"
                        else target_url
                    )
                    status, final_url, hdrs, content = self._safe_http_get(
                        api_url,
                        bearer_token=google_oauth_token,
                    )
                    ctype = hdrs.get("content-type", "").split(";", 1)[0].strip().lower()

                if status in {401, 403} or _looks_like_google_login_html(content, final_url, ctype):
                    return {
                        "url": url,
                        "kind": kind,
                        "file_id": fid,
                        "title": f"Drive Dosyası ({fid})" if fid else url,
                        "status": "requires_auth",
                        "summary": "Erişim izni gerekiyor (özel Google Drive/Docs bağlantısı).",
                        "excerpt": "",
                    }

                if kind == "google_drive_file" and "text/html" in ctype:
                    confirm_url = _extract_drive_confirm_url(content, final_url)
                    if confirm_url:
                        status, final_url, hdrs, content = self._safe_http_get(confirm_url)
                        ctype = hdrs.get("content-type", "").split(";", 1)[0].strip().lower()

                if status >= 400:
                    last_err = f"HTTP {status}"
                    continue

                if "text/html" in ctype:
                    if idx + 1 < len(candidate_urls):
                        continue
                    return {
                        "url": url,
                        "kind": kind,
                        "file_id": fid,
                        "title": f"Drive Bağlantısı ({fid})" if fid else url,
                        "status": "requires_auth" if _looks_like_google_login_html(content, final_url, ctype) else "error",
                        "summary": "Bağlantı indirilebilir bir belge yerine web sayfası döndürdü.",
                        "excerpt": "",
                    }

                fname = _filename_from_content_disposition(hdrs.get("content-disposition", ""))
                if not fname:
                    guessed_ext = mimetypes.guess_extension(ctype) or default_ext or ".bin"
                    if guessed_ext == ".jpe":
                        guessed_ext = ".jpg"
                    fname = f"{kind}_{fid or 'belge'}{guessed_ext}"
                eff_ext = Path(fname).suffix.lower() or mimetypes.guess_extension(ctype) or default_ext
                extracted, used_ext = self._extract_text_from_bytes(content, filename=fname, default_ext=eff_ext)
                if not extracted:
                    return {
                        "url": url,
                        "kind": kind,
                        "file_id": fid,
                        "title": fname,
                        "status": "error",
                        "content_type": ctype,
                        "size_bytes": len(content),
                        "summary": f"Dosya indirildi ({fname}) ancak metin içeriği çıkarılamadı.",
                        "excerpt": "",
                    }
                snippet = " ".join(extracted.split())[:280]
                return {
                    "url": url,
                    "kind": kind,
                    "file_id": fid,
                    "title": fname,
                    "status": "ok",
                    "content_type": ctype or _EXT_TO_MIME.get(used_ext, "application/octet-stream"),
                    "size_bytes": len(content),
                    "summary": f"{fname} ({len(content)} bayt) okundu: {snippet[:140]}",
                    "excerpt": extracted,
                }
            except Exception as exc:
                last_err = str(exc)
        return {
            "url": url,
            "kind": kind,
            "file_id": fid,
            "title": f"Drive Bağlantısı ({fid})" if fid else url,
            "status": "error",
            "summary": f"Bağlantı okunamadı: {last_err[:180] or 'Bilinmeyen hata'}",
            "excerpt": "",
        }

    def inspect_message_links(
        self,
        incoming: dict[str, Any],
        *,
        google_oauth_token: str = "",
    ) -> list[dict[str, Any]]:
        try:
            headers_obj = json.loads(incoming.get("headers_json") or "{}")
            if not isinstance(headers_obj, dict):
                headers_obj = {}
        except Exception:
            headers_obj = {}
        candidates = extract_candidate_mail_urls(str(incoming.get("body_text") or ""), headers_obj)
        results: list[dict[str, Any]] = []
        for item in candidates:
            results.append(self.inspect_link_item(item, google_oauth_token=google_oauth_token))
        return results

    # ------------------------------------------------------------------
    # Taslak Ek Dosya Yönetimi & Üretimi
    # ------------------------------------------------------------------

    def _draft_dir(self, draft_id: str) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(draft_id or "draft"))
        d = self.draft_attachments_dir / safe_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def resolve_attachment_path(self, rel_path: str) -> Optional[Path]:
        clean = str(rel_path or "").strip()
        if not clean:
            return None
        candidate = _safe_under_dir(self.assets_dir, self.assets_dir / clean)
        if candidate and candidate.is_file():
            return candidate
        return None

    def delete_attachment_file(self, rel_path: str) -> None:
        p = self.resolve_attachment_path(rel_path)
        if p and p.is_file():
            try:
                p.unlink()
            except OSError:
                pass

    def delete_draft_directory(self, draft_id: str) -> None:
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(draft_id or ""))
        if not safe_id:
            return
        d = _safe_under_dir(self.draft_attachments_dir, self.draft_attachments_dir / safe_id)
        if d and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)

    def save_uploaded_draft_attachment(
        self,
        draft_id: str,
        *,
        file_name: str,
        raw_bytes: bytes,
        mime_type: Optional[str] = None,
        source: str = "upload",
        reason: str = "",
        doc_id: Optional[int] = None,
        confidentiality: str = "internal",
    ) -> dict[str, Any]:
        if not raw_bytes:
            raise ValueError("Ek dosya içeriği boş olamaz.")
        if len(raw_bytes) > _MAX_DRAFT_UPLOAD_BYTES:
            raise ValueError("Ek dosya boyutu 15 MB sınırını aşıyor.")
        safe_name = sanitize_mail_filename(file_name)
        ext = Path(safe_name).suffix.lower()
        eff_mime = str(mime_type or "").split(";", 1)[0].strip().lower()
        if not eff_mime or eff_mime == "application/octet-stream":
            eff_mime = _EXT_TO_MIME.get(ext) or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"

        att_id = f"att_{uuid.uuid4().hex[:12]}"
        d_dir = self._draft_dir(draft_id)
        stored_path = d_dir / f"{att_id}_{safe_name}"
        stored_path.write_bytes(raw_bytes)
        rel_path = str(stored_path.relative_to(self.assets_dir)).replace("\\", "/")
        return {
            "id": att_id,
            "filename": safe_name,
            "mime_type": eff_mime,
            "size_bytes": len(raw_bytes),
            "source": source,
            "reason": str(reason or "").strip()[:300],
            "doc_id": int(doc_id) if doc_id is not None else None,
            "confidentiality": str(confidentiality or "internal").lower(),
            "requires_review": str(confidentiality or "").lower() == ConfidentialityLevel.CONFIDENTIAL.value,
            "rel_path": rel_path,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }

    def attach_archive_document(
        self,
        draft_id: str,
        *,
        doc_id: int,
        external_filename: Optional[str] = None,
        reason: str = "",
    ) -> dict[str, Any]:
        doc = self.catalog.get_document_by_id(int(doc_id))
        if not doc or doc.get("is_deleted"):
            raise LookupError("Arşiv belgesi bulunamadı.")
        src_path = Path(str(doc.get("file_path") or ""))
        if not src_path.is_file():
            raise LookupError("Arşiv belgesinin dosyası diskte bulunamadı.")
        raw_bytes = src_path.read_bytes()
        orig_ext = src_path.suffix.lower()
        chosen_name = str(external_filename or "").strip()
        if not chosen_name:
            chosen_name = str(doc.get("file_name") or f"belge_{doc_id}{orig_ext}")
        elif orig_ext and not chosen_name.lower().endswith(orig_ext):
            chosen_name = f"{chosen_name}{orig_ext}"
        conf = str(doc.get("confidentiality") or "internal").lower()
        return self.save_uploaded_draft_attachment(
            draft_id,
            file_name=chosen_name,
            raw_bytes=raw_bytes,
            mime_type=_EXT_TO_MIME.get(orig_ext),
            source="archive",
            reason=reason or "İlgili arşiv belgesi ek olarak seçildi.",
            doc_id=int(doc_id),
            confidentiality=conf,
        )

    def generate_draft_file(
        self,
        draft_id: str,
        *,
        file_type: str,
        title: str,
        filename: Optional[str] = None,
        content_markdown: str = "",
        headers: Optional[Sequence[str]] = None,
        rows: Optional[Sequence[Sequence[Any]]] = None,
        reason: str = "",
    ) -> dict[str, Any]:
        ftype = str(file_type or "pdf").strip().lower().lstrip(".")
        if ftype not in {"pdf", "docx", "xlsx"}:
            raise ValueError("Yalnızca pdf, docx veya xlsx dosya türü üretilebilir.")

        clean_title = " ".join(str(title or "İstanbulzemin Belgesi").split()).strip()[:160]
        base_slug = sanitize_pdf_filename(Path(filename).stem if filename else clean_title) or "istanbulzemin_belge"
        target_filename = f"{base_slug}.{ftype}"
        d_dir = self._draft_dir(draft_id)

        if ftype == "pdf":
            md_body = str(content_markdown or "").strip() or f"# {clean_title}\n\nBilgi notu oluşturulmuştur."
            pdf_svc = PdfExportService(export_dir=d_dir, desktop_dir=d_dir)
            res = pdf_svc.export_markdown_to_pdf(
                title=clean_title,
                markdown_text=md_body,
                save_to_desktop=False,
                corporate_template=True,
                include_sources=False,
                file_name=base_slug,
            )
            generated_path = Path(str(res.get("file_path") or ""))
            if not generated_path.is_file():
                raise RuntimeError("PDF dosyası üretilemedi.")
            raw_bytes = generated_path.read_bytes()
            try:
                generated_path.unlink()
            except OSError:
                pass
            return self.save_uploaded_draft_attachment(
                draft_id,
                file_name=target_filename,
                raw_bytes=raw_bytes,
                mime_type="application/pdf",
                source="ai_generated",
                reason=reason or "Yapay zeka tarafından kurumsal PDF oluşturuldu.",
            )

        if ftype == "docx":
            raw_bytes = self._build_docx_bytes(clean_title, content_markdown, headers=headers, rows=rows)
            return self.save_uploaded_draft_attachment(
                draft_id,
                file_name=target_filename,
                raw_bytes=raw_bytes,
                mime_type=_EXT_TO_MIME[".docx"],
                source="ai_generated",
                reason=reason or "Yapay zeka tarafından Word (DOCX) belgesi oluşturuldu.",
            )

        raw_bytes = self._build_xlsx_bytes(clean_title, content_markdown, headers=headers, rows=rows)
        return self.save_uploaded_draft_attachment(
            draft_id,
            file_name=target_filename,
            raw_bytes=raw_bytes,
            mime_type=_EXT_TO_MIME[".xlsx"],
            source="ai_generated",
            reason=reason or "Yapay zeka tarafından Excel (XLSX) tablosu oluşturuldu.",
        )

    @staticmethod
    def _build_docx_bytes(
        title: str,
        content_markdown: str,
        *,
        headers: Optional[Sequence[str]] = None,
        rows: Optional[Sequence[Sequence[Any]]] = None,
    ) -> bytes:
        from io import BytesIO

        doc = Document()
        brand_p = doc.add_paragraph()
        brand_run = brand_p.add_run("İSTANBULZEMİN MÜHENDİSLİK İNŞ. SAN. VE TİC. A.Ş.")
        brand_run.bold = True
        brand_run.font.size = Pt(10)
        brand_run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x78)

        h = doc.add_heading(title, level=1)
        for run in h.runs:
            run.font.color.rgb = RGBColor(0x16, 0x24, 0x36)

        date_p = doc.add_paragraph()
        date_r = date_p.add_run(f"Tarih: {datetime.now().strftime('%d.%m.%Y')}")
        date_r.font.size = Pt(9.5)
        date_r.font.color.rgb = RGBColor(0x5A, 0x67, 0x78)

        lines = str(content_markdown or "").splitlines()
        i = 0
        while i < len(lines):
            ln = lines[i].rstrip()
            stripped = ln.strip()
            if not stripped:
                i += 1
                continue
            if stripped.startswith("|") and "|" in stripped[1:]:
                block: list[str] = []
                while i < len(lines) and lines[i].strip().startswith("|"):
                    block.append(lines[i].strip())
                    i += 1
                parsed = _parse_markdown_tables("\n".join(block))
                if parsed:
                    t_hdrs, t_rows = parsed[0]
                    tbl = doc.add_table(rows=1 + len(t_rows), cols=len(t_hdrs))
                    tbl.style = "Table Grid"
                    for c_idx, h_val in enumerate(t_hdrs):
                        cell = tbl.rows[0].cells[c_idx]
                        cell.text = str(h_val)
                        for p in cell.paragraphs:
                            for r in p.runs:
                                r.bold = True
                    for r_idx, row_vals in enumerate(t_rows, start=1):
                        for c_idx in range(len(t_hdrs)):
                            val = row_vals[c_idx] if c_idx < len(row_vals) else ""
                            tbl.rows[r_idx].cells[c_idx].text = str(val)
                continue
            if stripped.startswith("### "):
                doc.add_heading(stripped[4:].strip(), level=3)
            elif stripped.startswith("## "):
                doc.add_heading(stripped[3:].strip(), level=2)
            elif stripped.startswith("# "):
                if stripped[2:].strip().lower() != title.lower():
                    doc.add_heading(stripped[2:].strip(), level=1)
            elif re.match(r"^[-*•]\s+", stripped):
                doc.add_paragraph(re.sub(r"^[-*•]\s+", "", stripped), style="List Bullet")
            else:
                clean_line = re.sub(r"\*\*(.+?)\*\*", r"\1", stripped)
                doc.add_paragraph(clean_line)
            i += 1

        if headers and rows:
            t_hdrs = [str(x) for x in headers]
            tbl = doc.add_table(rows=1 + len(rows), cols=len(t_hdrs))
            tbl.style = "Table Grid"
            for c_idx, h_val in enumerate(t_hdrs):
                cell = tbl.rows[0].cells[c_idx]
                cell.text = h_val
                for p in cell.paragraphs:
                    for r in p.runs:
                        r.bold = True
            for r_idx, row_vals in enumerate(rows, start=1):
                for c_idx in range(len(t_hdrs)):
                    val = row_vals[c_idx] if c_idx < len(row_vals) else ""
                    tbl.rows[r_idx].cells[c_idx].text = str(val)

        buf = BytesIO()
        doc.save(buf)
        return buf.getvalue()

    @staticmethod
    def _build_xlsx_bytes(
        title: str,
        content_markdown: str,
        *,
        headers: Optional[Sequence[str]] = None,
        rows: Optional[Sequence[Sequence[Any]]] = None,
    ) -> bytes:
        from io import BytesIO

        wb = Workbook()
        ws = wb.active
        ws.title = "İstanbulzemin"[:31]

        t_headers = [str(x) for x in (headers or [])]
        t_rows = [list(r) for r in (rows or [])]

        if not t_headers or not t_rows:
            parsed_tables = _parse_markdown_tables(content_markdown)
            if parsed_tables:
                t_headers, t_rows = parsed_tables[0]
            else:
                t_headers = ["Başlık", "Açıklama"]
                content_lines = [
                    re.sub(r"^[#>*\-•\s]+", "", ln).strip()
                    for ln in str(content_markdown or "").splitlines()
                    if ln.strip()
                ]
                t_rows = [[title if idx == 0 else f"Kalem {idx + 1}", ln] for idx, ln in enumerate(content_lines[:40])] or [[title, "Detay"]]

        ws["A1"] = title
        ws["A1"].font = Font(bold=True, size=13, color="1F4E78")
        ws["A2"] = f"İstanbulzemin AI · {datetime.now().strftime('%d.%m.%Y %H:%M')}"
        ws["A2"].font = Font(size=9, italic=True, color="5A6778")

        hdr_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        hdr_font = Font(bold=True, color="FFFFFF", size=10)
        thin_side = Side(style="thin", color="D0D7DE")
        cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        start_row = 4
        for col_idx, h_txt in enumerate(t_headers, start=1):
            c = ws.cell(row=start_row, column=col_idx, value=str(h_txt))
            c.fill = hdr_fill
            c.font = hdr_font
            c.border = cell_border
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        for r_offset, row_vals in enumerate(t_rows, start=1):
            r_num = start_row + r_offset
            for col_idx in range(1, len(t_headers) + 1):
                raw_val = row_vals[col_idx - 1] if col_idx - 1 < len(row_vals) else ""
                c = ws.cell(row=r_num, column=col_idx, value=raw_val)
                c.border = cell_border
                c.alignment = Alignment(vertical="center", wrap_text=True)

        for col_idx in range(1, len(t_headers) + 1):
            col_letter = get_column_letter(col_idx)
            max_len = max(
                [len(str(ws.cell(row=r, column=col_idx).value or "")) for r in range(start_row, start_row + len(t_rows) + 1)]
                or [12]
            )
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 52)

        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()
