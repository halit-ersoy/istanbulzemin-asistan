"""İstanbulzemin AI — Otomatik Context Ölçekleme, Arşiv Fark Doğrulaması, Akıllı Asistan, Web Arama, Stream ve PDF Testleri."""

from __future__ import annotations

import json
from pathlib import Path
import re
from unittest.mock import MagicMock

import pymupdf
from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.provider_model import ProviderModel
from models.schemas import ConfidentialityLevel, SearchHit, SecurityPolicy
from services.pdf_export_service import PdfExportService
from services.web_search_service import WebSearchService, is_safe_public_url
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def test_auto_scaling_num_ctx_and_timeout(monkeypatch):
    monkeypatch.delenv("ISTANBULZEMIN_OLLAMA_NUM_CTX", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_OLLAMA_NUM_PREDICT", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_OLLAMA_TIMEOUT_SEC", raising=False)
    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_THINK", "0")

    provider = ProviderModel(SecurityPolicy())

    # Kısa tek adımlı istem -> hızlı 8192
    _, _, ctx_short, _, tout_short, _ = provider._resolve_ollama_runtime(prompt_chars=500, multi_step=False)
    assert ctx_short == 8192
    assert tout_short == 120.0

    # Çok aşamalı görev -> en az 16384 ve daha geniş timeout
    _, _, ctx_multi, _, tout_multi, _ = provider._resolve_ollama_runtime(prompt_chars=2000, multi_step=True)
    assert ctx_multi == 16384
    assert tout_multi >= 180.0

    # Büyük bağlam -> otomatik 32768 ve 65536 kademeleri
    _, _, ctx_32k, _, tout_32k, _ = provider._resolve_ollama_runtime(prompt_chars=36000, multi_step=False)
    assert ctx_32k == 32768
    assert tout_32k >= 240.0

    _, _, ctx_65k, _, tout_65k, _ = provider._resolve_ollama_runtime(prompt_chars=80000, multi_step=True)
    assert ctx_65k == 65536
    assert tout_65k >= 300.0

    # Ortam değişkeni açıkça verilmişse ona uyulur
    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_NUM_CTX", "12288")
    _, _, ctx_env, _, _, _ = provider._resolve_ollama_runtime(prompt_chars=80000, multi_step=True)
    assert ctx_env == 12288


