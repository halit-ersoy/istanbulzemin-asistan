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
