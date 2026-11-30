"""PDF tarih politikası kabul testleri (tüm PDF yolları, son PDF metninden doğrulamalı)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient
import pymupdf

import services.pdf_export_service as pdf_mod
from services.pdf_export_service import PdfExportService, resolve_pdf_document_date
from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _extract_pdf_text(pdf_path: Path) -> str:
    assert pdf_path.exists(), f"PDF bulunamadı: {pdf_path}"
    doc = pymupdf.open(str(pdf_path))
    try:
        return "\n".join((page.get_text("text") or "") for page in doc)
    finally:
        doc.close()


def _make_app_vm(tmp_path: Path, db_name: str = "date_policy.db") -> tuple[MainViewModel, TestClient]:
    archive = tmp_path / "archive"
    archive.mkdir(exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / db_name)
    install_offline_mock_provider(vm)
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
    vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
    vm.query_vm.assistant_service.python_executor.export_dir = export_dir
    vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir
    app = create_app(vm)
    return vm, TestClient(app)


def test_dateless_official_letter_preserves_start_date_across_all_paths(tmp_path: Path):
    """'Tarih ekleme / tarihsiz olsun / tarih satırı olmasın' resmî atama yazısında belge tarihini kaldırır, göreve başlama tarihini korur."""
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    fixed_now = datetime(2026, 11, 23, 14, 0)
    today_variants = ("23.11.2026", "23/11/2026", "2026-11-23")

    for phrase in ("tarih ekleme", "tarihsiz olsun", "tarih satırı olmasın"):
        user_req = (
            f"Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı yaz, "
            f"{phrase}, göreve başlama tarihi 01.07.2026, PDF olarak kaydet"
        )
        noisy_md = (
            "Tarih: 23/11/2026\n"
            "Konu: Şantiye Şefi Ataması\n\n"
            "Atlas Zemin Mühendislik A.Ş. tarafından Ahmet Yılmaz, Kuzey Metro Şantiyesi'nde "
            "şantiye şefi olarak görevlendirilmiştir.\n\n"
            "Göreve başlama tarihi 01.07.2026 olarak belirlenmiştir.\n\n"
            "Mehmet Kaya\nGenel Müdür\nİmza"
        )
        # Ham explicit_date verilse bile kullanıcı tercihi kazanmalı!
        res = svc.export_markdown_to_pdf(
            title="Şantiye Şefi Atama Yazısı",
            markdown_text=noisy_md,
            user_request=user_req,
            official_letter_date="23/11/2026",
            now=fixed_now,
            save_to_desktop=False,
        )
        assert res["layout_mode"] == "official_letter"
        assert res["date_suppressed"] is True
        assert res["document_date"] is None
        assert res["document_date_source"] == "suppressed"

        txt = _extract_pdf_text(Path(res["file_path"]))
        assert "ŞANTİYE ŞEFİ ATAMA YAZISI" in txt
        assert "Tarih:" not in txt
        assert "...../...../" not in txt
        for tv in today_variants:
            assert tv not in txt
        assert "01.07.2026" in txt
        assert "Göreve başlama tarihi" in txt

    # OfficialDocumentService + /api/assistant/ask ve /api/export/pdf uçtan uca kontrolü
    vm, client = _make_app_vm(tmp_path, db_name="official_dateless.db")
    try:
        vm.query_vm.create_org_profile(
            legal_name="Atlas Zemin Mühendislik İnşaat A.Ş.",
            signatory_name="Mehmet Kaya",
            signatory_title="Genel Müdür",
            is_default=True,
        )
        ask_resp = client.post(
            "/api/assistant/ask",
            json={
                "question": (
                    "Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı yaz, "
                    "tarihsiz olsun, göreve başlama tarihi 01.07.2026, PDF olarak kaydet"
                ),
                "export_pdf": True,
                "save_to_desktop": False,
            },
        )
        assert ask_resp.status_code == 200
        payload = ask_resp.json()
        assert payload["pdf_export"] is not None
        assert payload["pdf_export"]["date_suppressed"] is True
        assert payload["pdf_export"]["document_date"] is None

        ask_pdf_txt = _extract_pdf_text(Path(payload["pdf_export"]["file_path"]))
        assert "Tarih:" not in ask_pdf_txt
        assert "...../...../" not in ask_pdf_txt
        assert "01.07.2026" in ask_pdf_txt
        assert "Ahmet Yılmaz" in ask_pdf_txt
        assert "Kuzey Metro Şantiyesi" in ask_pdf_txt

        # Sohbetten PDF indir (/api/export/pdf) yolu
        exp_resp = client.post(
            "/api/export/pdf",
            json={
                "title": "Şantiye Şefi Atama Yazısı",
                "markdown_text": payload["answer_text"],
                "user_request": "Şantiye şefi atama yazısı, tarih satırı olmasın, göreve başlama tarihi 01.07.2026",
                "document_type": "official_letter",
                "official_letter_date": "23/11/2026",
            },
        )
        assert exp_resp.status_code == 200
        exp_data = exp_resp.json()
        assert exp_data["date_suppressed"] is True
        exp_txt = _extract_pdf_text(Path(exp_data["file_path"]))
        assert "Tarih:" not in exp_txt
        assert "...../...../" not in exp_txt
        assert "23/11/2026" not in exp_txt
        assert "01.07.2026" in exp_txt
    finally:
        vm.close()


def test_plain_order_list_default_and_dateless_preserve_delivery_date(tmp_path: Path):
    """Sade sipariş listesinde varsayılan olarak tarih eklenmez; 'tarihsiz olsun' istendiğinde teslim tarihi korunur."""
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    fixed_now = datetime(2026, 11, 23, 14, 0)

    list_md = (
        "# 20 Kişilik Etli Pilav Malzeme Sipariş Listesi\n\n"
        "| Malzeme | Miktar |\n"
        "|---|---|\n"
        "| Pirinç | 2 kg |\n"
        "| Kuşbaşı Dana Eti | 2,5 kg |\n"
        "| Tereyağı | 250 g |\n"
    )
    # 1. Kullanıcı tarih tercihi belirtmediyse sade listede tarih eklenmez
    res_default = svc.export_markdown_to_pdf(
        title="20 Kişilik Etli Pilav Malzeme Sipariş Listesi",
        markdown_text=list_md,
        user_request="20 kişilik etli pilav için malzeme sipariş listesi hazırla, PDF ver",
        now=fixed_now,
        save_to_desktop=False,
    )
    assert res_default["layout_mode"] == "plain"
    assert res_default["document_date"] is None
    assert res_default["document_date_source"] == "none"
    txt_default = _extract_pdf_text(Path(res_default["file_path"]))
    assert "Tarih:" not in txt_default
    assert "23.11.2026" not in txt_default
    assert "23/11/2026" not in txt_default
    assert "Pirinç" in txt_default
    assert "2,5 kg" in txt_default

    # 2. 'Tarihsiz olsun' + 'teslim tarihi 18.06.2026' -> belge tarihi basılmaz, teslim tarihi korunur
    noisy_list_md = (
        "Tarih: 23.11.2026\n\n"
        "| Malzeme | Miktar |\n"
        "|---|---|\n"
        "| Pirinç | 2 kg |\n"
        "| Kuşbaşı Dana Eti | 2,5 kg |\n\n"
        "**Teslim Tarihi:** 18.06.2026\n"
    )
    res_suppressed = svc.export_markdown_to_pdf(
        title="20 Kişilik Etli Pilav Sipariş Listesi",
        markdown_text=noisy_list_md,
        user_request="20 kişilik etli pilav sipariş listesi, tarihsiz olsun, teslim tarihi 18.06.2026, PDF ver",
        now=fixed_now,
        save_to_desktop=False,
    )
    assert res_suppressed["date_suppressed"] is True
    assert res_suppressed["document_date"] is None
    txt_suppressed = _extract_pdf_text(Path(res_suppressed["file_path"]))
    assert "Tarih: 23.11.2026" not in txt_suppressed
    assert "23.11.2026" not in txt_suppressed
    assert "Teslim Tarihi:" in txt_suppressed
    assert "18.06.2026" in txt_suppressed


def test_form_template_date_rule_and_dateless_form_and_corporate(tmp_path: Path):
    """Formda tarih yalnızca şablon gerektiriyorsa basılır; tarihsiz tercih form ve kurumsal raporda da her tarihi kaldırır."""
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    fixed_now = datetime(2026, 11, 23, 14, 0)

    form_md = (
        "| Bilgi Alanı | Değer |\n"
        "|---|---|\n"
        "| Adı Soyadı | Ahmet Yılmaz |\n"
        "| Görev | Şantiye Şefi |\n"
        "| Şantiye | Kuzey Metro Şantiyesi |\n"
        "| Düzenleme Tarihi | 23.11.2026 |\n"
        "| Göreve Başlama Tarihi | 10.08.2026 |\n"
    )

    # 1. Form, şablon tarih gerektirmiyor ve kullanıcı tarih istememiş -> belge tarihi yok, başlama tarihi korunur
    res_form_default = svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Formu",
        markdown_text=form_md,
        user_request="Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama formu, tablo halinde, göreve başlama tarihi 10.08.2026",
        form_template_requires_date=False,
        now=fixed_now,
        save_to_desktop=False,
    )
    assert res_form_default["layout_mode"] == "form"
    assert res_form_default["document_date"] is None
    txt_form_default = _extract_pdf_text(Path(res_form_default["file_path"]))
    assert "Düzenleme Tarihi" not in txt_form_default
    assert "23.11.2026" not in txt_form_default
    assert "...../...../" not in txt_form_default
    assert "Göreve Başlama Tarihi" in txt_form_default
    assert "10.08.2026" in txt_form_default

    # 2. Form, şablon tarih gerektiriyorsa -> doğrulanmış tek tarih (...../...../2026) basılır
    res_form_tmpl = svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Formu",
        markdown_text=form_md,
        user_request="Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama formu, tablo halinde",
        form_template_requires_date=True,
        now=fixed_now,
        save_to_desktop=False,
    )
    assert res_form_tmpl["document_date"] == "...../...../2026"
    txt_form_tmpl = _extract_pdf_text(Path(res_form_tmpl["file_path"]))
    assert "...../...../2026" in txt_form_tmpl
    assert "23.11.2026" not in txt_form_tmpl

    # 3. Form, şablon gerektirse bile kullanıcı 'tarih satırı olmasın' dediyse -> kullanıcı tercihi kazanır!
    res_form_suppressed = svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Formu",
        markdown_text=form_md,
        user_request="Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama formu, tablo halinde, tarih satırı olmasın, göreve başlama tarihi 10.08.2026",
        form_template_requires_date=True,
        now=fixed_now,
        save_to_desktop=False,
    )
    assert res_form_suppressed["date_suppressed"] is True
    assert res_form_suppressed["document_date"] is None
    txt_form_suppressed = _extract_pdf_text(Path(res_form_suppressed["file_path"]))
    assert "Düzenleme Tarihi" not in txt_form_suppressed
    assert "Tarih:" not in txt_form_suppressed
    assert "...../...../" not in txt_form_suppressed
    assert "23.11.2026" not in txt_form_suppressed
    assert "Göreve Başlama Tarihi" in txt_form_suppressed
    assert "10.08.2026" in txt_form_suppressed

    # 4. Kurumsal rapor: 'tarih ekleme' denirse meta tabloda ve alt şeritte tarih olmaz
    corp_md = "Tarih: 23.11.2026\n\n### Bulgular\n\nSaha ilerleme oranı %84 olarak kaydedilmiştir.\n\n**Teslim Tarihi:** 30.12.2026\n"
    res_corp_suppressed = svc.export_markdown_to_pdf(
        title="Saha İlerleme Raporu",
        markdown_text=corp_md,
        user_request="Yönetici özeti ve kaynakçalı kurumsal rapor hazırla, tarih ekleme, teslim tarihi 30.12.2026",
        layout_mode="corporate",
        corporate_template=True,
        official_letter_date="23.11.2026",
        now=fixed_now,
        save_to_desktop=False,
    )
    assert res_corp_suppressed["layout_mode"] == "corporate"
    assert res_corp_suppressed["date_suppressed"] is True
    assert res_corp_suppressed["document_date"] is None
    txt_corp_suppressed = _extract_pdf_text(Path(res_corp_suppressed["file_path"]))
    assert "23.11.2026" not in txt_corp_suppressed
    assert "Tarih:" not in txt_corp_suppressed
    assert "30.12.2026" in txt_corp_suppressed

    # 5. Kurumsal rapor: tarih tercihi belirtilmediyse otomatik tarih basılır
    res_corp_auto = svc.export_markdown_to_pdf(
        title="Saha İlerleme Raporu",
        markdown_text="### Bulgular\n\nSaha ilerleme oranı %84 olarak kaydedilmiştir.",
        user_request="Yönetici özeti ve kaynakçalı kurumsal rapor hazırla",
        layout_mode="corporate",
        corporate_template=True,
        now=fixed_now,
        save_to_desktop=False,
    )
    assert res_corp_auto["document_date"] == "23.11.2026 14:00"
    txt_corp_auto = _extract_pdf_text(Path(res_corp_auto["file_path"]))
    assert "23.11.2026 14:00" in txt_corp_auto


def test_year_rollover_to_2027_in_final_pdf_text(tmp_path: Path, monkeypatch):
    """2027 yılına geçildiğinde boş şablon ...../...../2027 olarak ve 'bugünün tarihi' 2027 olarak PDF'ye basılır."""
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    now_2027 = datetime(2027, 1, 15, 9, 30)

    letter_md = (
        "Konu: Şantiye Şefi Ataması\n\n"
        "Atlas Zemin Mühendislik A.Ş. tarafından Ahmet Yılmaz, Kuzey Metro Şantiyesi'nde "
        "şantiye şefi olarak görevlendirilmiştir.\n\n"
        "Mehmet Kaya\nGenel Müdür\nİmza"
    )
    # 1. Doğrudan export_markdown_to_pdf ile 2027 boş tarih şablonu
    res_2027 = svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Yazısı",
        markdown_text=letter_md,
        user_request="Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı yaz",
        now=now_2027,
        save_to_desktop=False,
    )
    assert res_2027["document_date"] == "...../...../2027"
    txt_2027 = _extract_pdf_text(Path(res_2027["file_path"]))
    assert "Tarih: ...../...../2027" in txt_2027
    assert "2026" not in txt_2027

    # 2. 'Bugünün tarihini yaz' ile 2027 gerçek tarihi
    res_today_2027 = svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Yazısı",
        markdown_text=letter_md,
        user_request="Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı yaz, bugünün tarihini yaz",
        now=now_2027,
        save_to_desktop=False,
    )
    assert res_today_2027["document_date"] == "15/01/2027"
    txt_today_2027 = _extract_pdf_text(Path(res_today_2027["file_path"]))
    assert "Tarih: 15/01/2027" in txt_today_2027
    assert "2026" not in txt_today_2027

    # 3. Form şablonu tarih gerektiriyorsa 2027 yılına geçer
    res_form_2027 = svc.export_markdown_to_pdf(
        title="Şantiye Şefi Atama Formu",
        markdown_text="| Bilgi Alanı | Değer |\n|---|---|\n| Adı Soyadı | Ahmet Yılmaz |\n| Görev | Şantiye Şefi |\n",
        user_request="Ahmet Yılmaz adına şantiye şefi atama formu",
        form_template_requires_date=True,
        now=now_2027,
        save_to_desktop=False,
    )
    assert res_form_2027["document_date"] == "...../...../2027"
    txt_form_2027 = _extract_pdf_text(Path(res_form_2027["file_path"]))
    assert "...../...../2027" in txt_form_2027
    assert "2026" not in txt_form_2027

    # 4. Çalışma zamanı saati 2027'ye alındığında /api/export/pdf ve OfficialDocumentService 2027 üretir
    class _FixedDatetime2027(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 2, 3, 10, 15, tzinfo=tz)

    monkeypatch.setattr("services.pdf_export_service.datetime", _FixedDatetime2027)
    vm, client = _make_app_vm(tmp_path, db_name="rollover_2027.db")
    try:
        vm.query_vm.create_org_profile(
            legal_name="Atlas Zemin Mühendislik İnşaat A.Ş.",
            signatory_name="Mehmet Kaya",
            signatory_title="Genel Müdür",
            is_default=True,
        )
        # OfficialDocumentService doğrudan
        off_res = vm.query_vm.assistant_service.official_doc_service.start_official_document_workflow(
            question="Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı yaz, PDF olarak kaydet",
            task_id="test-rollover-2027",
            save_to_desktop=False,
            now=now_2027,
        )
        assert off_res["pdf_export"] is not None
        off_txt = _extract_pdf_text(Path(off_res["pdf_export"]["file_path"]))
        assert "Tarih: ...../...../2027" in off_txt
        assert "2026" not in off_txt

        # /api/export/pdf endpoint'i (monkeypatched runtime clock)
        api_res = client.post(
            "/api/export/pdf",
            json={
                "title": "Şantiye Şefi Atama Yazısı",
                "markdown_text": letter_md,
                "user_request": "Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı yaz",
                "document_type": "official_letter",
            },
        )
        assert api_res.status_code == 200
        api_txt = _extract_pdf_text(Path(api_res.json()["file_path"]))
        assert "Tarih: ...../...../2027" in api_txt
        assert "2026" not in api_txt
    finally:
        vm.close()


