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
        if can_repair and call == 3:
            return "Örnek teklif PDF olarak hazır."
        if call > 1:
            assert "metin çakışması" in prompt and "Tarih:" in prompt and "14.12.2026" in prompt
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


def test_tender_prompt_calculates_price_fields_before_rendering(tmp_path):
    _, vm, _ = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service
    service.python_executor.work_root = tmp_path / "runs"

    def reply(prompt, call):
        if call == 1:
            assert "PDF sözcüğü şart değil" in prompt
            assert "Bna ornek bi ihale teklifi hazrla" in prompt
            return json.dumps({
                "tool": "render_pdf",
                "args": {
                    "title": "İhale Teklifi",
                    "html": (
                        "<h1>Örnek Teklif</h1><table><tr><td>{{quantity_1}}</td>"
                        "<td>{{unit_price_1}}</td><td>{{line_total_1}}</td></tr></table>"
                        "<p>Ara toplam {{subtotal}}</p><p>Vergi {{tax_total}}</p><p>Genel toplam {{total}}</p>"
                    ),
                    "price_lines": [{"quantity": "3", "unit_price": "1234.55"}],
                    "tax_rate_percent": "20",
                },
            }, ensure_ascii=False)
        assert "araç tarafından oluşturuldu ve doğrulandı" in prompt
        assert "ilk yanıtta yalnızca bir render_pdf" not in prompt
        return "Örnek ihale teklifi hazır."

    vm.engine.provider = _ScriptedAssistantProvider(reply)
    try:
        payload = next(e["payload"] for e in service.stream_run(
            "Bna ornek bi ihale teklifi hazrla",
        ) if e["type"] == "done")
        assert payload["status"] == "completed", payload["warnings"]
        with pymupdf.open(payload["pdf_export"]["file_path"]) as doc:
            text = doc[0].get_text()
        assert "3.703,65" in text and "740,73" in text and "4.444,38" in text
        assert "{{" not in text
    finally:
        vm.close()


def test_pdf_price_fields_reject_missing_input_and_deliver_locale_formats():
    from services.pdf_export_service import apply_pdf_price_fields

    rows = [{"quantity": "2", "unit_price": "500.005"}]
    html = "{{quantity_1}} / {{unit_price_1}} / {{line_total_1}} / {{total}}"
    assert apply_pdf_price_fields(html, rows, number_locale="en") == "2 / 500.005 / 1,000.01 / 1,000.01"
    with pytest.raises(ValueError, match="line_total_1"):
        apply_pdf_price_fields(html.replace("{{line_total_1}}", "0.00"), rows)
    with pytest.raises(ValueError, match="price_lines"):
        apply_pdf_price_fields(html)


@pytest.mark.parametrize(
    ("question", "model_output", "expected_status", "answer"),
    [
        ("Ne işe yarıyorsun?", "Arşivde arama yapabilir ve belgeleri özetleyebilirim.", "completed", "belgeleri özetleyebilirim"),
        (
            "Bana belge hazırla",
            json.dumps({"tool": "ask_clarification", "args": {"prompt": "Ne tür bir belge hazırlayayım?"}}),
            "needs_clarification",
            "Ne tür bir belge hazırlayayım?",
        ),
    ],
)
def test_first_model_turn_can_answer_or_ask_without_producing_file(tmp_path, question, model_output, expected_status, answer):
    _, vm, _ = _build_temp_app(tmp_path)
    provider = _ScriptedAssistantProvider(lambda *_: model_output)
    vm.engine.provider = provider
    try:
        service = vm.query_vm.assistant_service
        payload = next(e["payload"] for e in service.stream_run(question) if e["type"] == "done")
        assert payload["status"] == expected_status, payload
        assert answer in payload["answer_text"]
        assert not payload["file_exports"]
        assert len(provider.prompts) == 1
    finally:
        vm.close()


def test_model_cannot_replace_an_explicit_archive_request_with_an_independent_pdf(tmp_path, monkeypatch):
    _, vm, _ = _build_temp_app(tmp_path)
    service = vm.query_vm.assistant_service

    def unexpected(*args, **kwargs):
        pytest.fail("An archive-based request was sent to the standalone renderer")

    monkeypatch.setattr(service.python_executor, "execute", unexpected)

    def reply(prompt, call):
        if call == 1:
            assert "Özgün bir PDF üretir" not in prompt
            return json.dumps({"tool": "render_pdf", "args": {"html": "<h1>Kaynak kullanılmadı</h1>"}})
        assert "bağımsız PDF üretimine uygun değil" in prompt
        return "Talepte adı geçen arşiv belgesini belirtir misiniz?"

    vm.engine.provider = _ScriptedAssistantProvider(reply)
    try:
        payload = next(e["payload"] for e in service.stream_run(
            "Arşivdeki teklif mektubunu esas al; belge hazırla."
        ) if e["type"] == "done")
        assert not payload["file_exports"]
    finally:
        vm.close()
