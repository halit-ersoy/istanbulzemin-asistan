"""İstanbulzemin AI — İş Paketi 6 (§12 Kurumsal Çıktı Şablonları & Doğrulanabilirlik) Testleri."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import openpyxl
import pymupdf
import pytest

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.excel_formatter import build_corporate_excel_report
from services.pdf_export_service import (
    PdfExportService,
    inspect_pdf_visual_layout,
    render_pdf_pages_to_images,
)
from services.report_manifest import build_report_manifest, build_verification_summary
from services.response_contract import finalize_contract_fields
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _make_isolated_vm(tmp_path: Path, archive_root: Path) -> MainViewModel:
    policy = SecurityPolicy(
        allowed_roots=[archive_root],
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    engine = EngineModel(
        db_path=tmp_path / "stage6.db",
        security_policy=policy,
        build_hierarchical_profiles=False,
    )
    vm = MainViewModel(engine=engine)
    vm.query_vm.assistant_service.pdf_export.export_dir = tmp_path / "exports"
    vm.query_vm.assistant_service.pdf_export.export_dir.mkdir(parents=True, exist_ok=True)
    vm.query_vm.assistant_service.pdf_export.desktop_dir = tmp_path / "desktop"
    vm.query_vm.assistant_service.python_executor.export_dir = tmp_path / "exports"
    vm.query_vm.assistant_service.python_executor.desktop_dir = tmp_path / "desktop"
    return vm


def test_stage6_12_1_corporate_pdf_template_wide_landscape_repeat_header_and_visual_check(tmp_path: Path):
    """§12.1: Kurumsal PDF şablonu, geniş tablo yatay düzeni, başlık tekrarı, negatif tutar ve görsel denetim."""
    export_dir = tmp_path / "pdf_exports"
    desktop_dir = tmp_path / "pdf_desktop"
    svc = PdfExportService(export_dir=export_dir, desktop_dir=desktop_dir)

    long_fname = (
        "cok_uzun_kurumsal_dosya_adi_2025_revizyon_nihai_sozlesme_ek_protokol_"
        "jeoteknik_sondaj_analiz_raporu_v12.pdf"
    )
    # 1) >=6 sütunlu geniş karşılaştırma tablosu (yatay A4 tetikler)
    wide_table_lines = [
        "| Konu | Belge A (Ana Sözleşme) | Belge B (Ek Protokol) | Fark | Kaynak Konumu | Doğrulama Durumu |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for i in range(1, 22):
        amt_a = 150000 + i * 1000
        amt_b = 125000 + i * 500
        diff = amt_b - amt_a  # negatif tutar
        wide_table_lines.append(
            f"| Kalem-{i:02d} ({'ğüşıöçĞÜŞİÖÇ' if i % 2 == 0 else 'Sondaj'}) | "
            f"{amt_a:,} TL | {amt_b:,} TL | {diff:,} TL | "
            f"{long_fname} (Sayfa {i}) | Kaynaklı · Doğrulandı |".replace(",", ".")
        )

    # 2) 38 satırlı çok sayfalı dikey tablo (başlık satırı sonraki chunk/sayfada tekrar eder)
    tall_table_lines = [
        "| Sıra | Sondaj Kuyusu | Derinlik (m) | Bütçe Sapması |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for idx in range(1, 39):
        tall_table_lines.append(
            f"| {idx} | SK-{idx:03d} (İstanbul Bölgesi — ğüşıöç) | {20 + idx * 1.5:.1f} m | -125.450,50 TL |"
        )

    md_body = (
        "### Bölüm A: Karşılaştırmalı Mali Analiz\n"
        "Aşağıdaki tabloda uzun dosya adları, çok satırlı hücreler ve negatif fark tutarları incelenmiştir.\n\n"
        + "\n".join(wide_table_lines)
        + "\n\n### Bölüm B: Çok Sayfalı Kuyu Metraj Dökümü\n\n"
        + "\n".join(tall_table_lines)
    )

    citations = [
        {
            "doc_id": 101,
            "version_id": 3,
            "sha256": "abc1234567890fedcba",
            "file_name": long_fname,
            "file_path": f"C:/arsiv/{long_fname}",
            "page_number": 4,
            "section_title": "Madde 7 — Teminat ve Kesinti",
            "source_type": "archive",
        },
        {
            "file_name": "Resmi Gazete Tebliği",
            "title": "Kamu İhale Tebliği",
            "url": "https://www.resmigazete.gov.tr/ornek-teblig",
            "accessed_at": "2026-11-19T10:00:00Z",
            "source_type": "web",
        },
    ]
    calcs = [
        {
            "operation": "DIFF",
            "expression": "125500 - 151000",
            "result": "-25.500 TL",
            "unit": "TL",
            "verified": True,
        }
    ]

    result = svc.export_markdown_to_pdf(
        title="2025–2026 Jeoteknik Sondaj ve Sözleşme Fark Raporu (ğüşıöçĞÜŞİÖÇ)",
        markdown_text=md_body,
        save_to_desktop=True,
        status="completed",
        coverage={"knowledge_type": "mixed", "sources_count": 2, "task_id": "tsk-stage6-pdf-01"},
        calculations=calcs,
        project_name="PRJ-IZ-2026 Marmaray Zemin Etüdü",
        version_label="v2.1",
        task_id="tsk-stage6-pdf-01",
        citations=citations,
        methodology="Kesin Decimal aritmetik ve birebir sözleşme hükmü eşleştirmesi.",
        filters=["Sadece aktif sürümler", "2025-2026 Mali Yılı"],
        units=["TL", "m"],
        appendices=[{"title": "Ham Numune Notları", "content": "Tüm kuyularda RQD kayıtları kontrol edildi."}],
    )

    pdf_path = Path(result["file_path"])
    assert pdf_path.exists()
    assert result["desktop_path"] and Path(result["desktop_path"]).exists()
    assert result["verified_badge"] is True
    assert result["sha256"] == result["report_manifest"]["file"]["sha256"]
    assert result["report_manifest"]["task_id"] == "tsk-stage6-pdf-01"

    # Sayfaları görüntüye çevir + görsel düzen denetimi yap (§12.1)
    render_dir = tmp_path / "rendered_pages"
    visual = inspect_pdf_visual_layout(pdf_path, render_dir=render_dir)
    assert visual["valid_layout"] is True, f"Görsel düzen sorunları: {visual['issues']}"
    assert visual["page_count"] >= 4
    assert len(visual["rendered_images"]) == visual["page_count"]
    for img in visual["rendered_images"]:
        p = Path(img)
        assert p.exists() and p.stat().st_size > 1000

    # Hem dikey hem yatay (landscape) sayfalar üretilmiş olmalı
    orientations = {p["orientation"] for p in visual["pages"]}
    assert "portrait" in orientations
    assert "landscape" in orientations

    # PDF metin kontrolü
    doc = pymupdf.open(str(pdf_path))
    try:
        full_text = "\n".join(page.get_text("text") for page in doc)
        page_texts = [page.get_text("text") for page in doc]
    finally:
        doc.close()

    clean_txt = (
        full_text.replace("\u2010", "-")
        .replace("\u200b", "")
        .replace("\ufd3e", "(")
        .replace("\ufd3f", ")")
    )
    norm_text = " ".join(clean_txt.split())
    compact_text = "".join(clean_txt.split())
    assert "1. Yönetici Özeti" in norm_text
    assert "2. Konu Bazlı Bulgular ve Karşılaştırmalar" in norm_text
    assert "3. Hesaplama Yöntemi, Birimler ve Filtreler" in norm_text
    assert "4. Kaynakça" in norm_text
    assert "5. Ekler ve Rapor Manifesti" in norm_text
    assert "PRJ-IZ-2026 Marmaray Zemin Etüdü" in norm_text
    assert "tsk-stage6-pdf-01" in norm_text
    assert "ğüşıöçĞÜŞİÖÇ" in norm_text
    assert "-125.450,50 TL" in norm_text
    assert "https://www.resmigazete.gov.tr/ornek-teblig" in compact_text
    assert "Tablo devamı (sütun başlıkları yinelendi)" in norm_text
    # En az 2 sayfada Kuyu tablosunun başlığı ("Sondaj Kuyusu") yinelenmiş olmalı
    pages_with_kuyu_hdr = sum(1 for pt in page_texts if "Sondaj Kuyusu" in pt)
    assert pages_with_kuyu_hdr >= 2

    # render_pdf_pages_to_images doğrudan çağrısı da çalışmalı
    extra_imgs = render_pdf_pages_to_images(pdf_path, tmp_path / "extra_imgs", dpi=96)
    assert len(extra_imgs) == visual["page_count"]


def test_stage6_12_2_corporate_excel_5_sheets_formulas_charts_legend_and_missing_not_zero(tmp_path: Path):
    """§12.2: 5 sayfalı kurumsal Excel, kaynak/varsayım ayrımı, grafik, renk anahtarı ve belirsiz değerin 0 yapılmaması."""
    xlsx_path = tmp_path / "kurumsal_rapor.xlsx"
    res = build_corporate_excel_report(
        xlsx_path,
        report_title="Zemin Etüdü Maliyet ve Sapma Analizi",
        project_name="PRJ-KADIKOY-04",
        task_id="tsk-stage6-xlsx-01",
        version_label="v1.4",
        status="completed",
        currency_or_unit="TL",
        scope_summary="Aktif ihale dosyaları ve piyasa fiyat güncellemesi",
        filters=["Sadece aktif sürümler", "Birim=TL"],
        data_rows=[
            {
                "item": "Sondaj İşleri Bedeli",
                "unit": "TL",
                "value": 450000,
                "multiplier": 1.2,
                "source_ref": "K-01",
                "source_detail": "Sozlesme_A.pdf · Sayfa 3",
                "calc_note": "%20 fiyat farkı çarpanı",
            },
            {
                "item": "Laboratuvar Analiz Bedeli",
                "unit": "TL",
                "value": 150000,
                "multiplier": 1.0,
                "source_ref": "K-01",
                "source_detail": "Sozlesme_A.pdf · Sayfa 4",
                "calc_note": "Sabit birim bedel",
            },
            {
                "item": "Ek Kazı Belirsiz Kalemi",
                "unit": "TL",
                "value": None,  # Belirsiz! Asla 0 olmamalı
                "source_ref": "K-02",
                "source_detail": "Ek_Tutanak.docx · Bölüm 2",
            },
        ],
        citations=[
            {
                "doc_id": 10,
                "version_id": 2,
                "sha256": "deadbeef12345678",
                "file_name": "Sozlesme_A.pdf",
                "page_number": 3,
                "source_type": "archive",
            },
            {
                "file_name": "Piyasa Endeksi",
                "url": "https://tuik.gov.tr/ornek-endeks",
                "accessed_at": "2026-11-19T11:00:00Z",
                "source_type": "web",
            },
        ],
        warnings=["Ek Kazı Belirsiz Kalemi için tutar kaynakta yer almıyor."],
        inconsistencies=[],
    )

    assert xlsx_path.exists()
    assert res["sheets"] == ["Özet", "Veriler", "Hesaplamalar", "Kaynaklar", "Kontroller"]
    assert res["recalculated"] is True
    assert res["formula_errors"] == []
    assert res["validation"]["valid"] is True
    assert res["verified_badge"] is True
    assert res["report_manifest"]["task_id"] == "tsk-stage6-xlsx-01"

    wb_f = openpyxl.load_workbook(xlsx_path, data_only=False)
    wb_v = openpyxl.load_workbook(xlsx_path, data_only=True)
    try:
        assert wb_f.sheetnames == ["Özet", "Veriler", "Hesaplamalar", "Kaynaklar", "Kontroller"]
        ws_ozet_f, ws_ozet_v = wb_f["Özet"], wb_v["Özet"]
        ws_veriler_v = wb_v["Veriler"]
        ws_hesap_f, ws_hesap_v = wb_f["Hesaplamalar"], wb_v["Hesaplamalar"]
        ws_kaynak_v = wb_v["Kaynaklar"]
        ws_kontrol_v = wb_v["Kontroller"]

        from openpyxl.worksheet.worksheet import Worksheet

        # Grafik ve Renk Anahtarı kontrolü
        assert isinstance(ws_ozet_f, Worksheet)
        assert len(getattr(ws_ozet_f, "_charts", [])) >= 1
        ozet_labels = [ws_ozet_v.cell(r, 1).value for r in range(1, ws_ozet_v.max_row + 1)]
        assert "Renk Anahtarı (Legend)" in ozet_labels

        # Veriler: Belirsiz değer None kalmalı (0 değil!), freeze_panes ve auto_filter açık olmalı
        assert ws_veriler_v.freeze_panes is not None
        assert ws_veriler_v.auto_filter.ref is not None
        belirsiz_row = None
        for r in range(1, ws_veriler_v.max_row + 1):
            if ws_veriler_v.cell(r, 2).value == "Ek Kazı Belirsiz Kalemi":
                belirsiz_row = r
                break
        assert belirsiz_row is not None
        assert ws_veriler_v.cell(belirsiz_row, 4).value is None

        # Hesaplamalar: formüller ve önbellek değerleri (450000*1.2 + 150000*1.0 = 690000)
        assert ws_hesap_f.cell(ws_hesap_f.max_row, 5).value.startswith("=SUM(")
        assert ws_hesap_v.cell(ws_hesap_v.max_row, 3).value == pytest.approx(600000.0)
        assert ws_hesap_v.cell(ws_hesap_v.max_row, 5).value == pytest.approx(690000.0)

        # Özet sayfasındaki formül Hesaplamalar toplamını çekmeli
        ozet_calc_total = None
        for r in range(1, ws_ozet_v.max_row + 1):
            if ws_ozet_v.cell(r, 1).value == "Toplam Hesaplanan Sonuç":
                assert str(ws_ozet_f.cell(r, 2).value).startswith("=Hesaplamalar!")
                ozet_calc_total = ws_ozet_v.cell(r, 2).value
                break
        assert ozet_calc_total == pytest.approx(690000.0)

        # Kaynaklar: web URL ve erişim tarihi + arşiv sürüm/SHA
        kaynak_text = "\n".join(
            str(ws_kaynak_v.cell(r, c).value or "")
            for r in range(1, ws_kaynak_v.max_row + 1)
            for c in range(1, ws_kaynak_v.max_column + 1)
        )
        assert "deadbeef12345678" in kaynak_text
        assert "https://tuik.gov.tr/ornek-endeks" in kaynak_text
        assert "2026-11-19T11:00:00Z" in kaynak_text

        # Kontroller: Eksik alan denetimi uyarısı kaydedilmiş olmalı
        kontrol_text = "\n".join(
            str(ws_kontrol_v.cell(r, c).value or "")
            for r in range(1, ws_kontrol_v.max_row + 1)
            for c in range(1, ws_kontrol_v.max_column + 1)
        )
        assert "Ek Kazı Belirsiz Kalemi" in kontrol_text
        assert "0 ile doldurulmadı" in kontrol_text
    finally:
        wb_f.close()
        wb_v.close()


def test_stage6_12_3_multi_document_compare_report_deterministic_diffs_and_missing_clauses(tmp_path: Path):
    """§12.3: Karşılaştırma raporu şablonu, 'İncelenen kaynakta bulunamadı', sayısal fark ve yorum ayrımı."""
    archive = tmp_path / "archive"
    archive.mkdir()
    doc_a = archive / "IZ-2025-S01_Ana_Sozlesme.md"
    doc_a.write_text(
        "# ANA SÖZLEŞME IZ-2025-S01\n"
        "Proje Kodu: PRJ-IZ-404\n"
        "Teminat Bedeli: 450.000 TL\n"
        "Süre: 120 gün\n"
        "Ödeme Şartları: Hakediş sonrası 30 gün içinde ödenir.\n"
        "Yetkili Mühendis: Ahmet Kaya\n",
        encoding="utf-8",
    )
    doc_b = archive / "IZ-2025-S02_Ek_Sozlesme.md"
    doc_b.write_text(
        "# EK SÖZLEŞME IZ-2025-S02\n"
        "Proje Kodu: PRJ-IZ-505\n"
        "Teminat Bedeli: 620.000 TL\n"
        "Süre: 180 gün\n"
        "Ceza / Gecikme: Günlük binde 5 gecikme cezası uygulanır.\n"
        "Yetkili Mühendis: Zeynep Demir\n",
        encoding="utf-8",
    )

    vm = _make_isolated_vm(tmp_path, archive)
    vm.scan_vm.run_archive_scan([archive])
    vm.query_vm.engine.provider.ollama_model = "none"

    res = vm.query_vm.research(
        query="IZ-2025-S01 ve IZ-2025-S02 sözleşmelerini karşılaştır",
        max_steps=4,
        prefer_cloud=False,
    )
    ans = res["final_synthesis"]

    assert "| Konu | Belge A (" in ans
    assert "| Fark | Kaynak | Doğrulama durumu |" in ans
    assert "İncelenen kaynakta bulunamadı" in ans
    assert "+170.000 TL (B - A)" in ans
    assert "+60 gün (B - A)" in ans

    diffs = [c for c in res.get("calculations", []) if c.get("operation") == "DIFF"]
    assert len(diffs) >= 2
    assert any(c.get("result") == "+170.000 TL" and c.get("verified") is True for c in diffs)
    assert any(c.get("result") == "+60 gün" and c.get("verified") is True for c in diffs)


def test_stage6_12_4_and_12_5_chat_sections_manifest_and_export_enforcement(tmp_path: Path):
    """§12.4 & §12.5: Sohbet yanıt sırası, başarısız çıktının gizlenmesi, manifest bağlama ve HTTP uçları."""
    # 1) response_contract yapısal bölüm sırası ve başarısız/geçersiz çıktı filtresi
    ok_contract = finalize_contract_fields(
        mode="assistant",
        knowledge_type="archive",
        answer_text="Toplam teminat 450.000 TL olarak tespit edildi.\n\nAyrıntılar kaynakta yer alır.",
        citations=[{"doc_id": 1, "version_id": 2, "sha256": "aaa111", "file_name": "Sozlesme.pdf", "page_number": 3}],
        calculations=[{"operation": "SUM", "expression": "300000+150000", "result": "450.000 TL", "unit": "TL", "verified": True}],
        warnings=[],
        file_exports=[
            {"file_name": "ok.pdf", "download_url": "/api/export/pdf/ok.pdf", "validation": {"valid": True}},
            {"file_name": "bad.xlsx", "download_url": "/api/export/file/bad.xlsx", "validation": {"valid": False}},
        ],
        verified=True,
        extra_coverage={"task_id": "tsk-chat-1"},
    )
    sec = ok_contract["coverage"]["response_sections"]
    assert sec["order"] == ["short_answer", "evidence", "calculation", "scope_and_gaps", "actions"]
    assert sec["actions"]["can_export_report"] is True
    assert [f["file_name"] for f in sec["actions"]["verified_exports"]] == ["ok.pdf"]
    assert sec["technical_details"]["collapsible"] is True
    assert sec["technical_details"]["task_id"] == "tsk-chat-1"

    failed_contract = finalize_contract_fields(
        mode="assistant",
        knowledge_type="archive",
        answer_text="Kısmi hata",
        citations=[],
        file_exports=[{"file_name": "bad.pdf", "download_url": "/api/export/pdf/bad.pdf", "validation": {"valid": True}}],
        verified=False,
        validation_rejected=True,
    )
    assert failed_contract["status"] == "failed"
    assert failed_contract["coverage"]["response_sections"]["actions"]["can_export_report"] is False
    assert failed_contract["coverage"]["response_sections"]["actions"]["verified_exports"] == []

    # 2) Manifest ve Doğrulama Etiketi kuralı (§12.5)
    v_partial = build_verification_summary(
        status="partial",
        passed_checks=["Dosya oluşturuldu"],
        warnings=["Eksik kanıt"],
    )
    assert v_partial["verified_badge"] is False
    assert "Kısmi" in v_partial["label"]

    v_none = build_verification_summary(status="completed", passed_checks=[], failed_checks=[])
    assert v_none["verified_badge"] is False

    dummy_file = tmp_path / "dummy.txt"
    dummy_file.write_text("deneme", encoding="utf-8")
    m = build_report_manifest(
        report_title="Deneme",
        file_path=dummy_file,
        task_id="tsk-m1",
        status="completed",
        passed_checks=["Birim testi geçti"],
    )
    assert len(m["file"]["sha256"]) == 64
    assert m["verification"]["verified_badge"] is True
    assert "Birim testi geçti" in m["verification"]["basis_note"]

    # 3) FastAPI /api/export/excel, /api/export/pdf ve enforce_verified reddi
    archive = tmp_path / "arch"
    archive.mkdir()
    (archive / "ornek.md").write_text("# Örnek\nBedel: 100.000 TL\n", encoding="utf-8")
    vm = _make_isolated_vm(tmp_path, archive)
    app = create_app(vm)
    client = TestClient(app)

    resp_xlsx = client.post(
        "/api/export/excel",
        json={
            "title": "API Kurumsal Excel",
            "project_name": "PRJ-WEB-01",
            "task_id": "tsk-web-xlsx",
            "status": "completed",
            "data_rows": [{"item": "Test Bedeli", "unit": "TL", "value": 100000, "multiplier": 1.1}],
            "citations": [{"doc_id": 1, "version_id": 1, "sha256": "111222333", "file_name": "ornek.md"}],
        },
    )
    assert resp_xlsx.status_code == 200
    data_xlsx = resp_xlsx.json()
    assert data_xlsx["sheets"] == ["Özet", "Veriler", "Hesaplamalar", "Kaynaklar", "Kontroller"]
    assert data_xlsx["verified_badge"] is True
    dl = client.get(data_xlsx["download_url"])
    assert dl.status_code == 200
    assert len(dl.content) > 1000

    # enforce_verified=True ile partial/failed çıktı yayımlanamaz (422)
    resp_rej_pdf = client.post(
        "/api/export/pdf",
        json={
            "title": "Kısmi Rapor",
            "markdown_text": "Eksik içerik",
            "status": "partial",
            "enforce_verified": True,
        },
    )
    assert resp_rej_pdf.status_code == 422

    resp_rej_xlsx = client.post(
        "/api/export/excel",
        json={
            "title": "Kısmi Excel",
            "status": "failed",
            "enforce_verified": True,
        },
    )
    assert resp_rej_xlsx.status_code == 422

    # Arayüz dosyalarında §12.4 düzeni ve /api/export/excel düğmesi yer almalı
    html_home = client.get("/")
    assert html_home.status_code == 200
    js_resp = client.get("/static/dashboard.js")
    assert js_resp.status_code == 200
    assert "/api/export/excel" in js_resp.text
    assert "answer-evidence-bar" in js_resp.text
    assert "answer-calc-bar" in js_resp.text
    css_resp = client.get("/static/dashboard.css")
    assert css_resp.status_code == 200
    assert ".evidence-chip" in css_resp.text


def test_ws5_excel_formula_error_marks_invalid_and_blocks_verified_export(tmp_path: Path):
    """WS5 / WS3.1: #DIV/0! vb. formül hatası validation['valid']=False yapmalı ve /api/export/excel 422 ile reddetmelidir."""
    bad_xlsx = tmp_path / "hatali_formul.xlsx"
    res = build_corporate_excel_report(
        bad_xlsx,
        report_title="Formül Hatası Testi",
        status="completed",
        data_rows=[{"item": "Sıfıra Bölme Testi", "unit": "TL", "value": 1000}],
        calculation_specs=[
            {
                "item": "Bölme Hatası Kalemi",
                "source_ref_cell": "=Veriler!D4",
                "assumption": 0,
                "formula": "=C{ROW}/D{ROW}",
                "unit": "Oran",
            }
        ],
        citations=[{"doc_id": 1, "version_id": 1, "sha256": "aaa111", "file_name": "ornek.md"}],
    )
    assert res["formula_errors"]
    assert res["validation"]["valid"] is False
    assert res["verified_badge"] is False

    archive = tmp_path / "arch_err"
    archive.mkdir()
    (archive / "ornek.md").write_text("# Örnek\nBedel: 100.000 TL\n", encoding="utf-8")
    vm = _make_isolated_vm(tmp_path, archive)
    try:
        app = create_app(vm)
        client = TestClient(app)
        resp_bad = client.post(
            "/api/export/excel",
            json={
                "title": "Hatalı Formül API",
                "status": "completed",
                "data_rows": [{"item": "Sıfıra Bölme", "unit": "TL", "value": 1000}],
                "calculation_specs": [
                    {
                        "item": "Bölme Hatası",
                        "source_ref_cell": "=Veriler!D4",
                        "assumption": 0,
                        "formula": "=C{ROW}/D{ROW}",
                    }
                ],
                "citations": [{"doc_id": 1, "version_id": 1, "sha256": "aaa111", "file_name": "ornek.md"}],
                "enforce_verified": True,
            },
        )
        assert resp_bad.status_code == 422
    finally:
        vm.close()

