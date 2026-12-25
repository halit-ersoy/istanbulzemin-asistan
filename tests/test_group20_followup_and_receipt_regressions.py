"""Grup 20 bağımsız regresyon testleri: takip öncül denetimi, denklem/varlık ayrımı ve mali doğrulama."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path

import openpyxl
import pymupdf

from services.answer_validation import detect_entity_amount_mismatches, verify_answer_claims
from tests.test_multi_person_profile_010 import _build_temp_app
from tests.test_workbook_chat_edit import (
    _WorkbookAwareScriptedProvider,
    _make_auth_headers,
    _parse_ndjson,
)


def _build_kitap1_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sayfa1"
    ws.append(["BORDRO İCMAL TABLOSU"])
    for idx in range(2, 16):
        ws.append([f"Üst Bilgi {idx}"])
    ws.append([
        "DÖNEM", "KİŞİ", "B", "C", "D", "SGK MATRAHI", "G", "H", "I", "J",
        "GELİR VERGİSİ MATRAHI", "KÜMÜLATİF VERGİ MATRAHI", "GELİR VERGİSİ", "DAMGA VERGİSİ",
    ])
    ws.append(["2026/01", "Ocak Bordro", "", "", "", 247725.00, "", "", "", "", 297873.54, 297873.54, 45863.38, 2010.16])
    ws.append(["2026/02", "Şubat Bordro", "", "", "", 247725.00, "", "", "", "", 329991.43, 627864.97, 77737.50, 2254.00])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _build_vinov_pdf_bytes() -> bytes:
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


class _StubWebSearch:
    def __init__(self, items: list[dict[str, str]]) -> None:
        self._items = items

    def search_and_extract_with_status(self, queries, *, max_results_per_query: int = 6, fetch_top_pages: int = 4):
        return {"items": list(self._items), "status": "ok", "error": ""}


def test_group20_arithmetic_and_statutory_citation_validation() -> None:
    attached_ev = [
        {
            "source_type": "attached",
            "file_name": "Kitap1.xlsx",
            "text": "2026/01 | GV Matrahı: 297.873,54 | Gelir Vergisi: 45.863,38 | Damga Vergisi: 2.010,16",
        }
    ]
    web_ev = [
        {
            "source_type": "web",
            "file_name": "GİB 2026 Tarife",
            "url": "https://www.gib.gov.tr/2026-tarife",
            "text": "2026 yılı gelir vergisi tarifesi: 190.000 TL'ye kadar %15 (28.500 TL), fazlası %20; asgari ücret GV istisnası 4.211,33 TL.",
        }
    ]
    calcs = [
        {"operation": "BRACKET_TAX", "expression": "190.000 × %15", "operands": ["190.000", "%15"], "result": "28500.00", "verified": True},
        {"operation": "BRACKET_TAX", "expression": "107.873,54 × %20", "operands": ["107.873,54", "%20"], "result": "21574.71", "verified": True},
        {"operation": "SUM", "expression": "28.500,00 + 21.574,71", "operands": ["28.500,00", "21.574,71"], "result": "50074.71", "verified": True},
        {"operation": "SUBTRACT", "expression": "50.074,71 - 4.211,33", "operands": ["50.074,71", "4.211,33"], "result": "45863.38", "verified": True},
    ]

    bad_arith = "2026 gelir vergisi hesabında 28.500 + 21.574,71 ≈ 45.863,38 TL bulunmuştur."
    rep_arith = verify_answer_claims(bad_arith, attached_ev + web_ev, calculations=calcs, knowledge_type="mixed")
    assert rep_arith.numeric_verified is False
    assert rep_arith.verified is False

    stat_claim_no_web = (
        "2026 yılı gelir vergisi tarifesine göre brüt 50.074,71 TL hesaplanmış olup "
        "2026 asgari ücret gelir vergisi istisnası 4.211,33 TL düşülerek 45.863,38 TL bulunmuştur."
    )
    rep_nostat = verify_answer_claims(stat_claim_no_web, attached_ev, calculations=calcs, knowledge_type="mixed")
    assert rep_nostat.semantic_verified is False
    assert rep_nostat.verified is False

    good_ans = (
        "190.000 × %15 = 28.500,00 TL; 107.873,54 × %20 = 21.574,71 TL; "
        "28.500,00 + 21.574,71 = 50.074,71 TL; 50.074,71 - 4.211,33 = 45.863,38 TL."
    )
    rep_ok = verify_answer_claims(good_ans, attached_ev + web_ev, calculations=calcs, knowledge_type="mixed")
    assert rep_ok.numeric_verified is True
    assert rep_ok.semantic_verified is True
    assert rep_ok.verified is True


def test_group20_inline_equation_not_flagged_as_entity_mismatch_while_preserving_cross_mismatch() -> None:
    receipt_ev = [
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
                "FAIZ ORANI(%) 42"
            ),
        },
        {
            "source_type": "web",
            "file_name": "BSMV Mevzuatı",
            "url": "https://www.gib.gov.tr/bsmv",
            "text": "6802 sayılı Kanun kapsamında banka işlemlerinde %5 BSMV uygulanır.",
        },
    ]

    bad_stopaj = (
        "Dekontta 1.000.000,00 TL erken ödeme maliyeti/faizi, "
        "203.350,00 TL ise stopaj (vergi kesintisi) olarak kesilmiştir."
    )
    rep_bad = verify_answer_claims(bad_stopaj, receipt_ev, knowledge_type="mixed")
    assert rep_bad.semantic_verified is False
    assert rep_bad.verified is False

    good_receipt = (
        "Ekli dekontta stopaj (tevkifat) kesintisi bulunmamaktadır. "
        "1.000.000,00 TL iskonto edilen anapara payıdır. "
        "203.350,00 TL tutarındaki vergi dahil kesinti ise 193.666,67 TL faiz ve 9.683,33 TL (%5 BSMV) toplamıdır "
        "(1.000.000,00 - 203.350,00 = 796.650,00 TL)."
    )
    calcs = [
        {"operation": "INTEREST", "result": "193666.67", "verified": True},
        {"operation": "BSMV", "result": "9683.33", "verified": True},
    ]
    assert detect_entity_amount_mismatches(good_receipt, receipt_ev, calculations=calcs) == []
    rep_good = verify_answer_claims(good_receipt, receipt_ev, calculations=calcs, knowledge_type="mixed")
    assert rep_good.numeric_verified is True
    assert rep_good.semantic_verified is True
    assert rep_good.verified is True

    # Farklı belge / kişi arası tutar karışımı denklem içinde geçse bile yakalanmaya devam etmeli
    cross_doc_ev = [
        {"doc_id": 1, "file_name": "alfa_insaat.pdf", "text": "Alfa İnşaat sözleşme bedeli: 50.000 TL"},
        {"doc_id": 2, "file_name": "beta_insaat.pdf", "text": "Beta İnşaat sözleşme bedeli: 120.000 TL"},
    ]
    cross_errs = detect_entity_amount_mismatches(
        "Alfa İnşaat toplamı 120.000 + 10.000 = 130.000 TL olarak hesaplanmıştır.",
        cross_doc_ev,
    )
    assert cross_errs

    same_doc_people_ev = [
        {"doc_id": 3, "file_name": "bordro.txt", "text": "Ahmet Yılmaz: 50.000 TL\nMehmet Demir: 120.000 TL"},
    ]
    people_errs = detect_entity_amount_mismatches(
        "Ahmet Yılmaz ödemesi 120.000 + 10.000 = 130.000 TL olarak yapılmıştır.",
        same_doc_people_ev,
    )
    assert people_errs


def test_group20_followup_vinov_premise_correction_and_kitap1_e2e(tmp_path: Path) -> None:
    client, vm, cat = _build_temp_app(tmp_path, db_name="group20_reg.db")
    try:
        _make_auth_headers(vm, client)
        pdf_bytes = _build_vinov_pdf_bytes()
        sid_v = "g20-reg-vinov"
        up_pdf = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_v, "file_name": "dekont (43).pdf"},
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )
        assert up_pdf.status_code == 200
        pdf_aid = up_pdf.json()["attachment_id"]

        vm.query_vm.assistant_service.web_search = _StubWebSearch([
            {
                "title": "6802 BSMV ve Finansman Gideri",
                "url": "https://www.gib.gov.tr/6802-bsmv-vinov",
                "snippet": "Banka iskonto işlemlerinde tahsil edilen faiz ve %5 BSMV stopaj değildir; finansman gideridir.",
                "excerpt": "6802 sayılı Kanun kapsamında %5 BSMV uygulanır; stopaj iadesi söz konusu değildir.",
                "accessed_at": "2026-12-25T08:00:00Z",
            }
        ])

        class _VinovFollowupProvider(_WorkbookAwareScriptedProvider):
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
                            "bu nedenle stopaj iadesi söz konusu değildir. Faiz ve BSMV finansman gideridir."
                        )
                    return json.dumps(
                        {"tool": "web_search", "args": {"query": "vinov erken ödeme BSMV faiz gideri"}},
                        ensure_ascii=False,
                    )
                if "[ARAÇ SONUCU (web_search)]" in prompt:
                    return (
                        "VakıfBank VİNOV dekontunda 1.000.000,00 TL iskonto edilen anapara payıdır. "
                        "203.350,00 TL vergi dahil kesinti ise 193.666,67 TL faiz ve 9.683,33 TL (%5 BSMV) toplamıdır "
                        "(1.000.000,00 - 203.350,00 = 796.650,00 TL)."
                    )
                if "[ARAÇ SONUCU (calculate_financial_tax)]" in prompt:
                    return json.dumps(
                        {"tool": "web_search", "args": {"query": "6802 sayılı BSMV banka iskonto"}},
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

        vm.engine.provider = _VinovFollowupProvider()
        r1 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_v,
                "question": "Bu dekonttaki kesintiyi analiz et",
                "attachment_ids": [pdf_aid],
                "allow_archive_search": False,
                "allow_web_search": True,
            },
        )
        assert r1.status_code == 200
        d1 = next(e["payload"] for e in _parse_ndjson(r1.text) if e["type"] == "done")
        assert d1["coverage"]["verified"] is True

        cat.append_chat_message(
            session_id=sid_v,
            role="assistant",
            content="203.350,00 TL stopaj kesintisi yapılmıştır.",
            mode="assistant",
            status="completed",
        )
        r2 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_v,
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
        assert "bsmv" in d2["answer_text"].lower()
        assert "1a dilekçe" not in d2["answer_text"].lower()
        assert any(c.get("source_type") == "attached" and c.get("attachment_id") == pdf_aid for c in d2["citations"])
        assert any(c.get("source_type") == "web" for c in d2["citations"])

        class _StubbornStopajProvider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                return "Stopaj iadesi için 1A dilekçesi ve 50.000 TL YMM raporu gerekir."

        vm.engine.provider = _StubbornStopajProvider()
        r3 = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_v,
                "question": "stopajı iade alabilir miyiz",
                "attachment_ids": [],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert r3.status_code == 200
        d3 = next(e["payload"] for e in _parse_ndjson(r3.text) if e["type"] == "done")
        assert d3["coverage"]["verified"] is False
        assert d3["coverage"]["semantic_verified"] is False
        assert d3["coverage"]["validation_rejected"] is True

        # Kitap1.xlsx hatalı aritmetik taslağı sessizce korunmamalı
        sid_k = "g20-reg-kitap1"
        up_k = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_k, "file_name": "Kitap1.xlsx"},
            content=_build_kitap1_bytes(),
            headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert up_k.status_code == 200
        aid_k = up_k.json()["attachment_id"]

        class _BrokenKitap1Provider(_WorkbookAwareScriptedProvider):
            def _next_reply(self, prompt: str) -> str:
                self.prompts.append(prompt)
                return "2026/01 gelir vergisi: 28.500 + 21.574,71 ≈ 45.863,38 TL olarak hesaplanmıştır."

        vm.engine.provider = _BrokenKitap1Provider()
        rk = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_k,
                "question": "2026/01 satırındaki gelir vergisi nasıl hesaplandı?",
                "attachment_ids": [aid_k],
                "allow_archive_search": False,
                "allow_web_search": False,
            },
        )
        assert rk.status_code == 200
        dk = next(e["payload"] for e in _parse_ndjson(rk.text) if e["type"] == "done")
        assert dk["coverage"]["verified"] is False
        assert dk["coverage"]["numeric_verified"] is False
        assert dk["coverage"]["validation_rejected"] is True
        assert "≈ 45.863,38" not in dk["answer_text"]
        att_cits = [c for c in dk["citations"] if c.get("source_type") == "attached"]
        assert att_cits and att_cits[0].get("sheet_name") == "Sayfa1" and att_cits[0].get("cell_address") == "M17"
    finally:
        vm.close()
