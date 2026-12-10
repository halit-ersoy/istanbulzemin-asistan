"""Gerçek Chrome tarayıcısı (CDP) ile uçtan uca etkileşimli soru kartı kabul testleri.

İzole geçici SQLite ve arşiv üzerinde yerel bir uvicorn sunucusu başlatır; canlı 3 GB pilota dokunmaz.
Kapsam:
1. İlk canlı akışta kart görünürlüğü, 'Kanıtlar' üstü yerleşim, PDF/Excel düğmelerinin gizlenmesi,
   çoklu adayda arama ve daraltma.
2. 'İncele' ile belge açma (seçimi değiştirmeden), 'Bu kaynağı seç ve soruya dön' akışı,
   genel 'Kanıtlar' listesinden açılan ilgisiz belgenin seçim adayı olmaması,
   incelenenden FARKLI kaynağı seçip kaydetme.
3. Sayfa yenileme ve sohbet geçmişinden yeniden açmada kartın kalıcılığı.
4. 'Yanıtı kaydet ve devam et' çift tıklamada idempotent tek PDF üretimi ve seçilen kaynağın T.C.'si.
5. 'Numarayı kendim gireceğim' (satır içi maskeli giriş + doğrudan odak) ve 'PDF’de boş bırak'.
6. Kart yüklenemezse 'Seçenekler yüklenemedi — yeniden yükle' uyarısı ve sunucudan kurtarma.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pymupdf
import pytest
import uvicorn

from models.catalog_model import normalize_turkish
from models.schemas import (
    ConfidentialityLevel,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app

VALID_TC_1 = "10000000146"
VALID_TC_2 = "20000000282"
VALID_TC_3 = "30000000328"

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def _find_browser_exe() -> str | None:
    return next((p for p in CHROME_CANDIDATES if Path(p).exists()), None)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _MinimalWS:
    """Yerel CDP bağlantısı için sıfır bağımlılıklı RFC 6455 istemcisi."""

    def __init__(self, ws_url: str, timeout: float = 20.0) -> None:
        u = urlparse(ws_url)
        host = u.hostname or "127.0.0.1"
        port = u.port or 80
        path = u.path + (f"?{u.query}" if u.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket handshake closed")
            buf += chunk
        header_part, self._extra = buf.split(b"\r\n\r\n", 1)
        if b"101" not in header_part.splitlines()[0]:
            raise RuntimeError(f"CDP handshake failed: {header_part!r}")

    def _recv_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._extra:
            take = min(n, len(self._extra))
            out.extend(self._extra[:take])
            self._extra = self._extra[take:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise EOFError("CDP WebSocket closed")
            out.extend(chunk)
        return bytes(out)

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        fragments = bytearray()
        fin = False
        while not fin:
            b1, b2 = self._recv_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            data = self._recv_exact(length)
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                raise EOFError("WebSocket close")
            if opcode == 0x9:
                self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                fin = False
                continue
            if opcode in (0x1, 0x2, 0x0):
                fragments.extend(data)
            else:
                fin = False
        return fragments.decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


class _CDPBrowser:
    def __init__(self, width: int = 1440, height: int = 1040) -> None:
        self.port = _find_free_port()
        self.width = width
        self.height = height
        self.user_dir = tempfile.mkdtemp(prefix="iz_e2e_cdp_")
        self.proc: subprocess.Popen | None = None
        self.ws: _MinimalWS | None = None
        self._msg_id = 0
        self.exceptions: list[str] = []

    def __enter__(self) -> "_CDPBrowser":
        exe = _find_browser_exe()
        if not exe:
            pytest.skip("Chrome veya Edge tarayıcısı bulunamadı.")
        self.proc = subprocess.Popen(
            [
                exe,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={self.user_dir}",
                f"--window-size={self.width},{self.height}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ws_url = None
        for _ in range(60):
            try:
                targets = json.loads(
                    urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json", timeout=1).read().decode()
                )
                page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                if page:
                    ws_url = page["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            raise RuntimeError("Chrome CDP bağlantısı kurulamadı.")
        self.ws = _MinimalWS(str(ws_url), timeout=20.0)
        self.send("Page.enable")
        self.send("Runtime.enable")
        self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": self.width,
                "height": self.height,
                "deviceScaleFactor": 1,
                "mobile": False,
            },
        )
        return self

    def __exit__(self, *args: Any) -> None:
        if self.ws:
            self.ws.close()
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.ws is not None
        self._msg_id += 1
        cid = self._msg_id
        self.ws.send_text(json.dumps({"id": cid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv_text())
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result") or {}
            if msg.get("method") == "Runtime.exceptionThrown":
                det = msg.get("params", {}).get("exceptionDetails") or {}
                exc = det.get("exception") or {}
                self.exceptions.append(f"{det.get('text')}: {exc.get('description') or exc.get('value') or ''}")

    def navigate(self, url: str) -> None:
        self.send("Page.navigate", {"url": url})
        self.wait_for("document.readyState === 'complete'", timeout=10.0)

    def reload(self) -> None:
        self.send("Page.reload", {"ignoreCache": False})
        time.sleep(0.35)
        self.wait_for("document.readyState === 'complete'", timeout=10.0)

    def eval_js(self, expr: str) -> Any:
        res = self.send(
            "Runtime.evaluate",
            {
                "expression": expr,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS eval error: {res['exceptionDetails']}")
        return (res.get("result") or {}).get("value")

    def wait_for(self, js_cond: str, timeout: float = 12.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.eval_js(js_cond):
                    return True
            except Exception:
                pass
            time.sleep(0.12)
        return False

    def screenshot(self, out_path: Path) -> Path:
        res = self.send("Page.captureScreenshot", {"format": "png"})
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(res["data"]))
        return out_path


def _seed_doc(
    vm: MainViewModel,
    archive_dir: Path,
    *,
    file_name: str,
    chunks: list[tuple[int, str]],
    modified_at: str,
    version_number: int = 1,
    category: FileCategory = FileCategory.PDF,
) -> tuple[int, int]:
    fpath = archive_dir / file_name
    full_text = "\n".join(t for _, t in chunks)
    fpath.write_text(full_text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fpath),
        name=file_name,
        extension=fpath.suffix.lower() or ".pdf",
        category=category,
        size_bytes=fpath.stat().st_size,
        modified_at=modified_at,
        sha256=f"sha-{file_name}-v{version_number}-{len(full_text)}",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="E2E test belgesi",
    )
    doc_id = vm.engine.catalog.upsert_document(rec, [], [])
    ver = vm.engine.catalog.get_active_document_version(doc_id)
    assert ver is not None
    version_id = int(ver["id"])
    conn = vm.engine.catalog._conn
    conn.execute(
        "UPDATE document_versions SET version_number = ?, modified_at = ? WHERE id = ?",
        (int(version_number), modified_at, version_id),
    )
    conn.execute("UPDATE documents SET modified_at = ? WHERE id = ?", (modified_at, doc_id))
    offset = 0
    for idx, (page_no, txt) in enumerate(chunks):
        conn.execute(
            """
            INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                version_id,
                idx,
                txt,
                normalize_turkish(txt.lower()),
                offset,
                offset + len(txt),
                int(page_no),
            ),
        )
        offset += len(txt) + 1
    conn.commit()
    return doc_id, version_id


