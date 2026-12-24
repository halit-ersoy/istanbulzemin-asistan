"""Ekli çalışma kitabı formül inceleme yönlendirmesi ve coğrafi konum muafiyeti regresyon testleri."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Iterator

import pytest

from models.catalog_model import CatalogModel
from models.schemas import SecurityPolicy
from services.answer_validation import verify_question_grounding
from services.general_assistant_service import GeneralAssistantService
from services.pdf_export_service import PdfExportService
from services.python_executor_service import PythonExecutorService
from services.workbook_edit_service import OLE2_MAGIC, WorkbookEditService


class _DummyEngine:
    def __init__(self, catalog: CatalogModel, provider: Any) -> None:
        self.catalog = catalog
        self.provider = provider
        self.security_policy = SecurityPolicy(
            allow_cloud_for_internal=False,
            allow_cloud_for_confidential=False,
        )


class _ScriptedProvider:
    ollama_model = "qwen3:8b"
    gemini_model = "gemini-4-hydrogen"

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.prompts: list[str] = []

    def get_think_enabled(self) -> bool:
        return False

    def cloud_readiness(self) -> dict[str, Any]:
        return {"ready": True, "model": self.gemini_model}

    @staticmethod
    def _strip_thinking_trace(text: str) -> str:
        return (text or "").strip()

    def stream_ollama_api(self, prompt: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
        self.prompts.append(prompt)
        out = self._handler(prompt, len(self.prompts))
        if isinstance(out, dict):
            yield out
        elif out:
            yield {"type": "token", "delta": str(out)}

    stream_gemini_api = stream_ollama_api


def _build_assistant(
    tmp_path: Path,
    provider: Any,
    *,
    db_name: str = "wb_inspect_grounding.db",
) -> GeneralAssistantService:
    catalog = CatalogModel(tmp_path / db_name)
    pdf_export = PdfExportService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
    )
    python_executor = PythonExecutorService(
        export_dir=pdf_export.export_dir,
        desktop_dir=pdf_export.desktop_dir,
        work_root=tmp_path / "py_runs",
    )
    engine = _DummyEngine(catalog=catalog, provider=provider)
    return GeneralAssistantService(
        engine=engine,  # type: ignore[arg-type]
        pdf_export=pdf_export,
        python_executor=python_executor,
    )


def test_verify_question_grounding_exempts_uploaded_doc_and_formula_nerede_from_geo_location() -> None:
    wb_evidence = [
        {
            "source_type": "attached",
            "attachment_id": "att_xls",
            "file_name": "Mazot_Rapor.xls",
            "text": "Çalışma Kitabı İncelemesi (Mazot_Rapor.xls):\nSatır 9: J9: =+H9*I9 (=2500)",
        }
    ]
    ans = "Rapor sayfasında J9 hücresinde `=+H9*I9` formülü incelendi; formül hatası bulunmamaktadır."

    # 1) edit_uploaded_workbook çalıştırılan ekli belge inceleme turunda 'nerede' coğrafi konum sayılmamalı
    res_tool = verify_question_grounding(
        "Bu dosyadaki formül hatası nerede, formülleri incele",
        ans,
        wb_evidence,
        knowledge_type="archive",
        executed_tools=["edit_uploaded_workbook"],
    )
    assert res_tool["all_verified"] is True, res_tool
    assert res_tool["unverified_targets"] == []
    assert res_tool["location_mismatches"] == []

    # 2) Doğrudan dosya/hücre/formül bağlamında araç listesi verilmeden çağrılsa bile coğrafi konum hedefi oluşmamalı
    for formula_q in (
        "Bu dosyadaki formül hatası nerede, formülleri incele",
        "Rapor sayfasındaki formül hatası nerede?",
        "J9 hücresindeki formül nerede?",
    ):
        res_direct = verify_question_grounding(
            formula_q,
            ans,
            wb_evidence,
            knowledge_type="archive",
            executed_tools=[],
        )
        assert res_direct["all_verified"] is True, (formula_q, res_direct)
        assert res_direct["unverified_targets"] == []
        assert res_direct["location_mismatches"] == []

    # 3) Gerçek coğrafi konum soruları hâlâ konum kanıtı gerektirmeli
    res_geo = verify_question_grounding(
        "Bursa Çınar Müzesi nerede?",
        "Bursa Çınar Müzesi şehir merkezindedir.",
        [
            {
                "source_type": "web",
                "file_name": "Bursa Çınar Müzesi",
                "text": "Bursa Çınar Müzesi sergisi ziyaretçilere açıldı.",
            }
        ],
        knowledge_type="web",
        executed_tools=["web_search"],
    )
    assert res_geo["all_verified"] is False


def test_formula_inspect_intent_separation_and_completed_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xls_file = tmp_path / "Mazot_Rapor.xls"
    xls_file.write_bytes(OLE2_MAGIC + b"\x00" * 512)
    wb_state = {
        "active_attachment": {
            "attachment_id": "att_xls",
            "file_name": "Mazot_Rapor.xls",
            "extension": ".xls",
            "stored_path": str(xls_file),
        },
        "edit_context": {},
    }

    assistant_probe = _build_assistant(tmp_path, _ScriptedProvider(lambda _p, _n: "Tamam"))

    # Salt inceleme sorularında düzenleme bayrağı False, formül inceleme bayrağı True dönmeli
    for inspect_q in (
        "Bu dosyadaki formül hatası nerede, formülleri incele",
        "Rapor sayfasındaki formülü kontrol et",
        "Mazot_Rapor.xls dosyasındaki formüllere bak",
        "J9 hücresindeki formül nedir, göster",
        "Formülleri listele",
    ):
        assert assistant_probe._is_workbook_edit_turn(inspect_q, wb_state) is False, inspect_q
        assert assistant_probe._is_workbook_formula_inspect_turn(inspect_q, wb_state) is True, inspect_q

    # Gerçek düzenleme isteklerinde düzenleme bayrağı True kalmalı
    for edit_q in (
        "Rapor sayfasındaki formülü düzelt",
        "Rapor sayfasındaki formülleri 4188. satıra kadar uzat",
        "Formül hatasını giderir misiniz",
        "J9 hücresine =+H9*I9 formülünü yaz",
    ):
        assert assistant_probe._is_workbook_edit_turn(edit_q, wb_state) is True, edit_q

    # E2E: salt formül inceleme sorusunda run_python red nedeni workbook_formula_inspect_requires_edit_uploaded_workbook
    # ve inspect sonrası nihai durum completed olmalı
    def _inspect_provider(prompt: str, step_n: int) -> str:
        if step_n == 1:
            return json.dumps({"tool": "run_python", "args": {"code": "print('xlrd')"}}, ensure_ascii=False)
        if step_n == 2:
            assert 'edit_uploaded_workbook(operation="inspect")' in prompt
            return json.dumps(
                {"tool": "edit_uploaded_workbook", "args": {"operation": "inspect", "sheet_name": "Rapor"}},
                ensure_ascii=False,
            )
        return "Formül incelemesi `edit_uploaded_workbook(operation='inspect')` ile tamamlandı."

    def _com_runner(payload: dict[str, Any]) -> dict[str, Any]:
        assert payload["action"] == "inspect"
        return {
            "ok": True,
            "snapshot": {
                "file_format": 56,
                "has_vb_project": False,
                "sheet_count": 1,
                "sheets": [{"name": "Rapor", "visible": True, "shapes_count": 0}],
                "focus_sheet": {
                    "sheet_name": "Rapor",
                    "band_rows": [
                        {
                            "row": 9,
                            "non_empty": [
                                {
                                    "address": "J9",
                                    "cell": "J9",
                                    "column": "J",
                                    "has_formula": True,
                                    "formula": "=+H9*I9",
                                    "r1c1": "=RC[-2]*RC[-1]",
                                    "text": "2500",
                                }
                            ],
                        }
                    ],
                },
            },
        }

    assistant_e2e = _build_assistant(
        tmp_path,
        _ScriptedProvider(_inspect_provider),
        db_name="inspect_e2e.db",
    )
    assistant_e2e.workbook_editor = WorkbookEditService(com_runner=_com_runner)
    res = assistant_e2e.run(
        question="Bu dosyadaki formül hatası nerede, formülleri incele",
        allow_archive_search=False,
        allow_web_search=False,
        attachments=[
            {
                "attachment_id": "att_xls",
                "file_name": "Mazot_Rapor.xls",
                "extension": ".xls",
                "stored_path": str(xls_file),
            }
        ],
    )
    assert res["status"] == "completed", res
    rej_calls = res["coverage"]["execution_plan"]["rejected_tool_calls"]
    assert any(
        r.get("tool") == "run_python"
        and r.get("reason") == "workbook_formula_inspect_requires_edit_uploaded_workbook"
        for r in rej_calls
    ), rej_calls

    # COM olmadığında salt inspect başarısızlığı workbook_edit_failed (düzenleme teslim hatası) olarak işaretlenmemeli
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    def _unavail_inspect_provider(_prompt: str, step_n: int) -> str:
        if step_n == 1:
            return json.dumps(
                {"tool": "edit_uploaded_workbook", "args": {"operation": "inspect", "sheet_name": "Rapor"}},
                ensure_ascii=False,
            )
        return "Bu ortamda formül katmanı okunamadığı için hücre formülleri incelenemedi."

    assistant_unavail = _build_assistant(
        tmp_path,
        _ScriptedProvider(_unavail_inspect_provider),
        db_name="inspect_unavail.db",
    )
    assistant_unavail.workbook_editor = WorkbookEditService(editor_available=False)
    res_unavail = assistant_unavail.run(
        question="Bu dosyadaki formül hatası nerede, formülleri incele",
        allow_archive_search=False,
        allow_web_search=False,
        attachments=[
            {
                "attachment_id": "att_xls",
                "file_name": "Mazot_Rapor.xls",
                "extension": ".xls",
                "stored_path": str(xls_file),
            }
        ],
    )
    assert "Çalışma Kitabı Teslim Edilemedi" not in res_unavail["answer_text"]
    assert "Düzenleyici Kullanılamıyor" not in res_unavail["answer_text"]
