from __future__ import annotations

import json

from fastapi.testclient import TestClient

from tests.test_auth_and_permissions import _build_env
from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer
from views.web_view import create_app


def test_chat_incidents_capture_failures_without_user_reports(tmp_path, monkeypatch):
    vm, app, _ = _build_env(tmp_path)
    try:
        admin, member = TestClient(app), TestClient(app)
        assert admin.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        member_profile = admin.post("/api/admin/users", json={"email": "reporter@istanbulzemin.com", "full_name": "Reporter",
                                                            "password": "reporter123", "role": "user"}).json()
        assert member.post("/api/auth/login", json={"email": member_profile["email"], "password": "reporter123"}).status_code == 200
        session = member.post("/api/chats", json={}).json()["id"]

        def stream(**kwargs):
            question = kwargs["question"]
            yield {"type": "status", "task_id": f"task-{question}"}
            if question == "interrupted":
                return
            if question == "exception":
                raise RuntimeError("private exception detail")
            coverage = {"validation_rejected": True} if question == "validation" else {}
            if question == "recovered":
                coverage = {"activity_log": [{"tool": "run_python", "status": "error", "text": "private tool error"}]}
            status = {"validation": "failed", "partial": "partial", "cancelled": "cancelled"}.get(question, "completed")
            yield {"type": "done", "payload": {"task_id": f"task-{question}", "status": status,
                                               "coverage": coverage, "answer_text": "private answer detail"}}

        monkeypatch.setattr(vm.query_vm.assistant_service, "stream_run", stream)
        for question in ("validation", "partial", "interrupted", "exception", "cancelled", "success", "recovered"):
            response = member.post("/api/assistant/stream", json={"question": question, "session_id": session})
            assert response.status_code == 200
        endpoint = "/api/admin/chat-incidents"
        assert member.get(endpoint).status_code == 403
        incidents = admin.get(endpoint)
        assert incidents.status_code == 200
        assert "private" not in incidents.text
        items = incidents.json()["items"]
        assert {item["kind"] for item in items} == {"validation_failed", "answer_partial", "stream_interrupted", "stream_failed", "tool_failed"}
        assert len(items) == 5 and all(item["session_id"] == session for item in items)
        assert admin.get("/api/admin/answer-feedback").json()["reports"] == []
        incident_id = items[0]["id"]
        assert member.post(f"{endpoint}/{incident_id}/review").status_code == 403
        assert admin.post(f"{endpoint}/{incident_id}/review").status_code == 200
        assert len(admin.get(endpoint).json()["items"]) == 4
        assert [item["id"] for item in admin.get(endpoint, params={"state": "reviewed"}).json()["items"]] == [incident_id]
    finally:
        vm.close()


def test_feedback_is_owner_scoped_and_approved_cases_join_evaluation(tmp_path):
    vm, app, _ = _build_env(tmp_path)
    try:
        admin, member = TestClient(app), TestClient(app)
        assert admin.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"}).status_code == 200
        user = admin.post("/api/admin/users", json={"email": "tester@istanbulzemin.com", "full_name": "Test Kullanıcısı",
                                                   "password": "tester123", "role": "user"}).json()
        assert member.post("/api/auth/login", json={"email": user["email"], "password": "tester123"}).status_code == 200
        session = member.post("/api/chats", json={}).json()["id"]
        catalog = vm.engine.catalog
        question = catalog.append_chat_message(session, "user", "İkitelli zemin taşıma gücü nedir?")
        catalog.append_chat_message(session, "user", "Sürümleri karşılaştır")
        answer = catalog.append_chat_message(session, "assistant", "Değer 150 kPa.", status="partial",
                                             coverage={"original_user_message_id": question["id"]})
        endpoint = f"/api/chats/{session}/messages/{answer['id']}/feedback"
        assert admin.post(endpoint, json={"category": "wrong_value"}).status_code == 403
        assert member.post(f"/api/chats/{session}/messages/{question['id']}/feedback", json={"category": "wrong_value"}).status_code == 404
        ids = {}
        for category in ("wrong_document", "wrong_value", "incomplete_answer"):
            result = member.post(endpoint, json={"category": category, "note": "Kaynakla karşılaştırın."})
            assert result.status_code == 201, result.text
            ids[category] = result.json()["id"]
        second = member.post(endpoint, json={"category": "wrong_value"})
        assert second.status_code == 200 and second.json()["id"] == ids["wrong_value"]

        assert member.get("/api/admin/answer-feedback").status_code == 403
        assert member.post(f"/api/admin/answer-feedback/{ids['wrong_value']}/review", json={"decision": "approved"}).status_code == 403
        reports = admin.get("/api/admin/answer-feedback").json()["reports"]
        assert len(reports) == 3 and {report["question"] for report in reports} == {question["content"]}
        assert admin.post("/api/evaluation/run", json={"questions": []}).status_code == 422
        docs = admin.get("/api/admin/answer-feedback/documents", params={"q": "gizli saha"}).json()
        assert docs and docs[0]["file_name"] == "gizli_saha_raporu.txt"
        for category, report_id in ids.items():
            route = f"/api/admin/answer-feedback/{report_id}/review"
            if category == "incomplete_answer":
                assert admin.post(route, json={"decision": "rejected"}).status_code == 200
                continue
            assert admin.post(route, json={"decision": "approved"}).status_code == 422
            correction = {"expected_doc_id": docs[0]["id"]} if category == "wrong_document" else {"expected_answer": "315 kPa"}
            result = admin.post(route, json={"decision": "approved", **correction})
            assert result.status_code == 200, result.text
            assert admin.post(route, json={"decision": "approved", **correction}).status_code == 409

        supplied = {"questions": [{"question_id": "base-1", "question": "İkitelli parsel", "should_abstain": True}]}
        result = admin.post("/api/evaluation/run", json=supplied)
        assert result.status_code == 200, result.text
        evaluation = result.json()
        assert evaluation["question_count"] == 3 and evaluation["approved_feedback_count"] == 2
        wrong_value = next(r for r in evaluation["results"] if r.get("feedback_category") == "wrong_value")
        assert wrong_value["expected_answer"] == "315 kPa" and wrong_value["hit_at_1"] is None
        assert evaluation["answer_review_count"] == 1
        assert member.post("/api/evaluation/run", json=supplied).json()["approved_feedback_count"] == 0
        assert member.post("/api/evaluation/run", json={**supplied, "include_approved_feedback": True}).status_code == 403
        assert admin.post("/api/evaluation/run", json={**supplied, "include_approved_feedback": False}).json()["question_count"] == 1
        assert member.delete(f"/api/chats/{session}").status_code == 200
        assert admin.get("/api/admin/answer-feedback?status=approved").json()["reports"] == []
    finally:
        vm.close()