def _extract_pdf_text(pdf_path: str | Path) -> str:
    doc = pymupdf.open(str(pdf_path))
    try:
        return "\n".join((p.get_text("text") or "") for p in doc)
    finally:
        doc.close()


class _TestServer:
    def __init__(self, app: Any) -> None:
        self.port = _find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "_TestServer":
        self.thread.start()
        for _ in range(60):
            try:
                urllib.request.urlopen(f"{self.base_url}/api/chats", timeout=1)
                return self
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("Test uvicorn sunucusu başlatılamadı.")

    def __exit__(self, *args: Any) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


def test_browser_opens_cited_locations_and_separates_file_status(tmp_path: Path):
    from services.response_contract import enrich_citations

    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "sources.db")
    install_offline_mock_provider(vm)
    try:
        pdf, old_version = _seed_doc(vm, archive, file_name="Rapor.pdf", modified_at="2026-04-10T09:00:00",
                                     chunks=[(1, "Kapak sayfası"), (2, "Eski su seviyesi 4,2 m.")])
        _, current_version = _seed_doc(vm, archive, file_name="Rapor.pdf", modified_at="2026-04-11T09:00:00",
                                      version_number=2, chunks=[(2, "Yeni su seviyesi 8 m.")])
        with pymupdf.open() as document:
            document.new_page()
            document.new_page().insert_text((72, 72), "8 m")
            document.save(archive / "Rapor.pdf")
        conn = vm.engine.catalog._conn
        conn.execute("UPDATE document_versions SET sha256 = ? WHERE id = ?",
                     (vm.engine.filesystem.compute_sha256(archive / "Rapor.pdf"), current_version))
        book, book_version = _seed_doc(vm, archive, file_name="Olcum.xlsx", modified_at="2026-04-12T09:00:00",
                                      category=FileCategory.EXCEL, chunks=[(1, "Ölçüm verisi")])
        conn.executemany("""
            INSERT INTO cells (doc_id, version_id, sheet_name, cell_address, row_index, col_index, raw_value, data_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'number')
        """, [(book, book_version, "Yeraltı Suyu", "B4", 4, 2, "4,2"),
              (book, book_version, "Yeraltı Suyu", "B5", 5, 2, "8"),
              (book, book_version, "Başka Sayfa", "B4", 4, 2, "999")])
        conn.commit()
        historical = enrich_citations([{"doc_id": pdf, "version_id": old_version, "chunk_index": 0}], vm.engine.catalog)
        assert historical[0]["page_number"] == 1
        unlocated = enrich_citations([{"doc_id": book, "version_id": book_version}], vm.engine.catalog)
        assert unlocated[0]["cell_address"] is None
        sources = [
            {"doc_id": pdf, "version_id": old_version, "file_name": "Rapor.pdf", "page_number": 2,
             "excerpt": "Eski su seviyesi 4,2 m."},
            {"doc_id": book, "version_id": book_version, "file_name": "Olcum.xlsx", "cell_address": "'Yeraltı Suyu'!B4:B5"},
            {"doc_id": pdf, "version_id": current_version, "file_name": "Rapor.pdf", "page_number": 2},
        ]
        answer = (f"[Ölçüm, s. 2](#source:doc={pdf}&ver={old_version})\n\n`Olcum.xlsx`\n\n"
                  "---\n\n**Dayanak Kaynaklar:**\n- `Rapor.pdf` (doc_id=123)\n\nÖzet.pdf hazır.")
        response = {"answer": answer,
                    "sources": sources, "status": "partial", "coverage": {"verified": False, "missing_evidence": True},
                    "fileExports": [{"download_url": "/api/export/file/example.pdf", "file_name": "Özet.pdf"}]}
        with _TestServer(create_app(vm)) as srv, _CDPBrowser() as browser:
            browser.navigate(f"{srv.base_url}/#research")
            assert browser.wait_for("document.body.dataset.screen === 'research' && typeof renderCompletedAnswer === 'function'", timeout=8.0)
            browser.eval_js(f"""(() => {{
                const turn = document.createElement('div');
                turn.className = 'chat-turn assistant';
                document.getElementById('answer').append(turn);
                renderCompletedAnswer({{...{json.dumps(response)}, target:turn}});
            }})()""")
            assert browser.eval_js("document.querySelector('.file-status-pill').innerText") == "PDF hazır"
            assert browser.eval_js("document.querySelector('.verification-pill').innerText") == "Kanıt doğrulaması eksik"
            assert browser.eval_js("document.querySelector('.answer-status-note').innerText").endswith("kanıt bulunamadı.")
            assert browser.eval_js("document.querySelector('.answer-content').innerText.endsWith('Özet.pdf hazır.')")
            assert not browser.eval_js("document.querySelector('.answer-content').innerText.includes('Dayanak Kaynaklar')")
            assert browser.eval_js("document.querySelectorAll('.evidence-chip').length") == len(sources)
            browser.eval_js("document.querySelector('.inline-source-link').click()")
            assert browser.wait_for("document.querySelector('#source-text mark')?.textContent === 'Eski su seviyesi 4,2 m.'")
            assert browser.eval_js("document.getElementById('source-text').textContent") == "Eski su seviyesi 4,2 m."
            assert browser.eval_js("document.getElementById('source-pdf-page').hidden") is True
            browser.eval_js("document.getElementById('source-close').click(); document.querySelectorAll('.inline-source-link')[1].click()")
            assert browser.wait_for("!document.getElementById('source-cells').hidden")
            assert browser.eval_js("Array.from(document.querySelectorAll('#source-cells tbody tr'), r => [r.cells[0].textContent,r.cells[2].textContent])") == [["B4", "4,2"], ["B5", "8"]]
            browser.eval_js("document.getElementById('source-close').click(); document.querySelectorAll('.evidence-chip')[2].click()")
            assert browser.wait_for("document.getElementById('source-text').textContent === 'Yeni su seviyesi 8 m.'")
            pdf_href = browser.eval_js("document.getElementById('source-pdf-page').href")
            assert f"/versions/{current_version}/original?inline_pdf=true#page=2" in pdf_href
            with urllib.request.urlopen(pdf_href.split('#')[0], timeout=5) as result:
                assert result.headers.get_content_type() == "application/pdf"
                assert result.headers["Content-Disposition"].startswith("inline")
            browser.eval_js("document.getElementById('source-close').click()")
            browser.eval_js(f"""renderCompletedAnswer({{
                ...{json.dumps(response)}, target:document.querySelector('.chat-turn.assistant:has(.file-status-pill)'),
                status:'completed', coverage:{{verified:true, knowledge_type:'archive'}}
            }})""")
            assert browser.eval_js("document.querySelector('.verification-pill').innerText") == "Kanıt doğrulandı"
            assert browser.eval_js("document.querySelector('.file-status-pill').closest('.meta').getBoundingClientRect().height > 1")
    finally:
        vm.close()