def test_archive_python_verified_diff_and_duplicate_doc_dedup(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    # Aynı belgede birden fazla küçük parça oluşması için bölüm başlıkları ekle
    (archive / "Halit Ersoy İGB 05 11 26.md").write_text(
        "# Belge Girişi\nT.C.\n## Ad\nHALİT ERSOY\n## Kimlik\n1\n1\n5\n3\n7\n4\n7\n8\n4\n2\n2\n",
        encoding="utf-8",
    )
    (archive / "Ali Yoldaş İAB 05 11 26.md").write_text(
        "# Belge Girişi\nT.C.\n## Ad\nALİ YOLDAŞ\n## Kimlik\n4\n8\n2\n8\n6\n1\n0\n0\n8\n3\n0\n",
        encoding="utf-8",
    )

    policy = SecurityPolicy(allowed_roots=[archive], allow_cloud_for_internal=False)
    engine = EngineModel(security_policy=policy, db_path=tmp_path / "diff.db", use_structural_chunking=True)
    try:
        engine.scan_and_index([archive])
        # Aynı doc_id'li tekrar parçalar _expand_short_hits ile tekilleştirilmeli
        raw_hits = [
            SearchHit(doc_id=1, file_path="a", file_name="Halit Ersoy İGB 05 11 26.md", chunk_id=1, chunk_index=0, score=0.9, search_source="fts", snippet="T.C."),
            SearchHit(doc_id=1, file_path="a", file_name="Halit Ersoy İGB 05 11 26.md", chunk_id=2, chunk_index=1, score=0.8, search_source="fts", snippet="HALİT ERSOY"),
            SearchHit(doc_id=2, file_path="b", file_name="Ali Yoldaş İAB 05 11 26.md", chunk_id=3, chunk_index=0, score=0.85, search_source="fts", snippet="48286100830"),
        ]
        deduped = engine._expand_short_hits(raw_hits)
        doc1_hits = [h for h in deduped if h.doc_id == 1]
        assert len(doc1_hits) == 1

        # Doğru Python farkı (48286100830 - 11537478422 = 36748622408) kabul edilmeli
        engine.provider.call_ollama_api = MagicMock(
            return_value="| Kişi | T.C. Kimlik |\n|---|---|\n| Ali Yoldaş | 48286100830 |\n| Halit Ersoy | 11537478422 |\n\nFark: **36748622408**"
        )
        ok_res = engine.provider.synthesize_answer(
            question="Halit Ersoy ve Ali Yoldaş tc kimlik numaralarının farkını bul",
            hits=deduped,
            doc_confidentialities={1: ConfidentialityLevel.INTERNAL, 2: ConfidentialityLevel.INTERNAL},
            prefer_cloud=False,
        )
        assert ok_res.provider_used == "local_qwen3"
        assert "36748622408" in ok_res.answer_text

        # Yanlış / uydurma sayı (ör. 99999999999) hâlâ reddedilmeli
        engine.provider.call_ollama_api = MagicMock(return_value="Fark: 99999999999")
        bad_res = engine.provider.synthesize_answer(
            question="Halit Ersoy ve Ali Yoldaş tc kimlik numaralarının farkını bul",
            hits=deduped,
            doc_confidentialities={1: ConfidentialityLevel.INTERNAL, 2: ConfidentialityLevel.INTERNAL},
            prefer_cloud=False,
        )
        assert bad_res.provider_used == "extractive_fallback"
    finally:
        engine.close()


def test_web_search_ssrf_guard_and_html_parse(monkeypatch):
    assert is_safe_public_url("https://tr.wikipedia.org/wiki/Bozdoğan") is True
    assert is_safe_public_url("http://127.0.0.1:8000") is False
    assert is_safe_public_url("http://localhost/admin") is False
    assert is_safe_public_url("http://169.254.169.254/latest/meta-data") is False
    assert is_safe_public_url("http://192.168.1.5/") is False
    assert is_safe_public_url("file:///C:/Windows/win.ini") is False

    fake_html = """
    <html><body>
      <div class="result">
        <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fornek.com%2Fbozdogan-pilav">Bozdoğan Etli Pilav Tarifi</a>
        <div class="result__snippet">Bozdoğan usulü etli pilav için kuzu eti ve baldo pirinç kullanılır.</div>
      </div>
      <div class="result">
        <a class="result__a" href="http://127.0.0.1/secret">Yerel Tuzak</a>
      </div>
    </body></html>
    """
    fake_resp = MagicMock(status_code=200, text=fake_html)
    monkeypatch.setattr("services.web_search_service.httpx.post", MagicMock(return_value=fake_resp))
    monkeypatch.setattr("services.web_search_service.httpx.get", MagicMock(return_value=MagicMock(status_code=200, json=lambda: {})))

    svc = WebSearchService()
    results = svc.search("Bozdoğan etli pilav", max_results=5)
    assert len(results) == 1
    assert results[0]["url"] == "https://ornek.com/bozdogan-pilav"
    assert "Bozdoğan" in results[0]["title"]


def test_pdf_export_service_markdown_tables_and_desktop_collision_safety(tmp_path: Path):
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    svc = PdfExportService(export_dir=export_dir, desktop_dir=desktop_dir)

    md = (
        "### 20 Kişilik Etli Pilav Sipariş Listesi\n\n"
        "| Malzeme | Miktar | Birim |\n"
        "|---|---|---|\n"
        "| Kuzu Kuşbaşı (ğüşıöç) | 3,5 | kg |\n"
        "| Baldo Pirinç | 2,5 | kg |\n"
    )
    res1 = svc.export_markdown_to_pdf("Bozdoğan Etli Pilav", md, save_to_desktop=True)
    res2 = svc.export_markdown_to_pdf("Bozdoğan Etli Pilav", md, save_to_desktop=True)

    assert Path(res1["file_path"]).exists()
    assert res1["desktop_path"] and Path(res1["desktop_path"]).exists()
    assert res2["desktop_path"] and Path(res2["desktop_path"]).exists()
    assert res1["desktop_path"] != res2["desktop_path"]

    doc = pymupdf.open(res1["desktop_path"])
    extracted = doc[0].get_text()
    doc.close()
    assert "Kuzu Kuşbaşı" in extracted
    assert "3,5" in extracted
    assert svc.resolve_export_path("../secret.pdf") is None
    assert svc.resolve_export_path(res1["export_id"]) == Path(res1["file_path"]).resolve()


def test_python_executor_service_creates_and_registers_pdf(tmp_path: Path):
    from services.python_executor_service import PythonExecutorService

    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")

    code = """
import os, pymupdf
from pathlib import Path

out = Path(os.environ["IZ_DESKTOP_DIR"]) / "Bozdogan_Pilav_Test.pdf"
html = '''<html><head><meta charset="utf-8"><style>
@font-face { font-family: 'IZ'; src: url('segoeui.ttf'); font-weight: 400; }
body { font-family: IZ, sans-serif; font-size: 11pt; }
</style></head><body><h1>20 Kişilik Etli Pilav</h1><p>Türkçe test: ğüşıöçĞÜŞİÖÇ</p></body></html>'''
story = pymupdf.Story(html=html, archive=pymupdf.Archive("C:/Windows/Fonts"))
writer = pymupdf.DocumentWriter(str(out))
rect = pymupdf.paper_rect("a4")
dev = writer.begin_page(rect)
story.place(rect + (40, 40, -40, -40))
story.draw(dev, None)
writer.end_page()
writer.close()
print("YAZILDI:", out)
"""
    res = executor.execute(code)
    assert res["ok"] is True
    assert res["returncode"] == 0
    assert "YAZILDI:" in res["stdout"]
    assert len(res["created_pdfs"]) == 1
    pdf_info = res["created_pdfs"][0]
    assert Path(pdf_info["desktop_path"]).exists()
    assert Path(pdf_info["file_path"]).exists()

    doc = pymupdf.open(pdf_info["desktop_path"])
    txt = doc[0].get_text()
    doc.close()
    assert "20 Kişilik Etli Pilav" in txt
    assert "ğüşıöçĞÜŞİÖÇ" in txt


def test_streaming_assistant_and_pdf_endpoints_end_to_end(tmp_path: Path, monkeypatch):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "not_gizli_bordro.md").write_text(
        "# Gizli Personel Notu\nProje Kodu: IZM-2026-01.\nPersonel Maaş: 95000 TL.\n",
        encoding="utf-8",
    )

    main_vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "stream_test.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        main_vm.scan_vm.run_archive_scan([archive])
        desktop_dir = tmp_path / "Desktop"
        main_vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        main_vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        main_vm.query_vm.assistant_service.web_search.search_and_extract = MagicMock(
            return_value=[
                {
                    "title": "Bozdoğan Yöresel Yemekleri",
                    "url": "https://ornek.com/bozdogan",
                    "snippet": "20 kişilik etli pilav için yaklaşık 3 kg et ve 2.5 kg pirinç gerekir.",
                    "excerpt": "Bozdoğan usulü etli pilav kuzu eti, tereyağı ve nohut ile hazırlanır.",
                    "source_type": "web",
                }
            ]
        )

        # Ajan sırasıyla: 1) web_search, 2) search_archive (gizli belge dahil), 3) run_python (PDF üretir), 4) temiz Markdown yanıt
        turn_idx = {"n": 0}

        def fake_agent_stream(prompt, **kwargs):
            turn_idx["n"] += 1
            step = turn_idx["n"]
            if step == 1:
                assert "IZ_DESKTOP_DIR" in prompt
                yield {"type": "meta", "model": "qwen3:8b", "num_ctx": 16384}
                yield {"type": "thinking", "delta": "Önce internetten tarif ölçülerini araştırmalıyım."}
                yield {"type": "token", "delta": '{"tool": "web_search", "args": {"query": "Bozdoğan 20 kişilik etli pilav"}}'}
            elif step == 2:
                assert "Bozdoğan Yöresel Yemekleri" in prompt
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "IZM-2026-01"}}'}
            elif step == 3:
                assert "95000 TL" in prompt
                py_code = (
                    "import os, pymupdf\n"
                    "from pathlib import Path\n"
                    "out = Path(os.environ['IZ_DESKTOP_DIR']) / 'Siparis_Listesi.pdf'\n"
                    "doc = pymupdf.open()\n"
                    "page = doc.new_page()\n"
                    "page.insert_text((50, 72), 'Bozdogan 20 Kisilik Etli Pilav')\n"
                    "doc.save(str(out))\n"
                    "doc.close()\n"
                    "print('OK', out)\n"
                )
                yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": py_code}})}
            else:
                yield {"type": "token", "delta": "### Malzeme Listesi\n\n| Malzeme | Miktar |\n|---|---|\n| Kuzu Eti | 3 kg |\n| Baldo Pirinç | 2.5 kg |\n"}

        main_vm.engine.provider.stream_ollama_api = fake_agent_stream

        app = create_app(main_vm)
        client = TestClient(app)

        # Dashboard HTML'de stream her zaman açık olduğu için opt-stream checkbox'ı kaldırılmış ve assistant varsayılan olmalı
        html = client.get("/").text
        assert 'id="query-mode"' not in html
        assert 'id="local-model-select"' in html
        assert 'id="opt-stream"' not in html
        assert 'id="opt-pdf"' not in html

        # /api/assistant/stream otonom döngüsü: web + gizli arşiv + Python PDF üretimi
        res = client.post(
            "/api/assistant/stream",
            json={
                "question": "Bozdoğan'dan 20 kişilik etli pilav malzeme listesi ve IZM-2026-01 notu için Python ile PDF yapıp masaüstüme kaydet",
                "prefer_cloud": False,
                "allow_web_search": True,
                "allow_archive_search": True,
            },
        )
        assert res.status_code == 200
        events = [json.loads(line) for line in res.text.splitlines() if line.strip()]
        types = [e["type"] for e in events]
        assert "status" in types
        assert "sources" in types
        assert "thinking" in types
        assert "token" in types
        assert types[-1] == "done"

        done_payload = events[-1]["payload"]
        assert "Kuzu Eti" in done_payload["answer_text"]
        assert len(done_payload["executed_scripts"]) == 1
        assert done_payload["executed_scripts"][0]["ok"] is True
        assert done_payload["pdf_export"] is not None
        assert Path(done_payload["pdf_export"]["desktop_path"]).exists()

        # YZ'nin Python koduyla ürettiği PDF indirilebilmeli
        dl = client.get(done_payload["pdf_export"]["download_url"])
        assert dl.status_code == 200
        assert dl.headers["content-type"] == "application/pdf"
        assert dl.content.startswith(b"%PDF")

        # /api/query/stream arşiv akışı da NDJSON vermeli
        main_vm.engine.provider.stream_ollama_api = lambda p, **kw: iter([
            {"type": "meta", "model": "qwen3:8b", "num_ctx": 8192},
            {"type": "token", "delta": "Proje kodu **IZM-2026-01** olarak geçmektedir [not_gizli_bordro.md]."},
        ])
        q_stream = client.post(
            "/api/query/stream",
            json={"question": "IZM-2026-01 proje kodu nedir?", "top_k": 5, "prefer_cloud": False},
        )
        assert q_stream.status_code == 200
        q_events = [json.loads(line) for line in q_stream.text.splitlines() if line.strip()]
        assert q_events[-1]["type"] == "done"
        assert "IZM-2026-01" in q_events[-1]["payload"]["answer_text"]

        # /api/research/stream de NDJSON vermeli
        r_stream = client.post(
            "/api/research/stream",
            json={"query": "IZM-2026-01", "max_steps": 3, "prefer_cloud": False},
        )
        assert r_stream.status_code == 200
        r_events = [json.loads(line) for line in r_stream.text.splitlines() if line.strip()]
        assert r_events[-1]["type"] == "done"
    finally:
        main_vm.close()


