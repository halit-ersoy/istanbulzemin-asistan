import json
from pathlib import Path

import pymupdf
import pytest

from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_multi_person_profile_010 import _build_temp_app


@pytest.mark.parametrize(
    ("question", "title", "width", "height"),
    [
        ("Bana örnek bir ihale teklifi PDF dosyası hazırla.", "Ihale Teklifi - Fiyat Tablosu", 595, 842),
        ("Şablonsuz, yatay bir etkinlik duyurusu PDF tasarla.", "Etkinlik Duyurusu", 842, 595),
    ],
)
def test_independent_pdf_uses_new_layout_and_skips_archive_workflow(tmp_path, monkeypatch, question, title, width, height):
    _, vm, _ = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service
    service.python_executor.work_root = tmp_path / "runs"

    def unexpected(*args, **kwargs):
        pytest.fail("Independent PDF was sent to the archive-summary workflow")

    monkeypatch.setattr(service.official_doc_service, "start_general_pdf_workflow", unexpected)
    code = (
        "from pathlib import Path\n"
        "import os, pymupdf\n"
        "file = Path(os.environ['IZ_EXPORT_DIR']) / 'ozgun.pdf'\n"
        "with pymupdf.open() as doc:\n"
        f"    page = doc.new_page(width={width}, height={height})\n"
        f"    page.insert_text((42, 55), {title!r}, fontsize=20)\n"
        "    page.insert_text((42, 85), 'Ornek amacli belge.', fontsize=12)\n"
        "    doc.save(str(file))\n"
    )

    def reply(prompt, call):
        if call == 1:
            assert "Özgün" in prompt or "özgün bir PDF" in prompt
            return json.dumps({"tool": "prepare_official_document", "args": {"kind": "general_pdf"}})
        if call == 2:
            return json.dumps({"tool": "run_python", "args": {"code": code}})
        return "Örnek belge hazır."

    vm.engine.provider = _ScriptedAssistantProvider(reply)
    try:
        payload = next(e["payload"] for e in service.stream_run(question) if e["type"] == "done")
        assert payload["status"] == "completed", (
            payload["warnings"], payload["coverage"].get("response_tier"),
            payload["coverage"].get("execution_plan", {}).get("grounding_check"),
            payload["pdf_export"], payload["coverage"].get("verified"),
        )
        assert payload["citations"] == []
        assert payload["coverage"]["execution_plan"]["executed_tools"] == ["run_python"]
        with pymupdf.open(Path(payload["pdf_export"]["file_path"])) as pdf:
            assert (pdf[0].rect.width, pdf[0].rect.height) == (width, height)
            assert title in pdf[0].get_text()
    finally:
        vm.close()


def test_independent_pdf_cannot_publish_chat_text_in_place_of_file(tmp_path, monkeypatch):
    _, vm, _ = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service
    vm.engine.provider = _ScriptedAssistantProvider(lambda *_: "İstediğiniz PDF dosyası başarıyla oluşturuldu.")

    def unexpected(*args, **kwargs):
        pytest.fail("Chat text was passed to the PDF fallback")

    monkeypatch.setattr(service.pdf_export, "export_markdown_to_pdf", unexpected)
    try:
        payload = next(e["payload"] for e in service.stream_run(
            "Örnek ihale teklifi PDF hazırla.", export_pdf=True,
        ) if e["type"] == "done")
        assert payload["status"] in {"partial", "failed"}
        assert not payload["file_exports"]
        assert "başarıyla" not in payload["answer_text"]
    finally:
        vm.close()


def test_independent_pdf_rejects_blank_overflow_page_before_publication(tmp_path):
    _, vm, _ = _build_temp_app(tmp_path)
    executor = vm.query_vm.assistant_service.python_executor
    executor.work_root = tmp_path / "runs"
    code = (
        "from pathlib import Path\n"
        "import os, pymupdf\n"
        "with pymupdf.open() as doc:\n"
        "    doc.new_page().insert_text((42, 55), 'Teklif')\n"
        "    doc.new_page()\n"
        "    doc.save(str(Path(os.environ['IZ_EXPORT_DIR']) / 'taslak.pdf'))\n"
    )
    try:
        result = executor.execute(code, expected_type="pdf", validate_pdf_layout=True)
        assert not result["ok"]
        assert not result["created_outputs"]
        assert any("Sayfa 2" in item["reason"] for item in result["rejected_outputs"])
    finally:
        vm.close()


