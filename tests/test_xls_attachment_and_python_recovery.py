"""IZ_ATTACHMENTS_JSON şema tutarlılığı, .xls formül/dip toplam koruması,
kurtarılan run_python hatalarında uyarı temizliği ve ham hata izi sızıntısı önleme testleri.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import types
from pathlib import Path
from typing import Any, Iterator

import openpyxl
import pytest

from models.catalog_model import CatalogModel
from models.schemas import SecurityPolicy
from services.chat_attachment_service import ChatAttachmentService
from services.general_assistant_service import GeneralAssistantService
from services.pdf_export_service import PdfExportService
from services.python_executor_service import PythonExecutorService
from services.workbook_edit_service import (
    OLE2_MAGIC,
    WorkbookEditService,
    WorkbookEditorUnavailableError,
)


class _DummyEngine:
    def __init__(self, catalog: CatalogModel, provider: Any, *, allow_cloud: bool = False) -> None:
        self.catalog = catalog
        self.provider = provider
        self.security_policy = SecurityPolicy(
            allow_cloud_for_internal=allow_cloud,
            allow_cloud_for_confidential=allow_cloud,
        )


class _ScriptedAssistantProvider:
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
    db_name: str = "test_xls_py.db",
    allow_cloud: bool = False,
) -> tuple[CatalogModel, GeneralAssistantService]:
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
    engine = _DummyEngine(catalog=catalog, provider=provider, allow_cloud=allow_cloud)
    assistant = GeneralAssistantService(
        engine=engine,  # type: ignore[arg-type]
        pdf_export=pdf_export,
        python_executor=python_executor,
    )
    return catalog, assistant


_LEAK_PATTERNS = [
    re.compile(r"Traceback\s*\(most recent call last\)", re.IGNORECASE),
    re.compile(r"\bKeyError\s*:"),
    re.compile(r"\bNameError\s*:"),
    re.compile(r"\bSyntaxError\s*:"),
    re.compile(r"\bRuntimeError\b"),
    re.compile(r"\bscript_execution\b"),
    re.compile(r"[A-Za-z]:\\[^\s]+agent_script\.py", re.IGNORECASE),
    re.compile(r"\bagent_script\.py\b"),
]


def _assert_no_raw_leak(text: str) -> None:
    for pat in _LEAK_PATTERNS:
        assert not pat.search(text or ""), f"Kullanıcıya ham hata izi sızdı ({pat.pattern}): {text!r}"


# ============================================================================
# 1. EK DOSYA ŞEMASI TUTARLILIĞI (IZ_ATTACHMENTS_JSON & PROMPT TEK KAYNAK)
# ============================================================================
def test_iz_attachments_json_schema_consistency_and_path_only_input(tmp_path: Path) -> None:
    sample_csv = tmp_path / "mazot_ozet.csv"
    sample_csv.write_text("tarih,tutar\n2026-12-01,1500\n", encoding="utf-8")

    # Eski kodda build_runtime_attachment_manifest yok; yeni kodda tüm 8 alan + mutlak yol üretilmeli
    manifest = ChatAttachmentService.build_runtime_attachment_manifest(
        [
            {
                "attachment_id": "att_path_only",
                "file_name": "mazot_ozet.csv",
                "path": str(sample_csv),
                "sha256": "abc123",
                "size_bytes": 28,
            },
            {
                "id": "att_filepath_only",
                "file_path": str(sample_csv),
            },
            {
                "attachment_id": "att_stored_only",
                "stored_path": str(sample_csv),
            },
        ]
    )
    assert len(manifest) == 3
    expected_keys = {
        "attachment_id",
        "file_name",
        "extension",
        "stored_path",
        "path",
        "file_path",
        "sha256",
        "size_bytes",
    }
    for entry in manifest:
        assert set(entry.keys()) == expected_keys
        assert entry["stored_path"] == entry["path"] == entry["file_path"]
        assert os.path.isabs(entry["path"])
        assert entry["extension"] == ".csv"

    # İstemdeki IZ_ATTACHMENTS_JSON alan listesi çalışma zamanı şemasıyla tek kaynaktan eşleşmeli
    _, assistant = _build_assistant(tmp_path, _ScriptedAssistantProvider(lambda _p, _n: "Tamam"))
    prompt = assistant._build_agent_prompt(
        question="Ekli csv dosyasını incele",
        history=[],
        allow_web_search=False,
        allow_archive_search=False,
        attachments=[{"attachment_id": "att_1", "file_name": "mazot_ozet.csv", "stored_path": str(sample_csv)}],
    )
    for field_name in expected_keys:
        assert f"`{field_name}`" in prompt, f"İstemde IZ_ATTACHMENTS_JSON alanı eksik: {field_name}"

    # Uçtan uca run_python çağrısı: stored_path yerine yalnız `path` içeren ek sessizce elenmemeli
    def _provider_fn(p: str, step_n: int) -> str:
        if step_n == 1:
            code = (
                "import json, os\n"
                "atts = json.loads(os.environ['IZ_ATTACHMENTS_JSON'])\n"
                "assert len(atts) == 1\n"
                "a = atts[0]\n"
                "assert a['path'] == a['stored_path'] == a['file_path']\n"
                "assert os.path.isabs(a['path']) and os.path.isfile(a['path'])\n"
                "print('SCHEMA_OK:', a['file_name'])\n"
            )
            return json.dumps({"tool": "run_python", "args": {"code": code}}, ensure_ascii=False)
        assert "SCHEMA_OK: mazot_ozet.csv" in p
        return "Ekli CSV dosyası tutarlı şema ile incelendi."

    _, assistant_e2e = _build_assistant(tmp_path, _ScriptedAssistantProvider(_provider_fn), db_name="e2e_att.db")
    res = assistant_e2e.run(
        question="Ekli CSV dosyasını analiz et",
        allow_archive_search=False,
        allow_web_search=False,
        attachments=[
            {
                "attachment_id": "att_only_path",
                "file_name": "mazot_ozet.csv",
                "extension": ".csv",
                "path": str(sample_csv),
                "sha256": "deadbeef",
                "size_bytes": sample_csv.stat().st_size,
            }
        ],
    )
    assert res["status"] == "completed", res
    assert res["executed_scripts"][0]["ok"] is True
    assert "SCHEMA_OK: mazot_ozet.csv" in res["executed_scripts"][0]["stdout"]


# ============================================================================
# 2. .XLS FORMÜL İNCELEME YÖNLENDİRMESİ, COM-YOK SINIRLAMA VE DİP TOPLAM KORUMASI
# ============================================================================
def test_xls_formula_inspection_routing_readonly_fallback_and_preview_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xls_file = tmp_path / "Mazot_Rapor.xls"
    xls_file.write_bytes(OLE2_MAGIC + b"\x00" * 512)

    # 2A. Prompt talimatları: xlrd formül kısıtı + inspect yönlendirmesi + dip toplam hariç tutma
    _, assistant = _build_assistant(tmp_path, _ScriptedAssistantProvider(lambda _p, _n: "Tamam"))
    prompt = assistant._build_agent_prompt(
        question="Rapor sayfasındaki formülü kontrol et",
        history=[],
        allow_web_search=False,
        allow_archive_search=False,
        attachments=[
            {
                "attachment_id": "att_xls",
                "file_name": "Mazot_Rapor.xls",
                "extension": ".xls",
                "stored_path": str(xls_file),
            }
        ],
    )
    assert "xlrd" in prompt
    assert 'edit_uploaded_workbook(operation="inspect")' in prompt
    assert "dip toplam" in prompt.lower()

    # 2B. Formül inceleme sorusunda (düzenleme istemese bile) run_python reddedilip inspect'e yönlendirilmeli
    def _formula_inspect_provider(p: str, step_n: int) -> str:
        if step_n == 1:
            return json.dumps(
                {"tool": "run_python", "args": {"code": "print('try xlrd')"}},
                ensure_ascii=False,
            )
        if step_n == 2:
            assert 'edit_uploaded_workbook(operation="inspect")' in p
            return json.dumps(
                {"tool": "edit_uploaded_workbook", "args": {"operation": "inspect", "sheet_name": "Rapor"}},
                ensure_ascii=False,
            )
        return "Formül incelemesi `edit_uploaded_workbook(operation='inspect')` ile yapıldı."

    def _com_inspect_runner(payload: dict[str, Any]) -> dict[str, Any]:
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

    _, assistant_inspect = _build_assistant(
        tmp_path,
        _ScriptedAssistantProvider(_formula_inspect_provider),
        db_name="inspect_route.db",
    )
    assistant_inspect.workbook_editor = WorkbookEditService(com_runner=_com_inspect_runner)
    res_inspect = assistant_inspect.run(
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
    assert res_inspect["status"] == "completed", res_inspect
    rej_calls = res_inspect["coverage"]["execution_plan"]["rejected_tool_calls"]
    assert any(r.get("tool") == "run_python" for r in rej_calls)
    assert res_inspect["executed_scripts"] == []

    # 2C. COM yok + yedek salt-okunur denetleyici yok -> sessizce "formül yok" demeden açık sınırlama bildirmeli
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    no_com_editor = WorkbookEditService(editor_available=False)
    with pytest.raises(WorkbookEditorUnavailableError) as exc_info:
        no_com_editor.inspect_workbook(xls_file, focus_sheet="Rapor")
    err_low = str(exc_info.value).lower()
    assert "formül katmanı okunamadı" in err_low
    assert "xlrd" in err_low

    # 2D. COM yok ama salt-okunur dönüştürme yedeği (ör. soffice -> openpyxl/OOXML) mevcutsa formülleri okuyabilmeli
    xlsx_converted = tmp_path / "converted_ro.xlsx"
    wb_ro = openpyxl.Workbook()
    ws_ro = wb_ro.active
    ws_ro.title = "Rapor"
    ws_ro["H9"] = 100
    ws_ro["I9"] = 25
    ws_ro["J9"] = "=+H9*I9"
    wb_ro.save(xlsx_converted)
    wb_ro.close()

    from services.excel_ooxml_service import inspect_xlsx_ooxml

    ro_editor = WorkbookEditService(
        editor_available=False,
        readonly_xls_inspector=lambda **kw: {
            "snapshot": inspect_xlsx_ooxml(
                xlsx_converted,
                focus_sheet=kw.get("focus_sheet"),
                scan_start_row=kw.get("scan_start_row", 1),
                scan_end_row=kw.get("scan_end_row", 20),
            ),
            "inspection_engine": "soffice_readonly",
        },
    )
    ro_res = ro_editor.inspect_workbook(xls_file, focus_sheet="Rapor", scan_start_row=8, scan_end_row=12)
    assert ro_res.get("readonly_fallback") is True
    ro_row9 = next(r for r in ro_res["snapshot"]["focus_sheet"]["band_rows"] if r["row"] == 9)
    j9 = next(c for c in ro_row9["non_empty"] if c["cell"] == "J9")
    assert j9["has_formula"] is True
    assert j9["formula"] == "=+H9*I9"
    assert j9["r1c1"]

    # 2E. ChatAttachmentService._extract_xls_preview dip toplam ve xlrd formül kısıtını bildirmeli
    fake_rows = [
        ["Tarih", "Açıklama", "Giren Miktar", "Giren Tutar"],
        ["01.12.2026", "Alım 1", "100.0", "4200.0"],
        ["02.12.2026", "Alım 2", "200.0", "8400.0"],
        ["", "GENEL TOPLAM", "300.0", "12600.0"],
    ]

    class _FakeSheet:
        nrows = len(fake_rows)
        ncols = 4

        @staticmethod
        def cell_value(r: int, c: int) -> Any:
            return fake_rows[r][c]

    class _FakeBook:
        @staticmethod
        def sheet_names() -> list[str]:
            return ["Rapor"]

        @staticmethod
        def sheet_by_name(_name: str) -> _FakeSheet:
            return _FakeSheet()

        @staticmethod
        def release_resources() -> None:
            return None

    fake_xlrd = types.ModuleType("xlrd")
    fake_xlrd.open_workbook = lambda *_a, **_kw: _FakeBook()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xlrd", fake_xlrd)

    preview_res = ChatAttachmentService._extract_xls_preview(xls_file, xls_file.read_bytes())
    assert preview_res is not None
    health, summary_txt, sheet_cnt = preview_res
    assert health == "healthy"
    assert sheet_cnt == 1
    assert "xlrd" in summary_txt and "formül" in summary_txt.lower()
    assert "dip toplam" in summary_txt.lower()
    assert "GENEL TOPLAM" in summary_txt


def test_unlabeled_footer_total_row_detection_and_sum_tolerance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Etiketsiz dip toplam satırı (R4203 yapısı) tespit edilmeli ve hariç tutularak hesaplanan toplamlar 1e-2 içinde eşleşmelidir."""
    xls_file = tmp_path / "Mazot_Rapor_Etiketsiz.xls"
    xls_file.write_bytes(OLE2_MAGIC + b"\x00" * 512)

    # Gerçek Mazot fifo MiktarliTutarliRapor.xls Rapor sayfası düzeni:
    # Etiketsiz dip toplam satırında ilk sütunlar boştur; toplamlar sayısal sütunlarda yer alır.
    rows = [
        ["Tarih", "Plaka", "Açıklama", "Birim", "Giren Miktar", "Birim Fiyat", "Giren Tutar", "Çıkan Miktar", "Kalan", "Çıkan Tutar"],
        ["01.12.2026", "34AA001", "Alım 1", "LT", 320007.0, 42.10, 13472294.70, 248175.06, 71831.94, 10115626.73],
        ["02.12.2026", "34BB002", "Alım 2", "LT", 260000.0, 42.20451969, 10973175.12, 300000.0, -40000.0, 12240000.0],
        ["", "", "", "", 580007.0, "", 24445469.82, 548175.06, "", 22355626.73],
    ]

    class _FakeUnlabeledSheet:
        nrows = len(rows)
        ncols = len(rows[0])

        @staticmethod
        def cell_value(r: int, c: int) -> Any:
            return rows[r][c]

    class _FakeUnlabeledBook:
        @staticmethod
        def sheet_names() -> list[str]:
            return ["Rapor"]

        @staticmethod
        def sheet_by_name(_name: str) -> _FakeUnlabeledSheet:
            return _FakeUnlabeledSheet()

        @staticmethod
        def release_resources() -> None:
            return None

    fake_xlrd = types.ModuleType("xlrd")
    fake_xlrd.open_workbook = lambda *_a, **_kw: _FakeUnlabeledBook()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xlrd", fake_xlrd)

    preview_res = ChatAttachmentService._extract_xls_preview(xls_file, xls_file.read_bytes())
    assert preview_res is not None
    health, summary_txt, sheet_cnt = preview_res
    assert health == "healthy"
    assert sheet_cnt == 1
    assert "dip toplam" in summary_txt.lower()
    assert "satır=4 (0-tabanlı=3)" in summary_txt
    assert "580007.0" in summary_txt
    assert "24445469.82" in summary_txt

    # Önizlemeden alınan 0-tabanlı dip toplam satırı hariç tutularak hesaplanan toplamlar 1e-2 içinde eşleşmeli
    m_footer = re.search(r"0-tabanlı=(\d+)", summary_txt)
    assert m_footer is not None
    footer_idx = int(m_footer.group(1))
    assert footer_idx == 3

    giren_miktar = sum(float(rows[r][4]) for r in range(1, len(rows)) if r != footer_idx)
    giren_tutar = sum(float(rows[r][6]) for r in range(1, len(rows)) if r != footer_idx)
    cikan_miktar = sum(float(rows[r][7]) for r in range(1, len(rows)) if r != footer_idx)
    cikan_tutar = sum(float(rows[r][9]) for r in range(1, len(rows)) if r != footer_idx)

    assert abs(giren_miktar - float(rows[footer_idx][4])) <= 1e-2
    assert abs(giren_tutar - float(rows[footer_idx][6])) <= 1e-2
    assert abs(cikan_miktar - float(rows[footer_idx][7])) <= 1e-2
    assert abs(cikan_tutar - float(rows[footer_idx][9])) <= 1e-2