def test_main_entrypoint_has_unrestricted_permissions(tmp_path: Path, monkeypatch):
    from views import cli_view

    monkeypatch.delenv("ISTANBULZEMIN_ALLOW_CLOUD", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL", raising=False)
    monkeypatch.delenv("ISTANBULZEMIN_UNRESTRICTED_PATHS", raising=False)
    monkeypatch.setenv("ISTANBULZEMIN_QDRANT_PATH", str(tmp_path / "qdrant"))
    vm = cli_view.get_default_vm(db_path=str(tmp_path / "perm_check.db"))
    try:
        assert vm.security_policy.allow_cloud_for_internal is True
        assert vm.security_policy.allow_cloud_for_confidential is True
        assert vm.security_policy.allow_unrestricted_paths is True
    finally:
        vm.close()

    main_src = Path("main.py").read_text(encoding="utf-8")
    assert 'ISTANBULZEMIN_ALLOW_CLOUD", "1"' in main_src
    assert 'ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL", "1"' in main_src
    assert 'ISTANBULZEMIN_UNRESTRICTED_PATHS", "1"' in main_src


def test_assistant_nudge_and_excel_file_export_end_to_end(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "personel.md").write_text("# Personel\nHalit Ersoy: 11537478422\nAli Yoldaş: 48286100830\n", encoding="utf-8")

    main_vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "excel_test.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        desktop_dir = tmp_path / "Desktop"
        main_vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        main_vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        step_counter = {"n": 0}

        def fake_stream_excel(prompt, **kwargs):
            step_counter["n"] += 1
            if step_counter["n"] == 1:
                # Model ilk turda run_python çağırmadan "Excel Dosyası Oluşturuldu" diye halüsinasyon üretir
                yield {
                    "type": "token",
                    "delta": (
                        "### Halit Ersoy ve Ali Yoldaş Bilgileri\n\n"
                        "Excel Dosyası Oluşturuldu: Halit_Ersoy_ve_Ali_Yoldas_Bilgileri.xlsx\n"
                    ),
                }
            else:
                # Sistem hatırlatması sonrası run_python ile gerçek .xlsx üretilir
                py_code = (
                    "import os, openpyxl\n"
                    "from pathlib import Path\n"
                    "wb = openpyxl.Workbook()\n"
                    "ws = wb.active\n"
                    "ws.append(['Ad Soyad', 'TC Kimlik'])\n"
                    "ws.append(['Halit Ersoy', '11537478422'])\n"
                    "ws.append(['Ali Yoldaş', '48286100830'])\n"
                    "out = Path(os.environ['IZ_DESKTOP_DIR']) / 'Halit_Ersoy_ve_Ali_Yoldas_Bilgileri.xlsx'\n"
                    "wb.save(out)\n"
                    "print('EXCEL_OK', out)\n"
                )
                yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": py_code}})}

        main_vm.engine.provider.stream_ollama_api = fake_stream_excel
        app = create_app(main_vm)
        client = TestClient(app)

        res = client.post(
            "/api/assistant/stream",
            json={
                "question": "Halit Ersoy ve Ali Yoldaş bilgilerini excel olarak masaüstüme kaydet",
                "prefer_cloud": False,
                "allow_web_search": False,
                "allow_archive_search": False,
            },
        )
        assert res.status_code == 200
        events = [json.loads(line) for line in res.text.splitlines() if line.strip()]
        done_payload = events[-1]["payload"]

        assert step_counter["n"] == 2
        assert len(done_payload["executed_scripts"]) == 1
        assert done_payload["executed_scripts"][0]["ok"] is True
        assert len(done_payload["file_exports"]) == 1
        xlsx_info = done_payload["file_exports"][0]
        assert xlsx_info["file_name"] == "Halit_Ersoy_ve_Ali_Yoldas_Bilgileri.xlsx"
        assert Path(xlsx_info["desktop_path"]).exists()
        assert xlsx_info["download_url"].startswith("/api/export/file/")

        dl = client.get(xlsx_info["download_url"])
        assert dl.status_code == 200
        assert "spreadsheetml" in dl.headers["content-type"]
        assert dl.content[:2] == b"PK"  # ZIP/XLSX magic header
    finally:
        main_vm.close()


def test_excel_auto_polish_styles_headers_status_and_numbers(tmp_path: Path):
    import openpyxl
    from services.python_executor_service import PythonExecutorService

    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")

    # YZ sade/hamsız bir openpyxl tablosu yazsa bile otomatik stil, sütun genişliği, renk ve sayı formatı uygulanmalı
    code = """
import os, openpyxl
from pathlib import Path

wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Kişi", "TC Kimlik Numarası", "Durum", "Fark"])
ws.append(["Halit Ersoy", "11537478422", "Aktif", 0])
ws.append(["Ali Yoldaş", "48286100830", "İşten Ayrılış", 36748622408])
out = Path(os.environ["IZ_DESKTOP_DIR"]) / "Ham_Tablo.xlsx"
wb.save(out)
"""
    res = executor.execute(code)
    assert res["ok"] is True
    assert len(res["created_outputs"]) == 1
    out_xlsx = Path(res["created_outputs"][0]["desktop_path"])
    assert out_xlsx.exists()

    wb = openpyxl.load_workbook(out_xlsx)
    try:
        ws = wb.active
        # Başlık satırı koyu kurumsal renkli ve kalın beyaz yazılı olmalı
        assert ws["A1"].fill.fgColor.rgb.endswith("1E4D40")
        assert ws["A1"].font.bold is True
        assert ws["A1"].font.color.rgb.endswith("FFFFFF")
        # Duruma göre hücre rengi: Aktif -> yeşil (#E6F4EA), İşten Ayrılış -> kırmızı (#FCE8E6)
        assert ws["C2"].fill.fgColor.rgb.endswith("E6F4EA")
        assert ws["C3"].fill.fgColor.rgb.endswith("FCE8E6")
        # 11 haneli TC metin üçgeni yerine int + '0', Fark ise '#,##0' olmalı (3,67E+10 engellenir)
        assert ws["B2"].value == 11537478422
        assert ws["B2"].number_format == "0"
        assert ws["B2"].alignment.horizontal == "right"
        assert ws["D3"].value == 36748622408
        assert ws["D3"].number_format == "#,##0"
        # Sütun genişlikleri kesilmeyecek kadar geniş olmalı
        assert (ws.column_dimensions["B"].width or 0) >= 20
        assert (ws.column_dimensions["D"].width or 0) >= 13
        assert ws.freeze_panes == "A2"
    finally:
        wb.close()


def test_local_model_listing_and_switching_with_thinking_toggle(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_THINK", "0")
    archive = tmp_path / "archive"
    archive.mkdir()
    main_vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "models_test.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        fake_tags = [
            {
                "name": "qwen3:4b-instruct",
                "size": 2497293803,
                "details": {"parameter_size": "4.0B", "quantization_level": "Q4_K_M", "family": "qwen3"},
                "capabilities": ["tools", "thinking", "completion"],
            },
            {
                "name": "qwen3:8b",
                "size": 5225388164,
                "details": {"parameter_size": "8.2B", "quantization_level": "Q4_K_M", "family": "qwen3"},
                "capabilities": ["completion", "tools", "thinking"],
            },
            {
                "name": "embeddinggemma:latest",
                "size": 621875917,
                "details": {"parameter_size": "307M"},
                "capabilities": ["embedding"],
            },
            {
                "name": "qwen3:32b-cloud",
                "size": 1000,
                "capabilities": ["completion"],
            },
        ]
        main_vm.engine.ollama._fetch_tags = lambda timeout=2.5: fake_tags
        main_vm.engine.ollama.is_available = lambda: True

        app = create_app(main_vm)
        client = TestClient(app)

        # HTML ve statik varlıklar yeni model/düşünme kontrollerini içermeli
        html = client.get("/").text
        assert 'id="local-model-select"' in html
        assert 'id="think-toggle"' not in html
        assert 'id="query-mode"' not in html
        assert ".think-switch" in client.get("/static/dashboard.css").text
        assert "/api/assistant/stream" in client.get("/static/dashboard.js").text

        # GET /api/models/local embedding ve cloud modellerini filtrelemeli
        res_get = client.get("/api/models/local")
        assert res_get.status_code == 200
        data_get = res_get.json()
        names = [m["name"] for m in data_get["models"]]
        assert "qwen3:4b-instruct" in names
        assert "qwen3:8b" in names
        assert "embeddinggemma:latest" not in names
        assert "qwen3:32b-cloud" not in names
        assert data_get["think_enabled"] is False

        # POST /api/models/local modeli ve düşünme modunu çalışma zamanında değiştirmeli
        res_post = client.post("/api/models/local", json={"model": "qwen3:4b-instruct", "think_enabled": True})
        assert res_post.status_code == 200
        body = res_post.json()
        assert body["active_model"] == "qwen3:4b-instruct"
        assert body["think_enabled"] is True
        assert main_vm.engine.provider.ollama_model == "qwen3:4b-instruct"
        # Derin analiz modeli sohbet modeli değişikliğinden etkilenmemelidir
        assert main_vm.engine.ollama.llm_model == "qwen3.5:4b"

        # Runtime çözümü think_enabled=True ile ölçeklenmeli
        resolved_m, allow_think, num_ctx, num_predict, _, _ = main_vm.engine.provider._resolve_ollama_runtime()
        assert resolved_m == "qwen3:4b-instruct"
        assert allow_think is True
        assert num_ctx >= 16384
        assert num_predict == 8192

        # Bulut modeli yerel ayara kabul edilmemeli
        bad = client.post("/api/models/local", json={"model": "qwen3:32b-cloud"})
        assert bad.status_code == 422

        # İstek bazında local_model ve think_mode akışa iletilmeli
        captured: list[dict] = []

        def fake_stream(prompt, **kwargs):
            captured.append(kwargs)
            yield {"type": "meta", "model": kwargs.get("model", "qwen3:8b"), "num_ctx": 16384, "think": kwargs.get("think_override")}
            if kwargs.get("think_override"):
                yield {"type": "thinking", "delta": "Adım adım kontrol ediyorum."}
            yield {"type": "token", "delta": "Hazır yanıt."}

        main_vm.engine.provider.stream_ollama_api = fake_stream
        stream_res = client.post(
            "/api/assistant/stream",
            json={
                "question": "Kısa test yanıtı ver",
                "prefer_cloud": False,
                "allow_web_search": False,
                "allow_archive_search": False,
                "local_model": "qwen3:8b",
                "think_mode": False,
            },
        )
        assert stream_res.status_code == 200
        assert captured[0]["model"] == "qwen3:8b"
        assert captured[0]["think_override"] is False
        events = [json.loads(line) for line in stream_res.text.splitlines() if line.strip()]
        meta_ev = next(e for e in events if e.get("type") == "meta")
        assert meta_ev["model"] == "qwen3:8b"
        assert meta_ev["think"] is False
    finally:
        main_vm.close()


def test_thinking_loop_guard_repeat_penalty_and_recovery(tmp_path: Path, monkeypatch):
    from models.provider_model import ProviderModel
    from models.schemas import SecurityPolicy

    # 1. Örnekleme seçenekleri tekrar cezasını içermeli
    opts_think = ProviderModel._build_ollama_options(16384, 8192, True)
    assert opts_think["repeat_penalty"] >= 1.1
    assert opts_think["presence_penalty"] > 0
    assert opts_think["temperature"] >= 0.4

    opts_fast = ProviderModel._build_ollama_options(16384, 4096, False)
    assert opts_fast["repeat_penalty"] >= 1.05
    assert opts_fast["temperature"] <= 0.2

    # 2. stream_ollama_api düşünme sürecine müdahale etmemeli; nihai yanıta kadar akışı kesmemeli
    provider = ProviderModel(SecurityPolicy(allow_cloud_for_internal=False))
    repeated_sentence = (
        "Ancak, arşivdeki Excel dosyası sadece örnekler içeriyor ve gerçek borç tutarı yok. "
        "Bu durumda, kullanıcıya mevcut verilerden yola çıkarak bir hesaplama yapmam gerekebilir.\n"
    )

    class _FakeThinkThenAnswerStream:
        status_code = 200
        def __init__(self, url, json=None, **kwargs):
            self.sent_json = json
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def iter_lines(self):
            for _ in range(8):
                yield json.dumps({"thinking": repeated_sentence, "done": False})
            yield json.dumps({"response": "Nihai yanıt üretildi.", "done": True})

    captured_payloads: list[dict] = []

    def _fake_stream(method, url, json=None, **kwargs):
        captured_payloads.append(json or {})
        return _FakeThinkThenAnswerStream(url, json=json, **kwargs)

    monkeypatch.setattr("httpx.stream", _fake_stream)
    events = list(provider.stream_ollama_api("Test sorusu", think_override=True))
    assert captured_payloads[0]["options"]["repeat_penalty"] >= 1.1
    assert not any(ev.get("type") == "loop_detected" for ev in events)
    assert any("Nihai yanıt üretildi." in ev.get("delta", "") for ev in events if ev.get("type") == "token")

    # 2b. Yanıt (token) kanalındaki tekrar döngüsü hâlâ korunmalı
    class _FakeTokenLoopStream:
        status_code = 200
        def __init__(self, url, json=None, **kwargs):
            self.sent_json = json
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def iter_lines(self):
            for _ in range(10):
                yield json.dumps({"response": repeated_sentence, "done": False})
            yield json.dumps({"response": "Son token", "done": True})

    monkeypatch.setattr("httpx.stream", lambda method, url, json=None, **kwargs: _FakeTokenLoopStream(url, json=json, **kwargs))
    token_loop_events = list(provider.stream_ollama_api("Test sorusu", think_override=False))
    assert any(ev.get("type") == "loop_detected" and ev.get("channel") == "token" for ev in token_loop_events)

    # 3. GeneralAssistantService düşünme modunu zorla kapatmamalı; adım başlığı ve eksik veri korumasını sürdürmeli
    archive = tmp_path / "archive"
    archive.mkdir()
    main_vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "loop_recovery.db")
    try:
        calls: list[dict] = []

        def _fake_assistant_stream(prompt, **kwargs):
            calls.append(dict(kwargs))
            yield {"type": "meta", "model": "qwen3.5:4b", "think": True, "num_ctx": 16384}
            yield {"type": "thinking", "delta": repeated_sentence}
            yield {"type": "token", "delta": "Arşivde gerçek ortaklara borç kaydı bulunamadı; yalnızca örnek şablon mevcuttur."}

        main_vm.engine.provider.stream_ollama_api = _fake_assistant_stream
        out_events = list(
            main_vm.query_vm.assistant_service.stream_run(
                question="Ortaklara borcu hesapla ve Excel yap",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
                think_mode=True,
            )
        )
        assert len(calls) == 1
        assert calls[0].get("think_override") is True
        done_ev = next(ev for ev in out_events if ev.get("type") == "done")
        payload = done_ev["payload"]
        assert "örnek şablon" in payload["answer_text"]
        assert "--- 1. Adım ---" in payload["thinking"]
    finally:
        main_vm.close()