def test_browser_continues_partial_answers_from_original_turn(tmp_path: Path, monkeypatch):
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "continuations.db")
    install_offline_mock_provider(vm)
    try:
        doc, old = _seed_doc(vm, archive, file_name="Temel.pdf", modified_at="2026-04-10T09:00:00",
                             chunks=[(1, "Önceki temel raporu")])
        _, new = _seed_doc(vm, archive, file_name="Temel.pdf", modified_at="2026-04-11T09:00:00",
                           version_number=2, chunks=[(2, "Güncel temel raporu")])
        other, _ = _seed_doc(vm, archive, file_name="Diğer.pdf", modified_at="2026-04-12T09:00:00",
                             chunks=[(1, "Diğer proje")])
        catalog = vm.engine.catalog
        session = catalog.create_chat_session()["id"]
        original = catalog.append_chat_message(session, "user", "Özgün soru: proje zemin raporunda temel tipi nedir?")
        cites = [{"doc_id": doc, "version_id": version, "file_name": "Temel.pdf", "page_number": 1}
                 for version in (old, new)]
        prior = catalog.append_chat_message(
            session, "assistant", "Kısmi bulgu", status="partial", citations=cites,
            coverage={"partial_followup": {"projects": [{"doc_id": doc, "label": "Kuzey Projesi"},
                                                       {"doc_id": other, "label": "Güney Projesi"}],
                                           "unreadable_doc_ids": [other]}},
        )
        questions, reads, retries = [], [], []

        def fake_stream(question, **kwargs):
            questions.append(question)
            reads.append(kwargs["continuation_reads"])
            yield {"type": "done", "payload": {"answer_text": "Devam yanıtı.", "status": "completed"}}

        def reprocess(path, *, reextract, cancel_check):
            assert reextract and not cancel_check()
            retries.append(path.name)
            return {"version_id": 42}

        monkeypatch.setattr(vm.query_vm.assistant_service, "stream_run", fake_stream)
        monkeypatch.setattr(vm.engine.ingestion_service, "ingest_file", reprocess)
        with _TestServer(create_app(vm)) as srv, _CDPBrowser() as browser:
            browser.navigate(f"{srv.base_url}/#research")
            browser.eval_js(f"openChatSession({json.dumps(session)})")
            panel = f"[data-message-id='{prior['id']}'] .partial-actions"
            assert browser.wait_for(f"document.querySelectorAll({json.dumps(panel + ' > button')}).length === 3")
            assert browser.eval_js(f"Array.from(document.querySelectorAll({json.dumps(panel + ' > button')}), b=>b.textContent)") == [
                "Projeyi Seç", "Sürümleri Karşılaştır", "Belgeyi Yeniden İşle"
            ]
            browser.eval_js(f"""(() => {{
                document.getElementById('query').value='Gönderilmemiş taslak';
                const panel=document.querySelector({json.dumps(panel)});
                panel.querySelector('button').click();
                const select=panel.querySelector('select');
                select.value='1';select.dispatchEvent(new Event('change'));
                panel.querySelector('.partial-action-options button').click();
            }})()""")
            assert browser.wait_for("document.querySelector('#answer').innerText.includes('Devam yanıtı.') && !state.chatBusy")
            assert browser.eval_js("document.getElementById('query').value") == "Gönderilmemiş taslak"
            browser.eval_js("Array.from(document.querySelectorAll('#answer button')).find(b=>b.textContent==='Önceki yanıta dön').click()")
            assert browser.eval_js(f"document.querySelector(\"[data-message-id='{prior['id']}'] .answer-evidence-bar\").open")
            for index, count in [(1, 2), (2, 3)]:
                browser.eval_js(f"document.querySelectorAll({json.dumps(panel + ' > button')})[{index}].click()")
                assert browser.wait_for(f"document.querySelectorAll('.chat-turn.assistant .answer-content p').length >= {count+1} && !state.chatBusy")

        assert all(original["content"] in question for question in questions)
        assert "Güney Projesi" in questions[0]
        assert f"{new}, {old}" in questions[1]
        assert [r["version_id"] for r in reads[1]] == [new, old]
        assert retries == ["Diğer.pdf"] and "version_id=42" in questions[2]
        messages = catalog.get_chat_session(session)["messages"]
        assert messages[1]["citations"] == cites
        assert messages[-1]["coverage"]["continued_from_message_id"] == prior["id"]
        assert messages[-1]["coverage"]["original_user_message_id"] == original["id"]
    finally:
        vm.close()


