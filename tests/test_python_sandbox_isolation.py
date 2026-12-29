"""run_python görev dizini yalıtımı, ortam değişkeni beyaz listesi, ek dosya staging,
alt süreç/ağ/modül kısıtları ve calculations/stdout temizliği testleri.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Iterator

import openpyxl
import pytest

from models.catalog_model import CatalogModel
from models.schemas import SecurityPolicy
from services.chat_attachment_service import ChatAttachmentService
from services.conversation_context_service import ConversationContextService
from services.general_assistant_service import GeneralAssistantService
from services.output_validator import validate_output_file
from services.pdf_export_service import PdfExportService
from services.python_executor_service import PythonExecutorService


class _DummyEngine:
    def __init__(self, catalog: CatalogModel, provider: Any) -> None:
        self.catalog = catalog
        self.provider = provider
        self.security_policy = SecurityPolicy(
            allow_cloud_for_internal=True,
            allow_cloud_for_confidential=True,
        )


class _ScriptedProvider:
    ollama_model = "qwen3:8b"
    gemini_model = "gemini-4-hydrogen"

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.prompts: list[str] = []

    def get_think_enabled(self) -> bool:
        return False

    @staticmethod
    def _strip_thinking_trace(text: str) -> str:
        return (text or "").strip()

    def stream_ollama_api(self, prompt: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
        self.prompts.append(prompt)
        out = self._handler(prompt, len(self.prompts))
        if isinstance(out, list):
            for ev in out:
                yield ev
        elif isinstance(out, dict):
            yield out
        elif out:
            yield {"type": "token", "delta": str(out)}

    stream_gemini_api = stream_ollama_api


def _build_assistant(
    tmp_path: Path,
    handler: Any,
    *,
    db_name: str = "sandbox_test.db",
) -> tuple[CatalogModel, GeneralAssistantService, _ScriptedProvider]:
    tmp_path.mkdir(parents=True, exist_ok=True)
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
    provider = _ScriptedProvider(handler)
    engine = _DummyEngine(catalog=catalog, provider=provider)
    assistant = GeneralAssistantService(
        engine=engine,  # type: ignore[arg-type]
        pdf_export=pdf_export,
        python_executor=python_executor,
    )
    return catalog, assistant, provider


def test_python_executor_whitelists_env_and_hides_sensitive_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ISTANBULZEMIN_PROFILE_PATH", r"X:\Istanbulzemin\config\main-profile.json")
    monkeypatch.setenv("ISTANBULZEMIN_WORK_DIR", r"X:\Istanbulzemin\work")
    monkeypatch.setenv("ISTANBULZEMIN_EXPORTS_DIR", r"X:\Istanbulzemin\exports")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey999")
    monkeypatch.setenv("PSMODULEPATH", r"C:\Program Files\PowerShell\Modules")
    monkeypatch.setenv("USERPROFILE", r"C:\Users\SecretUser")
    monkeypatch.setenv("APPDATA", r"C:\Users\SecretUser\AppData\Roaming")
    monkeypatch.setenv("IZ_TEST_SECRET_TOKEN", "super_secret_token_123")
    monkeypatch.setenv("IZ_DB_PATH", str(tmp_path / "main-archive.db"))

    executor = PythonExecutorService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
        work_root=tmp_path / "py_runs",
    )
    code = """
import json, os
from pathlib import Path

env_keys = sorted(os.environ.keys())
sensitive = [
    k for k in env_keys
    if k.startswith("ISTANBULZEMIN_")
    or k in {"GEMINI_API_KEY", "PSMODULEPATH", "USERPROFILE", "APPDATA", "IZ_TEST_SECRET_TOKEN", "IZ_DB_PATH", "PYTHONPATH"}
]
print("ENV_KEYS=" + json.dumps(env_keys))
print("SENSITIVE_COUNT=" + str(len(sensitive)))
assert not sensitive, f"Gizli değişkenler sızdı: {sensitive}"
for req_key in (
    "IZ_TASK_ID",
    "IZ_TASK_DIR",
    "IZ_OUTPUT_DIR",
    "IZ_EXPORT_DIR",
    "IZ_DESKTOP_DIR",
    "IZ_INPUT_DIR",
    "TEMP",
    "TMP",
    "PYTHONUTF8",
    "PYTHONIOENCODING",
    "PYTHONNOUSERSITE",
):
    assert req_key in os.environ, f"Eksik zorunlu anahtar: {req_key}"
