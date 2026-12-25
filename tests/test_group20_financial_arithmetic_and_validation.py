"""Grup 20 regresyon testleri: aritmetik denklem doğrulama, mali/bordro/dekont hesaplama, terim çapraz doğrulama ve kaynak bütünlüğü."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import re

import openpyxl
import pymupdf

from services.answer_validation import verify_answer_claims
from services.general_assistant_service import GeneralAssistantService
from tests.test_multi_person_profile_010 import _build_temp_app
from tests.test_workbook_chat_edit import (
    _WorkbookAwareScriptedProvider,
    _make_auth_headers,
    _parse_ndjson,
)


def _make_kitap1_xlsx_bytes() -> bytes:
    """Gerçek Kitap1.xlsx düzeninde (16. satır başlık, 17. satır 2026/01 M17=45.863,38, 18. satır 2026/02 M18=77.737,50) dosya üretir."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sayfa1"
    # İlk 15 satır üst bilgi / özet satırları (başlık 16. satırda)
    ws.append(["BORDRO İCMAL TABLOSU"])
    for row_idx in range(2, 16):
        ws.append([f"Üst Bilgi {row_idx}"])
    headers = [
        "DÖNEM", "KİŞİ", "B", "C", "D", "SGK MATRAHI", "G", "H", "I", "J",
        "GELİR VERGİSİ MATRAHI", "KÜMÜLATİF VERGİ MATRAHI", "GELİR VERGİSİ", "DAMGA VERGİSİ",
    ]
    ws.append(headers)
    # Satır 17: 2026/01 -> K17=297873.54, L17=297873.54, M17=45863.38, N17=2010.16
    ws.append(["2026/01", "Ocak Bordro", "", "", "", 247725.00, "", "", "", "", 297873.54, 297873.54, 45863.38, 2010.16])
    # Satır 18: 2026/02 -> K18=329991.43, L18=627864.97, M18=77737.50, N18=2254.00
    ws.append(["2026/02", "Şubat Bordro", "", "", "", 247725.00, "", "", "", "", 329991.43, 627864.97, 77737.50, 2254.00])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_vinov_pdf_bytes() -> bytes:
    """VakıfBank VİNOV erken ödeme dekontu (dekont (43).pdf) metnini içeren geçerli PDF üretir."""
    doc = pymupdf.open()
    page = doc.new_page()
    lines = [
        "VakıfBank VİNOV Erken Ödeme Dekontu",
        "VİNOV Tutarı: 10.000.000,00 TL",
        "İskonto Edilen Tutar: 1.000.000,00 TL",
        "Vergi Dahil Kesinti Tutarı: 203.350,00 TL",
        "Net Ödenen Tutar: 796.650,00 TL",
        "Düzenlenme Tarihi: 07.12.2026",
        "Vade Tarihi: 21.05.2027",
        "Faiz Oranı: %42",
    ]
    font_candidates = (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/segoeui.ttf"),
        Path("C:/Windows/Fonts/tahoma.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    )
    font_path = next((p for p in font_candidates if p.is_file()), None)
    if font_path is not None:
        page.insert_font(fontname="trsans", fontfile=str(font_path))
    y = 72
    for ln in lines:
        if font_path is not None:
            page.insert_text((72, y), ln, fontsize=11, fontname="trsans")
        else:
            page.insert_text((72, y), ln, fontsize=11)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data


class _MockStatutoryWebSearch:
    def __init__(self, items: list[dict[str, str]]) -> None:
        self._items = items

    def search_and_extract_with_status(self, queries, *, max_results_per_query: int = 6, fetch_top_pages: int = 4):
        return {"items": list(self._items), "status": "ok", "error": ""}


def test_arithmetic_contradiction_detector_rejects_bad_equations_and_allows_cent_rounding() -> None:
    from services.answer_validation import detect_arithmetic_contradictions

    bad_ans = (
        "2026 gelir vergisi hesabında 1. dilim 28.500 TL + 2. dilim 21.574,71 TL ≈ 45.863,38 TL olarak "
        "hesaplanmıştır."
    )
    errs = detect_arithmetic_contradictions(bad_ans)
    assert errs

    # Sayılar kaynakta/calculations içinde geçse bile verify_answer_claims numeric_verified=False döndürmeli
    evs = [
        {
            "source_type": "attached",
            "file_name": "Kitap1.xlsx",
            "text": "2026/01 | GV Matrahı: 297.873,54 | Gelir Vergisi: 45.863,38 | Damga Vergisi: 2.010,16",
        },
        {
            "source_type": "web",
            "file_name": "GİB 2026 Tarife",
            "url": "https://www.gib.gov.tr/2026-gelir-vergisi",
            "text": "2026 yılı gelir vergisi tarifesi: 190.000 TL'ye kadar %15 (28.500 TL), 400.000 TL'nin 190.000 TL'si için 28.500 TL, fazlası %20.",
        },
    ]
    calcs = [
        {
            "operation": "BRACKET_TAX",
            "expression": "190.000 × %15",
            "operands": ["190.000", "%15"],
            "result": "28500.00",
            "verified": True,
        },
        {
            "operation": "BRACKET_TAX",
            "expression": "107.873,54 × %20",
            "operands": ["107.873,54", "%20"],
            "result": "21574.71",
            "verified": True,
        },
    ]
    rep_bad = verify_answer_claims(bad_ans, evs, calculations=calcs, knowledge_type="mixed")
    assert rep_bad.numeric_verified is False
    assert rep_bad.verified is False

    # 0,02 TL üzerindeki küçük sapmalar, parantez ve LaTeX biçimli hatalı denklemler de yakalanmalı
    assert detect_arithmetic_contradictions("100,00 + 50,00 = 150,05 TL")
    assert detect_arithmetic_contradictions("100,00 × %20 = 25,00 TL")
    assert detect_arithmetic_contradictions("(28.500 + 21.574,71 ≈ 45.863,38 TL)")
    assert detect_arithmetic_contradictions("Hesaplama: ((28.500 + 21.574,71) ≈ 45.863,38 TL)")
    assert detect_arithmetic_contradictions("28.500 + 21.574,71 ≈ 45.863,38 TL (2026)")
    assert detect_arithmetic_contradictions("28.500 + 21.574,71 $\\approx$ **45.863,38 TL**")
    assert detect_arithmetic_contradictions("$$28.500 + 21.574{,}71 \\approx \\mathbf{45.863{,}38\\text{ TL}}$$")
    assert (
        detect_arithmetic_contradictions(
            "$$190.000 \\times 15\\% + 107.873{,}54 \\times 20\\% = 28.500{,}00 + 21.574{,}71 = \\mathbf{50.074{,}71\\text{ TL}}$$"
        )
        == []
    )
    assert detect_arithmetic_contradictions("(1.000.000,00 - 203.350,00 = 796.650,00 TL)") == []

    # Doğru denklemler ve <= 0,02 TL yuvarlama farkları kabul edilmeli
    good_ans = (
        "190.000 × %15 = 28.500,00 TL; 107.873,54 × %20 = 21.574,71 TL; "
        "28.500,00 + 21.574,71 = 50.074,71 TL; 50.074,71 - 4.211,33 = 45.863,38 TL. "
        "Dekontta 1.000.000 × 0,42 × 166 / 360 = 193.666,67 TL ve "
        "193.666,67 + 9.683,33 = 203.350,00 TL, 1.000.000,00 - 203.350,00 = 796.650,00 TL."
    )
    assert detect_arithmetic_contradictions(good_ans) == []
    rep_good = verify_answer_claims(
        good_ans,
        evs + [
            {
                "source_type": "attached",
                "file_name": "dekont (43).pdf",
                "text": (
                    "İskonto Edilen Tutar: 1.000.000,00\n"
                    "Vergi Dahil Kesinti Tutarı: 203.350,00 TL\n"
                    "Net Ödenen Tutar: 796.650,00 TL\n"
                    "Düzenlenme Tarihi: 07.12.2026\n"
                    "Vade Tarihi: 21.05.2027\n"
                    "Faiz Oranı: %42"
                ),
            }
        ],
        calculations=calcs + [
            {
                "operation": "SUM",
                "expression": "28.500,00 + 21.574,71",
                "operands": ["28.500,00", "21.574,71"],
                "result": "50074.71",
                "verified": True,
            },
            {
                "operation": "SUBTRACT",
                "expression": "50.074,71 - 4.211,33",
                "operands": ["50.074,71", "4.211,33"],
                "result": "45863.38",
                "verified": True,
            },
            {
                "operation": "INTEREST",
                "expression": "1.000.000 × 0,42 × 166 ÷ 360",
                "operands": ["1.000.000", "0,42", "166", "360"],
                "result": "193666.67",
                "verified": True,
            },
            {
                "operation": "BSMV",
                "expression": "193.666,67 × %5",
                "operands": ["193.666,67", "%5"],
                "result": "9683.33",
                "verified": True,
            },
        ],
        knowledge_type="mixed",
    )
    assert rep_good.numeric_verified is True
    assert rep_good.verified is True


def test_financial_tax_calculator_kitap1_2026_payroll_and_vinov_receipt(tmp_path: Path) -> None:
    from services.financial_tax_calculator import (
        calculate_discount_receipt,
        calculate_progressive_income_tax,
        extract_and_calculate_from_evidence,
    )

    gv_res = calculate_progressive_income_tax(
        "297.873,54",
        year=2026,
        reported_net_tax="45.863,38",
        statutory_source_verified=False,
    )
    assert gv_res["brackets"][0]["tax_amount"] == "28500.00"
    assert gv_res["brackets"][1]["tax_amount"] == "21574.71"
    assert gv_res["gross_income_tax"] == "50074.71"
    assert gv_res["gv_exemption"] == "4211.33"
    assert gv_res["net_income_tax"] == "45863.38"
    assert gv_res["exemption_basis"] == "derived_table_difference"
    assert gv_res["exemption_verified_by_statute"] is False
    assert all(c["verified"] is True for c in gv_res["calculations"])

    # 2026/02 (Şubat) kümülatif matrahlı GV/DV + asgari ücret istisnası
    gv_feb = calculate_progressive_income_tax(
        "329.991,43",
        cumulative_prev_base="297.873,54",
        year=2026,
        reported_net_tax="77.737,50",
        gross_wage="330.000,00",
        reported_net_dv="2.254,00",
        statutory_source_verified=True,
    )
    assert gv_feb["brackets"][0]["bracket_index"] == 2
    assert gv_feb["brackets"][0]["tax_amount"] == "20425.29"
    assert gv_feb["brackets"][1]["bracket_index"] == 3
    assert gv_feb["brackets"][1]["tax_amount"] == "61523.54"
    assert gv_feb["gross_income_tax"] == "81948.83"
    assert gv_feb["gv_exemption"] == "4211.33"
    assert gv_feb["net_income_tax"] == "77737.50"
    assert gv_feb["stamp_tax"]["gross_stamp_tax"] == "2504.70"
    assert gv_feb["stamp_tax"]["dv_exemption"] == "250.70"
    assert gv_feb["stamp_tax"]["net_stamp_tax"] == "2254.00"
    assert all(c["verified"] is True for c in gv_feb["calculations"])

    vinov_res = calculate_discount_receipt(
        "1.000.000,00",
        deduction_total="203.350,00",
        net_paid="796.650,00",
        annual_rate="%42",
        issue_date="07.12.2026",
        maturity_date="21.05.2027",
    )
    assert vinov_res["balance_matches"] is True
    assert vinov_res["days_used"] == 166
    assert vinov_res["day_count_basis"] == 360
    assert vinov_res["interest_amount"] == "193666.67"
    assert vinov_res["bsmv_amount"] == "9683.33"
    assert vinov_res["formula_deduction_total"] == "203350.00"
    assert vinov_res["formula_matches"] is True
    assert vinov_res["contains_stopaj"] is False
    assert all(c["verified"] is True for c in vinov_res["calculations"])

    # Gerçek dekont (43).pdf düzeni: `FAIZ ORANI(%) 42` ve iki satırlı `VERGI DAHIL KESINTI\nTUTARI 203.350,00 T`
    real_dekont_ev = [
        {
            "source_type": "attached",
            "file_name": "dekont (43).pdf",
            "text": (
                "VakıfBank\n"
                "VİNOV Tutarı 10.000.000,0\n"
                "ISKONTO EDILEN TUTAR 1.000.000,00\n"
                "VERGI DAHIL KESINTI\nTUTARI 203.350,00 T\n"
                "NET ODENEN TUTAR 796.650,00 TL\n"
                "DUZENLENME TARIHI 07.12.2026\n"
                "VADE TARIHI 21.05.2027\n"
                "FAIZ ORANI(%) 42\n"
            ),
        }
    ]
    ext_vinov = extract_and_calculate_from_evidence("Bu dekonttaki kesintiyi analiz et", real_dekont_ev)
    assert ext_vinov is not None
    assert ext_vinov["kind"] == "discount_receipt"
    assert ext_vinov["result"]["annual_rate"] == "0.42"
    assert ext_vinov["result"]["interest_amount"] == "193666.67"
    assert ext_vinov["result"]["bsmv_amount"] == "9683.33"
    assert ext_vinov["result"]["formula_deduction_total"] == "203350.00"
    assert ext_vinov["result"]["formula_matches"] is True
    assert ext_vinov["result"]["balance_matches"] is True

    # Gerçek Kitap1.xlsx düzeni (16. satır başlık, SGK MATRAHI + GELİR VERGİSİ MATRAHI + KÜMÜLATİF VERGİ MATRAHI)
    kitap1_path = tmp_path / "Kitap1.xlsx"
    kitap1_path.write_bytes(_make_kitap1_xlsx_bytes())
    kitap1_ev = [{"source_type": "attached", "file_name": "Kitap1.xlsx", "file_path": str(kitap1_path), "text": "2026/01 45.863,38"}]
    ext_jan = extract_and_calculate_from_evidence("2026/01 satırındaki gelir vergisi nasıl hesaplandı?", kitap1_ev)
    assert ext_jan is not None
    assert ext_jan["kind"] == "payroll_income_tax"
    assert ext_jan["sheet_name"] == "Sayfa1"
    assert ext_jan["cell_address"] == "M17"
    assert ext_jan["result"]["tax_base"] == "297873.54"
    assert ext_jan["result"]["cumulative_prev_base"] == "0.00"
    assert ext_jan["result"]["gross_income_tax"] == "50074.71"
    assert ext_jan["result"]["net_income_tax"] == "45863.38"

    ext_feb = extract_and_calculate_from_evidence("2026/02 Şubat gelir vergisi nasıl hesaplandı?", kitap1_ev)
    assert ext_feb is not None
    assert ext_feb["kind"] == "payroll_income_tax"
    assert ext_feb["sheet_name"] == "Sayfa1"
    assert ext_feb["cell_address"] == "M18"
    assert ext_feb["result"]["tax_base"] == "329991.43"
    assert ext_feb["result"]["cumulative_prev_base"] == "297873.54"
    assert ext_feb["result"]["gross_income_tax"] == "81948.83"
    assert ext_feb["result"]["gv_exemption"] == "4211.33"
    assert ext_feb["result"]["net_income_tax"] == "77737.50"


def test_vinov_receipt_term_cross_validation_rejects_stopaj_and_cost_misinterpretation() -> None:
    receipt_ev = [
        {
            "source_type": "attached",
            "file_name": "dekont (43).pdf",
            "text": (
                "VakıfBank VİNOV Erken Ödeme Dekontu\n"
                "VİNOV Tutarı: 10.000.000,00 TL\n"
                "ISKONTO EDILEN TUTAR 1.000.000,00\n"
                "VERGI DAHIL KESINTI\nTUTARI 203.350,00 T\n"
                "NET ODENEN TUTAR 796.650,00 TL\n"
                "DUZENLENME TARIHI 07.12.2026\n"
                "VADE TARIHI 21.05.2027\n"
                "FAIZ ORANI(%) 42"
            ),
        },
        {
            "source_type": "web",
            "file_name": "Gider Vergileri Kanunu BSMV",
            "url": "https://www.gib.gov.tr/bsmv",
            "text": "6802 sayılı Gider Vergileri Kanunu uyarınca banka işlemlerinde %5 BSMV uygulanır ve finansman gideri olarak dikkate alınır.",
        },
    ]

    bad_314 = (
        "VakıfBank VİNOV dekontunda 1.000.000,00 TL erken ödeme maliyeti/faizi, "
        "203.350,00 TL ise stopaj (vergi kesintisi) olarak kesilmiştir. Net ödenen tutar 796.650,00 TL'dir."
    )
    rep_314 = verify_answer_claims(bad_314, receipt_ev, knowledge_type="mixed")
    assert rep_314.semantic_verified is False
    assert rep_314.verified is False

    bad_320 = (
        "Önceki analize göre kesilen 203.350,00 TL stopaj iadesi için 1A dilekçesi verebilir, "
        "50.000 TL ve 500.000 TL YMM raporu sınırları kapsamında iade talep edebilirsiniz."
    )
    rep_320 = verify_answer_claims(bad_320, receipt_ev, knowledge_type="mixed")
    assert rep_320.semantic_verified is False
    assert rep_320.verified is False

    good_ans = (
        "Ekli dekontta stopaj (tevkifat) kesintisi bulunmamaktadır. "
        "1.000.000,00 TL iskonto edilen/erken ödenen anapara payıdır. "
        "203.350,00 TL tutarındaki vergi dahil kesinti ise 193.666,67 TL faiz ve 9.683,33 TL (%5 BSMV) toplamıdır "
        "(1.000.000,00 - 203.350,00 = 796.650,00 TL). Stopaj iadesi söz konusu değildir; "
        "faiz ve BSMV finansman gideri olarak dikkate alınabilir."
    )
    rep_good = verify_answer_claims(
        good_ans,
        receipt_ev,
        calculations=[
            {"operation": "INTEREST", "result": "193666.67", "verified": True},
            {"operation": "BSMV", "result": "9683.33", "verified": True},
        ],
        knowledge_type="mixed",
    )
    assert rep_good.numeric_verified is True
    assert rep_good.semantic_verified is True
    assert rep_good.verified is True


def test_end_to_end_kitap1_2026_payroll_gate_citations_and_broken_draft_rejection(tmp_path: Path) -> None:
    client, vm, _ = _build_temp_app(tmp_path, db_name="group20_kitap1.db")
    try:
        _make_auth_headers(vm, client)
        xlsx_bytes = _make_kitap1_xlsx_bytes()
        sid_bad = "g20-kitap1-bad"
        up_bad = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_bad, "file_name": "Kitap1.xlsx"},
            content=xlsx_bytes,
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert up_bad.status_code == 200
        aid_bad = up_bad.json()["attachment_id"]

        # A) Aritmetik hatalı taslağı inatla üreten model sessizce korunmamalı ve verified=False/rejected olmalı
        class _BrokenArithProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                return "2026/01 gelir vergisi: 28.500 + 21.574,71 ≈ 45.863,38 TL olarak hesaplanmıştır."

        vm.engine.provider = _BrokenArithProvider()
        r_bad = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_bad,
                "question": "2026/01 satırındaki gelir vergisi nasıl hesaplandı?",
                "attachment_ids": [aid_bad],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r_bad.status_code == 200
        d_bad = next(e["payload"] for e in _parse_ndjson(r_bad.text) if e["type"] == "done")
        assert d_bad["coverage"]["verified"] is False
        assert d_bad["coverage"]["numeric_verified"] is False
        assert d_bad["coverage"]["validation_rejected"] is True
        assert d_bad["coverage"]["response_tier"] != "verified"
        assert "≈ 45.863,38" not in d_bad["answer_text"]
        assert not any(
            "akışı tamamlanamadan kesildiği" in str(w).lower()
            for w in (d_bad.get("warnings") or [])
        )
        assert any(c.get("verified") is True and c.get("result") in {"50074.71", "4211.33"} for c in d_bad["calculations"])
        att_cits_bad = [c for c in d_bad["citations"] if c.get("source_type") == "attached"]
        assert att_cits_bad
        assert att_cits_bad[0].get("sheet_name") == "Sayfa1"
        assert att_cits_bad[0].get("cell_address") == "M17"
        assert att_cits_bad[0].get("sha256")
        assert any(ev.get("source_type") == "attached" and ev.get("cell_address") == "M17" for ev in d_bad["coverage"]["response_sections"]["evidence"])

        # B) Web mevzuat kaynağıyla + deterministik hesaplama aracıyla doğrulanan tam başarılı akış
        sid_ok = "g20-kitap1-ok"
        up_ok = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_ok, "file_name": "Kitap1.xlsx"},
            content=xlsx_bytes,
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert up_ok.status_code == 200
        aid_ok = up_ok.json()["attachment_id"]

        vm.query_vm.assistant_service.web_search = _MockStatutoryWebSearch([
            {
                "title": "GİB 2026 Gelir Vergisi Tarifesi ve Asgari Ücret İstisnası",
                "url": "https://www.gib.gov.tr/2026-tarife-istisna",
                "snippet": "2026 yılı tarifesi: 190.000 TL'ye kadar %15, 400.000 TL'ye kadar %20; aylık asgari ücret gelir vergisi istisnası uygulanır.",
                "excerpt": "2026 yılı gelir vergisi dilimleri %15 (190.000 TL) ve %20 (400.000 TL); 2026 asgari ücret gelir vergisi istisnası 4.211,33 TL.",
                "accessed_at": "2026-12-25T07:00:00Z",
            }
        ])

        class _CompliantPayrollProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                if "[ARAÇ SONUCU (web_search)]" in prompt:
                    return (
                        "Kitap1.xlsx (Sayfa1, M17) 2026/01 bordro gelir vergisi hesabı:\n"
                        "- 1. dilim: 190.000,00 × %15 = 28.500,00 TL\n"
                        "- 2. dilim: 107.873,54 × %20 = 21.574,71 TL\n"
                        "- Brüt gelir vergisi: 28.500,00 + 21.574,71 = 50.074,71 TL\n"
                        "- Asgari ücret gelir vergisi istisnası: 4.211,33 TL\n"
                        "- Net gelir vergisi: 50.074,71 - 4.211,33 = 45.863,38 TL"
                    )
                if "[ARAÇ SONUCU (calculate_financial_tax)]" in prompt:
                    return json.dumps(
                        {"tool": "web_search", "args": {"query": "2026 gelir vergisi dilimleri asgari ücret istisnası"}},
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "tool": "calculate_financial_tax",
                        "args": {
                            "mode": "income_tax",
                            "year": 2026,
                            "tax_base": 297873.54,
                            "reported_net_tax": 45863.38,
                        },
                    },
                    ensure_ascii=False,
                )

        vm.engine.provider = _CompliantPayrollProvider()
        r_ok = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_ok,
                "question": "2026/01 satırındaki gelir vergisi nasıl hesaplandı?",
                "attachment_ids": [aid_ok],
                "allow_archive_search": False,
                "allow_web_search": True,
            },
        )
        assert r_ok.status_code == 200
        d_ok = next(e["payload"] for e in _parse_ndjson(r_ok.text) if e["type"] == "done")
        assert d_ok["status"] == "completed"
        assert d_ok["coverage"]["verified"] is True
        assert d_ok["coverage"]["numeric_verified"] is True
        assert d_ok["coverage"]["semantic_verified"] is True
        assert d_ok["coverage"]["response_tier"] == "verified"
        calc_results = {str(c.get("result") or "") for c in d_ok["calculations"] if c.get("verified") is True}
        assert {"28500.00", "21574.71", "50074.71", "4211.33", "45863.38"}.issubset(calc_results)
        assert any(c.get("source_type") == "attached" and c.get("sheet_name") == "Sayfa1" and c.get("cell_address") == "M17" for c in d_ok["citations"])
        assert any(c.get("source_type") == "web" for c in d_ok["citations"])
        assert any(ev.get("source_type") == "attached" and ev.get("cell_address") == "M17" for ev in d_ok["coverage"]["response_sections"]["evidence"])
        assert any(ev.get("source_type") == "web" for ev in d_ok["coverage"]["response_sections"]["evidence"])

        # C) Web/arşiv mevzuat kaynağı yokken kesin yasal istisna tutarı iddia edilirse verified=True OLMAMALI
        sid_nostat = "g20-kitap1-nostat"
        up_ns = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_nostat, "file_name": "Kitap1.xlsx"},
            content=xlsx_bytes,
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert up_ns.status_code == 200
        aid_ns = up_ns.json()["attachment_id"]

        class _NoStatProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                if "[ARAÇ SONUCU (calculate_financial_tax)]" in prompt:
                    return (
                        "2026 yılı gelir vergisi tarifesine göre brüt 50.074,71 TL hesaplanmış olup "
                        "2026 asgari ücret gelir vergisi istisnası 4.211,33 TL düşülerek 45.863,38 TL bulunmuştur."
                    )
                return json.dumps(
                    {
                        "tool": "calculate_financial_tax",
                        "args": {"mode": "income_tax", "year": 2026, "tax_base": 297873.54, "reported_net_tax": 45863.38},
                    },
                    ensure_ascii=False,
                )

        vm.engine.provider = _NoStatProvider()
        r_ns = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_nostat,
                "question": "2026/01 gelir vergisi nasıl hesaplandı?",
                "attachment_ids": [aid_ns],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r_ns.status_code == 200
        d_ns = next(e["payload"] for e in _parse_ndjson(r_ns.text) if e["type"] == "done")
        assert d_ns["coverage"]["verified"] is False
        assert d_ns["coverage"]["response_tier"] != "verified"

        # D) 2026/02 (Şubat) kümülatif matrahlı bordro akışı (M18 hücresi ve 2. + 3. dilim hesabı)
        sid_feb = "g20-kitap1-feb"
        up_feb = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_feb, "file_name": "Kitap1.xlsx"},
            content=xlsx_bytes,
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert up_feb.status_code == 200
        aid_feb = up_feb.json()["attachment_id"]

        class _CompliantFebPayrollProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                if "[ARAÇ SONUCU (web_search)]" in prompt:
                    return (
                        "Kitap1.xlsx (Sayfa1, M18) 2026/02 Şubat bordro gelir vergisi hesabı:\n"
                        "- 2. dilim kalanı: 102.126,46 × %20 = 20.425,29 TL\n"
                        "- 3. dilim: 227.864,97 × %27 = 61.523,54 TL\n"
                        "- Brüt gelir vergisi: 20.425,29 + 61.523,54 = 81.948,83 TL\n"
                        "- Asgari ücret gelir vergisi istisnası: 4.211,33 TL\n"
                        "- Net gelir vergisi: 81.948,83 - 4.211,33 = 77.737,50 TL\n"
                        "- Damga vergisi (N18): 2.254,00 TL"
                    )
                if "[ARAÇ SONUCU (calculate_financial_tax)]" in prompt:
                    return json.dumps(
                        {"tool": "web_search", "args": {"query": "2026 gelir vergisi dilimleri asgari ücret istisnası"}},
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "tool": "calculate_financial_tax",
                        "args": {
                            "mode": "income_tax",
                            "year": 2026,
                            "tax_base": 329991.43,
                            "cumulative_prev_base": 297873.54,
                            "reported_net_tax": 77737.50,
                        },
                    },
                    ensure_ascii=False,
                )

        vm.engine.provider = _CompliantFebPayrollProvider()
        r_feb = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_feb,
                "question": "2026/02 Şubat satırındaki gelir vergisi ve damga vergisi nasıl hesaplandı?",
                "attachment_ids": [aid_feb],
                "allow_archive_search": False,
                "allow_web_search": True,
            },
        )
        assert r_feb.status_code == 200
        d_feb = next(e["payload"] for e in _parse_ndjson(r_feb.text) if e["type"] == "done")
        assert d_feb["status"] == "completed"
        assert d_feb["coverage"]["verified"] is True
        assert d_feb["coverage"]["response_tier"] == "verified"
        feb_calc_results = {str(c.get("result") or "") for c in d_feb["calculations"] if c.get("verified") is True}
        assert {"20425.29", "61523.54", "81948.83", "4211.33", "77737.50"}.issubset(feb_calc_results)
        assert any(c.get("source_type") == "attached" and c.get("sheet_name") == "Sayfa1" and c.get("cell_address") == "M18" for c in d_feb["citations"])
        assert any(c.get("source_type") == "web" for c in d_feb["citations"])
    finally:
        vm.close()


