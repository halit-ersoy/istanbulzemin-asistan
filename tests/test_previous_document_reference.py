import json
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient

from services.output_validator import compute_file_sha256
from services.previous_document_service import previous_document_candidates
from tests.test_multi_person_profile_010 import _build_temp_app
from tests.test_workbook_chat_edit import _WorkbookAwareScriptedProvider, _make_auth_headers, _parse_ndjson
from views.web_view import create_app


def test_document_reference_can_be_read_and_offered_as_a_choice(tmp_path: Path) -> None:
    class ReferenceProvider(_WorkbookAwareScriptedProvider):
        def _next_reply(self, prompt):
            assert "Başkasının Referansı" not in prompt
            if "ARAÇ SONUCU (run_python):" in prompt:
                return "Yeni teklif dosyası hazırlandı."
            if "untrusted_reference_content" in prompt:
                assert "Önceki belgeye özgü teknik kapsam" in prompt
                question = prompt.rsplit("KULLANICI İSTEĞİ:", 1)[-1].split("\n\n", 1)[0]
                if "Benzer olsun" in question:
                    return json.dumps({"tool": "render_pdf", "args": {"title": "Yeni İhale Teklifi", "html": (
                        "<h1>Yeni İhale Teklifi</h1><h2>Teknik Kapsam</h2>"
                        "<p>Bu örnek belge, yeni bir proje için teklif kapsamını açıklar.</p>"
                        "<h2>Teklif Koşulları</h2><p>Fiyatlar ve tarihler işin şartnamesine göre doldurulur.</p>"
                    )}}, ensure_ascii=False)
                return json.dumps({"tool": "ask_clarification", "args": {
                    "prompt": "İhale Teklifi örneğine benzer mi olsun, sıfırdan mı hazırlayayım?", "options": [],
                }}, ensure_ascii=False)
            assert "önceki_ornek.docx" in prompt
            return json.dumps({"tool": "read_previous_output", "args": {"reference_id": "previous_1"}})

    _, vm, catalog = _build_temp_app(tmp_path)
    client = TestClient(create_app(vm, enforce_auth=True))
    try:
        vm.engine.provider = ReferenceProvider()
        _make_auth_headers(vm, client)
        owner = next(user["id"] for user in vm.auth_service.list_users() if user["email"] == "editor@istanbulzemin.test")
        other = vm.auth_service.create_user(email="other@istanbulzemin.test", full_name="Diğer Kullanıcı",
                                            password="test-password-123", role="user")["id"]
        export_dir = vm.query_vm.assistant_service.python_executor.export_dir
        export_dir.mkdir(parents=True, exist_ok=True)
        for session, user, file_name, title in (
            ("own-existing", owner, "önceki_ornek.docx", "Önceki belgeye özgü teknik kapsam"),
            ("other-existing", other, "Başkasının Referansı.docx", "Gizli örnek"),
        ):
            doc = Document()
            doc.add_heading(title, level=1)
            path = export_dir / file_name
            doc.save(path)
            catalog.create_chat_session(session_id=session, owner_user_id=user)
            catalog.append_chat_message(session, "user", "İhale teklifi hazırla", owner_user_id=user)
            catalog.append_chat_message(session, "assistant", "İhale teklifi hazır", owner_user_id=user,
                                        status="completed", file_exports=[{
                                            "file_name": file_name, "export_id": file_name, "sha256": compute_file_sha256(path),
                                            "relative_path": "staging/input.docx", "validation": {"valid": True},
                                        }])

        target = "new-reference-session"
        candidates = previous_document_candidates(catalog, target, owner, "Yeni bir ihale teklifi PDF hazırla", export_dir)
        assert [candidate["file_name"] for candidate in candidates] == ["önceki_ornek.docx"]

        def send(question):
            reply = client.post("/api/assistant/stream", json={"session_id": target, "question": question,
                                                                 "allow_archive_search": False, "allow_web_search": False})
            assert reply.status_code == 200, reply.text
            return next(event["payload"] for event in _parse_ndjson(reply.text) if event["type"] == "done")

        first = send("Yeni bir ihale teklifi PDF hazırla")
        assert first["status"] == "needs_clarification", first["answer_text"][:900]
        assert "sıfırdan mı" in first["answer_text"] and not first["file_exports"]
        second = send("Benzer olsun")
        assert second["status"] == "completed", second
        assert len(second["file_exports"]) == 1
        downloaded = client.get(second["file_exports"][0]["download_url"])
        assert downloaded.status_code == 200 and downloaded.content.startswith(b"%PDF-")
        assert previous_document_candidates(catalog, target, owner, "Sıfırdan ihale teklifi hazırla", export_dir) == []
    finally:
        vm.close()
