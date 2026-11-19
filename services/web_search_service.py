"""İstanbulzemin AI — İnternet Arama ve Güvenli Web İçerik Çıkarma Servisi.

Özellikler:
- Yalnızca herkese açık http/https adreslerine istek atar (localhost/özel IP SSRF koruması).
- Harici bağımlılık gerektirmez: mevcut `httpx` + `lxml.html` ile çalışır.
- DuckDuckGo HTML/Lite ve Türkçe Wikipedia API fallback desteği sunar.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any, Sequence
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from lxml import html as lxml_html

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def is_safe_public_url(url: str) -> bool:
    """Yalnızca herkese açık http/https URL'lerine izin verir; yerel/özel ağ adreslerini reddeder."""
    try:
        parsed = urlparse((url or "").strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.strip().lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            return False
    except ValueError:
        pass
    return True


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

    def __init__(self, timeout_sec: float = 12.0) -> None:
        self.timeout_sec = timeout_sec

    def _search_duckduckgo_html(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
        }
        try:
            resp = httpx.post(
                "https://html.duckduckgo.com/html/",
                data={"q": query, "kl": "tr-tr"},
                headers=headers,
                timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                follow_redirects=True,
                trust_env=True,
            )
            if resp.status_code != 200 or not resp.text:
                return []
            doc = lxml_html.fromstring(resp.text)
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
                        }
                    )
                if len(results) >= max_results:
                    break
            return results
        except Exception:
            return []

    def _search_duckduckgo_lite(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        headers = {"User-Agent": _USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9"}
        try:
            resp = httpx.post(
                "https://lite.duckduckgo.com/lite/",
                data={"q": query, "kl": "tr-tr"},
                headers=headers,
                timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                follow_redirects=True,
                trust_env=True,
            )
            if resp.status_code != 200 or not resp.text:
                return []
            doc = lxml_html.fromstring(resp.text)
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
                        }
                    )
                if len(results) >= max_results:
                    break
            return results
        except Exception:
            return []

    def _search_wikipedia_tr(self, query: str, max_results: int = 3) -> list[dict[str, str]]:
        headers = {"User-Agent": "IstanbulzeminAI/1.0"}
        try:
            resp = httpx.get(
                "https://tr.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "format": "json",
                    "utf8": 1,
                    "srlimit": max_results,
                },
                headers=headers,
                timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                trust_env=True,
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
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
                        }
                    )
            return out
        except Exception:
            return []

    def search(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        """Web araması yapar ve en alakalı herkese açık sonuçları döner."""
        clean_q = " ".join((query or "").split()).strip()
        if not clean_q:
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
        return results[:max_results]

    def fetch_page_excerpt(self, url: str, max_chars: int = 2400) -> str:
        """Güvenli web sayfasından temizlenmiş ana metin özeti çıkarır."""
        if not is_safe_public_url(url):
            return ""
        headers = {"User-Agent": _USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8"}
        try:
            resp = httpx.get(
                url,
                headers=headers,
                timeout=httpx.Timeout(min(self.timeout_sec, 10.0), connect=4.0),
                follow_redirects=True,
                trust_env=True,
            )
            if resp.status_code != 200 or not is_safe_public_url(str(resp.url)):
                return ""
            ctype = (resp.headers.get("content-type") or "").lower()
            if "html" not in ctype and "text/plain" not in ctype:
                return ""
            if "text/plain" in ctype:
                return " ".join(resp.text.split())[:max_chars]

            doc = lxml_html.fromstring(resp.text)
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
            joined = "\n".join(blocks)
            return joined[:max_chars]
        except Exception:
            return ""

    def search_and_extract(
        self,
        queries: Sequence[str] | list[str],
        max_results_per_query: int = 4,
        fetch_top_pages: int = 2,
    ) -> list[dict[str, Any]]:
        """Birden fazla web sorgusunu birleştirir, tekilleştirir ve üst sayfaların içeriğini okur."""
        merged: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for q in queries[:4]:
            for item in self.search(q, max_results=max_results_per_query):
                url = item["url"]
                if url not in seen_urls:
                    seen_urls.add(url)
                    merged.append(dict(item))

        fetched = 0
        for item in merged:
            if fetched >= fetch_top_pages:
                break
            excerpt = self.fetch_page_excerpt(item["url"], max_chars=2200)
            if excerpt:
                item["excerpt"] = excerpt
                fetched += 1
        return merged
