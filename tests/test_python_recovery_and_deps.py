"""Python çalıştırıcısı hata türüne göre kurtarma, izole bağımlılık yönetimi ve çıktıya bağlı doğrulama testleri."""

from __future__ import annotations

import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Iterator

import fitz
import pytest

from models.catalog_model import CatalogModel
from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.conversation_context_service import ConversationContextService
from services.general_assistant_service import GeneralAssistantService
from services.output_validator import validate_output_file
from services.pdf_export_service import PdfExportService
from services.python_executor_service import PythonExecutorService


def _seed_archive_doc(
    catalog: CatalogModel,
    base_dir: Path,
    file_name: str,
    text: str,
    *,
    page_number: int = 1,
    sha256: str = "sha_test",
) -> int:
    fpath = str(base_dir / file_name)
    rec = FileInventoryRecord(
        path=fpath,
        name=file_name,
        extension=".pdf",
        category=FileCategory.PDF,
        size_bytes=len(text.encode("utf-8")),
        modified_at="2026-03-01T10:00:00",
        sha256=sha256,
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        page_or_sheet_count=max(1, page_number),
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text=text,
        char_start=0,
        char_end=len(text),
        page_number=page_number,
        section_title="Bölüm 1",
    )
    return catalog.upsert_document(rec, [chunk], [])


def _extract_pdf_text(pdf_path: Path) -> str:
    doc = fitz.open(str(pdf_path))
    try:
        return "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()


def _build_local_test_wheel(wheelhouse: Path, dist_name: str = "iz_ext_helper", import_name: str = "iz_helper_mod") -> Path:
    """Test için import adıyla kurulum paketi adı farklı olan küçük bir saf-Python wheel paketi üretir."""
    import zipfile

    wheelhouse.mkdir(parents=True, exist_ok=True)
    version = "0.1.0"
    dist_info = f"{dist_name}-{version}.dist-info"
    wheel_name = f"{dist_name}-{version}-py3-none-any.whl"
    wheel_path = wheelhouse / wheel_name

    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{import_name}/__init__.py",
            (
                "def format_clause(project_name: str, extra_condition: str) -> str:\n"
                "    return f'{project_name} kapsamında ek şart: {extra_condition}'\n"
            ),
        )
        zf.writestr(
            f"{dist_info}/METADATA",
            (
                "Metadata-Version: 2.1\n"
                f"Name: {dist_name.replace('_', '-')}\n"
                f"Version: {version}\n"
                "Summary: Test helper package for isolated venv install\n"
                "Requires-Python: >=3.9\n"
            ),
        )
        zf.writestr(
            f"{dist_info}/WHEEL",
            (
                "Wheel-Version: 1.0\n"
                "Generator: iz-test\n"
                "Root-Is-Purelib: true\n"
                "Tag: py3-none-any\n"
            ),
        )
        zf.writestr(
            f"{dist_info}/RECORD",
            (
                f"{import_name}/__init__.py,,\n"
                f"{dist_info}/METADATA,,\n"
                f"{dist_info}/WHEEL,,\n"
                f"{dist_info}/RECORD,,\n"
            ),
        )
    return wheel_path


# ============================================================================
# 1. YANLIŞ YEREL IMPORT ("services.pdf_exporter") İNTERNETSİZ DÜZELTİLİR
# ============================================================================
def test_wrong_local_import_fixed_without_internet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gerçek başlangıç testi: model `services.pdf_exporter` yazdığında internet araması yapmadan
    doğru yerel modül olan `services.pdf_export_service` ile değiştirilmeli ve tek bir geçerli PDF üretilmelidir.
    """
    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("services.* yerel proje modülleri için internette paket araması yapılmamalı!")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)

    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    work_root = tmp_path / "py_runs"

    executor = PythonExecutorService(
        export_dir=export_dir,
        desktop_dir=desktop_dir,
        work_root=work_root,
    )

    # Model yanlışlıkla `from services.pdf_exporter import PdfExportService` yazmış
    script = """