# ============================================================================
# 3. KURTARILAN run_python HATALARININ UYARI/DURUM KİRLİLİĞİNİ ÖNLEMESİ
# ============================================================================
def test_recovered_run_python_without_outputs_clears_transient_warnings_and_preserves_partial(
    tmp_path: Path,
) -> None:
    data_csv = tmp_path / "mazot.csv"
    data_csv.write_text("miktar,tutar\n580007,24445469.82\n", encoding="utf-8")
    att_dict = {
        "attachment_id": "att_mazot",
        "file_name": "mazot.csv",
        "extension": ".csv",
        "stored_path": str(data_csv),
        "sha256": "sha_mazot",
        "size_bytes": data_csv.stat().st_size,
        "extracted_text": "Giren Miktar: 580007.0 | Giren Tutar: 24445469.82",
    }

    # 3A. Dosya üretimsiz analiz kurtarması -> completed, warnings boş, task_registry produce completed
    def _analysis_recovery_handler(p: str, step_n: int) -> str:
        if step_n == 1:
            return json.dumps(
                {"tool": "run_python", "args": {"code": "print(cikan_tutar_toplam)"}},
                ensure_ascii=False,
            )
        if step_n == 2:
            return json.dumps(
                {
                    "tool": "run_python",
                    "args": {"code": "print('Giren Miktar: 580007.0 | Giren Tutar: 24445469.82')"},
                },
                ensure_ascii=False,
            )
        assert "580007.0" in p
        return "Analiz tamamlandı: Giren Miktar 580007.0 ve Giren Tutar 24445469.82 olarak doğrulandı."

    catalog_a, assistant_a = _build_assistant(
        tmp_path,
        _ScriptedAssistantProvider(_analysis_recovery_handler),
        db_name="rec_analysis.db",
    )
    res_a = assistant_a.run(
        question="Ekli dosyadaki giren miktar ve tutar toplamını hesapla",
        allow_archive_search=False,
        allow_web_search=False,
        attachments=[att_dict],
    )
    assert res_a["status"] == "completed", res_a
    assert res_a["coverage"]["validation_rejected"] is False
    assert res_a["warnings"] == []
    assert res_a["coverage"]["response_sections"]["scope_and_gaps"]["warnings"] == []
    _assert_no_raw_leak(res_a["answer_text"])

    task_a = assistant_a.task_registry.get_task(res_a["task_id"])
    assert task_a is not None
    assert task_a["status"] == "completed"
    assert task_a["error_message"] is None
    produce_step_a = next(s for s in task_a["steps"] if s["step_name"] == "produce")
    assert produce_step_a["status"] == "completed"
    assert produce_step_a["error_message"] is None

    # 3B. Grup 44 regresyonu: KeyError -> ok=True analiz (dosya üretimsiz) -> MALFORMED_FUNCTION_CALL
    def _group44_handler(p: str, step_n: int) -> Any:
        if step_n == 1:
            return json.dumps(
                {"tool": "run_python", "args": {"code": "d = {}; print(d['missing_key'])"}},
                ensure_ascii=False,
            )
        if step_n == 2:
            return json.dumps(
                {
                    "tool": "run_python",
                    "args": {
                        "code": "print('DOGRULANAN_OZET: Giren Miktar=580007.0, Giren Tutar=24445469.82')"
                    },
                },
                ensure_ascii=False,
            )
        return {
            "type": "error",
            "message": "MALFORMED_FUNCTION_CALL",
            "finish_reason": "MALFORMED_FUNCTION_CALL",
        }

    catalog_b, assistant_b = _build_assistant(
        tmp_path,
        _ScriptedAssistantProvider(_group44_handler),
        db_name="rec_group44.db",
        allow_cloud=True,
    )
    res_b = assistant_b.run(
        question="Bu belgeyi analiz et ve özetle",
        prefer_cloud=True,
        allow_archive_search=False,
        allow_web_search=False,
        attachments=[att_dict],
    )
    assert res_b["status"] == "partial", res_b
    assert res_b["coverage"]["validation_rejected"] is False
    for warn_item in [
        *res_b["warnings"],
        *res_b["coverage"]["response_sections"]["scope_and_gaps"]["warnings"],
    ]:
        _assert_no_raw_leak(warn_item)
        assert "missing_key" not in warn_item
        assert "alan ya da satır yapısıyla" not in warn_item.lower()
        assert "kısmi dosyalar yayımlanmadı" not in warn_item.lower()
    assert "Doğrulanan Python Analiz Çıktıları" in res_b["answer_text"]
    assert "580007.0" in res_b["answer_text"]
    assert "Hata Tanısı" not in res_b["answer_text"]
    _assert_no_raw_leak(res_b["answer_text"])

    task_b = assistant_b.task_registry.get_task(res_b["task_id"])
    assert task_b is not None
    assert task_b["status"] == "partial"
    assert task_b["error_message"] is None
    produce_step_b = next(s for s in task_b["steps"] if s["step_name"] == "produce")
    assert produce_step_b["status"] == "completed"
    assert produce_step_b["error_message"] is None


