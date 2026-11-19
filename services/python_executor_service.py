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

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from services.output_validator import compute_file_sha256, validate_output_file
from services.pdf_export_service import resolve_user_desktop_dir, sanitize_pdf_filename

_IGNORED_INTERNAL_NAMES = {
    "agent_script.py",
    "manifest.json",
    "_stdout.log",
    "_stderr.log",
}


class PythonExecutorService:
    """YZ'nin ürettiği Python kodunu izole görev klasöründe çalıştırır ve doğrulanan çıktıları yayımlar."""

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
        desktop_dir.mkdir(parents=True, exist_ok=True)
        raw_name = Path(desired_name).name or "cikti.bin"
        stem = Path(raw_name).stem or "cikti"
        suffix = Path(raw_name).suffix
        candidate = desktop_dir / f"{stem}{suffix}"
        counter = 2
        while candidate.exists():
            candidate = desktop_dir / f"{stem}_{counter}{suffix}"
            counter += 1
        return candidate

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
        stored_path = (self.export_dir / export_id).resolve()
        shutil.copy2(resolved, stored_path)

        desktop_dest: Optional[Path] = None
        if wants_desktop:
            desktop_dest = self._unique_desktop_destination(self.desktop_dir, desired_name).resolve()
            shutil.copy2(resolved, desktop_dest)

        sha256 = str(validation.get("sha256") or compute_file_sha256(stored_path))
        size_bytes = stored_path.stat().st_size if stored_path.exists() else 0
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
    ) -> dict[str, Any]:
        """Verilen Python kodunu izole görev klasöründe çalıştırır, çıktıları doğrular ve yayımlar."""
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
                "warnings": ["Çalıştırılacak Python kodu boş."],
                "excel_reports": [],
                "retry_blocked_on_partial": False,
            }

        run_dir.mkdir(parents=True, exist_ok=True)
        outputs_dir.mkdir(parents=True, exist_ok=True)
        desktop_staging.mkdir(parents=True, exist_ok=True)
        export_staging.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)

        script_path = run_dir / "agent_script.py"
        script_path.write_text(clean_code, encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        project_root = str(Path(__file__).resolve().parents[1])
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
        timed_out = False
        cancelled = False
        returncode = -1

        try:
            with open(stdout_log, "wb") as out_f, open(stderr_log, "wb") as err_f:
                proc = subprocess.Popen(
                    [sys.executable, str(script_path)],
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
        except Exception as exc:
            manifest_path = self._write_manifest(run_dir, {
                "task_id": resolved_task_id,
                "status": "failed",
                "error": f"Python çalıştırma hatası: {type(exc).__name__}: {exc}",
                "expected_outputs": list(expected_outputs or []),
                "source_manifest": list(source_manifest or []),
                "outputs": [],
                "rejected_outputs": [],
            })
            return {
                "ok": False,
                "status": "failed",
                "task_id": resolved_task_id,
                "task_dir": str(run_dir),
                "manifest_path": str(manifest_path),
                "returncode": -1,
                "stdout": "",
                "stderr": f"Python çalıştırma hatası: {type(exc).__name__}: {exc}",
                "created_pdfs": [],
                "created_outputs": [],
                "created_files": [],
                "rejected_outputs": [],
                "warnings": [f"Python çalıştırma hatası: {type(exc).__name__}: {exc}"],
                "excel_reports": [],
                "retry_blocked_on_partial": False,
                "script_path": str(script_path),
            }

        stdout_txt = stdout_log.read_text(encoding="utf-8", errors="replace").strip() if stdout_log.exists() else ""
        stderr_txt = stderr_log.read_text(encoding="utf-8", errors="replace").strip() if stderr_log.exists() else ""
        staged_candidates = self._collect_staged_candidates(run_dir)

        if cancelled or timed_out or returncode != 0:
            fail_status = "cancelled" if cancelled else ("timed_out" if timed_out else "failed")
            if cancelled:
                fail_msg = "Python görevi kullanıcı isteğiyle iptal edildi; kısmi dosyalar yayımlanmadı."
            elif timed_out:
                fail_msg = f"Python kodu zaman aşımına uğradı ({self.timeout_sec:.0f} sn); kısmi dosyalar yayımlanmadı."
            else:
                fail_msg = f"Python işlemi hata koduyla sonlandı (returncode={returncode}); kısmi dosyalar yayımlanmadı."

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
                "warnings": [fail_msg],
                "excel_reports": [],
                "retry_blocked_on_partial": bool(diag_records),
                "script_path": str(script_path),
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

                        excel_rep = polish_excel_file_with_report(staged_file)
                        excel_reports.append(excel_rep)
                        for w in excel_rep.get("warnings") or []:
                            if w not in exec_warnings:
                                exec_warnings.append(w)
                    except Exception as exc:
                        exec_warnings.append(
                            f"Excel biçimlendirme/doğrulama uyarısı: {type(exc).__name__}: {exc}"
                        )

            val_res = validate_output_file(
                staged_file,
                spec=matched_spec,
                expected_type=effective_expected_type,
            )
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
                "warnings": exec_warnings,
                "excel_reports": excel_reports,
                "retry_blocked_on_partial": False,
                "script_path": str(script_path),
            }

        # Doğrulama geçti: kontrollü export ve (istenmişse) çakışma güvenli masaüstü yayımı
        created_outputs: list[dict[str, Any]] = []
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
        }
