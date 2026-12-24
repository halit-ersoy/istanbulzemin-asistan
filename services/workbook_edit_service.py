"""İstanbulzemin AI — Yüklenen Çalışma Kitaplarını Biçim ve Makro Koruyarak Düzenleme Servisi."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from openpyxl.utils import column_index_from_string, get_column_letter

from services.atomic_file_delivery import atomic_deliver_file
from services.office_desktop import office_desktop_user, office_work_root

SUPPORTED_WORKBOOK_EXTENSIONS = {".xls", ".xlsx", ".xlsm"}


def sanitize_export_filename(desired_name: str, *, fallback_ext: str = ".xls") -> str:
    raw = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(str(desired_name or "duzenlenen")).name).strip(". ")
    if not raw:
        raw = "duzenlenen"
    p = Path(raw)
    ext = p.suffix.lower() or fallback_ext
    stem = re.sub(r"\s+", "_", p.stem).strip("_") or "duzenlenen"
    return f"{stem}{ext}"
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"

_CELL_REF_RE = re.compile(
    r"(?:'([^']+)'!|([A-Za-z0-9_ÇĞİÖŞÜçğıöşü]+)!)?(\$?[A-Za-z]{1,3})(\$?\d{1,7})\b"
)
_RANGE_EXPR_RE = re.compile(
    r"(?:([A-Za-z0-9_ÇĞİÖŞÜçğıöşü '\"-]+)!)?\$?([A-Za-z]{1,3})\$?(\d+)\s*:\s*\$?([A-Za-z]{1,3})\$?(\d+)",
    re.IGNORECASE,
)


class WorkbookEditorUnavailableError(RuntimeError):
    """Hedef çalışma kitabının biçimini, çizimlerini ve VBA projesini koruyacak düzenleyici yok."""


class WorkbookEditConflictError(ValueError):
    """Hedef hücreler boş değil veya planla çakışıyor."""


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_workbook_container_magic(path: Path) -> tuple[bool, str]:
    ext = path.suffix.lower()
    if not path.is_file() or path.stat().st_size <= 0:
        return False, "Dosya bulunamadı veya boyutu 0 bayt."
    with path.open("rb") as fh:
        head = fh.read(8)
    if ext == ".xls":
        if head.startswith(OLE2_MAGIC):
            return True, ""
        if head.startswith(ZIP_MAGIC):
            return (
                False,
                "Dosya .xls uzantılı ancak içeriği ZIP/OOXML (.xlsx) biçiminde; sessiz biçim dönüşümü reddedildi.",
            )
        return False, "Dosya geçerli BIFF8 OLE2 (.xls) ikili imzasını taşımıyor."
    if ext in {".xlsx", ".xlsm"}:
        if head.startswith(ZIP_MAGIC):
            return True, ""
        return False, f"Dosya geçerli OOXML ZIP ({ext}) imzasını taşımıyor."
    return False, f"Desteklenmeyen çalışma kitabı uzantısı: {ext}"


def shift_excel_formula(formula: str, *, row_delta: int = 0, col_delta: int = 0) -> str:
    """Excel formülündeki göreli, mutlak ($A$1) ve karma ($A1 / A$1) başvuruları kaydırır."""
    raw = str(formula or "")
    if not raw.startswith("=") or (row_delta == 0 and col_delta == 0):
        return raw

    parts: list[str] = []
    pos = 0
    # Tırnaklı string sabitlerini ("..." içinde) dokunmadan koru
    n = len(raw)
    segments: list[tuple[bool, str]] = []
    in_str = False
    buf: list[str] = []
    i = 0
    while i < n:
        ch = raw[i]
        if ch == '"':
            if in_str and i + 1 < n and raw[i + 1] == '"':
                buf.append('""')
                i += 2
                continue
            if in_str:
                buf.append('"')
                segments.append((True, "".join(buf)))
                buf = []
                in_str = False
            else:
                if buf:
                    segments.append((False, "".join(buf)))
                    buf = []
                buf.append('"')
                in_str = True
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        segments.append((in_str, "".join(buf)))

    for is_literal, seg in segments:
        if is_literal:
            parts.append(seg)
            continue

        def _repl(match: re.Match[str]) -> str:
            q_sheet, u_sheet, col_tok, row_tok = match.groups()
            sheet_prefix = f"'{q_sheet}'!" if q_sheet is not None else (f"{u_sheet}!" if u_sheet is not None else "")
            col_abs = col_tok.startswith("$")
            col_letters = col_tok.lstrip("$").upper()
            row_abs = row_tok.startswith("$")
            row_num = int(row_tok.lstrip("$"))
            try:
                col_idx = column_index_from_string(col_letters)
            except Exception:
                return match.group(0)
            if col_idx > 16384 or row_num > 1048576:
                return match.group(0)
            new_col_letters = col_letters if col_abs else get_column_letter(max(1, col_idx + col_delta))
            new_row_num = row_num if row_abs else max(1, row_num + row_delta)
            c_pref = "$" if col_abs else ""
            r_pref = "$" if row_abs else ""
            return f"{sheet_prefix}{c_pref}{new_col_letters}{r_pref}{new_row_num}"

        parts.append(_CELL_REF_RE.sub(_repl, seg))
    return "".join(parts)


def parse_a1_cell(addr: str) -> tuple[str, int]:
    clean = str(addr or "").strip().replace("$", "").upper()
    m = re.fullmatch(r"([A-Z]{1,3})(\d{1,7})", clean)
    if not m:
        raise ValueError(f"Geçersiz hücre adresi: {addr}")
    return m.group(1), int(m.group(2))


def expand_a1_range(range_expr: str) -> list[str]:
    clean = str(range_expr or "").strip().replace("$", "").upper()
    if "!" in clean:
        clean = clean.split("!", 1)[1]
    if ":" not in clean:
        col_l, row_n = parse_a1_cell(clean)
        return [f"{col_l}{row_n}"]
    left, right = clean.split(":", 1)
    c1_l, r1 = parse_a1_cell(left)
    c2_l, r2 = parse_a1_cell(right)
    c1 = column_index_from_string(c1_l)
    c2 = column_index_from_string(c2_l)
    if c1 > c2 or r1 > r2:
        raise ValueError(f"Geçersiz hücre aralığı: {range_expr}")
    out: list[str] = []
    for c in range(c1, c2 + 1):
        cl = get_column_letter(c)
        for r in range(r1, r2 + 1):
            out.append(f"{cl}{r}")
    return out


class WorkbookEditService:
    """Excel çalışma kitaplarını biçim, sayfa düzeni, çizimler ve VBA projesiyle birlikte düzenler ve doğrular."""

    def __init__(
        self,
        *,
        worker_script: Optional[Path] = None,
        com_runner: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        editor_available: Optional[bool] = None,
        soffice_path: Optional[str] = None,
        readonly_xls_inspector: Optional[Callable[..., dict[str, Any]]] = None,
    ) -> None:
        self.worker_script = worker_script or (Path(__file__).resolve().parent / "workbook_com_worker.ps1")
        self._com_runner = com_runner
        self._editor_available_override = editor_available
        self._soffice_path = soffice_path
        self._readonly_xls_inspector = readonly_xls_inspector
        self._probe_cache: Optional[dict[str, Any]] = None

    def _desktop_user(self) -> str:
        return "" if self._com_runner is not None else office_desktop_user()

    def _run_worker(
        self,
        payload: dict[str, Any],
        *,
        timeout_sec: int = 120,
        input_sha256: Optional[str] = None,
    ) -> dict[str, Any]:
        if self._editor_available_override is False:
            raise WorkbookEditorUnavailableError(
                "Bu sunucu ortamında .xls/.xlsm çalışma kitaplarının biçimini, çizimlerini ve VBA projesini "
                "koruyabilen yerel Excel COM düzenleyicisi kullanılamıyor."
            )
        desktop_user = self._desktop_user()
        try:
            temp_root = office_work_root(desktop_user)
        except RuntimeError as exc:
            raise WorkbookEditorUnavailableError(str(exc)) from exc

        with tempfile.TemporaryDirectory(prefix="iz_wb_com_", dir=temp_root) as tmpdir:
            tdir = Path(tmpdir)
            action = payload.get("action")
            path_key = {"inspect": "source_path", "verify": "target_path", "edit_and_verify": "work_path",
                        "convert_currency": "work_path"}.get(action)
            if path_key is None:
                return self._invoke_worker(payload, tdir, timeout_sec, desktop_user=desktop_user)

            original = Path(payload[path_key])
            staged = tdir / f"workbook{original.suffix.lower()}"
            shutil.copyfile(original, staged)
            if input_sha256 is not None and compute_file_sha256(staged) != input_sha256:
                raise ValueError("Excel çalışma kopyasının SHA-256 özeti kaynakla eşleşmedi.")

            result = self._invoke_worker(
                {**payload, path_key: str(staged)}, tdir, timeout_sec, desktop_user=desktop_user
            )
            if action in {"edit_and_verify", "convert_currency"}:
                shutil.copyfile(staged, original)
            return result

    def _invoke_worker(
        self, payload: dict[str, Any], tdir: Path, timeout_sec: int, *, desktop_user: str = ""
    ) -> dict[str, Any]:
        if self._com_runner is not None:
            return self._com_runner(payload)
        if not self.worker_script.is_file():
            raise WorkbookEditorUnavailableError(
                f"Çalışma kitabı COM işleyici betiği bulunamadı: {self.worker_script}"
            )
        req_path = tdir / "request.json"
        resp_path = tdir / "response.json"
        req_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        script = self.worker_script
        extra_args = []
        if desktop_user:
            script = self.worker_script.with_name("workbook_desktop_launcher.ps1")
            if not script.is_file():
                raise WorkbookEditorUnavailableError("Excel masaüstü işçisi başlatma betiği bulunamadı.")
            extra_args = [
                "-WorkerPath", str(self.worker_script), "-DesktopUser", desktop_user,
                "-TimeoutSeconds", str(max(1, timeout_sec - 10)),
            ]
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-RequestPath",
            str(req_path),
            "-ResponsePath",
            str(resp_path),
            *extra_args,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                check=False,
            )
        except FileNotFoundError as exc:
            raise WorkbookEditorUnavailableError(
                "Windows PowerShell / Excel COM çalışma kitabı düzenleyicisi bu sunucu ortamında bulunamadı."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise WorkbookEditorUnavailableError(
                f"Excel COM düzenleyicisi zaman aşımına uğradı ({timeout_sec} sn)."
            ) from exc
        if not resp_path.is_file():
            err_txt = (proc.stderr or proc.stdout or "").strip()
            if "80040154" in err_txt or "Excel.Application" in err_txt or "COMException" in err_txt:
                raise WorkbookEditorUnavailableError(
                    "Bu sunucu ortamında Microsoft Excel COM nesnesi (Excel.Application) başlatılamadı; "
                    "dosya sessizce .xlsx biçimine dönüştürülmedi."
                )
            raise RuntimeError(f"Excel COM işçisi yanıt üretmedi (kod={proc.returncode}): {err_txt[:300]}")
        data = json.loads(resp_path.read_text(encoding="utf-8"))
        if not data.get("ok"):
            err_msg = str(data.get("error") or "Bilinmeyen Excel COM hatası.")
            if data.get("error_kind") == "desktop_worker":
                raise WorkbookEditorUnavailableError(err_msg)
            lower_e = err_msg.lower()
            if (
                "80040154" in lower_e
                or "excel.application" in lower_e
                or "cannot create activex" in lower_e
                or "comexception" in lower_e
                or "sınıf kaydedilmemiş" in lower_e
                or "dosyasına erişemiyor" in lower_e
                or "cannot access the file" in lower_e
                or "0x800a03ec" in lower_e
            ):
                raise WorkbookEditorUnavailableError(
                    f"Microsoft Excel COM düzenleyicisi ortamda kullanılamıyor: {err_msg}"
                )
            if err_msg.startswith("NON_EMPTY_TARGET_CELL:") or err_msg.startswith("SOURCE_CELL_NOT_FORMULA:"):
                raise WorkbookEditConflictError(err_msg)
            raise RuntimeError(err_msg)
        return data

    def check_editor_availability(self, extension: str = ".xls") -> dict[str, Any]:
        ext = f".{extension.lstrip('.').lower()}" if extension else ""
        if ext not in SUPPORTED_WORKBOOK_EXTENSIONS:
            return {
                "available": False,
                "reason": f"'{ext}' uzantısı bu yerinde çalışma kitabı düzenleyicisi tarafından desteklenmiyor.",
            }
        if self._editor_available_override is False:
            return {
                "available": False,
                "reason": (
                    "Bu sunucu ortamında .xls/.xlsm çalışma kitaplarının biçimini, çizimlerini ve VBA projesini "
                    "koruyabilen yerel Excel COM düzenleyicisi kullanılamıyor."
                ),
            }
        if ext in {".xlsx", ".xlsm"} and self._com_runner is None and self._editor_available_override is None:
            return {"available": True, "engine": "ooxml_direct"}
        if self._probe_cache is not None:
            return dict(self._probe_cache)
        if self._com_runner is None and self._editor_available_override is None:
            try:
                import winreg  # type: ignore

                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Excel.Application\CLSID"):
                    pass
                if self.worker_script.is_file():
                    self._probe_cache = {"available": True, "engine": "excel_com"}
                    return dict(self._probe_cache)
            except OSError:
                res_unavail = {
                    "available": False,
                    "reason": (
                        "Bu sunucu ortamında Microsoft Excel COM (Excel.Application) kayıtlı değil veya kullanılamıyor."
                    ),
                }
                self._probe_cache = res_unavail
                return dict(res_unavail)
            except ImportError:
                pass
        try:
            res = self._run_worker({"action": "probe"}, timeout_sec=30)
            self._probe_cache = {"available": True, "engine": "excel_com", "version": res.get("excel_version")}
            return dict(self._probe_cache)
        except WorkbookEditorUnavailableError as exc:
            return {"available": False, "reason": str(exc)}
        except Exception as exc:
            return {"available": False, "reason": str(exc)}

    def _try_inspect_xls_readonly_fallback(
        self,
        source_path: Path,
        *,
        focus_sheet: Optional[str],
        scan_start_row: int,
        scan_end_row: int,
        max_cols: int,
        sentinel_cells: Sequence[str],
    ) -> Optional[dict[str, Any]]:
        """Excel COM yoksa orijinal .xls dosyasına dokunmadan geçici kopya üzerinden salt-okunur formül incelemesi yapar."""
        if self._readonly_xls_inspector is not None:
            return self._readonly_xls_inspector(
                source_path=source_path,
                focus_sheet=focus_sheet or "",
                scan_start_row=scan_start_row,
                scan_end_row=scan_end_row,
                max_cols=max_cols,
                sentinel_cells=list(sentinel_cells),
            )
        soffice = self._soffice_path or shutil.which("soffice") or shutil.which("libreoffice")
        if not soffice:
            return None
        from services.excel_ooxml_service import inspect_xlsx_ooxml

        with tempfile.TemporaryDirectory(prefix="iz_xls_ro_") as tmpdir:
            tdir = Path(tmpdir)
            temp_xls = tdir / f"readonly_copy{source_path.suffix.lower()}"
            shutil.copy2(source_path, temp_xls)
            try:
                proc = subprocess.run(
                    [soffice, "--headless", "--convert-to", "xlsx", "--outdir", str(tdir), str(temp_xls)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            except Exception:
                return None
            if proc.returncode != 0:
                return None
            converted = tdir / "readonly_copy.xlsx"
            if not converted.is_file():
                cands = list(tdir.glob("*.xlsx"))
                if not cands:
                    return None
                converted = cands[0]
            try:
                snap = inspect_xlsx_ooxml(
                    converted,
                    focus_sheet=focus_sheet or "",
                    scan_start_row=scan_start_row,
                    scan_end_row=scan_end_row,
                    max_cols=int(max_cols),
                    sentinel_cells=list(sentinel_cells),
                )
                return {"snapshot": snap, "inspection_engine": "soffice_readonly"}
            except Exception:
                return None

    def inspect_workbook(
        self,
        source_path: Path,
        *,
        expected_sha256: Optional[str] = None,
        focus_sheet: Optional[str] = None,
        target_row_hint: Optional[int] = None,
        scan_start_row: Optional[int] = None,
        scan_end_row: Optional[int] = None,
        max_cols: int = 24,
        sentinel_cells: Optional[Sequence[str]] = None,
    ) -> dict[str, Any]:
        path = Path(source_path)
        magic_ok, magic_err = check_workbook_container_magic(path)
        if not magic_ok:
            raise ValueError(magic_err)
        actual_sha = compute_file_sha256(path)
        if expected_sha256 and actual_sha != expected_sha256:
            raise ValueError(
                f"Kaynak dosya bütünlük özeti eşleşmedi (beklenen={expected_sha256[:12]}..., gerçek={actual_sha[:12]}...)."
            )
        if scan_start_row is None or scan_end_row is None:
            hint = int(target_row_hint or 30)
            s_start = max(1, hint - 15)
            s_end = max(s_start + 15, hint + 15)
        else:
            s_start = int(scan_start_row)
            s_end = int(scan_end_row)
        if path.suffix.lower() in {".xlsx", ".xlsm"} and self._com_runner is None and self._editor_available_override is None:
            from services.excel_ooxml_service import inspect_xlsx_ooxml

            snap = inspect_xlsx_ooxml(
                path,
                focus_sheet=focus_sheet or "",
                scan_start_row=s_start,
                scan_end_row=s_end,
                max_cols=int(max_cols),
                sentinel_cells=list(sentinel_cells or []),
            )
            return {
                "source_path": str(path),
                "source_sha256": actual_sha,
                "extension": path.suffix.lower(),
                "snapshot": snap,
            }
        try:
            resp = self._run_worker(
                {
                    "action": "inspect",
                    "source_path": str(path),
                    "focus_sheet": str(focus_sheet or ""),
                    "scan_start_row": s_start,
                    "scan_end_row": s_end,
                    "max_cols": int(max_cols),
                    "sentinel_cells": list(sentinel_cells or []),
                },
                input_sha256=actual_sha,
            )
            return {
                "source_path": str(path),
                "source_sha256": actual_sha,
                "extension": path.suffix.lower(),
                "snapshot": resp.get("snapshot") or {},
            }
        except WorkbookEditorUnavailableError as exc:
            if path.suffix.lower() == ".xls" and self._com_runner is None:
                fb = self._try_inspect_xls_readonly_fallback(
                    path,
                    focus_sheet=focus_sheet,
                    scan_start_row=s_start,
                    scan_end_row=s_end,
                    max_cols=int(max_cols),
                    sentinel_cells=list(sentinel_cells or []),
                )
                if fb and fb.get("snapshot"):
                    return {
                        "source_path": str(path),
                        "source_sha256": actual_sha,
                        "extension": path.suffix.lower(),
                        "snapshot": fb["snapshot"],
                        "inspection_engine": str(fb.get("inspection_engine") or "soffice_readonly"),
                        "readonly_fallback": True,
                    }
                raise WorkbookEditorUnavailableError(
                    "Excel COM veya yedek salt-okunur formül denetleyicisi (soffice/LibreOffice) kullanılamadığı için "
                    ".xls dosyasının formül katmanı okunamadı; xlrd yalnızca önbelleğe alınmış değerleri okuduğu için "
                    "formül incelemesinde kullanılmadı."
                ) from exc
            raise

    def analyze_extend_formulas_request(
        self,
        *,
        source_path: Path,
        expected_sha256: Optional[str] = None,
        sheet_name: str = "Rapor",
        end_row: Optional[int] = None,
        start_row: Optional[int] = None,
        explicit_columns: Optional[Sequence[str]] = None,
        source_row: Optional[int] = None,
        explicit_operations: Optional[Sequence[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Hedef sayfadaki boş bandı, önceki formül sütunlarını, alt toplamları ve belirsizlikleri inceler."""
        hint = int(end_row or source_row or 30)
        s_start = max(1, (int(start_row) if start_row else hint - 14) - 8)
        s_end = (int(end_row) if end_row else hint) + 18
        inspected = self.inspect_workbook(
            source_path,
            expected_sha256=expected_sha256,
            focus_sheet=sheet_name,
            scan_start_row=s_start,
            scan_end_row=s_end,
            max_cols=24,
        )
        snap = inspected["snapshot"]
        focus = snap.get("focus_sheet") or {}
        band_rows = {int(r["row"]): r for r in (focus.get("band_rows") or [])}

        # Açık işlem listesi geldiyse doğrudan belirsizlik yok sayıp sentinel hazırla
        if explicit_operations:
            resolved_sheet = str(focus.get("sheet_name") or sheet_name)
            footer_sentinels = self._find_footer_total_cells(band_rows)
            return {
                "ambiguous": False,
                "inspection": inspected,
                "sheet_name": resolved_sheet,
                "operations": list(explicit_operations),
                "sentinel_cells": footer_sentinels,
            }

        eff_end = int(end_row or 0)
        # Boş satır bloğunu bul (eff_end öncesinde)
        empty_rows_before_end: list[int] = []
        if eff_end > 0:
            cur = eff_end
            while cur >= 1 and cur in band_rows and not (band_rows[cur].get("non_empty")):
                empty_rows_before_end.append(cur)
                cur -= 1
            empty_rows_before_end.sort()
        inferred_start = int(start_row) if start_row else (empty_rows_before_end[0] if empty_rows_before_end else None)
        last_populated_above = (inferred_start - 1) if inferred_start and inferred_start > 1 else None

        # Önceki 5 satırdaki formül sütunlarını ve formül örüntülerini çıkar
        formula_cols_recent: dict[str, list[dict[str, Any]]] = {}
        if last_populated_above:
            for r in range(max(1, last_populated_above - 5), last_populated_above + 1):
                row_info = band_rows.get(r)
                if not row_info:
                    continue
                for c in row_info.get("non_empty") or []:
                    if c.get("has_formula"):
                        formula_cols_recent.setdefault(str(c["column"]), []).append(
                            {"row": r, "cell": c["cell"], "formula": c["formula"], "r1c1": c["r1c1"]}
                        )

        # Boş bandın altındaki kayıt ve dip toplam satırlarını tespit et
        records_after: list[int] = []
        footer_sentinels = self._find_footer_total_cells(band_rows)
        if eff_end > 0:
            for r_num, r_obj in sorted(band_rows.items()):
                if r_num > eff_end and (r_obj.get("non_empty")):
                    records_after.append(r_num)

        # Kullanıcı sütunları ve kaynak satırı açık seçmediyse örüntü belirsiz mi kontrol et
        clean_cols = [str(c).strip().upper() for c in (explicit_columns or []) if str(c).strip()]
        ambiguous_reasons: list[str] = []
        if not clean_cols:
            if not formula_cols_recent:
                ambiguous_reasons.append("Hedef aralığın hemen üstünde kopyalanacak tutarlı bir formül sütunu bulunamadı.")
            else:
                # Son satırda farklılaşan veya kısmi sütunlar var mı?
                immediate_cols = {
                    col for col, items in formula_cols_recent.items()
                    if any(it["row"] == last_populated_above for it in items)
                }
                earlier_only_cols = set(formula_cols_recent.keys()) - immediate_cols
                if len(formula_cols_recent) > 1:
                    # Birden fazla sütunda formül var ve örüntüler karışık olabilir (örn. I4179=+$F$4087 vs I4178=69.291667)
                    mixed_cols = []
                    for col, items in formula_cols_recent.items():
                        r1c1_set = {it["r1c1"] for it in items}
                        if len(r1c1_set) > 1 or len(items) < min(4, len(range(max(1, (last_populated_above or 1) - 4), (last_populated_above or 1) + 1))):
                            mixed_cols.append(col)
                    if mixed_cols or earlier_only_cols or len(immediate_cols) >= 2:
                        ambiguous_reasons.append(
                            f"Üstteki satırlarda birden fazla formül sütunu ({', '.join(sorted(formula_cols_recent.keys()))}) "
                            f"ve satırlar arasında değişen sabit/formül karışımı saptandı."
                        )
        if ambiguous_reasons or not inferred_start or not eff_end or eff_end < inferred_start:
            sheet_lbl = str(focus.get("sheet_name") or sheet_name)
            row_desc = f"{inferred_start}:{eff_end}" if (inferred_start and eff_end) else f"…:{eff_end or '?'}"
            sample_lines: list[str] = []
            for col in sorted(formula_cols_recent.keys()):
                last_it = formula_cols_recent[col][-1]
                sample_lines.append(f"`{sheet_lbl}!{last_it['cell']}` = `{last_it['formula']}`")
            rec_note = (
                f" Boş aralığın altında {min(records_after)}. satırdan itibaren mevcut kayıtlar devam ediyor"
                if records_after
                else ""
            )
            tot_rows = sorted({parse_a1_cell(c)[1] for c in footer_sentinels})
            tot_note = (
                f" ve {tot_rows[-1]}. satırda dip toplam formülleri bulunuyor (bunlara dokunulmayacak)."
                if tot_rows
                else "."
            )
            opt_jm = (
                f"{sheet_lbl}!J{inferred_start}:J{eff_end} ve {sheet_lbl}!M{inferred_start}:M{eff_end} aralığına "
                f"{last_populated_above}. satırdaki çarpım formüllerini uzat"
                if inferred_start and last_populated_above and {"J", "M"}.issubset(formula_cols_recent.keys())
                else ""
            )
            opt_ijm = (
                f"{sheet_lbl}!I{inferred_start}:I{eff_end}, J{inferred_start}:J{eff_end} ve M{inferred_start}:M{eff_end} "
                f"aralıklarına {last_populated_above}. satırdaki formülleri uzat"
                if inferred_start and last_populated_above and {"I", "J", "M"}.issubset(formula_cols_recent.keys())
                else ""
            )
            options = [x for x in (opt_jm, opt_ijm) if x]
            question_txt = (
                f"**{sheet_lbl}** sayfasında `{row_desc}` aralığı boş"
                + (f" ({rec_note.strip()}{tot_note})" if (rec_note or tot_note != ".") else ".")
                + "\n\nÜst satırlarda birden fazla formül örüntüsü görünüyor:\n"
                + "\n".join(f"- {s}" for s in sample_lines[:6])
                + "\n\nGörünümü, alt kayıtları ve dip toplamları bozmamak için lütfen **tam hedef hücre aralığını / sütunları** ve "
                  "**hangi kaynak satırdaki formüllerin uzatılacağını** belirtir misiniz?"
            )
            return {
                "ambiguous": True,
                "inspection": inspected,
                "sheet_name": sheet_lbl,
                "inferred_start_row": inferred_start,
                "end_row": eff_end or None,
                "last_populated_row": last_populated_above,
                "formula_columns": formula_cols_recent,
                "footer_sentinels": footer_sentinels,
                "clarification_question": question_txt,
                "clarification_options": options,
                "reasons": ambiguous_reasons or ["Hedef aralık ve kaynak formül seçimi netleştirilmeli."],
            }

        # Net tek örüntü durumu: operasyonları oluştur
        src_r = int(source_row or last_populated_above)
        ops = []
        for col in clean_cols:
            ops.append(
                {
                    "sheet_name": str(focus.get("sheet_name") or sheet_name),
                    "operation": "extend_formulas",
                    "source_cell": f"{col}{src_r}",
                    "target_cells": [f"{col}{r}" for r in range(inferred_start, eff_end + 1)],
                    "allow_overwrite": False,
                }
            )
        return {
            "ambiguous": False,
            "inspection": inspected,
            "sheet_name": str(focus.get("sheet_name") or sheet_name),
            "operations": ops,
            "sentinel_cells": footer_sentinels,
        }

    @staticmethod
    def _find_footer_total_cells(band_rows: dict[int, dict[str, Any]]) -> list[str]:
        sentinels: list[str] = []
        for r_num in sorted(band_rows.keys(), reverse=True):
            row_obj = band_rows[r_num]
            for c in row_obj.get("non_empty") or []:
                f = str(c.get("formula") or "")
                if f.startswith("=") and ("SUM(" in f.upper() or r_num >= max(band_rows.keys()) - 6):
                    sentinels.append(str(c["cell"]))
            if len(sentinels) >= 12:
                break
        return sentinels

    def build_operations_from_plan(
        self,
        *,
        sheet_name: str = "Rapor",
        operations: Optional[Sequence[dict[str, Any]]] = None,
        target_range: Optional[str] = None,
        columns: Optional[Sequence[str]] = None,
        start_row: Optional[int] = None,
        end_row: Optional[int] = None,
        source_row: Optional[int] = None,
        source_range: Optional[str] = None,
        operation: str = "extend_formulas",
        allow_overwrite: bool = False,
    ) -> list[dict[str, Any]]:
        """Yapılandırılmış değişiklik planını hücre bazlı atomik işlem listesine dönüştürür."""
        built: list[dict[str, Any]] = []
        if operations:
            for item in operations:
                if not isinstance(item, dict):
                    continue
                sh = str(item.get("sheet_name") or item.get("sheet") or sheet_name).strip() or sheet_name
                op_kind = str(item.get("operation") or operation).strip().lower()
                if op_kind == "extend_formula":
                    op_kind = "extend_formulas"
                ovr = bool(item.get("allow_overwrite", allow_overwrite))
                t_cells_raw = item.get("target_cells")
                t_range_raw = item.get("target_range")
                targets: list[str] = []
                if isinstance(t_cells_raw, (list, tuple)):
                    targets = [f"{col}{row}" for col, row in (parse_a1_cell(c) for c in t_cells_raw)]
                elif t_range_raw:
                    for part in re.split(r"[,;]+", str(t_range_raw)):
                        p = part.strip()
                        if p:
                            targets.extend(expand_a1_range(p))
                elif item.get("columns") and item.get("start_row") and item.get("end_row"):
                    for col in item["columns"]:
                        cl = str(col).strip().upper()
                        for r in range(int(item["start_row"]), int(item["end_row"]) + 1):
                            targets.append(f"{cl}{r}")
                src_cell = str(item.get("source_cell") or "").strip().upper()
                if op_kind == "extend_formulas" and not src_cell:
                    if item.get("source_row") and targets:
                        first_col, _ = parse_a1_cell(targets[0])
                        src_cell = f"{first_col}{int(item['source_row'])}"
                if not targets:
                    continue
                if op_kind == "extend_formulas":
                    # Hedef sütunlara göre grupla ki her sütun kendi source_row hücresini kullansın
                    by_col: dict[str, list[str]] = {}
                    for tc in targets:
                        cl, _ = parse_a1_cell(tc)
                        by_col.setdefault(cl, []).append(tc)
                    for cl, cl_cells in by_col.items():
                        sc = src_cell if len(by_col) == 1 and src_cell else (
                            f"{cl}{parse_a1_cell(src_cell)[1]}" if src_cell else (
                                f"{cl}{int(item['source_row'])}" if item.get("source_row") else ""
                            )
                        )
                        if not sc:
                            raise ValueError(f"{sh}!{cl} için kaynak formül hücresi belirtilmedi.")
                        built.append(
                            {
                                "sheet_name": sh,
                                "operation": op_kind,
                                "source_cell": sc,
                                "target_cells": cl_cells,
                                "allow_overwrite": ovr,
                            }
                        )
                else:
                    built.append(
                        {
                            "sheet_name": sh,
                            "operation": op_kind,
                            "target_cells": targets,
                            "formula": item.get("formula"),
                            "value": item.get("value"),
                            "allow_overwrite": ovr,
                        }
                    )
            return built

        # Düz parametrelerden üret
        targets_by_sheet_col: dict[tuple[str, str], list[str]] = {}
        if target_range:
            for m in _RANGE_EXPR_RE.finditer(str(target_range)):
                m_sheet, c1_l, r1_s, c2_l, r2_s = m.groups()
                sh = (m_sheet or sheet_name).strip(" '\"") or sheet_name
                c1 = column_index_from_string(c1_l.upper())
                c2 = column_index_from_string(c2_l.upper())
                for c in range(min(c1, c2), max(c1, c2) + 1):
                    cl = get_column_letter(c)
                    for r in range(min(int(r1_s), int(r2_s)), max(int(r1_s), int(r2_s)) + 1):
                        targets_by_sheet_col.setdefault((sh, cl), []).append(f"{cl}{r}")
        elif columns and start_row and end_row:
            for col in columns:
                cl = str(col).strip().upper()
                if not re.fullmatch(r"[A-Z]{1,3}", cl):
                    continue
                for r in range(int(start_row), int(end_row) + 1):
                    targets_by_sheet_col.setdefault((sheet_name, cl), []).append(f"{cl}{r}")

        src_by_col: dict[str, str] = {}
        if source_range:
            for tok in re.split(r"[,;\s]+", str(source_range).strip()):
                if not tok:
                    continue
                if "!" in tok:
                    tok = tok.split("!", 1)[1]
                try:
                    cl, rn = parse_a1_cell(tok)
                    src_by_col[cl] = f"{cl}{rn}"
                except ValueError:
                    pass

        for (sh, cl), cl_cells in targets_by_sheet_col.items():
            sc = src_by_col.get(cl) or (f"{cl}{int(source_row)}" if source_row else "")
            if operation == "extend_formulas" and not sc:
                raise ValueError(f"{sh}!{cl} için kaynak formül satırı/hücresi belirtilmedi.")
            built.append(
                {
                    "sheet_name": sh,
                    "operation": operation,
                    "source_cell": sc,
                    "target_cells": cl_cells,
                    "allow_overwrite": allow_overwrite,
                }
            )
        return built

    def convert_currency_verified(
        self, source_path: Path, expected_sha256: str, scope: str, rate: float, work_dir: Path,
    ) -> dict[str, Any]:
        if scope not in {"all", "report"}:
            raise ValueError("Dönüşüm kapsamı tanımlı değil.")
        valid, reason = check_workbook_container_magic(source_path)
        if not valid:
            raise ValueError(reason)
        work_dir.mkdir(parents=True, exist_ok=True)
        work_copy = work_dir / f"usd{source_path.suffix.lower()}"
        shutil.copyfile(source_path, work_copy)
        try:
            result = self._run_worker(
                {"action": "convert_currency", "work_path": str(work_copy), "scope": scope, "rate": rate},
                input_sha256=expected_sha256, timeout_sec=180,
            )
        except RuntimeError as exc:
            code, _, detail = str(exc).partition(":")
            if code == "FX_NO_MONEY_HEADERS":
                raise ValueError(f"{detail or 'Seçilen sayfalarda'} parasal sütunlar güvenle tanımlanamadı.") from exc
            if code == "FX_VERIFICATION":
                raise ValueError(f"USD sonuçları veya değişmeden kalması gereken değerler doğrulanamadı. İlk hücreler: {detail}.") from exc
            if code == "FX_STRUCTURE":
                raise ValueError("Kaydedilen dosyada çalışma kitabı yapısı doğrulanamadı.") from exc
            raise
        if (not result.get("converted_cells") or compute_file_sha256(source_path) != expected_sha256
                or not check_workbook_container_magic(work_copy)[0]):
            raise ValueError("Dönüşüm sonrası kaynak veya dosya biçimi doğrulanamadı.")
        return {"valid": True, "work_copy_path": str(work_copy), "converted_cells": int(result["converted_cells"]),
                "converted_sheets": result["converted_sheets"]}

    def apply_and_verify_edit(
        self,
        *,
        source_path: Path,
        expected_sha256: Optional[str] = None,
        operations: Sequence[dict[str, Any]],
        work_dir: Path,
        focus_sheet: Optional[str] = None,
        sentinel_cells: Optional[Sequence[str]] = None,
        post_save_verifier: Optional[Callable[[dict[str, Any]], list[str]]] = None,
    ) -> dict[str, Any]:
        """Orijinal dosyayı salt okunur tutarak çalışma kopyası üzerinde değişikliği uygular ve yeniden açarak doğrular."""
        src = Path(source_path)
        magic_ok, magic_err = check_workbook_container_magic(src)
        if not magic_ok:
            return {
                "valid": False,
                "errors": [magic_err],
                "warnings": [],
                "checks": {"container_magic": False},
            }

        sha_before = compute_file_sha256(src)
        if expected_sha256 and sha_before != expected_sha256:
            return {
                "valid": False,
                "errors": [
                    f"Kaynak dosya bütünlük doğrulaması başarısız: beklenen SHA-256={expected_sha256[:12]}..., "
                    f"mevcut={sha_before[:12]}..."
                ],
                "warnings": [],
                "checks": {"source_sha256_before": False},
            }

        if not operations:
            return {
                "valid": False,
                "errors": ["Uygulanacak yapılandırılmış değişiklik planı boş."],
                "warnings": [],
                "checks": {"plan_nonempty": False},
            }

        work_dir.mkdir(parents=True, exist_ok=True)
        work_copy = work_dir / src.name
        if work_copy.resolve() == src.resolve():
            work_copy = work_dir / f"copy_{src.name}"
        shutil.copy2(src, work_copy)

        eff_focus = focus_sheet or str(operations[0].get("sheet_name") or "")
        all_rows = [
            parse_a1_cell(tc)[1]
            for op in operations
            for tc in (op.get("target_cells") or [])
        ]
        if all_rows:
            min_r, max_r = min(all_rows), max(all_rows)
            s_start = max(1, min_r - 8)
            s_end = max_r + 16
        else:
            s_start, s_end = 1, 40

        # Komşuluk ve hedef dışı sentinel hücreleri belirle
        sentinel_set: list[str] = list(dict.fromkeys(str(s).strip().upper() for s in (sentinel_cells or []) if str(s).strip()))
        target_set = {
            f"{str(op.get('sheet_name') or eff_focus).strip().upper()}!{str(tc).strip().upper()}"
            for op in operations
            for tc in (op.get("target_cells") or [])
        }
        if all_rows and eff_focus:
            max_r = max(all_rows)
            min_r = min(all_rows)
            for col in ("E", "G", "H", "I", "J", "K", "L", "M"):
                for extra_r in (min_r - 1, max_r + 1, max_r + 2):
                    if extra_r >= 1:
                        cand = f"{col}{extra_r}"
                        if f"{eff_focus.upper()}!{cand}" not in target_set and cand not in sentinel_set:
                            sentinel_set.append(cand)

        if src.suffix.lower() in {".xlsx", ".xlsm"} and self._com_runner is None and self._editor_available_override is None:
            from services.excel_ooxml_service import edit_xlsx_ooxml

            try:
                worker_res = edit_xlsx_ooxml(
                    src,
                    work_copy,
                    operations,
                    focus_sheet=eff_focus,
                    scan_start_row=s_start,
                    scan_end_row=s_end,
                    max_cols=24,
                    sentinel_cells=sentinel_set,
                )
            except RuntimeError as exc:
                err_msg = str(exc)
                if err_msg.startswith("NON_EMPTY_TARGET_CELL:") or err_msg.startswith("SOURCE_CELL_NOT_FORMULA:"):
                    raise WorkbookEditConflictError(err_msg) from exc
                raise
        else:
            worker_res = self._run_worker(
                {
                    "action": "edit_and_verify",
                    "work_path": str(work_copy),
                    "focus_sheet": eff_focus,
                    "scan_start_row": s_start,
                    "scan_end_row": s_end,
                    "max_cols": 24,
                    "sentinel_cells": sentinel_set,
                    "operations": list(operations),
                },
                input_sha256=sha_before,
            )

        # Kaynak dosya kesinlikle değişmemiş olmalı
        sha_after_source = compute_file_sha256(src)
        errors: list[str] = []
        warnings: list[str] = []
        checks: dict[str, bool] = {}

        checks["source_unchanged"] = sha_after_source == sha_before
        if not checks["source_unchanged"]:
            errors.append("Kaynak dosyanın SHA-256 özeti işlem sırasında değişti.")

        # Çıktı uzantısı ve konteyner imzası kaynakla birebir aynı olmalı
        out_magic_ok, out_magic_err = check_workbook_container_magic(work_copy)
        checks["output_extension_preserved"] = work_copy.suffix.lower() == src.suffix.lower()
        checks["output_container_magic"] = out_magic_ok
        if not checks["output_extension_preserved"]:
            errors.append(
                f"Çıktı biçimi değişti: kaynak={src.suffix.lower()}, çıktı={work_copy.suffix.lower()}."
            )
        if not out_magic_ok:
            errors.append(out_magic_err)

        before_snap = worker_res.get("before_snapshot") or {}
        after_snap = worker_res.get("after_snapshot") or {}

        # Yapısal eşitlik kontrolleri (sekmeler, sıralama, görünürlük, VBA, çizim nesneleri, adlar, düzen)
        b_sheets = before_snap.get("sheets") or []
        a_sheets = after_snap.get("sheets") or []
        checks["file_format_preserved"] = before_snap.get("file_format") == after_snap.get("file_format")
        if not checks["file_format_preserved"]:
            errors.append(
                f"Excel dosya biçim kodu değişti ({before_snap.get('file_format')} -> {after_snap.get('file_format')})."
            )

        b_sheet_sig = [(s.get("name"), s.get("visible"), s.get("shapes_count"), s.get("orientation"), s.get("print_area")) for s in b_sheets]
        a_sheet_sig = [(s.get("name"), s.get("visible"), s.get("shapes_count"), s.get("orientation"), s.get("print_area")) for s in a_sheets]
        checks["sheets_and_shapes_preserved"] = b_sheet_sig == a_sheet_sig
        if not checks["sheets_and_shapes_preserved"]:
            errors.append(
                f"Çalışma kitabı sekmeleri, görünürlük, çizim nesneleri veya sayfa yazdırma ayarları değişti "
                f"(önce={len(b_sheets)} sekme, sonra={len(a_sheets)} sekme)."
            )

        checks["vba_project_preserved"] = before_snap.get("has_vb_project") == after_snap.get("has_vb_project")
        if not checks["vba_project_preserved"]:
            errors.append(
                f"VBA projesi durumu korunamadı ({before_snap.get('has_vb_project')} -> {after_snap.get('has_vb_project')})."
            )

        checks["named_ranges_preserved"] = (before_snap.get("names") or []) == (after_snap.get("names") or [])
        if not checks["named_ranges_preserved"]:
            errors.append("Tanımlı adlar (adlandırılmış aralıklar) değişti.")

        b_focus = before_snap.get("focus_sheet") or {}
        a_focus = after_snap.get("focus_sheet") or {}
        checks["col_widths_preserved"] = (b_focus.get("col_widths") or {}) == (a_focus.get("col_widths") or {})
        checks["row_heights_preserved"] = (b_focus.get("row_heights") or {}) == (a_focus.get("row_heights") or {})
        if not checks["col_widths_preserved"] or not checks["row_heights_preserved"]:
            errors.append("Hedef sayfanın sütun genişlikleri veya satır yükseklikleri değişti.")

        # Biçim farkı yok
        format_diffs = list(worker_res.get("format_diffs") or [])
        checks["cell_formatting_preserved"] = len(format_diffs) == 0
        if format_diffs:
            errors.append(f"Hedef hücre biçimleri değişti: {', '.join(format_diffs[:4])}")

        # Hedef hücre formüllerini bağımsız Python R1C1/A1 kaydırıcısıyla da doğrula
        applied_changes = list(worker_res.get("applied_changes") or [])
        b_band_map: dict[str, dict[str, Any]] = {}
        for row_obj in b_focus.get("band_rows") or []:
            for cell_obj in row_obj.get("non_empty") or []:
                b_band_map[f"{b_focus.get('sheet_name', '').upper()}!{str(cell_obj['cell']).upper()}"] = cell_obj

        formula_mismatches: list[str] = []
        for chg in applied_changes:
            sh = str(chg.get("sheet") or "").upper()
            dst_addr = str(chg.get("cell") or "")
            after_f = str(chg.get("after_formula") or "")
            if chg.get("operation") == "extend_formulas":
                src_addr = str(chg.get("source_cell") or "").upper()
                src_info = b_band_map.get(f"{sh}!{src_addr}")
                if src_info and str(src_info.get("formula") or "").startswith("="):
                    _, s_row = parse_a1_cell(src_addr)
                    _, d_row = parse_a1_cell(dst_addr)
                    expected_f = shift_excel_formula(str(src_info["formula"]), row_delta=(d_row - s_row))
                    if after_f != expected_f:
                        formula_mismatches.append(f"{chg['sheet']}!{dst_addr}: beklenen={expected_f}, gerçek={after_f}")
                elif not after_f.startswith("="):
                    formula_mismatches.append(f"{chg['sheet']}!{dst_addr}: formül yazılamadı ({after_f!r})")
        checks["target_formulas_verified"] = len(formula_mismatches) == 0 and len(applied_changes) > 0
        if not checks["target_formulas_verified"]:
            errors.append(
                "Hedef hücrelerde beklenen formüller doğrulanamadı: "
                + (", ".join(formula_mismatches[:4]) if formula_mismatches else "değişiklik uygulanmadı")
            )

        # Hedef dışı sentinel hücrelerin (dip toplamlar ve komşu kayıtlar) değişmediğini kontrol et
        b_sent = b_focus.get("sentinels") or {}
        a_sent = a_focus.get("sentinels") or {}
        sentinel_diffs: list[str] = []
        for s_addr, b_val in b_sent.items():
            a_val = a_sent.get(s_addr) or {}
            if (b_val.get("formula") or "") != (a_val.get("formula") or ""):
                sentinel_diffs.append(
                    f"{eff_focus}!{s_addr}: önce={b_val.get('formula')!r}, sonra={a_val.get('formula')!r}"
                )
        checks["non_target_cells_intact"] = len(sentinel_diffs) == 0
        if sentinel_diffs:
            errors.append(
                f"Hedef dışındaki mevcut kayıt/dip toplam hücreleri değişti: {', '.join(sentinel_diffs[:3])}"
            )

        # Hedef dışı band_rows içindeki sabit değer/formül kontrolü
        a_band_map: dict[str, dict[str, Any]] = {}
        for row_obj in a_focus.get("band_rows") or []:
            for cell_obj in row_obj.get("non_empty") or []:
                a_band_map[f"{a_focus.get('sheet_name', '').upper()}!{str(cell_obj['cell']).upper()}"] = cell_obj
        for key, b_cell in b_band_map.items():
            if key in target_set:
                continue
            a_cell = a_band_map.get(key)
            if not a_cell or (b_cell.get("formula") or "") != (a_cell.get("formula") or ""):
                errors.append(f"Hedef dışındaki hücre değişti veya silindi: {key}")
                checks["non_target_cells_intact"] = False
                break

        # Yeni formül hatası oluşmadı kontrolü
        b_err_keys = {
            f"{e.get('sheet')}!{e.get('cell')}"
            for e in (b_focus.get("error_cells") or [])
        }
        a_err_list = list(a_focus.get("error_cells") or []) + list(worker_res.get("cell_formula_errors") or [])
        new_errs = [
            f"{e.get('sheet')}!{e.get('cell')}:{e.get('text') or 'ERR'}"
            for e in a_err_list
            if f"{e.get('sheet')}!{e.get('cell')}" not in b_err_keys
        ]
        checks["no_new_formula_errors"] = len(new_errs) == 0
        if new_errs:
            errors.append(f"Yeniden hesaplamada yeni formül hatası oluştu: {', '.join(new_errs[:5])}")

        if post_save_verifier is not None:
            custom_errs = list(post_save_verifier(
                {
                    "work_copy": work_copy,
                    "before_snapshot": before_snap,
                    "after_snapshot": after_snap,
                    "applied_changes": applied_changes,
                }
            ) or [])
            if custom_errs:
                checks["custom_verifier"] = False
                errors.extend(custom_errs)

        valid = len(errors) == 0
        out_sha = compute_file_sha256(work_copy) if work_copy.is_file() else ""
        return {
            "valid": valid,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
            "work_copy_path": str(work_copy),
            "source_sha256": sha_before,
            "source_sha256_after": sha_after_source,
            "output_sha256": out_sha,
            "file_name": work_copy.name,
            "extension": work_copy.suffix.lower(),
            "applied_changes": applied_changes,
            "before_snapshot": {
                "file_format": before_snap.get("file_format"),
                "sheet_count": before_snap.get("sheet_count"),
                "has_vb_project": before_snap.get("has_vb_project"),
                "names_count": before_snap.get("names_count"),
                "focus_shapes_count": b_focus.get("shapes_count"),
            },
            "after_snapshot": {
                "file_format": after_snap.get("file_format"),
                "sheet_count": after_snap.get("sheet_count"),
                "has_vb_project": after_snap.get("has_vb_project"),
                "names_count": after_snap.get("names_count"),
                "focus_shapes_count": a_focus.get("shapes_count"),
            },
        }

    def deliver_verified_workbook(
        self,
        *,
        work_copy: Path,
        export_dir: Path,
        desired_name: str,
        validation_report: dict[str, Any],
        source_attachment_id: str,
        source_sha256: str,
        sheet_name: str,
        target_summary: str,
        task_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Yalnızca tüm doğrulamalardan geçmiş çalışma kopyasını export dizinine taşır."""
        if not validation_report.get("valid"):
            raise ValueError("Doğrulamadan geçemeyen çalışma kitabı teslim edilemez.")
        export_dir.mkdir(parents=True, exist_ok=True)
        src_ext = Path(desired_name).suffix.lower() or work_copy.suffix.lower()
        safe_base = Path(sanitize_export_filename(desired_name, fallback_ext=src_ext)).stem
        export_id = f"{safe_base}_{uuid.uuid4().hex[:8]}{work_copy.suffix.lower()}"
        delivered_path, out_meta = atomic_deliver_file(work_copy, export_dir, export_id)
        out_sha = str((out_meta or {}).get("sha256") or compute_file_sha256(delivered_path))
        changed_cells = [str(c.get("cell")) for c in (validation_report.get("applied_changes") or []) if c.get("cell")]
        return {
            "export_id": delivered_path.name,
            "file_name": sanitize_export_filename(desired_name, fallback_ext=work_copy.suffix.lower()),
            "file_path": str(delivered_path),
            "relative_path": delivered_path.name,
            "extension": delivered_path.suffix.lower(),
            "size_bytes": delivered_path.stat().st_size,
            "sha256": out_sha,
            "download_url": f"/api/export/file/{delivered_path.name}",
            "task_id": task_id,
            "source_attachment_id": source_attachment_id,
            "source_sha256": source_sha256,
            "sheet_name": sheet_name,
            "target_summary": target_summary,
            "changed_cells": changed_cells,
            "validation": {
                "valid": True,
                "file_name": delivered_path.name,
                "extension": delivered_path.suffix.lower(),
                "sha256": out_sha,
                "errors": [],
                "warnings": list(validation_report.get("warnings") or []),
                "checks": dict(validation_report.get("checks") or {}),
            },
            "edit_report": {
                "before_snapshot": validation_report.get("before_snapshot"),
                "after_snapshot": validation_report.get("after_snapshot"),
                "applied_changes": list(validation_report.get("applied_changes") or []),
            },
        }


def parse_explicit_workbook_edit_command(
    text: str,
    *,
    default_sheet: str = "Rapor",
) -> Optional[dict[str, Any]]:
    """Kullanıcının açık sayfa/aralık/sütun/kaynak satır belirterek verdiği düzenleme talimatını ayrıştırır."""
    raw = str(text or "").strip()
    if not raw:
        return None
    norm = (
        raw.lower()
        .replace("ı", "i")
        .replace("ğ", "g")
        .replace("ü", "u")
        .replace("ş", "s")
        .replace("ö", "o")
        .replace("ç", "c")
    )

    # Açık aralıkları çıkar: Rapor!J4180:J4188, M4180:M4188 vb.
    ranges: list[dict[str, Any]] = []
    for m in _RANGE_EXPR_RE.finditer(raw):
        m_sheet, c1_l, r1_s, c2_l, r2_s = m.groups()
        ranges.append(
            {
                "sheet_name": (m_sheet or default_sheet).strip(" '\"") or default_sheet,
                "c1": c1_l.upper(),
                "r1": int(r1_s),
                "c2": c2_l.upper(),
                "r2": int(r2_s),
                "raw": m.group(0),
            }
        )

    # Kaynak satır / kaynak hücre ipuçlarını çıkar ("4179. satır", "kaynak J4179", "4179'dan")
    src_row: Optional[int] = None
    m_src_row = re.search(
        r"(?:kaynak(?:\s+satir)?\s*[:=]?\s*|satir\s*|(\d{1,7})\s*\.\s*satirdaki|(\d{1,7})\s*\.\s*satirdan|(\d{1,7})\s*['’]?(?:dan|den)\s+uzat)",
        norm,
    )
    if m_src_row:
        for grp in m_src_row.groups():
            if grp:
                src_row = int(grp)
                break
    if src_row is None:
        m_src2 = re.search(r"(\d{1,7})\s*\.\s*satir(?:daki|dan)?\s+formul", norm)
        if m_src2:
            src_row = int(m_src2.group(1))

    # Açık tekil kaynak hücreler ("J4179", "M4179") — hedef aralığın parçası olmayanlar
    range_spans = [m.span() for m in _RANGE_EXPR_RE.finditer(raw)]
    source_cells: list[str] = []
    for cm in re.finditer(r"(?<![A-Za-z0-9_])\$?([A-Za-z]{1,3})\$?(\d{1,7})(?![A-Za-z0-9_:])", raw):
        s, e = cm.span()
        if any(rs <= s and e <= re_ for rs, re_ in range_spans):
            continue
        col_l = cm.group(1).upper()
        r_n = int(cm.group(2))
        if col_l and r_n >= 1:
            source_cells.append(f"{col_l}{r_n}")

    # Hedef sayfa adı
    sheet_match = re.search(
        r"(?:'([^']+)'|([A-Za-z0-9_ÇĞİÖŞÜçğıöşü]+))\s+(?:sayfas[ıi]|sekmesi)",
        raw,
        re.IGNORECASE,
    )
    inferred_sheet = (
        (sheet_match.group(1) or sheet_match.group(2)).strip()
        if sheet_match
        else (ranges[0]["sheet_name"] if ranges else default_sheet)
    )

    if ranges:
        ops: list[dict[str, Any]] = []
        src_map: dict[str, str] = {}
        for sc in source_cells:
            c_l, _ = parse_a1_cell(sc)
            src_map[c_l] = sc
        for rg in ranges:
            c1_i = column_index_from_string(rg["c1"])
            c2_i = column_index_from_string(rg["c2"])
            r_start = min(rg["r1"], rg["r2"])
            r_end = max(rg["r1"], rg["r2"])
            for ci in range(min(c1_i, c2_i), max(c1_i, c2_i) + 1):
                cl = get_column_letter(ci)
                eff_src = src_map.get(cl) or (f"{cl}{src_row}" if src_row else f"{cl}{max(1, r_start - 1)}")
                ops.append(
                    {
                        "sheet_name": rg["sheet_name"],
                        "operation": "extend_formulas",
                        "source_cell": eff_src,
                        "target_cells": [f"{cl}{r}" for r in range(r_start, r_end + 1)],
                        "allow_overwrite": False,
                    }
                )
        return {
            "explicit": True,
            "sheet_name": inferred_sheet,
            "operations": ops,
            "source_row": src_row,
        }

    # Aralık yoksa: sütun listesi + bitiş satırı ("4188. satıra kadar uzat", "J ve M sütunları ...")
    end_row: Optional[int] = None
    m_end = re.search(r"(\d{1,7})\s*\.\s*satir(?:a|ina)?\s+kadar", norm)
    if m_end:
        end_row = int(m_end.group(1))
    cols_found: list[str] = []
    m_cols = re.search(
        r"\b([A-Za-z](?:\s*(?:,|ve|ile)\s*[A-Za-z])*)\s+sutun(?:u|lari|larin[ıi]?|lara)?\b",
        norm,
    )
    if m_cols:
        cols_found = [c.upper() for c in re.findall(r"[A-Za-z]+", m_cols.group(1)) if len(c) <= 2]

    if end_row or cols_found or "formul" in norm or "uzat" in norm:
        return {
            "explicit": bool(cols_found and end_row and (src_row or source_cells)),
            "sheet_name": inferred_sheet,
            "columns": cols_found,
            "end_row": end_row,
            "source_row": src_row,
            "source_cells": source_cells,
            "operations": None,
        }
    return None