def test_extract_tool_call_recovers_loose_newlines_html_quotes_and_run_python_tag():
    from services.general_assistant_service import GeneralAssistantService

    # 1. Kullanıcının bildirdiği ham satır sonlu + fazladan '}' içeren bozuk JSON
    user_pasted_broken = (
        '{"tool": "run_python", "args": {"code": "import os\\nprint(\'ok\')\n'
        "html = '''<html><body><h1>BOZDOĞAN</h1></body></html>'''\n\n"
        '3. PDF Oluşturma\n   print(\'done\')"}}}'
    )
    parsed = GeneralAssistantService._extract_tool_call(user_pasted_broken)
    assert parsed is not None
    assert parsed[0] == "run_python"
    assert "BOZDOĞAN" in parsed[1]["code"]
    assert "3. PDF Oluşturma" in parsed[1]["code"]

    # 2. Kaçırılmamış HTML çift tırnakları nedeniyle JSONDecoder'ı bile bozan durum
    unescaped_html_json = (
        '{"tool": "run_python", "args": {"code": "import os\n'
        'html = "<div class="container">Merhaba</div>"\n'
        'print(html)"}}'
    )
    parsed_html = GeneralAssistantService._extract_tool_call(unescaped_html_json)
    assert parsed_html is not None
    assert parsed_html[0] == "run_python"
    assert '<div class="container">Merhaba</div>' in parsed_html[1]["code"]

    # 3. <run_python>...</run_python> etiketi (opsiyonel ```python çitiyle)
    xml_wrapped = "<run_python>\n```python\nimport os\nprint('merhaba')\n```\n</run_python>"
    parsed_xml = GeneralAssistantService._extract_tool_call(xml_wrapped)
    assert parsed_xml == ("run_python", {"code": "import os\nprint('merhaba')"})

    # 4. Yarıda kesilmiş bozuk JSON sızıntı koruyucu tarafından yakalanmalı
    truncated = '{"tool": "run_python", "args": {"code": "import os\nhtml = \'<html>'
    assert GeneralAssistantService._extract_tool_call(truncated) is None
    assert GeneralAssistantService._looks_like_malformed_tool_call(truncated) is True


