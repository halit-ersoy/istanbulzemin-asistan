"""İstanbulzemin AI — Yapay Zeka Tarafından Üretilen Python Kodunu Çalıştırma Servisi.

YZ ajanı PDF oluşturma, hesaplama, tablo işleme veya dosya üretimi gerektiğinde
kendi Python kodunu yazar ve bu servis üzerinden çalıştırır.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from services.pdf_export_service import resolve_user_desktop_dir, sanitize_pdf_filename


class PythonExecutorService:
    """YZ'nin ürettiği Python kodunu `.venv` yorumlayıcısı ile çalıştırır ve üretilen PDF'leri kaydeder."""

    def __init__(
        self,
        export_dir: Path,
        desktop_dir: Optional[Path] = None,
        work_root: Optional[Path] = None,
        timeout_sec: float = 60.0,
    ) -> None:
        self.export_dir = Path(export_dir)
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.desktop_dir = Path(desktop_dir) if desktop_dir is not None else resolve_user_desktop_dir()
        self.work_root = Path(work_root) if work_root is not None else (self.export_dir.parent / "py_runs")
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.timeout_sec = float(timeout_sec)

    @staticmethod
    def _snapshot_files(directory: Path, pattern: str = "*") -> dict[Path, int]:
        out: dict[Path, int] = {}
        if not directory.exists():
            return out
        try:
            for p in directory.glob(pattern):
                if p.is_file() and p.name != "agent_script.py" and not p.name.startswith("~$"):
                    out[p.resolve()] = p.stat().st_mtime_ns
        except OSError:
            pass
        return out

    def resolve_export_path(self, export_id: str) -> Optional[Path]:
        if not export_id or "/" in export_id or "\\" in export_id or ".." in export_id:
            return None
        candidate = (self.export_dir / export_id).resolve()
        try:
            candidate.relative_to(self.export_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.exists() and candidate.is_file() else None

    def _register_output(self, file_path: Path, desktop_path: Optional[Path] = None) -> dict[str, Any]:
        resolved = file_path.resolve()
        ext = resolved.suffix.lower() or ".bin"
        if resolved.parent == self.export_dir.resolve():
            export_id = resolved.name
            stored_path = resolved
        else:
            slug = sanitize_pdf_filename(resolved.stem, default="ai_cikti")
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            export_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:6]}{ext}"
            stored_path = self.export_dir / export_id
            shutil.copy2(resolved, stored_path)

        download_url = f"/api/export/pdf/{export_id}" if ext == ".pdf" else f"/api/export/file/{export_id}"
        return {
            "export_id": export_id,
            "file_name": desktop_path.name if desktop_path else resolved.name,
            "extension": ext,
            "file_path": str(stored_path),
            "desktop_path": str(desktop_path.resolve()) if desktop_path else None,
            "download_url": download_url,
            "size_bytes": stored_path.stat().st_size if stored_path.exists() else 0,
        }

    def execute(
        self,
        code: str,
        extra_env: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """Verilen Python kodunu izole çalışma dizininde çalıştırır ve sonuçları döner."""
        clean_code = (code or "").strip()
        if not clean_code:
            return {
                "ok": False,
                "returncode": -1,
                "stdout": "",
                "stderr": "Çalıştırılacak Python kodu boş.",
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
            }

        run_id = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        run_dir = self.work_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.desktop_dir.mkdir(parents=True, exist_ok=True)
        script_path = run_dir / "agent_script.py"
        script_path.write_text(clean_code, encoding="utf-8")

        before_export = self._snapshot_files(self.export_dir, "*")
        before_desktop = self._snapshot_files(self.desktop_dir, "*")

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        project_root = str(Path(__file__).resolve().parents[1])
        existing_pp = env.get("PYTHONPATH", "").strip()
        env["PYTHONPATH"] = f"{project_root}{os.pathsep}{existing_pp}" if existing_pp else project_root
        env["IZ_EXPORT_DIR"] = str(self.export_dir.resolve())
        env["IZ_DESKTOP_DIR"] = str(self.desktop_dir.resolve())
        if extra_env:
            for k, v in extra_env.items():
                env[str(k)] = str(v)

        try:
            proc = subprocess.run(
                [sys.executable, str(script_path)],
                cwd=str(run_dir),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_sec,
            )
            returncode = proc.returncode
            stdout_txt = (proc.stdout or "").strip()
            stderr_txt = (proc.stderr or "").strip()
        except subprocess.TimeoutExpired as exc:
            return {
                "ok": False,
                "returncode": -1,
                "stdout": str(exc.stdout or "")[:3000],
                "stderr": f"Python kodu zaman aşımına uğradı ({self.timeout_sec:.0f} sn).",
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "script_path": str(script_path),
            }
        except Exception as exc:
            return {
                "ok": False,
                "returncode": -1,
                "stdout": "",
                "stderr": f"Python çalıştırma hatası: {type(exc).__name__}: {exc}",
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "script_path": str(script_path),
            }

        after_export = self._snapshot_files(self.export_dir, "*")
        after_desktop = self._snapshot_files(self.desktop_dir, "*")
        after_run = self._snapshot_files(run_dir, "*")

        new_desktop_files = [
            p for p, mtime in after_desktop.items() if p not in before_desktop or mtime > before_desktop[p]
        ]
        new_export_files = [
            p for p, mtime in after_export.items() if p not in before_export or mtime > before_export[p]
        ]
        new_run_files = list(after_run.keys())

        excel_reports: list[dict[str, Any]] = []
        excel_report_by_path: dict[Path, dict[str, Any]] = {}
        exec_warnings: list[str] = []
        if returncode == 0:
            try:
                from services.excel_formatter import polish_excel_file_with_report

                for cand_path in [*new_desktop_files, *new_export_files, *new_run_files]:
                    if cand_path.suffix.lower() == ".xlsx":
                        rep = polish_excel_file_with_report(cand_path)
                        excel_reports.append(rep)
                        excel_report_by_path[cand_path.resolve()] = rep
                        for w in rep.get("warnings") or []:
                            if w not in exec_warnings:
                                exec_warnings.append(w)
            except Exception as exc:
                exec_warnings.append(f"Excel biçimlendirme/doğrulama uyarısı: {type(exc).__name__}: {exc}")

        created_outputs: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        matched_exports: set[Path] = set()

        def _attach_excel_meta(info: dict[str, Any], *cand_paths: Optional[Path]) -> dict[str, Any]:
            for cp in cand_paths:
                if cp is None:
                    continue
                rep = excel_report_by_path.get(cp.resolve())
                if rep is not None:
                    info["recalculated"] = bool(rep.get("recalculated", False))
                    info["formula_count"] = int(rep.get("formula_count", 0))
                    info["excel_engine"] = rep.get("engine") or "none"
                    if rep.get("warnings"):
                        info["warnings"] = list(rep["warnings"])
                    break
            return info

        for dp in sorted(new_desktop_files, key=lambda p: p.stat().st_mtime):
            matched_export: Optional[Path] = None
            dp_bytes: Optional[bytes] = None
            for ep in new_export_files:
                if ep in matched_exports:
                    continue
                if ep.name == dp.name:
                    matched_export = ep
                    break
                try:
                    if ep.stat().st_size == dp.stat().st_size:
                        if dp_bytes is None:
                            dp_bytes = dp.read_bytes()
                        if ep.read_bytes() == dp_bytes:
                            matched_export = ep
                            break
                except OSError:
                    continue
            if matched_export is not None:
                matched_exports.add(matched_export)
            info = _attach_excel_meta(self._register_output(matched_export or dp, desktop_path=dp), dp, matched_export)
            created_outputs.append(info)
            seen_names.add(dp.name)

        for ep in sorted(new_export_files, key=lambda p: p.stat().st_mtime):
            if ep not in matched_exports and ep.name not in seen_names:
                info = _attach_excel_meta(self._register_output(ep, desktop_path=None), ep)
                created_outputs.append(info)
                seen_names.add(ep.name)

        for rp in sorted(new_run_files, key=lambda p: p.stat().st_mtime):
            if rp.name not in seen_names:
                info = _attach_excel_meta(self._register_output(rp, desktop_path=None), rp)
                created_outputs.append(info)
                seen_names.add(rp.name)

        created_pdfs = [o for o in created_outputs if o.get("extension") == ".pdf"]
        created_files = [str(p) for p in new_desktop_files] + [str(p) for p in new_run_files]

        return {
            "ok": returncode == 0,
            "returncode": returncode,
            "stdout": stdout_txt[:6000],
            "stderr": stderr_txt[:4000],
            "created_pdfs": created_pdfs,
            "created_outputs": created_outputs,
            "created_files": created_files,
            "warnings": exec_warnings,
            "excel_reports": excel_reports,
            "script_path": str(script_path),
        }
