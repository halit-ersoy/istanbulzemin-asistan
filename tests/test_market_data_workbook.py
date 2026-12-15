from decimal import Decimal
import json
from pathlib import Path
import shutil

from openpyxl import Workbook

from services.market_data_service import FRANKFURTER, METALS, TCMB, MarketDataService, MarketQuote, parse_market_question
from tests.test_multi_person_profile_010 import _build_temp_app
from tests.test_workbook_chat_edit import _make_auth_headers, _parse_ndjson


def test_market_providers_keep_currency_units_and_source_separate(monkeypatch):
    market = MarketDataService()
    calls = []

    def raw(url, _seconds, **params):
        calls.append((url, params))
        if url == TCMB:
            return b'<Tarih_Date Tarih="15.12.2026"><Currency CurrencyCode="JPY"><Unit>100</Unit><ForexBuying>29.29</ForexBuying><ForexSelling>30.10</ForexSelling></Currency></Tarih_Date>'
        if url == FRANKFURTER:
            return b'[{"date":"2026-12-15","base":"EUR","quote":"GBP","rate":0.84}]'
        return json.dumps({"status": "success", "currency": "TRY", "unit": "g", "timestamp": "2026-12-15T12:00:00Z", "metals": {"gold": 5000}}).encode()

    monkeypatch.setenv("ISTANBULZEMIN_METALS_DEV_API_KEY", "dummy")
    monkeypatch.setattr(market, "_raw", raw)
    jpy = market.currency("JPY")
    assert jpy.value == Decimal("0.2929") and jpy.sell == Decimal("0.301") and jpy.timestamp == "15.12.2026"
    assert market.quote(parse_market_question("EUR/GBP kaç?")).provider == "Frankfurter"
    gold = market.quote(parse_market_question("Gram altın bugün kaç TL?"))
    assert gold.provider == "Metals.Dev" and gold.unit == "gram" and gold.value == Decimal("5000")
    assert calls[-1] == (METALS, {"api_key": "dummy", "currency": "TRY", "unit": "g"})
    assert parse_market_question("bu dosyada bulunan tutarları güncel kur üzerinden dolara çevir") is None


def test_workbook_currency_choice_resumes_without_model_planning(tmp_path: Path, monkeypatch):
    client, vm, catalog = _build_temp_app(tmp_path)
    try:
        _make_auth_headers(vm, client)
        assistant = vm.query_vm.assistant_service
        monkeypatch.setattr(assistant.market_data, "currency", lambda *args: MarketQuote(
            "USD", "TRY", Decimal("50.125"), "15.12.2026", "TCMB", TCMB, "Gösterge", sell=Decimal("50.2"),
        ))
        called = []

        def convert(path, digest, scope, rate, work_dir):
            called.append((digest, scope, rate))
            output = work_dir / "verified.xlsx"
            shutil.copyfile(path, output)
            return {"valid": True, "work_copy_path": str(output), "converted_sheets": ["Rapor", "Ocak"], "converted_cells": 12}

        monkeypatch.setattr(assistant.workbook_editor, "convert_currency_verified", convert)
        source = tmp_path / "rapor.xlsx"
        book = Workbook()
        book.active.title = "Rapor"
        book.save(source)
        book.close()

        def upload(session):
            result = client.post("/api/chats/attachments", params={"session_id": session, "file_name": source.name},
                                 content=source.read_bytes(), headers={"Content-Type": "application/octet-stream"})
            assert result.status_code == 200, result.text
            return result.json()

        def send(session, question, ids=()):
            response = client.post("/api/assistant/stream", json={"session_id": session, "question": question,
                                                                 "attachment_ids": list(ids), "allow_web_search": False})
            assert response.status_code == 200, response.text
            return next(e["payload"] for e in _parse_ndjson(response.text) if e["type"] == "done")

        intent = "Bu dosyadaki tutarları güncel kur üzerinden dolara çevir."
        direct = send("market-direct", "Güncel dolar kuru nedir?")
        assert direct["status"] == "completed" and "TCMB" in direct["answer_text"], direct
        uploaded = upload("fx-new")
        question = send("fx-new", intent, [uploaded["attachment_id"]])
        assert question["status"] == "needs_clarification" and "Tüm sayfalar" in question["answer_text"], question
        assert question["coverage"]["text_clarification"] is True
        assert not called
        finished = send("fx-new", "Tüm sayfalar")
        assert finished["status"] == "completed" and finished["file_exports"], finished
        assert called == [(uploaded["sha256"], "all", 50.125)]
        assert client.get(finished["file_exports"][0]["download_url"]).status_code == 200

        legacy = upload("fx-old")
        catalog.append_chat_message("fx-old", "user", intent)
        catalog.append_chat_message("fx-old", "assistant", "Nasıl dönüştüreyim?", interactive_cards=[{
            "status": "answered", "display_answer": "Tüm sayfalardaki tutar ve birim fiyatları yerinde USD'ye dönüştür.",
        }])
        recovered = send("fx-old", "super. simdi yap")
        assert recovered["status"] == "completed" and recovered["file_exports"], recovered
        assert called[-1] == (legacy["sha256"], "all", 50.125)
    finally:
        vm.close()
