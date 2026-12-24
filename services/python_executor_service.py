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
from typing import Any, Optional

from services.atomic_file_delivery import atomic_deliver_file, atomic_reserve_destination
from services.output_validator import compute_file_sha256, validate_output_file
from services.pdf_export_service import resolve_user_desktop_dir, sanitize_pdf_filename

_IGNORED_INTERNAL_NAMES = {
    "agent_script.py",
    "manifest.json",
    "_stdout.log",
    "_stderr.log",
}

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
_WINDOWS_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\"`<>|]+")
_POSIX_SYS_PATH_RE = re.compile(r"/(?:Users|home|var|tmp|opt|etc|app|srv|mnt)/[^\s'\"`]+")
_SCRIPT_NAME_RE = re.compile(r"\bagent_script\.py\b")


class PythonExecutorService:
    """YZ'nin ürettiği Python kodunu izole görev klasöründe çalıştırır, hata türüne göre kurtarır ve doğrulanan çıktıları yayımlar."""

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
        pkg_dir = self._project_root / pkg_root
        if not pkg_dir.exists() or not pkg_dir.is_dir():
            return []
        found: list[str] = []
        for py_file in sorted(pkg_dir.glob("*.py")):
            if py_file.stem == "__init__":
                continue
            found.append(f"{pkg_root}.{py_file.stem}")
        return found

    def _inspect_local_module_exports(self, module_name: str) -> list[str]:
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
        if clean in _LOCAL_MODULE_ALIAS_MAP:
            cand = _LOCAL_MODULE_ALIAS_MAP[clean]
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
            smoke_env = os.environ.copy()
            smoke_env["VIRTUAL_ENV"] = str(venv_dir)
            smoke_env["PYTHONUTF8"] = "1"
            pp_parts = [str(venv_site_packages)]
            if main_site_packages.exists():
                pp_parts.append(str(main_site_packages.resolve()))
            if smoke_env.get("PYTHONPATH", "").strip():
                pp_parts.append(smoke_env["PYTHONPATH"].strip())
            smoke_env["PYTHONPATH"] = os.pathsep.join(pp_parts)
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

        smoke_base_env = os.environ.copy()
        smoke_base_env["VIRTUAL_ENV"] = str(venv_dir)
        smoke_base_env["PYTHONUTF8"] = "1"
        existing_base_pp = smoke_base_env.get("PYTHONPATH", "").strip()
        base_pp_parts = [str(venv_site_packages)]
        if main_site_packages.exists():
            base_pp_parts.append(str(main_site_packages.resolve()))
        if existing_base_pp:
            base_pp_parts.append(existing_base_pp)
        smoke_base_env["PYTHONPATH"] = os.pathsep.join(base_pp_parts)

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

        pip_env = os.environ.copy()
        pip_env["VIRTUAL_ENV"] = str(venv_dir)
        pip_env["PYTHONUTF8"] = "1"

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
        smoke_env = pip_env.copy()
        existing_pp = smoke_env.get("PYTHONPATH", "").strip()
        smoke_env["PYTHONPATH"] = (
            f"{venv_site_packages}{os.pathsep}{existing_pp}" if existing_pp else str(venv_site_packages)
        )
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
        if any(part in {"__pycache__", "diagnostics"} for part in rel_parts):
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
    ) -> dict[str, Any]:
        timed_out = False
        cancelled = False
        returncode = -1
        with open(stdout_log, "wb") as out_f, open(stderr_log, "wb") as err_f:
            proc = subprocess.Popen(
                [python_exe, str(script_path)],
                cwd=str(run_dir),
                env=env,
                stdout=out_f,
                stderr=err_f,
            )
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
    ) -> dict[str, Any]:
        """Verilen Python kodunu izole görev klasöründe çalıştırır, hata türüne göre kurtarır, çıktıları doğrular ve yayımlar."""
        clean_code = (code or "").strip()
        resolved_task_id = task_id or f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        run_dir = (self.work_root / resolved_task_id).resolve()
        outputs_dir = (run_dir / "outputs").resolve()
        desktop_staging = (run_dir / "desktop_staging").resolve()
        export_staging = (run_dir / "export_staging").resolve()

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
        self.export_dir.mkdir(parents=True, exist_ok=True)

        active_code = clean_code
        script_path = run_dir / "agent_script.py"
        script_path.write_text(active_code, encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        project_root = str(self._project_root)
        existing_pp = env.get("PYTHONPATH", "").strip()
        env["PYTHONPATH"] = f"{project_root}{os.pathsep}{existing_pp}" if existing_pp else project_root
        env["IZ_TASK_ID"] = resolved_task_id
        env["IZ_TASK_DIR"] = str(outputs_dir)
        env["IZ_OUTPUT_DIR"] = str(outputs_dir)
        env["IZ_EXPORT_DIR"] = str(export_staging)
        env["IZ_DESKTOP_DIR"] = str(desktop_staging)
        if extra_env:
            for k, v in extra_env.items():
                env[str(k)] = str(v)

        stdout_log = run_dir / "_stdout.log"
        stderr_log = run_dir / "_stderr.log"

        active_python_exe = sys.executable
        active_venv_dir: Optional[str] = None
        required_external_packages: list[str] = []
        recovery_log: list[dict[str, Any]] = []
        failure_diagnosis: Optional[dict[str, Any]] = None
        tried_local_fixes: set[str] = set()
        tried_ext_imports: set[str] = set()
        max_recovery_attempts = 3

        timed_out = False
        cancelled = False
        returncode = -1
        stdout_txt = ""
        stderr_txt = ""

        try:
            for attempt_idx in range(max_recovery_attempts + 1):
                attempt_res = self._run_script_attempt(
                    python_exe=active_python_exe,
                    script_path=script_path,
                    run_dir=run_dir,
                    env=env,
                    stdout_log=stdout_log,
                    stderr_log=stderr_log,
                    cancel_event=cancel_event,
                )
                returncode = attempt_res["returncode"]
                timed_out = attempt_res["timed_out"]
                cancelled = attempt_res["cancelled"]
                stdout_txt = attempt_res["stdout"]
                stderr_txt = attempt_res["stderr"]

                if cancelled or timed_out or returncode == 0:
                    break

                # Hata türüne göre kurtarma analizi
                parsed_err = self._parse_missing_import_error(stderr_txt)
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
                    cur_pp = env.get("PYTHONPATH", "").strip()
                    v_sp = str(venv_res["venv_site_packages"])
                    if v_sp not in cur_pp.split(os.pathsep):
                        env["PYTHONPATH"] = f"{v_sp}{os.pathsep}{cur_pp}" if cur_pp else v_sp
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
        }
