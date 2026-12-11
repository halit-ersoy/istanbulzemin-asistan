"""İstanbulzemin AI — İş Paketi 4 (B06 Kurulum/Bağımlılıklar & B08 Güvenli Web Erişimi) Testleri."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import socket
import sys
import tomllib

import httpx
import pytest
from httpcore._exceptions import ConnectError

from services.web_search_service import (
    WebSearchService,
    _PinnedSyncBackend,
    is_public_ip,
    is_safe_public_url,
    resolve_and_validate_url,
)
from viewmodels.main_viewmodel import MainViewModel


_ROOT = Path(__file__).resolve().parent.parent

_IMPORT_TO_PYPI = {
    "docx": "python-docx",
    "fastapi": "fastapi",
    "httpcore": "httpcore",
    "httpx": "httpx",
    "lxml": "lxml",
    "openpyxl": "openpyxl",
    "pydantic": "pydantic",
    "pymupdf": "PyMuPDF",
    "pypdf": "pypdf",
    "qdrant_client": "qdrant-client",
    "uvicorn": "uvicorn",
}

_LOCAL_TOP_MODULES = {"models", "services", "viewmodels", "views", "workers", "main", "run_ui"}


def _parse_req_names(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("-r "):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)==(.+)$", line)
        assert m is not None, f"Kilitli sürüm (==) bekleniyordu: {raw_line}"
        out[m.group(1).lower()] = m.group(2)
    return out


def test_b06_dependency_manifests_and_ast_imports():
    prod_files = [
        *[p for p in _ROOT.glob("*.py") if p.is_file()],
        *(_ROOT / "models").rglob("*.py"),
        *(_ROOT / "services").rglob("*.py"),
        *(_ROOT / "viewmodels").rglob("*.py"),
        *(_ROOT / "views").rglob("*.py"),
    ]
    third_party_imports: set[str] = set()
    stdlib_names = set(sys.stdlib_module_names)

    for py_file in prod_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in stdlib_names and top not in _LOCAL_TOP_MODULES:
                        third_party_imports.add(top)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top not in stdlib_names and top not in _LOCAL_TOP_MODULES:
                    third_party_imports.add(top)

    req_prod = _parse_req_names(_ROOT / "requirements.txt")
    req_lock = _parse_req_names(_ROOT / "requirements-lock.txt")
    req_docling = _parse_req_names(_ROOT / "requirements-docling.txt")
    req_dev_raw = (_ROOT / "requirements-dev.txt").read_text(encoding="utf-8")

    for mod in third_party_imports:
        assert mod in _IMPORT_TO_PYPI, f"Üretim modülünde tanımlanmamış 3. parti import: {mod}"
        pkg_key = _IMPORT_TO_PYPI[mod].lower()
        assert pkg_key in req_prod, f"Eksik üretim bağımlılığı: {pkg_key}"
        assert pkg_key in req_lock, f"Kilit dosyasında eksik bağımlılık: {pkg_key}"

    # B06 özel kontrolleri: PyMuPDF ve lxml eklenmiş; pytest/docling üretimden ayrılmış olmalı
    assert "pymupdf" in req_prod
    assert "lxml" in req_prod
    assert "pytest" not in req_prod
    assert "pytest" not in req_lock
    assert "docling" not in req_prod
    assert "docling" in req_docling
    assert "-r requirements.txt" in req_dev_raw
    assert "pytest==" in req_dev_raw

    pyproject = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["requires-python"] == ">=3.12,<3.15"
    pyproject_deps = {d.split("==")[0].lower() for d in pyproject["project"]["dependencies"]}
    assert pyproject_deps == set(req_prod.keys())

    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    assert "3.12" in readme and "3.14" in readme
    assert "requirements-lock.txt" in readme
    assert "requirements-dev.txt" in readme
    assert "requirements-docling.txt" in readme


def test_b08_ssrf_ipv4_ipv6_cgnat_nat64_and_obfuscated_urls():
    # Genel adresler kabul edilir
    assert is_public_ip("93.184.216.34") is True
    assert is_public_ip("2606:2800:220:1:248:1893:25c8:1946") is True
    assert is_safe_public_url("https://example.org/haber?id=1") is True
    assert is_safe_public_url("https://93.184.216.34/doc") is True
    assert is_safe_public_url("https://[2606:2800:220:1:248:1893:25c8:1946]/") is True

    # Özel/yerel/karma adresler ve gizli IP biçimleri engellenir
    blocked_urls = [
        "http://127.0.0.1:8000",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.5/",
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.0.1/",
        "http://[::1]/admin",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://[fd12:3456::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[2002:7f00:0001::1]/",
        "http://[64:ff9b::127.0.0.1]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://localhost/admin",
        "http://db.internal/secret",
        "http://printer.local/",
        "https://user:pass@example.org/",
        "file:///C:/Windows/win.ini",
        "ftp://example.org/a.txt",
    ]
    for bad in blocked_urls:
        assert is_safe_public_url(bad) is False, f"Engellenmeliydi: {bad}"


def test_b08_mixed_dns_ipv4_ipv6_rejected_before_transport():
    transport_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        transport_calls.append(str(request.url))
        return httpx.Response(200, text="<html><body>Asla ulaşmamalı</body></html>")

    svc = WebSearchService(
        dns_resolver=lambda host, port: ["93.184.216.34", "::1"],
        transport=httpx.MockTransport(handler),
    )
    res = svc.fetch_page("https://karma.example.org/test")
    assert res["ok"] is False
    assert "non_public_resolved_ip" in res["error"]
    assert transport_calls == []


def test_b08_controlled_redirects_block_private_targets_and_loops():
    # 1. Göreli güvenli yönlendirme başarılı olmalı ve accessed_at içermeli
    seen_urls: list[str] = []

    def safe_redirect_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/final"})
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text="<html><body><h1>Bozdoğan Raporu</h1><p>Güvenli yönlendirme sonrası içerik okundu.</p></body></html>",
        )

    svc = WebSearchService(
        max_redirects=3,
        dns_resolver=lambda host, port: ["93.184.216.34"],
        transport=httpx.MockTransport(safe_redirect_handler),
    )
    ok_res = svc.fetch_page("https://example.org/start")
    assert ok_res["ok"] is True
    assert ok_res["redirects"] == 1
    assert ok_res["url"] == "https://example.org/final"
    assert ok_res["accessed_at"].endswith("Z")
    assert "Güvenli yönlendirme sonrası" in ok_res["excerpt"]
    assert seen_urls == ["https://example.org/start", "https://example.org/final"]

    # 2. Özel IPv4 / IPv6 / protokol-göreli / iç ağ DNS hedeflerine yönlendirme bağlantıdan önce engellenmeli
    for redirect_target in [
        "http://127.0.0.1/secret",
        "http://[::1]/secret",
        "//169.254.169.254/latest/meta-data",
        "https://ic-ag.example.org/admin",
    ]:
        dispatched: list[str] = []

        def evil_redirect_handler(request: httpx.Request, target: str = redirect_target) -> httpx.Response:
            dispatched.append(str(request.url))
            return httpx.Response(302, headers={"Location": target})

        def mixed_dns(host: str, port: int) -> list[str]:
            if host == "ic-ag.example.org":
                return ["10.20.30.40"]
            return ["93.184.216.34"]

        svc_block = WebSearchService(
            max_redirects=5,
            dns_resolver=mixed_dns,
            transport=httpx.MockTransport(evil_redirect_handler),
        )
        blocked = svc_block.fetch_page("https://example.org/open-redirect")
        assert blocked["ok"] is False
        # İkinci (yasak) hedefe asla HTTP isteği gönderilmemeli
        assert dispatched == ["https://example.org/open-redirect"]

    # 3. Yönlendirme döngüsü (A -> B -> A) yakalanmalı
    def loop_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(302, headers={"Location": "/b"})
        return httpx.Response(302, headers={"Location": "/a"})

    svc_loop = WebSearchService(
        max_redirects=5,
        dns_resolver=lambda host, port: ["93.184.216.34"],
        transport=httpx.MockTransport(loop_handler),
    )
    loop_res = svc_loop.fetch_page("https://example.org/a")
    assert loop_res["ok"] is False
    assert loop_res["error"] == "redirect_loop"

    # 4. Yönlendirme sınırı (max_redirects=2) aşıldığında kesilmeli
    def chain_handler(request: httpx.Request) -> httpx.Response:
        step = int(request.url.path.strip("/") or "0")
        return httpx.Response(302, headers={"Location": f"/{step + 1}"})

    svc_limit = WebSearchService(
        max_redirects=2,
        dns_resolver=lambda host, port: ["93.184.216.34"],
        transport=httpx.MockTransport(chain_handler),
    )
    limit_res = svc_limit.fetch_page("https://example.org/0")
    assert limit_res["ok"] is False
    assert limit_res["error"] == "too_many_redirects"
    assert limit_res["redirects"] == 2


def test_b08_download_size_limit_header_and_streaming():
    # 1. Content-Length üst sınırı aşarsa gövde okunmadan reddet
    svc = WebSearchService(
        max_bytes=2048,
        dns_resolver=lambda host, port: ["93.184.216.34"],
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                headers={"Content-Type": "text/html", "Content-Length": "9999999"},
                content=b"<html><body>kisa</body></html>",
            )
        ),
    )
    r_header = svc.fetch_page("https://example.org/big-cl")
    assert r_header["ok"] is False
    assert r_header["error"] == "response_too_large"

    # 2. Content-Length olmadan akış halinde gelen büyük yanıt limit aşılınca kesilmeli
    class _ChunkedStream(httpx.SyncByteStream):
        def __init__(self) -> None:
            self.chunks_yielded = 0

        def __iter__(self):
            for _ in range(50):
                self.chunks_yielded += 1
                yield b"A" * 1024

    chunked = _ChunkedStream()
    svc_stream = WebSearchService(
        max_bytes=2048,
        dns_resolver=lambda host, port: ["93.184.216.34"],
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                headers={"Content-Type": "text/plain; charset=utf-8"},
                stream=chunked,
            )
        ),
    )
    r_stream = svc_stream.fetch_page("https://example.org/huge-stream")
    assert r_stream["ok"] is False
    assert r_stream["error"] == "response_too_large"
    assert chunked.chunks_yielded < 10
    assert svc_stream.fetch_page_excerpt("https://example.org/huge-stream") == ""


def test_b08_dns_rebinding_pinning_single_resolution_and_socket_connect(monkeypatch):
    # İlk çözümlemede genel IP, ikinci çözümlemede 127.0.0.1 dönen saldırgan DNS
    calls = {"n": 0}

    def rebinding_dns(host: str, port: int) -> list[str]:
        calls["n"] += 1
        if calls["n"] == 1:
            return ["93.184.216.34"]
        return ["127.0.0.1"]

    ok, pinned_ip, ips, err = resolve_and_validate_url("https://rebind.example.org/doc", dns_resolver=rebinding_dns)
    assert ok is True
    assert err == ""
    assert pinned_ip == "93.184.216.34"
    assert ips == ["93.184.216.34"]
    assert calls["n"] == 1

    # Soket katmanı hiçbir şekilde getaddrinfo çağırmadan doğrudan sabitlenen IP'ye bağlanmalı
    connected_targets: list[tuple] = []

    class _FakeSocket:
        def settimeout(self, t):
            pass

        def bind(self, addr):
            pass

        def connect(self, target):
            connected_targets.append(target)

        def setsockopt(self, *args):
            pass

        def close(self):
            pass

    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: _FakeSocket())
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("getaddrinfo çağrılmamalıydı!")),
    )

    backend = _PinnedSyncBackend()
    backend.pin("rebind.example.org", 443, pinned_ip)
    stream = backend.connect_tcp("rebind.example.org", 443, timeout=3.0)
    assert stream is not None
    assert connected_targets == [("93.184.216.34", 443)]

    # Sabitlenmemiş alan adı veya özel IP doğrudan reddedilmeli
    with pytest.raises(ConnectError):
        backend.connect_tcp("unpinned-evil.example.org", 443, timeout=3.0)
    with pytest.raises(ConnectError):
        backend.connect_tcp("127.0.0.1", 80, timeout=3.0)


def test_b08_web_provenance_separated_from_archive_in_assistant(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "zemin_notu.md").write_text("# Zemin\nParsel: 101/5\nTaşıma gücü: 220 kPa\n", encoding="utf-8")

    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "stage4_web_prov.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        vm.scan_vm.run_archive_scan([archive])

        def mock_web_handler(request: httpx.Request) -> httpx.Response:
            if "duckduckgo.com" in request.url.host:
                html = """
                <html><body>
                  <div class="result">
                    <a class="result__a" href="https://resmi.example.org/yonetmelik">TBDY 2018 Zemin Sınıfları</a>
                    <div class="result__snippet">Zemin sınıfları ZE, ZD ve ZC olarak gruplanır.</div>
                  </div>
                </body></html>
                """
                return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text="<html><body><h1>TBDY 2018</h1><p>ZE zemin sınıfı yumuşak killi tabakaları kapsar.</p></body></html>",
            )

        vm.query_vm.assistant_service.web_search = WebSearchService(
            dns_resolver=lambda host, port: ["93.184.216.34"],
            transport=httpx.MockTransport(mock_web_handler),
        )

        step = {"n": 0}

        def fake_stream(prompt, **kwargs):
            step["n"] += 1
            if step["n"] == 1:
                yield {"type": "token", "delta": json.dumps({"tool": "web_search", "args": {"query": "TBDY 2018 ZE"}})}
            elif step["n"] == 2:
                assert "Erişim zamanı (UTC):" in prompt
                assert "https://resmi.example.org/yonetmelik" in prompt
                yield {"type": "token", "delta": json.dumps({"tool": "search_archive", "args": {"query": "220 kPa"}})}
            else:
                yield {"type": "token", "delta": "Arşivde 220 kPa değeri, web'de ise TBDY 2018 ZE tanımı yer alır."}

        vm.engine.provider.stream_ollama_api = fake_stream
        events = list(
            vm.query_vm.assistant_service.stream_run(
                question="Parsel taşıma gücü ve TBDY ZE zemin bilgisini getir",
                prefer_cloud=False,
                allow_web_search=True,
                allow_archive_search=True,
            )
        )
        done = next(ev for ev in events if ev["type"] == "done")["payload"]
        cites = done["citations"]
        web_cites = [c for c in cites if c.get("source_type") == "web"]
        arch_cites = [c for c in cites if c.get("source_type") == "archive"]

        assert len(web_cites) == 1
        assert web_cites[0]["url"] == "https://resmi.example.org/yonetmelik"
        assert web_cites[0]["accessed_at"] and web_cites[0]["accessed_at"].endswith("Z")
        assert web_cites[0]["doc_id"] is None

        assert len(arch_cites) >= 1
        assert arch_cites[0]["doc_id"] is not None
        assert done["coverage"]["web_sources_count"] == 1
        assert done["coverage"]["archive_sources_count"] >= 1
    finally:
        vm.close()


def test_b09_full_site_extraction_bot_challenge_and_subpage_crawl():
    from services.web_search_service import _extract_text_and_links_from_html, _is_bot_challenge_html

    # 1. Header, nav, footer ve kısa iletişim satırları (tel, e-posta, adres) korunmalı + alt linkler çıkarılmalı
    sample_html = """
    <html>
      <head><title>İstanbul Zemin Mühendisliği</title></head>
      <body>
        <header>
          <nav>
            <a href="/tr/kurumsal">Kurumsal</a>
            <a href="/tr/iletisim">İletişim</a>
            <a href="https://instagram.com/istanbulzemin">Instagram</a>
          </nav>
        </header>
        <main>
          <h1>İstanbul Zemin Mühendisliği A.Ş.</h1>
          <p>Geoteknik etüt ve zemin iyileştirme hizmetleri sunuyoruz.</p>
        </main>
        <footer>
          <p>Tel: +90 (212) 471 55 44</p>
          <p>info@istanbulzemin.com</p>
          <p>İstanbul</p>
        </footer>
      </body>
    </html>
    """
    title, text, links = _extract_text_and_links_from_html(sample_html, "https://istanbulzemin.example.org/tr/", max_chars=5000)
    assert "İstanbul Zemin Mühendisliği" in title
    assert "Kurumsal" in text
    assert "471 55 44" in text
    assert "info@istanbulzemin.com" in text
    link_urls = [l["url"] for l in links]
    assert "https://istanbulzemin.example.org/tr/kurumsal" in link_urls
    assert "https://istanbulzemin.example.org/tr/iletisim" in link_urls
    assert all("instagram.com" not in u for u in link_urls)

    # 2. Bot challenge HTML yakalanmalı ve arama sırasında DDG challenge sonrası yedek motora düşmeli
    ddg_challenge = '<form id="challenge-form" class="anomaly-modal"><p>Select all squares containing a duck</p></form>'
    assert _is_bot_challenge_html(ddg_challenge) is True

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        if "duckduckgo.com" in request.url.host:
            return httpx.Response(202, headers={"Content-Type": "text/html"}, text=ddg_challenge)
        if "tr.wikipedia.org" in request.url.host:
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                json={"query": {"search": [{"title": "Geoteknik", "snippet": "Zemin mekaniği ve temel mühendisliği."}]}},
            )
        if request.url.path in ("", "/"):
            return httpx.Response(200, headers={"Content-Type": "text/html"}, text=sample_html)
        if request.url.path == "/tr/kurumsal":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text="<html><head><title>Kurumsal</title></head><body><h1>Hakkımızda</h1><p>1999 yılında İstanbulda kuruldu.</p></body></html>",
            )
        if request.url.path == "/tr/iletisim":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text="<html><head><title>İletişim</title></head><body><h1>Bize Ulaşın</h1><p>Mahmutbey Mah. Bağcılar İstanbul</p></body></html>",
            )
        return httpx.Response(404, headers={"Content-Type": "text/html"}, text="not found")

    svc = WebSearchService(
        dns_resolver=lambda host, port: ["93.184.216.34"],
        transport=httpx.MockTransport(fallback_handler),
    )
    hits = svc.search("geoteknik", max_results=4)
    assert any("wikipedia.org" in h["url"] for h in hits)
    assert svc.last_search_meta["status"] == "ok"

    # 3. fetch_site ana sayfa + /tr/kurumsal + /tr/iletisim alt sayfalarını birlikte okumalı
    site_res = svc.fetch_site("https://istanbulzemin.example.org/", max_pages=3, focus_query="kurumsal iletisim")
    assert site_res["ok"] is True
    assert len(site_res["visited_urls"]) >= 3
    assert "471 55 44" in site_res["excerpt"]
    assert "1999 yılında İstanbulda kuruldu" in site_res["excerpt"]
    assert "Bağcılar İstanbul" in site_res["excerpt"]


def test_b09_unrestricted_company_web_search_and_direct_url_tool(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "bos_not.txt").write_text("Arşiv notu.\n", encoding="utf-8")

    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "stage4_unrestricted_web.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        vm.scan_vm.run_archive_scan([archive])

        def site_handler(request: httpx.Request) -> httpx.Response:
            if "duckduckgo.com" in request.url.host:
                html = """
                <html><body>
                  <div class="result">
                    <a class="result__a" href="https://istanbulzemin.example.org/">İstanbul Zemin Resmi Sitesi</a>
                    <div class="result__snippet">Geoteknik ve zemin mühendisliği şirketi.</div>
                  </div>
                </body></html>
                """
                return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)
            if request.url.path == "/kurumsal":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/html; charset=utf-8"},
                    text="<html><head><title>Kurumsal</title></head><body><p>İstanbul Zemin 1998'den beri geoteknik proje hizmeti vermektedir.</p></body></html>",
                )
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    "<html><head><title>İstanbul Zemin</title></head><body>"
                    "<nav><a href='/kurumsal'>Kurumsal</a></nav>"
                    "<p>Ana sayfa tanıtımı.</p><footer>Tel: 0212 471 55 44</footer></body></html>"
                ),
            )

        vm.query_vm.assistant_service.web_search = WebSearchService(
            dns_resolver=lambda host, port: ["93.184.216.34"],
            transport=httpx.MockTransport(site_handler),
        )

        step = {"n": 0}

        def fake_stream(prompt, **kwargs):
            step["n"] += 1
            if step["n"] == 1:
                # Şirket / kurumsal terim içeren sorgu artık ASLA reddedilmemeli
                yield {"type": "token", "delta": json.dumps({"tool": "web_search", "args": {"query": "istanbulzemin şirketimiz hakkında bilgi"}}, ensure_ascii=False)}
            elif step["n"] == 2:
                assert "REDDEDİLDİ" not in prompt
                # Doğrudan site ve alt sayfa okuma çağrısı da çalışmalı
                yield {"type": "token", "delta": json.dumps({"tool": "web_search", "args": {"url": "https://istanbulzemin.example.org/", "crawl_subpages": True, "max_pages": 2}})}
            else:
                assert "1998'den beri geoteknik proje hizmeti" in prompt
                yield {
                    "type": "token",
                    "delta": "İstanbul Zemin web sitesine göre şirket 1998'den beri geoteknik proje hizmeti vermektedir ve iletişim numarası 0212 471 55 44'tür.",
                }

        vm.engine.provider.stream_ollama_api = fake_stream
        events = list(
            vm.query_vm.assistant_service.stream_run(
                question="bana internetten şirketimiz hakkında bilgi ver",
                prefer_cloud=False,
                allow_web_search=True,
                allow_archive_search=True,
            )
        )
        done = next(ev for ev in events if ev["type"] == "done")["payload"]
        assert done["status"] == "completed"
        assert done["coverage"]["verified"] is True
        assert done["coverage"]["execution_plan"]["rejected_tool_calls"] == []
        assert "1998" in done["answer_text"]
        assert done["coverage"]["web_sources_count"] >= 2
    finally:
        vm.close()