# ============================================================================
# 4. HAM PYTHON HATA İZİ SIZINTISININ ENGELLENMESİ
# ============================================================================
def test_unrecovered_run_python_failure_hides_raw_trace_and_keeps_internal_diagnosis(
    tmp_path: Path,
) -> None:
    def _failing_handler(p: str, step_n: int) -> str:
        if step_n == 1:
            return json.dumps(
                {"tool": "run_python", "args": {"code": "atts = [{}]\nprint(atts[0]['path'])"}},
                ensure_ascii=False,
            )
        return ""

    _, assistant = _build_assistant(
        tmp_path,
        _ScriptedAssistantProvider(_failing_handler),
        db_name="raw_leak_guard.db",
    )
    res = assistant.run(
        question="Ekli veriyi işleyip rapor üret",
        allow_archive_search=False,
        allow_web_search=False,
    )
    assert res["status"] == "failed", res
    assert res["coverage"]["verified"] is False
    assert res["coverage"]["validation_rejected"] is True

    # Kullanıcı yanıtında ve uyarılarında ham traceback / exception / internal step / dosya yolu olmamalı
    _assert_no_raw_leak(res["answer_text"])
    for w in res["warnings"]:
        _assert_no_raw_leak(w)
    for w in res["coverage"]["response_sections"]["scope_and_gaps"]["warnings"]:
        _assert_no_raw_leak(w)

    # Dahili teknik tanı executed_scripts, technical_details ve manifest.json içinde eksiksiz korunmalı
    assert len(res["executed_scripts"]) == 1
    sc = res["executed_scripts"][0]
    assert sc["ok"] is False
    diag = sc["failure_diagnosis"]
    assert diag["failed_step"] == "script_execution"
    assert diag["error_type"] == "KeyError"
    assert "KeyError" in diag["technical_reason"]
    assert diag.get("stderr")
    assert diag.get("user_message")
    _assert_no_raw_leak(diag["user_message"])

    manifest_path = Path(sc["manifest_path"])
    assert manifest_path.is_file()
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_data["failure_diagnosis"]["error_type"] == "KeyError"
    assert manifest_data["failure_diagnosis"]["failed_step"] == "script_execution"
    assert "technical_details" in res["coverage"]