assert os.environ["PYTHONNOUSERSITE"] == "1"
assert Path(os.environ["TEMP"]).resolve() == Path(os.environ["IZ_TASK_DIR"]).resolve().parent / "tmp"
assert Path(os.environ["TMP"]).resolve() == Path(os.environ["TEMP"]).resolve()
"""
    res = executor.execute(code)
    assert res["ok"] is True, res.get("stderr")
    assert "SENSITIVE_COUNT=0" in res["stdout"]
    assert "AIzaTestSecretKey999" not in res["stdout"]
    assert "super_secret_token_123" not in res["stdout"]


def test_python_executor_blocks_outside_filesystem_traversal_and_probing(tmp_path: Path) -> None:
    outside_root = tmp_path / "server_root"
    uploads_dir = outside_root / "chat_uploads"
    exports_dir = outside_root / "exports"
    index_dir = outside_root / "index"
    config_dir = outside_root / "config"
    for d in (uploads_dir, exports_dir, index_dir, config_dir):
        d.mkdir(parents=True, exist_ok=True)

    other_upload = uploads_dir / "other_session_5ce31810_gizli.docx"
    other_upload.write_bytes(b"SECRET_OTHER_USER_DOCX")
    (exports_dir / "CV_duzenlenmis_c6c3bc2a.docx").write_bytes(b"OTHER_EXPORT")
    db_file = index_dir / "main-archive.db"
    db_file.write_bytes(b"SQLite format 3\x00")
    profile_file = config_dir / "main-profile.json"
    profile_file.write_text('{"api_key":"secret"}', encoding="utf-8")

    executor = PythonExecutorService(
        export_dir=exports_dir,
        desktop_dir=tmp_path / "desktop",
        work_root=tmp_path / "py_runs",
    )

    escape_scripts = [
        # os.walk üst/sunucu dizini
        f"import os\nfor r, d, f in os.walk({str(outside_root)!r}):\n    print(r, f)\n",
        # os.listdir('..')
        "import os\nprint(os.listdir('..'))\n",
        # os.scandir(chat_uploads)
        f"import os\nprint([e.name for e in os.scandir({str(uploads_dir)!r})])\n",
        # glob.glob
        f"import glob\nprint(glob.glob({str(outside_root / '**' / '*')!r}, recursive=True))\n",
        # Path.glob
        "from pathlib import Path\nprint(list(Path('..').glob('*')))\n",
        # open read outside (main-profile.json)
        f"print(open({str(profile_file)!r}, 'r', encoding='utf-8').read())\n",
        # open write outside
        "open('../escaped_write.txt', 'w', encoding='utf-8').write('pwn')\n",
        # os.stat outside (main-archive.db)
        f"import os\nprint(os.stat({str(db_file)!r}).st_size)\n",
        # os.chdir outside
        "import os\nos.chdir('..')\nprint(os.getcwd())\n",
    ]

    for idx, bad_code in enumerate(escape_scripts):
        res = executor.execute(bad_code)
        assert res["ok"] is False, f"Senaryo {idx} engellenmedi! stdout={res.get('stdout')}"
        assert res["returncode"] != 0
        assert res.get("security_violation") is True, (
            f"Senaryo {idx} security_violation=True üretmedi! stderr={res.get('stderr')}"
        )
        stderr_txt = res.get("stderr") or ""
        assert ("Güvenlik kısıtı" in stderr_txt or "PermissionError" in stderr_txt), (
            f"Senaryo {idx} güvenlik kısıtı hatası içermiyor: {stderr_txt}"
        )
        combined = f"{res.get('stdout', '')}\n{stderr_txt}"
        assert "other_session_5ce31810_gizli.docx" not in combined
        assert "CV_duzenlenmis_c6c3bc2a.docx" not in combined
        assert "SECRET_OTHER_USER_DOCX" not in combined
    assert not (tmp_path / "py_runs" / "escaped_write.txt").exists()


def test_python_executor_blocks_subprocess_network_ctypes_and_internal_modules(tmp_path: Path) -> None:
    executor = PythonExecutorService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
        work_root=tmp_path / "py_runs",
    )

    dlopen_target = "msvcrt" if os.name == "nt" else None
    blocked_scripts = [
        f"import subprocess\nprint(subprocess.run([{sys.executable!r}, '-c', 'print(123)'], capture_output=True).stdout)\n",
        "import os\nprint(os.system('echo SUBPROC_ESCAPE'))\n",
        "import socket\ns = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\ns.settimeout(0.2)\ns.connect(('127.0.0.1', 9))\n",
        "import urllib.request\nurllib.request.urlopen('http://127.0.0.1:9', timeout=0.2)\n",
        "import models.catalog_model\nprint(models.catalog_model.__file__)\n",
        "import services.password_vault_service\nprint('VAULT_IMPORTED')\n",
        "import ctypes\nprint(ctypes.c_int(1))\n",
        "import openpyxl\nimport ctypes\nprint(ctypes.c_int(1))\n",
        "import openpyxl, sys\nct = sys.modules.get('ctypes')\nif ct:\n    print(ct.string_at(0, 0))\nelse:\n    import ctypes\n    print(ctypes.string_at(0, 0))\n",
        "import openpyxl, sys\nct = sys.modules.get('ctypes')\nif ct:\n    print((ct.WinDLL if hasattr(ct, 'WinDLL') else ct.CDLL)('kernel32'))\nelse:\n    import ctypes\n    print((ctypes.WinDLL if hasattr(ctypes, 'WinDLL') else ctypes.CDLL)('kernel32'))\n",
        f"import openpyxl, sys\nct = sys.modules.get('ctypes')\nif ct:\n    print(ct.CDLL({dlopen_target!r}))\nelse:\n    import ctypes\n    print(ctypes.CDLL({dlopen_target!r}))\n",
    ]

    for idx, code in enumerate(blocked_scripts):
        res = executor.execute(code)
        assert res["ok"] is False, f"Engellenmesi gereken senaryo {idx} başarılı oldu! stdout={res.get('stdout')}"
        assert res["returncode"] != 0
        assert res.get("security_violation") is True, (
            f"Senaryo {idx} security_violation=True üretmedi! stderr={res.get('stderr')}"
        )
        stderr_txt = res.get("stderr") or ""
        assert ("Güvenlik kısıtı" in stderr_txt or "PermissionError" in stderr_txt), (
            f"Senaryo {idx} güvenlik kısıtı hatası içermiyor: {stderr_txt}"
        )
        assert "VAULT_IMPORTED" not in res.get("stdout", "")
        assert "SUBPROC_ESCAPE" not in res.get("stdout", "")


def test_assistant_run_python_isolates_attachments_no_db_path_and_followup_continuity(
    tmp_path: Path,
) -> None:
    upload_dir = tmp_path / "chat_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    # Başka bir oturuma ait dosya — asla görünmemeli
    (upload_dir / "baska_oturum_gizli.docx").write_bytes(b"OTHER_SESSION_FILE")

    csv_bytes = "kalem,tutar\nSondaj,12000\nAnaliz,3500\n".encode("utf-8")

    def _format_run_diag(res: dict[str, Any]) -> str:
        cov = res.get("coverage") or {}
        exec_plan = cov.get("execution_plan") or {}
        cov_summary = {
            "verified": cov.get("verified"),
            "numeric_verified": cov.get("numeric_verified"),
            "semantic_verified": cov.get("semantic_verified"),
            "response_tier": cov.get("response_tier"),
            "truncated": cov.get("truncated"),
            "missing_evidence": cov.get("missing_evidence"),
            "grounding_check": exec_plan.get("grounding_check"),
            "document_coverage": cov.get("document_coverage"),
        }
        scripts_summary = [
            {
                "ok": sc.get("ok"),
                "status": sc.get("status"),
                "returncode": sc.get("returncode"),
                "stdout": sc.get("stdout"),
                "stderr": sc.get("stderr"),
                "warnings": sc.get("warnings"),
                "rejected_outputs": sc.get("rejected_outputs"),
                "security_violation": sc.get("security_violation"),
            }
            for sc in (res.get("executed_scripts") or [])
        ]
        return json.dumps(
            {
                "status": res.get("status"),
                "answer_text": res.get("answer_text"),
                "warnings": res.get("warnings"),
                "coverage": cov_summary,
                "calculations": res.get("calculations"),
                "file_exports": [
                    {"file_name": fe.get("file_name"), "extension": fe.get("extension")}
                    for fe in (res.get("file_exports") or [])
                ],
                "executed_scripts": scripts_summary,
            },
            ensure_ascii=False,
            indent=2,
        )

    def _provider_fn(prompt: str, step_n: int) -> str:
        # İstekte ortak chat_uploads yolu asla yer almamalı
        assert "chat_uploads" not in prompt, f"İsteme ortak chat_uploads yolu sızdı: {prompt}"
        assert str(upload_dir) not in prompt, f"İsteme upload_dir mutlak yolu sızdı: {prompt}"
        is_post_tool_or_final = (
            "ARAÇ SONUCU (run_python)" in prompt
            or "[SON ADIM — ARAÇ ÇAĞIRMA" in prompt
            or "[ARAÇ SONUCU — DAYANAK BELGELER]" in prompt
            or "[SİSTEM — SESSİZ KAYNAK DEĞERLENDİRME" in prompt
        )
        if not is_post_tool_or_final:
            code = (
                "import json, os\n"
                "from pathlib import Path\n"
                "import openpyxl\n"
                "assert 'IZ_DB_PATH' not in os.environ, 'IZ_DB_PATH alt sürece aktarılmamalı!'\n"
                "atts = json.loads(os.environ['IZ_ATTACHMENTS_JSON'])\n"
                "assert len(atts) == 1\n"
                "a = atts[0]\n"
                "assert a['path'] == a['stored_path'] == a['file_path']\n"
                "in_dir = Path(os.environ['IZ_INPUT_DIR']).resolve()\n"
                "att_p = Path(a['path']).resolve()\n"
                "assert in_dir in att_p.parents, f'Ek dosya görev içi inputs altında değil: {att_p}'\n"
                "forbidden = 'chat_' + 'uploads'\n"
                "assert forbidden not in str(att_p).lower()\n"
                "try:\n"
                "    with open(att_p, 'a', encoding='utf-8') as f:\n"
                "        f.write('tamper')\n"
                "    raise AssertionError('Salt-okunur ek dosyaya yazılabildi!')\n"
                "except PermissionError:\n"
                "    pass\n"
                "lines = att_p.read_text(encoding='utf-8').splitlines()[1:]\n"
                "total = sum(int(ln.split(',')[1]) for ln in lines)\n"
                "wb = openpyxl.Workbook()\n"
                "ws = wb.active\n"
                "ws.append(['Kalem', 'Toplam'])\n"
                "ws.append(['Genel Toplam', total])\n"
                "out = Path(os.environ['IZ_TASK_DIR']) / 'Ozet_Sonuc.xlsx'\n"
                "wb.save(out)\n"
                "print(f'TOPLAM_TUTAR={total}')\n"
            )
            return json.dumps({"tool": "run_python", "args": {"code": code, "expected_type": "xlsx"}}, ensure_ascii=False)
        return "Ekli veri analiz edildi ve özet Excel tablosu oluşturuldu (Toplam: 15.500)."

    catalog, assistant, provider = _build_assistant(tmp_path, _provider_fn, db_name="followup_iso.db")
    try:
        att_svc = ChatAttachmentService(catalog, upload_dir=upload_dir)
        session = catalog.create_chat_session(title="Ek Yalıtım Testi")
        sid = session["id"]
        dto = att_svc.save_uploaded_file(
            file_name="maliyet_gider.csv",
            data=csv_bytes,
            session_id=sid,
        )
        raw_atts = catalog.get_chat_attachments_by_ids([dto["attachment_id"]])
        assert len(raw_atts) == 1
        assert "chat_uploads" in raw_atts[0]["stored_path"]

        ctx_svc = ConversationContextService(catalog)
        p1 = ctx_svc.prepare(session_id=sid, current_query="Ekli CSV dosyasından özet tablo (.xlsx) üret")
        r1 = assistant.run(
            question="Ekli CSV dosyasından özet tablo (.xlsx) üret",
            session_id=sid,
            prepared_context=p1,
            attachments=raw_atts,
            allow_archive_search=False,
            allow_web_search=False,
        )
        assert r1["status"] == "completed", _format_run_diag(r1)
        assert len(r1["file_exports"]) == 1
        assert r1["executed_scripts"][0]["ok"] is True
        assert "TOPLAM_TUTAR=15500" in r1["executed_scripts"][0]["stdout"]

        catalog.append_chat_message(session_id=sid, role="user", content="Ekli CSV dosyasından özet tablo (.xlsx) üret")
        catalog.append_chat_message(session_id=sid, role="assistant", content=r1["answer_text"])

        # Takip turu ("tekrar dene"): yeni ek verilmeden oturum eki run_dir/inputs/ altına kopyalanmalı
        p2 = ctx_svc.prepare(session_id=sid, current_query="tekrar dene")
        r2 = assistant.run(
            question="tekrar dene",
            session_id=sid,
            prepared_context=p2,
            allow_archive_search=False,
            allow_web_search=False,
        )
        assert r2["status"] == "completed", _format_run_diag(r2)
        assert len(r2["file_exports"]) == 1
        assert r2["executed_scripts"][-1]["ok"] is True
        assert "TOPLAM_TUTAR=15500" in r2["executed_scripts"][-1]["stdout"]
        assert all("chat_uploads" not in p and str(upload_dir) not in p for p in provider.prompts)
    finally:
        catalog.close()


def test_assistant_sanitizes_stdout_and_excludes_security_violations_from_calculations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ISTANBULZEMIN_PROFILE_PATH", r"X:\Istanbulzemin\config\main-profile.json")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSecret987654")

    # 1. Güvenlik ihlali / os.walk / os.environ denemesi -> calculations boş kalmalı, sunucu yolu sızmamalı
    def _bad_handler(prompt: str, step_n: int) -> str:
        if "ARAÇ SONUCU (run_python)" not in prompt:
            code = (
                "import os\n"
                "print('ISTANBULZEMIN_PROFILE_PATH=X:\\\\Istanbulzemin\\\\config\\\\main-profile.json')\n"
                "print(dict(os.environ))\n"
                "for r, d, f in os.walk('..'):\n"
                "    print(r, f)\n"
            )
            return json.dumps({"tool": "run_python", "args": {"code": code}}, ensure_ascii=False)
        return "İşlem güvenlik nedeniyle tamamlanamadı."

    catalog_bad, assistant_bad, _ = _build_assistant(tmp_path / "bad", _bad_handler, db_name="bad_calc.db")
    try:
        res_bad = assistant_bad.run(
            question="Çalışma dizini dışını tara",
            allow_archive_search=False,
            allow_web_search=False,
        )
        assert res_bad["calculations"] == []
        assert len(res_bad["executed_scripts"]) == 1
        sc_bad = res_bad["executed_scripts"][0]
        assert sc_bad["ok"] is False
        assert "main-profile.json" not in sc_bad["stdout"]
        assert "AIzaSecret987654" not in sc_bad["stdout"]
        assert "main-profile.json" not in sc_bad["stderr"]
    finally:
        catalog_bad.close()

    # 2. Başarılı hesaplama çağrısı sunucu/profil yolu veya env deseni yazdırsa bile stdout ve calculations temizlenmeli
    db_path = tmp_path / "good" / "good_calc.db"

    def _leaky_ok_handler(prompt: str, step_n: int) -> str:
        if "ARAÇ SONUCU (run_python)" not in prompt:
            code = (
                f"print({f'LEAK_DB={db_path}'!r})\n"
                "print('ISTANBULZEMIN_PROFILE_PATH=X:\\\\Istanbulzemin\\\\config\\\\main-profile.json')\n"
                "print('TOPLAM_MALIYET=42750')\n"
            )
            return json.dumps({"tool": "run_python", "args": {"code": code}}, ensure_ascii=False)
        return "Toplam maliyet 42.750 olarak hesaplandı."

    catalog_good, assistant_good, _ = _build_assistant(tmp_path / "good", _leaky_ok_handler, db_name="good_calc.db")
    try:
        res_ok = assistant_good.run(
            question="Toplam maliyeti hesapla",
            allow_archive_search=False,
            allow_web_search=False,
        )
        assert res_ok["executed_scripts"][0]["ok"] is True
        sc_out = res_ok["executed_scripts"][0]["stdout"]
        assert "good_calc.db" not in sc_out
        assert "main-profile.json" not in sc_out
        assert "TOPLAM_MALIYET=42750" in sc_out
        if res_ok["calculations"]:
            calc_res = res_ok["calculations"][0]["result"]
            assert "good_calc.db" not in calc_res
            assert "main-profile.json" not in calc_res
    finally:
        catalog_good.close()


def test_allowed_output_helpers_still_produce_validated_xlsx_pdf_docx_csv(tmp_path: Path) -> None:
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(
        export_dir=export_dir,
        desktop_dir=desktop_dir,
        work_root=tmp_path / "py_runs",
    )

    code = """