def test_browser_submits_report_and_admin_approves_it(tmp_path):
    vm, _, _ = _build_env(tmp_path)
    try:
        catalog = vm.engine.catalog
        sid = catalog.create_chat_session()["id"]
        catalog.append_chat_message(sid, "user", "Temel tipi nedir?")
        vm.query_vm._finalize_chat_turn(sid, {
            "answer_text": "Bir temel önerisi var.", "status": "partial", "task_id": "browser-partial",
            "citations": [{"doc_id": 1, "file_name": "temel.txt", "page_number": 2}],
        }, mode="assistant")
        with _TestServer(create_app(vm, enforce_auth=False)) as server, _CDPBrowser() as browser:
            browser.navigate(f"{server.base_url}/#research")
            assert browser.wait_for("typeof startupPending !== 'undefined' && !startupPending"), browser.exceptions
            browser.eval_js(f"openChatSession({json.dumps(sid)})")
            assert browser.wait_for("Boolean(document.querySelector('.answer-feedback-trigger'))"), (
                browser.exceptions, browser.eval_js("document.querySelector('#chat-thread').innerText"),
            )
            assert browser.eval_js("!document.querySelector('#studio-sources') && !!document.querySelector('.answer-evidence-bar .evidence-chip')")
            browser.eval_js("document.querySelector('.answer-feedback-trigger').click()")
            assert browser.eval_js("document.getElementById('answer-feedback-dialog').open")
            assert browser.eval_js("Array.from(document.getElementById('answer-feedback-category').options).slice(1).map(o=>o.text)") == [
                "Yanlış belge", "Yanlış değer", "Eksik cevap"
            ]
            browser.eval_js("""(() => {
                document.getElementById('answer-feedback-category').value='incomplete_answer';
                document.getElementById('answer-feedback-note').value='Temel tipi eksik';
                document.getElementById('answer-feedback-form').requestSubmit();
            })()""")
            assert browser.wait_for("!document.getElementById('answer-feedback-dialog').open")
            browser.eval_js("document.getElementById('admin-dialog').showModal(); document.getElementById('admin-tab-feedback-btn').click()")
            assert browser.wait_for("document.getElementById('admin-incidents-list').textContent.includes('Kısmi yanıt')")
            assert browser.wait_for("Boolean(document.querySelector('#admin-feedback-list form'))")
            browser.eval_js("""(() => {
                const form=document.querySelector('#admin-feedback-list form');
                form.querySelector('textarea[id^=feedback-answer]').value='Radye temel';
                form.requestSubmit();
            })()""")
            assert browser.wait_for("document.getElementById('admin-feedback-result').textContent.includes('değerlendirme setine eklendi')")
            assert browser.eval_js("document.getElementById('admin-feedback-list').textContent") == "Bu durumda bildirim yok."
    finally:
        vm.close()