def test_version_continuation_reads_both_exact_snapshots_before_synthesis(tmp_path: Path):
    from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
    from tests.test_multi_person_profile_010 import _build_temp_app

    _, vm, _ = _build_temp_app(tmp_path)
    try:
        archive = tmp_path / "archive"
        doc, old = _seed_doc(vm, archive, file_name="Temel.pdf", modified_at="2026-04-10T09:00:00",
                             chunks=[(1, "Önceki rapor: radye temel önerildi.")])
        _, new = _seed_doc(vm, archive, file_name="Temel.pdf", modified_at="2026-04-11T09:00:00",
                           version_number=2, chunks=[(1, "Güncel rapor: kazıklı temel önerildi.")])
        prompts = []

        def respond(prompt, call):
            prompts.append(prompt)
            return "İlk sürümde radye temel, güncel sürümde kazıklı temel önerilmiştir."

        vm.engine.provider = _ScriptedAssistantProvider(respond)
        events = list(vm.query_vm.assistant_service.stream_run(
            "Temel önerisini sürümler arasında karşılaştır.", allow_web_search=False,
            continuation_reads=[{"doc_id": doc, "version_id": old}, {"doc_id": doc, "version_id": new}],
        ))
        assert "Önceki rapor: radye temel önerildi." in prompts[0]
        assert "Güncel rapor: kazıklı temel önerildi." in prompts[0]
        assert {source["version_id"] for source in next(e["sources"] for e in events if e["type"] == "sources")} == {old, new}
        statuses = [e for e in events if e.get("type") == "status"]
        assert {"document_read", "verification"} <= {s.get("phase") for s in statuses}
        assert all(isinstance(s.get("phase_timings_ms"), dict) for s in statuses if s.get("phase") == "document_read")
        done_payload = next(e["payload"] for e in events if e.get("type") == "done")
        assert {"document_read", "answer_generation", "verification"} <= set(done_payload["coverage"]["phase_timings_ms"])
    finally:
        vm.close()