def test_code_date_expressions_never_printed_and_raw_explicit_date_never_overwrites(tmp_path: Path):
    """Ham explicit_date veya Markdown içindeki kod ifadeleri ({date.today()...}, datetime.now()...) hiçbir PDF'ye basılmaz."""
    svc = PdfExportService(export_dir=tmp_path / "exports", desktop_dir=tmp_path / "desktop")
    fixed_now = datetime(2026, 11, 23, 14, 0)

    malicious_dates = (
        "{date.today().strftime('%d.%m.%Y')}",
        "datetime.now().strftime('%d/%m/%Y')",
        "time.strftime('%Y-%m-%d')",
    )
    forbidden_tokens = ("date.today", "datetime.now", "strftime", "{", "}")

    # 1. Tek çözümleyici doğrulaması
    for bad in malicious_dates:
        resolved = resolve_pdf_document_date(
            "Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı",
            document_type="official_letter",
            explicit_date=bad,
            now=fixed_now,
        )
        assert resolved["document_date"] == "...../...../2026"
        assert resolved["document_date_source"] == "blank_template"

    # 2. Resmî yazı, form, sade liste ve kurumsal rapor PDF çıktılarında kod ifadesi asla basılmaz
    cases = [
        (
            "official_letter",
            "Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı",
            (
                "Tarih: {date.today().strftime('%d.%m.%Y')}\n"
                "Konu: Şantiye Şefi Ataması\n\n"
                "Atlas Zemin A.Ş. tarafından Ahmet Yılmaz görevlendirilmiştir. datetime.now().strftime('%d.%m.%Y')\n\n"
                "Mehmet Kaya\nİmza"
            ),
            False,
            "...../...../2026",
        ),
        (
            "form",
            "Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama formu",
            (
                "| Bilgi Alanı | Değer |\n"
                "|---|---|\n"
                "| Adı Soyadı | Ahmet Yılmaz |\n"
                "| Görev | Şantiye Şefi |\n"
                "| Düzenleme Tarihi | {date.today().strftime('%d.%m.%Y')} |\n"
            ),
            True,
            "...../...../2026",
        ),
        (
            "plain",
            "20 kişilik etli pilav sipariş listesi, PDF ver",
            (
                "Tarih: {date.today().strftime('%d.%m.%Y')}\n\n"
                "| Malzeme | Miktar |\n"
                "|---|---|\n"
                "| Pirinç | 2 kg |\n"
                "| Et | 2,5 kg |\n\n"
                "Not: time.strftime('%Y') otomatik kod basılmamalı.\n"
            ),
            False,
            None,
        ),
        (
            "corporate",
            "Yönetici özeti ve kaynakçalı kurumsal rapor hazırla",
            (
                "### Bulgular\n\n"
                "Değerlendirme notu: {datetime.now().strftime('%d.%m.%Y')} kaydı kontrol edildi.\n"
            ),
            False,
            "23.11.2026 14:00",
        ),
    ]

    for mode, req, md, form_req_date, expected_date in cases:
        res = svc.export_markdown_to_pdf(
            title="Test Belgesi",
            markdown_text=md,
            user_request=req,
            layout_mode=mode,
            corporate_template=(mode == "corporate"),
            official_letter_date="{date.today().strftime('%d.%m.%Y')}",
            form_template_requires_date=form_req_date if mode == "form" else None,
            now=fixed_now,
            save_to_desktop=False,
        )
        assert res["document_date"] == expected_date
        txt = _extract_pdf_text(Path(res["file_path"]))
        for bad_tok in forbidden_tokens:
            assert bad_tok not in txt, f"{mode} PDF'inde yasak kod ifadesi bulundu: {bad_tok}"
        if expected_date is not None:
            assert expected_date in txt
        elif mode == "plain":
            assert "Tarih:" not in txt

    # 3. /api/export/pdf üzerinden kötü niyetli official_letter_date gönderimi
    vm, client = _make_app_vm(tmp_path, db_name="code_expr_api.db")
    try:
        api_res = client.post(
            "/api/export/pdf",
            json={
                "title": "Şantiye Şefi Atama Yazısı",
                "markdown_text": (
                    "Tarih: {date.today().strftime('%d.%m.%Y')}\n"
                    "Konu: Şantiye Şefi Ataması\n\n"
                    "Ahmet Yılmaz, Kuzey Metro Şantiyesi'nde şantiye şefi olarak görevlendirilmiştir.\n\n"
                    "Yetkili İmza"
                ),
                "user_request": "Ahmet Yılmaz adına Kuzey Metro Şantiyesi için şantiye şefi atama yazısı",
                "document_type": "official_letter",
                "official_letter_date": "{date.today().strftime('%d.%m.%Y')}",
            },
        )
        assert api_res.status_code == 200
        api_txt = _extract_pdf_text(Path(api_res.json()["file_path"]))
        for bad_tok in forbidden_tokens:
            assert bad_tok not in api_txt
        assert f"Tarih: ...../...../{datetime.now().year}" in api_txt
    finally:
        vm.close()