def test_end_to_end_vinov_receipt_and_stopaj_followup_premise_correction(tmp_path: Path) -> None:
    client, vm, cat = _build_temp_app(tmp_path, db_name="group20_vinov.db")
    try:
        _make_auth_headers(vm, client)
        pdf_bytes = _make_vinov_pdf_bytes()
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as check_doc:
            extracted_pdf_text = "\n".join(p.get_text("text") for p in check_doc)
        normalized_pdf_text = re.sub(r"\s+", " ", extracted_pdf_text)
        assert "VakıfBank VİNOV" in normalized_pdf_text
        assert "İskonto Edilen Tutar: 1.000.000,00 TL" in normalized_pdf_text
        assert "Düzenlenme Tarihi: 07.12.2026" in normalized_pdf_text
        assert "Faiz Oranı: %42" in normalized_pdf_text
        sid = "g20-vinov-1"
        up_pdf = client.post(
            "/api/chats/attachments",
            params={"session_id": sid, "file_name": "dekont (43).pdf"},
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )
        assert up_pdf.status_code == 200
        pdf_aid = up_pdf.json()["attachment_id"]

        vm.query_vm.assistant_service.web_search = _MockStatutoryWebSearch([
            {
                "title": "BSMV ve Finansman Gideri Mevzuatı",
                "url": "https://www.gib.gov.tr/6802-bsmv-vinov",
                "snippet": "Banka iskonto ve erken ödeme işlemlerinde tahsil edilen faiz ve %5 BSMV stopaj değildir; ticari kazançta gider yazılabilir.",
                "excerpt": "6802 sayılı Kanun kapsamında %5 BSMV bankalarca tahsil edilir; stopaj iadesine konu değildir, faiz ve BSMV finansman gideridir.",
                "accessed_at": "2026-12-25T07:05:00Z",
            }
        ])

        class _CompliantVinovProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                user_q = self._extract_section(prompt, "KULLANICI İSTEĞİ:").split("\n\n", 1)[0].strip().lower()
                if "stopaj" in user_q:
                    assert "[SİSTEM ÖNCÜL DENETİMİ" in prompt
                    assert "dekont (43).pdf" in prompt
                    if "[ARAÇ SONUCU (web_search)]" in prompt:
                        return (
                            "Ekli dekontta stopaj (tevkifat) kesintisi bulunmamaktadır. "
                            "Kesilen 203.350,00 TL tutarı 193.666,67 TL faiz ve 9.683,33 TL (%5 BSMV) toplamıdır; "
                            "bu nedenle stopaj iadesi söz konusu değildir. Faiz ve BSMV tutarları şartları sağlandığında "
                            "ticari kazancın tespitinde finansman gideri olarak dikkate alınabilir."
                        )
                    return json.dumps(
                        {"tool": "web_search", "args": {"query": "vinov erken ödeme BSMV faiz finansman gideri"}},
                        ensure_ascii=False,
                    )
                if "[ARAÇ SONUCU (web_search)]" in prompt:
                    return (
                        "VakıfBank VİNOV dekontunda 1.000.000,00 TL iskonto edilen/erken ödenen anapara payıdır. "
                        "203.350,00 TL vergi dahil kesinti ise 193.666,67 TL faiz ve 9.683,33 TL (%5 BSMV) toplamıdır "
                        "(1.000.000,00 - 203.350,00 = 796.650,00 TL ve 1.000.000 × 0,42 × 166 / 360 × 1,05 = 203.350,00 TL). "
                        "Belgede stopaj yer almamaktadır."
                    )
                if "[ARAÇ SONUCU (calculate_financial_tax)]" in prompt:
                    return json.dumps(
                        {"tool": "web_search", "args": {"query": "6802 sayılı BSMV banka iskonto faiz"}},
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "tool": "calculate_financial_tax",
                        "args": {
                            "mode": "discount_receipt",
                            "principal": 1000000,
                            "deduction_total": 203350,
                            "net_paid": 796650,
                            "annual_rate": 42,
                            "issue_date": "07.12.2026",
                            "maturity_date": "21.05.2027",
                        },
                    },
                    ensure_ascii=False,
                )

        prov = _CompliantVinovProvider()
        vm.engine.provider = prov

        # 1. Tur: VİNOV dekont analizi
        r1 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "Bu dekonttaki tutarları ve kesintileri analiz et",
                "attachment_ids": [pdf_aid],
                "allow_archive_search": False,
                "allow_web_search": True,
            },
        )
        assert r1.status_code == 200
        d1 = next(e["payload"] for e in _parse_ndjson(r1.text) if e["type"] == "done")
        assert d1["status"] == "completed"
        assert d1["coverage"]["verified"] is True
        assert d1["coverage"]["response_tier"] == "verified"
        assert any(c.get("source_type") == "attached" and c.get("attachment_id") == pdf_aid for c in d1["citations"])
        assert any(c.get("source_type") == "web" for c in d1["citations"])

        # Önceki hatalı asistan yanıtı simüle edilse bile ("stopaj"), takip turunda ekli dekont yeniden bağlama alınmalı ve öncül düzeltilmeli
        cat.append_chat_message(
            session_id=sid,
            role="assistant",
            content="203.350,00 TL stopaj kesintisi yapılmıştır.",
            mode="assistant",
            status="completed",
        )
        r2 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "stopajı iade alabilir miyiz",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": True,
            },
        )
        assert r2.status_code == 200
        d2 = next(e["payload"] for e in _parse_ndjson(r2.text) if e["type"] == "done")
        assert d2["status"] == "completed"
        assert d2["coverage"]["verified"] is True
        assert d2["coverage"]["response_tier"] == "verified"
        assert "1a dilekçe" not in d2["answer_text"].lower()
        assert "bsmv" in d2["answer_text"].lower()
        assert any(c.get("source_type") == "attached" and c.get("attachment_id") == pdf_aid for c in d2["citations"])
        assert any(c.get("source_type") == "web" for c in d2["citations"])

        # İnatla stopaj iadesi üreten bozuk takip yanıtı da reddedilmeli
        class _BadFollowupProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                return "Stopaj iadesi için 1A dilekçesi ve 50.000 TL YMM raporu ile vergi dairesine başvurabilirsiniz."

        vm.engine.provider = _BadFollowupProvider()
        r3_bad = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid,
                "question": "stopajı iade alabilir miyiz",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r3_bad.status_code == 200
        d3_bad = next(e["payload"] for e in _parse_ndjson(r3_bad.text) if e["type"] == "done")
        assert d3_bad["coverage"]["verified"] is False
        assert d3_bad["coverage"]["semantic_verified"] is False
        assert d3_bad["coverage"]["validation_rejected"] is True
        assert d3_bad["coverage"]["response_tier"] != "verified"
    finally:
        vm.close()
