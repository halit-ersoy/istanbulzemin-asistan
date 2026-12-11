from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from services import live_archive_search
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_multi_person_profile_010 import _build_temp_app, _seed_text_doc


QUESTION = "Beykoz 1541 parsel zemin taşıma gücü kaç kPa?"
ANSWER = "Beykoz 1541 parsel zemin taşıma gücü 315 kPa."


def _answer(client):
    response = client.post("/api/assistant/stream", json={
        "question": QUESTION,
        "allow_archive_search": True,
        "allow_web_search": False,
        "prefer_cloud": False,
    })
    assert response.status_code == 200
    return next(event["payload"] for line in response.text.splitlines()
                if (event := json.loads(line)) and event["type"] == "done")


def _provider(final_answer: str, recovery_answer: str = ANSWER):
    def reply(prompt, call):
        if "Yeterli kanıt yoksa" in prompt:
            assert "315 kPa" in prompt
            assert "IRRELEVANT_PAYLOAD" not in prompt
            return json.dumps({"answer": recovery_answer, "sources": [1]}, ensure_ascii=False)
        if call == 1:
            return json.dumps({"tool": "search_archive", "args": {"query": QUESTION}}, ensure_ascii=False)
        return final_answer

    return _ScriptedAssistantProvider(reply)


def _queue_pdf(catalog, root: Path):
    folder = root / "Beykoz 1541"
    folder.mkdir()
    path = folder / "Zemin Raporu.pdf"
    doc = PdfWriter()
    for i in range(1, 55):
        page = doc.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })}),
        })
        text = f"IRRELEVANT_PAYLOAD {i}" if i < 54 else "Beykoz 1541 parsel zemin tasima gucu 315 kPa."
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 715 Td ({text}) Tj ET".encode("ascii"))
        page.replace_contents(stream)
    doc.write(path)
    catalog.enqueue_ingestion_item(source_id="default", file_path=str(path), status="pending")
    return path


def test_pending_pdf_is_read_at_its_relevant_page_after_indexed_search(tmp_path):
    client, vm, catalog = _build_temp_app(tmp_path)
    try:
        path = _queue_pdf(catalog, tmp_path / "archive")
        vm.engine.provider = _provider("Arşivde sorulan değer doğrulanamadı.")
        answer = _answer(client)
        assert answer["answer_text"] == ANSWER
        assert answer["coverage"]["live_archive_search"]["status"] == "used"
        assert answer["status"] == "completed"
        assert answer["coverage"]["verified"]
        source, = answer["citations"]
        assert source["page_number"] == 54
        assert source["url"].endswith("#page=54")
        assert client.get(source["url"]).content.startswith(b"%PDF")
        assert catalog.get_all_documents() == []
        path.write_bytes(b"changed")
        assert client.get(source["url"]).status_code == 409
    finally:
        vm.close()


def test_verified_indexed_answer_does_not_open_fallback_files(tmp_path, monkeypatch):
    client, vm, catalog = _build_temp_app(tmp_path)
    try:
        _queue_pdf(catalog, tmp_path / "archive")
        doc_id, _ = _seed_text_doc(
            catalog, tmp_path / "archive", file_name="BEYKOZ_1541_RAPOR.pdf",
            pages=[(3, ANSWER)], sha_tag="indexed-verified",
        )

        def unexpected(*args, **kwargs):
            raise AssertionError("Verified answers must not call live archive discovery")

        monkeypatch.setattr(catalog, "iter_unindexed_file_candidates", unexpected)
        vm.engine.provider = _provider(ANSWER)
        answer = _answer(client)
        assert answer["answer_text"] == ANSWER
        assert answer["status"] == "completed"
        assert "live_archive_search" not in answer["coverage"]
        assert {source["doc_id"] for source in answer["citations"]} == {doc_id}
        assert len(vm.engine.provider.prompts) == 2
    finally:
        vm.close()


def test_unindexed_excel_keeps_the_matched_cell_and_rejects_unsourced_values(tmp_path):
    client, vm, catalog = _build_temp_app(tmp_path)
    try:
        path = tmp_path / "archive" / "Beykoz 1541 Zemin.xlsx"
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("Sonuçlar")
        sheet.append(["Proje", "Zemin taşıma gücü"])
        for row in range(1500):
            sheet.append([f"IRRELEVANT_PAYLOAD {row}", ""])
        sheet.append(["Beykoz 1541 parsel", "315 kPa"])
        workbook.save(path)
        catalog.enqueue_ingestion_item(source_id="default", file_path=str(path), status="pending")

        vm.engine.provider = _provider("Arşivde sorulan değer doğrulanamadı.", "Zemin taşıma gücü 987 kPa.")
        rejected = _answer(client)
        assert rejected["status"] == "partial"
        assert "987" not in rejected["answer_text"]
        assert rejected["coverage"]["live_archive_search"]["status"] == "unverified"
        assert rejected["citations"] == []

        vm.engine.provider = _provider("Arşivde sorulan değer doğrulanamadı.")
        answer = _answer(client)
        source, = answer["citations"]
        assert source["sheet_name"] == "Sonuçlar"
        assert source["cell_address"] == "B1502"
        preview = client.get(source["url"])
        assert preview.status_code == 200
        assert "315 kPa" in preview.text
        assert "B1502" in preview.text
    finally:
        vm.close()


def test_blocking_file_read_does_not_hold_the_request(tmp_path, monkeypatch):
    client, vm, catalog = _build_temp_app(tmp_path)
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    try:
        _queue_pdf(catalog, tmp_path / "archive")

        def blocked(*args):
            started.set()
            release.wait(3)
            finished.set()
            return []

        monkeypatch.setattr(live_archive_search, "_pdf_windows", blocked)
        question = QUESTION
        candidates = live_archive_search.search_candidates(catalog, question, time.monotonic() + 1, lambda: False)
        t0 = time.monotonic()
        findings = live_archive_search.read_locations(
            candidates, question, vm.engine.security_policy, False, t0 + 0.25, lambda: False,
        )
        assert started.is_set()
        assert findings == []
        assert time.monotonic() - t0 < 1
    finally:
        release.set()
        finished.wait(1)
        vm.close()
