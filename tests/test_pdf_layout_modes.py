"""İstanbulzemin AI — Sade Belge vs Kurumsal Rapor PDF Düzeni Kabul Testleri."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.pdf_export_service import (
    PdfExportService,
    detect_pdf_layout_preferences,
    inspect_pdf_visual_layout,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


UNWANTED_CORPORATE_MARKERS = [
    "Kurumsal Rapor Çıktısı",
    "İSTANBULZEMİN AI ·",
    "1. Yönetici Özeti",
    "2. Konu Bazlı Bulgular ve Karşılaştırmalar",
    "3. Hesaplama Yöntemi, Birimler ve Filtreler",
    "Excel formül denetimi uygulanmıştır",
    "5. Ekler ve Rapor Manifesti",
    "Doğrulanabilirlik Manifesti",
    "Görev Kimliği",
]


def _extract_pdf_text(pdf_path: Path) -> str:
    doc = pymupdf.open(str(pdf_path))
    try:
        return "\n".join(page.get_text("text") or "" for page in doc)
    finally:
        doc.close()


def _extract_first_page_table_headers(pdf_path: Path) -> list[list[str]]:
    doc = pymupdf.open(str(pdf_path))
    try:
        finder = doc[0].find_tables()
        out: list[list[str]] = []
        for tbl in finder.tables:
            data = tbl.extract()
            if data:
                out.append([str(c or "").replace("\n", " ").strip() for c in data[0]])
        return out
    finally:
        doc.close()


ORDER_LIST_MD = """### 20 Kişilik Etli Pilav Malzeme Sipariş Listesi

| Malzeme | Miktar |
|---|---|
| Baldo pirinç | 3 kg |
| Kuzu kuşbaşı | 4 kg |
| Tereyağı | 500 g |
| Sıvı yağ | 250 ml |
| Et suyu | 4,5 litre |
| Tuz | 60 g |
| Karabiber | 15 g |