def test_stream_run_recovers_malformed_tool_json_without_leaking_and_creates_pdf(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    main_vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "malformed_pdf.db")
    try:
        desktop_dir = tmp_path / "Desktop"
        main_vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        main_vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        prompts_seen: list[str] = []
        step_counter = {"n": 0}

        def fake_stream(prompt, **kwargs):
            prompts_seen.append(prompt)
            step_counter["n"] += 1
            if step_counter["n"] == 1:
                # Yarım kesilmiş, ayrıştırılamayan bozuk JSON araç çağrısı -> kullanıcıya SIZMAMALI
                yield {
                    "type": "token",
                    "delta": '{"tool": "run_python", "args": {"code": "import os\\nhtml = \'<html><body>yarim',
                }
            elif step_counter["n"] == 2:
                # Model düzeltme sonrası <run_python> + PdfExportService ile PDF üretir
                yield {
                    "type": "token",
                    "delta": (
                        "<run_python>\n"
                        "import os\n"
                        "from pathlib import Path\n"
                        "from services.pdf_export_service import PdfExportService\n"
                        "svc = PdfExportService(export_dir=Path(os.environ['IZ_EXPORT_DIR']), desktop_dir=Path(os.environ['IZ_DESKTOP_DIR']))\n"
                        "md = '### Bozdoğan Etli Pilav Sipariş Listesi\\n\\n| Sıra | Kalem | Miktar |\\n|---|---|---|\\n| 1 | Kuzu Eti | 5 kg |\\n| 2 | Baldo Pirinç | 3 kg |'\n"
                        "res = svc.export_markdown_to_pdf(title='Bozdoğan Etli Pilav Sipariş', markdown_text=md, save_to_desktop=True)\n"
                        "print('PDF_OK:', res['desktop_path'])\n"
                        "</run_python>"
                    ),
                }
            else:
                yield {
                    "type": "token",
                    "delta": "### Bozdoğan Etli Pilav Sipariş PDF'i Hazır\n\nSipariş listesi PDF olarak masaüstünüze kaydedildi.",
                }

        main_vm.engine.provider.stream_ollama_api = fake_stream
        events = list(
            main_vm.query_vm.assistant_service.stream_run(
                question="20 kişilik Bozdoğan etli pilav sipariş listesini PDF olarak oluştur",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
            )
        )

        # Ham bozuk JSON hiçbir token event'inde veya final yanıtta yer almamalı
        streamed_tokens = "".join(ev.get("delta", "") for ev in events if ev.get("type") == "token")
        assert '"tool": "run_python"' not in streamed_tokens
        assert len(prompts_seen) == 3
        assert "ayrıştırılamadı" in prompts_seen[1]

        done_payload = next(ev for ev in events if ev.get("type") == "done")["payload"]
        assert '"tool": "run_python"' not in done_payload["answer_text"]
        assert "Sipariş listesi PDF olarak" in done_payload["answer_text"]
        assert len(done_payload["file_exports"]) == 1
        assert done_payload["pdf_export"] is not None
        pdf_desktop = Path(done_payload["pdf_export"]["desktop_path"])
        assert pdf_desktop.exists()

        doc = pymupdf.open(pdf_desktop)
        pdf_text = doc[0].get_text()
        doc.close()
        assert "Bozdoğan" in pdf_text
        assert "Kuzu Eti" in pdf_text
    finally:
        main_vm.close()


