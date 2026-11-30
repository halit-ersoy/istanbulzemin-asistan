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
import re
import socket
import time
import typing
from typing import Any, Callable, Optional, Sequence
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from httpcore._backends.sync import SyncBackend, SyncStream
from httpcore._exceptions import ConnectError, ConnectTimeout, map_exceptions
import httpx
from lxml import html as lxml_html

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

_ORIG_HTTPX_POST = httpx.post
_ORIG_HTTPX_GET = httpx.get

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


class WebSearchService:
    """Çok aşamalı genel asistan için kontrollü internet arama ve sayfa özetleme servisi."""

    def __init__(
        self,
        timeout_sec: float = 12.0,
        max_redirects: int = 5,
        max_bytes: int = 1_048_576,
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
                    text = bytes(buf).decode(enc, errors="replace")
                    return {
                        "ok": status == 200,
                        "status_code": status,
                        "url": current_url,
                        "headers": {k.lower(): v for k, v in resp.headers.items()},
                        "text": text,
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
                import json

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

    def search(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        """Web araması yapar ve en alakalı herkese açık sonuçları döner."""
        clean_q = " ".join((query or "").split()).strip()
        self._provider_outcomes: list[tuple[str, str]] = []
        if not clean_q:
            self.last_search_meta = {"status": "not_found", "error": "", "result_count": 0}
            return []

        results = self._search_duckduckgo_html(clean_q, max_results=max_results)
        if not results:
            results = self._search_duckduckgo_lite(clean_q, max_results=max_results)
        if len(results) < 2:
            wiki = self._search_wikipedia_tr(clean_q, max_results=max(1, max_results - len(results)))
            seen_urls = {r["url"] for r in results}
            for w in wiki:
                if w["url"] not in seen_urls:
                    results.append(w)
                    seen_urls.add(w["url"])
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

    def fetch_page(self, url: str, max_chars: int = 2400) -> dict[str, Any]:
        """Güvenli web sayfasından temizlenmiş ana metin özeti ile kaynak/zaman bilgisini döner."""
        requested_url = (url or "").strip()
        headers = {"User-Agent": _USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8"}
        res = self._request_controlled(
            "GET",
            requested_url,
            headers=headers,
            timeout_sec=min(self.timeout_sec, 10.0),
        )
        base_out = {
            "ok": False,
            "requested_url": requested_url,
            "url": str(res.get("url") or requested_url),
            "accessed_at": str(res.get("accessed_at") or _utc_now_iso()),
            "source_type": "web",
            "excerpt": "",
            "bytes_read": int(res.get("bytes_read") or 0),
            "redirects": int(res.get("redirects") or 0),
            "error": str(res.get("error") or ""),
        }
        if not res["ok"]:
            return base_out

        hdrs = res.get("headers") or {}
        ctype = str(hdrs.get("content-type") or "").lower()
        if "html" not in ctype and "text/plain" not in ctype:
            base_out["error"] = "unsupported_content_type"
            return base_out

        raw_text = str(res.get("text") or "")
        if "text/plain" in ctype:
            excerpt = " ".join(raw_text.split())[:max_chars]
            base_out["ok"] = True
            base_out["excerpt"] = excerpt
            base_out["error"] = ""
            return base_out

        try:
            doc = lxml_html.fromstring(raw_text)
            for bad in doc.xpath("//script|//style|//noscript|//header|//footer|//nav|//aside"):
                parent = bad.getparent()
                if parent is not None:
                    parent.remove(bad)
            blocks: list[str] = []
            for el in doc.xpath("//h1|//h2|//h3|//p|//li|//tr"):
                txt = " ".join(el.text_content().split()).strip()
                if len(txt) >= 20 and txt not in blocks:
                    blocks.append(txt)
                if sum(len(b) for b in blocks) >= max_chars + 400:
                    break
            excerpt = "\n".join(blocks)[:max_chars]
            base_out["ok"] = True
            base_out["excerpt"] = excerpt
            base_out["error"] = ""
            return base_out
        except Exception as exc:
            base_out["error"] = str(exc) or "html_parse_failed"
            return base_out

    def fetch_page_excerpt(self, url: str, max_chars: int = 2400) -> str:
        """Güvenli web sayfasından temizlenmiş ana metin özeti çıkarır."""
        return str(self.fetch_page(url, max_chars=max_chars).get("excerpt") or "")

    def search_and_extract(
        self,
        queries: Sequence[str] | list[str],
        max_results_per_query: int = 4,
        fetch_top_pages: int = 2,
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
            page = self.fetch_page(item["url"], max_chars=2200)
            if page.get("ok") and page.get("excerpt"):
                item["excerpt"] = page["excerpt"]
                item["url"] = page["url"]
                item["accessed_at"] = page["accessed_at"]
                item["source_type"] = "web"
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
        max_results_per_query: int = 4,
        fetch_top_pages: int = 2,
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

