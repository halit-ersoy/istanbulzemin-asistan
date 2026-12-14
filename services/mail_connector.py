"""İstanbulzemin AI — Çoklu E-posta Sağlayıcı Bağlayıcısı (Gmail, Google Workspace OAuth2, IMAP/SMTP).

Standart kütüphane (`imaplib`, `smtplib`, `email`, `ssl`) ve mevcut `httpx` paketi ile çalışır;
ek üçüncü parti bağımlılık gerektirmez.
"""

from __future__ import annotations

import base64
import email
import email.header
import email.utils
import html
import imaplib
import random
import re
import smtplib
import ssl
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
GOOGLE_MAIL_OAUTH_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
)

_SUBJECT_PREFIX_RE = re.compile(
    r"^(?:\s*(?:re|fw|fwd|yan|ynt|ilt|aw|sv|vs)\s*(?:\[\d+\])?\s*:\s*)+",
    flags=re.IGNORECASE,
)

_NOREPLY_LOCAL_RE = re.compile(
    r"(?:^|[._-])(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer[-_.]?daemon|"
    r"postmaster|bounce|bounces|notifications?|bildirim(?:ler)?|autoresponder|"
    r"automated|daemon|donotreply)(?:[._-]|$)",
    flags=re.IGNORECASE,
)


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        low = tag.lower()
        if low in {"script", "style", "head"}:
            self._skip_depth += 1
        elif low == "a":
            for k, v in attrs:
                if str(k or "").lower() == "href" and v:
                    href = str(v).strip()
                    if href.lower().startswith(("http://", "https://")):
                        self.links.append(href)
        elif low in {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in {"script", "style", "head"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low in {"p", "div", "tr", "li"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._parts))
        raw = re.sub(r"\r\n?", "\n", raw)
        raw = re.sub(r"[ \t]+\n", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def extract_urls_from_email_content(plain_text: str = "", raw_html: str = "", *, limit: int = 30) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()

    def _add(raw_url: str) -> None:
        clean = html.unescape(str(raw_url or "").strip()).rstrip(").,;]>'\"")
        if not clean.lower().startswith(("http://", "https://")):
            return
        if clean not in seen and len(urls) < limit:
            seen.add(clean)
            urls.append(clean)

    if raw_html:
        parser = _HTMLTextExtractor()
        try:
            parser.feed(raw_html)
            parser.close()
            for href in parser.links:
                _add(href)
        except Exception:
            pass
    for src in (plain_text or "", raw_html or ""):
        for match in re.findall(r"https?://[^\s<>\"'\]\)]+", src, flags=re.IGNORECASE):
            _add(match)
    return urls


def html_to_plain_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    parser = _HTMLTextExtractor()
    try:
        parser.feed(raw_html)
        parser.close()
        return parser.get_text()
    except Exception:
        cleaned = re.sub(r"<[^>]+>", " ", raw_html)
        return re.sub(r"\s+", " ", html.unescape(cleaned)).strip()


def decode_mime_header(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        chunks = email.header.decode_header(str(value))
        parts: list[str] = []
        for raw_part, charset in chunks:
            if isinstance(raw_part, bytes):
                enc = charset or "utf-8"
                try:
                    parts.append(raw_part.decode(enc, errors="replace"))
                except LookupError:
                    parts.append(raw_part.decode("utf-8", errors="replace"))
            else:
                parts.append(str(raw_part))
        return " ".join("".join(parts).split()).strip()
    except Exception:
        return " ".join(str(value).split()).strip()


def normalize_subject(subject: str) -> str:
    clean = _SUBJECT_PREFIX_RE.sub("", str(subject or "").strip()).strip()
    return " ".join(clean.split())


def ensure_reply_subject(subject: str) -> str:
    clean = " ".join(str(subject or "").split()).strip()
    if not clean:
        return "Re: (Konusuz)"
    if re.match(r"^(?:re|yan|ynt|aw)\s*:", clean, flags=re.IGNORECASE):
        return clean
    return f"Re: {clean}"


def _decode_part_payload(part: email.message.Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        raw = part.get_payload()
        return str(raw) if isinstance(raw, str) else ""
    charset = part.get_content_charset() or "utf-8"
    for enc in (charset, "utf-8", "windows-1254", "iso-8859-9", "latin-1"):
        try:
            return payload.decode(enc, errors="replace")
        except LookupError:
            continue
    return payload.decode("utf-8", errors="replace")


def detect_noreply_signal(
    *,
    sender_email: str,
    headers: dict[str, str],
    account_email: str = "",
) -> tuple[bool, str]:
    clean_sender = (sender_email or "").strip().lower()
    clean_acc = (account_email or "").strip().lower()
    if clean_acc and clean_sender == clean_acc:
        return True, "Hesabın kendi gönderdiği ileti."
    local_part = clean_sender.split("@", 1)[0] if "@" in clean_sender else clean_sender
    if _NOREPLY_LOCAL_RE.search(local_part):
        return True, f"Otomatik / yanıtsız gönderici adresi ({clean_sender})."

    auto_sub = (headers.get("auto-submitted") or "").strip().lower()
    if auto_sub and auto_sub != "no":
        return True, f"Auto-Submitted başlığı: {auto_sub}."

    precedence = (headers.get("precedence") or "").strip().lower()
    if precedence in {"bulk", "list", "junk", "auto_reply", "auto-reply"}:
        return True, f"Toplu / otomatik ileti başlığı (Precedence: {precedence})."

    suppress = (headers.get("x-auto-response-suppress") or "").strip().lower()
    if "all" in suppress or "oof" in suppress or "autoreply" in suppress:
        return True, "Otomatik yanıt baskılama başlığı mevcut."

    if headers.get("list-unsubscribe") and headers.get("list-id"):
        return True, "Posta listesi / bülten iletisi (List-Unsubscribe)."

    return False, ""


def iter_attachment_parts(msg):
    for part in msg.walk():
        if part.is_multipart():
            continue
        disposition = part.get_content_disposition() or ""
        content_type = part.get_content_type().lower()
        filename = decode_mime_header(part.get_filename())
        if disposition == "attachment" or (filename and content_type not in {"text/plain", "text/html"}):
            yield part, filename or "ek_dosya", content_type, disposition


def parse_raw_email(
    raw_bytes: bytes,
    *,
    external_uid: str,
    folder_role: str,
    folder_name: str = "",
    account_email: str = "",
    is_read: bool = False,
    gmail_thread_id: str = "",
) -> dict[str, Any]:
    """Ham RFC 2822 bayt dizisini yapılandırılmış e-posta sözlüğüne ayrıştırır."""
    msg = email.message_from_bytes(raw_bytes)
    subject = decode_mime_header(msg.get("Subject"))
    norm_subj = normalize_subject(subject)

    from_pairs = email.utils.getaddresses([decode_mime_header(msg.get("From"))])
    sender_name = decode_mime_header(from_pairs[0][0]) if from_pairs else ""
    sender_email = (from_pairs[0][1] or "").strip().lower() if from_pairs else ""

    to_pairs = email.utils.getaddresses([decode_mime_header(v) for v in (msg.get_all("To") or [])])
    recipient_emails = [addr.strip().lower() for _n, addr in to_pairs if addr and "@" in addr]

    cc_pairs = email.utils.getaddresses([decode_mime_header(v) for v in (msg.get_all("Cc") or [])])
    cc_emails = [addr.strip().lower() for _n, addr in cc_pairs if addr and "@" in addr]

    message_id = (msg.get("Message-ID") or "").strip()
    in_reply_to = (msg.get("In-Reply-To") or "").strip()
    references = " ".join((msg.get("References") or "").split()).strip()

    # İş parçacığı anahtarı belirleme
    ref_ids = re.findall(r"<[^>]+>", references)
    if gmail_thread_id:
        thread_key = f"gmail:{gmail_thread_id}"
    elif ref_ids:
        thread_key = f"ref:{ref_ids[0]}"
    elif in_reply_to:
        thread_key = f"ref:{in_reply_to}"
    elif norm_subj:
        thread_key = f"subj:{norm_subj.lower()}"
    elif message_id:
        thread_key = f"ref:{message_id}"
    else:
        thread_key = f"uid:{folder_role}:{external_uid}"

    # Tarih çözümü
    sent_at_dt: Optional[datetime] = None
    raw_date = msg.get("Date")
    if raw_date:
        try:
            parsed_dt = email.utils.parsedate_to_datetime(raw_date)
            if parsed_dt is not None:
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                sent_at_dt = parsed_dt.astimezone(timezone.utc)
        except Exception:
            sent_at_dt = None
    if sent_at_dt is None:
        sent_at_dt = datetime.now(timezone.utc)
    sent_at = sent_at_dt.isoformat()
    sent_at_ts = sent_at_dt.timestamp()

    # Gövde ve ekler
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []

    attachment_parts = set()
    for part, filename, content_type, disposition in iter_attachment_parts(msg):
        attachment_parts.add(id(part))
        attachments.append({
            "filename": filename,
            "content_type": content_type,
            "size_bytes": len(part.get_payload(decode=True) or b""),
            "disposition": disposition,
        })
    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart() or id(part) in attachment_parts:
                continue
            ctype = str(part.get_content_type() or "").lower()
            if ctype == "text/plain":
                txt = _decode_part_payload(part).strip()
                if txt:
                    plain_parts.append(txt)
            elif ctype == "text/html":
                htxt = _decode_part_payload(part).strip()
                if htxt:
                    html_parts.append(htxt)
    elif not attachment_parts:
        ctype = str(msg.get_content_type() or "text/plain").lower()
        if ctype == "text/html":
            html_parts.append(_decode_part_payload(msg))
        else:
            plain_parts.append(_decode_part_payload(msg))

    if plain_parts:
        body_text = "\n\n".join(plain_parts).strip()
    elif html_parts:
        body_text = html_to_plain_text("\n".join(html_parts))
    else:
        body_text = ""

    body_text = re.sub(r"\r\n?", "\n", body_text).strip()
    if len(body_text) > 32000:
        body_text = body_text[:32000].rstrip() + "\n…[kırpıldı]"
    snippet = " ".join(body_text.split())[:320]

    def _header_addr_str(hdr_name: str) -> str:
        raw_vals = [decode_mime_header(v) for v in (msg.get_all(hdr_name) or []) if v]
        if not raw_vals:
            return ""
        pairs = email.utils.getaddresses(raw_vals)
        addrs: list[str] = []
        seen_hdr: set[str] = set()
        for _n, addr in pairs:
            clean = (addr or "").strip().lower()
            if clean and "@" in clean and clean not in seen_hdr:
                seen_hdr.add(clean)
                addrs.append(clean)
        return ", ".join(addrs)

    header_subset = {
        "auto-submitted": decode_mime_header(msg.get("Auto-Submitted")),
        "precedence": decode_mime_header(msg.get("Precedence")),
        "x-auto-response-suppress": decode_mime_header(msg.get("X-Auto-Response-Suppress")),
        "list-unsubscribe": decode_mime_header(msg.get("List-Unsubscribe")),
        "list-id": decode_mime_header(msg.get("List-ID")),
        "reply-to": decode_mime_header(msg.get("Reply-To")),
        "delivered-to": _header_addr_str("Delivered-To"),
        "x-original-to": _header_addr_str("X-Original-To"),
        "x-forwarded-to": _header_addr_str("X-Forwarded-To"),
        "x-forwarded-for": _header_addr_str("X-Forwarded-For"),
        "resent-to": _header_addr_str("Resent-To"),
    }
    if gmail_thread_id:
        header_subset["gmail_thread_id"] = gmail_thread_id
    extracted_urls = extract_urls_from_email_content(body_text, "\n".join(html_parts))
    if extracted_urls:
        header_subset["extracted_urls"] = extracted_urls

    is_noreply, noreply_reason = detect_noreply_signal(
        sender_email=sender_email,
        headers=header_subset,
        account_email=account_email,
    )

    return {
        "external_uid": str(external_uid),
        "folder_role": folder_role,
        "folder_name": folder_name,
        "message_id_header": message_id,
        "in_reply_to": in_reply_to,
        "references_header": references,
        "thread_key": thread_key,
        "sender_name": sender_name,
        "sender_email": sender_email,
        "recipient_emails": recipient_emails,
        "cc_emails": cc_emails,
        "subject": subject or "(Konusuz)",
        "normalized_subject": norm_subj,
        "body_text": body_text,
        "snippet": snippet,
        "attachments": attachments,
        "headers": header_subset,
        "sent_at": sent_at,
        "sent_at_ts": float(sent_at_ts),
        "is_noreply": bool(is_noreply),
        "noreply_reason": noreply_reason,
        "is_read": bool(is_read),
    }


def resolve_effective_settings(
    provider_type: str,
    email_address: str,
    config: dict[str, Any],
    credentials: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Sağlayıcı türüne göre IMAP/SMTP veya OAuth varsayılan ayarlarını çözer."""
    ptype = str(provider_type or "imap_smtp").strip().lower()
    cfg = dict(config or {})
    creds = dict(credentials or {})
    if ptype == "gmail_app":
        cfg.setdefault("imap_host", "imap.gmail.com")
        cfg.setdefault("imap_port", 993)
        cfg.setdefault("imap_security", "ssl")
        cfg.setdefault("smtp_host", "smtp.gmail.com")
        cfg.setdefault("smtp_port", 465)
        cfg.setdefault("smtp_security", "ssl")
        cfg.setdefault("username", email_address)
    elif ptype == "imap_smtp":
        cfg.setdefault("imap_port", 993 if str(cfg.get("imap_security", "ssl")).lower() == "ssl" else 143)
        cfg.setdefault("imap_security", "ssl")
        cfg.setdefault("smtp_port", 465 if str(cfg.get("smtp_security", "ssl")).lower() == "ssl" else 587)
        cfg.setdefault("smtp_security", "ssl")
        cfg.setdefault("username", email_address)
    return cfg, creds


def _connect_imap(cfg: dict[str, Any], creds: dict[str, Any], email_address: str) -> imaplib.IMAP4:
    host = str(cfg.get("imap_host") or "").strip()
    if not host:
        raise ValueError("IMAP sunucu adresi zorunludur.")
    port = int(cfg.get("imap_port") or 993)
    security = str(cfg.get("imap_security") or "ssl").strip().lower()
    username = str(cfg.get("username") or email_address or "").strip()
    password = str(creds.get("password") or "")
    if not username or not password:
        raise ValueError("IMAP kullanıcı adı ve şifre/uygulama şifresi zorunludur.")

    ctx = ssl.create_default_context()
    if security == "ssl":
        client: imaplib.IMAP4 = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=25)
    else:
        client = imaplib.IMAP4(host, port, timeout=25)
        if security == "starttls":
            client.starttls(ssl_context=ctx)
    typ, _ = client.login(username, password)
    if typ != "OK":
        raise RuntimeError("IMAP oturum açma başarısız oldu.")
    return client


def _parse_imap_list_line(raw_line: bytes | str) -> tuple[set[str], str]:
    text = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
    m = re.match(r"^\(([^)]*)\)\s+(?:\"(?:[^\"]*)\"|NIL)\s+(.+)$", text.strip())
    if not m:
        return set(), ""
    flags = {tok.strip().lower() for tok in m.group(1).split() if tok.strip()}
    mailbox = m.group(2).strip()
    if mailbox.startswith('"') and mailbox.endswith('"') and len(mailbox) >= 2:
        mailbox = mailbox[1:-1]
    return flags, mailbox


def _discover_imap_folders(client: imaplib.IMAP4, cfg: dict[str, Any]) -> tuple[str, Optional[str]]:
    inbox_name = str(cfg.get("imap_inbox_folder") or "").strip() or "INBOX"
    sent_override = str(cfg.get("imap_sent_folder") or "").strip()
    if sent_override:
        return inbox_name, sent_override

    sent_candidates: list[str] = []
    all_boxes: list[str] = []
    try:
        typ, data = client.list()
        if typ == "OK" and data:
            for item in data:
                if not item:
                    continue
                flags, mbox = _parse_imap_list_line(item)
                if not mbox:
                    continue
                all_boxes.append(mbox)
                if "\\sent" in flags:
                    sent_candidates.insert(0, mbox)
    except Exception:
        pass

    fallback_names = [
        "[Gmail]/Sent Mail",
        "[Gmail]/Gönderilmiş Postalar",
        "Sent",
        "Sent Items",
        "Sent Messages",
        "INBOX.Sent",
        "INBOX.Sent Items",
        "Gönderilenler",
        "Gönderilmiş Öğeler",
    ]
    by_low = {b.lower(): b for b in all_boxes}
    for cand in fallback_names:
        if cand.lower() in by_low and by_low[cand.lower()] not in sent_candidates:
            sent_candidates.append(by_low[cand.lower()])
    return inbox_name, (sent_candidates[0] if sent_candidates else None)


def _quote_mailbox(name: str) -> str:
    clean = str(name or "").strip()
    if clean.startswith('"') and clean.endswith('"'):
        return clean
    if any(ch in clean for ch in (" ", "/", "[", "]", "&")):
        escaped = clean.replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def _connect_smtp(cfg: dict[str, Any], creds: dict[str, Any], email_address: str) -> smtplib.SMTP:
    host = str(cfg.get("smtp_host") or "").strip()
    if not host:
        raise ValueError("SMTP sunucu adresi zorunludur.")
    port = int(cfg.get("smtp_port") or 465)
    security = str(cfg.get("smtp_security") or "ssl").strip().lower()
    username = str(cfg.get("username") or email_address or "").strip()
    password = str(creds.get("password") or "")
    if not username or not password:
        raise ValueError("SMTP kullanıcı adı ve şifre zorunludur.")

    ctx = ssl.create_default_context()
    if security == "ssl":
        smtp_conn: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=25, context=ctx)
    else:
        smtp_conn = smtplib.SMTP(host, port, timeout=25)
        smtp_conn.ehlo()
        if security == "starttls":
            smtp_conn.starttls(context=ctx)
            smtp_conn.ehlo()
    smtp_conn.login(username, password)
    return smtp_conn


def _sanitize_header_value(val: Any) -> str:
    """MIME başlıklarında CR/LF ve kontrol karakterlerini temizleyerek EmailMessage hatasını önler."""
    raw = str(val or "")
    cleaned = re.sub(r"[\r\n\x00-\x08\x0b\x0c\x0e-\x1f]+", " ", raw)
    return " ".join(cleaned.split()).strip()


def _extract_google_http_error(resp: httpx.Response) -> str:
    """Google OAuth2 veya Gmail API HTTP hata yanıtından okunabilir ayrıntı çıkarır."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or "").strip()
                status = str(err.get("status") or "").strip()
                if msg and status:
                    return f"{status}: {msg}"
                if msg:
                    return msg
            desc = str(data.get("error_description") or data.get("error") or "").strip()
            if desc:
                return desc
    except Exception:
        pass
    txt = str(getattr(resp, "text", "") or "").strip()
    return txt[:220] if txt else ""


class GmailRateLimitError(RuntimeError):
    """Gmail API hız veya kota sınırı (HTTP 429 / 403 rateLimitExceeded) hatası."""

    def __init__(self, message: str, *, retry_after_sec: float = 60.0, status_code: int = 429) -> None:
        super().__init__(message)
        self.retry_after_sec = max(1.0, float(retry_after_sec))
        self.status_code = int(status_code)


def _parse_retry_after_seconds(resp: httpx.Response) -> Optional[float]:
    hdrs = getattr(resp, "headers", None) or {}
    raw = ""
    for k, v in hdrs.items():
        if str(k).lower() == "retry-after":
            raw = str(v or "").strip()
            break
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(0.0, dt.timestamp() - time.time())
    except Exception:
        pass
    return None


def _is_gmail_daily_limit(resp: httpx.Response) -> bool:
    detail = _extract_google_http_error(resp).lower()
    return "dailylimitexceeded" in detail or "daily limit exceeded" in detail


def _is_gmail_rate_limit_response(resp: httpx.Response) -> bool:
    code = int(getattr(resp, "status_code", 0) or 0)
    if code == 429:
        return True
    if code == 403:
        detail = _extract_google_http_error(resp).lower()
        return any(
            marker in detail
            for marker in (
                "ratelimitexceeded",
                "userratelimitexceeded",
                "quotaexceeded",
                "rate limit",
                "too many requests",
                "concurrent",
            )
        )
    return False


def _gmail_http_call_with_retry(
    client: Any,
    method: str,
    url: str,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_attempts: int = 4,
    max_inline_wait_sec: float = 20.0,
    **kwargs: Any,
) -> httpx.Response:
    """Gmail API çağrısını 429/403 kota ve 5xx hatalarında artan bekleme ile yineler."""
    call_fn = getattr(client, method.lower())
    backoff_schedule = (1.5, 4.0, 9.0)
    last_resp: Optional[httpx.Response] = None

    for attempt in range(1, max(1, int(max_attempts)) + 1):
        try:
            resp = call_fn(url, **kwargs)
        except httpx.TimeoutException:
            if attempt >= max_attempts:
                raise
            wait_s = backoff_schedule[min(attempt - 1, len(backoff_schedule) - 1)]
            sleep_fn(wait_s)
            continue

        last_resp = resp
        code = int(getattr(resp, "status_code", 0) or 0)
        is_rl = _is_gmail_rate_limit_response(resp)
        is_transient = is_rl or code in {500, 502, 503, 504}
        if not is_transient or attempt >= max_attempts:
            return resp
        if is_rl and _is_gmail_daily_limit(resp):
            return resp

        hdr_wait = _parse_retry_after_seconds(resp)
        if hdr_wait is not None and hdr_wait > max_inline_wait_sec:
            # Uzun Retry-After varsa istek iş parçacığını kilitlemeden hemen soğumaya al
            return resp

        base_wait = backoff_schedule[min(attempt - 1, len(backoff_schedule) - 1)]
        jitter = random.uniform(0.0, 0.35)
        wait_s = min(max_inline_wait_sec, max(base_wait + jitter, hdr_wait or 0.0))
        sleep_fn(wait_s)

    assert last_resp is not None
    return last_resp


def _raise_for_gmail_error(resp: httpx.Response, context_msg: str) -> None:
    detail = _extract_google_http_error(resp)
    code = int(getattr(resp, "status_code", 0) or 0)
    suffix = f": {detail}" if detail else ""
    msg = f"{context_msg} (HTTP {code}{suffix})."
    if _is_gmail_rate_limit_response(resp):
        hdr_wait = _parse_retry_after_seconds(resp)
        if _is_gmail_daily_limit(resp):
            raise GmailRateLimitError(
                f"{msg} Günlük Gmail API kotası doldu.",
                retry_after_sec=max(hdr_wait or 0.0, 600.0),
                status_code=code,
            )
        raise GmailRateLimitError(
            f"{msg} Gmail hız/kota sınırına takıldı; lütfen biraz bekleyip tekrar deneyin.",
            retry_after_sec=max(hdr_wait or 0.0, 60.0),
            status_code=code,
        )
    raise RuntimeError(msg)


def _split_mime_type(mime_type: str, default: tuple[str, str] = ("application", "octet-stream")) -> tuple[str, str]:
    raw = str(mime_type or "").split(";", 1)[0].strip().lower()
    if "/" in raw:
        maintype, subtype = raw.split("/", 1)
        maintype = re.sub(r"[^a-z0-9.+-]", "", maintype)
        subtype = re.sub(r"[^a-z0-9.+-]", "", subtype)
        if maintype and subtype:
            return maintype, subtype
    return default


def build_reply_mime_message(
    *,
    sender_email: str,
    sender_display_name: str,
    to_emails: Sequence[str],
    subject: str,
    body_text: str,
    cc_emails: Sequence[str] = (),
    in_reply_to: str = "",
    references_header: str = "",
    body_html: str = "",
    inline_images: Sequence[dict[str, Any]] = (),
    attachments: Sequence[dict[str, Any]] = (),
    unsent: bool = False,
) -> EmailMessage:
    msg = EmailMessage()
    clean_sender = _sanitize_header_value(sender_email)
    clean_disp = _sanitize_header_value(sender_display_name)
    if clean_sender:
        msg["From"] = email.utils.formataddr((clean_disp, clean_sender)) if clean_disp else clean_sender
    clean_to = [_sanitize_header_value(email.utils.parseaddr(str(addr))[1] or addr) for addr in to_emails if str(addr or "").strip()]
    clean_to = [addr for addr in clean_to if addr]
    if not clean_to and not unsent:
        raise ValueError("En az bir alıcı e-posta adresi gereklidir.")
    if clean_to:
        msg["To"] = ", ".join(clean_to)
    clean_cc = [_sanitize_header_value(email.utils.parseaddr(str(addr))[1] or addr) for addr in cc_emails if str(addr or "").strip()]
    clean_cc = [addr for addr in clean_cc if addr]
    if clean_cc:
        msg["Cc"] = ", ".join(clean_cc)
    msg["Subject"] = _sanitize_header_value(subject) or "(Konusuz)"
    msg["Date"] = email.utils.format_datetime(datetime.now(timezone.utc))
    domain = clean_sender.split("@", 1)[1] if "@" in clean_sender else "istanbulzemin.local"
    msg["Message-ID"] = email.utils.make_msgid(domain=domain)
    if unsent:
        msg["X-Unsent"] = "1"
    clean_irt = _sanitize_header_value(in_reply_to)
    clean_refs = _sanitize_header_value(references_header)
    if clean_irt:
        msg["In-Reply-To"] = clean_irt
        refs = " ".join(part for part in (clean_refs, clean_irt) if part).strip()
        if refs:
            msg["References"] = refs
    elif clean_refs:
        msg["References"] = clean_refs

    msg.set_content(body_text or "")

    eff_html = str(body_html or "").strip()
    valid_inlines = [
        img for img in (inline_images or ())
        if isinstance(img, dict) and img.get("content")
    ]
    if eff_html:
        msg.add_alternative(eff_html, subtype="html")
        if valid_inlines:
            payloads = msg.get_payload()
            html_part = payloads[-1] if isinstance(payloads, list) and payloads else None
            if html_part is not None and hasattr(html_part, "add_related"):
                for idx, img in enumerate(valid_inlines):
                    img_bytes = img["content"]
                    if isinstance(img_bytes, (bytearray, memoryview)):
                        img_bytes = bytes(img_bytes)
                    if not isinstance(img_bytes, bytes) or not img_bytes:
                        continue
                    cid_raw = str(img.get("cid") or f"inline-{idx}").strip("<> ")
                    maintype, subtype = _split_mime_type(
                        str(img.get("mime_type") or "image/png"),
                        default=("image", "png"),
                    )
                    fname = _sanitize_header_value(str(img.get("filename") or f"image_{idx}.{subtype}")) or f"image_{idx}.png"
                    html_part.add_related(
                        img_bytes,
                        maintype=maintype,
                        subtype=subtype,
                        cid=f"<{cid_raw}>",
                        filename=fname,
                        disposition="inline",
                    )

    for idx, att in enumerate(attachments or ()):
        if not isinstance(att, dict):
            continue
        raw_bytes = att.get("content")
        if raw_bytes is None and att.get("path"):
            from pathlib import Path
            p = Path(str(att["path"]))
            if p.is_file():
                raw_bytes = p.read_bytes()
        if isinstance(raw_bytes, (bytearray, memoryview)):
            raw_bytes = bytes(raw_bytes)
        if not isinstance(raw_bytes, bytes) or not raw_bytes:
            continue
        maintype, subtype = _split_mime_type(
            str(att.get("mime_type") or att.get("content_type") or "application/octet-stream")
        )
        fname = _sanitize_header_value(str(att.get("filename") or f"ek_{idx + 1}.bin")) or f"ek_{idx + 1}.bin"
        msg.add_attachment(
            raw_bytes,
            maintype=maintype,
            subtype=subtype,
            filename=fname,
        )

    return msg


class MailConnector:
    """Seçili e-posta sağlayıcısı üzerinden bağlantı testi, geçmiş çekimi ve yanıt gönderimi yapar."""

    @staticmethod
    def build_google_oauth_authorize_url(
        *,
        client_id: str,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        login_hint: str = "",
    ) -> str:
        params: dict[str, str] = {
            "client_id": str(client_id).strip(),
            "redirect_uri": str(redirect_uri).strip(),
            "response_type": "code",
            "scope": " ".join(GOOGLE_MAIL_OAUTH_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": str(state).strip(),
            "code_challenge": str(code_challenge).strip(),
            "code_challenge_method": "S256",
        }
        if login_hint and "@" in login_hint:
            params["login_hint"] = login_hint.strip()
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    @staticmethod
    def exchange_google_oauth_code(
        *,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        with httpx.Client(timeout=25.0) as client:
            tok_resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": str(client_id).strip(),
                    "client_secret": str(client_secret).strip(),
                    "code": str(code).strip(),
                    "redirect_uri": str(redirect_uri).strip(),
                    "code_verifier": str(code_verifier).strip(),
                    "grant_type": "authorization_code",
                },
            )
            if tok_resp.status_code != 200:
                detail = _extract_google_http_error(tok_resp)
                raise RuntimeError(f"Google OAuth2 kod değişimi başarısız (HTTP {tok_resp.status_code}{': ' + detail if detail else ''}).")

            tok_data = tok_resp.json()
            access_token = str(tok_data.get("access_token") or "").strip()
            refresh_token = str(tok_data.get("refresh_token") or "").strip()
            expires_at = time.time() + max(60, int(tok_data.get("expires_in") or 3600))
            if not access_token:
                raise RuntimeError("Google OAuth2 yanıtında access_token alınamadı.")

            headers = {"Authorization": f"Bearer {access_token}"}
            email_address = ""
            display_name = ""

            ui_resp = client.get(GOOGLE_USERINFO_URL, headers=headers)
            if ui_resp.status_code == 200:
                ui = ui_resp.json()
                email_address = str(ui.get("email") or "").strip().lower()
                display_name = str(ui.get("name") or "").strip()

            if not email_address:
                prof_resp = client.get(f"{GMAIL_API_BASE}/profile", headers=headers)
                if prof_resp.status_code == 200:
                    prof = prof_resp.json()
                    email_address = str(prof.get("emailAddress") or "").strip().lower()

            if not email_address or "@" not in email_address:
                raise RuntimeError("Google hesabından e-posta adresi okunamadı.")

        return {
            "email_address": email_address,
            "display_name": display_name,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at,
        }

    @staticmethod
    def refresh_google_oauth_token(creds: dict[str, Any]) -> tuple[str, float, dict[str, Any]]:
        now = time.time()
        access_token = str(creds.get("oauth_access_token") or "").strip()
        expires_at = float(creds.get("oauth_expires_at") or 0.0)
        if access_token and expires_at > (now + 60.0):
            return access_token, expires_at, creds

        client_id = str(creds.get("oauth_client_id") or "").strip()
        client_secret = str(creds.get("oauth_client_secret") or "").strip()
        refresh_token = str(creds.get("oauth_refresh_token") or "").strip()
        if not client_id or not client_secret or not refresh_token:
            raise ValueError("Google Workspace OAuth2 için Client ID, Client Secret ve Refresh Token zorunludur.")

        with httpx.Client(timeout=25.0) as client:
            resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        if resp.status_code != 200:
            detail = _extract_google_http_error(resp)
            raise RuntimeError(
                f"Google OAuth2 belirteci yenilenemedi (HTTP {resp.status_code}{': ' + detail if detail else ''})."
            )
        data = resp.json()
        new_token = str(data.get("access_token") or "").strip()
        if not new_token:
            raise RuntimeError("Google OAuth2 yanıtında access_token bulunamadı.")
        new_exp = now + max(60, int(data.get("expires_in") or 3600))
        updated = dict(creds)
        updated["oauth_access_token"] = new_token
        updated["oauth_expires_at"] = new_exp
        return new_token, new_exp, updated

    @classmethod
    def test_connection(
        cls,
        *,
        provider_type: str,
        email_address: str,
        config: dict[str, Any],
        credentials: dict[str, Any],
    ) -> dict[str, Any]:
        ptype = str(provider_type or "imap_smtp").strip().lower()
        cfg, creds = resolve_effective_settings(ptype, email_address, config, credentials)

        if ptype == "google_workspace_oauth":
            token, _, updated_creds = cls.refresh_google_oauth_token(creds)
            with httpx.Client(timeout=20.0) as client:
                resp = _gmail_http_call_with_retry(
                    client,
                    "get",
                    f"{GMAIL_API_BASE}/profile",
                    max_attempts=2,
                    headers={"Authorization": f"Bearer {token}"},
                )
            if resp.status_code != 200:
                _raise_for_gmail_error(resp, "Gmail API profil doğrulaması başarısız")
            prof = resp.json()
            return {
                "ok": True,
                "provider_type": ptype,
                "email_address": prof.get("emailAddress") or email_address,
                "messages_total": int(prof.get("messagesTotal") or 0),
                "history_id": str(prof.get("historyId") or ""),
                "inbox_folder": "INBOX",
                "sent_folder": "SENT",
                "updated_credentials": updated_creds,
                "message": f"Google Workspace OAuth2 bağlantısı doğrulandı ({prof.get('emailAddress') or email_address}).",
            }

        imap_conn = _connect_imap(cfg, creds, email_address)
        try:
            inbox_name, sent_name = _discover_imap_folders(imap_conn, cfg)
            imap_conn.select(_quote_mailbox(inbox_name), readonly=True)
        finally:
            try:
                imap_conn.logout()
            except Exception:
                pass

        smtp_conn = _connect_smtp(cfg, creds, email_address)
        try:
            smtp_conn.noop()
        finally:
            try:
                smtp_conn.quit()
            except Exception:
                pass

        return {
            "ok": True,
            "provider_type": ptype,
            "email_address": email_address,
            "inbox_folder": inbox_name,
            "sent_folder": sent_name,
            "updated_credentials": None,
            "message": f"IMAP ve SMTP bağlantısı doğrulandı ({cfg.get('imap_host')}).",
        }

    @classmethod
    def _fetch_gmail_history_ids(
        cls,
        client: Any,
        *,
        headers: dict[str, str],
        start_history_id: str,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> Optional[tuple[list[tuple[str, str]], str]]:
        """Geçerli historyId varsa yalnızca yeni eklenen SENT/INBOX ileti kimliklerini çeker."""
        page_token: Optional[str] = None
        latest_hid = str(start_history_id or "").strip()
        items: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        for _page in range(5):
            params: dict[str, Any] = {
                "startHistoryId": start_history_id,
                "historyTypes": "messageAdded",
                "maxResults": 500,
            }
            if page_token:
                params["pageToken"] = page_token
            resp = _gmail_http_call_with_retry(
                client,
                "get",
                f"{GMAIL_API_BASE}/history",
                sleep_fn=sleep_fn,
                headers=headers,
                params=params,
            )
            if resp.status_code in {400, 404}:
                return None
            if _is_gmail_rate_limit_response(resp):
                _raise_for_gmail_error(resp, "Gmail geçmiş listesi alınamadı")
            if resp.status_code != 200:
                return None

            data = resp.json() or {}
            if data.get("historyId"):
                latest_hid = str(data["historyId"])
            for rec in (data.get("history") or []):
                for added in (rec.get("messagesAdded") or []):
                    msg_obj = added.get("message") or {}
                    mid = str(msg_obj.get("id") or "").strip()
                    if not mid:
                        continue
                    labels = set(msg_obj.get("labelIds") or [])
                    if "SENT" in labels and ("sent", mid) not in seen:
                        seen.add(("sent", mid))
                        items.append(("sent", mid))
                    if "INBOX" in labels and ("inbox", mid) not in seen:
                        seen.add(("inbox", mid))
                        items.append(("inbox", mid))
            page_token = str(data.get("nextPageToken") or "").strip() or None
            if not page_token:
                break

        if page_token:
            return None
        return items, latest_hid

    @classmethod
    def fetch_history(
        cls,
        *,
        provider_type: str,
        email_address: str,
        config: dict[str, Any],
        credentials: dict[str, Any],
        existing_uids: Optional[set[tuple[str, str]]] = None,
        limit_per_folder: int = 250,
        sleep_fn: Callable[[float], None] = time.sleep,
        batch_callback: Optional[Callable[[list[dict[str, Any]]], None]] = None,
        per_message_delay_sec: float = 0.06,
    ) -> dict[str, Any]:
        """Hem Gönderilenler (`sent`) hem Gelen Kutusu (`inbox`) geçmişini çeker."""
        ptype = str(provider_type or "imap_smtp").strip().lower()
        cfg, creds = resolve_effective_settings(ptype, email_address, config, credentials)
        known = set(existing_uids or set())
        fetched: list[dict[str, Any]] = []
        pending_batch: list[dict[str, Any]] = []
        updated_creds: Optional[dict[str, Any]] = None
        updated_config: Optional[dict[str, Any]] = None

        def _flush_batch() -> None:
            nonlocal pending_batch
            if pending_batch and batch_callback is not None:
                batch_callback(list(pending_batch))
                pending_batch = []

        if ptype == "google_workspace_oauth":
            token, _, updated_creds = cls.refresh_google_oauth_token(creds)
            headers = {"Authorization": f"Bearer {token}"}
            eff_limit = min(500, max(10, int(limit_per_folder)))
            prev_hid = str(cfg.get("gmail_history_id") or "").strip()
            try:
                prev_sync_limit = int(cfg.get("gmail_last_sync_limit") or 0)
            except (TypeError, ValueError):
                prev_sync_limit = 0
            can_use_history = bool(
                prev_hid
                and prev_hid.isdigit()
                and known
                and (prev_sync_limit == 0 or eff_limit <= prev_sync_limit)
            )
            max_seen_hid = int(prev_hid) if prev_hid.isdigit() else 0
            downloaded_cnt = 0

            def _download_gmail_item(client: Any, role: str, label_id: str, mid: str) -> None:
                nonlocal max_seen_hid, downloaded_cnt
                if downloaded_cnt >= 4 and per_message_delay_sec > 0:
                    sleep_fn(per_message_delay_sec)
                mresp = _gmail_http_call_with_retry(
                    client,
                    "get",
                    f"{GMAIL_API_BASE}/messages/{mid}",
                    sleep_fn=sleep_fn,
                    headers=headers,
                    params={"format": "raw"},
                )
                if _is_gmail_rate_limit_response(mresp):
                    _flush_batch()
                    _raise_for_gmail_error(mresp, "Gmail ileti içeriği alınamadı")
                if mresp.status_code != 200:
                    return
                downloaded_cnt += 1
                mdata = mresp.json()
                hid_str = str(mdata.get("historyId") or "").strip()
                if hid_str.isdigit():
                    max_seen_hid = max(max_seen_hid, int(hid_str))
                raw_b64 = str(mdata.get("raw") or "")
                if not raw_b64:
                    return
                pad = "=" * (-len(raw_b64) % 4)
                raw_bytes = base64.urlsafe_b64decode(raw_b64 + pad)
                labels = set(mdata.get("labelIds") or [])
                parsed = parse_raw_email(
                    raw_bytes,
                    external_uid=mid,
                    folder_role=role,
                    folder_name=label_id,
                    account_email=email_address,
                    is_read=("UNREAD" not in labels),
                    gmail_thread_id=str(mdata.get("threadId") or ""),
                )
                known.add((role, mid))
                fetched.append(parsed)
                pending_batch.append(parsed)
                if len(pending_batch) >= 20:
                    _flush_batch()

            with httpx.Client(timeout=30.0) as client:
                used_incremental = False
                if can_use_history:
                    inc_res = cls._fetch_gmail_history_ids(
                        client,
                        headers=headers,
                        start_history_id=prev_hid,
                        sleep_fn=sleep_fn,
                    )
                    if inc_res is not None:
                        used_incremental = True
                        inc_items, latest_hid = inc_res
                        if str(latest_hid).isdigit():
                            max_seen_hid = max(max_seen_hid, int(latest_hid))
                        # Önce sent, sonra inbox indir
                        inc_items.sort(key=lambda pair: 0 if pair[0] == "sent" else 1)
                        for role, mid in inc_items[: eff_limit * 2]:
                            if (role, mid) in known:
                                continue
                            label_id = "SENT" if role == "sent" else "INBOX"
                            _download_gmail_item(client, role, label_id, mid)

                if not used_incremental:
                    for role, label_id in (("sent", "SENT"), ("inbox", "INBOX")):
                        resp = _gmail_http_call_with_retry(
                            client,
                            "get",
                            f"{GMAIL_API_BASE}/messages",
                            sleep_fn=sleep_fn,
                            headers=headers,
                            params={"labelIds": label_id, "maxResults": eff_limit},
                        )
                        if resp.status_code != 200:
                            if _is_gmail_rate_limit_response(resp):
                                _flush_batch()
                                _raise_for_gmail_error(resp, "Gmail mesaj listesi alınamadı")
                            if role == "inbox":
                                _flush_batch()
                                _raise_for_gmail_error(resp, "Gmail mesaj listesi alınamadı")
                            continue
                        items = resp.json().get("messages") or []
                        for item in items:
                            mid = str(item.get("id") or "").strip()
                            if not mid or (role, mid) in known:
                                continue
                            _download_gmail_item(client, role, label_id, mid)
                        _flush_batch()

                    if max_seen_hid <= 0:
                        try:
                            prof_resp = _gmail_http_call_with_retry(
                                client,
                                "get",
                                f"{GMAIL_API_BASE}/profile",
                                sleep_fn=sleep_fn,
                                max_attempts=1,
                                headers=headers,
                            )
                            if prof_resp.status_code == 200:
                                p_hid = str((prof_resp.json() or {}).get("historyId") or "").strip()
                                if p_hid.isdigit():
                                    max_seen_hid = max(max_seen_hid, int(p_hid))
                        except Exception:
                            pass

            _flush_batch()
            if (max_seen_hid > 0 and str(max_seen_hid) != prev_hid) or eff_limit != prev_sync_limit:
                updated_config = {
                    **cfg,
                    "gmail_last_sync_limit": max(prev_sync_limit, eff_limit),
                }
                if max_seen_hid > 0:
                    updated_config["gmail_history_id"] = str(max_seen_hid)
            return {
                "messages": fetched,
                "inbox_folder": "INBOX",
                "sent_folder": "SENT",
                "updated_credentials": updated_creds,
                "updated_config": updated_config,
            }

        imap_conn = _connect_imap(cfg, creds, email_address)
        try:
            inbox_name, sent_name = _discover_imap_folders(imap_conn, cfg)
            targets: list[tuple[str, str]] = []
            if sent_name:
                targets.append(("sent", sent_name))
            targets.append(("inbox", inbox_name))

            for role, folder_name in targets:
                try:
                    typ, _ = imap_conn.select(_quote_mailbox(folder_name), readonly=True)
                    if typ != "OK":
                        continue
                    typ, uid_data = imap_conn.uid("search", None, "ALL")
                    if typ != "OK" or not uid_data or not uid_data[0]:
                        continue
                    all_uids = [u.decode("ascii", errors="ignore") for u in uid_data[0].split() if u]
                    recent_uids = list(reversed(all_uids))[: max(10, int(limit_per_folder))]
                    for uid in recent_uids:
                        if (role, uid) in known:
                            continue
                        ftyp, msg_data = imap_conn.uid("fetch", uid, "(RFC822 FLAGS)")
                        if ftyp != "OK" or not msg_data:
                            continue
                        raw_bytes: Optional[bytes] = None
                        flags_str = ""
                        for part in msg_data:
                            if isinstance(part, tuple) and len(part) >= 2:
                                meta_b = part[0] if isinstance(part[0], bytes) else b""
                                flags_str = meta_b.decode("utf-8", errors="ignore")
                                if isinstance(part[1], (bytes, bytearray)):
                                    raw_bytes = bytes(part[1])
                                    break
                        if not raw_bytes:
                            continue
                        is_read = "\\seen" in flags_str.lower()
                        parsed = parse_raw_email(
                            raw_bytes,
                            external_uid=uid,
                            folder_role=role,
                            folder_name=folder_name,
                            account_email=email_address,
                            is_read=is_read,
                        )
                        fetched.append(parsed)
                except Exception:
                    if role == "inbox":
                        raise
                    continue
        finally:
            try:
                imap_conn.logout()
            except Exception:
                pass

        return {
            "messages": fetched,
            "inbox_folder": inbox_name,
            "sent_folder": sent_name,
            "updated_credentials": None,
        }

    @classmethod
    def fetch_raw_message(
        cls, *, provider_type: str, email_address: str, config: dict[str, Any],
        credentials: dict[str, Any], folder_name: str, external_uid: str, max_bytes: int,
    ) -> bytes:
        """İletiyi okunmuş olarak işaretlemeden, boyut sınırı içinde indirir."""
        cfg, creds = resolve_effective_settings(provider_type, email_address, config, credentials)
        if provider_type == "google_workspace_oauth":
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", external_uid):
                raise ValueError("Geçersiz Gmail ileti kimliği.")
            token, _, _ = cls.refresh_google_oauth_token(creds)
            url = f"{GMAIL_API_BASE}/messages/{external_uid}"
            with httpx.Client(timeout=25.0, headers={"Authorization": f"Bearer {token}"}) as client:
                meta = _gmail_http_call_with_retry(
                    client,
                    "get",
                    url,
                    max_attempts=3,
                    params={"format": "minimal", "fields": "sizeEstimate"},
                )
                if meta.status_code != 200:
                    _raise_for_gmail_error(meta, "Gmail ileti boyutu alınamadı")
                if not 0 < int(meta.json().get("sizeEstimate") or 0) <= max_bytes:
                    raise ValueError("İleti boyutu ek inceleme sınırını aşıyor.")
                response = _gmail_http_call_with_retry(
                    client,
                    "get",
                    url,
                    max_attempts=3,
                    params={"format": "raw", "fields": "raw"},
                )
                if response.status_code != 200:
                    _raise_for_gmail_error(response, "Gmail ileti ham içeriği alınamadı")
                raw = str(response.json().get("raw") or "")
                if len(raw) > ((max_bytes + 2) // 3) * 4:
                    raise ValueError("İleti boyutu ek inceleme sınırını aşıyor.")
                return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))

        if not re.fullmatch(r"[1-9][0-9]*", external_uid):
            raise ValueError("Geçersiz IMAP ileti kimliği.")
        imap = _connect_imap(cfg, creds, email_address)
        try:
            status, _ = imap.select(_quote_mailbox(folder_name or cfg.get("inbox_folder") or "INBOX"), readonly=True)
            if status != "OK":
                raise LookupError("İletinin klasörü açılamadı.")
            status, parts = imap.uid("fetch", external_uid, "(RFC822.SIZE)")
            size_info = b" ".join(part for part in (parts or []) if isinstance(part, bytes))
            match = re.search(rb"\bRFC822\.SIZE\s+(\d+)", size_info)
            if status != "OK" or not match or not 0 < int(match.group(1)) <= max_bytes:
                raise ValueError("İleti boyutu doğrulanamadı veya inceleme sınırını aşıyor.")
            status, parts = imap.uid("fetch", external_uid, "(BODY.PEEK[])")
            if status == "OK":
                for part in parts or []:
                    if isinstance(part, tuple) and isinstance(part[1], bytes) and 0 < len(part[1]) <= max_bytes:
                        return part[1]
            raise LookupError("Ek incelemesi için ileti alınamadı.")
        finally:
            try:
                imap.logout()
            except Exception:
                pass

    @classmethod
    def send_reply(
        cls,
        *,
        provider_type: str,
        email_address: str,
        display_name: str,
        config: dict[str, Any],
        credentials: dict[str, Any],
        recipient_email: str,
        subject: str,
        body_text: str,
        cc_emails: Sequence[str] = (),
        in_reply_to: str = "",
        references_header: str = "",
        gmail_thread_id: str = "",
        body_html: str = "",
        inline_images: Sequence[dict[str, Any]] = (),
        attachments: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        ptype = str(provider_type or "imap_smtp").strip().lower()
        cfg, creds = resolve_effective_settings(ptype, email_address, config, credentials)

        mime_msg = build_reply_mime_message(
            sender_email=email_address,
            sender_display_name=display_name,
            to_emails=[recipient_email],
            cc_emails=cc_emails,
            subject=subject,
            body_text=body_text,
            in_reply_to=in_reply_to,
            references_header=references_header,
            body_html=body_html,
            inline_images=inline_images,
            attachments=attachments,
        )
        msg_id_hdr = str(mime_msg.get("Message-ID") or "")

        if ptype == "google_workspace_oauth":
            token, _, updated_creds = cls.refresh_google_oauth_token(creds)
            raw_b64 = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode("ascii")
            payload: dict[str, Any] = {"raw": raw_b64}
            if gmail_thread_id:
                payload["threadId"] = str(gmail_thread_id).strip()
            with httpx.Client(timeout=25.0) as client:
                resp = _gmail_http_call_with_retry(
                    client,
                    "post",
                    f"{GMAIL_API_BASE}/messages/send",
                    max_attempts=3,
                    headers={"Authorization": f"Bearer {token}"},
                    json=payload,
                )
                if resp.status_code in {400, 404} and "threadId" in payload:
                    err_txt = _extract_google_http_error(resp).lower()
                    if "thread" in err_txt or "requested entity" in err_txt or "invalid" in err_txt:
                        resp = _gmail_http_call_with_retry(
                            client,
                            "post",
                            f"{GMAIL_API_BASE}/messages/send",
                            max_attempts=3,
                            headers={"Authorization": f"Bearer {token}"},
                            json={"raw": raw_b64},
                        )
            if resp.status_code not in {200, 201}:
                _raise_for_gmail_error(resp, "Gmail API ile yanıt gönderilemedi")
            rdata = resp.json()
            return {
                "sent": True,
                "message_id": msg_id_hdr,
                "external_id": rdata.get("id"),
                "updated_credentials": updated_creds,
            }

        smtp_conn = _connect_smtp(cfg, creds, email_address)
        try:
            smtp_conn.send_message(mime_msg)
        finally:
            try:
                smtp_conn.quit()
            except Exception:
                pass

        # Özel IMAP sunucularında Sent klasörüne kopya ekle (Gmail SMTP zaten kendisi kaydeder)
        if ptype == "imap_smtp":
            try:
                imap_conn = _connect_imap(cfg, creds, email_address)
                try:
                    _, sent_name = _discover_imap_folders(imap_conn, cfg)
                    if sent_name:
                        imap_conn.append(
                            _quote_mailbox(sent_name),
                            "\\Seen",
                            imaplib.Time2Internaldate(time.time()),
                            mime_msg.as_bytes(),
                        )
                finally:
                    try:
                        imap_conn.logout()
                    except Exception:
                        pass
            except Exception:
                pass

        return {
            "sent": True,
            "message_id": msg_id_hdr,
            "external_id": msg_id_hdr,
            "updated_credentials": None,
        }
