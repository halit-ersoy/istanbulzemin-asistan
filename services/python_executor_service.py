"""İstanbulzemin AI — İzole Görev Klasörlü ve Doğrulamalı Python Çalıştırma Servisi (B03/B04).

Özellikler:
- Her çalıştırma için benzersiz izole görev klasörü (`work_root/<task_id>`) oluşturur.
- `IZ_TASK_DIR`, `IZ_DESKTOP_DIR` ve `IZ_EXPORT_DIR` ortam değişkenlerini çalışma sırasında
  yalnızca bu görevin geçici alt klasörlerine yönlendirir; gerçek Masaüstünü asla taramaz.
- Çıkış kodu sıfır değilse, zaman aşımı veya iptal olursa üretilen yarım dosyaları yayımlamaz;
  tanılama klasöründe tutar ve manifeste kaydeder.
- Çıkış kodu sıfır olsa bile üretilen her dosyayı (`PDF`, `XLSX`, `DOCX`, `CSV`, vb.) açıp
  tür/şema/içerik doğrulamasından geçirir; yalnızca doğrulanan dosyaları export ve (istenmişse)
  çakışma güvenli benzersiz isimle Masaüstüne yayımlar.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Sequence

from services.atomic_file_delivery import atomic_deliver_file, atomic_reserve_destination
from services.chat_attachment_service import build_runtime_attachment_manifest
from services.output_validator import compute_file_sha256, validate_output_file
from services.pdf_export_service import resolve_user_desktop_dir, sanitize_pdf_filename

_IGNORED_INTERNAL_NAMES = {
    "agent_script.py",
    "_sandbox_runner.py",
    "_sandbox_policy.json",
    "manifest.json",
    "_stdout.log",
    "_stderr.log",
}

_IGNORED_INTERNAL_DIRS = {
    "__pycache__",
    "diagnostics",
    "inputs",
    "tmp",
}

_ALLOWED_EXTRA_ENV_KEYS: frozenset[str] = frozenset(
    {
        "IZ_ATTACHMENTS_JSON",
        "IZ_USER_REQUEST",
        "IZ_PDF_DOCUMENT_TYPE",
    }
)

_ALLOWED_SANDBOX_SERVICE_MODULES: tuple[str, ...] = (
    "services.pdf_export_service",
    "services.excel_formatter",
    "services.word_edit_service",
    "services.excel_ooxml_service",
    "services.workbook_edit_service",
    "services.output_validator",
    "services.report_manifest",
    "services.atomic_file_delivery",
    "services.office_desktop",
)

_BLOCKED_ROOT_PACKAGES: tuple[str, ...] = (
    "models",
    "viewmodels",
    "views",
    "workers",
    "scripts",
    "main",
)

_LOCAL_PROJECT_PREFIXES: tuple[str, ...] = (
    "services",
    "models",
    "viewmodels",
    "views",
    "utils",
    "app",
)

# Sık karşılaşılan yanlış yerel modül adlarının gerçek proje modüllerine eşlemesi (İnternet KULLANILMAZ)
_LOCAL_MODULE_ALIAS_MAP: dict[str, str] = {
    "services.pdf_exporter": "services.pdf_export_service",
    "services.pdf_export": "services.pdf_export_service",
    "services.pdf_service": "services.pdf_export_service",
    "services.pdf_generator": "services.pdf_export_service",
    "services.pdf_writer": "services.pdf_export_service",
    "services.pdf_builder": "services.pdf_export_service",
    "services.pdf": "services.pdf_export_service",
    "services.excel_exporter": "services.excel_formatter",
    "services.excel_export": "services.excel_formatter",
    "services.excel_service": "services.excel_formatter",
    "services.excel_export_service": "services.excel_formatter",
    "services.excel_writer": "services.excel_formatter",
    "services.document_service": "services.official_document_service",
    "services.official_document": "services.official_document_service",
    "services.official_doc_service": "services.official_document_service",
    "services.official_letter_service": "services.official_document_service",
    "services.validator": "services.output_validator",
    "services.output_validation": "services.output_validator",
    "services.file_validator": "services.output_validator",
    "services.word_ooxml": "services.word_edit_service",
    "services.word_engine": "services.word_edit_service",
    "services.excel_ooxml": "services.excel_ooxml_service",
    "services.excel_engine": "services.excel_ooxml_service",
    "models.catalog": "models.catalog_model",
    "models.database": "models.catalog_model",
    "models.engine": "models.engine_model",
}

# Yerel modüller içinde modelin yanlış tahmin edebileceği sınıf/fonksiyon adlarının gerçek sembollere eşlemesi
_LOCAL_SYMBOL_ALIAS_MAP: dict[str, dict[str, str]] = {
    "services.pdf_export_service": {
        "PdfExporter": "PdfExportService",
        "PDFExporter": "PdfExportService",
        "PDFExportService": "PdfExportService",
        "PdfGenerator": "PdfExportService",
        "PDFGenerator": "PdfExportService",
        "PdfService": "PdfExportService",
    },
    "services.official_document_service": {
        "OfficialDocService": "OfficialDocumentService",
        "DocumentService": "OfficialDocumentService",
    },
    "models.catalog_model": {
        "Catalog": "CatalogModel",
    },
}

# Import adıyla PyPI kurulum paketinin adı farklı olan yaygın dış bağımlılıkların doğrulanmış eşlemesi
IMPORT_TO_PYPI_MAP: dict[str, str] = {
    "fitz": "PyMuPDF",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "PIL": "Pillow",
    "pil": "Pillow",
    "cv2": "opencv-python-headless",
    "sklearn": "scikit-learn",
    "yaml": "PyYAML",
    "bs4": "beautifulsoup4",
    "dateutil": "python-dateutil",
    "dotenv": "python-dotenv",
    "xlsxwriter": "XlsxWriter",
    "reportlab": "reportlab",
    "tabulate": "tabulate",
    "markdown": "Markdown",
    "pypdf": "pypdf",
    "fpdf": "fpdf2",
    "weasyprint": "weasyprint",
    "jinja2": "Jinja2",
    "lxml": "lxml",
    "openpyxl": "openpyxl",
    "xlrd": "xlrd",
    "odf": "odfpy",
    "pyxlsb": "pyxlsb",
    "html5lib": "html5lib",
}

_MODULE_NOT_FOUND_RE = re.compile(r"ModuleNotFoundError:\s*No module named ['\"]([^'\"]+)['\"]")
_IMPORT_SYMBOL_ERR_RE = re.compile(
    r"ImportError:\s*cannot import name ['\"]([^'\"]+)['\"] from ['\"]([^'\"]+)['\"]"
)
_OPTIONAL_DEP_ERR_RE = re.compile(
    r"Missing optional dependency\s+['\"]([A-Za-z0-9_.\-]+)['\"]"
)
_SAFE_PKG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
_RAW_TRACEBACK_RE = re.compile(r"Traceback\s*\(most recent call last\):?", re.IGNORECASE)
_RAW_EXCEPTION_TOKEN_RE = re.compile(
    r"\b(?:KeyError|NameError|SyntaxError|IndentationError|RuntimeError|TypeError|ValueError|"
    r"AttributeError|IndexError|ZeroDivisionError|ImportError|ModuleNotFoundError|FileNotFoundError|"
    r"OSError|ExecutionError|OutputValidationError|CancelledError|TimeoutError)\b\s*:?"
)
_INTERNAL_STEP_TOKEN_RE = re.compile(r"\b(?:script_execution|executor_exception|script_validation)\b")
_WINDOWS_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\"`<>|\r\n]+")
_POSIX_SYS_PATH_RE = re.compile(r"/(?:Users|home|var|tmp|opt|etc|app|srv|mnt)/[^\s'\"`\r\n]+")
_SCRIPT_NAME_RE = re.compile(r"\bagent_script\.py\b")
_ENV_DUMP_SECRET_RE = re.compile(
    r"(?im)^[^\S\r\n]*(?:ISTANBULZEMIN_[A-Z0-9_]*|IZ_DB_PATH|"
    r"(?:GEMINI|OPENAI|ANTHROPIC|AZURE|AWS|GCP|API|SECRET|TOKEN|PASSWORD|PASSWD|AUTH|PRIVATE|CREDENTIAL)[A-Z0-9_]*)"
    r"\s*[:=]\s*[^\r\n]*$"
)
_ENV_DUMP_SYS_RE = re.compile(
    r"(?im)^[^\S\r\n]*(?:PSMODULEPATH|USERPROFILE|APPDATA|LOCALAPPDATA|ALLUSERSPROFILE|PROGRAMDATA|"
    r"HOMEDRIVE|HOMEPATH|WINDIR|SYSTEMROOT|COMSPEC|USERNAME|COMPUTERNAME|PYTHONPATH|PATH)\s*[:=]\s*[^\r\n]*$"
)
_ENV_INLINE_PAIR_RE = re.compile(
    r"""(['"]?)(?:ISTANBULZEMIN_[A-Z0-9_]*|IZ_DB_PATH|PSMODULEPATH|USERPROFILE|APPDATA|LOCALAPPDATA|"""
    r"""GEMINI_[A-Z0-9_]*|(?:API|SECRET|TOKEN|PASSWORD)[A-Z0-9_]*)\1\s*[:=]\s*(['"]?)[^'"\r\n,}]+\2""",
    re.IGNORECASE,
)
_OS_ENVIRON_REPR_RE = re.compile(r"environ\s*\(\s*\{.*?\}\s*\)", re.DOTALL)


class PythonExecutorService:
    """YZ'nin ürettiği Python kodunu izole görev klasöründe çalıştırır, hata türüne göre kurtarır ve doğrulanan çıktıları yayımlar."""

    @staticmethod
    def sanitize_runtime_output(
        text: str,
        *,
        sensitive_paths: Sequence[Any] = (),
        run_dir: Optional[Path] = None,
    ) -> str:
        """stdout/stderr kayıtlarından sunucu kök/veritabanı/profil yollarını ve ortam değişkeni dökümlerini temizler."""
        cleaned = str(text or "")
        if not cleaned.strip():
            return cleaned.strip()

        cleaned = _OS_ENVIRON_REPR_RE.sub("[ortam değişkeni dökümü engellendi]", cleaned)
        cleaned = _ENV_DUMP_SECRET_RE.sub("[gizli ortam değişkeni]", cleaned)
        cleaned = _ENV_DUMP_SYS_RE.sub("[sistem ortam değişkeni]", cleaned)
        cleaned = _ENV_INLINE_PAIR_RE.sub("[gizli ortam değişkeni]", cleaned)

        if run_dir is not None:
            for variant in {str(run_dir), str(run_dir.resolve()), str(run_dir.resolve()).replace("\\", "/")}:
                if len(variant) >= 3:
                    cleaned = re.sub(re.escape(variant), "[görev dizini]", cleaned, flags=re.IGNORECASE)

        path_variants: list[str] = []
        for raw_p in sensitive_paths:
            p_str = str(raw_p or "").strip()
            if len(p_str) < 3:
                continue
            path_variants.append(p_str)
            path_variants.append(p_str.replace("\\", "/"))
            path_variants.append(p_str.replace("/", "\\"))
        for variant in sorted(set(path_variants), key=len, reverse=True):
            cleaned = re.sub(re.escape(variant), "[sunucu yolu]", cleaned, flags=re.IGNORECASE)

        cleaned = _WINDOWS_PATH_RE.sub("[sunucu yolu]", cleaned)
        cleaned = _POSIX_SYS_PATH_RE.sub("[sunucu yolu]", cleaned)
        return cleaned.strip()

    @staticmethod
    def is_calculation_output_safe(
        code: str,
        stdout: str,
        *,
        ok: bool,
        returncode: int,
        security_violation: bool = False,
        created_outputs: Sequence[Any] = (),
    ) -> bool:
        """Güvenlik ihlaliyle sonlanan veya hesaplama niteliği taşımayan keşif/hata çıktılarının calculations kaydını engeller."""
        if not ok or returncode != 0 or security_violation:
            return False
        clean_out = str(stdout or "").strip()
        if not clean_out:
            return False
        lower_out = clean_out.lower()
        for bad_marker in (
            "traceback (most recent call last)",
            "permissionerror",
            "güvenlik kısıtı",
            "[ortam değişkeni dökümü engellendi]",
        ):
            if bad_marker in lower_out:
                return False

        stripped_tokens = re.sub(
            r"\[(?:sunucu yolu|görev dizini|gizli ortam değişkeni|sistem ortam değişkeni)\]",
            "",
            clean_out,
        )
        if not re.sub(r"[\s:=\-_,.;{}\[\]()\"']+", "", stripped_tokens):
            return False

        has_discovery_call = bool(
            re.search(
                r"\b(?:os\.environ|os\.walk|os\.listdir|os\.scandir|glob\.glob)\b",
                str(code or ""),
            )
        )
        if has_discovery_call and not created_outputs:
            has_redaction = any(
                tag in clean_out
                for tag in ("[sunucu yolu]", "[gizli ortam değişkeni]", "[sistem ortam değişkeni]")
            )
            has_numeric_calc = bool(re.search(r"\d+(?:[.,]\d+)?", stripped_tokens))
            if has_redaction or not has_numeric_calc:
                return False
        return True

    @staticmethod
    def sanitize_user_error_text(text: str) -> str:
        """Kullanıcıya gösterilecek hata/uyarı metninden ham iz, exception adı, iç adım adı ve sunucu yolunu temizler."""
        cleaned = str(text or "").strip()
        if not cleaned:
            return "İşlem teknik bir hata nedeniyle tamamlanamadı."
        cleaned = _RAW_TRACEBACK_RE.sub("", cleaned)
        cleaned = _WINDOWS_PATH_RE.sub("[sunucu yolu]", cleaned)
        cleaned = _POSIX_SYS_PATH_RE.sub("[sunucu yolu]", cleaned)
        cleaned = _SCRIPT_NAME_RE.sub("betik", cleaned)
        cleaned = _INTERNAL_STEP_TOKEN_RE.sub("hesaplama adımı", cleaned)
        cleaned = _RAW_EXCEPTION_TOKEN_RE.sub("", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" :-–—\n\t")
        return cleaned or "İşlem teknik bir hata nedeniyle tamamlanamadı."

    @classmethod
    def build_safe_user_failure_message(
        cls,
        *,
        failed_step: str,
        error_type: str = "",
        technical_reason: str = "",
        missing_module: Optional[str] = None,
        package_name: Optional[str] = None,
    ) -> str:
        """Dahili teknik tanıdan kullanıcıya güvenli, anlaşılır Türkçe özet üretir."""
        step = str(failed_step or "").strip()
        tech = f"{error_type} {technical_reason}".strip()
        tech_low = tech.lower()

        if step == "script_validation":
            return "Çalıştırılacak işlem içeriği boş veya geçersiz olduğu için yürütülmedi. Lütfen isteğinizi netleştirerek yeniden deneyin."
        if step == "sandbox_security":
            return (
                "Güvenlik kısıtı nedeniyle görev dizini dışındaki dosya sistemine, sistem ortamına "
                "veya alt süreç/ağ erişimine izin verilmedi."
            )
        if error_type == "CancelledError" or "iptal" in tech_low:
            return "İşlem kullanıcı isteğiyle iptal edildi; tamamlanmamış çıktılar yayımlanmadı."
        if error_type == "TimeoutError" or "zaman aşımı" in tech_low or "timed_out" in tech_low:
            return (
                "Veri işleme veya belge oluşturma adımı süre sınırını aştığı için tamamlanamadı. "
                "Dosya boyutunu veya kapsamı daraltarak yeniden deneyebilirsiniz."
            )
        if step in {"dependency_install", "dependency_resolution"}:
            pkg = str(package_name or missing_module or "gerekli bileşen").strip()
            msg = (
                f"Gerekli yardımcı bileşen ({pkg}) izole ortama kurulamadığı için işlem tamamlanamadı "
                f"(dependency_install). Yerleşik inceleme araçlarıyla devam edebilir veya daha sonra yeniden deneyebilirsiniz."
            )
            return cls.sanitize_user_error_text(msg)
        if step == "local_import_resolution":
            return (
                "Yardımcı proje bileşeni yüklenemediği için işlem tamamlanamadı. "
                "İsteği yeniden deneyebilir veya ekli dosya için yerleşik inceleme araçlarını kullanabilirsiniz."
            )
        if step == "output_validation":
            return (
                "Üretilen dosya yapısal veya biçimsel doğrulamadan geçemediği için yayımlanmadı. "
                "İstenen çıktı biçimini ve içeriğini netleştirerek yeniden deneyebilirsiniz."
            )
        if step == "output_delivery":
            return "Doğrulanan dosya teslim alanına aktarılırken bir sorun oluştu; lütfen işlemi yeniden deneyin."

        if "keyerror" in tech_low or "indexerror" in tech_low:
            return (
                "Ekli dosya veya tablo verisi beklenmeyen bir alan ya da satır yapısıyla karşılaştığı için "
                "otomatik analiz adımı tamamlanamadı. İlgili sayfa veya sütun adını belirterek yeniden deneyebilirsiniz."
            )
        if any(k in tech_low for k in ("xlrd", "biff", "ole2", "workbook", "openpyxl")):
            return (
                "Excel çalışma kitabı okunurken veya işlenirken beklenmeyen bir biçim sorunu oluştu. "
                "Formül ve yapı incelemesi için yerleşik çalışma kitabı aracını kullanabilir veya işlemi yeniden deneyebilirsiniz."
            )
        if any(k in tech_low for k in ("syntaxerror", "indentationerror", "nameerror", "typeerror", "valueerror", "attributeerror")):
            return (
                "Otomatik hesaplama adımı beklenmeyen bir veri veya biçim uyuşmazlığı nedeniyle tamamlanamadı. "
                "İsteğinizi daha net adımlarla yeniden deneyebilirsiniz."
            )
        return (
            "Otomatik veri işleme adımı teknik bir hata nedeniyle tamamlanamadı; yarım kalan çıktılar yayımlanmadı. "
            "Lütfen isteği yeniden deneyin."
        )

    @classmethod
    def _build_failure_diagnosis(
        cls,
        *,
        failed_step: str,
        error_type: str,
        technical_reason: str,
        stderr: str = "",
        missing_module: Optional[str] = None,
        package_name: Optional[str] = None,
        install_spec: Optional[str] = None,
        is_local_module: Optional[bool] = None,
        network_used: Optional[bool] = None,
        recovery_attempts: Optional[list[dict[str, Any]]] = None,
        user_message: Optional[str] = None,
    ) -> dict[str, Any]:
        safe_user_msg = cls.sanitize_user_error_text(
            user_message
            or cls.build_safe_user_failure_message(
                failed_step=failed_step,
                error_type=error_type,
                technical_reason=technical_reason,
                missing_module=missing_module,
                package_name=package_name,
            )
        )
        diag: dict[str, Any] = {
            "failed_step": failed_step,
            "error_type": error_type,
            "reason": technical_reason,
            "technical_reason": technical_reason,
            "user_message": safe_user_msg,
        }
        if stderr:
            diag["stderr"] = stderr[:2000]
        if missing_module is not None:
            diag["missing_module"] = missing_module
        if package_name is not None:
            diag["package_name"] = package_name
        if install_spec is not None:
            diag["install_spec"] = install_spec
        if is_local_module is not None:
            diag["is_local_module"] = is_local_module
        if network_used is not None:
            diag["network_used"] = network_used
        if recovery_attempts is not None:
            diag["recovery_attempts"] = list(recovery_attempts)
        return diag

    def __init__(
        self,
        export_dir: Path,
        desktop_dir: Optional[Path] = None,
        work_root: Optional[Path] = None,
        timeout_sec: float = 60.0,
        *,
        install_timeout_sec: float = 90.0,
        venv_root: Optional[Path] = None,
        pip_find_links: Optional[Path | str] = None,
        pip_no_index: bool = False,
        allow_pypi_lookup: bool = True,
        custom_import_map: Optional[dict[str, str]] = None,
    ) -> None:
        self.export_dir = Path(export_dir)
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.desktop_dir = Path(desktop_dir) if desktop_dir is not None else resolve_user_desktop_dir()
        self.work_root = Path(work_root) if work_root is not None else (self.export_dir.parent / "py_runs")
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.timeout_sec = float(timeout_sec)
        self.install_timeout_sec = float(install_timeout_sec)
        self.venv_root = Path(venv_root) if venv_root is not None else (self.work_root / "_venvs")
        self.venv_root.mkdir(parents=True, exist_ok=True)
        self.pip_find_links = Path(pip_find_links).resolve() if pip_find_links is not None else None
        self.pip_no_index = bool(pip_no_index)
        self.allow_pypi_lookup = bool(allow_pypi_lookup)
        self.import_to_package_map: dict[str, str] = dict(IMPORT_TO_PYPI_MAP)
        if custom_import_map:
            self.import_to_package_map.update(custom_import_map)
        self._project_root = Path(__file__).resolve().parents[1]

    @staticmethod
    def is_local_project_module(module_name: str) -> bool:
        """Verilen modül adının uygulamaya ait yerel bir proje modülü olup olmadığını belirler."""
        clean = (module_name or "").strip().lstrip(".")
        if not clean:
            return False
        root_pkg = clean.split(".")[0]
        return root_pkg in _LOCAL_PROJECT_PREFIXES or root_pkg.lower().startswith("istanbulzemin")

    def _discover_local_package_modules(self, pkg_root: str) -> list[str]:
        if pkg_root in _BLOCKED_ROOT_PACKAGES:
            return []
        pkg_dir = self._project_root / pkg_root
        if not pkg_dir.exists() or not pkg_dir.is_dir():
            return []
        allowed_set = set(_ALLOWED_SANDBOX_SERVICE_MODULES)
        found: list[str] = []
        for py_file in sorted(pkg_dir.glob("*.py")):
            if py_file.stem == "__init__":
                continue
            mod_name = f"{pkg_root}.{py_file.stem}"
            if pkg_root == "services" and mod_name not in allowed_set:
                continue
            found.append(mod_name)
        return found

    def _inspect_local_module_exports(self, module_name: str) -> list[str]:
        if module_name not in _ALLOWED_SANDBOX_SERVICE_MODULES:
            return []
        parts = (module_name or "").strip().split(".")
        if len(parts) < 2:
            return []
        mod_path = self._project_root.joinpath(*parts).with_suffix(".py")
        if not mod_path.exists():
            return []
        try:
            tree = ast.parse(mod_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return []
        exports: list[str] = []
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                exports.append(node.name)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        exports.append(target.id)
        return exports

    def _resolve_local_module_name(self, missing_module: str) -> Optional[str]:
        clean = (missing_module or "").strip()
        if not clean:
            return None
        root_pkg = clean.split(".")[0]
        if root_pkg in _BLOCKED_ROOT_PACKAGES:
            return None
        allowed_set = set(_ALLOWED_SANDBOX_SERVICE_MODULES)
        if clean in _LOCAL_MODULE_ALIAS_MAP:
            cand = _LOCAL_MODULE_ALIAS_MAP[clean]
            if cand not in allowed_set:
                return None
            cand_path = self._project_root.joinpath(*cand.split(".")).with_suffix(".py")
            if cand_path.exists():
                return cand
        parts = clean.split(".")
        pkg_root = parts[0]
        available = self._discover_local_package_modules(pkg_root)
        if not available:
            return None
        if clean in available:
            return clean

        # Kelime kökü ve difflib benzerliği ile en yakın yerel modülü bul (internete ÇIKMADAN)
        target_leaf = parts[-1].lower()
        target_Norm = target_leaf.replace("exporter", "export").replace("generator", "export").replace("_service", "")
        best_mod: Optional[str] = None
        best_score = 0.0
        for mod in available:
            leaf = mod.split(".")[-1].lower()
            leaf_norm = leaf.replace("_service", "").replace("_model", "")
            ratio = difflib.SequenceMatcher(None, target_Norm, leaf_norm).ratio()
            if target_Norm in leaf_norm or leaf_norm in target_Norm:
                ratio += 0.25
            if ratio > best_score:
                best_score = ratio
                best_mod = mod
        if best_mod and best_score >= 0.62:
            return best_mod
        return None

    def _attempt_local_import_recovery(
        self,
        code: str,
        *,
        missing_module: Optional[str],
        missing_symbol: Optional[str] = None,
        symbol_from_module: Optional[str] = None,
    ) -> dict[str, Any]:
        """Uygulamaya ait yanlış import veya sembol adını internet kullanmadan yerel proje ağacından düzeltir."""
        target_mod = (missing_module or symbol_from_module or "").strip()
        resolved_mod_opt = self._resolve_local_module_name(target_mod)
        if not resolved_mod_opt:
            pkg_root = target_mod.split(".")[0] if target_mod else "services"
            avail = self._discover_local_package_modules(pkg_root)
            return {
                "ok": False,
                "is_local_module": True,
                "network_used": False,
                "missing_module": target_mod,
                "resolved_module": None,
                "available_modules": avail,
                "reason": (
                    f"'{target_mod}' yerel proje modülü bulunamadı ve eşleşen bir uygulama servisi saptanamadı "
                    f"(mevcut '{pkg_root}' modülleri: {', '.join(avail) or 'yok'})."
                ),
            }
        resolved_mod: str = resolved_mod_opt

        patched_code = code
        rewritten_symbols: dict[str, str] = {}
        if missing_module and resolved_mod != missing_module:
            patched_code = re.sub(
                rf"\b{re.escape(missing_module)}\b",
                resolved_mod,
                patched_code,
            )

        # Modül içindeki sembol adlarını kontrol et (örn. PdfExporter -> PdfExportService)
        exported_symbols = self._inspect_local_module_exports(resolved_mod)
        alias_map = dict(_LOCAL_SYMBOL_ALIAS_MAP.get(resolved_mod) or {})

        # Kod içinde `from <resolved_mod> import X, Y` varsa ve X modülde yoksa yakın sembolle eşleştir
        from_rx = re.compile(rf"from\s+{re.escape(resolved_mod)}\s+import\s+([^\n#]+)")
        for m in from_rx.finditer(patched_code):
            raw_imports = m.group(1)
            for item in raw_imports.split(","):
                item_clean = item.strip()
                if not item_clean or item_clean == "*":
                    continue
                sym_name = item_clean.split(" as ")[0].strip()
                if sym_name and exported_symbols and sym_name not in exported_symbols:
                    mapped_sym = alias_map.get(sym_name)
                    if not mapped_sym:
                        close = difflib.get_close_matches(sym_name, exported_symbols, n=1, cutoff=0.6)
                        if close:
                            mapped_sym = close[0]
                    if mapped_sym and mapped_sym in exported_symbols:
                        rewritten_symbols[sym_name] = mapped_sym

        if missing_symbol and exported_symbols and missing_symbol not in exported_symbols:
            mapped_sym = alias_map.get(missing_symbol)
            if not mapped_sym:
                close = difflib.get_close_matches(missing_symbol, exported_symbols, n=1, cutoff=0.6)
                if close:
                    mapped_sym = close[0]
            if mapped_sym and mapped_sym in exported_symbols:
                rewritten_symbols[missing_symbol] = mapped_sym

        for bad_sym, good_sym in rewritten_symbols.items():
            patched_code = re.sub(rf"\b{re.escape(bad_sym)}\b", good_sym, patched_code)

        if patched_code == code:
            return {
                "ok": False,
                "is_local_module": True,
                "network_used": False,
                "missing_module": target_mod,
                "resolved_module": resolved_mod,
                "reason": (
                    f"Yerel modül '{resolved_mod}' bulundu ancak kod içinde otomatik düzeltilecek "
                    f"import/sembol farkı saptanamadı (eksik sembol: {missing_symbol or '-'})."
                ),
            }

        return {
            "ok": True,
            "is_local_module": True,
            "network_used": False,
            "missing_module": target_mod,
            "resolved_module": resolved_mod,
            "rewritten_symbols": rewritten_symbols,
            "patched_code": patched_code,
            "action": (
                f"Yerel proje importu '{target_mod}' -> '{resolved_mod}' olarak internet kullanılmadan düzeltildi"
                + (
                    f" (sembol eşlemesi: {', '.join(f'{k}->{v}' for k, v in rewritten_symbols.items())})."
                    if rewritten_symbols
                    else "."
                )
            ),
        }

    @staticmethod
    def _is_python_version_compatible(requires_python: Optional[str]) -> bool:
        """PyPI `requires_python` ifadesinin mevcut Python sürümüyle temel uyumluluğunu kontrol eder."""
        spec = (requires_python or "").strip()
        if not spec:
            return True
        cur = (sys.version_info.major, sys.version_info.minor, sys.version_info.micro)
        for part in spec.split(","):
            part = part.strip()
            m = re.match(r"^(>=|<=|>|<|==|!=)\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?", part)
            if not m:
                continue
            op = m.group(1)
            ver = (int(m.group(2)), int(m.group(3) or 0), int(m.group(4) or 0))
            if op == ">=" and not (cur >= ver):
                return False
            if op == ">" and not (cur > ver):
                return False
            if op == "<=" and not (cur <= ver):
                return False
            if op == "<" and not (cur < ver):
                return False
            if op == "==" and not (cur[:2] == ver[:2]):
                return False
        return True

    def _resolve_external_package_spec(self, import_name: str, *, skip_pypi: bool = False) -> dict[str, Any]:
        """Import adını kurulum paket adına eşler ve gerekirse PyPI kaydından uyumlu sürümü doğrular."""
        root_import = (import_name or "").strip().split(".")[0]
        mapped_pkg = (
            self.import_to_package_map.get(root_import)
            or self.import_to_package_map.get(root_import.lower())
            or root_import
        )
        if not _SAFE_PKG_NAME_RE.match(mapped_pkg):
            return {
                "ok": False,
                "import_name": root_import,
                "package_name": mapped_pkg,
                "install_spec": mapped_pkg,
                "reason": f"Geçersiz paket adı biçimi: '{mapped_pkg}'",
            }

        # Yerel wheelhouse (pip_find_links) tanımlıysa ve çevrimdışı kurulum yapılacaksa doğrudan eşlemeyi kullan
        if (self.pip_find_links is not None and self.pip_no_index) or skip_pypi:
            return {
                "ok": True,
                "import_name": root_import,
                "package_name": mapped_pkg,
                "install_spec": mapped_pkg,
                "version": None,
                "pypi_checked": False,
                "mapping_used": mapped_pkg != root_import,
            }

        pypi_checked = False
        compatible_version: Optional[str] = None
        pypi_summary: Optional[str] = None
        if self.allow_pypi_lookup and not skip_pypi:
            url = f"https://pypi.org/pypi/{mapped_pkg}/json"
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "IstanbulzeminAsistan/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    if resp.status == 200:
                        pypi_checked = True
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                        info = data.get("info") or {}
                        pypi_summary = str(info.get("summary") or "")[:160]
                        latest_ver = str(info.get("version") or "").strip()
                        req_py = info.get("requires_python")
                        if latest_ver and self._is_python_version_compatible(req_py):
                            compatible_version = latest_ver
                        else:
                            releases = data.get("releases") or {}
                            for r_ver in reversed(list(releases.keys())):
                                files = releases.get(r_ver) or []
                                if files and all(self._is_python_version_compatible(f.get("requires_python")) for f in files):
                                    compatible_version = str(r_ver)
                                    break
            except urllib.error.HTTPError as http_err:
                if http_err.code == 404 and self.pip_find_links is None:
                    return {
                        "ok": False,
                        "import_name": root_import,
                        "package_name": mapped_pkg,
                        "install_spec": mapped_pkg,
                        "pypi_checked": True,
                        "reason": f"PyPI üzerinde '{mapped_pkg}' (import: '{root_import}') adlı bir paket kaydı bulunamadı (HTTP 404).",
                    }
            except Exception:
                # Ağ erişimi kısıtlıysa pip'in kendi çözümleyicisine veya yerel önbelleğe bırak
                pass

        install_spec = f"{mapped_pkg}=={compatible_version}" if compatible_version else mapped_pkg
        return {
            "ok": True,
            "import_name": root_import,
            "package_name": mapped_pkg,
            "install_spec": install_spec,
            "version": compatible_version,
            "pypi_checked": pypi_checked,
            "pypi_summary": pypi_summary,
            "mapping_used": mapped_pkg != root_import,
        }

    @staticmethod
    def _venv_python_path(venv_dir: Path) -> Path:
        if os.name == "nt":
            cand = venv_dir / "Scripts" / "python.exe"
            if cand.exists():
                return cand
        cand_posix = venv_dir / "bin" / "python"
        if cand_posix.exists():
            return cand_posix
        return venv_dir / "Scripts" / "python.exe"

    def _build_sanitized_venv_env(
        self,
        venv_dir: Path,
        *,
        extra_pythonpath: Sequence[Path] = (),
    ) -> dict[str, str]:
        """Venv/pip/smoke alt süreçleri için ana sürecin gizli değişkenlerini sızdırmayan asgari ortam sözlüğü kurar."""
        tmp_dir = (venv_dir / "tmp").resolve()
        tmp_dir.mkdir(parents=True, exist_ok=True)
        env: dict[str, str] = {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONNOUSERSITE": "1",
            "VIRTUAL_ENV": str(venv_dir),
            "TEMP": str(tmp_dir),
            "TMP": str(tmp_dir),
            "PIP_NO_INPUT": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        }
        if os.name == "nt":
            sys_root = os.environ.get("SYSTEMROOT") or os.environ.get("SystemRoot") or ""
            if sys_root:
                env["SYSTEMROOT"] = sys_root
            main_py_dir = str(Path(sys.executable).resolve().parent)
            venv_scripts = str((venv_dir / "Scripts").resolve())
            path_parts = [venv_scripts, main_py_dir]
            if sys_root:
                path_parts.append(os.path.join(sys_root, "System32"))
            env["PATH"] = os.pathsep.join(path_parts)
        else:
            venv_bin = str((venv_dir / "bin").resolve())
            main_py_dir = str(Path(sys.executable).resolve().parent)
            env["PATH"] = os.pathsep.join([venv_bin, main_py_dir, "/usr/bin", "/bin"])
        pp_items = [str(p) for p in extra_pythonpath if p]
        if pp_items:
            env["PYTHONPATH"] = os.pathsep.join(pp_items)
        return env

    def _find_existing_isolated_venv_for_import(
        self,
        import_name: str,
        required_packages: list[str],
    ) -> Optional[dict[str, Any]]:
        """Mevcut izole sanal ortamlarda paket zaten kuruluysa PyPI ağ sorgusuna çıkmadan ortamı yeniden kullanır."""
        if not self.venv_root.exists():
            return None
        root_import = (import_name or "").strip().split(".")[0]
        if not root_import:
            return None
        mapped_pkg = (
            self.import_to_package_map.get(root_import)
            or self.import_to_package_map.get(root_import.lower())
            or root_import
        )
        main_python = Path(sys.executable).resolve()
        norm_deps = sorted({*(p.strip().lower() for p in required_packages if p.strip()), mapped_pkg.strip().lower()})
        dep_hash = hashlib.sha256("|".join(norm_deps).encode("utf-8")).hexdigest()[:12]
        candidates: list[Path] = []
        primary_dir = (self.venv_root / f"dep_{dep_hash}").resolve()
        if primary_dir.is_dir():
            candidates.append(primary_dir)
        for child in sorted(self.venv_root.glob("dep_*")):
            res_child = child.resolve()
            if res_child.is_dir() and res_child != primary_dir:
                candidates.append(res_child)

        mod_prefix = root_import.lower()
        pkg_prefix = mapped_pkg.lower().replace("-", "_")
        for venv_dir in candidates:
            venv_python = self._venv_python_path(venv_dir)
            if not venv_python.exists() or venv_python.resolve() == main_python:
                continue
            if os.name == "nt":
                venv_site_packages = venv_dir / "Lib" / "site-packages"
                main_site_packages = main_python.parent.parent / "Lib" / "site-packages"
            else:
                py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
                venv_site_packages = venv_dir / "lib" / py_ver / "site-packages"
                main_site_packages = main_python.parent.parent / "lib" / py_ver / "site-packages"
            if not venv_site_packages.is_dir():
                continue
            try:
                sp_names = [p.name.lower() for p in venv_site_packages.iterdir()]
            except Exception:
                continue
            if not any(
                n == mod_prefix or n.startswith(mod_prefix + ".") or n.startswith(mod_prefix + "-")
                or n == pkg_prefix or n.startswith(pkg_prefix + "-") or n.startswith(pkg_prefix + ".")
                for n in sp_names
            ):
                continue
            smoke_env = self._build_sanitized_venv_env(
                venv_dir,
                extra_pythonpath=(
                    [venv_site_packages, main_site_packages.resolve()]
                    if main_site_packages.exists()
                    else [venv_site_packages]
                ),
            )
            try:
                pre_smoke = subprocess.run(
                    [str(venv_python), "-c", f"import {root_import}"],
                    capture_output=True,
                    text=True,
                    env=smoke_env,
                    timeout=10.0,
                    check=False,
                )
            except Exception:
                continue
            if pre_smoke.returncode == 0:
                return {
                    "ok": True,
                    "reused_venv": True,
                    "import_name": root_import,
                    "package_name": mapped_pkg,
                    "install_spec": mapped_pkg,
                    "venv_dir": str(venv_dir),
                    "venv_python": str(venv_python),
                    "venv_site_packages": str(venv_site_packages),
                    "smoke_test_ok": True,
                    "pypi_checked": False,
                    "install_elapsed_sec": 0.0,
                }
        return None

    def _ensure_isolated_venv_with_package(
        self,
        *,
        import_name: str,
        package_spec_info: dict[str, Any],
        required_packages: list[str],
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """Ana `.venv` ortamına ASLA dokunmadan görev/bağımlılık bazlı izole sanal ortam kurar ve doğrulama testi yapar."""
        install_started = time.monotonic()
        norm_deps = sorted({p.strip().lower() for p in required_packages if p.strip()})
        dep_hash = hashlib.sha256("|".join(norm_deps).encode("utf-8")).hexdigest()[:12]
        venv_dir = (self.venv_root / f"dep_{dep_hash}").resolve()
        venv_python = self._venv_python_path(venv_dir)
        main_python = Path(sys.executable).resolve()

        pkg_name = str(package_spec_info.get("package_name") or import_name)
        install_spec = str(package_spec_info.get("install_spec") or pkg_name)
        root_import = str(package_spec_info.get("import_name") or import_name).split(".")[0]

        # 1. İzole sanal ortam henüz yoksa oluştur (--system-site-packages ile mevcut uygulama kütüphanelerini korur)
        if not venv_python.exists():
            try:
                venv_dir.parent.mkdir(parents=True, exist_ok=True)
                create_proc = subprocess.run(
                    [str(main_python), "-m", "venv", "--system-site-packages", str(venv_dir)],
                    capture_output=True,
                    text=True,
                    env=self._build_sanitized_venv_env(venv_dir),
                    timeout=min(45.0, max(15.0, self.install_timeout_sec)),
                    check=False,
                )
                venv_python = self._venv_python_path(venv_dir)
                if create_proc.returncode != 0 or not venv_python.exists():
                    return {
                        "ok": False,
                        "step": "venv_creation",
                        "import_name": root_import,
                        "package_name": pkg_name,
                        "venv_dir": str(venv_dir),
                        "reason": (
                            f"İzole Python sanal ortamı oluşturulamadı (returncode={create_proc.returncode}): "
                            f"{(create_proc.stderr or create_proc.stdout or '').strip()[:600]}"
                        ),
                    }
            except Exception as exc:
                return {
                    "ok": False,
                    "step": "venv_creation",
                    "import_name": root_import,
                    "package_name": pkg_name,
                    "venv_dir": str(venv_dir),
                    "reason": f"İzole sanal ortam oluşturma hatası ({type(exc).__name__}): {exc}",
                }

        # Güvenlik kontrolü: İzole ortamın Python'u ana .venv Python'u ile aynı olamaz!
        if venv_python.resolve() == main_python:
            return {
                "ok": False,
                "step": "venv_isolation_check",
                "import_name": root_import,
                "package_name": pkg_name,
                "venv_dir": str(venv_dir),
                "reason": "Güvenlik engeli: İzole sanal ortam yürütücüsü ana uygulama ortamıyla aynı olamaz.",
            }

        if os.name == "nt":
            venv_site_packages = venv_dir / "Lib" / "site-packages"
            main_site_packages = main_python.parent.parent / "Lib" / "site-packages"
        else:
            py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
            venv_site_packages = venv_dir / "lib" / py_ver / "site-packages"
            main_site_packages = main_python.parent.parent / "lib" / py_ver / "site-packages"
        venv_site_packages.mkdir(parents=True, exist_ok=True)

        # Ana .venv içindeki mevcut kütüphanelere (pymupdf, openpyxl vb.) salt-okunur erişim için
        # izole sanal ortamın kendi site-packages klasörüne .pth bağlantısı yaz (ana .venv'e asla dokunulmaz!)
        if main_site_packages.exists() and main_site_packages.resolve() != venv_site_packages.resolve():
            pth_file = venv_site_packages / "iz_app_base_site_packages.pth"
            try:
                pth_file.write_text(str(main_site_packages.resolve()) + "\n", encoding="utf-8")
            except Exception:
                pass

        smoke_base_env = self._build_sanitized_venv_env(
            venv_dir,
            extra_pythonpath=(
                [venv_site_packages, main_site_packages.resolve()]
                if main_site_packages.exists()
                else [venv_site_packages]
            ),
        )

        # Eğer bu yeniden kullanılabilir sanal ortamda modül zaten kuruluysa doğrudan küçük import denemesi yap
        pre_smoke = subprocess.run(
            [str(venv_python), "-c", f"import {root_import}"],
            capture_output=True,
            text=True,
            env=smoke_base_env,
            timeout=10.0,
            check=False,
        )
        if pre_smoke.returncode == 0:
            return {
                "ok": True,
                "reused_venv": True,
                "import_name": root_import,
                "package_name": pkg_name,
                "install_spec": install_spec,
                "venv_dir": str(venv_dir),
                "venv_python": str(venv_python),
                "venv_site_packages": str(venv_site_packages),
                "smoke_test_ok": True,
                "install_elapsed_sec": round(time.monotonic() - install_started, 3),
            }

        # 2. Ayrı kurulum zaman bütçesiyle (`self.install_timeout_sec`) izole ortamın kendi Python'u üzerinden kur
        remaining_budget = max(5.0, self.install_timeout_sec - (time.monotonic() - install_started))

        pip_cmd: list[str] = [
            str(venv_python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--target",
            str(venv_site_packages),
        ]
        if self.pip_find_links is not None:
            pip_cmd.extend(["--find-links", str(self.pip_find_links)])
        if self.pip_no_index:
            pip_cmd.append("--no-index")
        pip_cmd.append(install_spec)

        pip_env = self._build_sanitized_venv_env(venv_dir)

        try:
            pip_proc = subprocess.run(
                pip_cmd,
                capture_output=True,
                text=True,
                env=pip_env,
                timeout=remaining_budget,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "step": "dependency_install",
                "import_name": root_import,
                "package_name": pkg_name,
                "install_spec": install_spec,
                "venv_dir": str(venv_dir),
                "install_elapsed_sec": round(time.monotonic() - install_started, 3),
                "reason": (
                    f"'{install_spec}' dış bağımlılık kurulumu ayrı kurulum zaman bütçesi "
                    f"({self.install_timeout_sec:.0f} sn) içinde tamamlanamadı."
                ),
            }
        except Exception as exc:
            return {
                "ok": False,
                "step": "dependency_install",
                "import_name": root_import,
                "package_name": pkg_name,
                "install_spec": install_spec,
                "venv_dir": str(venv_dir),
                "install_elapsed_sec": round(time.monotonic() - install_started, 3),
                "reason": f"'{install_spec}' kurulumu sırasında beklenmeyen hata ({type(exc).__name__}): {exc}",
            }

        if pip_proc.returncode != 0:
            err_tail = (pip_proc.stderr or pip_proc.stdout or "").strip()[-800:]
            return {
                "ok": False,
                "step": "dependency_install",
                "import_name": root_import,
                "package_name": pkg_name,
                "install_spec": install_spec,
                "venv_dir": str(venv_dir),
                "install_elapsed_sec": round(time.monotonic() - install_started, 3),
                "pip_stderr": err_tail,
                "reason": (
                    f"'{install_spec}' (import: '{root_import}') paketi izole sanal ortama kurulamadı "
                    f"(pip returncode={pip_proc.returncode}): {err_tail}"
                ),
            }

        # 3. Küçük import doğrulama denemesi (smoke test)
        smoke_env = self._build_sanitized_venv_env(venv_dir, extra_pythonpath=[venv_site_packages])
        try:
            smoke_proc = subprocess.run(
                [str(venv_python), "-c", f"import {root_import}"],
                capture_output=True,
                text=True,
                env=smoke_env,
                timeout=15.0,
                check=False,
            )
        except Exception as exc:
            return {
                "ok": False,
                "step": "dependency_smoke_test",
                "import_name": root_import,
                "package_name": pkg_name,
                "install_spec": install_spec,
                "venv_dir": str(venv_dir),
                "install_elapsed_sec": round(time.monotonic() - install_started, 3),
                "reason": f"Kurulum sonrası '{root_import}' import denemesi başarısız oldu: {exc}",
            }

        if smoke_proc.returncode != 0:
            smoke_err = (smoke_proc.stderr or smoke_proc.stdout or "").strip()[-600:]
            return {
                "ok": False,
                "step": "dependency_smoke_test",
                "import_name": root_import,
                "package_name": pkg_name,
                "install_spec": install_spec,
                "venv_dir": str(venv_dir),
                "install_elapsed_sec": round(time.monotonic() - install_started, 3),
                "reason": (
                    f"'{install_spec}' paketi kuruldu ancak `import {root_import}` doğrulama denemesi başarısız oldu: {smoke_err}"
                ),
            }

        return {
            "ok": True,
            "reused_venv": False,
            "import_name": root_import,
            "package_name": pkg_name,
            "install_spec": install_spec,
            "venv_dir": str(venv_dir),
            "venv_python": str(venv_python),
            "venv_site_packages": str(venv_site_packages),
            "smoke_test_ok": True,
            "install_elapsed_sec": round(time.monotonic() - install_started, 3),
        }

    @classmethod
    def _clean_staging_dirs(cls, run_dir: Path) -> None:
        """Yeniden deneme (retry) öncesinde önceki yarım/kısmi aday dosyaları temizler ki çift çıktı yayımlanmasın."""
        for cand in cls._collect_staged_candidates(run_dir):
            p: Path = cand["path"]
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _parse_missing_import_error(stderr_txt: str) -> Optional[dict[str, Optional[str]]]:
        """Stderr çıktısından `ModuleNotFoundError` veya `ImportError` bilgisini ayrıştırır."""
        if not stderr_txt:
            return None
        m_mod = _MODULE_NOT_FOUND_RE.search(stderr_txt)
        if m_mod:
            return {
                "error_type": "ModuleNotFoundError",
                "missing_module": m_mod.group(1).strip(),
                "missing_symbol": None,
                "symbol_from_module": None,
            }
        m_sym = _IMPORT_SYMBOL_ERR_RE.search(stderr_txt)
        if m_sym:
            return {
                "error_type": "ImportError",
                "missing_module": None,
                "missing_symbol": m_sym.group(1).strip(),
                "symbol_from_module": m_sym.group(2).strip(),
            }
        m_opt = _OPTIONAL_DEP_ERR_RE.search(stderr_txt)
        if m_opt:
            return {
                "error_type": "ImportError",
                "missing_module": m_opt.group(1).strip(),
                "missing_symbol": None,
                "symbol_from_module": None,
            }
        return None

    @staticmethod
    def _is_ignored_path(path: Path, run_dir: Path) -> bool:
        name = path.name
        if name in _IGNORED_INTERNAL_NAMES or name.startswith("~$") or name.endswith(".pyc"):
            return True
        try:
            rel_parts = path.resolve().relative_to(run_dir.resolve()).parts
        except ValueError:
            return True
        if any(part in _IGNORED_INTERNAL_DIRS for part in rel_parts):
            return True
        return False

    @classmethod
    def _collect_staged_candidates(cls, run_dir: Path) -> list[dict[str, Any]]:
        """Yalnızca bu görevin izole çalışma klasörü içinde üretilen aday dosyaları toplar."""
        desktop_staging = (run_dir / "desktop_staging").resolve()
        export_staging = (run_dir / "export_staging").resolve()
        outputs_dir = (run_dir / "outputs").resolve()
        run_resolved = run_dir.resolve()

        candidates: list[dict[str, Any]] = []
        seen_paths: set[Path] = set()
        for p in sorted(run_dir.rglob("*")):
            if not p.is_file():
                continue
            resolved = p.resolve()
            if resolved in seen_paths or cls._is_ignored_path(resolved, run_resolved):
                continue
            seen_paths.add(resolved)

            zone = "task"
            rel_inside_zone = resolved.relative_to(run_resolved).as_posix()
            try:
                rel_inside_zone = resolved.relative_to(desktop_staging).as_posix()
                zone = "desktop_staging"
            except ValueError:
                try:
                    rel_inside_zone = resolved.relative_to(export_staging).as_posix()
                    zone = "export_staging"
                except ValueError:
                    try:
                        rel_inside_zone = resolved.relative_to(outputs_dir).as_posix()
                        zone = "outputs"
                    except ValueError:
                        zone = "task"

            candidates.append({
                "path": resolved,
                "zone": zone,
                "relative_path": resolved.relative_to(run_resolved).as_posix(),
                "zone_relative_path": rel_inside_zone,
                "mtime_ns": resolved.stat().st_mtime_ns,
            })
        return candidates

    def resolve_export_path(self, export_id: str) -> Optional[Path]:
        if not export_id or "/" in export_id or "\\" in export_id or ".." in export_id:
            return None
        candidate = (self.export_dir / export_id).resolve()
        try:
            candidate.relative_to(self.export_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.exists() and candidate.is_file() else None

    @staticmethod
    def _unique_desktop_destination(desktop_dir: Path, desired_name: str) -> Path:
        return atomic_reserve_destination(desktop_dir, desired_name)

    def _publish_validated_output(
        self,
        staged_path: Path,
        *,
        task_id: str,
        relative_path: str,
        desired_name: str,
        wants_desktop: bool,
        validation: dict[str, Any],
        excel_report: Optional[dict[str, Any]] = None,
        source_manifest: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        self.export_dir.mkdir(parents=True, exist_ok=True)
        resolved = staged_path.resolve()
        ext = resolved.suffix.lower() or ".bin"
        slug = sanitize_pdf_filename(Path(desired_name).stem or resolved.stem, default="ai_cikti")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        export_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:6]}{ext}"
        expected_sha = str(validation.get("sha256") or compute_file_sha256(resolved))

        stored_path, stored_meta = atomic_deliver_file(
            resolved,
            self.export_dir,
            export_id,
            expected_sha256=expected_sha,
        )
        export_id = stored_path.name

        desktop_dest: Optional[Path] = None
        if wants_desktop:
            try:
                desktop_dest, _ = atomic_deliver_file(
                    stored_path,
                    self.desktop_dir,
                    desired_name,
                    expected_sha256=stored_meta["sha256"],
                )
            except Exception:
                try:
                    stored_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

        sha256 = str(stored_meta["sha256"])
        size_bytes = int(stored_meta["size_bytes"])
        download_url = f"/api/export/pdf/{export_id}" if ext == ".pdf" else f"/api/export/file/{export_id}"

        info: dict[str, Any] = {
            "task_id": task_id,
            "export_id": export_id,
            "file_name": desktop_dest.name if desktop_dest else Path(desired_name).name,
            "relative_path": relative_path,
            "extension": ext,
            "file_path": str(stored_path),
            "desktop_path": str(desktop_dest) if desktop_dest else None,
            "download_url": download_url,
            "size_bytes": size_bytes,
            "sha256": sha256,
            "validation": {
                "valid": bool(validation.get("valid", True)),
                "details": dict(validation.get("details") or {}),
            },
            "source_manifest": list(source_manifest or []),
        }
        if excel_report is not None:
            info["recalculated"] = bool(excel_report.get("recalculated", False))
            info["formula_count"] = int(excel_report.get("formula_count", 0))
            info["excel_engine"] = excel_report.get("engine") or "none"
            if excel_report.get("warnings"):
                info["warnings"] = list(excel_report["warnings"])
        return info

    @staticmethod
    def _write_manifest(run_dir: Path, payload: dict[str, Any]) -> Path:
        manifest_path = run_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return manifest_path

    @staticmethod
    def _move_to_diagnostics(run_dir: Path, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        diag_dir = run_dir / "diagnostics"
        diag_dir.mkdir(parents=True, exist_ok=True)
        recorded: list[dict[str, Any]] = []
        for idx, item in enumerate(candidates, 1):
            src: Path = item["path"]
            size = src.stat().st_size if src.exists() else 0
            sha = compute_file_sha256(src) if src.exists() and size > 0 else ""
            diag_target = diag_dir / f"{idx:02d}_{src.name}"
            try:
                if src.exists():
                    shutil.copy2(src, diag_target)
            except OSError:
                diag_target = src
            recorded.append({
                "file_name": src.name,
                "relative_path": item["relative_path"],
                "diagnostics_path": str(diag_target.resolve()),
                "size_bytes": size,
                "sha256": sha,
            })
        return recorded

    @staticmethod
    def _spec_matches_candidate(spec: dict[str, Any], cand: dict[str, Any]) -> bool:
        expected_path = str(spec.get("path") or "").strip().replace("\\", "/")
        if expected_path:
            c_rel = cand["relative_path"].replace("\\", "/")
            c_zone_rel = cand["zone_relative_path"].replace("\\", "/")
            c_name = cand["path"].name
            if not (
                c_rel.casefold() == expected_path.casefold()
                or c_zone_rel.casefold() == expected_path.casefold()
                or c_name.casefold() == Path(expected_path).name.casefold()
            ):
                return False
        spec_type = str(spec.get("file_type") or spec.get("type") or "").strip().lower().lstrip(".")
        if spec_type:
            aliases = {"excel": "xlsx", "word": "docx", "markdown": "md", "text": "txt"}
            spec_type = aliases.get(spec_type, spec_type)
            if cand["path"].suffix.lower().lstrip(".") != spec_type:
                return False
        return True

    @staticmethod
    def _is_windows_venv_launcher(python_exe: Optional[str] = None) -> bool:
        """Windows sanal ortam başlatıcısının (venvlauncher.exe) gerçek python.exe alt süreci başlatıp başlatmayacağını belirler."""
        if os.name != "nt":
            return False
        if python_exe:
            try:
                raw_path = Path(os.path.abspath(python_exe))
                resolved_path = Path(python_exe).resolve()
                for cand in (raw_path, resolved_path):
                    if (cand.parent.parent / "pyvenv.cfg").is_file() or (cand.parent / "pyvenv.cfg").is_file():
                        return True
                if os.path.normcase(str(resolved_path)) == os.path.normcase(str(Path(sys.executable).resolve())):
                    return sys.prefix != sys.base_prefix
                return False
            except Exception:
                return sys.prefix != sys.base_prefix
        return sys.prefix != sys.base_prefix

    @classmethod
    def _create_windows_sandbox_job(
        cls,
        memory_limit_bytes: int = 1024 * 1024 * 1024,
        *,
        python_exe: Optional[str] = None,
        active_process_limit: Optional[int] = None,
    ) -> Optional[int]:
        """Windows katmanında alt süreç sayısı (ActiveProcessLimit=1 veya venv başlatıcısı için 2), bellek ve yaşam döngüsü sınırı uygular."""
        if os.name != "nt":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class _LARGE_INTEGER(ctypes.Structure):
                _fields_ = [("QuadPart", ctypes.c_int64)]

            class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", _LARGE_INTEGER),
                    ("PerJobUserTimeLimit", _LARGE_INTEGER),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            class _JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
                _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

            kernel32 = ctypes.windll.kernel32
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            job_handle = kernel32.CreateJobObjectW(None, None)
            if not job_handle:
                return None

            resolved_process_limit = (
                max(1, int(active_process_limit))
                if active_process_limit is not None
                else (2 if cls._is_windows_venv_launcher(python_exe) else 1)
            )
            ext_info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            # KILL_ON_JOB_CLOSE (0x2000) | ACTIVE_PROCESS (0x8) | PROCESS_MEMORY (0x100)
            ext_info.BasicLimitInformation.LimitFlags = 0x2000 | 0x8 | 0x100
            ext_info.BasicLimitInformation.ActiveProcessLimit = resolved_process_limit
            ext_info.ProcessMemoryLimit = int(memory_limit_bytes)
            ok = kernel32.SetInformationJobObject(
                job_handle,
                9,
                ctypes.byref(ext_info),
                ctypes.sizeof(ext_info),
            )
            if not ok:
                ext_info.BasicLimitInformation.LimitFlags = 0x2000 | 0x8
                ext_info.ProcessMemoryLimit = 0
                kernel32.SetInformationJobObject(
                    job_handle,
                    9,
                    ctypes.byref(ext_info),
                    ctypes.sizeof(ext_info),
                )

            ui_info = _JOBOBJECT_BASIC_UI_RESTRICTIONS()
            ui_info.UIRestrictionsClass = 0x000000FF
            kernel32.SetInformationJobObject(
                job_handle,
                4,
                ctypes.byref(ui_info),
                ctypes.sizeof(ui_info),
            )
            return int(job_handle)
        except Exception:
            return None

    @staticmethod
    def _assign_windows_job_object(job_handle: Optional[int], proc: subprocess.Popen[Any]) -> bool:
        if os.name != "nt" or not job_handle:
            return False
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            return bool(kernel32.AssignProcessToJobObject(wintypes.HANDLE(job_handle), wintypes.HANDLE(int(proc._handle))))
        except Exception:
            return False

    @staticmethod
    def _close_windows_handle(handle: Optional[int]) -> None:
        if os.name != "nt" or not handle:
            return
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:
            pass

    @staticmethod
    def _posix_sandbox_preexec() -> None:
        """POSIX ortamında bellek, core-dump ve yeni oturum yalıtımı uygular."""
        try:
            os.setsid()
        except Exception:
            pass
        try:
            import resource

            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            mem_bytes = 1024 * 1024 * 1024
            soft_as, hard_as = resource.getrlimit(resource.RLIMIT_AS)
            if hard_as == resource.RLIM_INFINITY or hard_as >= mem_bytes:
                resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, hard_as))
        except Exception:
            pass

    def _build_sanitized_env(
        self,
        *,
        task_id: str,
        outputs_dir: Path,
        export_staging: Path,
        desktop_staging: Path,
        inputs_dir: Path,
        tmp_dir: Path,
        extra_env: Optional[dict[str, str]] = None,
        staged_attachments_json: Optional[str] = None,
    ) -> dict[str, str]:
        """Alt süreç için yalnızca asgari beyaz liste değişkenlerini içeren temiz bir ortam sözlüğü oluşturur."""
        env: dict[str, str] = {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONNOUSERSITE": "1",
            "TEMP": str(tmp_dir),
            "TMP": str(tmp_dir),
            "IZ_TASK_ID": task_id,
            "IZ_TASK_DIR": str(outputs_dir),
            "IZ_OUTPUT_DIR": str(outputs_dir),
            "IZ_EXPORT_DIR": str(export_staging),
            "IZ_DESKTOP_DIR": str(desktop_staging),
            "IZ_INPUT_DIR": str(inputs_dir),
        }
        if os.name == "nt":
            sys_root = os.environ.get("SYSTEMROOT") or os.environ.get("SystemRoot") or ""
            if sys_root:
                env["SYSTEMROOT"] = sys_root
        if extra_env:
            for k, v in extra_env.items():
                ks = str(k)
                if ks in _ALLOWED_EXTRA_ENV_KEYS and ks != "IZ_ATTACHMENTS_JSON" and v is not None:
                    env[ks] = str(v)
        if staged_attachments_json:
            env["IZ_ATTACHMENTS_JSON"] = staged_attachments_json
        return env

    def _stage_runtime_inputs(
        self,
        *,
        inputs_dir: Path,
        attachments: Optional[Sequence[Any]] = None,
        extra_env: Optional[dict[str, str]] = None,
    ) -> Optional[str]:
        """Yetkili ek dosyaları görev içi `inputs/` klasörüne salt-okunur kopyalar ve görev içi IZ_ATTACHMENTS_JSON üretir."""
        inputs_dir.mkdir(parents=True, exist_ok=True)
        raw_items: list[dict[str, Any]] = []
        if attachments:
            raw_items.extend(dict(a) for a in attachments if isinstance(a, dict))
        elif extra_env and extra_env.get("IZ_ATTACHMENTS_JSON"):
            try:
                parsed = json.loads(str(extra_env["IZ_ATTACHMENTS_JSON"]))
                if isinstance(parsed, list):
                    raw_items.extend(dict(a) for a in parsed if isinstance(a, dict))
            except Exception:
                raw_items = []
        if not raw_items:
            return None
        staged_manifest = build_runtime_attachment_manifest(
            raw_items,
            input_dir=inputs_dir,
            read_only=True,
        )
        if not staged_manifest:
            return None
        return json.dumps(staged_manifest, ensure_ascii=False)

    def _write_sandbox_runner(
        self,
        *,
        run_dir: Path,
        script_path: Path,
        inputs_dir: Path,
        outputs_dir: Path,
        export_staging: Path,
        desktop_staging: Path,
        tmp_dir: Path,
        extra_site_dirs: Sequence[Path] = (),
        active_python_exe: Optional[str] = None,
    ) -> Path:
        """Görev dizini ve salt-okunur Python kütüphaneleriyle sınırlı, audit-hook ve import-guard korumalı başlatıcı yazar."""
        services_dir = (self._project_root / "services").resolve()
        allowed_service_files: dict[str, str] = {}
        allowed_set = set(_ALLOWED_SANDBOX_SERVICE_MODULES)
        blocked_service_modules: list[str] = []

        for mod_name in _ALLOWED_SANDBOX_SERVICE_MODULES:
            rel_py = self._project_root.joinpath(*mod_name.split(".")).with_suffix(".py")
            if rel_py.is_file():
                allowed_service_files[mod_name] = str(rel_py.resolve())

        if services_dir.is_dir():
            for py_f in sorted(services_dir.glob("*.py")):
                if py_f.stem == "__init__":
                    continue
                full_mod = f"services.{py_f.stem}"
                if full_mod not in allowed_set:
                    blocked_service_modules.append(full_mod)

        readonly_roots: list[str] = []
        for cand_p in (
            sys.prefix,
            sys.base_prefix,
            sys.exec_prefix,
            sys.base_exec_prefix,
        ):
            if cand_p:
                readonly_roots.append(str(Path(cand_p).resolve()))
        if active_python_exe:
            py_parent = Path(active_python_exe).resolve().parent
            if py_parent.name.lower() in {"scripts", "bin"}:
                readonly_roots.append(str(py_parent.parent.resolve()))
            else:
                readonly_roots.append(str(py_parent))
        for sd in extra_site_dirs:
            if sd:
                readonly_roots.append(str(Path(sd).resolve()))
        for font_cand in (
            Path("C:/Windows/Fonts"),
            Path("/usr/share/fonts"),
            Path("/usr/local/share/fonts"),
        ):
            if font_cand.exists():
                readonly_roots.append(str(font_cand.resolve()))

        launcher_path = (run_dir / "_sandbox_runner.py").resolve()
        policy_cfg = {
            "run_dir": str(run_dir.resolve()),
            "inputs_dir": str(inputs_dir.resolve()),
            "writable_dirs": [
                str(outputs_dir.resolve()),
                str(export_staging.resolve()),
                str(desktop_staging.resolve()),
                str(tmp_dir.resolve()),
                str(run_dir.resolve()),
            ],
            "protected_files": [
                str(launcher_path),
                str((run_dir / "_sandbox_policy.json").resolve()),
                str(script_path.resolve()),
                str((run_dir / "manifest.json").resolve()),
                str((run_dir / "_stdout.log").resolve()),
                str((run_dir / "_stderr.log").resolve()),
            ],
            "readonly_roots": sorted(set(readonly_roots)),
            "allowed_service_files": allowed_service_files,
            "blocked_service_modules": sorted(set(blocked_service_modules)),
            "blocked_root_pkgs": list(_BLOCKED_ROOT_PACKAGES),
            "extra_site_dirs": [str(Path(p).resolve()) for p in extra_site_dirs if p],
            "project_root": str(self._project_root.resolve()),
            "script_path": str(script_path.resolve()),
        }
        policy_literal = repr(json.dumps(policy_cfg, ensure_ascii=False))

        runner_source = (
            "from __future__ import annotations\n\n"
            "def _iz_sandbox_bootstrap():\n"
            "    import builtins as _builtins\n"
            "    import glob as _glob\n"
            "    import importlib.abc as _imp_abc\n"
            "    import importlib.machinery as _imp_machinery\n"
            "    import importlib.util as _imp_util\n"
            "    import json as _json\n"
            "    import os as _os\n"
            "    import pathlib as _pathlib\n"
            "    import shutil as _shutil\n"
            "    import site as _site\n"
            "    import sys as _sys\n"
            "    import threading as _threading\n"
            "    import uuid as _uuid  # noqa: F401\n\n"
            f"    _cfg = _json.loads({policy_literal})\n"
            "    _tls = _threading.local()\n"
            "    _runner_file_nc = _os.path.normcase(_os.path.realpath(__file__))\n"
            "    _stdlib_dir = _os.path.realpath(_os.path.dirname(_os.__file__))\n"
            "    _ctypes_stdlib_dir = _os.path.realpath(_os.path.join(_stdlib_dir, 'ctypes'))\n"
            "    _importlib_stdlib_dir = _os.path.realpath(_os.path.join(_stdlib_dir, 'importlib'))\n"
            "    _run_dir = _os.path.realpath(_cfg['run_dir'])\n"
            "    _inputs_dir = _os.path.realpath(_cfg['inputs_dir'])\n"
            "    _writable_dirs = [_os.path.realpath(p) for p in _cfg['writable_dirs']]\n"
            "    _writable_roots_nc = {_os.path.normcase(p) for p in _writable_dirs} | {_os.path.normcase(_inputs_dir)}\n"
            "    _protected_files = {_os.path.normcase(_os.path.realpath(p)) for p in _cfg['protected_files']}\n"
            "    _readonly_roots = [_os.path.realpath(p) for p in _cfg['readonly_roots']]\n"
            "    for _sp_item in list(_site.getsitepackages() if hasattr(_site, 'getsitepackages') else []):\n"
            "        if _sp_item:\n"
            "            _readonly_roots.append(_os.path.realpath(_sp_item))\n"
            "    _allowed_service_files = {k: _os.path.realpath(v) for k, v in _cfg['allowed_service_files'].items()}\n"
            "    _allowed_service_file_set = {_os.path.normcase(v) for v in _allowed_service_files.values()}\n"
            "    _blocked_service_modules = set(_cfg['blocked_service_modules'])\n"
            "    _blocked_root_pkgs = set(_cfg['blocked_root_pkgs'])\n"
            "    _extra_site_dirs = [_os.path.realpath(p) for p in _cfg.get('extra_site_dirs', [])]\n"
            "    _project_root_nc = _os.path.normcase(_os.path.realpath(_cfg['project_root']))\n"
            "    _script_path = _os.path.realpath(_cfg['script_path'])\n\n"
            "    def _is_within(target_path: str, root_path: str) -> bool:\n"
            "        try:\n"
            "            _t = _os.path.normcase(_os.path.realpath(target_path))\n"
            "            _r = _os.path.normcase(_os.path.realpath(root_path))\n"
            "            return _os.path.commonpath([_t, _r]) == _r\n"
            "        except ValueError:\n"
            "            return False\n\n"
            "    _clean_sys_path = []\n"
            "    for _sp in _sys.path:\n"
            "        if not _sp:\n"
            "            continue\n"
            "        try:\n"
            "            _sp_nc = _os.path.normcase(_os.path.realpath(_sp))\n"
            "        except Exception:\n"
            "            continue\n"
            "        if _sp_nc == _project_root_nc:\n"
            "            continue\n"
            "        _clean_sys_path.append(_sp)\n"
            "    if _run_dir not in _clean_sys_path:\n"
            "        _clean_sys_path.insert(0, _run_dir)\n"
            "    _sys.path[:] = _clean_sys_path\n"
            "    for _sd in _extra_site_dirs:\n"
            "        if _os.path.isdir(_sd):\n"
            "            _site.addsitedir(_sd)\n"
            "            if _os.path.realpath(_sd) not in _readonly_roots:\n"
            "                _readonly_roots.append(_os.path.realpath(_sd))\n"
            "    for _sp_after in list(_sys.path):\n"
            "        if not _sp_after:\n"
            "            continue\n"
            "        try:\n"
            "            _sp_after_rp = _os.path.realpath(_sp_after)\n"
            "            if _os.path.normcase(_sp_after_rp) != _project_root_nc and _sp_after_rp not in _readonly_roots:\n"
            "                _readonly_roots.append(_sp_after_rp)\n"
            "        except Exception:\n"
            "            pass\n\n"
            "    _prefix_roots_nc = {\n"
            "        _os.path.normcase(_os.path.realpath(_p))\n"
            "        for _p in (\n"
            "            getattr(_sys, 'prefix', ''),\n"
            "            getattr(_sys, 'base_prefix', ''),\n"
            "            getattr(_sys, 'exec_prefix', ''),\n"
            "            getattr(_sys, 'base_exec_prefix', ''),\n"
            "            _stdlib_dir,\n"
            "        )\n"
            "        if _p\n"
            "    }\n"
            "    _site_pkg_dirs = []\n"
            "    _seen_sp_nc = set()\n"
            "    _trusted_system_lib_dirs = []\n"
            "    if _os.name == 'nt':\n"
            "        _sys_root_env = _os.environ.get('SYSTEMROOT') or _os.environ.get('SystemRoot') or ''\n"
            "        if _sys_root_env:\n"
            "            for _sub in ('System32', 'SysWOW64', 'System', 'WinSxS'):\n"
            "                _trusted_system_lib_dirs.append(_os.path.realpath(_os.path.join(_sys_root_env, _sub)))\n"
            "    else:\n"
            "        for _sys_lib_p in ('/lib', '/lib64', '/usr/lib', '/usr/lib64', '/usr/local/lib', '/opt/homebrew/lib'):\n"
            "            _trusted_system_lib_dirs.append(_os.path.realpath(_sys_lib_p))\n"
            "    def _add_site_pkg_dir(raw_dir: str) -> None:\n"
            "        if not raw_dir:\n"
            "            return\n"
            "        try:\n"
            "            _rp = _os.path.realpath(raw_dir)\n"
            "        except Exception:\n"
            "            return\n"
            "        _nc = _os.path.normcase(_rp)\n"
            "        if _nc == _project_root_nc or _nc == _os.path.normcase(_run_dir) or _is_within(_rp, _run_dir):\n"
            "            return\n"
            "        if _nc in _prefix_roots_nc or _is_within(_stdlib_dir, _rp):\n"
            "            return\n"
            "        if _nc not in _seen_sp_nc:\n"
            "            _seen_sp_nc.add(_nc)\n"
            "            _site_pkg_dirs.append(_rp)\n"
            "    for _sd in _extra_site_dirs:\n"
            "        _add_site_pkg_dir(_sd)\n"
            "    for _sp_item in list(_site.getsitepackages() if hasattr(_site, 'getsitepackages') else []):\n"
            "        if _sp_item and _os.path.basename(_os.path.normpath(_sp_item)).lower() in ('site-packages', 'dist-packages'):\n"
            "            _add_site_pkg_dir(_sp_item)\n"
            "    for _sp_after in list(_sys.path):\n"
            "        if _sp_after and _os.path.isdir(_sp_after):\n"
            "            _add_site_pkg_dir(_sp_after)\n\n"
            "    def _classify_ctypes_caller() -> tuple[bool, bool]:\n"
            "        _prev = getattr(_tls, 'resolving', False)\n"
            "        _tls.resolving = True\n"
            "        try:\n"
            "            try:\n"
            "                _frame = _sys._getframe(1)\n"
            "            except Exception:\n"
            "                return False, False\n"
            "            while _frame is not None:\n"
            "                _fn = _frame.f_code.co_filename or ''\n"
            "                if not _fn:\n"
            "                    _frame = _frame.f_back\n"
            "                    continue\n"
            "                if _fn.startswith('<frozen importlib'):\n"
            "                    _frame = _frame.f_back\n"
            "                    continue\n"
            "                if _fn.startswith('<'):\n"
            "                    return False, False\n"
            "                try:\n"
            "                    _rp = _os.path.realpath(_fn)\n"
            "                except Exception:\n"
            "                    return False, False\n"
            "                _rp_nc = _os.path.normcase(_rp)\n"
            "                if _rp_nc == _runner_file_nc:\n"
            "                    _frame = _frame.f_back\n"
            "                    continue\n"
            "                if _is_within(_rp, _importlib_stdlib_dir) or _is_within(_rp, _ctypes_stdlib_dir):\n"
            "                    _frame = _frame.f_back\n"
            "                    continue\n"
            "                if _is_within(_rp, _run_dir):\n"
            "                    return False, False\n"
            "                if _rp_nc in _allowed_service_file_set:\n"
            "                    return True, True\n"
            "                for _sp_dir in _site_pkg_dirs:\n"
            "                    if _is_within(_rp, _sp_dir):\n"
            "                        return True, False\n"
            "                return False, False\n"
            "            return False, False\n"
            "        finally:\n"
            "            _tls.resolving = _prev\n\n"
            "    class _ServicesPkgLoader(_imp_abc.Loader):\n"
            "        def create_module(self, spec):\n"
            "            return None\n"
            "        def exec_module(self, module):\n"
            "            module.__path__ = []\n"
            "            module.__package__ = 'services'\n\n"
            "    class _SandboxImportFinder(_imp_abc.MetaPathFinder):\n"
            "        def find_spec(self, fullname, path, target=None):\n"
            "            if fullname in ('ctypes', '_ctypes') or fullname.startswith('ctypes.'):\n"
            "                _trusted, _ = _classify_ctypes_caller()\n"
            "                if not _trusted:\n"
            "                    raise PermissionError('Güvenlik kısıtı: ctypes modülü sandbox içinde yasaklanmıştır.')\n"
            "                return None\n"
            "            _root = fullname.split('.')[0]\n"
            "            if _root in _blocked_root_pkgs:\n"
            "                raise PermissionError(f\"Güvenlik kısıtı: '{fullname}' dahili proje modülü sandbox içinde içe aktarılamaz.\")\n"
            "            if fullname == 'services':\n"
            "                return _imp_machinery.ModuleSpec('services', _ServicesPkgLoader(), is_package=True)\n"
            "            if fullname.startswith('services.'):\n"
            "                if fullname in _allowed_service_files:\n"
            "                    return _imp_util.spec_from_file_location(fullname, _allowed_service_files[fullname])\n"
            "                if fullname in _blocked_service_modules:\n"
            "                    raise PermissionError(f\"Güvenlik kısıtı: '{fullname}' dahili servis modülü sandbox içinde içe aktarılamaz.\")\n"
            "                raise ModuleNotFoundError(f\"No module named '{fullname}'\", name=fullname)\n"
            "            return None\n\n"
            "    _sys.meta_path.insert(0, _SandboxImportFinder())\n\n"
            "    _orig_import = _builtins.__import__\n"
            "    _orig_getcwd = _os.getcwd\n"
            "    _orig_stat = _os.stat\n"
            "    _orig_lstat = _os.lstat\n"
            "    _orig_listdir = _os.listdir\n"
            "    _orig_scandir = _os.scandir\n"
            "    _orig_walk = _os.walk\n"
            "    _orig_chdir = _os.chdir\n"
            "    _orig_remove = _os.remove\n"
            "    _orig_unlink = _os.unlink\n"
            "    _orig_rmdir = _os.rmdir\n"
            "    _orig_rename = _os.rename\n"
            "    _orig_replace = _os.replace\n"
            "    _orig_mkdir = _os.mkdir\n"
            "    _orig_makedirs = _os.makedirs\n"
            "    _orig_system = _os.system\n"
            "    _orig_glob = _glob.glob\n"
            "    _orig_iglob = _glob.iglob\n"
            "    _orig_path_glob = _pathlib.Path.glob\n"
            "    _orig_path_rglob = _pathlib.Path.rglob\n\n"
            "    def _resolve_candidate(raw_path) -> str:\n"
            "        if isinstance(raw_path, bytes):\n"
            "            raw_path = raw_path.decode('utf-8', errors='surrogateescape')\n"
            "        elif isinstance(raw_path, _os.PathLike):\n"
            "            raw_path = _os.fspath(raw_path)\n"
            "            if isinstance(raw_path, bytes):\n"
            "                raw_path = raw_path.decode('utf-8', errors='surrogateescape')\n"
            "        if raw_path is None or raw_path == '':\n"
            "            _joined = _orig_getcwd()\n"
            "        elif not _os.path.isabs(raw_path):\n"
            "            _joined = _os.path.join(_orig_getcwd(), raw_path)\n"
            "        else:\n"
            "            _joined = raw_path\n"
            "        _prev = getattr(_tls, 'resolving', False)\n"
            "        _tls.resolving = True\n"
            "        try:\n"
            "            return _os.path.realpath(_joined)\n"
            "        finally:\n"
            "            _tls.resolving = _prev\n\n"
            "    def _is_read_allowed(resolved_path: str) -> bool:\n"
            "        if _is_within(resolved_path, _run_dir):\n"
            "            return True\n"
            "        _nc = _os.path.normcase(resolved_path)\n"
            "        if _nc in _allowed_service_file_set:\n"
            "            return True\n"
            "        for _rr in _readonly_roots:\n"
            "            if _is_within(resolved_path, _rr):\n"
            "                return True\n"
            "        return False\n\n"
            "    def _is_write_allowed(resolved_path: str) -> bool:\n"
            "        _nc = _os.path.normcase(resolved_path)\n"
            "        if _nc in _protected_files:\n"
            "            return False\n"
            "        if _is_within(resolved_path, _inputs_dir):\n"
            "            return False\n"
            "        for _wd in _writable_dirs:\n"
            "            if _is_within(resolved_path, _wd):\n"
            "                return True\n"
            "        return False\n\n"
            "    def _is_destructive_allowed(resolved_path: str) -> bool:\n"
            "        if not _is_write_allowed(resolved_path):\n"
            "            return False\n"
            "        return _os.path.normcase(resolved_path) not in _writable_roots_nc\n\n"
            "    def _extract_glob_anchor(pattern, base_dir=None) -> str:\n"
            "        _pat = _os.fspath(pattern) if isinstance(pattern, _os.PathLike) else pattern\n"
            "        if isinstance(_pat, bytes):\n"
            "            _pat = _pat.decode('utf-8', errors='surrogateescape')\n"
            "        _pat_s = str(_pat or '')\n"
            "        _cut = len(_pat_s)\n"
            "        for _ch in ('*', '?', '['):\n"
            "            _idx = _pat_s.find(_ch)\n"
            "            if _idx != -1 and _idx < _cut:\n"
            "                _cut = _idx\n"
            "        _prefix = _pat_s[:_cut]\n"
            "        if base_dir is not None and not _os.path.isabs(_prefix):\n"
            "            _base = _os.fspath(base_dir)\n"
            "            if not _prefix:\n"
            "                return _resolve_candidate(_base)\n"
            "            _prefix_dir = _prefix if _prefix.endswith(('/', '\\\\')) else (_os.path.dirname(_prefix) or '')\n"
            "            return _resolve_candidate(_os.path.join(_base, _prefix_dir) if _prefix_dir else _base)\n"
            "        if not _prefix:\n"
            "            return _resolve_candidate('.')\n"
            "        if _prefix.endswith(('/', '\\\\')):\n"
            "            return _resolve_candidate(_prefix)\n"
            "        _parent = _os.path.dirname(_prefix)\n"
            "        return _resolve_candidate(_parent if _parent else '.')\n\n"
            "    def _check_read(raw_path, op_name: str) -> str:\n"
            "        if isinstance(raw_path, int):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: dosya tanıtıcısı ile {op_name} engellendi.')\n"
            "        _rp = _resolve_candidate(raw_path)\n"
            "        if not _is_read_allowed(_rp):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına erişim ({op_name}) reddedildi: {raw_path}')\n"
            "        return _rp\n\n"
            "    def _check_write(raw_path, op_name: str) -> str:\n"
            "        if isinstance(raw_path, int):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: dosya tanıtıcısı ile {op_name} engellendi.')\n"
            "        _rp = _resolve_candidate(raw_path)\n"
            "        if not _is_write_allowed(_rp):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına veya salt-okunur alana yazma ({op_name}) reddedildi: {raw_path}')\n"
            "        return _rp\n\n"
            "    def _check_destructive(raw_path, op_name: str) -> str:\n"
            "        if isinstance(raw_path, int):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: dosya tanıtıcısı ile {op_name} engellendi.')\n"
            "        _rp = _resolve_candidate(raw_path)\n"
            "        if not _is_destructive_allowed(_rp):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: korumalı veya görev dizini dışı öğeye işlem ({op_name}) reddedildi: {raw_path}')\n"
            "        return _rp\n\n"
            "    def _is_allowed_trusted_dlopen_target(target) -> bool:\n"
            "        if target is None:\n"
            "            return True\n"
            "        if isinstance(target, bytes):\n"
            "            target = target.decode('utf-8', errors='surrogateescape')\n"
            "        if not isinstance(target, str):\n"
            "            return False\n"
            "        _t = target.strip()\n"
            "        if not _t:\n"
            "            return True\n"
            "        if '/' in _t or '\\\\' in _t or ':' in _t or _t.startswith('.'):\n"
            "            _rp = _resolve_candidate(_t)\n"
            "            if _is_within(_rp, _run_dir):\n"
            "                return False\n"
            "            for _rr in _readonly_roots:\n"
            "                if _is_within(_rp, _rr):\n"
            "                    return True\n"
            "            for _sp_dir in _site_pkg_dirs:\n"
            "                if _is_within(_rp, _sp_dir):\n"
            "                    return True\n"
            "            for _sys_dir in _trusted_system_lib_dirs:\n"
            "                if _is_within(_rp, _sys_dir):\n"
            "                    return True\n"
            "            return False\n"
            "        _prev = getattr(_tls, 'resolving', False)\n"
            "        _tls.resolving = True\n"
            "        try:\n"
            "            for _base_d in (_run_dir, _orig_getcwd()):\n"
            "                for _cand_name in (_t, f'{_t}.dll'):\n"
            "                    if _os.path.isfile(_os.path.join(_base_d, _cand_name)):\n"
            "                        return False\n"
            "        finally:\n"
            "            _tls.resolving = _prev\n"
            "        return True\n\n"
            "    def _audit_hook(event: str, args: tuple):\n"
            "        if event == 'open':\n"
            "            _p_or_fd = args[0]\n"
            "            if isinstance(_p_or_fd, int):\n"
            "                return\n"
            "            _mode = args[1] if len(args) > 1 else None\n"
            "            _flags = args[2] if len(args) > 2 else None\n"
            "            _is_write = False\n"
            "            if isinstance(_mode, str):\n"
            "                _is_write = any(_c in _mode for _c in ('w', 'a', 'x', '+'))\n"
            "            elif isinstance(_flags, int):\n"
            "                _w_mask = (\n"
            "                    _os.O_WRONLY\n"
            "                    | _os.O_RDWR\n"
            "                    | getattr(_os, 'O_CREAT', 0)\n"
            "                    | getattr(_os, 'O_TRUNC', 0)\n"
            "                    | getattr(_os, 'O_APPEND', 0)\n"
            "                )\n"
            "                _is_write = bool(_flags & _w_mask)\n"
            "            if _is_write:\n"
            "                _check_write(_p_or_fd, 'open')\n"
            "            else:\n"
            "                _check_read(_p_or_fd, 'open')\n"
            "            return\n\n"
            "        if event in ('os.listdir', 'os.scandir'):\n"
            "            _check_read(args[0], event)\n"
            "            return\n"
            "        if event == 'os.chdir':\n"
            "            _rp = _resolve_candidate(args[0])\n"
            "            if not _is_within(_rp, _run_dir):\n"
            "                raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına os.chdir reddedildi: {args[0]}')\n"
            "            return\n"
            "        if event in ('os.mkdir', 'os.makedirs'):\n"
            "            _check_write(args[0], event)\n"
            "            return\n"
            "        if event in ('os.remove', 'os.unlink', 'os.rmdir', 'os.chmod', 'os.chown', 'os.truncate'):\n"
            "            if not isinstance(args[0], int):\n"
            "                _check_destructive(args[0], event)\n"
            "            return\n"
            "        if event in ('os.rename', 'os.replace', 'os.symlink', 'os.link'):\n"
            "            if event in ('os.rename', 'os.replace'):\n"
            "                _check_destructive(args[0], event)\n"
            "            else:\n"
            "                _check_read(args[0], event)\n"
            "            _check_write(args[1], event)\n"
            "            return\n"
            "        if event in ('shutil.copyfile', 'shutil.copymode', 'shutil.copystat', 'shutil.copytree'):\n"
            "            _check_read(args[0], event)\n"
            "            _check_write(args[1], event)\n"
            "            return\n"
            "        if event == 'shutil.move':\n"
            "            _check_destructive(args[0], event)\n"
            "            _check_write(args[1], event)\n"
            "            return\n"
            "        if event in ('shutil.rmtree', 'shutil.chown'):\n"
            "            _check_destructive(args[0], event)\n"
            "            return\n"
            "        if event == 'shutil.make_archive':\n"
            "            _check_write(args[0], event)\n"
            "            if len(args) > 2 and args[2]:\n"
            "                _check_read(args[2], event)\n"
            "            return\n"
            "        if event == 'shutil.unpack_archive':\n"
            "            _check_read(args[0], event)\n"
            "            if len(args) > 1 and args[1]:\n"
            "                _check_write(args[1], event)\n"
            "            return\n"
            "        if event in ('glob.glob', 'pathlib.Path.glob', 'pathlib.Path.rglob'):\n"
            "            _base = _extract_glob_anchor(args[0])\n"
            "            if not _is_read_allowed(_base):\n"
            "                raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına glob erişimi ({event}) reddedildi: {args[0]}')\n"
            "            return\n"
            "        if event in (\n"
            "            'subprocess.Popen', 'os.system', 'os.spawn', 'os.exec',\n"
            "            'os.posix_spawn', 'os.fork', 'os.forkpty', '_winapi.CreateProcess',\n"
            "            'pty.spawn', 'webbrowser.open',\n"
            "        ):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: alt süreç/komut çalıştırma ({event}) sandbox içinde yasaklanmıştır.')\n"
            "        if event.startswith(('socket.', 'urllib.', 'http.client.', 'ftplib.', 'smtplib.', 'poplib.', 'imaplib.', 'telnetlib.')):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: ağ erişimi ({event}) sandbox içinde yasaklanmıştır.')\n"
            "        if event.startswith('winreg.'):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: sistem/yerel kütüphane erişimi ({event}) sandbox içinde yasaklanmıştır.')\n"
            "        if event.startswith('ctypes.'):\n"
            "            _caller_trusted, _caller_is_allowed_service = _classify_ctypes_caller()\n"
            "            if not _caller_trusted:\n"
            "                raise PermissionError(f'Güvenlik kısıtı: sistem/yerel kütüphane erişimi ({event}) sandbox içinde yasaklanmıştır.')\n"
            "            if not _caller_is_allowed_service:\n"
            "                if event in (\n"
            "                    'ctypes.call_commethod',\n"
            "                    'ctypes.string_at',\n"
            "                    'ctypes.wstring_at',\n"
            "                    'ctypes.cdata',\n"
            "                ):\n"
            "                    raise PermissionError(f'Güvenlik kısıtı: sistem/yerel kütüphane erişimi ({event}) sandbox içinde yasaklanmıştır.')\n"
            "                if event == 'ctypes.dlopen':\n"
            "                    _dl_target = args[0] if args else None\n"
            "                    if not _is_allowed_trusted_dlopen_target(_dl_target):\n"
            "                        raise PermissionError(f'Güvenlik kısıtı: sistem/yerel kütüphane erişimi ({event}) sandbox içinde yasaklanmıştır.')\n"
            "            return\n\n"
            "    def _guarded_stat(path, *args, **kwargs):\n"
            "        if not getattr(_tls, 'resolving', False) and not isinstance(path, int):\n"
            "            _check_read(path, 'os.stat')\n"
            "        return _orig_stat(path, *args, **kwargs)\n\n"
            "    def _guarded_lstat(path, *args, **kwargs):\n"
            "        if not getattr(_tls, 'resolving', False) and not isinstance(path, int):\n"
            "            _check_read(path, 'os.lstat')\n"
            "        return _orig_lstat(path, *args, **kwargs)\n\n"
            "    def _guarded_walk(top, topdown=True, onerror=None, followlinks=False):\n"
            "        _check_read(top, 'os.walk')\n"
            "        return _orig_walk(top, topdown=topdown, onerror=onerror, followlinks=followlinks)\n\n"
            "    def _guarded_listdir(path='.'):\n"
            "        _check_read(path, 'os.listdir')\n"
            "        return _orig_listdir(path)\n\n"
            "    def _guarded_scandir(path='.'):\n"
            "        _check_read(path, 'os.scandir')\n"
            "        return _orig_scandir(path)\n\n"
            "    def _guarded_chdir(path):\n"
            "        _rp = _resolve_candidate(path)\n"
            "        if not _is_within(_rp, _run_dir):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına os.chdir reddedildi: {path}')\n"
            "        return _orig_chdir(path)\n\n"
            "    def _guarded_remove(path, *args, **kwargs):\n"
            "        _check_destructive(path, 'os.remove')\n"
            "        return _orig_remove(path, *args, **kwargs)\n\n"
            "    def _guarded_unlink(path, *args, **kwargs):\n"
            "        _check_destructive(path, 'os.unlink')\n"
            "        return _orig_unlink(path, *args, **kwargs)\n\n"
            "    def _guarded_rmdir(path, *args, **kwargs):\n"
            "        _check_destructive(path, 'os.rmdir')\n"
            "        return _orig_rmdir(path, *args, **kwargs)\n\n"
            "    def _guarded_rename(src, dst, *args, **kwargs):\n"
            "        _check_destructive(src, 'os.rename')\n"
            "        _check_write(dst, 'os.rename')\n"
            "        return _orig_rename(src, dst, *args, **kwargs)\n\n"
            "    def _guarded_replace(src, dst, *args, **kwargs):\n"
            "        _check_destructive(src, 'os.replace')\n"
            "        _check_write(dst, 'os.replace')\n"
            "        return _orig_replace(src, dst, *args, **kwargs)\n\n"
            "    def _guarded_mkdir(path, *args, **kwargs):\n"
            "        _check_write(path, 'os.mkdir')\n"
            "        return _orig_mkdir(path, *args, **kwargs)\n\n"
            "    def _guarded_makedirs(name, *args, **kwargs):\n"
            "        _check_write(name, 'os.makedirs')\n"
            "        return _orig_makedirs(name, *args, **kwargs)\n\n"
            "    def _guarded_system(command):\n"
            "        raise PermissionError('Güvenlik kısıtı: os.system sandbox içinde yasaklanmıştır.')\n\n"
            "    def _guarded_glob(pathname, *args, **kwargs):\n"
            "        if kwargs.get('dir_fd') is not None:\n"
            "            raise PermissionError('Güvenlik kısıtı: dir_fd ile glob.glob engellendi.')\n"
            "        _base = _extract_glob_anchor(pathname, base_dir=kwargs.get('root_dir'))\n"
            "        if not _is_read_allowed(_base):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına glob.glob reddedildi: {pathname}')\n"
            "        return _orig_glob(pathname, *args, **kwargs)\n\n"
            "    def _guarded_iglob(pathname, *args, **kwargs):\n"
            "        if kwargs.get('dir_fd') is not None:\n"
            "            raise PermissionError('Güvenlik kısıtı: dir_fd ile glob.iglob engellendi.')\n"
            "        _base = _extract_glob_anchor(pathname, base_dir=kwargs.get('root_dir'))\n"
            "        if not _is_read_allowed(_base):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına glob.iglob reddedildi: {pathname}')\n"
            "        return _orig_iglob(pathname, *args, **kwargs)\n\n"
            "    def _guarded_path_glob(self, pattern, *args, **kwargs):\n"
            "        _base = _extract_glob_anchor(pattern, base_dir=self)\n"
            "        if not _is_read_allowed(_base):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına Path.glob reddedildi: {self}')\n"
            "        return _orig_path_glob(self, pattern, *args, **kwargs)\n\n"
            "    def _guarded_path_rglob(self, pattern, *args, **kwargs):\n"
            "        _base = _extract_glob_anchor(pattern, base_dir=self)\n"
            "        if not _is_read_allowed(_base):\n"
            "            raise PermissionError(f'Güvenlik kısıtı: görev dizini dışına Path.rglob reddedildi: {self}')\n"
            "        return _orig_path_rglob(self, pattern, *args, **kwargs)\n\n"
            "    def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):\n"
            "        if level == 0 and isinstance(name, str) and (name in ('ctypes', '_ctypes') or name.startswith('ctypes.')):\n"
            "            _trusted, _ = _classify_ctypes_caller()\n"
            "            if not _trusted:\n"
            "                raise PermissionError('Güvenlik kısıtı: ctypes modülü sandbox içinde yasaklanmıştır.')\n"
            "        return _orig_import(name, globals, locals, fromlist, level)\n\n"
            "    _builtins.__import__ = _guarded_import\n"
            "    _os.stat = _guarded_stat\n"
            "    _os.lstat = _guarded_lstat\n"
            "    _os.walk = _guarded_walk\n"
            "    _os.listdir = _guarded_listdir\n"
            "    _os.scandir = _guarded_scandir\n"
            "    _os.chdir = _guarded_chdir\n"
            "    _os.remove = _guarded_remove\n"
            "    _os.unlink = _guarded_unlink\n"
            "    _os.rmdir = _guarded_rmdir\n"
            "    _os.rename = _guarded_rename\n"
            "    _os.replace = _guarded_replace\n"
            "    _os.mkdir = _guarded_mkdir\n"
            "    _os.makedirs = _guarded_makedirs\n"
            "    _os.system = _guarded_system\n"
            "    _glob.glob = _guarded_glob\n"
            "    _glob.iglob = _guarded_iglob\n"
            "    _pathlib.Path.glob = _guarded_path_glob\n"
            "    _pathlib.Path.rglob = _guarded_path_rglob\n"
            "    _sys.addaudithook(_audit_hook)\n\n"
            "    _sys.argv = [_script_path]\n"
            "    with open(_script_path, 'r', encoding='utf-8') as _sf:\n"
            "        _src = _sf.read()\n"
            "    _compiled = compile(_src, _script_path, 'exec')\n"
            "    _globals = {\n"
            "        '__name__': '__main__',\n"
            "        '__file__': _script_path,\n"
            "        '__package__': None,\n"
            "        '__cached__': None,\n"
            "    }\n"
            "    return _compiled, _globals\n\n\n"
            "_iz_compiled, _iz_globals = _iz_sandbox_bootstrap()\n"
            "del _iz_sandbox_bootstrap\n"
            "exec(_iz_compiled, _iz_globals)\n"
        )
        launcher_path.write_text(runner_source, encoding="utf-8")
        return launcher_path

    def _run_script_attempt(
        self,
        *,
        python_exe: str,
        script_path: Path,
        run_dir: Path,
        env: dict[str, str],
        stdout_log: Path,
        stderr_log: Path,
        cancel_event: Optional[threading.Event],
        launcher_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        timed_out = False
        cancelled = False
        returncode = -1
        entry_path = launcher_path if launcher_path is not None else script_path
        job_handle = self._create_windows_sandbox_job(python_exe=python_exe) if os.name == "nt" else None
        popen_kwargs: dict[str, Any] = {}
        if os.name != "nt":
            popen_kwargs["preexec_fn"] = self._posix_sandbox_preexec
        try:
            with open(stdout_log, "wb") as out_f, open(stderr_log, "wb") as err_f:
                proc = subprocess.Popen(
                    [python_exe, str(entry_path)],
                    cwd=str(run_dir),
                    env=env,
                    stdout=out_f,
                    stderr=err_f,
                    **popen_kwargs,
                )
                if job_handle is not None:
                    self._assign_windows_job_object(job_handle, proc)
                started = time.monotonic()
                while True:
                    rc = proc.poll()
                    if rc is not None:
                        returncode = rc
                        break
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2.0)
                        returncode = -1
                        break
                    if (time.monotonic() - started) >= self.timeout_sec:
                        timed_out = True
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2.0)
                        returncode = -1
                        break
                    time.sleep(0.03)
        finally:
            self._close_windows_handle(job_handle)
        stdout_txt = stdout_log.read_text(encoding="utf-8", errors="replace").strip() if stdout_log.exists() else ""
        stderr_txt = stderr_log.read_text(encoding="utf-8", errors="replace").strip() if stderr_log.exists() else ""
        return {
            "returncode": returncode,
            "timed_out": timed_out,
            "cancelled": cancelled,
            "stdout": stdout_txt,
            "stderr": stderr_txt,
        }

    def execute(
        self,
        code: str,
        extra_env: Optional[dict[str, str]] = None,
        *,
        task_id: Optional[str] = None,
        expected_outputs: Optional[list[dict[str, Any]]] = None,
        expected_type: Optional[str] = None,
        save_to_desktop: Optional[bool] = None,
        source_manifest: Optional[list[dict[str, Any]]] = None,
        cancel_event: Optional[threading.Event] = None,
        validate_pdf_layout: bool = False,
        attachments: Optional[Sequence[Any]] = None,
    ) -> dict[str, Any]:
        """Verilen Python kodunu izole görev klasöründe çalıştırır, hata türüne göre kurtarır, çıktıları doğrular ve yayımlar."""
        clean_code = (code or "").strip()
        resolved_task_id = task_id or f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        run_dir = (self.work_root / resolved_task_id).resolve()
        outputs_dir = (run_dir / "outputs").resolve()
        desktop_staging = (run_dir / "desktop_staging").resolve()
        export_staging = (run_dir / "export_staging").resolve()
        inputs_dir = (run_dir / "inputs").resolve()
        tmp_dir = (run_dir / "tmp").resolve()

        if not clean_code:
            return {
                "ok": False,
                "status": "failed",
                "task_id": resolved_task_id,
                "task_dir": str(run_dir),
                "returncode": -1,
                "stdout": "",
                "stderr": "Çalıştırılacak Python kodu boş.",
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "rejected_outputs": [],
                "warnings": ["Çalıştırılacak işlem içeriği boş veya geçersiz olduğu için yürütülmedi."],
                "excel_reports": [],
                "retry_blocked_on_partial": False,
                "recovery_log": [],
                "security_violation": False,
                "failure_diagnosis": self._build_failure_diagnosis(
                    failed_step="script_validation",
                    error_type="EmptyScriptError",
                    technical_reason="Çalıştırılacak Python kodu boş.",
                ),
            }

        run_dir.mkdir(parents=True, exist_ok=True)
        outputs_dir.mkdir(parents=True, exist_ok=True)
        desktop_staging.mkdir(parents=True, exist_ok=True)
        export_staging.mkdir(parents=True, exist_ok=True)
        inputs_dir.mkdir(parents=True, exist_ok=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)

        active_code = clean_code
        script_path = run_dir / "agent_script.py"
        script_path.write_text(active_code, encoding="utf-8")

        staged_attachments_json = self._stage_runtime_inputs(
            inputs_dir=inputs_dir,
            attachments=attachments,
            extra_env=extra_env,
        )
        env = self._build_sanitized_env(
            task_id=resolved_task_id,
            outputs_dir=outputs_dir,
            export_staging=export_staging,
            desktop_staging=desktop_staging,
            inputs_dir=inputs_dir,
            tmp_dir=tmp_dir,
            extra_env=extra_env,
            staged_attachments_json=staged_attachments_json,
        )

        stdout_log = run_dir / "_stdout.log"
        stderr_log = run_dir / "_stderr.log"

        active_python_exe = sys.executable
        active_venv_dir: Optional[str] = None
        extra_site_dirs: list[Path] = []
        required_external_packages: list[str] = []
        recovery_log: list[dict[str, Any]] = []
        failure_diagnosis: Optional[dict[str, Any]] = None
        tried_local_fixes: set[str] = set()
        tried_ext_imports: set[str] = set()
        max_recovery_attempts = 3
        security_violation = False
        sensitive_paths = (
            self._project_root,
            self.export_dir,
            self.desktop_dir,
            self.work_root,
            self.venv_root,
        )

        timed_out = False
        cancelled = False
        returncode = -1
        stdout_txt = ""
        stderr_txt = ""

        try:
            for attempt_idx in range(max_recovery_attempts + 1):
                launcher_path = self._write_sandbox_runner(
                    run_dir=run_dir,
                    script_path=script_path,
                    inputs_dir=inputs_dir,
                    outputs_dir=outputs_dir,
                    export_staging=export_staging,
                    desktop_staging=desktop_staging,
                    tmp_dir=tmp_dir,
                    extra_site_dirs=extra_site_dirs,
                    active_python_exe=active_python_exe,
                )
                attempt_res = self._run_script_attempt(
                    python_exe=active_python_exe,
                    script_path=script_path,
                    run_dir=run_dir,
                    env=env,
                    stdout_log=stdout_log,
                    stderr_log=stderr_log,
                    cancel_event=cancel_event,
                    launcher_path=launcher_path,
                )
                returncode = attempt_res["returncode"]
                timed_out = attempt_res["timed_out"]
                cancelled = attempt_res["cancelled"]
                raw_stdout_txt = attempt_res["stdout"]
                raw_stderr_txt = attempt_res["stderr"]
                stdout_txt = self.sanitize_runtime_output(
                    raw_stdout_txt,
                    sensitive_paths=sensitive_paths,
                    run_dir=run_dir,
                )
                stderr_txt = self.sanitize_runtime_output(
                    raw_stderr_txt,
                    sensitive_paths=sensitive_paths,
                    run_dir=run_dir,
                )

                if cancelled or timed_out or returncode == 0:
                    break

                if "Güvenlik kısıtı:" in raw_stderr_txt or (
                    "PermissionError" in raw_stderr_txt and "sandbox" in raw_stderr_txt.lower()
                ):
                    security_violation = True
                    last_sec_line = stderr_txt.splitlines()[-1].strip() if stderr_txt.strip() else "Güvenlik kısıtı ihlali."
                    failure_diagnosis = self._build_failure_diagnosis(
                        failed_step="sandbox_security",
                        error_type="PermissionError",
                        technical_reason=last_sec_line,
                        stderr=stderr_txt,
                        recovery_attempts=list(recovery_log),
                    )
                    break

                # Hata türüne göre kurtarma analizi
                parsed_err = self._parse_missing_import_error(raw_stderr_txt)
                if parsed_err is None or attempt_idx >= max_recovery_attempts:
                    last_line = stderr_txt.splitlines()[-1].strip() if stderr_txt.strip() else ""
                    inferred_err_type = (parsed_err or {}).get("error_type")
                    if not inferred_err_type and last_line:
                        m_exc = re.match(r"^([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))\b", last_line)
                        if m_exc:
                            inferred_err_type = m_exc.group(1)
                    tech_reason = last_line or f"Python işlemi hata koduyla sonlandı (returncode={returncode})."
                    failure_diagnosis = self._build_failure_diagnosis(
                        failed_step="script_execution",
                        error_type=inferred_err_type or "RuntimeError",
                        missing_module=(parsed_err or {}).get("missing_module"),
                        technical_reason=tech_reason,
                        stderr=stderr_txt,
                        recovery_attempts=list(recovery_log),
                    )
                    break

                err_type = str(parsed_err.get("error_type") or "ModuleNotFoundError")
                missing_mod = parsed_err.get("missing_module")
                missing_sym = parsed_err.get("missing_symbol")
                sym_from_mod = parsed_err.get("symbol_from_module")
                target_mod = (missing_mod or sym_from_mod or "").strip()

                # A) Uygulamaya ait yerel proje modülü hatası (`services.*`, `models.*`, vb.) -> İNTERNETE ÇIKMA!
                if self.is_local_project_module(target_mod):
                    fix_key = f"{target_mod}:{missing_sym or ''}"
                    if fix_key in tried_local_fixes:
                        failure_diagnosis = self._build_failure_diagnosis(
                            failed_step="local_import_resolution",
                            error_type=err_type,
                            missing_module=target_mod,
                            is_local_module=True,
                            network_used=False,
                            technical_reason=f"Yerel proje modülü '{target_mod}' düzeltme denemesine rağmen çözülemedi.",
                            stderr=stderr_txt,
                            recovery_attempts=list(recovery_log),
                        )
                        break
                    tried_local_fixes.add(fix_key)
                    local_fix = self._attempt_local_import_recovery(
                        active_code,
                        missing_module=missing_mod,
                        missing_symbol=missing_sym,
                        symbol_from_module=sym_from_mod,
                    )
                    if not local_fix.get("ok"):
                        recovery_log.append({
                            "step": "local_import_resolution",
                            "status": "failed",
                            "ok": False,
                            "error_type": err_type,
                            "missing_module": target_mod,
                            "is_local_module": True,
                            "network_used": False,
                            "reason": local_fix.get("reason"),
                        })
                        failure_diagnosis = self._build_failure_diagnosis(
                            failed_step="local_import_resolution",
                            error_type=err_type,
                            missing_module=target_mod,
                            is_local_module=True,
                            network_used=False,
                            technical_reason=str(local_fix.get("reason") or f"Yerel proje modülü '{target_mod}' bulunamadı."),
                            stderr=stderr_txt,
                            recovery_attempts=list(recovery_log),
                        )
                        break

                    # Başarılı yerel import düzeltmesi -> önceki kısmi dosyaları temizle ve aynı görevi yeniden dene
                    self._clean_staging_dirs(run_dir)
                    active_code = str(local_fix["patched_code"])
                    script_path.write_text(active_code, encoding="utf-8")
                    recovery_log.append({
                        "step": "local_import_fix",
                        "status": "recovered",
                        "ok": True,
                        "error_type": err_type,
                        "missing_module": target_mod,
                        "resolved_module": local_fix.get("resolved_module"),
                        "rewritten_symbols": local_fix.get("rewritten_symbols") or {},
                        "is_local_module": True,
                        "network_used": False,
                        "action": local_fix.get("action"),
                    })
                    continue

                # B) Gerçekten eksik üçüncü taraf (dış) paket -> Ana .venv'e dokunmadan izole sanal ortamda kur
                root_import = target_mod.split(".")[0]
                if not root_import or root_import in tried_ext_imports:
                    failure_diagnosis = self._build_failure_diagnosis(
                        failed_step="dependency_install",
                        error_type=err_type,
                        missing_module=target_mod,
                        is_local_module=False,
                        technical_reason=f"Dış bağımlılık '{target_mod}' kurulduğu halde modül yüklenemedi.",
                        stderr=stderr_txt,
                        recovery_attempts=list(recovery_log),
                    )
                    break
                tried_ext_imports.add(root_import)

                reused_venv_res = self._find_existing_isolated_venv_for_import(
                    root_import,
                    required_external_packages,
                )
                if reused_venv_res is not None:
                    pkg_spec = self._resolve_external_package_spec(root_import, skip_pypi=True)
                    required_external_packages.append(str(pkg_spec["install_spec"]))
                    venv_res = reused_venv_res
                else:
                    pkg_spec = self._resolve_external_package_spec(root_import)
                    if not pkg_spec.get("ok"):
                        recovery_log.append({
                            "step": "dependency_resolution",
                            "status": "failed",
                            "ok": False,
                            "error_type": err_type,
                            "missing_module": root_import,
                            "package_name": pkg_spec.get("package_name"),
                            "is_local_module": False,
                            "reason": pkg_spec.get("reason"),
                        })
                        failure_diagnosis = self._build_failure_diagnosis(
                            failed_step="dependency_install",
                            error_type=err_type,
                            missing_module=root_import,
                            package_name=pkg_spec.get("package_name"),
                            is_local_module=False,
                            technical_reason=str(pkg_spec.get("reason") or f"'{root_import}' paketi doğrulanamadı."),
                            stderr=stderr_txt,
                            recovery_attempts=list(recovery_log),
                        )
                        break

                    required_external_packages.append(str(pkg_spec["install_spec"]))
                    venv_res = self._ensure_isolated_venv_with_package(
                        import_name=root_import,
                        package_spec_info=pkg_spec,
                        required_packages=required_external_packages,
                        cancel_event=cancel_event,
                    )
                if not venv_res.get("ok"):
                    failed_step_name = str(venv_res.get("step") or "dependency_install")
                    recovery_log.append({
                        "step": failed_step_name,
                        "status": "failed",
                        "ok": False,
                        "error_type": err_type,
                        "missing_module": root_import,
                        "package_name": pkg_spec.get("package_name"),
                        "install_spec": pkg_spec.get("install_spec"),
                        "venv_dir": venv_res.get("venv_dir"),
                        "is_local_module": False,
                        "reason": venv_res.get("reason"),
                    })
                    failure_diagnosis = self._build_failure_diagnosis(
                        failed_step=failed_step_name,
                        error_type="PackageInstallError",
                        missing_module=root_import,
                        package_name=pkg_spec.get("package_name"),
                        install_spec=pkg_spec.get("install_spec"),
                        is_local_module=False,
                        technical_reason=str(venv_res.get("reason") or f"'{pkg_spec.get('package_name')}' paketi kurulamadı."),
                        stderr=stderr_txt,
                        recovery_attempts=list(recovery_log),
                    )
                    break

                # Kurulum ve küçük import denemesi başarılı -> kısmi dosyaları temizle, izole ortamın Python'u ile yeniden dene
                self._clean_staging_dirs(run_dir)
                active_python_exe = str(venv_res["venv_python"])
                active_venv_dir = str(venv_res["venv_dir"])
                if venv_res.get("venv_site_packages"):
                    v_sp_path = Path(str(venv_res["venv_site_packages"])).resolve()
                    if v_sp_path not in extra_site_dirs:
                        extra_site_dirs.append(v_sp_path)
                recovery_log.append({
                    "step": "external_dependency_install",
                    "status": "recovered",
                    "ok": True,
                    "error_type": err_type,
                    "missing_module": root_import,
                    "package_name": pkg_spec.get("package_name"),
                    "install_spec": pkg_spec.get("install_spec"),
                    "venv_dir": active_venv_dir,
                    "venv_python": active_python_exe,
                    "reused_venv": bool(venv_res.get("reused_venv")),
                    "reused_existing_venv": bool(venv_res.get("reused_venv")),
                    "smoke_test_ok": bool(venv_res.get("smoke_test_ok")),
                    "install_elapsed_sec": venv_res.get("install_elapsed_sec"),
                    "is_local_module": False,
                    "action": (
                        f"Dış bağımlılık '{pkg_spec.get('install_spec')}' (import: '{root_import}') "
                        f"izole sanal ortama kuruldu ve doğrulandı."
                    ),
                })
        except Exception as exc:
            exc_diag = self._build_failure_diagnosis(
                failed_step="executor_exception",
                error_type=type(exc).__name__,
                technical_reason=f"Python çalıştırma hatası: {type(exc).__name__}: {exc}",
                recovery_attempts=recovery_log,
            )
            manifest_path = self._write_manifest(run_dir, {
                "task_id": resolved_task_id,
                "status": "failed",
                "error": exc_diag["technical_reason"],
                "expected_outputs": list(expected_outputs or []),
                "source_manifest": list(source_manifest or []),
                "outputs": [],
                "rejected_outputs": [],
                "recovery_log": recovery_log,
                "failure_diagnosis": exc_diag,
            })
            return {
                "ok": False,
                "status": "failed",
                "task_id": resolved_task_id,
                "task_dir": str(run_dir),
                "manifest_path": str(manifest_path),
                "returncode": -1,
                "stdout": "",
                "stderr": exc_diag["technical_reason"],
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "rejected_outputs": [],
                "warnings": [exc_diag["user_message"]],
                "excel_reports": [],
                "retry_blocked_on_partial": False,
                "script_path": str(script_path),
                "recovery_log": recovery_log,
                "failure_diagnosis": exc_diag,
                "security_violation": security_violation,
            }

        staged_candidates = self._collect_staged_candidates(run_dir)

        if cancelled or timed_out or returncode != 0:
            fail_status = "cancelled" if cancelled else ("timed_out" if timed_out else "failed")
            if cancelled:
                fail_msg = "Python görevi kullanıcı isteğiyle iptal edildi; kısmi dosyalar yayımlanmadı."
                failure_diagnosis = self._build_failure_diagnosis(
                    failed_step="script_execution",
                    error_type="CancelledError",
                    technical_reason=fail_msg,
                    stderr=stderr_txt,
                    recovery_attempts=recovery_log,
                )
            elif timed_out:
                fail_msg = f"Python kodu zaman aşımına uğradı ({self.timeout_sec:.0f} sn); kısmi dosyalar yayımlanmadı."
                failure_diagnosis = self._build_failure_diagnosis(
                    failed_step="script_execution",
                    error_type="TimeoutError",
                    technical_reason=fail_msg,
                    stderr=stderr_txt,
                    recovery_attempts=recovery_log,
                )
            elif failure_diagnosis is not None:
                fail_msg = (
                    f"Python görevi '{failure_diagnosis.get('failed_step')}' adımında başarısız oldu "
                    f"({failure_diagnosis.get('error_type')}): {failure_diagnosis.get('reason')}"
                )
                if "user_message" not in failure_diagnosis:
                    failure_diagnosis = self._build_failure_diagnosis(
                        failed_step=str(failure_diagnosis.get("failed_step") or "script_execution"),
                        error_type=str(failure_diagnosis.get("error_type") or "RuntimeError"),
                        technical_reason=str(failure_diagnosis.get("reason") or fail_msg),
                        stderr=stderr_txt,
                        missing_module=failure_diagnosis.get("missing_module"),
                        package_name=failure_diagnosis.get("package_name"),
                        install_spec=failure_diagnosis.get("install_spec"),
                        is_local_module=failure_diagnosis.get("is_local_module"),
                        network_used=failure_diagnosis.get("network_used"),
                        recovery_attempts=list(recovery_log),
                    )
            else:
                fail_msg = f"Python işlemi hata koduyla sonlandı (returncode={returncode}); kısmi dosyalar yayımlanmadı."
                tech_line = stderr_txt.splitlines()[-1].strip() if stderr_txt.strip() else fail_msg
                failure_diagnosis = self._build_failure_diagnosis(
                    failed_step="script_execution",
                    error_type="RuntimeError",
                    technical_reason=tech_line,
                    stderr=stderr_txt,
                    recovery_attempts=recovery_log,
                )

            safe_user_warn = str(failure_diagnosis.get("user_message") or self.sanitize_user_error_text(fail_msg))
            diag_records = self._move_to_diagnostics(run_dir, staged_candidates)
            for rec in diag_records:
                rec["reason"] = fail_msg
            manifest_path = self._write_manifest(run_dir, {
                "task_id": resolved_task_id,
                "status": fail_status,
                "returncode": returncode,
                "error": fail_msg,
                "stderr": stderr_txt[:4000],
                "expected_outputs": list(expected_outputs or []),
                "source_manifest": list(source_manifest or []),
                "outputs": [],
                "rejected_outputs": diag_records,
                "retry_blocked_on_partial": bool(diag_records),
                "recovery_log": recovery_log,
                "failure_diagnosis": failure_diagnosis,
                "isolated_venv": active_venv_dir,
                "security_violation": security_violation,
            })
            return {
                "ok": False,
                "status": fail_status,
                "task_id": resolved_task_id,
                "task_dir": str(run_dir),
                "manifest_path": str(manifest_path),
                "returncode": returncode,
                "stdout": stdout_txt[:6000],
                "stderr": (stderr_txt or fail_msg)[:4000],
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "rejected_outputs": diag_records,
                "warnings": [safe_user_warn],
                "excel_reports": [],
                "retry_blocked_on_partial": bool(diag_records),
                "script_path": str(script_path),
                "recovery_log": recovery_log,
                "failure_diagnosis": failure_diagnosis,
                "isolated_venv": active_venv_dir,
                "security_violation": security_violation,
            }

        # returncode == 0 -> Önce staging içinde içerik/SHA-256 bazlı tekilleştirme ve niyet tespiti
        dedup_groups: list[dict[str, Any]] = []
        hash_index: dict[str, int] = {}
        zone_priority = {"desktop_staging": 0, "export_staging": 1, "outputs": 2, "task": 3}

        for cand in sorted(staged_candidates, key=lambda c: (zone_priority.get(c["zone"], 9), c["mtime_ns"])):
            p: Path = cand["path"]
            size = p.stat().st_size
            sha = compute_file_sha256(p) if size > 0 else f"empty:{cand['relative_path']}"
            wants_desk = (cand["zone"] == "desktop_staging") or bool(save_to_desktop)
            if sha in hash_index:
                grp = dedup_groups[hash_index[sha]]
                grp["wants_desktop"] = grp["wants_desktop"] or wants_desk
                if cand["zone"] == "desktop_staging":
                    grp["desired_name"] = p.name
                elif grp["primary"]["zone"] == "export_staging" and cand["zone"] in {"outputs", "task"}:
                    grp["desired_name"] = p.name
                grp["aliases"].append(cand)
            else:
                hash_index[sha] = len(dedup_groups)
                dedup_groups.append({
                    "primary": cand,
                    "desired_name": p.name,
                    "wants_desktop": wants_desk,
                    "aliases": [cand],
                })

        # Her grup için Excel iyileştirme (yalnızca geçerli xlsx ise) + tam yapısal/şema doğrulama
        excel_reports: list[dict[str, Any]] = []
        exec_warnings: list[str] = []
        rejected_outputs: list[dict[str, Any]] = []
        validated_groups: list[dict[str, Any]] = []

        declared_specs = list(expected_outputs or [])

        for grp in dedup_groups:
            staged_file: Path = grp["primary"]["path"]
            matched_spec: Optional[dict[str, Any]] = None
            for sp in declared_specs:
                if self._spec_matches_candidate(sp, grp["primary"]):
                    matched_spec = sp
                    break

            effective_expected_type = None
            if matched_spec is not None:
                effective_expected_type = matched_spec.get("file_type") or matched_spec.get("type")
            elif not declared_specs and expected_type:
                # Yalnızca beklenen türle uyuşan çıktılar kabul edilir; ilgisiz metin dosyası başarı sayılmaz
                effective_expected_type = expected_type

            excel_rep: Optional[dict[str, Any]] = None
            if staged_file.suffix.lower() == ".xlsx":
                pre_check = validate_output_file(staged_file)
                if pre_check["valid"]:
                    try:
                        from services.excel_formatter import polish_excel_file_with_report

                        polished_rep = polish_excel_file_with_report(staged_file)
                        excel_rep = polished_rep
                        excel_reports.append(polished_rep)
                        for w in polished_rep.get("warnings") or []:
                            if w not in exec_warnings:
                                exec_warnings.append(w)
                    except Exception as exc:
                        exec_warnings.append(
                            f"Excel biçimlendirme/doğrulama uyarısı: {type(exc).__name__}: {exc}"
                        )

            val_res = validate_output_file(
                staged_file,
                spec=matched_spec,
                expected_type="pdf" if validate_pdf_layout else effective_expected_type,
            )
            layout_errors: list[str] = []
            if validate_pdf_layout and staged_file.suffix.lower() == ".pdf" and val_res["valid"]:
                from services.pdf_export_service import inspect_pdf_visual_layout

                try:
                    layout = inspect_pdf_visual_layout(
                        staged_file, require_page_numbers=False, check_text_overlap=True,
                    )
                    layout_errors = layout["issues"]
                except Exception as exc:
                    layout_errors = [f"PDF sayfa düzeni denetlenemedi: {exc}"]
                val_res["errors"].extend(layout_errors)
                val_res["valid"] = not val_res["errors"]
            if excel_rep is not None and excel_rep.get("formula_errors"):
                val_res["valid"] = False
                err_txt = "; ".join(
                    f"{fe['sheet']}!{fe['cell']}: {fe['error']}" for fe in excel_rep["formula_errors"][:3]
                )
                val_res["errors"].append(f"Excel formül hatası saptandı: {err_txt}")

            if val_res["valid"]:
                grp["validation"] = val_res
                grp["excel_report"] = excel_rep
                grp["matched_spec"] = matched_spec
                validated_groups.append(grp)
            else:
                rejected_outputs.append({
                    "file_name": staged_file.name,
                    "relative_path": grp["primary"]["relative_path"],
                    "size_bytes": val_res["size_bytes"],
                    "sha256": val_res["sha256"],
                    "errors": list(val_res["errors"]),
                    "reason": "; ".join(val_res["errors"]),
                    **({"layout_issues": layout_errors} if layout_errors else {}),
                })

        # Beklenen açık çıktı bildirimlerini veya beklenen dosya türünü kontrol et
        missing_expected: list[str] = []
        if declared_specs:
            for sp in declared_specs:
                matched = any(
                    self._spec_matches_candidate(sp, g["primary"]) for g in validated_groups
                )
                if not matched:
                    desc = str(sp.get("path") or sp.get("file_type") or sp.get("purpose") or "bildirilen çıktı")
                    missing_expected.append(f"Beklenen çıktı doğrulanamadı veya üretilmedi: {desc}")
        elif expected_type and not validated_groups:
            missing_expected.append(
                f"Beklenen dosya türü ('.{expected_type.lstrip('.').lower()}') üretilmedi veya doğrulamadan geçemedi."
            )
        elif staged_candidates and not validated_groups:
            missing_expected.append("Üretilen tüm dosyalar yapısal doğrulamadan geçemediği için reddedildi.")

        if missing_expected:
            self._move_to_diagnostics(run_dir, staged_candidates)
            for msg in missing_expected:
                if msg not in exec_warnings:
                    exec_warnings.append(msg)
            for rej in rejected_outputs:
                for err in rej.get("errors") or []:
                    if err not in exec_warnings:
                        exec_warnings.append(err)
            fail_diag = self._build_failure_diagnosis(
                failed_step="output_validation",
                error_type="OutputValidationError",
                technical_reason="; ".join(exec_warnings),
                stderr=stderr_txt,
                recovery_attempts=recovery_log,
            )
            safe_exec_warnings = [self.sanitize_user_error_text(w) for w in exec_warnings if str(w).strip()] or [fail_diag["user_message"]]
            manifest_path = self._write_manifest(run_dir, {
                "task_id": resolved_task_id,
                "status": "validation_failed",
                "returncode": returncode,
                "expected_outputs": declared_specs,
                "expected_type": expected_type,
                "source_manifest": list(source_manifest or []),
                "outputs": [],
                "rejected_outputs": rejected_outputs,
                "warnings": exec_warnings,
                "recovery_log": recovery_log,
                "failure_diagnosis": fail_diag,
                "isolated_venv": active_venv_dir,
            })
            return {
                "ok": False,
                "status": "validation_failed",
                "task_id": resolved_task_id,
                "task_dir": str(run_dir),
                "manifest_path": str(manifest_path),
                "returncode": returncode,
                "stdout": stdout_txt[:6000],
                "stderr": (stderr_txt or "; ".join(exec_warnings))[:4000],
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "rejected_outputs": rejected_outputs,
                "warnings": safe_exec_warnings,
                "excel_reports": excel_reports,
                "retry_blocked_on_partial": False,
                "script_path": str(script_path),
                "recovery_log": recovery_log,
                "failure_diagnosis": fail_diag,
                "isolated_venv": active_venv_dir,
            }

        # Doğrulama geçti: kontrollü export ve (istenmişse) atomik çakışma-güvenli masaüstü yayımı
        created_outputs: list[dict[str, Any]] = []
        try:
            for grp in validated_groups:
                info = self._publish_validated_output(
                    grp["primary"]["path"],
                    task_id=resolved_task_id,
                    relative_path=grp["primary"]["relative_path"],
                    desired_name=grp["desired_name"],
                    wants_desktop=grp["wants_desktop"],
                    validation=grp["validation"],
                    excel_report=grp["excel_report"],
                    source_manifest=source_manifest,
                )
                created_outputs.append(info)
        except Exception as exc:
            # Yalnızca bu görevin oluşturduğu export/masaüstü dosyalarını temizle; kullanıcı dosyalarına dokunma
            for item in created_outputs:
                for path_key in ("desktop_path", "file_path"):
                    p_str = item.get(path_key)
                    if p_str:
                        try:
                            Path(p_str).unlink(missing_ok=True)
                        except OSError:
                            pass
            err_msg = f"Dosya teslimatı tamamlanamadı ({type(exc).__name__}: {exc}); indirme bağlantısı yayımlanmadı."
            exec_warnings.append(err_msg)
            self._move_to_diagnostics(run_dir, staged_candidates)
            rejected_outputs.append({
                "file_name": validated_groups[min(len(created_outputs), len(validated_groups) - 1)]["desired_name"]
                if validated_groups
                else "cikti",
                "reason": err_msg,
                "errors": [err_msg],
            })
            fail_diag = self._build_failure_diagnosis(
                failed_step="output_delivery",
                error_type=type(exc).__name__,
                technical_reason=err_msg,
                stderr=stderr_txt,
                recovery_attempts=recovery_log,
            )
            safe_delivery_warnings = [fail_diag["user_message"]]
            manifest_path = self._write_manifest(run_dir, {
                "task_id": resolved_task_id,
                "status": "delivery_failed",
                "returncode": returncode,
                "error": err_msg,
                "expected_outputs": declared_specs,
                "expected_type": expected_type,
                "source_manifest": list(source_manifest or []),
                "outputs": [],
                "rejected_outputs": rejected_outputs,
                "warnings": exec_warnings,
                "recovery_log": recovery_log,
                "failure_diagnosis": fail_diag,
                "isolated_venv": active_venv_dir,
            })
            return {
                "ok": False,
                "status": "delivery_failed",
                "task_id": resolved_task_id,
                "task_dir": str(run_dir),
                "manifest_path": str(manifest_path),
                "returncode": returncode,
                "stdout": stdout_txt[:6000],
                "stderr": (stderr_txt or err_msg)[:4000],
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "rejected_outputs": rejected_outputs,
                "warnings": safe_delivery_warnings,
                "excel_reports": excel_reports,
                "retry_blocked_on_partial": False,
                "script_path": str(script_path),
                "recovery_log": recovery_log,
                "failure_diagnosis": fail_diag,
                "isolated_venv": active_venv_dir,
            }

        created_pdfs = [o for o in created_outputs if o.get("extension") == ".pdf"]
        created_files = [o.get("desktop_path") or o["file_path"] for o in created_outputs]

        manifest_path = self._write_manifest(run_dir, {
            "task_id": resolved_task_id,
            "status": "completed",
            "returncode": returncode,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "expected_outputs": declared_specs,
            "expected_type": expected_type,
            "source_manifest": list(source_manifest or []),
            "outputs": created_outputs,
            "rejected_outputs": rejected_outputs,
            "warnings": exec_warnings,
            "recovery_log": recovery_log,
            "isolated_venv": active_venv_dir,
        })

        return {
            "ok": True,
            "status": "completed",
            "task_id": resolved_task_id,
            "task_dir": str(run_dir),
            "manifest_path": str(manifest_path),
            "returncode": returncode,
            "stdout": stdout_txt[:6000],
            "stderr": stderr_txt[:4000],
            "created_pdfs": created_pdfs,
            "created_outputs": created_outputs,
            "created_files": created_files,
            "rejected_outputs": rejected_outputs,
            "warnings": exec_warnings,
            "excel_reports": excel_reports,
            "retry_blocked_on_partial": False,
            "script_path": str(script_path),
            "effective_code": active_code,
            "recovery_log": recovery_log,
            "failure_diagnosis": None,
            "isolated_venv": active_venv_dir,
            "security_violation": False,
        }
