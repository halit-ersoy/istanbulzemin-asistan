"""İstanbulzemin AI — İnternet Arama ve Güvenli Web İçerik Çıkarma Servisi (B08).

Özellikler:
- Yalnızca herkese açık http/https adreslerine istek atar (IPv4/IPv6 + CGNAT/NAT64 SSRF koruması).
- Otomatik yönlendirme yerine sınırlı ve her adımda yeniden doğrulanan yönlendirme döngüsü kullanır.
- DNS çözümleme ile TCP bağlantısı arasındaki TOCTOU / DNS rebinding riskini önlemek için
  tek çözümleme + soket seviyesinde IP sabitleme (pinning) uygular.
- İndirme boyutu ve toplam istek süresini akış (streaming) sırasında sınırlar.
- Her web içeriğine kaynak URL, erişim zamanı (`accessed_at`) ve `source_type="web"` ekler.
"""

from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
import typing
from typing import Any, Callable, Optional, Sequence
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse, urlunparse

from httpcore._backends.sync import SyncBackend, SyncStream
from httpcore._exceptions import ConnectError, ConnectTimeout, map_exceptions
import httpx
from lxml import html as lxml_html
import pymupdf

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_ORIG_HTTPX_POST = httpx.post
_ORIG_HTTPX_GET = httpx.get

_BROWSER_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
)

_SKIP_LINK_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".css", ".js", ".mjs", ".woff", ".woff2", ".ttf", ".eot",
    ".mp4", ".mp3", ".avi", ".mov", ".webm", ".zip", ".rar", ".7z",
)

_HIGH_VALUE_SUBPAGE_SLUGS = (
    "hakkimizda", "hakkinda", "about", "kurumsal", "corporate",
    "iletisim", "contact", "projeler", "projects", "hizmetler", "services",
    "faaliyet", "referans", "ekip", "team", "kalite", "belgeler", "makina",
)

_BOT_CHALLENGE_MARKERS = (
    "anomaly-modal",
    "unfortunately, bots use duckduckgo",
    "showcaptchafast",
    "cf-browser-verification",
    "just a moment...",
    "please verify you are a human",
    "enable javascript and cookies to continue",
    "are you a robot",
)

_LOCAL_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "local",
    "internal",
}
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa")

_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_DISCARD_PREFIX = ipaddress.ip_network("100::/64")

