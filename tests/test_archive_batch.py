import json
import threading
from types import SimpleNamespace

from services.archive_batch import prior_archive_evidence, submit_search_batch
from services.archive_review_service import LookupBudget
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_multi_person_profile_010 import _build_temp_app, _seed_excel_doc, _seed_text_doc


def test_parallel_archive_turn(tmp_path, monkeypatch):
    _, vm, catalog = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service
    names = ["Kuzey", "Güney", "Batı", "Doğu", "Merkez", "Liman", "Sahil"]
    for name in names:
        _seed_text_doc(catalog, tmp_path / "archive", file_name=f"{name}.pdf",
                       pages=[(1, f"{name} proje kaydı")], sha_tag=name)
    _seed_excel_doc(catalog, tmp_path / "archive", file_name="saha.xlsx", sheet_name="Liste",
                    rows=[[("Proje", name)] for name in names], sha_tag="projeler")
    assert catalog.search_cells_rows_readonly("Kuzey")["rows"]
    barrier = threading.Barrier(3, timeout=5)
    fetch = service._fetch_local_search
    threads = set()

    def probe(tool, args, *rest, **kwargs):
        if args["query"] in names[:3] and not barrier.broken:
            threads.add(threading.get_ident())
            barrier.wait()
        return fetch(tool, args, *rest, **kwargs)

    monkeypatch.setattr(service, "_fetch_local_search", probe)
    tools = ["search_archive_tables", "find_archive_documents"] + ["search_archive"] * 5
    calls = [{"tool": t, "args": {"query": n}} for t, n in zip(tools, names)]
    vm.engine.provider = _ScriptedAssistantProvider(
        lambda prompt, step: json.dumps(calls) if step == 1 else "Kuzey ve Batı proje kayıtları bulundu."
    )
    events = list(service.stream_run("Proje kayıtlarını bul", allow_web_search=False, prefer_cloud=False))
    results = [e for e in events if e["type"] == "tool_result"]
    assert len(threads) == 3
    assert [r["tool"] for r in results] == tools
    assert all(r["status"] == "ok" and n in r["summary"] for r, n in zip(results, names))
    assert len(vm.engine.provider.prompts) == 2
    done = next(e["payload"] for e in events if e["type"] == "done")
    activity = done["coverage"]["activity_log"]
    assert sum("paralel başlatıldı" in a["text"] for a in activity) == 2
    vm.close()


def test_batch_respects_boundaries():
    for second, cap in [("read_archive_document", 48), ("search_archive", 1), ("search_archive", 48)]:
        budget = LookupBudget(max_calls=cap)
        assert budget.claim()
        calls = [("search_archive", {"query": "saha"}), (second, {"query": "saha"})]
        if cap == 1:
            calls[1][1]["query"] = "rapor"
        seen = {'search_archive:{"query": "saha"}'}
        assert not submit_search_batch(calls, 0, seen, budget, None, None, "", None, None)
        assert budget.calls == 1


def test_same_session_followup_preserves_sources(tmp_path):
    _, vm, cat = _build_temp_app(tmp_path)
    sid = "archive-repeat"
    cat.create_chat_session(session_id=sid)
    text = "Kuzey şantiyesinde zemin sınıfı ZC olarak belirlenmiştir."
    did, vid = _seed_text_doc(cat, tmp_path / "archive", file_name="kuzey.pdf",
                              pages=[(1, text)], sha_tag="kuzey")
    src = {"source_type": "archive", "doc_id": did, "version_id": vid,
           "file_name": "kuzey.pdf", "excerpt": text, "chunk_index": 0,
           "sha256": cat.get_searchable_document_version(did)["sha256"]}
    cat.append_chat_message(sid, "user", "Kuzey ve Güney zemin sınıflarını bul")
    cat.append_chat_message(sid, "assistant", "Kuzey ZC. Desteksiz iddia.", status="partial", citations=[src])
    cat.append_chat_message(sid, "user", "tekrar bak")
    cat.append_chat_message(sid, "assistant", "Güney bulunamadı.", status="partial")
    question = "tekrar bak. arama butceni genislet"
    cat.append_chat_message(sid, "user", question)
    assert not prior_archive_evidence(cat, sid, "Bu kez başka proje ara", None)[0]
    assert not prior_archive_evidence(cat, sid, "tekrar bak Bursa", None)[0]
    assert not prior_archive_evidence(cat, sid, question, SimpleNamespace(excluded_doc_ids=[did]))[0]
    assert not prior_archive_evidence(cat, "other-session", question, None)[0]
    data, reminder = prior_archive_evidence(cat, sid, question, None)
    assert len(data) == 1 and text in reminder and "Desteksiz" not in reminder
    vm.engine.provider = _ScriptedAssistantProvider(
        lambda prompt, step: json.dumps({"tool": "search_archive", "args": {"query": "Xyzzzy"}})
        if step == 1 else text
    )
    events = list(vm.query_vm.assistant_service.stream_run(
        question, session_id=sid, prefer_cloud=False, allow_web_search=False,
    ))
    assert all(text in p for p in vm.engine.provider.prompts)
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert any(c["doc_id"] == did for c in done["citations"])
    cat._conn.execute("UPDATE document_versions SET sha256='changed' WHERE id=?", (vid,))
    assert not prior_archive_evidence(cat, sid, question, None)[0]
    cat._conn.execute("UPDATE document_versions SET sha256=? WHERE id=?", (src["sha256"], vid))
    cat._conn.execute("UPDATE documents SET is_deleted=1 WHERE id=?", (did,))
    assert not prior_archive_evidence(cat, sid, question, None)[0]
    vm.close()


def test_parallel_failure_keeps_successful_sibling(tmp_path, monkeypatch):
    _, vm, cat = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service
    text = "Kuzey projesi saha kontrol raporu."
    did, _ = _seed_text_doc(cat, tmp_path / "archive", file_name="Kuzey.pdf",
                            pages=[(1, text)], sha_tag="kuzey")
    fetch = service._fetch_local_search

    def fail_one(tool, args, *rest, **kwargs):
        if args["query"] == "Liman":
            raise RuntimeError("simulated failure")
        return fetch(tool, args, *rest, **kwargs)

    monkeypatch.setattr(service, "_fetch_local_search", fail_one)
    calls = [{"tool": "search_archive", "args": {"query": name}} for name in ("Liman", "Kuzey")]
    vm.engine.provider = _ScriptedAssistantProvider(
        lambda prompt, step: json.dumps(calls) if step == 1 else text
    )
    events = list(service.stream_run("Kuzey ve Liman projelerini bul", allow_web_search=False))
    done = next(e["payload"] for e in events if e["type"] == "done")
    assert done["coverage"]["search_incomplete"]
    assert any(c["doc_id"] == did for c in done["citations"])
    assert not any("bütçesi doldu" in w for w in done["warnings"])
    vm.close()