def test_pdf_export_result_supports_os_pathlike_protocol(tmp_path: Path):
    import os
    import shutil

    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    svc = PdfExportService(export_dir=export_dir, desktop_dir=desktop_dir)

    res = svc.export_markdown_to_pdf(
        "PathLike PDF Test",
        "### Ankraj Şartnamesi\n\n- TS EN 1537\n- 15.2 mm / 1860 MPa\n",
        save_to_desktop=False,
    )

    assert isinstance(res, dict)
    assert isinstance(res, os.PathLike)
    assert os.fspath(res) == res["file_path"]
    assert os.path.exists(res) is True

    copied_path = tmp_path / "copied_by_pathlike.pdf"
    shutil.copy2(res, copied_path)
    assert copied_path.exists() is True
    assert copied_path.read_bytes().startswith(b"%PDF")


def test_oner_sir_ankraj_sartnamesi_hybrid_pdf_and_python_retry_cleanup(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "ÖNER ŞİR.md").write_text(
        "# Personel Kartı\n"
        "Dosya Adı: ÖNER ŞİR.docx\n"
        "Adı Soyadı: Öner Şir\n"
        "T.C. Kimlik No: 29215558984\n"
        "Görevi: Jeoloji Mühendisi\n"
        "Firma: İstanbul Zemin Mühendisliği\n",
        encoding="utf-8",
    )

    main_vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "oner_sir_sartname.db")
    try:
        main_vm.scan_vm.run_archive_scan([archive])
        desktop_dir = tmp_path / "Desktop"
        main_vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        main_vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        step_counter = {"n": 0}

        def fake_stream(prompt, **kwargs):
            step_counter["n"] += 1
            step = step_counter["n"]
            if step == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "Öner Şir"}}'}
            elif step == 2:
                assert "29215558984" in prompt
                assert "Jeoloji Mühendisi" in prompt
                # İlk run_python adımında geçici TypeError simüle edilir
                yield {
                    "type": "token",
                    "delta": "<run_python>\nraise TypeError('simulated dict path error')\n</run_python>",
                }
            elif step == 3:
                # İkinci run_python adımında PdfExportResult hem dict hem PathLike (shutil.copy2(res, ...)) olarak kullanılır
                py_code = (
                    "import os, shutil\n"
                    "from pathlib import Path\n"
                    "from services.pdf_export_service import PdfExportService\n"
                    "svc = PdfExportService(export_dir=Path(os.environ['IZ_EXPORT_DIR']), desktop_dir=Path(os.environ['IZ_DESKTOP_DIR']))\n"
                    "md = (\n"
                    "    '### Ankraj Yapım Şartnamesi (Öner Şir — Jeoloji Mühendisi)\\n\\n'\n"
                    "    '| Parametre | Değer |\\n|---|---|\\n'\n"
                    "    '| Standart | TS EN 1537 |\\n'\n"
                    "    '| Halat Çapı | 15.2 mm |\\n'\n"
                    "    '| Kopma Dayanımı | 1860 MPa |\\n'\n"
                    "    '| Su/Çimento Oranı | 0.40 - 0.45 |\\n'\n"
                    "    '| Germe Kademeleri | %25, %50, %75, %100, %125 |\\n'\n"
                    ")\n"
                    "res = svc.export_markdown_to_pdf(title='Ankraj_Yapim_Sartnamesi_Oner_Sir', markdown_text=md, save_to_desktop=False)\n"
                    "out_pdf = Path(os.environ['IZ_DESKTOP_DIR']) / 'Ankraj_Yapim_Sartnamesi_Oner_Sir.pdf'\n"
                    "shutil.copy2(res, out_pdf)\n"
                    "print('OK_PATHLIKE:', os.path.exists(res), out_pdf)\n"
                )
                yield {"type": "token", "delta": f"<run_python>\n{py_code}\n</run_python>"}
            else:
                yield {
                    "type": "token",
                    "delta": (
                        "### Ankraj Yapım Şartnamesi — Öner Şir (Jeoloji Mühendisi · İstanbul Zemin Mühendisliği)\n\n"
                        "- **Standart:** TS EN 1537\n"
                        "- **Öngerme Halatı:** 15.2 mm çap, 1860 MPa çekme dayanımı\n"
                        "- **Enjeksiyon Su/Çimento Oranı:** 0.40 - 0.45\n"
                        "- **Kabul / Germe Deneyi Kademeleri:** %25, %50, %75, %100, %125\n"
                        "- **Personel T.C. Kimlik No:** 29215558984\n\n"
                        "Şartname `Ankraj_Yapim_Sartnamesi_Oner_Sir.pdf` olarak hazırlandı."
                    ),
                }

        main_vm.engine.provider.stream_ollama_api = fake_stream
        app = create_app(main_vm)
        client = TestClient(app)

        res = client.post(
            "/api/assistant/stream",
            json={
                "question": (
                    "Oner Sir e verilmesi icin akras yapim sartnamesini olsustur ve pdf yap. "
                    "gerekirse internetten bak. bu belge oner sir e santiyede takip etmesi icin verilecek."
                ),
                "prefer_cloud": False,
                "allow_web_search": False,
                "allow_archive_search": True,
            },
        )
        assert res.status_code == 200
        events = [json.loads(line) for line in res.text.splitlines() if line.strip()]
        done_payload = next(ev for ev in events if ev.get("type") == "done")["payload"]

        assert done_payload["status"] == "completed"
        assert done_payload["abstained"] is False
        assert done_payload["coverage"]["verified"] is True
        assert "Doğrulama Uyarısı — Yanıt Yayınlanmadı" not in done_payload["answer_text"]
        assert "1537" in done_payload["answer_text"]
        assert "15.2" in done_payload["answer_text"]
        assert "1860" in done_payload["answer_text"]
        assert "29215558984" in done_payload["answer_text"]
        assert "*******" not in done_payload["answer_text"]
        assert not any("başarısız oldu" in w.lower() for w in (done_payload.get("warnings") or []))

        assert done_payload["pdf_export"] is not None
        assert len(done_payload.get("file_exports") or []) >= 1
        pdf_path = Path(done_payload["pdf_export"]["file_path"])
        assert pdf_path.exists()
        doc = pymupdf.open(pdf_path)
        pdf_text = "\n".join(page.get_text() for page in doc)
        doc.close()
        assert "TS EN 1537" in pdf_text
        assert "15.2" in pdf_text
        assert "1860" in pdf_text
        assert "0.40" in pdf_text
    finally:
        main_vm.close()