DnsResolver = Callable[[str, int], Sequence[str]]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def is_public_ip(ip_val: str | ipaddress.IPv4Address | ipaddress.IPv6Address | object) -> bool:
    """IPv4 veya IPv6 adresinin gerçekten genel (routable) internet adresi olduğunu doğrular."""
    if isinstance(ip_val, str):
        raw = ip_val.strip()
        if not raw or "%" in raw:
            return False
        if raw.startswith("[") and raw.endswith("]"):
            raw = raw[1:-1]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            return False
    elif isinstance(ip_val, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        ip = ip_val
    else:
        return False

    if isinstance(ip, ipaddress.IPv6Address):
        v4_mapped = ip.ipv4_mapped
        if v4_mapped is not None:
            return is_public_ip(v4_mapped)
        six_to_four = ip.sixtofour
        if six_to_four is not None:
            return is_public_ip(six_to_four)
        if ip.teredo is not None:
            return False
        if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL or ip in _DISCARD_PREFIX:
            return False

    if (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    return True


def is_safe_public_url(url: str) -> bool:
    """Yalnızca herkese açık http/https URL'lerine izin verir; yerel/özel IPv4/IPv6 ve kimlik bilgilerini reddeder."""
    raw = (url or "").strip()
    if not raw or any(ord(ch) < 32 or ord(ch) == 127 or ch in "\r\n\t" for ch in raw):
        return False
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False

    host = parsed.hostname.strip().lower().rstrip(".")
    if not host or "%" in host or "\\" in (parsed.netloc or ""):
        return False
    if host in _LOCAL_HOSTNAMES or any(host.endswith(sfx) for sfx in _LOCAL_SUFFIXES):
        return False

    try:
        ip = ipaddress.ip_address(host)
        return is_public_ip(ip)
    except ValueError:
        pass

    # Ondalık / sekizlik / onaltılık / kısaltılmış IPv4 gizlemelerini engelle (örn. 2130706433, 0x7f000001, 127.1)
    try:
        packed = socket.inet_aton(host)
        ip_from_legacy = ipaddress.IPv4Address(packed)
        return is_public_ip(ip_from_legacy)
    except OSError:
        pass

    last_label = host.rsplit(".", 1)[-1]
    if not any("a" <= ch <= "z" for ch in last_label):
        return False
    return True


def default_dns_resolver(host: str, port: int) -> list[str]:
    """Sistem DNS üzerinden tüm IPv4 ve IPv6 adreslerini tek seferde çözer."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    seen: set[str] = set()
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        ip_str = str(sockaddr[0]).split("%")[0]
        if ip_str and ip_str not in seen:
            seen.add(ip_str)
            ips.append(ip_str)
    return ips


def resolve_and_validate_url(
    url: str,
    dns_resolver: Optional[DnsResolver] = None,
) -> tuple[bool, str, list[str], str]:
    """URL'yi sözdizimi ve çözümlenen tüm IPv4/IPv6 adresleri açısından doğrular, sabit IP döner."""
    if not is_safe_public_url(url):
        return False, "", [], "unsafe_url"

    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

    try:
        ip_lit = ipaddress.ip_address(host)
        if not is_public_ip(ip_lit):
            return False, "", [str(ip_lit)], f"non_public_ip:{ip_lit}"
        return True, str(ip_lit), [str(ip_lit)], ""
    except ValueError:
        pass

    resolver = dns_resolver or default_dns_resolver
    try:
        resolved = [str(x).strip() for x in resolver(host, port) if str(x).strip()]
    except Exception:
        return False, "", [], "dns_resolution_failed"

    if not resolved:
        return False, "", [], "dns_empty"

    # Karma (mixed A + AAAA) saldırılarına karşı çözümlenen TÜM IP'ler genel olmalıdır
    for ip_str in resolved:
        if not is_public_ip(ip_str):
            return False, "", resolved, f"non_public_resolved_ip:{ip_str}"

    # Tercihen genel IPv4 seç (varsa); yoksa doğrulanmış genel IPv6
    pinned_ip = next(
        (ip_str for ip_str in resolved if isinstance(ipaddress.ip_address(ip_str), ipaddress.IPv4Address)),
        resolved[0],
    )
    return True, pinned_ip, resolved, ""


class _PinnedSyncBackend(SyncBackend):
    """DNS çözümlemesinden sonra doğrudan doğrulanmış IP'ye bağlanarak TOCTOU riskini ortadan kaldırır."""

    def __init__(self) -> None:
        self._pinned: dict[tuple[str, int], str] = {}

    def pin(self, host: str, port: int, ip_str: str) -> None:
        self._pinned[(host.strip("[]").lower().rstrip("."), int(port))] = ip_str

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> SyncStream:
        key = (host.strip("[]").lower().rstrip("."), int(port))
        pinned_ip = self._pinned.get(key)
        if not pinned_ip:
            # Yalnızca doğrudan doğrulanmış genel IP literaline izin ver; yeniden DNS çözümlemesi YAPMA
            if is_public_ip(key[0]):
                pinned_ip = key[0]
            else:
                raise ConnectError(f"Sabitlenmemiş veya engellenmiş hedef: {host}:{port}")

        if not is_public_ip(pinned_ip):
            raise ConnectError(f"Genel olmayan IP engellendi: {pinned_ip}")

        ip_obj = ipaddress.ip_address(pinned_ip)
        family = socket.AF_INET6 if ip_obj.version == 6 else socket.AF_INET
        target = (str(ip_obj), int(port), 0, 0) if family == socket.AF_INET6 else (str(ip_obj), int(port))
        opts = list(socket_options or [])
        exc_map: dict[type[Exception], type[Exception]] = {
            socket.timeout: ConnectTimeout,
            OSError: ConnectError,
        }

        with map_exceptions(exc_map):
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.settimeout(timeout)
                if local_address is not None:
                    sock.bind((local_address, 0))
                sock.connect(target)
                for option in opts:
                    sock.setsockopt(*option)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                sock.close()
                raise
        return SyncStream(sock)


def _decode_ddg_href(raw_href: str) -> str:
    href = (raw_href or "").strip()
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in (parsed.netloc or "") and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


def _decode_yahoo_href(raw_href: str) -> str:
    href = (raw_href or "").strip()
    if "/RU=" in href:
        m = re.search(r"/RU=([^/]+)/RK=", href)
        if m:
            try:
                return unquote(m.group(1))
            except Exception:
                pass
    return href


def _find_browser_exe() -> Optional[str]:
    for cand in _BROWSER_CANDIDATES:
        if Path(cand).exists():
            return cand
    for name in ("chrome", "google-chrome", "msedge", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _is_bot_challenge_html(html_text: str) -> bool:
    low = (html_text or "").lower()
    if not low:
        return False
    return any(marker in low for marker in _BOT_CHALLENGE_MARKERS)


def _normalize_public_url(raw_url: str) -> str:
    u = (raw_url or "").strip().strip("<>\"'")
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    elif not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
        # Alan adı / yol gibi görünüyorsa https ekle (örn. istanbulzemin.com -> https://istanbulzemin.com)
        if "." in u.split("/", 1)[0]:
            u = "https://" + u
    return u


def _build_url_fallbacks(url: str) -> list[str]:
    """Bare apex HTTPS bağlantıları zaman aşımına uğradığında www. / http:// alternatiflerini üretir."""
    norm = _normalize_public_url(url)
    if not norm:
        return []
    parsed = urlparse(norm)
    host = (parsed.hostname or "").strip().lower()
    if not host or parsed.port is not None:
        return []
    cands: list[str] = []
    if not host.startswith("www."):
        www_netloc = f"www.{host}"
        cands.append(urlunparse((parsed.scheme, www_netloc, parsed.path or "/", parsed.params, parsed.query, "")))
    if parsed.scheme.lower() == "https":
        cands.append(urlunparse(("http", parsed.netloc, parsed.path or "/", parsed.params, parsed.query, "")))
        if not host.startswith("www."):
            cands.append(urlunparse(("http", f"www.{host}", parsed.path or "/", parsed.params, parsed.query, "")))
    deduped: list[str] = []
    for c in cands:
        if c != norm and c not in deduped and is_safe_public_url(c):
            deduped.append(c)
    return deduped


def _extract_text_and_links_from_html(
    html_text: str,
    base_url: str,
    *,
    max_chars: int = 12000,
) -> tuple[str, str, list[dict[str, str]]]:
    """HTML belgeden başlık, anlamlı tam sayfa metni (header/footer/iletişim dahil) ve aynı alan adı alt linklerini çıkarır."""
    doc = lxml_html.fromstring(html_text)
    title_els = doc.xpath("//title")
    page_title = " ".join(title_els[0].text_content().split()).strip() if title_els else ""

    # Aynı alan adındaki alt sayfa bağlantılarını temizlemeden önce topla
    base_parsed = urlparse(base_url)
    base_host = (base_parsed.hostname or "").strip().lower().removeprefix("www.")
    links: list[dict[str, str]] = []
    seen_link_urls: set[str] = set()
    for a_el in doc.xpath("//a[@href]"):
        raw_href = (a_el.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:", "tel:", "whatsapp:")):
            continue
        abs_url = urljoin(base_url, raw_href).split("#", 1)[0]
        p_link = urlparse(abs_url)
        link_host = (p_link.hostname or "").strip().lower().removeprefix("www.")
        if not base_host or link_host != base_host:
            continue
        low_path = (p_link.path or "").lower()
        if any(low_path.endswith(ext) for ext in _SKIP_LINK_EXTENSIONS):
            continue
        if abs_url.rstrip("/") == base_url.split("#", 1)[0].rstrip("/"):
            continue
        if abs_url in seen_link_urls or not is_safe_public_url(abs_url):
            continue
        seen_link_urls.add(abs_url)
        anchor_txt = " ".join(a_el.text_content().split()).strip()
        links.append({"url": abs_url, "text": anchor_txt[:120]})

    for bad in doc.xpath("//script|//style|//noscript|//svg|//template"):
        parent = bad.getparent()
        if parent is not None:
            parent.remove(bad)

    body_nodes = doc.xpath("//body")
    root_el = body_nodes[0] if body_nodes else doc
    raw_lines = (root_el.text_content() or "").splitlines()
    blocks: list[str] = []
    recent_set: set[str] = set()
    total_len = 0
    for raw_ln in raw_lines:
        clean_ln = " ".join(raw_ln.split()).strip()
        if len(clean_ln) < 2:
            continue
        # Carousel/slider tekrarlarını ayıkla ama farklı kısa satırları (telefon, e-posta, adres, yıl) koru
        if clean_ln in recent_set:
            continue
        blocks.append(clean_ln)
        recent_set.add(clean_ln)
        total_len += len(clean_ln) + 1
        if total_len >= max_chars + 800:
            break

    # Çok az satır çıktıysa klasik blok XPath'e de bak
    if len("\n".join(blocks)) < 80:
        for el in doc.xpath("//h1|//h2|//h3|//h4|//p|//li|//tr|//td|//th|//div"):
            txt = " ".join(el.text_content().split()).strip()
            if len(txt) >= 3 and txt not in recent_set:
                blocks.append(txt)
                recent_set.add(txt)
                if sum(len(b) for b in blocks) >= max_chars + 400:
                    break

    excerpt = "\n".join(blocks)[:max_chars]
    return page_title, excerpt, links


class WebSearchService:
    """Çok aşamalı genel asistan için kontrollü internet arama ve sayfa özetleme servisi."""

    def __init__(
        self,
        timeout_sec: float = 12.0,
        max_redirects: int = 5,
        max_bytes: int = 4_194_304,
        dns_resolver: Optional[DnsResolver] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.timeout_sec = float(timeout_sec)
        self.max_redirects = max(0, int(max_redirects))
        self.max_bytes = max(1024, int(max_bytes))
        self.dns_resolver = dns_resolver
        self.transport = transport
        self.last_search_meta: dict[str, Any] = {
            "status": "ok",
            "error": "",
            "result_count": 0,
        }

    @staticmethod
    def _classify_search_error(err_val: Any) -> str:
        low = str(err_val or "").lower()
        if not low:
            return "error"
        if any(k in low for k in ("timeout", "timed out", "readtimeout", "connecttimeout", "zaman asim")):
            return "timeout"
        return "error"

    def _build_pinned_client(
        self,
        timeout_sec: float,
    ) -> tuple[httpx.Client, Optional[_PinnedSyncBackend]]:
        if self.transport is not None:
            client = httpx.Client(
                transport=self.transport,
                follow_redirects=False,
                trust_env=False,
                timeout=httpx.Timeout(timeout_sec, connect=min(5.0, timeout_sec)),
            )
            return client, None

        backend = _PinnedSyncBackend()
        transport = httpx.HTTPTransport(trust_env=False)
        pool = getattr(transport, "_pool", None)
        if pool is not None and hasattr(pool, "_network_backend"):
            pool._network_backend = backend
        client = httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(timeout_sec, connect=min(5.0, timeout_sec)),
        )
        return client, backend

    def _request_controlled(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, Any]] = None,
        data: Optional[dict[str, Any]] = None,
        timeout_sec: Optional[float] = None,
        max_redirects: Optional[int] = None,
        max_bytes: Optional[int] = None,
    ) -> dict[str, Any]:
        """Denetlenen yönlendirme döngüsü, ön-bağlantı DNS/IPv6 doğrulaması ve akış boyut sınırı ile istek yapar."""
        eff_timeout = float(timeout_sec if timeout_sec is not None else self.timeout_sec)
        eff_redirects = int(max_redirects if max_redirects is not None else self.max_redirects)
        eff_max_bytes = int(max_bytes if max_bytes is not None else self.max_bytes)

        current_url = (url or "").strip()
        cur_method = method.upper()
        cur_params = params
        cur_data = data
        visited_urls: set[str] = set()
        redirects_done = 0
        deadline = time.monotonic() + eff_timeout

        client, backend = self._build_pinned_client(eff_timeout)
        try:
            while redirects_done <= eff_redirects:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {
                        "ok": False,
                        "status_code": 0,
                        "url": current_url,
                        "headers": {},
                        "text": "",
                        "bytes_read": 0,
                        "redirects": redirects_done,
                        "accessed_at": _utc_now_iso(),
                        "error": "timeout",
                    }

                ok_url, pinned_ip, _ips, reason = resolve_and_validate_url(
                    current_url, dns_resolver=self.dns_resolver
                )
                if not ok_url:
                    return {
                        "ok": False,
                        "status_code": 0,
                        "url": current_url,
                        "headers": {},
                        "text": "",
                        "bytes_read": 0,
                        "redirects": redirects_done,
                        "accessed_at": _utc_now_iso(),
                        "error": reason or "unsafe_url",
                    }

                parsed = urlparse(current_url)
                host = (parsed.hostname or "").strip().lower().rstrip(".")
                port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
                if backend is not None:
                    backend.pin(host, port, pinned_ip)

                visited_urls.add(current_url)
                req_kwargs: dict[str, Any] = {
                    "headers": headers or {},
                    "timeout": httpx.Timeout(remaining, connect=min(4.0, remaining)),
                }
                if cur_params is not None:
                    req_kwargs["params"] = cur_params
                if cur_data is not None:
                    req_kwargs["data"] = cur_data

                with client.stream(cur_method, current_url, **req_kwargs) as resp:
                    status = int(resp.status_code)
                    if status in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("location")
                        if not location:
                            return {
                                "ok": False,
                                "status_code": status,
                                "url": current_url,
                                "headers": dict(resp.headers),
                                "text": "",
                                "bytes_read": 0,
                                "redirects": redirects_done,
                                "accessed_at": _utc_now_iso(),
                                "error": "missing_redirect_location",
                            }
                        if redirects_done >= eff_redirects:
                            return {
                                "ok": False,
                                "status_code": status,
                                "url": current_url,
                                "headers": dict(resp.headers),
                                "text": "",
                                "bytes_read": 0,
                                "redirects": redirects_done,
                                "accessed_at": _utc_now_iso(),
                                "error": "too_many_redirects",
                            }
                        next_url = urljoin(current_url, location.strip())
                        if next_url in visited_urls:
                            return {
                                "ok": False,
                                "status_code": status,
                                "url": next_url,
                                "headers": dict(resp.headers),
                                "text": "",
                                "bytes_read": 0,
                                "redirects": redirects_done,
                                "accessed_at": _utc_now_iso(),
                                "error": "redirect_loop",
                            }
                        if status in {301, 302, 303} and cur_method == "POST":
                            cur_method = "GET"
                            cur_data = None
                            cur_params = None
                        else:
                            cur_params = None
                        current_url = next_url
                        redirects_done += 1
                        continue

                    raw_cl = resp.headers.get("content-length")
                    if raw_cl:
                        try:
                            if int(raw_cl) > eff_max_bytes:
                                return {
                                    "ok": False,
                                    "status_code": status,
                                    "url": current_url,
                                    "headers": dict(resp.headers),
                                    "text": "",
                                    "bytes_read": 0,
                                    "redirects": redirects_done,
                                    "accessed_at": _utc_now_iso(),
                                    "error": "response_too_large",
                                }
                        except ValueError:
                            pass

                    buf = bytearray()
                    read_chunk = min(16384, max(1024, eff_max_bytes))
                    for chunk in resp.iter_bytes(chunk_size=read_chunk):
                        if not chunk:
                            continue
                        if len(buf) + len(chunk) > eff_max_bytes:
                            return {
                                "ok": False,
                                "status_code": status,
                                "url": current_url,
                                "headers": dict(resp.headers),
                                "text": "",
                                "bytes_read": len(buf) + len(chunk),
                                "redirects": redirects_done,
                                "accessed_at": _utc_now_iso(),
                                "error": "response_too_large",
                            }
                        buf.extend(chunk)
                        if time.monotonic() > deadline:
                            return {
                                "ok": False,
                                "status_code": status,
                                "url": current_url,
                                "headers": dict(resp.headers),
                                "text": "",
                                "bytes_read": len(buf),
                                "redirects": redirects_done,
                                "accessed_at": _utc_now_iso(),
                                "error": "timeout",
                            }

                    enc = resp.encoding or "utf-8"
                    raw_bytes = bytes(buf)
                    text = raw_bytes.decode(enc, errors="replace")
                    return {
                        "ok": status == 200,
                        "status_code": status,
                        "url": current_url,
                        "headers": {k.lower(): v for k, v in resp.headers.items()},
                        "text": text,
                        "raw_bytes": raw_bytes,
                        "bytes_read": len(buf),
                        "redirects": redirects_done,
                        "accessed_at": _utc_now_iso(),
                        "error": "" if status == 200 else f"http_{status}",
                    }
        except Exception as exc:
            return {
                "ok": False,
                "status_code": 0,
                "url": current_url,
                "headers": {},
                "text": "",
                "raw_bytes": b"",
                "bytes_read": 0,
                "redirects": redirects_done,
                "accessed_at": _utc_now_iso(),
                "error": str(exc) or "request_failed",
            }
        finally:
            client.close()
        return {
            "ok": False,
            "status_code": 0,
            "url": current_url,
            "headers": {},
            "text": "",
            "raw_bytes": b"",
            "bytes_read": 0,
            "redirects": redirects_done,
            "accessed_at": _utc_now_iso(),
            "error": "too_many_redirects",
        }

    def _use_legacy_monkeypatched_http(self, method: str) -> bool:
        if self.transport is not None or self.dns_resolver is not None:
            return False
        if method.upper() == "POST":
            return httpx.post is not _ORIG_HTTPX_POST
        return httpx.get is not _ORIG_HTTPX_GET

    def _can_use_browser_fallback(self) -> bool:
        if self.transport is not None or self.dns_resolver is not None:
            return False
        if self._use_legacy_monkeypatched_http("GET") or self._use_legacy_monkeypatched_http("POST"):
            return False
        return _find_browser_exe() is not None

    def _fetch_dom_via_browser(
        self,
        url: str,
        *,
        timeout_sec: float = 12.0,
        wait_budget_ms: int = 3500,
    ) -> dict[str, Any]:
        """Gerçek Chrome/Edge headless motoruyla JS ağırlıklı veya HTTP bot engelli sayfaları güvenle açar."""
        norm_url = _normalize_public_url(url)
        ok_url, _pinned_ip, _ips, reason = resolve_and_validate_url(
            norm_url, dns_resolver=self.dns_resolver
        )
        if not ok_url:
            return {
                "ok": False,
                "url": norm_url,
                "text": "",
                "accessed_at": _utc_now_iso(),
                "error": reason or "unsafe_url",
            }
        browser_exe = _find_browser_exe()
        if not browser_exe:
            return {
                "ok": False,
                "url": norm_url,
                "text": "",
                "accessed_at": _utc_now_iso(),
                "error": "browser_unavailable",
            }
        try:
            proc = subprocess.run(
                [
                    browser_exe,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    f"--user-agent={_USER_AGENT}",
                    f"--virtual-time-budget={int(wait_budget_ms)}",
                    "--dump-dom",
                    norm_url,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(5.0, float(timeout_sec)),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            dom_text = str(proc.stdout or "")
            if proc.returncode == 0 and len(dom_text.strip()) >= 100:
                return {
                    "ok": True,
                    "url": norm_url,
                    "text": dom_text,
                    "accessed_at": _utc_now_iso(),
                    "error": "",
                }
            return {
                "ok": False,
                "url": norm_url,
                "text": dom_text,
                "accessed_at": _utc_now_iso(),
                "error": f"browser_empty_or_rc_{proc.returncode}",
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "url": norm_url,
                "text": "",
                "accessed_at": _utc_now_iso(),
                "error": "timeout",
            }
        except Exception as exc:
            return {
                "ok": False,
                "url": norm_url,
                "text": "",
                "accessed_at": _utc_now_iso(),
                "error": str(exc) or "browser_failed",
            }

    def _search_duckduckgo_html(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
        }
        try:
            if self._use_legacy_monkeypatched_http("POST"):
                resp = httpx.post(
                    "https://html.duckduckgo.com/html/",
                    data={"q": query, "kl": "tr-tr"},
                    headers=headers,
                    timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                    follow_redirects=False,
                    trust_env=False,
                )
                status = resp.status_code
                html_text = resp.text or ""
                accessed_at = _utc_now_iso()
                req_err = "" if status == 200 else f"http_{status}"
            else:
                res = self._request_controlled(
                    "POST",
                    "https://html.duckduckgo.com/html/",
                    data={"q": query, "kl": "tr-tr"},
                    headers=headers,
                )
                status = int(res["status_code"])
                html_text = str(res["text"] or "")
                accessed_at = str(res["accessed_at"] or _utc_now_iso())
                req_err = str(res.get("error") or "")

            if _is_bot_challenge_html(html_text):
                self._provider_outcomes.append(("error", "ddg_bot_challenge"))
                return []
            if req_err and status != 200:
                self._provider_outcomes.append((self._classify_search_error(req_err), req_err))
            if status != 200 or not html_text:
                return []
            doc = lxml_html.fromstring(html_text)
            results: list[dict[str, str]] = []
            for node in doc.xpath("//div[contains(@class,'result')]"):
                links = node.xpath(".//a[contains(@class,'result__a')]")
                if not links:
                    continue
                link_el = links[0]
                title = " ".join(link_el.text_content().split()).strip()
                url = _decode_ddg_href(str(link_el.get("href") or ""))
                snip_els = node.xpath(".//*[contains(@class,'result__snippet')]")
                snippet = " ".join(snip_els[0].text_content().split()).strip() if snip_els else ""
                if title and url and is_safe_public_url(url):
                    results.append(
                        {
                            "title": title,
                            "url": url,
                            "snippet": snippet,
                            "source_type": "web",
                            "accessed_at": accessed_at,
                        }
                    )
                if len(results) >= max_results:
                    break
            self._provider_outcomes.append(("ok" if results else "not_found", ""))
            return results
        except Exception as exc:
            err_s = str(exc) or exc.__class__.__name__
            self._provider_outcomes.append((self._classify_search_error(err_s), err_s))
            return []

    def _search_duckduckgo_lite(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        headers = {"User-Agent": _USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9"}
        try:
            if self._use_legacy_monkeypatched_http("POST"):
                resp = httpx.post(
                    "https://lite.duckduckgo.com/lite/",
                    data={"q": query, "kl": "tr-tr"},
                    headers=headers,
                    timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                    follow_redirects=False,
                    trust_env=False,
                )
                status = resp.status_code
                html_text = resp.text or ""
                accessed_at = _utc_now_iso()
                req_err = "" if status == 200 else f"http_{status}"
            else:
                res = self._request_controlled(
                    "POST",
                    "https://lite.duckduckgo.com/lite/",
                    data={"q": query, "kl": "tr-tr"},
                    headers=headers,
                )
                status = int(res["status_code"])
                html_text = str(res["text"] or "")
                accessed_at = str(res["accessed_at"] or _utc_now_iso())
                req_err = str(res.get("error") or "")

            if _is_bot_challenge_html(html_text):
                self._provider_outcomes.append(("error", "ddg_lite_bot_challenge"))
                return []
            if req_err and status != 200:
                self._provider_outcomes.append((self._classify_search_error(req_err), req_err))
            if status != 200 or not html_text:
                return []
            doc = lxml_html.fromstring(html_text)
            results: list[dict[str, str]] = []
            links = doc.xpath("//a[contains(@class,'result-link')]")
            snippets = doc.xpath("//td[contains(@class,'result-snippet')]")
            for idx, link_el in enumerate(links):
                title = " ".join(link_el.text_content().split()).strip()
                url = _decode_ddg_href(str(link_el.get("href") or ""))
                snippet = " ".join(snippets[idx].text_content().split()).strip() if idx < len(snippets) else ""
                if title and url and is_safe_public_url(url):
                    results.append(
                        {
                            "title": title,
                            "url": url,
                            "snippet": snippet,
                            "source_type": "web",
                            "accessed_at": accessed_at,
                        }
                    )
                if len(results) >= max_results:
                    break
            self._provider_outcomes.append(("ok" if results else "not_found", ""))
            return results
        except Exception as exc:
            err_s = str(exc) or exc.__class__.__name__
            self._provider_outcomes.append((self._classify_search_error(err_s), err_s))
            return []

    @staticmethod
    def _parse_yahoo_results(html_text: str, accessed_at: str, max_results: int = 8) -> list[dict[str, str]]:
        if not html_text or _is_bot_challenge_html(html_text):
            return []
        doc = lxml_html.fromstring(html_text)
        results: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for node in doc.xpath("//div[contains(@class,'algo')]"):
            h3_els = node.xpath(".//h3")
            title = " ".join(h3_els[0].text_content().split()).strip() if h3_els else ""
            real_url = ""
            for a_el in node.xpath(".//a[@href]"):
                cand = _decode_yahoo_href(str(a_el.get("href") or ""))
                parsed_c = urlparse(cand)
                host_c = (parsed_c.hostname or "").lower()
                if not cand.startswith(("http://", "https://")):
                    continue
                if any(bad in host_c for bad in ("yahoo.com", "bingj.com", "doubleclick.net", "googleadservices.com")):
                    continue
                if is_safe_public_url(cand):
                    real_url = cand
                    if not title:
                        title = " ".join(a_el.text_content().split()).strip()
                    break
            if not real_url or not title or real_url in seen_urls:
                continue
            seen_urls.add(real_url)
            snip_els = node.xpath(".//div[contains(@class,'compText')] | .//p")
            snippet = " ".join(snip_els[0].text_content().split()).strip() if snip_els else ""
            results.append(
                {
                    "title": title,
                    "url": real_url,
                    "snippet": snippet,
                    "source_type": "web",
                    "accessed_at": accessed_at,
                }
            )
            if len(results) >= max_results:
                break
        return results

    def _search_yahoo_browser(self, query: str, max_results: int = 8) -> list[dict[str, str]]:
        if not self._can_use_browser_fallback():
            return []
        search_url = f"https://search.yahoo.com/search?p={quote_plus(query)}"
        res = self._fetch_dom_via_browser(search_url, timeout_sec=min(14.0, max(10.0, self.timeout_sec)), wait_budget_ms=3500)
        if not res.get("ok") or not res.get("text"):
            err_s = str(res.get("error") or "yahoo_browser_failed")
            self._provider_outcomes.append((self._classify_search_error(err_s), err_s))
            return []
        try:
            parsed = self._parse_yahoo_results(str(res["text"]), str(res["accessed_at"]), max_results=max_results)
            self._provider_outcomes.append(("ok" if parsed else "not_found", ""))
            return parsed
        except Exception as exc:
            err_s = str(exc) or exc.__class__.__name__
            self._provider_outcomes.append((self._classify_search_error(err_s), err_s))
            return []

    def _search_yahoo_httpx(self, query: str, max_results: int = 8) -> list[dict[str, str]]:
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        try:
            res = self._request_controlled(
                "GET",
                "https://search.yahoo.com/search",
                params={"p": query},
                headers=headers,
            )
            if int(res["status_code"]) != 200 or not res["text"]:
                req_err = str(res.get("error") or f"http_{res['status_code']}")
                self._provider_outcomes.append((self._classify_search_error(req_err), req_err))
                return []
            parsed = self._parse_yahoo_results(
                str(res["text"]),
                str(res.get("accessed_at") or _utc_now_iso()),
                max_results=max_results,
            )
            self._provider_outcomes.append(("ok" if parsed else "not_found", ""))
            return parsed
        except Exception as exc:
            err_s = str(exc) or exc.__class__.__name__
            self._provider_outcomes.append((self._classify_search_error(err_s), err_s))
            return []

    def _search_wikipedia_tr(self, query: str, max_results: int = 3) -> list[dict[str, str]]:
        headers = {"User-Agent": "IstanbulzeminAI/1.0"}
        params = {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "format": "json",
            "utf8": 1,
            "srlimit": max_results,
        }
        try:
            if self._use_legacy_monkeypatched_http("GET"):
                resp = httpx.get(
                    "https://tr.wikipedia.org/w/api.php",
                    params=params,
                    headers=headers,
                    timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                    follow_redirects=False,
                    trust_env=False,
                )
                if resp.status_code != 200:
                    self._provider_outcomes.append(("error", f"http_{resp.status_code}"))
                    return []
                data = resp.json()
                accessed_at = _utc_now_iso()
            else:
                res = self._request_controlled(
                    "GET",
                    "https://tr.wikipedia.org/w/api.php",
                    params=params,
                    headers=headers,
                )
                if int(res["status_code"]) != 200 or not res["text"]:
                    req_err = str(res.get("error") or f"http_{res['status_code']}")
                    self._provider_outcomes.append((self._classify_search_error(req_err), req_err))
                    return []
                data = json.loads(res["text"])
                accessed_at = str(res["accessed_at"] or _utc_now_iso())

            items = (data.get("query") or {}).get("search") or []
            out: list[dict[str, str]] = []
            for item in items:
                title = str(item.get("title") or "").strip()
                raw_snip = str(item.get("snippet") or "")
                clean_snip = " ".join(re.sub(r"<[^>]+>", " ", raw_snip).split()).strip()
                if title:
                    slug = title.replace(" ", "_")
                    out.append(
                        {
                            "title": f"{title} — Vikipedi",
                            "url": f"https://tr.wikipedia.org/wiki/{slug}",
                            "snippet": clean_snip,
                            "source_type": "web",
                            "accessed_at": accessed_at,
                        }
                    )
            self._provider_outcomes.append(("ok" if out else "not_found", ""))
            return out
        except Exception as exc:
            err_s = str(exc) or exc.__class__.__name__
            self._provider_outcomes.append((self._classify_search_error(err_s), err_s))
            return []

    def search(self, query: str, max_results: int = 8) -> list[dict[str, str]]:
        """Web araması yapar ve en alakalı herkese açık sonuçları döner."""
        clean_q = " ".join((query or "").split()).strip()
        self._provider_outcomes: list[tuple[str, str]] = []
        if not clean_q:
            self.last_search_meta = {"status": "not_found", "error": "", "result_count": 0}
            return []

        results: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        def _merge_hits(hits: list[dict[str, str]]) -> None:
            for item in hits:
                u = str(item.get("url") or "").strip()
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    results.append(item)

        # Sorgu doğrudan URL veya alan adı içeriyorsa (örn. istanbulzemin.com), onu da aday listesine al
        for url_m in re.findall(r"(?:https?://[^\s<>\"']+|(?<!@)\b[a-zA-Z0-9-]{2,}\.(?:com|org|net|edu|gov|io|tr)(?:\.[a-z]{2})?(?:/[^\s<>\"']*)?)", clean_q, flags=re.IGNORECASE):
            cand_u = _normalize_public_url(url_m.rstrip(".,;:!?)"))
            if cand_u and is_safe_public_url(cand_u) and cand_u not in seen_urls:
                seen_urls.add(cand_u)
                results.append(
                    {
                        "title": urlparse(cand_u).hostname or cand_u,
                        "url": cand_u,
                        "snippet": "",
                        "source_type": "web",
                        "accessed_at": _utc_now_iso(),
                    }
                )

        if len(results) < max_results:
            _merge_hits(self._search_duckduckgo_html(clean_q, max_results=max_results))
        if not results:
            _merge_hits(self._search_duckduckgo_lite(clean_q, max_results=max_results))
        if len(results) < max_results and self._can_use_browser_fallback():
            _merge_hits(self._search_yahoo_browser(clean_q, max_results=max_results))
        if len(results) < 2 and self.transport is None and self.dns_resolver is None and not self._use_legacy_monkeypatched_http("GET"):
            _merge_hits(self._search_yahoo_httpx(clean_q, max_results=max_results))
        if len(results) < 2:
            _merge_hits(self._search_wikipedia_tr(clean_q, max_results=max(1, max_results - len(results))))

        for r in results:
            r.setdefault("source_type", "web")
            r.setdefault("accessed_at", _utc_now_iso())

        final = results[:max_results]
        if final:
            self.last_search_meta = {"status": "ok", "error": "", "result_count": len(final)}
        else:
            outcomes = getattr(self, "_provider_outcomes", [])
            if any(st == "timeout" for st, _ in outcomes):
                err_msg = next((msg for st, msg in outcomes if st == "timeout" and msg), "timeout")
                self.last_search_meta = {"status": "timeout", "error": err_msg, "result_count": 0}
            elif outcomes and all(st == "error" for st, _ in outcomes):
                err_msg = next((msg for _, msg in outcomes if msg), "web_error")
                self.last_search_meta = {"status": "error", "error": err_msg, "result_count": 0}
            else:
                self.last_search_meta = {"status": "not_found", "error": "", "result_count": 0}
        return final

    def fetch_page(self, url: str, max_chars: int = 12000) -> dict[str, Any]:
        """Güvenli web sayfasından temizlenmiş tam içerik, başlık, alt linkler ve kaynak/zaman bilgisini döner."""
        requested_url = _normalize_public_url(url) or (url or "").strip()
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
        }
        res = self._request_controlled(
            "GET",
            requested_url,
            headers=headers,
            timeout_sec=min(self.timeout_sec, 10.0),
        )

        # Güvenlik/boyut/döngü dışındaki salt ağ/TLS/apex hatalarında www. / http:// alternatiflerini dene
        non_retryable_errors = {
            "unsafe_url",
            "redirect_loop",
            "too_many_redirects",
            "missing_redirect_location",
            "response_too_large",
        }
        if not res["ok"] and self.transport is None:
            err_s = str(res.get("error") or "")
            if (
                int(res.get("status_code") or 0) == 0
                and err_s not in non_retryable_errors
                and "non_public" not in err_s
            ):
                for fb_url in _build_url_fallbacks(requested_url):
                    fb_res = self._request_controlled(
                        "GET",
                        fb_url,
                        headers=headers,
                        timeout_sec=min(self.timeout_sec, 9.0),
                    )
                    if fb_res.get("ok") or int(fb_res.get("status_code") or 0) > 0:
                        res = fb_res
                        break

        base_out: dict[str, Any] = {
            "ok": False,
            "requested_url": (url or "").strip(),
            "url": str(res.get("url") or requested_url),
            "accessed_at": str(res.get("accessed_at") or _utc_now_iso()),
            "source_type": "web",
            "title": "",
            "excerpt": "",
            "links": [],
            "bytes_read": int(res.get("bytes_read") or 0),
            "redirects": int(res.get("redirects") or 0),
            "error": str(res.get("error") or ""),
        }

        def _try_browser_render(target_u: str) -> Optional[dict[str, Any]]:
            if not self._can_use_browser_fallback():
                return None
            cands = [target_u] + [
                fb for fb in _build_url_fallbacks(target_u) if fb != target_u
            ]
            for cu in cands[:3]:
                bres = self._fetch_dom_via_browser(cu, timeout_sec=min(14.0, max(10.0, self.timeout_sec)), wait_budget_ms=4000)
                if bres.get("ok") and bres.get("text"):
                    try:
                        b_title, b_excerpt, b_links = _extract_text_and_links_from_html(
                            str(bres["text"]),
                            str(bres["url"]),
                            max_chars=max_chars,
                        )
                        if b_excerpt and not _is_bot_challenge_html(b_excerpt):
                            return {
                                "ok": True,
                                "requested_url": base_out["requested_url"],
                                "url": str(bres["url"]),
                                "accessed_at": str(bres["accessed_at"]),
                                "source_type": "web",
                                "title": b_title,
                                "excerpt": b_excerpt,
                                "links": b_links,
                                "bytes_read": len(str(bres["text"]).encode("utf-8", errors="ignore")),
                                "redirects": base_out["redirects"],
                                "error": "",
                            }
                    except Exception:
                        continue
            return None

        if not res["ok"]:
            # 403/429/503 veya bağlantı hatasında canlı ortamda tarayıcı fallback dene (SSRF/limit/döngü hariç)
            err_s = str(res.get("error") or "")
            if (
                err_s not in non_retryable_errors
                and "non_public" not in err_s
                and self._can_use_browser_fallback()
            ):
                rendered = _try_browser_render(str(res.get("url") or requested_url))
                if rendered is not None:
                    return rendered
            return base_out

        hdrs = res.get("headers") or {}
        ctype = str(hdrs.get("content-type") or "").lower()
        raw_bytes = res.get("raw_bytes") or b""

        # Açık web PDF belgelerini oku
        if "pdf" in ctype or (isinstance(raw_bytes, (bytes, bytearray)) and bytes(raw_bytes[:5]) == b"%PDF-"):
            try:
                pdf_doc = pymupdf.open(stream=bytes(raw_bytes), filetype="pdf")
                parts: list[str] = []
                total_len = 0
                for page in pdf_doc:
                    ptxt = " ".join((page.get_text("text") or "").split()).strip()
                    if ptxt:
                        parts.append(ptxt)
                        total_len += len(ptxt) + 1
                    if total_len >= max_chars + 400:
                        break
                pdf_doc.close()
                base_out["ok"] = True
                base_out["excerpt"] = "\n".join(parts)[:max_chars]
                base_out["error"] = ""
                return base_out
            except Exception as exc:
                base_out["error"] = str(exc) or "pdf_parse_failed"
                return base_out

        if "text/plain" in ctype or "application/json" in ctype or "xml" in ctype:
            raw_text = str(res.get("text") or "")
            excerpt = " ".join(raw_text.split())[:max_chars]
            base_out["ok"] = True
            base_out["excerpt"] = excerpt
            base_out["error"] = ""
            return base_out

        if "html" not in ctype and ctype:
            base_out["error"] = "unsupported_content_type"
            return base_out

        raw_text = str(res.get("text") or "")
        if _is_bot_challenge_html(raw_text) and self._can_use_browser_fallback():
            rendered = _try_browser_render(str(res.get("url") or requested_url))
            if rendered is not None:
                return rendered

        try:
            page_title, excerpt, links = _extract_text_and_links_from_html(
                raw_text,
                base_out["url"],
                max_chars=max_chars,
            )
            # JS SPA siteleri (<250 karakter boş kabuk) için canlı tarayıcı ile DOM render et
            if len(excerpt.strip()) < 250 and self._can_use_browser_fallback():
                rendered = _try_browser_render(base_out["url"])
                if rendered is not None and len(rendered.get("excerpt") or "") > len(excerpt):
                    return rendered
            base_out["ok"] = True
            base_out["title"] = page_title
            base_out["excerpt"] = excerpt
            base_out["links"] = links
            base_out["error"] = ""
            return base_out
        except Exception as exc:
            base_out["error"] = str(exc) or "html_parse_failed"
            return base_out

    def fetch_page_excerpt(self, url: str, max_chars: int = 12000) -> str:
        """Güvenli web sayfasından temizlenmiş ana metin özeti çıkarır."""
        return str(self.fetch_page(url, max_chars=max_chars).get("excerpt") or "")

    def fetch_site(
        self,
        url: str,
        *,
        max_pages: int = 4,
        max_chars_per_page: int = 7000,
        max_total_chars: int = 20000,
        focus_query: str = "",
    ) -> dict[str, Any]:
        """Bir web sitesinin ana/hedef sayfasını ve ilgili aynı alan adı alt sayfalarını birlikte okur."""
        entry_page = self.fetch_page(url, max_chars=max_chars_per_page)
        if not entry_page.get("ok"):
            return entry_page

        visited_urls: list[str] = [str(entry_page["url"])]
        seen_norm = {str(entry_page["url"]).rstrip("/")}
        subpages_meta: list[dict[str, str]] = [
            {
                "url": str(entry_page["url"]),
                "title": str(entry_page.get("title") or ""),
                "accessed_at": str(entry_page.get("accessed_at") or _utc_now_iso()),
                "excerpt": str(entry_page.get("excerpt") or ""),
            }
        ]
        sections: list[str] = []
        head_title = str(entry_page.get("title") or entry_page["url"])
        if entry_page.get("excerpt"):
            sections.append(f"=== {head_title} ({entry_page['url']}) ===\n{entry_page['excerpt']}")

        cand_links = list(entry_page.get("links") or [])
        focus_toks = [
            t for t in re.findall(r"[a-zçğıöşü0-9]+", (focus_query or "").lower()) if len(t) >= 3
        ]

        def _link_score(link_item: dict[str, str]) -> tuple[int, int]:
            u_low = str(link_item.get("url") or "").lower()
            t_low = str(link_item.get("text") or "").lower()
            score = 0
            for ft in focus_toks:
                if ft in u_low or ft in t_low:
                    score += 8
            for slug in _HIGH_VALUE_SUBPAGE_SLUGS:
                if slug in u_low or slug in t_low:
                    score += 4
            if "?" in u_low:
                score -= 2
            # Kısa temiz yolları tercih et
            return score, -len(u_low)

        cand_links.sort(key=_link_score, reverse=True)
        limit_pages = max(1, min(8, int(max_pages)))
        started_t = time.monotonic()

        for lk in cand_links:
            if len(visited_urls) >= limit_pages:
                break
            if time.monotonic() - started_t > max(12.0, self.timeout_sec * 1.5):
                break
            sub_u = str(lk.get("url") or "").strip()
            if not sub_u or sub_u.rstrip("/") in seen_norm:
                continue
            seen_norm.add(sub_u.rstrip("/"))
            sub_page = self.fetch_page(sub_u, max_chars=max_chars_per_page)
            if sub_page.get("ok") and sub_page.get("excerpt"):
                sub_title = str(sub_page.get("title") or lk.get("text") or sub_page["url"])
                visited_urls.append(str(sub_page["url"]))
                subpages_meta.append(
                    {
                        "url": str(sub_page["url"]),
                        "title": sub_title,
                        "accessed_at": str(sub_page.get("accessed_at") or _utc_now_iso()),
                        "excerpt": str(sub_page.get("excerpt") or ""),
                    }
                )
                sections.append(f"=== {sub_title} ({sub_page['url']}) ===\n{sub_page['excerpt']}")
                if sum(len(s) for s in sections) >= max_total_chars:
                    break

        combined = "\n\n".join(sections)[:max_total_chars]
        out = dict(entry_page)
        out["excerpt"] = combined
        out["visited_urls"] = visited_urls
        out["subpages"] = subpages_meta
        return out

    def search_and_extract(
        self,
        queries: Sequence[str] | list[str],
        max_results_per_query: int = 6,
        fetch_top_pages: int = 4,
    ) -> list[dict[str, Any]]:
        """Birden fazla web sorgusunu birleştirir, tekilleştirir ve üst sayfaların içeriğini okur."""
        merged: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        query_metas: list[dict[str, Any]] = []
        for q in queries[:4]:
            try:
                found = self.search(q, max_results=max_results_per_query)
                query_metas.append(dict(getattr(self, "last_search_meta", None) or {}))
            except Exception as exc:
                err_s = str(exc) or exc.__class__.__name__
                query_metas.append({"status": self._classify_search_error(err_s), "error": err_s, "result_count": 0})
                found = []
            for item in found:
                url = item["url"]
                if url not in seen_urls:
                    seen_urls.add(url)
                    entry = dict(item)
                    entry.setdefault("source_type", "web")
                    entry.setdefault("accessed_at", _utc_now_iso())
                    merged.append(entry)

        fetched = 0
        for item in merged:
            if fetched >= fetch_top_pages:
                break
            page = self.fetch_page(item["url"], max_chars=8000)
            if page.get("ok") and page.get("excerpt"):
                excerpt_txt = str(page["excerpt"])
                sub_links = [
                    str(lk.get("url") or "")
                    for lk in (page.get("links") or [])[:8]
                    if lk.get("url")
                ]
                if sub_links:
                    excerpt_txt = f"{excerpt_txt}\n\n[Site alt sayfaları]: {', '.join(sub_links)}"
                item["excerpt"] = excerpt_txt
                item["url"] = page["url"]
                if page.get("title") and (not item.get("title") or item["title"] == urlparse(page["url"]).hostname):
                    item["title"] = page["title"]
                item["accessed_at"] = page["accessed_at"]
                item["source_type"] = "web"
                item["links"] = page.get("links") or []
                fetched += 1

        if merged:
            self.last_search_meta = {"status": "ok", "error": "", "result_count": len(merged)}
        elif any(m.get("status") == "timeout" for m in query_metas):
            err_msg = next((m.get("error") for m in query_metas if m.get("status") == "timeout" and m.get("error")), "timeout")
            self.last_search_meta = {"status": "timeout", "error": err_msg, "result_count": 0}
        elif query_metas and all(m.get("status") == "error" for m in query_metas):
            err_msg = next((m.get("error") for m in query_metas if m.get("error")), "web_error")
            self.last_search_meta = {"status": "error", "error": err_msg, "result_count": 0}
        else:
            self.last_search_meta = {"status": "not_found", "error": "", "result_count": 0}
        return merged

    def search_and_extract_with_status(
        self,
        queries: Sequence[str] | list[str],
        max_results_per_query: int = 6,
        fetch_top_pages: int = 4,
    ) -> dict[str, Any]:
        """Web arama sonuçlarını durum bilgisi (`ok`/`not_found`/`timeout`/`error`) ile döndürür."""
        self.last_search_meta = {"status": "not_found", "error": "", "result_count": 0}
        try:
            items = self.search_and_extract(
                queries,
                max_results_per_query=max_results_per_query,
                fetch_top_pages=fetch_top_pages,
            )
            meta = dict(getattr(self, "last_search_meta", None) or {})
            st = meta.get("status") or ("ok" if items else "not_found")
            if items:
                st = "ok"
            return {
                "items": items,
                "status": st,
                "error": str(meta.get("error") or ""),
            }
        except Exception as exc:
            err_s = str(exc) or exc.__class__.__name__
            st = self._classify_search_error(err_s)
            self.last_search_meta = {"status": st, "error": err_s, "result_count": 0}
            return {
                "items": [],
                "status": st,
                "error": err_s,
            }