### Hazırlık Notları
- Pirinci ılık tuzlu suda en az 30 dakika bekletin (ığüşiöçİĞÜŞÖÇ).
- Etleri suyunu salıp çekene kadar kısık ateşte pişirin.
"""


def test_plain_pdf_default_preserves_structure_and_avoids_corporate_boilerplate(tmp_path: Path):
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    res = svc.export_markdown_to_pdf(
        title="20 kişilik etli pilav için malzeme sipariş listesi hazırla, PDF ver",
        markdown_text=ORDER_LIST_MD,
        user_request="20 kişilik etli pilav için malzeme sipariş listesi hazırla, sadece Malzeme ve Miktar sütunları olsun, PDF ver",
    )

    assert res["layout_mode"] == "plain"
    assert res["page_count"] == 1
    pdf_path = Path(res["file_path"])
    assert pdf_path.exists()

    visual = inspect_pdf_visual_layout(pdf_path, require_page_numbers=False)
    assert visual["valid_layout"] is True, visual["issues"]

    text = _extract_pdf_text(pdf_path)
    # Başlık iki kez basılmamalı ve ham komut cümlesi yerine temiz başlık görünmeli
    assert text.count("20 Kişilik Etli Pilav Malzeme Sipariş Listesi") == 1
    assert "hazırla, PDF ver" not in text
    assert "Hazırlık Notları" in text
    assert "ığüşiöçİĞÜŞÖÇ" in text

    # İstenmeyen kurumsal şablon bölümleri ve boş kaynakça olmamalı
    for marker in UNWANTED_CORPORATE_MARKERS:
        assert marker not in text, f"Beklenmeyen kurumsal başlık bulundu: {marker}"
    assert "Kaynakça" not in text
    assert "Sürüm" not in text

    # Tabloda yalnızca Malzeme ve Miktar sütunları bulunmalı
    headers_list = _extract_first_page_table_headers(pdf_path)
    assert headers_list and headers_list[0] == ["Malzeme", "Miktar"]


def test_explicit_preferences_table_only_headerless_and_compact_single_page(tmp_path: Path):
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")

    # 1. Sadece tablo
    res_tbl = svc.export_markdown_to_pdf(
        title="Malzeme Listesi",
        markdown_text=ORDER_LIST_MD,
        user_request="Sadece tablo olsun, PDF ver",
    )
    assert res_tbl["table_only"] is True
    assert res_tbl["page_count"] == 1
    txt_tbl = _extract_pdf_text(Path(res_tbl["file_path"]))
    assert "Baldo pirinç" in txt_tbl
    assert "3 kg" in txt_tbl
    assert "Hazırlık Notları" not in txt_tbl
    assert "Malzeme Listesi" not in txt_tbl
    assert _extract_first_page_table_headers(Path(res_tbl["file_path"]))[0] == ["Malzeme", "Miktar"]

    # 2. Antetsiz
    res_hl = svc.export_markdown_to_pdf(
        title="Özel Başlık",
        markdown_text="### Sipariş\n\n| Malzeme | Miktar |\n|---|---|\n| Pirinç | 3 kg |\n",
        user_request="Antetsiz PDF yap",
    )
    assert res_hl["headerless"] is True
    assert res_hl["page_count"] == 1
    txt_hl = _extract_pdf_text(Path(res_hl["file_path"]))
    assert "Özel Başlık" not in txt_hl
    assert "Pirinç" in txt_hl
    assert "Sayfa 1 / 1" not in txt_hl

    # 3. Tek sayfalık kompakt liste (24 satır tek sayfaya sığmalı)
    long_rows = "\n".join(f"| Kalem {i:02d} (ğüşıöç) | {i} adet |" for i in range(1, 25))
    compact_md = f"### 24 Kalemlik Tek Sayfalık Liste\n\n| Malzeme | Miktar |\n|---|---|\n{long_rows}\n"
    res_compact = svc.export_markdown_to_pdf(
        title="24 Kalemlik Tek Sayfalık Liste",
        markdown_text=compact_md,
        user_request="Tek sayfalık liste olarak PDF ver",
    )
    assert res_compact["compact_single_page"] is True
    assert res_compact["page_count"] == 1


def test_long_plain_document_pagination_and_requested_sources(tmp_path: Path):
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    rows = "\n".join(f"| Malzeme-{i:02d} (Özel Türkçe İsim ğüşıöçĞÜŞİÖÇ) | {i * 100} g |" for i in range(1, 56))
    long_md = f"### Uzun Malzeme ve Stok Listesi\n\n| Malzeme | Miktar |\n|---|---|\n{rows}\n"

    citations = [
        {
            "file_name": "Bozdoğan Etli Pilav Reçetesi",
            "url": "https://example.org/etli-pilav",
            "accessed_at": "2026-11-23T10:00:00Z",
            "source_type": "web",
        }
    ]
    res = svc.export_markdown_to_pdf(
        title="Uzun Malzeme ve Stok Listesi",
        markdown_text=long_md,
        citations=citations,
        user_request="Uzun stok listesini kaynaklarıyla birlikte sade PDF yap",
    )
    assert res["layout_mode"] == "plain"
    assert res["page_count"] >= 2

    pdf_path = Path(res["file_path"])
    visual = inspect_pdf_visual_layout(pdf_path, require_page_numbers=True)
    assert visual["valid_layout"] is True, visual["issues"]

    txt = _extract_pdf_text(pdf_path)
    txt_norm_hyphen = txt.replace("\u2010", "-")
    assert "Kaynaklar" in txt
    assert "Bozdoğan Etli Pilav Reçetesi" in txt
    assert "https://example.org/etli-pilav" in txt_norm_hyphen
    assert "ğüşıöçĞÜŞİÖÇ" in txt
    assert "Kurumsal Rapor Çıktısı" not in txt
    assert "1. Yönetici Özeti" not in txt


def test_chat_export_endpoint_plain_and_corporate_and_honesty(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "chat_pdf.db")
    try:
        vm.query_vm.assistant_service.pdf_export.export_dir = tmp_path / "exports"
        vm.query_vm.assistant_service.pdf_export.export_dir.mkdir(parents=True, exist_ok=True)
        vm.query_vm.assistant_service.pdf_export.desktop_dir = tmp_path / "desktop"
        client = TestClient(create_app(vm))

        # A. Sohbetten PDF indir (varsayılan = sade belge; dahili PYTHON_EXEC kaydı sızmamalı)
        resp_plain = client.post(
            "/api/export/pdf",
            json={
                "title": "20 Kişilik Etli Pilav Malzeme Sipariş Listesi",
                "markdown_text": ORDER_LIST_MD,
                "user_request": "20 kişilik etli pilav için malzeme sipariş listesi hazırla, sadece Malzeme ve Miktar sütunları olsun, PDF ver",
                "calculations": [
                    {"operation": "PYTHON_EXEC", "expression": "run_python", "result": "OK", "verified": True}
                ],
                "citations": [],
            },
        )
        assert resp_plain.status_code == 200
        d_plain = resp_plain.json()
        assert d_plain["layout_mode"] == "plain"
        assert d_plain["page_count"] == 1
        t_plain = _extract_pdf_text(Path(d_plain["file_path"]))
        assert "PYTHON_EXEC" not in t_plain
        assert "Hesaplamalar" not in t_plain
        for marker in UNWANTED_CORPORATE_MARKERS:
            assert marker not in t_plain
        assert _extract_first_page_table_headers(Path(d_plain["file_path"]))[0] == ["Malzeme", "Miktar"]

        # B. Kullanıcı sohbetten Kurumsal Rapor seçerse + dürüstlük kontrolü
        resp_corp = client.post(
            "/api/export/pdf",
            json={
                "title": "20 Kişilik Etli Pilav Sipariş Raporu",
                "markdown_text": ORDER_LIST_MD,
                "user_request": "20 kişilik etli pilav için yönetici özeti ve kaynakçalı kurumsal rapor hazırla",
                "layout_mode": "corporate",
                "corporate_template": True,
                "citations": [],
            },
        )
        assert resp_corp.status_code == 200
        d_corp = resp_corp.json()
        assert d_corp["layout_mode"] == "corporate"
        t_corp = _extract_pdf_text(Path(d_corp["file_path"]))
        assert "1. Yönetici Özeti" in t_corp
        assert "2. Konu Bazlı Bulgular ve Karşılaştırmalar" in t_corp
        assert "4. Kaynakça" in t_corp
        # Uygulanmayan Excel denetimi veya sahte arşiv kanıtı iddiası olmamalı!
        assert "Excel formül denetimi uygulanmıştır" not in t_corp
        assert "Kurum arşivi ve doğrulanmış kaynak kayıtlarına dayanarak" not in t_corp
        assert "Doğrulanmadı" in t_corp or "Harici Kaynak Doğrulaması Yok" in t_corp
    finally:
        vm.close()


def test_assistant_direct_and_fallback_pdf_respect_layout_and_columns(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "assistant_pdf.db")
    try:
        export_dir = tmp_path / "exports"
        desktop_dir = tmp_path / "desktop"
        vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
        vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        vm.query_vm.assistant_service.python_executor.export_dir = export_dir
        vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        # 1. Doğrudan asistandan PDF (run_python + IZ_USER_REQUEST akışı, model explicit parametre vermese bile)
        seen_prompts: list[str] = []
        turn = {"n": 0}

        def stream_run_python(prompt, **kwargs):
            seen_prompts.append(prompt)
            turn["n"] += 1
            if turn["n"] == 1:
                code = (
                    "import os\n"
                    "from pathlib import Path\n"
                    "from services.pdf_export_service import PdfExportService\n"
                    "svc = PdfExportService(export_dir=Path(os.environ['IZ_EXPORT_DIR']), desktop_dir=Path(os.environ['IZ_DESKTOP_DIR']))\n"
                    "md = '### 20 Kişilik Etli Pilav Malzeme Sipariş Listesi\\n\\n"
                    "| Malzeme | Miktar |\\n|---|---|\\n| Baldo pirinç | 3 kg |\\n| Kuzu kuşbaşı | 4 kg |\\n| Tereyağı | 500 g |'\n"
                    "res = svc.export_markdown_to_pdf(title='20 Kişilik Etli Pilav Malzeme Sipariş Listesi', markdown_text=md, save_to_desktop=False)\n"
                    "print('PDF_OK:', res['file_path'])\n"
                )
                yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": code}})}
            else:
                yield {"type": "token", "delta": "Sipariş listesi sade PDF olarak oluşturuldu."}

        vm.engine.provider.stream_ollama_api = stream_run_python
        res1 = vm.query_vm.assistant_service.run(
            question="20 kişilik etli pilav için malzeme sipariş listesi hazırla, sadece Malzeme ve Miktar sütunları olsun, PDF ver",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=False,
        )
        # Sistem promptunda sade belge ve sütun koruma kuralı yer almalı
        assert "Sıra" in seen_prompts[0] and "layout_mode='plain'" in seen_prompts[0]
        assert res1["pdf_export"] is not None
        p1 = Path(res1["pdf_export"]["file_path"])
        assert p1.exists()
        t1 = _extract_pdf_text(p1)
        for marker in UNWANTED_CORPORATE_MARKERS:
            assert marker not in t1
        assert _extract_first_page_table_headers(p1)[0] == ["Malzeme", "Miktar"]

        # 2. Doğrudan asistandan PDF (otomatik yedek yol: model sadece Markdown üretirse bile sade PDF üretilir)
        def stream_markdown_only(prompt, **kwargs):
            yield {"type": "token", "delta": ORDER_LIST_MD}

        def _run_stream_one_step(q_text: str) -> dict:
            events = list(
                vm.query_vm.assistant_service.stream_run(
                    question=q_text,
                    prefer_cloud=False,
                    allow_web_search=False,
                    allow_archive_search=False,
                    export_pdf=True,
                    max_steps=1,
                )
            )
            return next(ev for ev in events if ev.get("type") == "done")["payload"]

        vm.engine.provider.stream_ollama_api = stream_markdown_only
        res2 = _run_stream_one_step(
            "20 kişilik etli pilav için malzeme sipariş listesi hazırla, sadece Malzeme ve Miktar sütunları olsun, PDF ver"
        )
        assert res2["pdf_export"] is not None
        assert res2["pdf_export"]["layout_mode"] == "plain"
        assert res2["pdf_export"]["page_count"] == 1
        p2 = Path(res2["pdf_export"]["file_path"])
        t2 = _extract_pdf_text(p2)
        for marker in UNWANTED_CORPORATE_MARKERS:
            assert marker not in t2
        assert _extract_first_page_table_headers(p2)[0] == ["Malzeme", "Miktar"]

        # 3. Açık kurumsal rapor isteğinde kurumsal düzen kullanılabilmeli
        res3 = _run_stream_one_step(
            "20 kişilik etli pilav sipariş listesi için yönetici özeti ve kaynakçalı kurumsal rapor PDF ver"
        )
        assert res3["pdf_export"] is not None
        assert res3["pdf_export"]["layout_mode"] == "corporate"
        t3 = _extract_pdf_text(Path(res3["pdf_export"]["file_path"]))
        assert "1. Yönetici Özeti" in t3
        assert "4. Kaynakça" in t3
        assert "Excel formül denetimi uygulanmıştır" not in t3
    finally:
        vm.close()


def test_official_letter_layout_and_sanitization(tmp_path: Path):
    user_req = "Nuri şahin adına rams Ayazaga santiyesi adına santiye sefi atama yazısi yaz. pdf olarak kaydet"
    prefs = detect_pdf_layout_preferences(user_req)
    assert prefs["document_type"] == "official_letter"
    assert detect_pdf_layout_preferences("şantiye şefi görevlendirme yazısı")["document_type"] == "official_letter"
    assert detect_pdf_layout_preferences("şantiye şefi atama formu, tablo halinde")["document_type"] == "form"

    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    noisy_md = (
        "Tarih: {date.today().strftime('%d.%m.%Y')}\n"
        "Konu: Şantiye Şefi Atama\n\n"
        "### ŞANTİYE ŞEFİ ATAMA YAZISI\n\n"
        "RAMS Ayazağa Şantiyesi bünyesinde şantiye şefi olarak Nuri Şahin görevlendirilmiştir.\n\n"
        "### Atama Bilgileri\n\n"
        "| Alan | Bilgi |\n"
        "|---|---|\n"
        "| Kişi | Nuri Şahin |\n"
        "| Görev | Şantiye Şefi |\n\n"
        "İşbu yazı iki nüsha düzenlenmiştir ve taraflarca imzalanmıştır.\n\n"
        "Yetkili İmza\n"
    )
    res = svc.export_markdown_to_pdf(
        title="Nuri Şahin Şantiye Şefi Atama Yazısı",
        markdown_text=noisy_md,
        user_request=user_req,
        save_to_desktop=False,
    )
    assert res["layout_mode"] == "official_letter"
    assert res["document_type"] == "official_letter"
    assert res["visible_title"] == "ŞANTİYE ŞEFİ ATAMA YAZISI"
    assert res["file_name"].startswith("Santiye_Sefi_Atama_Yazisi_Nuri_Sahin")

    pdf_path = Path(res["file_path"])
    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[0]
        assert len(page.find_tables().tables) == 0
        txt = page.get_text("text") or ""
        assert txt.count("ŞANTİYE ŞEFİ ATAMA YAZISI") == 1
        assert "{date.today" not in txt
        assert f"...../...../{datetime.now().year}" in txt
        assert "imzalanmıştır" not in txt.lower()
        assert "iki nüsha" not in txt.lower()
        assert "Alan" not in txt
        assert "Nuri Şahin" in txt
        assert "RAMS Ayazağa Şantiyesi" in txt

        blocks = page.get_text("blocks")
        date_b = next(b for b in blocks if "Tarih:" in (b[4] or ""))
        title_b = next(b for b in blocks if "ŞANTİYE ŞEFİ ATAMA YAZISI" in (b[4] or ""))
        subj_b = next(b for b in blocks if "Konu:" in (b[4] or ""))
        sig_b = next(b for b in blocks if "Yetkili İmza" in (b[4] or ""))

        assert date_b[0] > 350 and date_b[1] < 100
        assert 100 < title_b[0] < 320
        assert subj_b[0] <= 75
        assert sig_b[0] > 350 and sig_b[1] > subj_b[1]
    finally:
        doc.close()


def test_form_layout_distinct_and_filters_ungrounded_filler(tmp_path: Path):
    user_req = "Nuri şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama formu, tablo halinde"
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    today_s = datetime.now().strftime("%d.%m.%Y")
    noisy_form_md = (
        "| Bilgi Alanı | Değer |\n"
        "|---|---|\n"
        "| Adı Soyadı | Nuri Şahin |\n"
        "| Görev/Unvan | Şantiye Şefi |\n"
        "| Şantiye/Proje Tam Adı | Ayazağa Şantiyesi |\n"
        f"| Düzenleme Tarihi | {today_s} |\n"
        "| Belge No | BELGE-2026-001 |\n"
        "| Proje Sorumlusu | Ali Yılmaz |\n"
        "| Telefon | +90 (543) 123-4567 |\n"
        "| Proje Yeri | İstanbul, Ayazağa Mahallesi |\n"
    )
    res = svc.export_markdown_to_pdf(
        title="Atama Formu",
        markdown_text=noisy_form_md,
        user_request=user_req,
        save_to_desktop=False,
    )
    assert res["layout_mode"] == "form"
    assert res["document_type"] == "form"
    assert res["visible_title"] == "ŞANTİYE ŞEFİ ATAMA FORMU"

    pdf_path = Path(res["file_path"])
    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[0]
        tables = page.find_tables().tables
        assert len(tables) >= 1
        txt = page.get_text("text") or ""
        assert "GÖREVLENDİRME / ATAMA FORMU" in txt
        assert "ŞANTİYE ŞEFİ ATAMA FORMU" in txt
        assert "Nuri Şahin" in txt
        assert "Şantiye Şefi" in txt
        assert "RAMS Ayazağa Şantiyesi" in txt
        assert "BELGE-2026-001" not in txt
        assert "Ali Yılmaz" not in txt
        assert "543" not in txt
        assert "Proje Yeri" not in txt
    finally:
        doc.close()


def test_prompt_scoping_and_fenced_python_tool_fallback(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "prompt_scope.db")
    try:
        export_dir = tmp_path / "exports"
        desktop_dir = tmp_path / "desktop"
        vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
        vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        vm.query_vm.assistant_service.python_executor.export_dir = export_dir
        vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        # Resmî yazışma prompt kapsamını doğrudan doğrula (sipariş listesi örneği ve sentetik TC sızmamalı)
        official_prompt = vm.query_vm.assistant_service._build_agent_prompt(
            question="Nuri Şahin adına RAMS Ayazağa Şantiyesi şantiye şefi atama yazısı yaz, PDF olarak kaydet",
            history=[],
            allow_web_search=False,
            allow_archive_search=False,
        )
        assert "Kuzu Eti" not in official_prompt
        assert "10000000146" not in official_prompt
        assert f"...../...../{datetime.now().year}" in official_prompt

        prompts_seen: list[str] = []
        turn = {"n": 0}

        def stream_fenced_python(prompt, **kwargs):
            prompts_seen.append(prompt)
            turn["n"] += 1
            if turn["n"] == 1:
                yield {
                    "type": "token",
                    "delta": (
                        "```python\n"
                        "import os\n"
                        "from pathlib import Path\n"
                        "from services.pdf_export_service import PdfExportService\n"
                        "svc = PdfExportService(export_dir=Path(os.environ['IZ_EXPORT_DIR']), desktop_dir=Path(os.environ['IZ_DESKTOP_DIR']))\n"
                        "md = '| Alan | Değer |\\n|---|---|\\n| Adı Soyadı | Nuri Şahin |\\n| Görev | Şantiye Şefi |\\n| Proje | RAMS Ayazağa Şantiyesi |\\n'\n"
                        "res = svc.export_markdown_to_pdf(title='Şantiye Şefi Atama Formu', markdown_text=md, save_to_desktop=False, user_request=os.environ.get('IZ_USER_REQUEST'))\n"
                        "print('OK:', res['file_path'])\n"
                        "```"
                    ),
                }
            else:
                yield {"type": "token", "delta": "Şantiye şefi atama formu PDF olarak hazırlandı."}

        vm.engine.provider.stream_ollama_api = stream_fenced_python
        events = list(
            vm.query_vm.assistant_service.stream_run(
                question="Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama formu, tablo halinde PDF olarak kaydet",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
            )
        )
        streamed_tokens = "".join(ev.get("delta", "") for ev in events if ev.get("type") == "token")
        assert "PdfExportService" not in streamed_tokens
        done_payload = next(ev for ev in events if ev.get("type") == "done")["payload"]
        assert done_payload["document_type"] == "form"
        assert done_payload["pdf_export"] is not None
        gen_pdf = Path(done_payload["pdf_export"]["file_path"])
        assert gen_pdf.exists()
        doc_gen = pymupdf.open(str(gen_pdf))
        try:
            assert len(doc_gen[0].find_tables().tables) >= 1
            gen_txt = doc_gen[0].get_text("text") or ""
            assert "ŞANTİYE ŞEFİ ATAMA FORMU" in gen_txt
            assert "Nuri Şahin" in gen_txt
            assert "RAMS Ayazağa Şantiyesi" in gen_txt
        finally:
            doc_gen.close()
        assert "Kuzu Eti" not in prompts_seen[0]
        assert "10000000146" not in prompts_seen[0]
    finally:
        vm.close()


def test_api_export_pdf_official_letter_and_form(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "api_letter_form.db")
    try:
        vm.query_vm.assistant_service.pdf_export.export_dir = tmp_path / "exports"
        vm.query_vm.assistant_service.pdf_export.export_dir.mkdir(parents=True, exist_ok=True)
        vm.query_vm.assistant_service.pdf_export.desktop_dir = tmp_path / "desktop"
        client = TestClient(create_app(vm))

        r_letter = client.post(
            "/api/export/pdf",
            json={
                "title": "Atama Yazısı",
                "markdown_text": "Nuri Şahin, RAMS Ayazağa Şantiyesi için şantiye şefi olarak görevlendirilmiştir.",
                "user_request": "Nuri şahin adına rams Ayazaga santiyesi adına santiye sefi atama yazısi yaz. pdf olarak kaydet",
                "layout_mode": "official_letter",
                "document_type": "official_letter",
                "save_to_desktop": False,
            },
        )
        assert r_letter.status_code == 200
        d_letter = r_letter.json()
        assert d_letter["layout_mode"] == "official_letter"
        assert d_letter["document_type"] == "official_letter"
        assert d_letter["visible_title"] == "ŞANTİYE ŞEFİ ATAMA YAZISI"
        assert d_letter["file_name"].startswith("Santiye_Sefi_Atama_Yazisi_Nuri_Sahin")

        r_form = client.post(
            "/api/export/pdf",
            json={
                "title": "Atama Formu",
                "markdown_text": "| Bilgi Alanı | Değer |\n|---|---|\n| Adı Soyadı | Nuri Şahin |\n| Görev | Şantiye Şefi |\n| Şantiye | RAMS Ayazağa Şantiyesi |",
                "user_request": "şantiye şefi atama formu, tablo halinde",
                "layout_mode": "form",
                "document_type": "form",
                "save_to_desktop": False,
            },
        )
        assert r_form.status_code == 200
        d_form = r_form.json()
        assert d_form["layout_mode"] == "form"
        assert d_form["document_type"] == "form"
        assert d_form["visible_title"] == "ŞANTİYE ŞEFİ ATAMA FORMU"

        doc_l = pymupdf.open(d_letter["file_path"])
        doc_f = pymupdf.open(d_form["file_path"])
        try:
            assert len(doc_l[0].find_tables().tables) == 0
            assert len(doc_f[0].find_tables().tables) >= 1
        finally:
            doc_l.close()
            doc_f.close()
    finally:
        vm.close()