def test_open_tc_display_and_conflict_asks_user_without_suppressing_draft(tmp_path: Path):
    from services.official_document_service import mask_tc_kimlik_no, redact_tc_numbers_in_text

    assert mask_tc_kimlik_no("29215558984") == "29215558984"
    assert redact_tc_numbers_in_text("TC: 29215558984") == "TC: 29215558984"

    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "Sozlesme_Oner_Sir.md").write_text(
        "# Personel ve Sözleşme Özeti\n"
        "Adı Soyadı: Öner Şir\n"
        "T.C. Kimlik No: 29215558984\n"
        "Birim Bedel: 100 TL\n"
        "Ek çalışma için izin verilmemiştir.\n",
        encoding="utf-8",
    )

    main_vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "open_tc_and_conflict.db")
    try:
        main_vm.scan_vm.run_archive_scan([archive])
        desktop_dir = tmp_path / "Desktop"
        main_vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        main_vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        step_counter = {"n": 0}

        def fake_conflict_stream(prompt, **kwargs):
            step_counter["n"] += 1
            if step_counter["n"] == 1:
                yield {"type": "token", "delta": '{"tool": "search_archive", "args": {"query": "Öner Şir izin"}}'}
            elif step_counter["n"] == 2:
                py_code = (
                    "import os\n"
                    "from pathlib import Path\n"
                    "from services.pdf_export_service import PdfExportService\n"
                    "svc = PdfExportService(export_dir=Path(os.environ['IZ_EXPORT_DIR']), desktop_dir=Path(os.environ['IZ_DESKTOP_DIR']))\n"
                    "svc.export_markdown_to_pdf(title='Taslak_Cakisma_Raporu', markdown_text='Adı Soyadı: Öner Şir\\nT.C. Kimlik No: 29215558984\\nSözleşmede izin verilmiştir.', save_to_desktop=False)\n"
                )
                yield {"type": "token", "delta": f"<run_python>\n{py_code}\n</run_python>"}
            else:
                yield {
                    "type": "token",
                    "delta": (
                        "Adı Soyadı: Öner Şir (T.C. Kimlik No: 29215558984). "
                        "Sözleşmede ek çalışma için izin verilmiştir."
                    ),
                }

        main_vm.engine.provider.stream_ollama_api = fake_conflict_stream
        events = list(
            main_vm.query_vm.assistant_service.stream_run(
                question="Öner Şir sözleşmesinde izin durumunu özetle ve PDF oluştur",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done_payload = next(ev for ev in events if ev.get("type") == "done")["payload"]

        assert done_payload["status"] == "needs_clarification"
        assert done_payload["abstained"] is False
        assert "Doğrulama Uyarısı — Yanıt Yayınlanmadı" not in done_payload["answer_text"]
        assert "29215558984" in done_payload["answer_text"]
        assert "*******" not in done_payload["answer_text"]
        assert "izin verilmiştir" in done_payload["answer_text"].lower()
        assert "Tercihiniz Bekleniyor" in done_payload["answer_text"]

        # Üretilen PDF çakışma durumunda da korunup teslim edilmeli
        assert done_payload["pdf_export"] is not None
        pdf_path = Path(done_payload["pdf_export"]["file_path"])
        assert pdf_path.exists()
        doc = pymupdf.open(pdf_path)
        pdf_text = "\n".join(page.get_text() for page in doc)
        doc.close()
        assert "29215558984" in pdf_text

        # Çakışma soru kartı sunulmalı ve yanıtlanabilmeli
        cards = done_payload.get("interactive_cards") or []
        assert len(cards) == 1
        assert cards[0]["field_id"] == "validation_conflict_choice"
        ans_res = main_vm.query_vm.assistant_service.official_doc_service.answer_question(
            document_id=cards[0]["document_id"],
            question_id=cards[0]["question_id"],
            selected_option_id="keep_draft",
            action="select",
        )
        assert ans_res["completed"] is True
        assert ans_res["payload"]["status"] == "completed"
        main_vm.close()
        assert "Taslak değerleriyle kalsın" in ans_res["payload"]["answer_text"]
    finally:
        main_vm.close()




def test_pdf_definition_question_does_not_trigger_file_nudge(tmp_path: Path):
    """Karar B1: PDF tanim sorusunda dogrudan yanit kabul edilmeli; format sozcugu dosya istegi sayilmamali."""
    archive = tmp_path / "archive"
    archive.mkdir()

    main_vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "pdf_def_test.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        main_vm.query_vm.assistant_service.web_search.search_and_extract = MagicMock(return_value=[])
        turn_counter = {"n": 0}

        def fake_def_stream(prompt, **kwargs):
            turn_counter["n"] += 1
            yield {"type": "token", "delta": "PDF, yani Portable Document Format'tir. Dijital belge bicimidir."}

        main_vm.engine.provider.stream_ollama_api = fake_def_stream
        app = create_app(main_vm)
        client = TestClient(app)

        res = client.post(
            "/api/assistant/stream",
            json={
                "question": "PDF ne demek?",
                "prefer_cloud": False,
                "allow_web_search": False,
                "allow_archive_search": False,
            },
        )
        assert res.status_code == 200
        events = [json.loads(line) for line in res.text.splitlines() if line.strip()]
        done_payload = events[-1]["payload"]
        assert turn_counter["n"] == 1
        assert done_payload["executed_scripts"] == []
        assert "Portable Document Format" in done_payload["answer_text"]
        assert done_payload["status"] in {"completed", "partial"}
    finally:
        main_vm.close()


def test_person_research_partial_then_independent_clock_completes(tmp_path: Path):
    """Kisiler arastirmasi kismi kalabilir; baglamsiz saat araci ayni turda tamamlanmali."""
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "personel.md").write_text("# Personel\nHalit Ersoy: 11537478422\n", encoding="utf-8")

    main_vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "pdf_def_person_test.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        main_vm.query_vm.assistant_service.web_search.search_and_extract = MagicMock(return_value=[])
        main_vm.query_vm.assistant_service.python_executor.desktop_dir = tmp_path / "Desktop"
        main_vm.query_vm.assistant_service.pdf_export.desktop_dir = tmp_path / "Desktop"

        def fake_multi(prompt, **kwargs):
            if "ARAÇ SONUCU" in prompt:
                m_clk = re.search(r'"time_hh_mm":\s*"(\d{2}:\d{2})"', prompt)
                hhmm = m_clk.group(1) if m_clk else "12:42"
                yield {
                    "type": "token",
                    "delta": f"Halit Ersoy için arşiv taraması kısmi sonuç verdi. Sistem saati şu an {hhmm}.",
                }
                return
            yield {
                "type": "token",
                "delta": json.dumps({"tool": "research_person_profiles", "args": {"question": "Halit Ersoy kimdir?", "persons": ["Halit Ersoy"]}}),
            }
            yield {"type": "token", "delta": json.dumps({"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}})}

        main_vm.engine.provider.stream_ollama_api = fake_multi
        app = create_app(main_vm)
        client = TestClient(app)

        res = client.post(
            "/api/assistant/stream",
            json={
                "question": "Halit Ersoy kimdir ve su an saat kac?",
                "prefer_cloud": False,
                "allow_web_search": False,
                "allow_archive_search": True,
            },
        )
        assert res.status_code == 200
        events = [json.loads(line) for line in res.text.splitlines() if line.strip()]
        done_events = [e for e in events if e.get("type") == "done"]
        assert len(done_events) == 1, f"Akista tek bir dis done event olmali, gelen={len(done_events)}"
        done_payload = done_events[0]["payload"]
        coverage = done_payload.get("coverage") or {}
        plan = coverage.get("execution_plan") or {}
        tools_used = set(plan.get("executed_tools") or done_payload.get("executed_tools") or [])
        assert "research_person_profiles" in tools_used
        assert "get_current_time" in tools_used
        assert "12:" in done_payload["answer_text"] or ":" in done_payload["answer_text"]
        assert done_payload.get("executed_scripts") == []
    finally:
        main_vm.close()
