import json

from services.archive_review_service import (
    BATCH_BYTES, BATCH_SIZE, LOOKUP_HITS, PROMPT_BYTES, LookupBudget, byte_count, compact_history,
    review_scope, stream_review,
)
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_multi_person_profile_010 import _build_temp_app, _seed_excel_doc, _seed_text_doc


def test_lookup_budget_and_history_keep_other_tool_outputs():
    budget = LookupBudget()
    assert all(budget.claim() for _ in range(48))
    assert not budget.claim()
    assert budget.limited
    result = {"role": "ARAÇ SONUCU (search_archive)", "content": "İ" * 28000}
    clock = {"role": "ARAÇ SONUCU (get_current_time)", "content": "09:00"}
    bounded = compact_history([result, dict(result), clock])
    assert sum(byte_count(row["content"]) for row in bounded[:2]) <= PROMPT_BYTES
    assert bounded[2] == clock
    assert len(result["content"]) == 28000


def test_chat_lookup_deadline(monkeypatch):
    now = 1000
    monkeypatch.setattr("services.archive_review_service.time.monotonic", lambda: now)
    budget = LookupBudget()
    assert budget.claim()
    now += 299
    assert budget.claim()
    now += 1
    assert not budget.claim()
    assert budget.limited


def test_seven_table_and_seven_archive_searches_in_one_answer(tmp_path):
    _, vm, catalog = _build_temp_app(tmp_path)
    assert LOOKUP_HITS == 144
    names = [f"Deneme Personel{i}" for i in range(7)]
    for i, name in enumerate(names):
        _seed_text_doc(catalog, tmp_path / "archive", file_name=f"Liste{i}.pdf",
                       pages=[(1, f"{name} saha ekibinde görev alıyor.")], sha_tag=f"liste-{i}")

    def respond(prompt, call):
        if call > 14:
            return "Personel listesinde saha ekibi yer alıyor."
        tool = "search_archive_tables" if call <= 7 else "search_archive"
        return json.dumps({"tool": tool, "args": {"query": names[(call - 1) % 7]}})

    vm.engine.provider = _ScriptedAssistantProvider(respond)
    events = list(vm.query_vm.assistant_service.stream_run(
        "Personel listesindeki görevleri bul " + ", ".join(names), allow_web_search=False,
    ))
    results = [e for e in events if e["type"] == "tool_result"]
    assert [e["tool"] for e in results] == ["search_archive_tables"] * 7 + ["search_archive"] * 7
    assert all(e["status"] != "rejected" for e in results)


def test_archive_review_batches_and_rejects_fabricated_quotes(tmp_path):
    _, _, catalog = _build_temp_app(tmp_path)
    for index in range(31):
        _seed_text_doc(
            catalog, tmp_path / "archive", file_name=f"Sözleşme {index}.pdf",
            pages=[(4, f"Benzersiz teminat şartı {index}.")], sha_tag=str(index),
        )
    assert review_scope("Her sözleşmeyi teminat bakımından karşılaştır") == "sozlesme"
    assert review_scope("Kuzey sözleşmesini incele") is None
    groups = []

    def extract(prompt, deadline):
        batch = json.loads(prompt.split("Kesitler: ", 1)[1])
        groups.append(len(batch))
        assert len(batch) <= BATCH_SIZE
        assert byte_count(prompt) < BATCH_BYTES + 1000
        if len(groups) == 1:
            return json.dumps([{"fragment": 1, "quote": batch[0]["text"]}])
        return '[{"fragment":1,"quote":"Arşivde bulunmayan uydurma alıntı"}]'

    events = list(stream_review(catalog, "Tüm sözleşmeleri karşılaştır", "sozlesme", extract, lambda: False))
    assert groups == [25, 6]
    result = events[-1]
    assert result["coverage"]["candidates"] == 31
    assert result["coverage"]["reviewed"] == 25
    assert not result["coverage"]["complete"]
    assert result["quotes"][0]["page_number"] == 4
    assert result["quotes"][0]["version_id"]
    assert len(result["quotes"]) == 1


def test_review_keeps_quotes_from_all_170_candidates_under_the_evidence_budget():
    class Catalog:
        def list_accessible_documents_page(self, *, after_doc_id, limit):
            return [
                {"doc_id": index, "file_name": f"Belge {index}.pdf", "file_path": f"archive/{index}"}
                for index in range(after_doc_id + 1, min(171, after_doc_id + 1 + limit))
            ]

        def get_searchable_document_version_map(self, doc_ids):
            return {doc_id: doc_id for doc_id in doc_ids}

        def get_document_chunks_page(self, doc_id, version, *, after_chunk_index, limit):
            return [] if after_chunk_index >= 0 else [{
                "chunk_index": 0, "page_number": 1, "text": f"Teminat şartı {doc_id}.",
            }]

    groups = []

    def extract(prompt, deadline):
        fragments = json.loads(prompt.split("Kesitler: ", 1)[1])
        groups.append(len(fragments))
        return json.dumps([
            {"fragment": fragment["fragment"], "quote": fragment["text"]} for fragment in fragments
        ])

    events = list(stream_review(Catalog(), "Tüm belgeleri incele", "belge", extract, lambda: False))
    assert groups == [25] * 6 + [20]
    assert events[-1]["coverage"]["complete"]
    assert events[-1]["coverage"]["reviewed"] == 170
    assert len(events[-1]["quotes"]) == 170


