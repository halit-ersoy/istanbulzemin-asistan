"""Görev telemetrisi, paralel faz süreleri, short_answer özeti, salt okunur inspect ve <run_python> not temizliği testleri."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import threading
import time
from typing import Any

from docx import Document
import openpyxl
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from services.general_assistant_service import GeneralAssistantService
from services.phase_timings import PhaseTimings
from services.response_contract import build_structured_chat_sections, finalize_contract_fields
from services.task_registry_service import TaskRegistryService
from services.tool_schema_validator import validate_tool_call
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_multi_person_profile_010 import _build_temp_app, _seed_text_doc
from tests.test_workbook_chat_edit import _make_auth_headers, _parse_ndjson


def _assert_progress_synced(payload: dict[str, Any]) -> None:
    cov = payload.get("coverage") or {}
    tp = payload.get("task_progress")
    assert isinstance(tp, dict) and tp, "payload.task_progress boş olmamalı"
    assert cov.get("task_progress") == tp
    sec = cov.get("response_sections") or {}
    tech = sec.get("technical_details") or {}
    assert tech.get("task_id") == payload.get("task_id")
    assert tech.get("task_progress") == tp


def test_task_registry_millisecond_timing_accumulate_and_elapsed_ms(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="task_reg_ms.db")
    try:
        reg = TaskRegistryService(catalog)
        tid = reg.create_task("assistant", "Hızlı görev testi")
        reg.start_step(tid, "search")
        time.sleep(0.015)
        reg.complete_step(tid, "search", duration_ms=12.5, accumulate_duration=True)
        reg.start_step(tid, "search")
        reg.complete_step(tid, "search", duration_ms=17.5, accumulate_duration=True)

        rec = reg.get_task(tid)
        assert rec is not None
        search_step = next(s for s in rec["steps"] if s["step_name"] == "search")
        assert search_step["duration_ms"] == 30.0

        # Ölçülmüş task_runs.metrics_json["elapsed_ms"] birincil kaynak olarak kullanılmalı
        reg.finish_task(tid, status="completed", metrics={"elapsed_ms": 84.25})
        prog = reg.estimate_progress(tid)
        assert prog["elapsed_ms"] == 84.25

        # metrics_json["elapsed_ms"] yoksa adım ve duvar saati yedek hesabı > 0 olmalı
        tid2 = reg.create_task("assistant", "Yedek süre hesabı")
        reg.start_step(tid2, "validate")
        time.sleep(0.015)
        reg.complete_step(tid2, "validate")
        reg.finish_task(tid2, status="completed")
        prog2 = reg.estimate_progress(tid2)
        assert prog2["elapsed_ms"] > 0.0
    finally:
        vm.close()


def test_simple_chat_failed_cancelled_clarification_and_live_archive_sync_progress(tmp_path: Path) -> None:
    client, vm, catalog = _build_temp_app(tmp_path, db_name="sync_progress.db")
    try:
        service = vm.query_vm.assistant_service

        # 1. Hızlı (<1s) araçsız sohbet
        vm.engine.provider = _ScriptedAssistantProvider(
            lambda prompt, step: "Merhaba, size yardımcı olabilirim."
        )
        evs_ok = list(service.stream_run("Merhaba", allow_web_search=False, allow_archive_search=False))
        done_ok = next(e["payload"] for e in evs_ok if e.get("type") == "done")
        assert done_ok["status"] == "completed"
        assert done_ok["coverage"]["elapsed_ms"] > 0.0
        assert done_ok["task_progress"]["elapsed_ms"] > 0.0
        assert abs(done_ok["task_progress"]["elapsed_ms"] - done_ok["coverage"]["elapsed_ms"]) <= 10.0
        _assert_progress_synced(done_ok)

        # 2. Netleştirme bekleyen (needs_clarification) yanıt
        vm.engine.provider = _ScriptedAssistantProvider(
            lambda prompt, step: json.dumps(
                {"tool": "ask_clarification", "args": {"prompt": "Hangi projeyi kastediyorsunuz?", "options": ["A", "B"]}},
                ensure_ascii=False,
            )
        )
        evs_clar = list(service.stream_run("Proje detayını ver", allow_web_search=False, allow_archive_search=False))
        done_clar = next(e["payload"] for e in evs_clar if e.get("type") == "done")
        assert done_clar["status"] == "needs_clarification"
        _assert_progress_synced(done_clar)

        # 3. Başarısız (failed) yanıt (model boş yanıt / hata)
        vm.engine.provider = _ScriptedAssistantProvider(lambda prompt, step: "")
        evs_fail = list(service.stream_run("Yanıt ver", allow_web_search=False, allow_archive_search=False))
        done_fail = next(e["payload"] for e in evs_fail if e.get("type") == "done")
        assert done_fail["status"] == "failed"
        _assert_progress_synced(done_fail)

        # 3b. İptal edilmiş (cancelled) yanıt
        cancel_ev = threading.Event()

        def _cancel_reply(prompt: str, step: int) -> str:
            cancel_ev.set()
            return "Kısmi çıktı"

        vm.engine.provider = _ScriptedAssistantProvider(_cancel_reply)
        evs_cancel = list(
            service.stream_run(
                "İptal testi",
                allow_web_search=False,
                allow_archive_search=False,
                cancel_event=cancel_ev,
            )
        )
        done_cancel = next(e["payload"] for e in evs_cancel if e.get("type") in {"done", "cancelled"})
        assert done_cancel["status"] == "cancelled"
        _assert_progress_synced(done_cancel)

        # 4. Canlı arşiv kurtarma (may_try_live_archive) dalı
        folder = tmp_path / "archive" / "Beykoz 1541"
        folder.mkdir(parents=True, exist_ok=True)
        pdf_path = folder / "Zemin Raporu.pdf"
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {
                        NameObject("/F1"): DictionaryObject(
                            {
                                NameObject("/Type"): NameObject("/Font"),
                                NameObject("/Subtype"): NameObject("/Type1"),
                                NameObject("/BaseFont"): NameObject("/Helvetica"),
                            }
                        )
                    }
                )
            }
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 72 715 Td (Beykoz 1541 parsel zemin tasima gucu 315 kPa.) Tj ET")
        page.replace_contents(stream)
        writer.write(pdf_path)
        catalog.enqueue_ingestion_item(source_id="default", file_path=str(pdf_path), status="pending")

        def _live_reply(prompt: str, call: int) -> str:
            if "Yeterli kanıt yoksa" in prompt:
                return json.dumps({"answer": "Beykoz 1541 parsel zemin taşıma gücü 315 kPa.", "sources": [1]}, ensure_ascii=False)
            if call == 1:
                return json.dumps({"tool": "search_archive", "args": {"query": "Beykoz 1541 zemin taşıma gücü"}}, ensure_ascii=False)
            return "Arşivde sorulan değer doğrulanamadı."

        vm.engine.provider = _ScriptedAssistantProvider(_live_reply)
        evs_live = list(service.stream_run("Beykoz 1541 parsel zemin taşıma gücü kaç kPa?", allow_web_search=False))
        done_live = next(e["payload"] for e in evs_live if e.get("type") == "done")
        assert done_live["coverage"].get("live_archive_search", {}).get("status") == "used"
        assert done_live["task_progress"]["elapsed_ms"] > 0.0
        _assert_progress_synced(done_live)
    finally:
        vm.close()


def test_parallel_archive_searches_accumulate_real_phase_and_activity_durations(tmp_path: Path, monkeypatch) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="parallel_timings.db")
    try:
        pt = PhaseTimings()
        pt.add("archive_search", 15.25)
        assert pt.snapshot()["archive_search"] == 15.25

        service = vm.query_vm.assistant_service
        names = ["Kuzey", "Güney", "Batı"]
        for n in names:
            _seed_text_doc(
                catalog,
                tmp_path / "archive",
                file_name=f"{n}_Rapor.pdf",
                pages=[(1, f"{n} şantiyesinde beton tutarı 100.000 TL olarak kaydedilmiştir.")],
                sha_tag=f"par-{n}",
            )

        orig_fetch = service._fetch_local_search

        def _timed_fetch(tool_name, args, *rest, **kwargs):
            time.sleep(0.035)
            res = orig_fetch(tool_name, args, *rest, **kwargs)
            if tool_name == "search_archive" and isinstance(res, tuple) and len(res) == 10:
                res = (*res[:9], {"fts5_ms": 12.0, "embed_ms": 5.0, "qdrant_ms": 8.0, "rerank_ms": 2.0, "cache_hit": False})
            return res

        monkeypatch.setattr(service, "_fetch_local_search", _timed_fetch)
        calls = [{"tool": "search_archive", "args": {"query": n}} for n in names]
        vm.engine.provider = _ScriptedAssistantProvider(
            lambda prompt, step: json.dumps(calls, ensure_ascii=False)
            if step == 1
            else "Kuzey, Güney ve Batı şantiyelerinde beton tutarı 100.000 TL olarak kaydedilmiştir."
        )

        evs = list(service.stream_run("Kuzey, Güney ve Batı beton tutarları nelerdir?", allow_web_search=False))
        done = next(e["payload"] for e in evs if e.get("type") == "done")
        cov = done["coverage"]
        search_acts = [a for a in cov.get("activity_log") or [] if a.get("tool") == "search_archive"]
        assert len(search_acts) == 3
        for act in search_acts:
            assert float(act.get("duration_ms") or 0.0) >= 25.0, f"Paralel arama süresi kayboldu: {act}"

        total_act_ms = sum(float(a["duration_ms"]) for a in search_acts)
        phase_arch_ms = float(cov["phase_timings_ms"]["archive_search"])
        assert phase_arch_ms >= 85.0
        assert abs(phase_arch_ms - total_act_ms) <= 2.0

        sub = cov["archive_search_subtimings"]
        sub_sum = float(sub["fts5_ms"] + sub["embed_ms"] + sub["qdrant_ms"] + sub["rerank_ms"])
        assert phase_arch_ms >= sub_sum

        task_rec = vm.jobs_vm.get_task(done["task_id"])
        assert task_rec is not None
        search_step = next(s for s in task_rec["steps"] if s["step_name"] == "search")
        assert float(search_step["duration_ms"] or 0.0) >= 85.0
    finally:
        vm.close()


def test_short_answer_preserves_content_after_colon_headings_and_tables() -> None:
    sec_colon = build_structured_chat_sections(
        answer_text="Aşağıda ilgili bulgular yer almaktadır:\n- Ahmet Kaya: 120.000 TL\n- Mehmet Yılmaz: 80.000 TL",
        status="completed",
        citations=[],
        calculations=[],
        warnings=[],
        file_exports=[],
        coverage={"knowledge_type": "archive", "sources_count": 1},
    )
    assert "120.000 TL" in sec_colon["short_answer"]
    assert "Ahmet Kaya" in sec_colon["short_answer"]

    sec_tbl = build_structured_chat_sections(
        answer_text="| Proje | Bedel |\n| --- | --- |\n| PRJ-404 | 450.000 TL |\n| PRJ-505 | 620.000 TL |",
        status="completed",
        citations=[],
        calculations=[],
        warnings=[],
        file_exports=[],
        coverage={"knowledge_type": "archive", "sources_count": 1},
    )
    assert "PRJ-404" in sec_tbl["short_answer"]
    assert "450.000 TL" in sec_tbl["short_answer"]
    assert "---" not in sec_tbl["short_answer"]

    sec_heading_list = build_structured_chat_sections(
        answer_text="### Temel Önerileri\n- Radye temel uygulanmalıdır.\n- İksa derinliği 12 metredir.",
        status="completed",
        citations=[],
        calculations=[],
        warnings=[],
        file_exports=[],
        coverage={"knowledge_type": "archive", "sources_count": 1},
    )
    assert "Radye temel" in sec_heading_list["short_answer"]
    assert "İksa derinliği" in sec_heading_list["short_answer"]

    long_para = " ".join(["kelime"] * 90) + "."
    sec_long = finalize_contract_fields(
        mode="assistant",
        knowledge_type="general",
        answer_text=long_para,
        citations=[],
    )
    short_long = sec_long["coverage"]["response_sections"]["short_answer"]
    assert len(short_long) <= 320
    assert short_long.endswith("...")


def test_run_python_tag_never_leaks_to_status_note_or_activity_log(tmp_path: Path) -> None:
    raw_py = '<run_python>\ndata = {"kalem": "beton", "tutar": [100, 200]}\nprint(data["tutar"])\n</run_python>'
    parsed = GeneralAssistantService._extract_tool_calls(raw_py)
    assert parsed["tool_calls"][0][0] == "run_python"
    assert parsed["status_note"] is None

    raw_unclosed = '<run_python>\npayload = {"a": 1, "b": [2, 3]}'
    parsed_unclosed = GeneralAssistantService._extract_tool_calls(raw_unclosed)
    assert parsed_unclosed["status_note"] is None

    raw_with_prose = 'Hesaplamayı hazırlıyorum:\n<run_python>\ndata = {"x": 1}\nprint(data)\n</run_python>'
    parsed_prose = GeneralAssistantService._extract_tool_calls(raw_with_prose)
    assert parsed_prose["tool_calls"][0][0] == "run_python"
    assert parsed_prose["status_note"] is not None
    assert "<run_python>" not in parsed_prose["status_note"]
    assert "Hesaplamayı hazırlıyorum" in parsed_prose["status_note"]

    _, vm, _ = _build_temp_app(tmp_path, db_name="run_python_note_clean.db")
    try:
        turn = {"n": 0}

        def _py_stream(prompt: str, step: int) -> str:
            turn["n"] += 1
            if turn["n"] == 1:
                return '<run_python>\nitems = {"a": 10, "b": 20}\nprint(sum(items.values()))\n</run_python>'
            return "Toplam 30 olarak hesaplandı."

        vm.engine.provider = _ScriptedAssistantProvider(_py_stream)
        evs = list(
            vm.query_vm.assistant_service.stream_run(
                "10 ile 20'yi topla",
                allow_web_search=False,
                allow_archive_search=False,
            )
        )
        progress_notes = [e for e in evs if e.get("type") == "progress_note"]
        for pn in progress_notes:
            assert "<run_python>" not in str(pn.get("text") or "")
            assert "</run_python>" not in str(pn.get("text") or "")

        done = next(e["payload"] for e in evs if e.get("type") == "done")
        for act in done["coverage"].get("activity_log") or []:
            txt = str(act.get("text") or "")
            assert "<run_python>" not in txt
            assert "</run_python>" not in txt
            assert "<tool_call>" not in txt
    finally:
        vm.close()


def test_readonly_inspect_for_word_workbook_and_mail_style_never_logs_edited(tmp_path: Path) -> None:
    assert validate_tool_call("edit_uploaded_workbook", {"operation": "INSPECT"})["ok"] is True
    assert validate_tool_call("edit_uploaded_word", {"operation": "INSPECT"})["ok"] is True
    assert validate_tool_call("manage_mail_style", {"action": "INSPECT"})["ok"] is True

    client, vm, _ = _build_temp_app(tmp_path, db_name="readonly_inspect.db")
    try:
        headers = _make_auth_headers(vm, client)

        # 1. Word belgesi için case-insensitive INSPECT
        doc = Document()
        doc.add_heading("1. Giriş", level=1)
        doc.add_paragraph("Zemin etüdü özeti.")
        docx_buf = BytesIO()
        doc.save(docx_buf)
        sid_word = "inspect-word-s1"
        up_w = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_word, "file_name": "Etut.docx"},
            content=docx_buf.getvalue(),
            headers={**headers, "Content-Type": "application/octet-stream"},
        )
        assert up_w.status_code == 200
        wid = up_w.json()["attachment_id"]

        w_turn = {"n": 0}

        def _word_inspect(prompt: str, step: int) -> str:
            w_turn["n"] += 1
            if w_turn["n"] == 1:
                return json.dumps({"tool": "edit_uploaded_word", "args": {"operation": "INSPECT", "view": "headings"}}, ensure_ascii=False)
            return "Word belgesinde '1. Giriş' başlığı incelendi."

        vm.engine.provider = _ScriptedAssistantProvider(_word_inspect)
        r_w = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_word,
                "question": "Yüklü belgeyi incele ve içeriğini özetle",
                "attachment_ids": [wid],
                "allow_web_search": False,
                "allow_archive_search": False,
                "prefer_cloud": False,
            },
            headers=headers,
        )
        assert r_w.status_code == 200
        evs_w = _parse_ndjson(r_w.text)
        w_statuses = [e.get("message") or "" for e in evs_w if e.get("type") == "status" and e.get("stage") == "tool:edit_uploaded_word"]
        assert w_statuses and all("inceleniyor" in m.lower() and "düzenleniyor" not in m.lower() for m in w_statuses)
        done_w = next(e["payload"] for e in evs_w if e.get("type") == "done")
        w_acts = [a for a in done_w["coverage"].get("activity_log") or [] if a.get("tool") == "edit_uploaded_word"]
        assert w_acts and "incelendi" in w_acts[0]["text"].lower()
        assert "düzenlendi" not in w_acts[0]["text"].lower()
        w_task = vm.jobs_vm.get_task(done_w["task_id"])
        w_steps = {s["step_name"]: s for s in w_task["steps"]}
        assert w_steps["read"]["status"] == "completed"
        assert w_steps["produce"]["status"] == "skipped"

        # 2. Çalışma kitabı (.xlsx) için case-insensitive INSPECT
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Rapor"
        ws.append(["Kalem", "Adet", "Birim", "Toplam"])
        ws.append(["Sondaj", 2, 500, "=B2*C2"])
        xlsx_buf = BytesIO()
        wb.save(xlsx_buf)
        sid_wb = "inspect-wb-s1"
        up_x = client.post(
            "/api/chats/attachments",
            params={"session_id": sid_wb, "file_name": "Rapor.xlsx"},
            content=xlsx_buf.getvalue(),
            headers={**headers, "Content-Type": "application/octet-stream"},
        )
        assert up_x.status_code == 200
        xid = up_x.json()["attachment_id"]

        x_turn = {"n": 0}

        def _wb_inspect(prompt: str, step: int) -> str:
            x_turn["n"] += 1
            if x_turn["n"] == 1:
                return json.dumps({"tool": "edit_uploaded_workbook", "args": {"operation": "INSPECT", "sheet_name": "Rapor"}}, ensure_ascii=False)
            return "Rapor sayfasında D2 hücresinde `=B2*C2` formülü incelendi."

        vm.engine.provider = _ScriptedAssistantProvider(_wb_inspect)
        r_x = client.post(
            "/api/assistant/stream",
            json={
                "session_id": sid_wb,
                "question": "Rapor sayfasındaki formülü incele",
                "attachment_ids": [xid],
                "allow_web_search": False,
                "allow_archive_search": False,
                "prefer_cloud": False,
            },
            headers=headers,
        )
        assert r_x.status_code == 200
        evs_x = _parse_ndjson(r_x.text)
        x_statuses = [e.get("message") or "" for e in evs_x if e.get("type") == "status" and e.get("stage") == "tool:edit_uploaded_workbook"]
        assert x_statuses and all("inceleniyor" in m.lower() and "düzenleniyor" not in m.lower() for m in x_statuses)
        done_x = next(e["payload"] for e in evs_x if e.get("type") == "done")
        x_acts = [a for a in done_x["coverage"].get("activity_log") or [] if a.get("tool") == "edit_uploaded_workbook"]
        assert x_acts and "incelendi" in x_acts[0]["text"].lower()
        assert "düzenlendi" not in x_acts[0]["text"].lower()
        x_task = vm.jobs_vm.get_task(done_x["task_id"])
        x_steps = {s["step_name"]: s for s in x_task["steps"]}
        assert x_steps["read"]["status"] == "completed"
        assert x_steps["produce"]["status"] == "skipped"

        # 3. manage_mail_style(action="INSPECT")
        m_turn = {"n": 0}

        def _mail_inspect(prompt: str, step: int) -> str:
            m_turn["n"] += 1
            if m_turn["n"] == 1:
                return json.dumps({"tool": "manage_mail_style", "args": {"action": "INSPECT"}}, ensure_ascii=False)
            return "Bağlı bir e-posta hesabı bulunamadı."

        vm.engine.provider = _ScriptedAssistantProvider(_mail_inspect)
        r_m = client.post(
            "/api/assistant/stream",
            json={
                "session_id": "inspect-mail-s1",
                "question": "E-posta kurallarımı göster",
                "allow_web_search": False,
                "allow_archive_search": False,
                "prefer_cloud": False,
            },
            headers=headers,
        )
        assert r_m.status_code == 200
        evs_m = _parse_ndjson(r_m.text)
        m_statuses = [e.get("message") or "" for e in evs_m if e.get("type") == "status" and e.get("stage") == "tool:manage_mail_style"]
        assert m_statuses and all("inceleniyor" in msg.lower() and "düzenleniyor" not in msg.lower() for msg in m_statuses)
        done_m = next(e["payload"] for e in evs_m if e.get("type") == "done")
        m_acts = [a for a in done_m["coverage"].get("activity_log") or [] if a.get("tool") == "manage_mail_style"]
        assert m_acts and "incelendi" in m_acts[0]["text"].lower()
        assert "düzenlendi" not in m_acts[0]["text"].lower()
        m_task = vm.jobs_vm.get_task(done_m["task_id"])
        m_steps = {s["step_name"]: s for s in m_task["steps"]}
        assert m_steps["read"]["status"] == "completed"
        assert m_steps["produce"]["status"] == "skipped"
    finally:
        vm.close()