@pytest.mark.parametrize("can_repair", [True, False])
def test_independent_pdf_reports_overlap_and_limits_repairs(tmp_path, can_repair):
    _, vm, _ = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service
    service.python_executor.work_root = tmp_path / "runs"

    def reply(prompt, call):
        if call > 1:
            assert "metin çakışması" in prompt and "Tarih:" in prompt and "14.12.2026" in prompt
        if can_repair and call == 3:
            return "Örnek teklif PDF olarak hazır."
        value_x = 150 if can_repair and call == 2 else 44 + call
        code = (
            "from pathlib import Path\n"
            "import os, pymupdf\n"
            "with pymupdf.open() as doc:\n"
            "    page = doc.new_page()\n"
            "    page.insert_text((42, 65), 'Tarih:', fontsize=12)\n"
            f"    page.insert_text(({value_x}, 65), '14.12.2026', fontsize=12)\n"
            "    doc.save(str(Path(os.environ['IZ_EXPORT_DIR']) / 'teklif.pdf'))\n"
        )
        return json.dumps({"tool": "run_python", "args": {"code": code}})

    provider = _ScriptedAssistantProvider(reply)
    vm.engine.provider = provider
    try:
        events = list(service.stream_run("Örnek ihale teklifi PDF hazırla."))
        payload = next(event["payload"] for event in events if event["type"] == "done")
        first_failure = next(event for event in events if event["type"] == "tool_result" and event["status"] == "error")
        assert "metin çakışması" in first_failure["summary"]
        failed_attempts = 1 if can_repair else 3
        assert sum(not result["ok"] for result in payload["executed_scripts"]) == failed_attempts
        assert len(provider.prompts) == 3
        if can_repair:
            assert payload["status"] == "completed"
            assert len(payload["file_exports"]) == 1
        else:
            assert payload["status"] == "failed"
            assert not payload["file_exports"]
            assert any("3 üretim denemesinde" in warning for warning in payload["warnings"])
    finally:
        vm.close()


@pytest.mark.parametrize("after_legacy_error", [False, True])
def test_pdf_html_tool_paginates_without_model_supplied_python(tmp_path, after_legacy_error):
    _, vm, _ = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service
    service.python_executor.work_root = tmp_path / "runs"
    questions_to_render = "".join(
        f"<p>Ölçüm satırı {index} ve saha değerlendirmesi.</p>" for index in range(140)
    )
    content = (
        "<style>h1 {color:#173B5A;} p {font-size:11pt;}</style>"
        "<h1>İhale Teklifi</h1>" + questions_to_render + "<h2>Son Bölüm</h2>"
    )

    def reply(prompt, call):
        if after_legacy_error and call == 1:
            return json.dumps({"tool": "run_python", "args": {"code": "import pymupdf\nprint(pymupdf.STOR_DONE)"}})
        if call == (2 if after_legacy_error else 1):
            if after_legacy_error:
                assert "STOR_DONE yok" in prompt
            assert "render_pdf" in prompt
            return json.dumps({"tool": "render_pdf", "args": {
                "title": "İhale Teklifi", "html": content, "landscape": True,
            }}, ensure_ascii=False)
        return "Örnek teklif PDF olarak hazır."

    vm.engine.provider = _ScriptedAssistantProvider(reply)
    try:
        payload = next(e["payload"] for e in service.stream_run(
            "Bana örnek bir ihale teklifi PDF dosyası hazırla.",
        ) if e["type"] == "done")
        assert payload["status"] == "completed", payload["warnings"]
        assert len(payload["file_exports"]) == 1
        with pymupdf.open(payload["pdf_export"]["file_path"]) as doc:
            assert len(doc) > 1
            assert all(page.rect.width > page.rect.height for page in doc)
            assert "İhale Teklifi" in doc[0].get_text()
            assert any("Son Bölüm" in page.get_text() for page in doc)
    finally:
        vm.close()