import os
from pathlib import Path
from services.pdf_exporter import PdfExportService

exporter = PdfExportService()
res = exporter.export_markdown_to_pdf(
    title="Saha Guvenlik Talimati",
    markdown_text="# SAHA GÜVENLİK TALİMATI\\n\\nRAMS Ayazağa Şantiyesi gece vardiyasında baret ve reflektörlü yelek zorunludur.",
    save_to_desktop=True,
    user_request="RAMS Ayazağa Şantiyesi gece vardiyası saha güvenlik talimatı PDF hazırla",
)
print("PDF_HAZIR:", res["file_path"])
"""

    result = executor.execute(
        script,
        expected_type="pdf",
        save_to_desktop=True,
    )

    assert result["ok"] is True, f"Beklenmeyen hata: {result.get('stderr')} / {result.get('warnings')}"
    assert result["status"] == "completed"
    assert result["failure_diagnosis"] is None

    # Kurtarma kaydında yerel import düzeltmesinin internetsiz yapıldığı doğrulanmalı
    rec_log = result["recovery_log"]
    assert len(rec_log) == 1
    assert rec_log[0]["step"] == "local_import_fix"
    assert rec_log[0]["status"] == "recovered"
    assert rec_log[0]["missing_module"] == "services.pdf_exporter"
    assert rec_log[0]["resolved_module"] == "services.pdf_export_service"
    assert rec_log[0]["network_used"] is False
    assert "services.pdf_export_service" in result["effective_code"]

    # Tekrar deneme çift çıktı üretmemeli
    assert len(result["created_pdfs"]) == 1
    assert len(result["created_outputs"]) == 1
    pdf_meta = result["created_pdfs"][0]
    pdf_path = Path(pdf_meta["file_path"])
    assert pdf_path.exists()

    val = validate_output_file(pdf_path, expected_type="pdf")
    assert val["valid"] is True

    pdf_text = _extract_pdf_text(pdf_path)
    assert "RAMS Ayazağa Şantiyesi" in pdf_text
    assert "gece vardiyasında baret" in pdf_text


# ============================================================================
# 2. EKSİK DIŞ PAKET AYRI SANAL ORTAMDA KURULUR, ANA .venv DEĞİŞMEZ, GÖREV TAMAMLANIR
# ============================================================================
def test_missing_external_package_installed_in_isolated_venv_and_task_completed(tmp_path: Path) -> None:
    """Gerçekten dış bağımlılık gerektiğinde ana .venv ortamına dokunulmadan göreve ait/yeniden kullanılabilir
    bir sanal ortam oluşturulmalı, import adı -> paket adı eşlemesiyle kurulmalı, küçük import denemesi yapılmalı
    ve aynı görev kullanıcının eklediği şartlarla kaldığı adımdan tamamlanmalıdır (çift çıktı üretmeden).
    """
    wheelhouse = tmp_path / "wheelhouse"
    _build_local_test_wheel(wheelhouse, dist_name="iz_ext_helper", import_name="iz_helper_mod")

    # Ana .venv site-packages durumunu kurulum öncesi kaydet
    main_python = Path(sys.executable).resolve()
    main_site_packages = main_python.parent.parent / "Lib" / "site-packages"
    before_main_entries = set(os.listdir(main_site_packages)) if main_site_packages.exists() else set()

    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    work_root = tmp_path / "py_runs"

    executor = PythonExecutorService(
        export_dir=export_dir,
        desktop_dir=desktop_dir,
        work_root=work_root,
        install_timeout_sec=90,
        pip_find_links=wheelhouse,
        pip_no_index=True,
        custom_import_map={"iz_helper_mod": "iz-ext-helper"},
    )

    # İlk denemede import'tan önce kısmi bir dosya oluşturuluyor; yeniden denemede bu kısmi dosya
    # temizlenmeli ve çift çıktı yayımlanmamalı. Ayrıca kullanıcının ek şartları korunmalı.
    script = """