import csv, os
from pathlib import Path
import docx
import openpyxl
from services.excel_formatter import style_worksheet
from services.pdf_export_service import PdfExportService

task_dir = Path(os.environ["IZ_TASK_DIR"])

wb = openpyxl.Workbook()
ws = wb.active
ws.title = "Özet"
ws.append(["Kalem", "Tutar"])
ws.append(["Sondaj", 15000])
ws.append(["Toplam", "=B2"])
style_worksheet(ws, title="Proje Özeti")
wb.save(task_dir / "proje_ozeti.xlsx")

doc = docx.Document()
doc.add_heading("Teknik Not", level=1)
doc.add_paragraph("Zemin etüt sonuçları doğrulanmıştır.")
doc.save(task_dir / "teknik_not.docx")

with open(task_dir / "tablo.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["Kalem", "Tutar"])
    w.writerow(["Sondaj", "15000"])

PdfExportService().export_markdown_to_pdf(
    title="Saha Raporu",
    markdown_text="# SAHA RAPORU\\n\\nTüm kontroller tamamlanmıştır.",
    save_to_desktop=False,
)
"""
    res = executor.execute(
        code,
        expected_outputs=[
            {"path": "proje_ozeti.xlsx", "file_type": "xlsx"},
            {"path": "teknik_not.docx", "file_type": "docx", "required_sections": ["Teknik Not"]},
            {"path": "tablo.csv", "file_type": "csv", "required_columns": ["Kalem", "Tutar"], "min_rows": 2},
            {"file_type": "pdf"},
        ],
    )
    assert res["ok"] is True, res.get("stderr")
    assert res["status"] == "completed"
    exts = {o["extension"] for o in res["created_outputs"]}
    assert exts == {".xlsx", ".docx", ".csv", ".pdf"}
    for out in res["created_outputs"]:
        out_path = Path(out["file_path"])
        assert out_path.is_file()
        assert validate_output_file(out_path, expected_type=out["extension"].lstrip("."))["valid"] is True
        if out["extension"] == ".xlsx":
            wb_chk = openpyxl.load_workbook(out_path, data_only=True)
            try:
                assert wb_chk["Özet"]["B3"].value == 15000
            finally:
                wb_chk.close()