def test_assistant_enforces_explicit_review_and_publishes_coverage(tmp_path):
    _, vm, catalog = _build_temp_app(tmp_path)
    quote = "Teminat mektubu teslim süresi on gündür."
    doc_id, version_id = _seed_text_doc(
        catalog, tmp_path / "archive", file_name="Kuzey Sözleşme.pdf", pages=[(3, quote)], sha_tag="kuzey",
    )

    def respond(prompt, call):
        if "Kesitler: " in prompt:
            return json.dumps([{"fragment": 1, "quote": quote}], ensure_ascii=False)
        if call == 1:
            return "Erken yanıt."
        assert quote in prompt
        return quote

    provider = _ScriptedAssistantProvider(respond)
    vm.engine.provider = provider
    events = list(vm.query_vm.assistant_service.stream_run(
        "Tüm sözleşmeleri teminat teslim süresi açısından incele", allow_web_search=False,
    ))
    assert any(event.get("stage") == "tool:review_archive_scope" for event in events)
    done = next(event["payload"] for event in events if event["type"] == "done")
    assert done["coverage"]["archive_review"]["complete"]
    review_phases = [e.get("phase") for e in events if e.get("stage") == "tool:review_archive_scope"]
    assert review_phases.index("archive_search") < review_phases.index("document_read")
    assert done["coverage"]["phase_timings_ms"]["archive_search"] > 0
    assert done["coverage"]["phase_timings_ms"]["document_read"] > 0
    assert "1 aday belgenin 1 tanesi incelendi" in done["answer_text"]
    assert "Erken yanıt" not in done["answer_text"]
    assert any(
        item["doc_id"] == doc_id and item["version_id"] == version_id and item["page_number"] == 3
        for item in done["citations"]
    )


def test_assistant_calculates_table_metric_from_cells(tmp_path):
    _, vm, catalog = _build_temp_app(tmp_path)
    doc_id, _ = _seed_excel_doc(
        catalog, tmp_path / "archive", file_name="Teminat.xlsx", sheet_name="Sayfa1",
        rows=[[("Tutar", "100")], [("Tutar", "250")]], sha_tag="teminat",
    )

    def respond(prompt, call):
        if call == 1:
            return json.dumps({"tool": "calculate_archive_table", "args": {
                "doc_id": doc_id, "sheet_name": "Sayfa1", "column": "Tutar", "operation": "SUM",
            }})
        return "Tutar sütununun toplamı 350."

    vm.engine.provider = _ScriptedAssistantProvider(respond)
    events = list(vm.query_vm.assistant_service.stream_run(
        "Teminat.xlsx dosyasındaki Tutar sütununun toplamını hesapla", allow_web_search=False,
        prefer_cloud=False,
    ))
    payload = next(event["payload"] for event in events if event["type"] == "done")
    assert payload["calculations"][0]["result_value"] == 350
    assert payload["calculations"][0]["row_count"] == 2


def test_assistant_limits_large_ranked_searches_without_losing_the_answer(tmp_path, monkeypatch):
    monkeypatch.setattr("services.general_assistant_service.LOOKUP_HITS", 36)
    _, vm, catalog = _build_temp_app(tmp_path)
    repeated = "Saha kontrol kaydında zemin sınıfı ZC olarak belirtilmiştir."
    for index in range(45):
        _seed_text_doc(
            catalog, tmp_path / "archive", file_name=f"Saha kontrol kaydı {index}.pdf",
            pages=[(2, f"{repeated} Belge seri kodu MK-{index}.")], sha_tag=f"saha-{index}",
        )

    def respond(prompt, call):
        if call <= 3:
            return json.dumps({"tool": "search_archive", "args": {
                "query": "saha kontrol kaydı zemin sınıfı", "top_k": 170,
                "offset": (0, 24, 36)[call - 1],
            }})
        return repeated

    provider = _ScriptedAssistantProvider(respond)
    vm.engine.provider = provider
    events = list(vm.query_vm.assistant_service.stream_run(
        "Saha kontrol kaydındaki zemin sınıfı nedir?", allow_web_search=False,
    ))
    done = next(event["payload"] for event in events if event["type"] == "done")
    assert len(done["citations"]) == 36
    assert done["status"] == "partial"
    assert "ZC" in done["answer_text"]
    assert "archive_review" not in done["coverage"]
