from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

from docx import Document
import pymupdf

from services import word_pdf_service
from services.output_validator import compute_file_sha256
from tests.test_multi_person_profile_010 import _build_temp_app
from tests.test_workbook_chat_edit import _WorkbookAwareScriptedProvider, _make_auth_headers, _parse_ndjson


def test_uploaded_word_edit_preserves_format_and_downloads_on_followup(tmp_path: Path, monkeypatch) -> None:
    class WordProvider(_WorkbookAwareScriptedProvider):
        def _next_reply(self, prompt):
            question = prompt.rsplit("KULLANICI İSTEĞİ:", 1)[-1].split("\n\n", 1)[0]
            if "ARAÇ SONUCU (edit_uploaded_word):" in prompt:
                return "Düzenleme tamamlanamadı."
            if "dışarı aktar" in question:
                args = {"operation": "export_copy"}
            elif "olmayan" in question:
                args = {"operation": "replace_text", "operations": [{"old_text": "olmayan", "new_text": "X"}]}
            else:
                assert "SOHBETE YÜKLENEN WORD DOSYALARI" in prompt
                args = {"operation": "replace_text", "operations": [
                    {"old_text": "Eski Firma", "new_text": "Yeni Firma"},
                    {"old_text": "2025", "new_text": "2026"},
                ]}
            return json.dumps({"tool": "edit_uploaded_word", "args": args}, ensure_ascii=False)

    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Üstbilgi"
    paragraph = doc.add_paragraph()
    paragraph.add_run("Eski ").bold = True
    paragraph.add_run("Firma").italic = True
    paragraph.add_run(" ve devamı").underline = True
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "2025"
    stream = BytesIO()
    doc.save(stream)
    original = stream.getvalue()

    client, vm, catalog = _build_temp_app(tmp_path)
    try:
        vm.engine.provider = WordProvider()
        _make_auth_headers(vm, client)
        session = "word-edit-session"
        uploaded = client.post("/api/chats/attachments", params={"session_id": session, "file_name": "Orijinal.docx"},
                               content=original, headers={"Content-Type": "application/octet-stream"})
        assert uploaded.status_code == 200, uploaded.text
        attachment = uploaded.json()["attachment_id"]

        def send(question, ids):
            response = client.post("/api/assistant/stream", json={
                "session_id": session, "question": question, "attachment_ids": ids,
                "allow_archive_search": False, "allow_web_search": False,
            })
            assert response.status_code == 200, response.text
            return next(event["payload"] for event in _parse_ndjson(response.text) if event["type"] == "done")

        first = send("Word dosyasındaki firma adını ve yılı değiştir", [attachment])
        assert first["status"] == "completed", first
        assert first["file_exports"][0]["source_attachment_id"] == attachment
        assert first["file_exports"][0]["download_url"] in first["answer_text"]

        again = send("dışarı aktar", [])
        assert again["status"] == "completed", again
        exported = again["file_exports"][0]
        assert exported["source_attachment_id"] == attachment
        downloaded = client.get(exported["download_url"])
        assert downloaded.status_code == 200
        result = Document(BytesIO(downloaded.content))
        assert result.paragraphs[0].text == "Yeni Firma ve devamı"
        assert result.paragraphs[0].runs[0].bold
        assert result.paragraphs[0].runs[2].underline
        assert result.tables[0].cell(0, 0).text == "2026"
        assert result.sections[0].header.paragraphs[0].text == "Üstbilgi"
        with ZipFile(BytesIO(original)) as source, ZipFile(BytesIO(downloaded.content)) as output:
            assert source.namelist() == output.namelist()
            assert [part for part in source.namelist() if source.read(part) != output.read(part)] == ["word/document.xml"]
        stored = catalog.list_session_chat_attachments(session)[0]
        assert Path(stored["stored_path"]).read_bytes() == original

        def convert(source, export_dir):
            assert source["export_id"] == exported["export_id"]
            assert source["sha256"] == exported["sha256"]
            name = "converted-test.pdf"
            path = Path(export_dir) / name
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((72, 72), "PDF test")
                pdf.save(path)
            return {"export_id": name, "file_name": name, "file_path": str(path), "extension": ".pdf",
                    "sha256": compute_file_sha256(path), "size_bytes": path.stat().st_size,
                    "download_url": f"/api/export/file/{name}", "validation": {"valid": True}}

        monkeypatch.setattr(word_pdf_service, word_pdf_service.convert_verified_word_export.__name__, convert)
        converted = send("Bunu PDF’ye dönüştür", [])
        assert converted["status"] == "completed", converted
        assert len(converted["file_exports"]) == 1
        pdf = client.get(converted["file_exports"][0]["download_url"])
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")

        failed = send("Word dosyasında olmayan metni değiştir", [])
        assert failed["status"] == "failed", failed
        assert failed["file_exports"] == []
    finally:
        vm.close()