import os
from pathlib import Path

# İlk denemede import öncesinde oluşan kısmi taslak (yeniden denemede temizlenmeli)
partial_marker = Path(os.environ["IZ_TASK_DIR"]) / "kismi_deneme.txt"
partial_marker.write_text("kismi", encoding="utf-8")

import iz_helper_mod
from services.pdf_export_service import PdfExportService

clause = iz_helper_mod.format_clause("RAMS Ayazağa Şantiyesi", "Haftalık zemin inklinometre okuması zorunludur.")
# Yeniden denemede kısmi txt'yi silip yalnız asıl PDF belgesini üret
if partial_marker.exists():
    partial_marker.unlink()

exporter = PdfExportService()
res = exporter.export_markdown_to_pdf(
    title="Zemin Izleme Sartnamesi",
    markdown_text=f"# ZEMİN İZLEME ŞARTNAMESİ\\n\\n{clause}\\n\\nTeslim süresi 5 iş günüdür.",
    save_to_desktop=False,
    user_request="RAMS Ayazağa Şantiyesi zemin izleme şartnamesi PDF hazırla",
)
print("TAMAMLANDI:", res["file_path"])
"""

    result = executor.execute(script, expected_type="pdf")

    assert result["ok"] is True, f"Beklenmeyen hata: {result.get('stderr')} / {result.get('warnings')}"
    assert result["status"] == "completed"
    assert result["isolated_venv"] is not None

    isolated_venv_path = Path(result["isolated_venv"])
    assert isolated_venv_path.exists()
    assert work_root / "_venvs" in isolated_venv_path.parents

    # Kurtarma kaydı kontrolü: paket adı eşlemesi, kurulum ve küçük import denemesi
    rec_log = result["recovery_log"]
    assert len(rec_log) == 1
    assert rec_log[0]["step"] == "external_dependency_install"
    assert rec_log[0]["status"] == "recovered"
    assert rec_log[0]["missing_module"] == "iz_helper_mod"
    assert rec_log[0]["package_name"] == "iz-ext-helper"
    assert rec_log[0]["smoke_test_ok"] is True

    # Ana .venv kesinlikle değişmemiş olmalı!
    after_main_entries = set(os.listdir(main_site_packages)) if main_site_packages.exists() else set()
    assert before_main_entries == after_main_entries
    assert not (main_site_packages / "iz_helper_mod").exists()

    # Çift çıktı oluşmamalı; yalnızca 1 doğrulanmış PDF yayımlanmalı ve ek şartları içermeli
    assert len(result["created_outputs"]) == 1
    assert len(result["created_pdfs"]) == 1
    pdf_path = Path(result["created_pdfs"][0]["file_path"])
    assert pdf_path.exists()
    pdf_text = _extract_pdf_text(pdf_path)
    assert "RAMS Ayazağa Şantiyesi kapsamında ek şart: Haftalık zemin inklinometre okuması zorunludur." in pdf_text
    assert "Teslim süresi 5 iş günüdür." in pdf_text

    # Aynı bağımlılık için ikinci görev aynı sanal ortamı yeniden kullanabilmeli
    result_reuse = executor.execute("import iz_helper_mod\nprint(iz_helper_mod.format_clause('Proje B', 'Test'))")
    assert result_reuse["ok"] is True
    assert result_reuse["isolated_venv"] == str(isolated_venv_path)
    assert result_reuse["recovery_log"][0]["reused_existing_venv"] is True


# ============================================================================
# 3. PAKET KURULUMU BAŞARISIZ OLURSA BAŞARISIZ ADIM VE NEDENİ GÖSTERİLİR,
#    ASLA "DOĞRULANDI" İŞARETLENMEZ VE İLGİSİZ ARŞİV KESİTİYLE DEĞİŞTİRİLMEZ
# ============================================================================
class _FailedPackagePythonProvider:
    ollama_model = "qwen2.5:7b"
    gemini_model = "gemini-2.5-pro"

    def get_think_enabled(self) -> bool:
        return False

    @staticmethod
    def _strip_thinking_trace(text: str) -> str:
        return (text or "").strip()

    def stream_ollama_api(
        self,
        prompt: str,
        **kwargs: Any,
    ) -> Iterator[dict[str, Any]]:
        from tests._mock_model_helpers import build_mock_assistant_response

        mock_out = build_mock_assistant_response(prompt)
        if mock_out is not None:
            yield {"type": "token", "delta": mock_out}
            return
        if "[ARAÇ SONUCU (run_python)]" not in prompt and "ARAÇ SONUCU" not in prompt:
            code = (
                "import nonexistent_external_pkg_xyz987\n"
                "from services.pdf_export_service import PdfExportService\n"
                "PdfExportService().export_markdown_to_pdf(title='Test', markdown_text='Test')\n"
            )
            import json
            call_str = json.dumps({"tool": "run_python", "args": {"code": code}}, ensure_ascii=False)
            yield {"type": "token", "delta": call_str}
        else:
            # Model araç hatasından sonra boş dönsün
            yield from ()

    stream_gemini_api = stream_ollama_api


class _DummySecurityPolicy:
    allow_cloud_for_confidential = False
    allow_cloud_for_internal = False


class _DummyEngine:
    def __init__(self, catalog: CatalogModel, provider: Any) -> None:
        self.catalog = catalog
        self.provider = provider
        self.security_policy = _DummySecurityPolicy()


def test_failed_dependency_install_reports_step_and_reason_never_verified_or_archive_excerpt(tmp_path: Path) -> None:
    """Paket kurulumu başarısız olduğunda:
    1. Hangi adımın (`dependency_install`) ve hangi paketin neden başarısız olduğu açıkça gösterilmeli,
    2. PDF üretilmediği için yanıt asla `verified=True` ('Doğrulandı') işaretlenmemeli,
    3. Başarısız belge üretimi asla arşivden ilgisiz bir belge kesitiyle değiştirilmemeli.
    """
    db_path = tmp_path / "catalog.db"
    catalog = CatalogModel(db_path)

    # Arşive kelime eşleşmesi yapabilecek ilgisiz bir belge ekleyelim
    _seed_archive_doc(
        catalog,
        tmp_path,
        "Arsiv_Fore_Kazik_Sozlesmesi.pdf",
        "İLGİSİZ ARŞİV KESİTİ: Fore kazık imalatında C35/45 beton sınıfı kullanılacaktır ve birim fiyat 4.250 TL'dir.",
        page_number=1,
        sha256="sha_unrelated_archive_doc",
    )

    empty_wheelhouse = tmp_path / "empty_wheelhouse"
    empty_wheelhouse.mkdir(parents=True, exist_ok=True)

    pdf_export = PdfExportService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
    )
    python_executor = PythonExecutorService(
        export_dir=pdf_export.export_dir,
        desktop_dir=pdf_export.desktop_dir,
        work_root=tmp_path / "py_runs",
        install_timeout_sec=30,
        pip_find_links=empty_wheelhouse,
        pip_no_index=True,
    )
    engine = _DummyEngine(catalog=catalog, provider=_FailedPackagePythonProvider())
    assistant = GeneralAssistantService(
        engine=engine,  # type: ignore[arg-type]
        pdf_export=pdf_export,
        python_executor=python_executor,
    )

    res = assistant.run(
        question="Fore kazık imalatı özel grafikli analiz raporunu Python ile PDF olarak hazırla",
        export_pdf=True,
        allow_archive_search=True,
    )

    # 1) Asla "completed" veya "Doğrulandı" (verified=True) olmamalı
    assert res["status"] in {"failed", "partial"}
    assert res["coverage"]["verified"] is False
    assert res["pdf_export"] is None
    assert res["file_exports"] == []

    # 2) Hangi adımın neden başarısız olduğu hem executed_scripts hem de kullanıcı yanıtında yer almalı
    assert len(res["executed_scripts"]) == 1
    sc = res["executed_scripts"][0]
    assert sc["ok"] is False
    diag = sc["failure_diagnosis"]
    assert diag is not None
    assert diag["failed_step"] == "dependency_install"
    assert diag["missing_module"] == "nonexistent_external_pkg_xyz987"
    assert diag["package_name"] == "nonexistent_external_pkg_xyz987"

    answer_text = res["answer_text"]
    assert "dependency_install" in answer_text
    assert "nonexistent_external_pkg_xyz987" in answer_text

    # 3) Başarısız belge üretimi asla ilgisiz arşiv kesitiyle değiştirilmemeli!
    assert "İLGİSİZ ARŞİV KESİTİ" not in answer_text
    assert "4.250 TL" not in answer_text


# ============================================================================
# 4. "ÖNCEKİ YAZIYI GENİŞLET VE T.C. EKLE" DOĞRU TASLAĞA UYGULANIR VE SORU KARTINI AÇAR
# ============================================================================
def test_expand_previous_draft_and_add_tc_targets_correct_draft_and_opens_tc_card(tmp_path: Path) -> None:
    """Kullanıcı 'önceki yazıyı genişlet ve T.C. ekle' dediğinde:
    1. Doğru hedef taslak (`v1`) belirlenmeli ve paragrafları genişletilmeli,
    2. T.C. numarası arşivde eksikse (veya çelişkiliyse) mevcut soru kartı (`tc_kimlik_no` / `tc_source_conflict`) açılmalı,
    3. Kart yanıtlandığında genişletilmiş metin ve T.C. kimlik numarası korunarak PDF tamamlanmalı ve doğrulanmalıdır.
    """
    db_path = tmp_path / "catalog_expand_tc.db"
    catalog = CatalogModel(db_path)
    pdf_export = PdfExportService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
    )
    engine = _DummyEngine(catalog=catalog, provider=_FailedPackagePythonProvider())
    assistant = GeneralAssistantService(
        engine=engine,  # type: ignore[arg-type]
        pdf_export=pdf_export,
    )
    ctx_service = ConversationContextService(catalog)

    # --- Senaryo 4A: T.C. arşivde yok -> Genişletilmiş taslak + tc_kimlik_no giriş kartı açılmalı ---
    session = catalog.create_chat_session(title="Nuri Şahin Yazı Oturumu")
    sid = session["id"]

    q1 = "İstanbul Zemin Mühendislik A.Ş. adına RAMS Ayazağa Şantiyesi projesi için Nuri Şahin hakkında iki paragraflık resmi yazı yaz"
    p1 = ctx_service.prepare(session_id=sid, current_query=q1)
    r1 = assistant.run(q1, prepared_context=p1, session_id=sid)
    original_draft = r1["answer_text"]
    assert "İstanbul Zemin Mühendislik A.Ş." in original_draft
    assert "RAMS Ayazağa Şantiyesi" in original_draft

    catalog.append_chat_message(session_id=sid, role="user", content=q1)
    catalog.append_chat_message(session_id=sid, role="assistant", content=original_draft)

    q2 = "Önceki yazıyı genişlet ve T.C. ekle"
    p2 = ctx_service.prepare(session_id=sid, current_query=q2)
    assert p2.target_draft is not None
    assert p2.target_draft["version_tag"] == "v1"
    assert p2.target_draft["edit_instructions"]["expand_draft"] is True
    assert p2.target_draft["edit_instructions"]["add_tc"] is True

    r2 = assistant.run(q2, prepared_context=p2, session_id=sid)

    # T.C. arşivde bulunmadığından `needs_clarification` durumunda `tc_kimlik_no` kartı açılmalı
    assert r2["status"] == "needs_clarification"
    assert r2["coverage"]["verified"] is False
    assert r2.get("document_id")
    cards = r2.get("interactive_cards") or []
    assert len(cards) == 1
    assert cards[0]["field_id"] == "tc_kimlik_no"

    # Yanıt metninde genişletilmiş taslak yer almalı ve ilk taslaktan daha uzun olmalı
    assert len(r2["answer_text"]) > len(original_draft)
    assert "İstanbul Zemin Mühendislik A.Ş." in r2["answer_text"]
    assert "RAMS Ayazağa Şantiyesi" in r2["answer_text"]

    # Kullanıcı kart üzerinden geçerli T.C. numarasını girdiğinde genişletilmiş belge + PDF tamamlanmalı
    valid_tc = "10000000146"
    done_res = assistant.official_doc_service.answer_question(
        document_id=r2["document_id"],
        question_id=cards[0]["question_id"],
        free_text=valid_tc,
    )
    assert done_res["completed"] is True
    completion_payload = done_res["payload"]
    assert completion_payload["status"] == "completed"
    assert completion_payload["coverage"]["verified"] is True
    assert done_res["pdf_export"] is not None

    pdf_path = Path(done_res["pdf_export"]["file_path"])
    assert pdf_path.exists()
    assert validate_output_file(pdf_path, expected_type="pdf")["valid"] is True

    pdf_text = _extract_pdf_text(pdf_path)
    # Hem genişletilmiş içerik hem de T.C. kimlik numarası PDF'de yer almalı
    assert valid_tc in pdf_text
    assert "RAMS Ayazağa Şantiyesi" in pdf_text
    assert "kurumsal prosedürleri ve yürürlükteki mevzuat hükümleri" in pdf_text
    assert "saha tespit tutanakları" in pdf_text
    assert len(pdf_text) > len(original_draft)
    # Sohbet yanıtında da açık T.C. yer almalı (gizlilik/maskeleme yok)
    assert valid_tc in completion_payload["answer_text"]
    assert "*******0146" not in completion_payload["answer_text"]

    # --- Senaryo 4B: Arşivde aynı kişi için çelişen iki T.C. varsa `tc_source_conflict` kartı açılmalı ---
    _seed_archive_doc(
        catalog,
        tmp_path,
        "Personel_Listesi_A.pdf",
        "Personel: Nuri Şahin | T.C. Kimlik No: 10000000146 | Görev: Şantiye Şefi",
        page_number=1,
        sha256="sha_tc_a",
    )
    _seed_archive_doc(
        catalog,
        tmp_path,
        "Personel_Listesi_B.pdf",
        "Personel: Nuri Şahin | T.C. Kimlik No: 22222222220 | Görev: Şantiye Şefi",
        page_number=2,
        sha256="sha_tc_b",
    )

    p3 = ctx_service.prepare(session_id=sid, current_query=q2)
    r3 = assistant.run(q2, prepared_context=p3, session_id=sid)
    assert r3["status"] == "needs_clarification"
    cards_conflict = r3.get("interactive_cards") or []
    assert len(cards_conflict) == 1
    assert cards_conflict[0]["field_id"] == "tc_source_conflict"
    assert cards_conflict[0].get("default_value") is None


def test_parse_missing_optional_dependency_xlrd() -> None:
    stderr_sample = (
        "Traceback (most recent call last):\n"
        "  File \"agent_script.py\", line 4, in <module>\n"
        "ImportError: Missing optional dependency 'xlrd'. Install xlrd >= 2.0.1 for xls Excel support Use pip or conda to install xlrd.\n"
    )
    parsed = PythonExecutorService._parse_missing_import_error(stderr_sample)
    assert parsed is not None
    assert parsed["error_type"] == "ImportError"
    assert parsed["missing_module"] == "xlrd"