def test_browser_question_card_e2e_full_flows(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir(exist_ok=True)
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    export_dir.mkdir(exist_ok=True)
    desktop_dir.mkdir(exist_ok=True)

    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "browser_e2e.db")
    install_offline_mock_provider(vm)
    vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
    vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
    vm.query_vm.assistant_service.python_executor.export_dir = export_dir
    vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

    # Varsayılan kurum profili (T.C. zorunlu)
    vm.query_vm.create_org_profile(
        legal_name="Kuzey Zemin Mühendislik İnşaat A.Ş.",
        address="Maslak / İstanbul",
        signatory_name="Mehmet Demir",
        signatory_title="Genel Müdür",
        require_tc_kimlik=True,
        is_default=True,
    )

    # 7 çelişen T.C. kaynağı (>5 olduğundan arama ve daraltma da test edilir!)
    _seed_doc(
        vm,
        archive,
        file_name="SGK_Ise_Giris_2025.pdf",
        modified_at="2025-03-14T09:00:00",
        version_number=1,
        chunks=[
            (
                2,
                "SGK İşe Giriş Bildirgesi\n"
                "Firma: Kuzey Zemin Mühendislik İnşaat A.Ş.\n"
                "Proje: RAMS Ayazağa Şantiyesi\n"
                f"Adı Soyadı: Nuri Şahin\nT.C. Kimlik No: {VALID_TC_1}\n"
                "Görev: Şantiye Şefi",
            )
        ],
    )
    _seed_doc(
        vm,
        archive,
        file_name="Personel_Kaydi_2026.pdf",
        modified_at="2026-04-18T11:30:00",
        version_number=2,
        chunks=[
            (
                4,
                "Personel Özlük Kaydı\n"
                "Proje: Kartal Metro Şantiyesi\n"
                f"Adı Soyadı: Nuri Şahin\nT.C. Kimlik No: {VALID_TC_2}\n"
                "Görev: Şantiye Şefi",
            )
        ],
    )
    for yr in (2020, 2021, 2022, 2023, 2024):
        _seed_doc(
            vm,
            archive,
            file_name=f"Muhtasar_Dokumu_{yr}.xlsx",
            modified_at=f"{yr}-11-15T10:00:00",
            version_number=1,
            category=FileCategory.EXCEL,
            chunks=[
                (
                    1,
                    f"Muhtasar Dökümü {yr}\nAdı Soyadı: Nuri Şahin\nT.C. Kimlik No: {VALID_TC_2}\nProje: RAMS Ayazağa Şantiyesi",
                )
            ],
        )

    # Genel 'Kanıtlar' listesinde çıkacak ancak T.C. adayı OLMAYAN ilgisiz/ek belge
    unrelated_doc_id, _ = _seed_doc(
        vm,
        archive,
        file_name="Santiye_Genel_Bilgi_Notu.pdf",
        modified_at="2026-01-10T08:00:00",
        version_number=1,
        chunks=[
            (
                1,
                "RAMS Ayazağa Şantiyesi Genel Bilgi Notu\n"
                "Şantiye koordinasyon toplantısı notları; görevli personel: Nuri Şahin.\n"
                "Bu belgede kimlik numarası yer almaz.",
            )
        ],
    )

    shots_dir_env = os.getenv("IZ_CAPTURE_E2E_SHOTS", "").strip()
    shots_dir = Path(shots_dir_env) if shots_dir_env else (tmp_path / "shots")

    app = create_app(vm)
    try:
        with _TestServer(app) as srv:
            # 0. Cache-busting & no-cache header doğrulaması
            with urllib.request.urlopen(f"{srv.base_url}/", timeout=5) as resp:
                home_html = resp.read().decode("utf-8")
                cc_home = (resp.headers.get("Cache-Control") or "").lower()
                assert "no-cache" in cc_home
                assert "/static/dashboard.js?v=" in home_html
                assert "/static/dashboard.css?v=" in home_html
            with urllib.request.urlopen(f"{srv.base_url}/static/dashboard.js", timeout=5) as resp_js:
                cc_js = (resp_js.headers.get("Cache-Control") or "").lower()
                assert "no-cache" in cc_js

            with _CDPBrowser(width=1440, height=1040) as b:
                # 1. Canlı sohbet akışıyla ilk soru ekranını üret
                b.navigate(f"{srv.base_url}/#research")
                assert b.wait_for("document.getElementById('query') !== null", timeout=8.0)

                prompt_str = "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz, PDF olarak kaydet"
                b.eval_js(
                    f"""(() => {{
                        const q = document.getElementById('query');
                        q.value = {json.dumps(prompt_str)};
                        document.getElementById('query-form').requestSubmit();
                    }})()"""
                )
                assert b.wait_for("document.querySelectorAll('.question-card.is-source-selection').length === 1", timeout=12.0)

                # Kartın görünürlüğü, başlığı, Kanıtlar üstündeki konumu, daraltma/arama ve PDF/Excel düğmelerinin yokluğu
                initial_check = b.eval_js(
                    """(() => {
                        const card = document.querySelector('.question-card.is-source-selection');
                        const title = card.querySelector('.question-card-title')?.textContent?.trim();
                        const ev = document.querySelector('.answer-evidence-bar');
                        const cardRect = card.getBoundingClientRect();
                        const evRect = ev ? ev.getBoundingClientRect() : null;
                        const allRows = Array.from(card.querySelectorAll('.question-source-row'));
                        const visibleRows = allRows.filter(r => !r.hidden);
                        const inspectBtns = card.querySelectorAll('.question-inspect-btn').length;
                        const hasSearch = Boolean(card.querySelector('.question-source-search'));
                        const toggleTxt = card.querySelector('.question-source-toggle')?.textContent?.trim() || '';
                        const altTexts = Array.from(card.querySelectorAll('.question-alt-label')).map(x => x.textContent.trim());
                        const saveBtn = card.querySelector('.question-save-btn');
                        const saveRect = saveBtn ? saveBtn.getBoundingClientRect() : null;
                        const actionBtns = Array.from(document.querySelectorAll('.answer-actions button')).map(x => x.textContent.trim());
                        const fullText = document.body.innerText;
                        return {
                            title,
                            cardW: cardRect.width,
                            cardH: cardRect.height,
                            aboveEvidence: evRect ? (cardRect.bottom <= evRect.top + 4) : true,
                            totalRows: allRows.length,
                            visibleRows: visibleRows.length,
                            inspectBtns,
                            hasSearch,
                            toggleTxt,
                            altTexts,
                            saveText: saveBtn ? saveBtn.textContent.trim() : '',
                            saveVisible: saveRect ? (saveRect.width > 80 && saveRect.height > 20) : false,
                            actionBtns,
                            hasRawTc1: fullText.includes('"""
                    + VALID_TC_1
                    + """'),
                            hasRawTc2: fullText.includes('"""
                    + VALID_TC_2
                    + """'),
                        };
                    })()"""
                )
                assert initial_check["title"] == "Bu belge için hangi kaynağı kullanalım?"
                assert initial_check["cardW"] > 250 and initial_check["cardH"] > 150
                assert initial_check["aboveEvidence"] is True
                assert initial_check["totalRows"] == 7
                assert initial_check["visibleRows"] == 5
                assert initial_check["inspectBtns"] == 7
                assert initial_check["hasSearch"] is True
                assert "Diğer 2 kaynağı göster" in initial_check["toggleTxt"]
                assert "Numarayı kendim gireceğim" in initial_check["altTexts"]
                assert "PDF’de boş bırak" in initial_check["altTexts"]
                assert initial_check["saveText"] == "Yanıtı kaydet ve devam et"
                assert initial_check["saveVisible"] is True
                assert "PDF İndir" not in initial_check["actionBtns"]
                assert "Excel İndir" not in initial_check["actionBtns"]
                assert "Masaüstüne Kaydet" not in initial_check["actionBtns"]
                assert initial_check["hasRawTc1"] is True and initial_check["hasRawTc2"] is True

                # Ekran görüntüsü 1: İlk soru ekranı
                b.eval_js("document.querySelector('.question-card').scrollIntoView({block:'center'})")
                time.sleep(0.15)
                b.screenshot(shots_dir / "01_ilk_soru_ekrani.png")

                # 2. Arama filtresi doğrulaması (alternatifler ve kaydet düğmesi kaybolmamalı)
                b.eval_js(
                    """(() => {
                        const s = document.querySelector('.question-source-search');
                        s.value = '2024';
                        s.dispatchEvent(new Event('input', {bubbles: true}));
                    })()"""
                )
                filtered = b.eval_js(
                    """(() => {
                        const card = document.querySelector('.question-card.is-source-selection');
                        const vis = Array.from(card.querySelectorAll('.question-source-row')).filter(r => !r.hidden);
                        return {
                            count: vis.length,
                            firstFile: vis[0]?.querySelector('.qsrc-filename')?.textContent?.trim(),
                            altsVisible: !card.querySelector('.question-alternatives').hidden,
                            saveVisible: !card.querySelector('.question-save-btn').hidden
                        };
                    })()"""
                )
                assert filtered["count"] == 1
                assert filtered["firstFile"] == "Muhtasar_Dokumu_2024.xlsx"
                assert filtered["altsVisible"] is True and filtered["saveVisible"] is True
                # Aramayı temizle
                b.eval_js(
                    """(() => {
                        const s = document.querySelector('.question-source-search');
                        s.value = '';
                        s.dispatchEvent(new Event('input', {bubbles: true}));
                    })()"""
                )

                # 3. Kaynak 1'i 'İncele' ile aç -> seçim DEĞİŞMEMELİ, modalda 'Bu kaynağı seç ve soruya dön' görünmeli!
                b.eval_js(
                    """(() => {
                        const rows = Array.from(document.querySelectorAll('.question-source-row'));
                        const r1 = rows.find(r => r.textContent.includes('SGK_Ise_Giris_2025.pdf'));
                        r1.querySelector('.question-inspect-btn').click();
                    })()"""
                )
                assert b.wait_for("document.getElementById('source-dialog').open === true", timeout=5.0)
                assert b.wait_for("document.getElementById('source-text').textContent.includes('SGK İşe Giriş')", timeout=6.0)
                inspect_state = b.eval_js(
                    """(() => ({
                        dialogOpen: document.getElementById('source-dialog').open,
                        qBarVisible: !document.getElementById('source-question-bar').hidden,
                        selectBtnText: document.getElementById('source-select-for-question').textContent.trim(),
                        checkedCount: document.querySelectorAll('.question-radio:checked').length
                    }))()"""
                )
                assert inspect_state["dialogOpen"] is True
                assert inspect_state["qBarVisible"] is True
                assert inspect_state["selectBtnText"] == "Bu kaynağı seç ve soruya dön"
                assert inspect_state["checkedCount"] == 0  # İncele seçim yapmaz!

                # 'Bu kaynağı seç ve soruya dön' -> modal kapanmalı ve Kaynak 1 seçili olmalı
                b.eval_js("document.getElementById('source-select-for-question').click()")
                assert b.wait_for("document.getElementById('source-dialog').open === false", timeout=4.0)
                after_return = b.eval_js(
                    """(() => {
                        const sel = document.querySelector('.question-radio:checked');
                        return sel ? sel.closest('.question-source-row')?.querySelector('.qsrc-filename')?.textContent?.trim() : null;
                    })()"""
                )
                assert after_return == "SGK_Ise_Giris_2025.pdf"

                # 4. Genel 'Kanıtlar' listesinden ilgisiz belgeyi aç -> 'Bu kaynağı seç ve soruya dön' GİZLİ olmalı!
                b.eval_js(f"openSource({unrelated_doc_id})")
                assert b.wait_for("document.getElementById('source-dialog').open === true", timeout=5.0)
                unrelated_state = b.eval_js(
                    """(() => ({
                        dialogOpen: document.getElementById('source-dialog').open,
                        qBarHidden: document.getElementById('source-question-bar').hidden
                    }))()"""
                )
                assert unrelated_state["dialogOpen"] is True
                assert unrelated_state["qBarHidden"] is True
                b.eval_js("document.getElementById('source-close').click()")
                assert b.wait_for("document.getElementById('source-dialog').open === false", timeout=4.0)

                # 5. İncelenen Kaynak 1 yerine FARKLI bir kaynak olan Kaynak 2'yi (Personel_Kaydi_2026.pdf) satırdan seç!
                b.eval_js(
                    """(() => {
                        const rows = Array.from(document.querySelectorAll('.question-source-row'));
                        const r2 = rows.find(r => r.textContent.includes('Personel_Kaydi_2026.pdf'));
                        r2.querySelector('.question-source-select').click();
                    })()"""
                )
                sel2 = b.eval_js(
                    """(() => {
                        const sel = document.querySelector('.question-radio:checked');
                        return {
                            dialogOpen: document.getElementById('source-dialog').open,
                            selectedFile: sel ? sel.closest('.question-source-row')?.querySelector('.qsrc-filename')?.textContent?.trim() : null,
                            selectedClass: sel ? sel.closest('.question-source-row')?.classList.contains('is-selected') : false
                        };
                    })()"""
                )
                assert sel2["dialogOpen"] is False  # Satırı seçmek belgeyi açmaz!
                assert sel2["selectedFile"] == "Personel_Kaydi_2026.pdf"
                assert sel2["selectedClass"] is True

                # Ekran görüntüsü 2: Seçim yapılmış hâli
                b.eval_js("document.querySelector('.question-card').scrollIntoView({block:'center'})")
                time.sleep(0.15)
                b.screenshot(shots_dir / "02_secim_yapilmis_hali.png")

                # 6. Sayfa yenileme ve sohbet geçmişinden yeniden açma -> bekleyen kart kaybolmamalı!
                b.reload()
                assert b.wait_for("document.querySelectorAll('.question-card.is-source-selection').length === 1", timeout=10.0)
                # Yeni sohbete geçip sonra geçmişten tekrar aç
                b.eval_js("document.getElementById('new-chat-btn').click()")
                assert b.wait_for("document.querySelectorAll('.question-card').length === 0", timeout=5.0)
                b.eval_js("document.querySelector('.chat-session-btn').click()")
                assert b.wait_for("document.querySelectorAll('.question-card.is-source-selection').length === 1", timeout=10.0)

                # Yeniden açıldıktan sonra Kaynak 2'yi seç ve 'Yanıtı kaydet ve devam et' düğmesine ÇİFT TIKLA!
                b.eval_js(
                    """(() => {
                        const rows = Array.from(document.querySelectorAll('.question-source-row'));
                        const r2 = rows.find(r => r.textContent.includes('Personel_Kaydi_2026.pdf'));
                        r2.querySelector('.question-source-select').click();
                        const btn = document.querySelector('.question-save-btn');
                        btn.click();
                        btn.click();
                    })()"""
                )
                assert b.wait_for("document.querySelectorAll('.pdf-banner').length >= 1", timeout=12.0)
                time.sleep(0.4)

                post_state = b.eval_js(
                    """(() => ({
                        answeredCards: document.querySelectorAll('.question-card.is-answered').length,
                        pendingCards: document.querySelectorAll('.question-card:not(.is-answered)').length,
                        pdfBanners: document.querySelectorAll('.pdf-banner').length,
                        pdfHref: document.querySelector('.pdf-banner a')?.getAttribute('href') || '',
                        fullText: document.body.innerText
                    }))()"""
                )
                assert post_state["answeredCards"] == 1
                assert post_state["pendingCards"] == 0
                assert post_state["pdfBanners"] == 1  # Çift tıklamaya rağmen TEK PDF!
                assert VALID_TC_1 not in post_state["fullText"]
                assert VALID_TC_2 in post_state["fullText"]

                # Ekran görüntüsü 3: Cevap sonrası sonuç
                b.eval_js("document.querySelectorAll('.chat-turn.assistant')[1].scrollIntoView({block:'center'})")
                time.sleep(0.15)
                b.screenshot(shots_dir / "03_cevap_sonrasi_sonuc.png")

                # İndirilen PDF gerçekten Kaynak 2'nin T.C.'sini taşımalı (incelenen Kaynak 1'inkini DEĞİL!)
                pdf_bytes = urllib.request.urlopen(f"{srv.base_url}{post_state['pdfHref']}", timeout=5).read()
                pdf_tmp1 = tmp_path / "downloaded_src2.pdf"
                pdf_tmp1.write_bytes(pdf_bytes)
                pdf_txt1 = _extract_pdf_text(pdf_tmp1)
                assert VALID_TC_2 in pdf_txt1
                assert VALID_TC_1 not in pdf_txt1

                # 7. Elle giriş akışı: 'Numarayı kendim gireceğim' -> maskeli alan açılır ve odak doğrudan oraya geçer!
                b.eval_js("document.getElementById('new-chat-btn').click()")
                assert b.wait_for("document.querySelectorAll('.question-card').length === 0", timeout=5.0)
                b.eval_js(
                    f"""(() => {{
                        document.getElementById('query').value = {json.dumps(prompt_str)};
                        document.getElementById('query-form').requestSubmit();
                    }})()"""
                )
                assert b.wait_for("document.querySelectorAll('.question-card.is-source-selection').length === 1", timeout=12.0)

                b.eval_js(
                    """(() => {
                        const r = document.querySelector('.question-alt-row[data-option-id="manual_tc"] input[type=radio]');
                        r.click();
                    })()"""
                )
                assert b.wait_for("document.activeElement && document.activeElement.classList.contains('question-tc-input')", timeout=5.0)
                manual_ui = b.eval_js(
                    """(() => {
                        const box = document.querySelector('.question-manual-box');
                        const inp = document.querySelector('.question-tc-input');
                        return {
                            boxVisible: !box.hidden,
                            inputType: inp.type,
                            isFocused: document.activeElement === inp
                        };
                    })()"""
                )
                assert manual_ui["boxVisible"] is True
                assert manual_ui["inputType"] == "password"
                assert manual_ui["isFocused"] is True

                b.eval_js(
                    f"""(() => {{
                        const inp = document.querySelector('.question-tc-input');
                        inp.value = '{VALID_TC_3}';
                        document.querySelector('.question-save-btn').click();
                    }})()"""
                )
                assert b.wait_for("document.querySelectorAll('.pdf-banner').length === 1", timeout=12.0)
                manual_done = b.eval_js(
                    """(() => ({
                        pdfHref: document.querySelector('.pdf-banner a')?.getAttribute('href') || '',
                        fullText: document.body.innerText
                    }))()"""
                )
                assert VALID_TC_3 in manual_done["fullText"]
                pdf_tmp2 = tmp_path / "downloaded_manual.pdf"
                pdf_tmp2.write_bytes(urllib.request.urlopen(f"{srv.base_url}{manual_done['pdfHref']}", timeout=5).read())
                pdf_txt2 = _extract_pdf_text(pdf_tmp2)
                assert VALID_TC_3 in pdf_txt2
                assert VALID_TC_1 not in pdf_txt2 and VALID_TC_2 not in pdf_txt2

                # 8. 'PDF’de boş bırak' akışı
                b.eval_js("document.getElementById('new-chat-btn').click()")
                assert b.wait_for("document.querySelectorAll('.question-card').length === 0", timeout=5.0)
                b.eval_js(
                    f"""(() => {{
                        document.getElementById('query').value = {json.dumps(prompt_str)};
                        document.getElementById('query-form').requestSubmit();
                    }})()"""
                )
                assert b.wait_for("document.querySelectorAll('.question-card.is-source-selection').length === 1", timeout=12.0)
                b.eval_js(
                    """(() => {
                        document.querySelector('.question-alt-row[data-option-id="leave_blank"] input[type=radio]').click();
                        document.querySelector('.question-save-btn').click();
                    })()"""
                )
                assert b.wait_for("document.querySelectorAll('.pdf-banner').length === 1", timeout=12.0)
                blank_href = b.eval_js("document.querySelector('.pdf-banner a')?.getAttribute('href') || ''")
                pdf_tmp3 = tmp_path / "downloaded_blank.pdf"
                pdf_tmp3.write_bytes(urllib.request.urlopen(f"{srv.base_url}{blank_href}", timeout=5).read())
                pdf_txt3 = _extract_pdf_text(pdf_tmp3)
                assert "T.C. Kimlik No: ........................" in pdf_txt3
                assert VALID_TC_1 not in pdf_txt3 and VALID_TC_2 not in pdf_txt3

                # 9. Kart yükleme hatasında sessiz kalmama -> 'Seçenekler yüklenemedi — yeniden yükle' ve kurtarma!
                b.eval_js("document.getElementById('new-chat-btn').click()")
                assert b.wait_for("document.querySelectorAll('.question-card').length === 0", timeout=5.0)
                b.eval_js(
                    f"""(() => {{
                        document.getElementById('query').value = {json.dumps(prompt_str)};
                        document.getElementById('query-form').requestSubmit();
                    }})()"""
                )
                assert b.wait_for("document.querySelectorAll('.question-card.is-source-selection').length === 1", timeout=12.0)
                sess_id = b.eval_js("localStorage.getItem('iz_active_chat_id')")
                # Test DB'deki chat mesajının interactive_cards_json alanını boşaltarak kart yükleme arızasını simüle et
                conn = vm.engine.catalog._conn
                conn.execute(
                    "UPDATE chat_messages SET interactive_cards_json = '[]' WHERE session_id = ? AND status = 'needs_clarification'",
                    (sess_id,),
                )
                conn.commit()
                b.reload()
                assert b.wait_for("document.querySelectorAll('.question-card.is-error-fallback').length === 1", timeout=10.0)
                fb_title = b.eval_js("document.querySelector('.question-card.is-error-fallback .question-card-title')?.textContent?.trim()")
                assert fb_title == "Seçenekler yüklenemedi — yeniden yükle"

                # Yeniden yükle düğmesine tıkla -> gerçek seçim kartı geri gelmeli!
                b.eval_js("document.querySelector('.question-reload-btn').click()")
                assert b.wait_for("document.querySelectorAll('.question-card.is-source-selection').length === 1", timeout=10.0)

                ver_info = b.eval_js(
                    """(() => {
                        const el = document.getElementById('app-version');
                        if (!el) return null;
                        const rect = el.getBoundingClientRect();
                        const cs = getComputedStyle(el);
                        return {
                            text: (el.textContent || '').trim(),
                            position: cs.position,
                            pointerEvents: cs.pointerEvents,
                            fontSize: parseFloat(cs.fontSize),
                            color: cs.color,
                            rightGap: window.innerWidth - rect.right,
                            bottomGap: window.innerHeight - rect.bottom,
                            width: rect.width,
                            height: rect.height
                        };
                    })()"""
                )
                assert ver_info is not None and ver_info["text"].startswith("v")
                assert ver_info["position"] == "fixed"
                assert ver_info["pointerEvents"] == "none"
                assert ver_info["fontSize"] <= 11.0
                assert 0 <= ver_info["rightGap"] <= 20
                assert 0 <= ver_info["bottomGap"] <= 20
                assert ver_info["width"] > 0 and ver_info["height"] > 0

                assert b.exceptions == [], f"Tarayıcıda beklenmeyen JS istisnası: {b.exceptions}"
    finally:
        vm.close()
